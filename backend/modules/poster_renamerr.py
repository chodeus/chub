# modules/poster_renamerr.py

import contextlib
import copy
import json
import os
import shutil
import tempfile
import threading
from datetime import datetime
from functools import partial
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple, Union

from backend.modules.card_leftovers import CardLeftovers
from backend.modules.card_placer import CardPlacer
from backend.modules.card_uploader import CardUploader
from backend.modules.episode_cards import CardPass
from backend.modules.music_uploader import MusicUploader
from backend.modules.outranked_files import withdraw
from backend.modules.poster_staging import (
    kept_gone,
    note_source_mtime,
    pick_over,
    picked_items,
    source_mtime,
    source_updated,
    staged_from_elsewhere,
    warn_pick_gone,
    with_picks,
)
from backend.modules.run_pass import add_placed, written_posters
from backend.util.asset_candidates import with_film_files_of_shows
from backend.util.base_module import ChubModule
from backend.util.config import MUSIC_SOURCES
from backend.util.connector import Connector
from backend.util.constants import (
    ASSET_IMAGE_EXTENSIONS,
    before_episode,
    foldered_season_regex,
    illegal_chars_regex,
    parse_asset_type,
    plural,
    season_number_regex,
)
from backend.util.database import ChubDB
from backend.util.database.media_cache import MediaCache
from backend.util.gdrive_source import (
    build_drive_map,
    resolve_drive_for_path,
    style_of,
)
from backend.util.helper import (
    as_list,
    parse_alternate_titles,
    classify_match,
    collection_title_fields,
    is_id_match_reason,
    create_table,
    extract_ids,
    extract_mbid,
    extract_year,
    is_match,
    normalize_titles,
    print_settings,
    progress,
)
from backend.util.normalization import (
    album_file_name,
    parse_asset_filename,
    title_prefix,
)
from backend.util.logger import Logger
from backend.util.notification import NotificationManager
from backend.util.plex_identity import (
    after_skip,
    library_items,
    moved,
    parse_items,
)
from backend.util.plex_index import PlexMediaIndex
from backend.util.public_error import failure_text
from backend.util.run_summary import RunSummary
from backend.util.upload_posters import (
    PosterUploader,
    file_sha256,
    server_errors,
    upload_enabled_instances,
    upload_index,
    upload_skip_reason,
)
from backend.util.file_ops import (
    already_in_place,
    copy_into_place,
    link_into_place,
    move_into_place,
    remove_superseded,
    removing_takes,
    stale_link,
    symlink_into_place,
)
from backend.util.writable import ensure_writable_dir, log_kept_sources, note_kept_source

# Process-global lock serializing the destructive poster_cache clear()+rebuild.
# The scheduled run() and the webhook-driven run_poster_rename_adhoc() run on
# different worker pools (module-run vs webhook), each opening its own ChubDB
# with a distinct per-accessor lock — so without this, a webhook firing mid-run
# could DELETE rows the other path just inserted, leaving the matcher to read a
# half-empty cache and mark posters as unmatched. A drive sync's refresh and Asset
# Renamerr's own scan delete and re-add rows too, so they take this lock as well.
_POSTER_CACHE_REBUILD_LOCK = threading.Lock()

_IDENTITY_ID_FIELDS = ("tmdb_id", "imdb_id", "tvdb_id")


# Filenames (sans extension/suffix) that denote artist-level art in a music
# folder layout; everything else at album depth is an album cover.
_MUSIC_ARTIST_STEMS = {
    "artist",
    "artist-poster",
    "poster",
    "folder",
    "fanart",
    "background",
    "banner",
    "logo",
    "clearlogo",
}


def _strip_mbid_tag(text: str) -> str:
    """Remove an ``{mbid-<uuid>}`` (or bare ``mbid-<uuid>``) tag from text."""
    from backend.util.constants import mbid_id_regex

    cleaned = mbid_id_regex.sub("", text)
    return cleaned.replace("{}", "").replace("[]", "").strip(" -_{}[]")


def _build_music_asset_record(
    fname: str,
    root: str,
    *,
    music_root: Optional[str],
    mbid: Optional[str],
    image_type: str,
    base: str,
    ext: str,
    style: Optional[str],
    priority: int,
    search_only: int,
) -> dict:
    """Parse one music image file (artist poster / album cover / asset) into a
    poster_cache record carrying asset_type + musicbrainz_id + parent linkage.

    Identity is resolved from (in priority): an ``{mbid-<uuid>}`` tag, then the
    folder layout under ``music_root`` (``<Artist>/`` = artist, ``<Artist>/
    <Album>/`` = album), then a flat ``Artist - Album`` / ``Artist`` filename.
    """
    folder = os.path.basename(root)
    stem = _strip_mbid_tag(base)
    artist_title: Optional[str] = None
    album_title: Optional[str] = None

    rel_parts: List[str] = []
    if music_root:
        rel = os.path.relpath(root, music_root)
        rel_parts = [p for p in rel.split(os.sep) if p not in (".", "")]

    if len(rel_parts) >= 2:
        # <music_root>/<Artist>/<Album>/<file>
        artist_title, album_title = rel_parts[0], rel_parts[1]
    elif len(rel_parts) == 1:
        # <music_root>/<Artist>/<file> — artist art, unless a clearly album-y
        # stem sits here (rare); default to artist at this depth.
        artist_title = rel_parts[0]
        if stem and stem.lower() not in _MUSIC_ARTIST_STEMS:
            # e.g. <Artist>/<Album>.jpg flat-in-artist-folder layout.
            album_title = stem
    else:
        # Flat file: "Artist - Album.jpg" => album; "Artist.jpg" => artist.
        if " - " in stem:
            artist_title, album_title = (p.strip() for p in stem.split(" - ", 1))
        else:
            artist_title = stem

    if album_title:
        asset_type = "album"
        title = album_title
        parent_title = artist_title
    else:
        asset_type = "artist"
        title = artist_title or stem
        parent_title = None

    return {
        "title": title,
        "normalized_title": normalize_titles(title or ""),
        "year": None,
        "tmdb_id": None,
        "tvdb_id": None,
        "imdb_id": None,
        "musicbrainz_id": mbid,
        "parent_musicbrainz_id": None,
        "parent_title": parent_title,
        "parent_normalized_title": (
            normalize_titles(parent_title) if parent_title else None
        ),
        "season_number": None,
        "music_kind": asset_type,
        "folder": folder,
        "file": os.path.join(root, fname),
        "style": style,
        "priority": priority,
        "image_type": image_type,
        "search_only": search_only,
    }


def build_asset_record(
    fname: str,
    root: str,
    style: Optional[str] = None,
    priority: int = 0,
    search_only: int = 0,
    music_root: Optional[str] = None,
) -> dict:
    """One image file as a poster_cache record; the caller classifies ``asset_type``."""
    folder = os.path.basename(root)
    filename, ext = os.path.splitext(fname)

    # base has the tag stripped; re-attach the real extension so splitext
    # targets it, not a dot inside a title like "8 A.M. Metro".
    image_type, base = parse_asset_type(filename, folder)

    # Music: a configured music_root, or an {mbid-} tag anywhere, routes to the
    # music builder.
    mbid = extract_mbid(fname) or extract_mbid(folder)
    if music_root is not None or mbid:
        return _build_music_asset_record(
            fname,
            root,
            music_root=music_root,
            mbid=mbid,
            image_type=image_type,
            base=base,
            ext=ext,
            style=style,
            priority=priority,
            search_only=search_only,
        )

    # A bare stem only means "foldered Kometa asset" when the parent folder
    # identifies media; in a flat drive "Cover.jpg" is just a poster.
    foldered_season = foldered_season_regex.match(base) if base else None
    bare_stem = not base or bool(foldered_season)
    parent_identifies = bool(extract_year(folder) or any(extract_ids(folder)))
    if bare_stem and parent_identifies:
        title = parse_asset_filename(folder)
        normalized_title = normalize_titles(folder)
    elif not base and image_type != "card":
        # Flat file literally named after a stem — keep the pre-existing
        # behaviour and let its own name be the title.
        image_type = "poster"
        title = parse_asset_filename(fname)
        normalized_title = normalize_titles(filename)
    elif image_type != "poster":
        title = parse_asset_filename(base + ext)
        normalized_title = normalize_titles(base)
    else:
        title = parse_asset_filename(fname)
        # Derive the search/match key from the raw (ext-stripped) filename, not
        # from `title`. normalize_titles() already strips the year (and trailing
        # season tag), IDs, and special chars, so it yields the same key for
        # normal assets — but staying independent of parse_asset_filename means
        # a future title-parsing change can never silently poison
        # normalized_title (the root cause of the "Open Season 2" -> "open"
        # search/match failure).
        normalized_title = normalize_titles(filename)

    # A year after the episode tag is the episode title's.
    year = extract_year(before_episode(fname))
    year = year or extract_year(title) or extract_year(folder)
    tmdb_id, tvdb_id, imdb_id = extract_ids(fname)
    if not (tmdb_id or tvdb_id or imdb_id):
        tmdb_id, tvdb_id, imdb_id = extract_ids(folder)
    match = season_number_regex.search(fname) or season_number_regex.search(folder)
    season_number = (
        int(match.group(1)) if match and match.group(1) else (0 if match else None)
    )
    # A bare "Season01" stem has no delimiter for season_number_regex to anchor on.
    if season_number is None and foldered_season:
        season_number = int(foldered_season.group(1))

    return {
        "title": title,
        "normalized_title": normalized_title,
        "year": year,
        "tmdb_id": tmdb_id,
        "tvdb_id": tvdb_id,
        "imdb_id": imdb_id,
        "season_number": season_number,
        "folder": folder,
        "file": os.path.join(root, fname),
        "style": style,
        "priority": priority,
        "image_type": image_type,
        "search_only": search_only,
    }


def marks_show(record: dict) -> bool:
    """True for a record only a show has: one with a season number or a tvdb id."""
    return record.get("season_number") is not None or bool(record.get("tvdb_id"))


def classify_asset_records(records: List[dict]) -> None:
    """Set ``asset_type`` on each of one drive's records; a marks_show record marks its title and year (see _classify_asset_record)."""
    show_posters: Dict[Tuple[Any, Any], List[dict]] = {}
    for record in records:
        if marks_show(record):
            key = (record.get("normalized_title"), record.get("year"))
            show_posters.setdefault(key, []).append(record)
    for record in records:
        record["asset_type"] = PosterRenamerr._classify_asset_record(
            record, show_posters
        )


def _show_key(asset: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    """A show's rows in the rename output; its season posters share it."""
    return (asset.get("title"), asset.get("year"), asset.get("folder"))


def _miss_reason(media: dict, missed: list) -> str:
    """Why nothing matched ``media``: the top near miss, else what no poster has."""
    if missed:
        poster, reason = max(
            missed, key=lambda p: (p[0].get("priority") or 0, p[0].get("id") or 0)
        )
        year = f" ({poster['year']})" if poster.get("year") else ""
        return f"{poster.get('title')}{year}: {reason}"
    season = media.get("season_number")
    kind = media.get("asset_type")
    if season is not None:
        kind = "Specials" if season == 0 else f"Season {season}"
    elif kind == "show":
        kind = "series"
    return f"No {kind} poster with this title or id"


class PosterRenamerr(ChubModule):
    def __init__(self, logger: Optional[Logger] = None) -> None:
        super().__init__(logger=logger)
        # None outside _kept_sources_batch: a single apply (the poster picker) warns at once.
        self._kept_sources: Optional[List[OSError]] = None

    @contextlib.contextmanager
    def _kept_sources_batch(self):
        """Collect moved posters whose source stayed, then log them as one WARNING per cause."""
        self._kept_sources = []
        try:
            yield
        finally:
            kept, self._kept_sources = self._kept_sources, None
            log_kept_sources(self.logger, kept, "poster")

    @contextlib.contextmanager
    def _sources_in_use(self, items: list):
        """Map each source to the destinations it stages to this run."""
        pending: Dict[str, Set[str]] = {}
        for item in items:
            if dest := self._staged_dest(item):
                src = item.get("original_file") or item.get("file")
                pending.setdefault(src, set()).add(dest)
        self._pending_dests = pending
        try:
            yield
        finally:
            self._pending_dests = None

    def _dests_left(self, file: str) -> Set[str]:
        """The destinations ``file`` has yet to reach this run."""
        return (self._pending_dests or {}).get(file, set())

    @contextlib.contextmanager
    def apply_staging(self):
        """Plex apply: stage copies per row in a temp dir; else yield None."""
        if getattr(self.config, "apply_method", "kometa") != "plex":
            yield None
            return
        orig = (
            self.config.destination_dir,
            self.config.action_type,
            self.config.asset_folders,
        )
        staging_dir = tempfile.mkdtemp(prefix="chub_poster_plex_")
        self._kometa_config = copy.copy(self.config)
        self.config.destination_dir = staging_dir
        self.config.action_type = "copy"
        self.config.asset_folders = False
        self._staging_dir = staging_dir
        try:
            yield staging_dir
        finally:
            self._staging_dir = None
            (
                self.config.destination_dir,
                self.config.action_type,
                self.config.asset_folders,
            ) = orig
            if os.path.isdir(staging_dir):
                shutil.rmtree(staging_dir, ignore_errors=True)

    def ensure_destination_dir(self):
        ensure_writable_dir(
            self.config.destination_dir,
            self.logger,
            check_write=not getattr(self.config, "dry_run", False),
        )

    # Progress slice for sync_gdrive when invoked from inside poster_renamerr.
    # The nested SyncGDrive instance reports its own 0..100 internally but
    # against a stale job_id; clamp the parent job at the slice boundary
    # before and after so the Jobs page percentage advances visibly during
    # the sync.
    _SYNC_PROGRESS_CEILING_PCT = 10

    def sync_posters(self):
        if not self.config.sync_posters:
            self.logger.debug("Sync posters is disabled. Skipping...")
            self._run_summary.gdrive_not_run("off", failed=False)
            return
        self.logger.info("Running sync_gdrive")
        self._report_progress(0)
        try:
            from backend.modules.sync_gdrive import SyncGDrive

            # skip_cache_refresh: merge_assets below clears and rebuilds the
            # cache, so a per-folder refresh here would be wasted work.
            sync = SyncGDrive(logger=self.logger)
            # Drive the parent bar's 0..ceiling slice as folders complete,
            # so the longest phase isn't flat. No-ops without job context.
            sync.set_job_context(
                getattr(self, "_job_id", None), getattr(self, "_job_db", None)
            )
            sync.set_progress_window(0, self._SYNC_PROGRESS_CEILING_PCT)
            try:
                sync.run(skip_cache_refresh=True)
            finally:
                self._run_summary.gdrive(sync.summary)
            self.logger.info("Finished running sync_gdrive")
            self._report_progress(self._SYNC_PROGRESS_CEILING_PCT)
        except FileNotFoundError as e:
            self.logger.warning(
                f"Skipping GDrive sync: {e}. "
                "Set sync_posters to false in config if you don't use GDrive."
            )
            self._run_summary.gdrive_not_run(f"skipped: {e}", failed=True)

    def _put_file(self, file: str, new_file_path: str, action_type: str) -> None:
        """Put ``file`` at ``new_file_path``; raises the OSError that stopped it."""
        if action_type == "copy":
            copy_into_place(file, new_file_path)
        elif action_type == "move":
            kept = move_into_place(file, new_file_path)
            if kept is not None:
                note_kept_source(self.logger, kept, self._kept_sources)
        elif action_type == "hardlink":
            link_into_place(file, new_file_path)
        elif action_type == "symlink":
            symlink_into_place(file, new_file_path)
        # Logged here, so every caller's trace has one shape.
        self.logger.debug(f"[{action_type.upper()}] {new_file_path} ← {file}")

    def process_file(self, file: str, new_file_path: str, action_type: str):
        try:
            self._put_file(file, new_file_path, action_type)
            return True
        except OSError as e:
            self.logger.error(f"{action_type.capitalize()} failed: {e}")
            return False

    @staticmethod
    def _append_rename_history(existing: Optional[str], old: str, new: str) -> str:
        """Append a {old, new, at} entry to a media row's rename_history JSON,
        keeping the most recent 20. Returns the new JSON string."""
        try:
            history = json.loads(existing or "[]")
            if not isinstance(history, list):
                history = []
        except (ValueError, TypeError):
            history = []
        history.append(
            {
                "old": os.path.basename(old) if old else None,
                "new": os.path.basename(new) if new else None,
                "at": datetime.now().isoformat(timespec="seconds"),
            }
        )
        return json.dumps(history[-20:])

    @staticmethod
    def _candidate_identity(cand: dict) -> tuple:
        """Identity signature for conflict detection. Prefers an external ID
        (TMDB, then IMDB), falling back to (normalized_title, year). Two matched
        posters with different signatures are a genuine ambiguity; duplicates
        of the same media across drives share a signature and don't conflict.
        """
        tmdb = cand.get("tmdb_id")
        if tmdb not in (None, "", 0, "0"):
            return ("tmdb", str(tmdb))
        imdb = cand.get("imdb_id")
        if imdb:
            return ("imdb", str(imdb).lower())
        return ("title", cand.get("normalized_title") or "", cand.get("year"))

    @staticmethod
    def _has_identity_conflict(matched_candidates: list) -> bool:
        """True only when matched posters GENUINELY disagree on identity.

        A real conflict means two posters that point at *different* media:
        different normalized titles, or different non-null IDs of the same
        source. It is NOT a conflict when same-title posters merely differ in
        ID *presence* — e.g. a collection with "Phineas and Ferb Collection.jpg"
        (no id) and "...Collection {tmdb-1}.jpg" — those are the same entity, so
        the bottom-wins source priority picks one silently (no needs_review).
        This is what lets id-less Plex collections auto-match instead of piling
        up in the review queue.
        """
        if len(matched_candidates) < 2:
            return False

        norm_titles = {c.get("normalized_title") or "" for c in matched_candidates}
        if len(norm_titles) > 1:
            return True
        return PosterRenamerr._ids_disagree(matched_candidates)

    @staticmethod
    def _ids_disagree(posters: list) -> bool:
        """True when two posters set different values in the same id field."""
        return any(
            len(PosterRenamerr._distinct_ids(posters, f)) > 1
            for f in _IDENTITY_ID_FIELDS
        )

    @staticmethod
    def _distinct_ids(posters: list, field: str) -> set:
        """The set values of ``field`` across ``posters``, lowercased."""
        return {
            str(p.get(field)).lower()
            for p in posters
            if p.get(field) not in (None, "", 0, "0")
        }

    @staticmethod
    def _review_rows(matched: list, limit: int = 5) -> list:
        """Up to ``limit`` matches in rank order, picked as: the winner, each new id value, each new title, the rest."""
        keep = matched[:1]
        for keys_of in (
            lambda c: {
                (f, v)
                for f in _IDENTITY_ID_FIELDS
                for v in PosterRenamerr._distinct_ids([c], f)
            },
            lambda c: {c.get("normalized_title") or ""},
        ):
            seen = set().union(*map(keys_of, keep))
            for c in matched:
                if len(keep) < limit and not keys_of(c) <= seen:
                    keep.append(c)
                    seen |= keys_of(c)
        keep += [c for c in matched if c not in keep][: limit - len(keep)]
        return [c for c in matched if c in keep]

    @staticmethod
    def _contradicts_id_hits(poster: dict, id_hits: list) -> bool:
        """True when an id ``poster`` sets is also set on the id hits, to other values only."""
        for field in _IDENTITY_ID_FIELDS:
            known = PosterRenamerr._distinct_ids(id_hits, field)
            own = PosterRenamerr._distinct_ids([poster], field)
            if known and own and not own & known:
                return True
        return False

    @staticmethod
    def find_asset_candidate(
        media: dict,
        db: ChubDB,
        image_type: str = "poster",
        is_collection: bool = False,
        conn=None,
    ) -> dict:
        """Rank the poster_cache matches for ``media`` of ``image_type``; no writeback.

        Returns:
            candidate (best row or None), matched, win_reason, conflicting,
            matched_candidates (accepted matches, best first), candidates, reasons,
            miss_reason ("" on a match), near_miss (no match; a poster shared id/title),
            beside_id_hit (an id matched, so a yearless title poster is not firm).
        """
        asset_type = media.get("asset_type")
        title = media.get("title")
        season_number = media.get("season_number")
        expected_asset_type = "collection" if is_collection else asset_type

        alt_titles = parse_alternate_titles(media.get("alternate_titles"))

        reasons = []
        candidates = []
        seen_files = set()
        # (poster, is_match reason) for every poster accepted as a match.
        passed = []
        # The same for posters that shared an id or a title but failed is_match.
        missed = []

        for id_field in ["imdb_id", "tmdb_id", "tvdb_id", "musicbrainz_id"]:
            id_val = media.get(id_field)
            if not id_val:
                continue
            by_id = partial(
                db.poster.get_all_by_id,
                id_field,
                id_val,
                season_number,
                image_type=image_type,
                conn=conn,
            )
            for c in with_film_files_of_shows(media, expected_asset_type, by_id):
                if c.get("file") in seen_files:
                    continue
                seen_files.add(c.get("file"))
                candidates.append(c)
                m, reason = is_match(c, media)
                if not m:
                    missed.append((c, reason))
                    continue
                reasons.append(
                    f"Matched by {id_field}: {id_val} "
                    f"(season {season_number}) [{reason}]"
                )
                passed.append((c, reason))

        id_hits = [c for c, r in passed if is_id_match_reason(r)]
        # Title posters at or below the best id hit's priority aren't fetched,
        # so the id hit wins those ties.
        id_floor = max((c.get("priority") or 0 for c in id_hits), default=None)
        title_candidates = PosterRenamerr._fetch_title_candidates(
            db,
            ([title] if title else []) + alt_titles,
            dict(
                asset_type=expected_asset_type,
                image_type=image_type,
                conn=conn,
                above_priority=id_floor,
            ),
            seen_files,
        )
        candidates.extend(title_candidates)

        title_passed, title_missed = PosterRenamerr._title_verdicts(
            media, alt_titles, title_candidates, id_hits
        )
        reasons.extend(
            f"Prefix/name candidate: {c.get('title')} "
            f"(season {c.get('season_number')}) [{r}]"
            for c, r in title_passed
        )
        passed.extend(title_passed)
        missed.extend(title_missed)
        if is_collection:
            passed = PosterRenamerr._own_title_first(passed, media)

        passed.sort(
            key=lambda p: PosterRenamerr._match_rank(p, beside_id_hit=bool(id_hits)),
            reverse=True,
        )
        candidate, win_reason = passed[0] if passed else (None, "")
        matched_rows = [c for c, _r in passed]
        # Beside an id hit (which settles the title) only ids can conflict, across every
        # match; title-lookup posters contradicting an id hit were dropped above.
        if id_hits:
            conflicting = PosterRenamerr._ids_disagree(matched_rows)
        else:
            conflicting = PosterRenamerr._has_identity_conflict(matched_rows)
        return {
            "candidate": candidate,
            "matched": bool(passed),
            "win_reason": win_reason,
            "conflicting": conflicting,
            "matched_candidates": matched_rows,
            "candidates": candidates,
            "reasons": reasons,
            "miss_reason": "" if passed else _miss_reason(media, missed),
            "near_miss": bool(missed) and not passed,
            "beside_id_hit": bool(id_hits),
        }

    @staticmethod
    def _own_title_first(
        passed: List[Tuple[dict, str]], collection: dict
    ) -> List[Tuple[dict, str]]:
        """The posters that fit a collection's Plex title; if none does, those of its English TMDB name."""
        own = {**collection, **collection_title_fields(collection.get("title") or "")}
        return [p for p in passed if is_match(p[0], own)[0]] or passed

    @staticmethod
    def _fetch_title_candidates(
        db: ChubDB, titles: list, query: dict, seen_files: set
    ) -> list:
        """Unseen posters sharing a title prefix with any of ``titles``; one query per prefix."""
        found, prefixes = [], set()
        for t in titles:
            prefix = title_prefix(t)
            if not prefix or prefix in prefixes:
                continue
            prefixes.add(prefix)
            for c in db.poster.get_candidates_by_prefix(t, **query):
                if c.get("file") not in seen_files:
                    seen_files.add(c.get("file"))
                    found.append(c)
        return found

    @staticmethod
    def _title_verdicts(
        media: dict, alt_titles: list, title_candidates: list, id_hits: list
    ) -> Tuple[list, list]:
        """(passed, missed) (poster, reason) pairs of the qualifying title posters."""
        all_titles = {normalize_titles(t) for t in alt_titles}
        if media.get("normalized_title"):
            all_titles.add(media["normalized_title"])
        passed, missed = [], []
        for cand in title_candidates:
            verdict = PosterRenamerr._title_verdict(cand, media, all_titles, id_hits)
            if verdict is not None:
                (passed if verdict[0] else missed).append((cand, verdict[1]))
        return passed, missed

    @staticmethod
    def _title_verdict(
        cand: dict, media: dict, all_titles: set, id_hits: list
    ) -> Optional[Tuple[bool, str]]:
        """is_match() for a poster of ``media``'s season sharing a title; else None."""
        if cand.get("season_number") != media.get("season_number"):
            return None
        cand_alt_titles = set(parse_alternate_titles(cand.get("normalized_alternate_titles")))
        if (
            cand.get("normalized_title", "") not in all_titles
            and not all_titles & cand_alt_titles
        ):
            return None
        if PosterRenamerr._contradicts_id_hits(cand, id_hits):
            return None
        return is_match(cand, media)

    @staticmethod
    def _match_rank(
        passed: Tuple[dict, str], beside_id_hit: bool
    ) -> Tuple[bool, int, int]:
        """Sort key (firm, priority, row id); firm: an id, or a non-loose title (yeared beside an id hit)."""
        poster, reason = passed
        firm = is_id_match_reason(reason) or (
            classify_match(True, reason)[0] == "matched"
            and (bool(poster.get("year")) or not beside_id_hit)
        )
        return (firm, poster.get("priority") or 0, poster.get("id") or 0)

    def match_item(self, media: dict, db: ChubDB, is_collection=False) -> dict:
        asset_type = media.get("asset_type")
        title = media.get("title")
        year = media.get("year")
        library_name = media.get("library_name")
        instance_name = media.get("instance_name")
        season_number = media.get("season_number")

        # A user-confirmed (manually applied/approved) row is locked: never let a
        # re-scan recompute and overwrite its match. This is what makes a manual
        # poster pick survive scheduled poster_renamerr runs. The lock is cleared
        # by applying a different poster (re-sets it) or by ignoring the item
        # (the ignore endpoint clears user_confirmed).
        if media.get("user_confirmed"):
            self.logger.debug(
                f"↳ user-confirmed, preserving manual match: {title} ({year})"
            )
            return {
                "matched": bool(media.get("matched") or media.get("picked_url")),
                "match": None,
                "candidates": [],
                "reasons": ["user_confirmed: manual match preserved"],
                "status": media.get("match_status"),
                "near_miss": False,
            }

        found = self.find_asset_candidate(
            media, db, image_type="poster", is_collection=is_collection
        )
        candidate = found["candidate"]
        matched = found["matched"]
        win_reason = found["win_reason"]
        matched_candidates = found["matched_candidates"]
        candidates = found["candidates"]
        reasons = found["reasons"]

        # --- Match transparency: status + confidence + conflict detection ---
        # match_status/confidence are additive metadata; `matched` (whether the
        # poster is applied) is unchanged. A loose match becomes "needs_review"
        # and, if two posters with different identities both matched, the
        # priority-winner is still applied but flagged with its rivals.
        match_status, match_confidence = classify_match(matched, win_reason)
        conflict_json = "[]"
        if found["conflicting"]:
            match_status = "needs_review"
            conflict_json = json.dumps(
                [
                    {
                        "title": c.get("title"),
                        "year": c.get("year"),
                        "file": c.get("file"),
                        "tmdb_id": c.get("tmdb_id"),
                        "imdb_id": c.get("imdb_id"),
                        "tvdb_id": c.get("tvdb_id"),
                    }
                    for c in PosterRenamerr._review_rows(matched_candidates)
                ]
            )

        # Steady-state skip: on a re-scan most rows match exactly as before, so
        # the row UPDATE would write byte-identical values. Skip it when every
        # field update() would set already equals the stored value. PROVABLY
        # SAFE — only a write that would be a no-op is skipped, so a real change
        # is never dropped (a mismatched type just means "don't skip"). The
        # predicate mirrors update()'s write set, identical for media_cache and
        # collections_cache: matched / match_status / match_confidence(float) /
        # conflict_ids are always written; original_file only when a candidate
        # matched; match_reason is always written. If update()'s written
        # fields change, update this predicate too — guarded by
        # test_match_item_skips_unchanged_write.
        new_original = candidate.get("file") if candidate else None
        match_reason = win_reason or found["miss_reason"]
        update_is_noop = (
            int(bool(matched)) == media.get("matched")
            and match_status == media.get("match_status")
            and float(match_confidence) == media.get("match_confidence")
            and conflict_json == media.get("conflict_ids")
            and (new_original is None or new_original == media.get("original_file"))
            and match_reason == media.get("match_reason")
        )
        if not update_is_noop:
            if is_collection:
                db.collection.update(
                    title=title,
                    year=year,
                    library_name=library_name,
                    instance_name=instance_name,
                    matched_value=matched,
                    original_file=new_original,
                    match_status=match_status,
                    match_confidence=match_confidence,
                    match_reason=match_reason,
                    conflict_ids=conflict_json,
                    id=media.get("id"),
                )
            else:
                db.media.update(
                    asset_type=asset_type,
                    title=title,
                    year=year,
                    instance_name=instance_name,
                    matched_value=matched,
                    season_number=season_number,
                    original_file=new_original,
                    match_status=match_status,
                    match_confidence=match_confidence,
                    match_reason=match_reason,
                    conflict_ids=conflict_json,
                    id=media.get("id"),
                )

        # Recently-matched provenance: stamp matched_at only when the match is
        # NEW or CHANGED — never re-stamped for a stable, re-confirmed match —
        # so the "Recently matched" reel reflects genuinely recent matches
        # rather than the scan's processing order. Linked by file path so it
        # survives poster_cache's clear-and-reinsert on every scan.
        new_file = candidate.get("file") if (matched and candidate) else None
        prev_file = media.get("matched_poster_file")
        if new_file and new_file != prev_file:
            new_matched_at = datetime.now().isoformat(timespec="seconds")
        elif new_file:
            new_matched_at = media.get("matched_at")  # unchanged — keep
        else:
            new_matched_at = None  # no match — clear
        # Skip the provenance UPDATE too when both fields are unchanged — the
        # same provably-safe no-op skip.
        if new_matched_at != media.get("matched_at") or new_file != prev_file:
            if is_collection:
                db.collection.set_match_provenance(
                    media.get("id"), new_matched_at, new_file
                )
            else:
                db.media.set_match_provenance(media.get("id"), new_matched_at, new_file)

        if asset_type == "show":
            if season_number is not None:
                if matched and candidate:
                    self.logger.debug(
                        f"✓ Matched: [show] {title} ({year}) Season: {season_number} <-> {candidate.get('title')} ({candidate.get('year')}) Season: {candidate.get('season_number')}"
                    )
                else:
                    self.logger.debug(
                        f"✗ No match: [show] {title} ({year}) Season {season_number}"
                    )
            else:
                if matched and candidate:
                    self.logger.debug(
                        f"✓ Matched: [show] {title} ({year}) <-> {candidate.get('title')} ({candidate.get('year')})"
                    )
                else:
                    self.logger.debug(f"✗ No match: [show] {title} ({year})")

        elif is_collection:
            if matched and candidate:
                self.logger.debug(
                    f"✓ Matched: [collection] {title} ({year}) <-> {candidate.get('title')} ({candidate.get('year')})"
                )
            else:
                self.logger.debug(f"✗ No match: [collection] {title} ({year})")

        else:
            if matched and candidate:
                self.logger.debug(
                    f"✓ Matched: [{asset_type}] {title} ({year}) <-> {candidate.get('title')} ({candidate.get('year')})"
                )
            else:
                self.logger.debug(f"✗ No match: [{asset_type}] {title} ({year})")

        return {
            "matched": bool(matched),
            "match": candidate,
            "candidates": candidates,
            "reasons": reasons,
            "status": match_status,
            "near_miss": found["near_miss"],
        }

    # Job-progress slice for match_assets_to_media. Picks up from
    # _MERGE_PROGRESS_CEILING_PCT (50) and runs to _MATCH_PROGRESS_CEILING_PCT
    # (90). Rename_files gets the final 90..100 slice.
    _MATCH_PROGRESS_CEILING_PCT = 90
    _MATCH_PROGRESS_EVERY = 250

    def match_assets_to_media(self, db: ChubDB) -> Optional[Dict[str, int]]:
        """Match every item; the run summary's counts, None when nothing is there."""
        self.logger.info("Matching assets to media and collections, please wait...")
        from backend.util.connector import gather_media_and_collections

        all_media = gather_media_and_collections(self.config, db)
        total_items = len(all_media)
        if not all_media:
            self.logger.warning(
                "No media or collections found in database for matching."
            )
            self._report_progress(self._MATCH_PROGRESS_CEILING_PCT)
            return None

        counts = {"matched": 0, "needs_review": 0, "unmatched": 0, "near_miss": 0}
        match_span = self._MATCH_PROGRESS_CEILING_PCT - self._MERGE_PROGRESS_CEILING_PCT

        with progress(
            all_media,
            desc="Matching assets to media & collections",
            total=total_items,
            unit="media",
            logger=self.logger,
        ) as bar:
            for idx, media in enumerate(bar, 1):
                if self.is_cancelled():
                    break
                is_collection = media.get("asset_type") == "collection"
                result = self.match_item(media, db, is_collection)
                counts["matched" if result["matched"] else "unmatched"] += 1
                counts["needs_review"] += result["status"] == "needs_review"
                counts["near_miss"] += result["near_miss"]

                if idx % self._MATCH_PROGRESS_EVERY == 0 and idx != total_items:
                    self._report_progress(
                        self._MERGE_PROGRESS_CEILING_PCT
                        + int(idx / total_items * match_span)
                    )

        self._report_progress(self._MATCH_PROGRESS_CEILING_PCT)
        self.logger.debug(f"Completed matching for all assets: {total_items} items")
        self.logger.debug(f"{counts['matched']} total_matches")
        self.logger.debug(f"{counts['unmatched']} non_matches")
        return counts

    def _staged_dest(self, item: dict) -> Optional[str]:
        """Absolute path rename_file() stages *item* to under the CURRENT
        folder/title, computed with no side effects (no traversal guard, no
        mkdir). Single source of truth for the staged path so
        get_matched_assets() can detect when an already-staged asset has
        drifted — e.g. its media folder was renamed and the poster is stranded
        under the old name — and re-queue it. Returns None when there is no
        source file to stage. Keep in sync with rename_file(), which reuses it.
        """
        file = item.get("original_file") or item.get("file")
        if not file:
            return None
        asset_type = item.get("asset_type")
        folder = item.get("folder", item.get("media_folder", "")) or ""
        if asset_type == "collection" and not folder:
            folder = illegal_chars_regex.sub("", item.get("title") or "").strip()
        file_extension = os.path.splitext(file)[1]
        season_number = item.get("season_number")
        config = self.config
        dest_dir = config.destination_dir
        if self._staging_dir:
            # Plex apply: a folder per row, so rows sharing a name never share a file.
            kind = "collection" if asset_type == "collection" else "media"
            dest_dir = os.path.join(self._staging_dir, f"{kind}-{int(item['id'])}")
        elif config.asset_folders:
            dest_dir = os.path.join(dest_dir, folder)
        if asset_type == "show" and season_number is not None:
            season_str = str(season_number).zfill(2)
            new_file_name = (
                f"Season{season_str}{file_extension}"
                if config.asset_folders
                else f"{folder}_Season{season_str}{file_extension}"
            )
        elif asset_type == "album":
            # Kometa keys an album's cover by the ALBUM title alone, inside
            # the artist's folder — an artist prefix makes it unfindable.
            album_base = album_file_name(item.get("title"))
            new_file_name = (
                f"{album_base}{file_extension}"
                if config.asset_folders
                else f"{folder}_{album_base}{file_extension}"
            )
        else:
            new_file_name = (
                f"poster{file_extension}"
                if config.asset_folders
                else f"{folder}{file_extension}"
            )
        return os.path.join(dest_dir, new_file_name)

    def _build_upload_lib_indexes(self, db: ChubDB) -> List[PlexMediaIndex]:
        """One PlexMediaIndex per add_posters-enabled instance, built over the
        same plex_media_cache snapshot the uploader resolves against — so the
        skip's notion of "target libraries" can't drift from the uploader's.
        Instances with no snapshot contribute nothing (the coverage check then
        degrades to today's hash-only skip rather than re-staging everything).
        """
        enabled = upload_enabled_instances(
            self.config.plex_scope, self.full_config.instances.plex
        )
        if enabled:
            # The uploader refreshes later; refresh now so the skip sees that snapshot
            from backend.util.plex_refresh import refresh_plex_cache_if_stale

            try:
                refresh_plex_cache_if_stale(db, self.full_config, self.logger, enabled)
            except Exception as e:
                self.logger.warning(
                    f"Plex refresh before the unchanged-upload check failed ({e}); "
                    "a new library copy may wait for the next run.",
                    exc_info=True,
                )
        indexes: List[PlexMediaIndex] = []
        for name in enabled:
            index = upload_index(db, name)
            if index is not None:
                indexes.append(index)
        return indexes

    @staticmethod
    def _current_targets(row: dict, lib_indexes: List[PlexMediaIndex]) -> List[Dict]:
        """Plex entries the uploader would target for ``row`` on every enabled instance; [] (no block on the skip) when it resolves nowhere."""
        return [entry for index in lib_indexes for entry in index.resolve_row(row)[0]]

    def _is_unchanged_upload(
        self, row: dict, lib_indexes: List[PlexMediaIndex]
    ) -> bool:
        """Plex path: the source is unchanged since an upload that reached every targeted server library and Plex item."""
        cfg = self.config
        if getattr(cfg, "apply_method", "kometa") != "plex":
            return False
        if not getattr(cfg, "skip_unchanged_uploads", True):
            return False
        stored = row.get("source_file_hash")
        record = parse_items(row.get("uploaded_items"))
        if not stored or not record:
            return False
        items = library_items(self._current_targets(row, lib_indexes))
        # A server library not reached yet, or a re-matched or re-added item, owes it.
        if not set(items) <= set(record) or moved(record, items):
            return False
        src = row.get("original_file")
        if not src:
            return False
        current = file_sha256(src)
        return bool(current) and current == stored

    def _needs_staging(self, row: dict, db: ChubDB) -> bool:
        """True when the staged file is missing, stale or not the match's."""
        current = row.get("renamed_file")
        if not current or not os.path.exists(current):
            return True
        cfg = self.config
        if staged_from_elsewhere(row, cfg.action_type, self._scan_plan, db):
            return True
        # Plex uploads read through a link; border replacerr's full pass replaces links itself.
        kometa_reads = getattr(cfg, "apply_method", "kometa") != "plex" and not cfg.run_border_replacerr
        if kometa_reads and stale_link(current, cfg.action_type):
            return True
        expected = self._staged_dest(row)
        stale_path = bool(expected) and os.path.normpath(current) != os.path.normpath(
            expected
        )
        # Here staged_source is the match's own file, gone, or unrecorded.
        return stale_path or (
            kometa_reads
            and source_updated(
                row.get("staged_source"), current, row.get("staged_source_mtime")
            )
        )

    def _moved_source(self, row: dict) -> Optional[str]:
        """Under move, the file staged last time once its source is gone: the only copy left to stage from."""
        if not self._carries_moves():
            return None
        # No staged path: a failed op on a stale row clears it after another writer's move landed, so adopt
        # the file at the staged path. _staged_dest is None without a recorded source: nothing of its own to carry.
        staged = row.get("renamed_file") or self._staged_dest(row)
        if not staged or not os.path.isfile(staged):
            return None
        return None if self._has_source(row) else staged

    def _kept_source(self, item: dict, db: ChubDB) -> Optional[str]:
        """The staged file of a gone poster ``item`` keeps: staged from it again."""
        kept = kept_gone(item, self.config.action_type, self._scan_plan, db)
        if kept:
            # So _record_staged keeps the gone poster as staged_source.
            item["original_file"] = item["staged_source"]
        return kept

    def _carries_moves(self) -> bool:
        """Under move, dry runs too; border_replacerr places its own posters."""
        config = self.config
        return config.action_type == "move" and not config.run_border_replacerr

    @staticmethod
    def _has_source(row: dict) -> bool:
        """True while the row's recorded source is on disk."""
        src = row.get("original_file") or row.get("file")
        return bool(src) and os.path.lexists(src)

    def _rows_in_scope(self, db: ChubDB) -> list:
        """Configured instances' media rows, then plex_scope's collection rows."""
        rows = [
            row
            for instance_name in self.config.instances
            if isinstance(instance_name, str)
            for row in db.media.get_by_instance(instance_name)
        ]
        for scope in self.config.plex_scope or []:
            if not scope.match_collections:
                continue
            libs = list(
                scope.library_names or []
            ) or db.collection.get_library_names_for_instance(scope.instance)
            for library_name in libs:
                rows.extend(
                    db.collection.get_by_instance_and_library(
                        scope.instance, library_name
                    )
                )
        return rows

    def covers(self, row: dict, kind: str) -> bool:
        """True when a run places the poster of ``row``, a "media" or "collection"."""
        config = self.config
        if config.run_border_replacerr and config.apply_method != "plex":
            if row.get("renamed_file"):
                return True  # its border pass reads every matched row
        # Mirrors _rows_in_scope.
        instance = row.get("instance_name")
        if kind != "collection":
            return instance in self.config.instances
        return any(
            scope.match_collections
            and scope.instance == instance
            and (
                not scope.library_names
                or row.get("library_name") in scope.library_names
            )
            for scope in self.config.plex_scope or []
        )

    def _with_carried_files(
        self, rows: list
    ) -> List[Tuple[dict, Optional[str], bool]]:
        """Rows with their _moved_source if unmatched, or a sibling's to adopt, and whether they adopt it."""
        carried = [
            None if row.get("matched") else self._moved_source(row) for row in rows
        ]
        if not self._carries_moves():
            return [(row, carry, False) for row, carry in zip(rows, carried)]
        wanting = {
            i: MediaCache.media_identity(row)
            for i, (row, carry) in enumerate(zip(rows, carried))
            if not (row.get("matched") or carry or self._has_source(row))
        }
        siblings = self._placed_siblings(rows, carried, set(wanting.values()))
        adopted, rest = [], []
        for i, (row, carry) in enumerate(zip(rows, carried)):
            hit = siblings.get(wanting.get(i, ""))
            if not hit:
                rest.append((row, carry, False))
                continue
            # As if staged at the sibling's file (cache write: _adopted_source).
            row["_adopted_over"] = row.get("original_file")
            row["renamed_file"], row["original_file"] = hit
            adopted.append((row, hit[0], True))
        # Adopters first: a sibling restaged later this run moves the file they copy.
        return adopted + rest

    def _placed_siblings(
        self, rows: list, carried: list, keys: Set[str]
    ) -> Dict[str, Tuple[str, str]]:
        """Per identity in keys, a moved file its row records and that row's source."""
        siblings: Dict[str, Tuple[str, str]] = {}
        if not keys:
            return siblings
        for row, carry in zip(rows, carried):
            if (key := MediaCache.media_identity(row)) not in keys:
                continue
            # A user-confirmed row keeps matched=1 after its source is moved.
            own = self._moved_source(row) if row.get("matched") else carry
            # Only a file its row records: _carry_action copies it, never moves it away.
            if own and own == row.get("renamed_file"):
                source = row.get("original_file") or row.get("file")
                siblings.setdefault(key, (own, source))
        return siblings

    def _remove_superseded(self, previous: Optional[str], new_file_path: str, db: ChubDB) -> None:
        """Drop the file an asset was staged to before it moved (e.g. a folder rename): Kometa ignores it and the orphan pass spares its id."""
        config = self.config
        if config.dry_run or config.run_border_replacerr:
            return
        remove_superseded(previous, new_file_path, config.destination_dir, self.logger, db.records_placed_path)

    def _in_place(self, file: str, dest: str) -> bool:
        """True when ``dest`` holds ``file`` already."""
        try:
            return os.path.lexists(dest) and already_in_place(
                file, dest, self.config.action_type
            )
        except OSError as e:
            self.logger.warning(f"Cannot compare files: {e}")
            return False

    def _lands_on_pick(self, item: dict, dest: str, db: ChubDB) -> bool:
        """Kometa apply: True when ``item`` is no pick and a pick records ``dest``."""
        if item.get("user_confirmed"):
            return False
        plex = getattr(self.config, "apply_method", "kometa") == "plex"
        if plex or not db.records_pick(dest):
            return False
        self.logger.debug(
            f"↳ poster for {item.get('title')} lands on a picked file,"
            " keeping the pick"
        )
        return True

    def _made_dir(self, dest_dir: str) -> bool:
        """False, counted as a failed rename, when ``dest_dir`` cannot be created."""
        config = self.config
        # Border Replacerr writes the poster, and makes its folder.
        if os.path.exists(dest_dir) or config.dry_run or config.run_border_replacerr:
            return True
        try:
            os.makedirs(dest_dir)
        except OSError as e:
            self._rename_failed(
                self.logger.error, f"Failed to create directory {dest_dir}: {e}"
            )
            return False
        return True

    def _held_items(self, db: ChubDB) -> Dict[str, dict]:
        """Plex apply: the Plex items a pick holds against the other rows sent there, with the pick."""
        return picked_items(db) if self._staging_dir else {}

    def _dry_run_leaves(self, *paths: Optional[str]) -> bool:
        """True in a dry run while a file sits at any of ``paths``: it records none."""
        return self.config.dry_run and any(p and os.path.lexists(p) for p in paths)

    def _release_held(
        self, item: dict, previous: Optional[str], new: str, db: ChubDB
    ) -> None:
        """A pick leaving ``previous``: the rows it held there restage their own."""
        picked = previous and item.get("user_confirmed")
        if picked and not removing_takes(previous, new):
            db.unstage_path(previous)

    def _carry_action(
        self, source: str, dest: str, moved: Optional[str], db: ChubDB
    ) -> str:
        """Copy, not move, while ``moved`` is recorded or this run needs ``source``."""
        if self.config.action_type != "move":
            return self.config.action_type
        if moved:
            # _record_staged has moved our row off ``moved`` already.
            shared = db.records_placed_path(moved)
        else:
            shared = bool(self._dests_left(source) - {dest})
        return "copy" if shared else "move"

    def _rename_failed(self, log: Callable[[str], None], message: str) -> None:
        """Log why one poster was not staged, and count it for the Run Summary."""
        log(message)
        self._rename_failures += 1

    @staticmethod
    def _adopted_source(item: dict, db: ChubDB) -> Optional[str]:
        """An adopter's new source, unless a poster pick replaced it this run."""
        if "_adopted_over" not in item:
            return None  # update() leaves the row's own source as it is
        rows = db.collection if item.get("asset_type") == "collection" else db.media
        now = (rows.get_by_id(item.get("id")) or {}).get("original_file")
        return item.get("original_file") if now == item["_adopted_over"] else None

    def _record_staged(self, item: dict, db: ChubDB, new_file_path: str) -> None:
        """Save ``item``'s staged path and source, plus media history on a real run."""
        asset_type = item.get("asset_type")
        original_file = self._adopted_source(item, db)
        source = item.get("original_file") or item.get("file")
        if asset_type == "collection":
            db.collection.update(
                title=item.get("title"),
                year=item.get("year"),
                library_name=item.get("library_name"),
                instance_name=item.get("instance_name"),
                matched_value=None,
                original_file=original_file,
                renamed_file=new_file_path,
                staged_source=source,
                staged_source_mtime=source_mtime(source),
                id=item.get("id"),
            )
        else:
            history_json = None
            if not self.config.dry_run:
                history_json = self._append_rename_history(
                    item.get("rename_history"), source, new_file_path
                )
            db.media.update(
                asset_type=asset_type,
                title=item.get("title"),
                year=item.get("year"),
                instance_name=item.get("instance_name"),
                matched_value=None,
                season_number=item.get("season_number"),
                original_file=original_file,
                renamed_file=new_file_path,
                staged_source=source,
                staged_source_mtime=source_mtime(source),
                rename_history=history_json,
                id=item.get("id"),
            )
            if asset_type in MUSIC_SOURCES and not self.config.dry_run:
                # The file goes over the online picture: what Plex shows then is not a pick of the user's.
                db.music_art.forget(item.get("musicbrainz_id") or "")

    def rename_file(self, item: dict, db: ChubDB) -> Optional[dict]:
        asset_type = item.get("asset_type")
        moved = self._moved_source(item) or self._kept_source(item, db)
        source = item.get("original_file") or item.get("file")
        file = moved or source
        folder = item.get("folder", item.get("media_folder", "")) or ""
        # Plex collections have no on-disk folder, so collections_cache.folder is
        # empty — which previously produced a nameless ".jpg" (flat) or a generic
        # "poster.jpg" at the destination root. Kometa names a collection's asset
        # by its title, so fall back to the (path-sanitised) collection title.
        if asset_type == "collection" and not folder:
            folder = illegal_chars_regex.sub("", item.get("title") or "").strip()
        file_name = os.path.basename(file)
        config = self.config
        # Where this asset was staged on the previous run (may be a stale path
        # under an old folder name); used to clean up after a folder rename.
        previous_renamed = item.get("renamed_file")
        # Not staged until it lands: the poster picker reads this after any early return below.
        item["renamed_file"] = None

        # _staged_dest() is the single source of truth for the destination
        # (shared with _needs_staging so a renamed media folder gets re-queued
        # rather than skipped); rename_file only adds the side effects below —
        # the path-traversal guard and directory creation. The per-type naming
        # (poster / SeasonNN / "<Artist> - <Album>") lives in _staged_dest().
        new_file_path = self._staged_dest(item)
        if not new_file_path:
            return None
        new_file_name = os.path.basename(new_file_path)
        dest_dir = os.path.dirname(new_file_path)

        if config.asset_folders:
            # Prevent path traversal
            real_dest = os.path.realpath(dest_dir)
            real_base = os.path.realpath(config.destination_dir)
            if not real_dest.startswith(real_base + os.sep) and real_dest != real_base:
                self._rename_failed(
                    self.logger.warning,
                    f"Path traversal detected for folder '{folder}', skipping",
                )
                return None
        if (config.asset_folders or self._staging_dir) and not self._made_dir(dest_dir):
            return None

        held = self._lands_on_pick(item, new_file_path, db)
        if held and previous_renamed:
            return None  # keeps its own staged file and record while the pick holds
        item["renamed_file"] = new_file_path

        if not self._dry_run_leaves(previous_renamed, new_file_path):
            self._record_staged(item, db, new_file_path)

        messages = []
        file_ops_enabled = not config.run_border_replacerr

        placed = not (held or self._in_place(file, new_file_path))
        if placed:
            if file_name != new_file_name:
                messages.append(f"{file_name} -renamed-> {new_file_name}")
            elif not config.print_only_renames:
                messages.append(f"{file_name} -not-renamed-> {new_file_name}")
            if (
                file_ops_enabled
                and not config.dry_run
                and not self.process_file(
                    file,
                    new_file_path,
                    self._carry_action(source, new_file_path, moved, db),
                )
            ):
                self._rename_failed(
                    self.logger.warning,
                    f"File operation failed for {file} -> {new_file_path}",
                )
                # What is there is not this file: un-stage it so the next run retries;
                # a poster staged from its staged path keeps it, the only copy left.
                item["renamed_file"] = moved
                table = db.collection if asset_type == "collection" else db.media
                table.set_renamed_file(item.get("id"), moved)
                return None
        self._dests_left(source).discard(new_file_path)

        # Now that the asset is staged at its current path, drop any copy left
        # behind at the previous path (folder-rename self-cleanup).
        if file_ops_enabled and not config.dry_run:
            self._release_held(item, previous_renamed, new_file_path, db)
            self._remove_superseded(previous_renamed, new_file_path, db)

        if placed:
            return {
                "title": item.get("title"),
                "year": item.get("year"),
                "folder": folder,
                "messages": messages,
                "season_number": item.get("season_number"),
                "artist": item.get("parent_title"),
                "asset_type": asset_type,
                "id": item.get("id"),
                "file": new_file_path,
            }
        return None

    def get_matched_assets(self, db: ChubDB) -> list:
        matched_assets = []
        skipped_unchanged = 0
        lib_indexes: List[PlexMediaIndex] = []
        if getattr(self.config, "apply_method", "kometa") == "plex" and getattr(
            self.config, "skip_unchanged_uploads", True
        ):
            lib_indexes = self._build_upload_lib_indexes(db)

        held = self._held_items(db)
        held_back = 0
        rows = with_picks(self._rows_in_scope(db), held)
        for row in self._to_stage(self._without_online(rows), db):
            if pick_over(row, held):
                held_back += 1
                continue
            if self._is_unchanged_upload(row, lib_indexes):
                skipped_unchanged += 1
                if not self.config.dry_run:
                    self._note_uploaded_items(db, row, lib_indexes)
                continue
            matched_assets.append(row)
        if skipped_unchanged:
            self.logger.info(
                f"Skipped {skipped_unchanged} unchanged poster(s) already applied "
                "to Plex (source unchanged since last upload)"
            )
        if held_back:
            self.logger.info(
                f"Did not upload {held_back} poster(s): another row for the same"
                " Plex item has a picked poster"
            )
        return matched_assets

    def _without_online(self, rows: List[dict]) -> List[dict]:
        """``rows`` but for the artists and albums an online picture goes before, one picked since the pass included."""
        return [
            row
            for row in rows
            if row.get("asset_type") not in MUSIC_SOURCES
            or not (row["picked_url"] or row["id"] in self._online)
        ]

    def _note_uploaded_items(
        self, db: ChubDB, row: dict, lib_indexes: List[PlexMediaIndex]
    ) -> None:
        """Note the Plex items a skipped poster sits on."""
        current = library_items(self._current_targets(row, lib_indexes))
        noted = after_skip(current, parse_items(row.get("uploaded_items")))
        if noted is None:
            return
        if row.get("asset_type") != "collection":
            db.media.set_uploaded_items(row["id"], noted)
            return
        # A collections_cache id: db.media would write an unrelated row.
        db.collection.update(
            title=row.get("title"),
            year=row.get("year"),
            library_name=row.get("library_name"),
            instance_name=row.get("instance_name"),
            id=row["id"],
            uploaded_items=noted,
        )

    def _to_stage(self, rows: List[dict], db: ChubDB) -> Iterator[dict]:
        """Those of ``rows`` to stage this run; on a real run the others settle (_settle)."""
        for row, carry, adopted in self._with_carried_files(rows):
            # A moved poster's row goes unmatched once its source is gone, but its file still follows the destination.
            if (row.get("matched") or carry) and self._needs_staging(row, db):
                yield row
            elif not self.config.dry_run:
                self._settle(row, adopted, db)

    def _settle(self, row: dict, adopted: bool, db: ChubDB) -> None:
        """Record an adoption already at its destination, else the source mtime."""
        if adopted:
            self._record_staged(row, db, row["renamed_file"])
        else:
            note_source_mtime(row, db)

    def _settle_episode_cards(self, db: Any) -> None:
        """CardLeftovers for this run; a fault skips only it, as in the side passes."""
        try:
            cards = CardLeftovers(
                self.config,
                self.full_config.instances.plex,
                db,
                self.logger,
                self._current_targets,
                self._carries_moves(),
            ).run(self._rows_in_scope(db))
        except Exception as exc:
            self.logger.warning(f"Episode cards skipped: {exc}")
            self._run_summary.cards_skipped(exc)
            return
        self._run_summary.cards(cards)

    # The media rows an online picture goes before, whose files stay out of this run.
    _online: Set[int] = frozenset()

    def _asks_online(self, db: ChubDB) -> bool:
        """Whether a run has a Lidarr, and an online source or picked picture for its music."""
        return self._music_in_scope() and (
            self.config.asks_online() or db.media.has_online_pick()
        )

    def place_music_art(
        self, db: ChubDB, only: Optional[Set[int]] = None
    ) -> MusicUploader:
        """Online pictures for the artists and albums, or ``only`` these rows'."""
        music = MusicUploader(
            db, self.logger, self.is_cancelled, self.config, self._scan_plan()
        )
        try:
            music.place(with_picks(self._rows_in_scope(db), self._held_items(db)), only)
        except Exception as exc:  # as in the side passes: the run goes on
            self.logger.warning(f"Online music art stopped: {exc}")
            music.error = exc
        self._online = music.claimed
        if not self.config.dry_run:
            self._take_out_outranked(music, db)
        if music.counts["failed"]:
            failed = plural(music.counts["failed"], "online music picture")
            self.logger.error(f"{failed} failed, see the warnings above")
        return music

    def _take_out_outranked(self, music: MusicUploader, db: ChubDB) -> None:
        """Un-stage the files online pictures went before; a fault leaves the rest to the next run."""
        try:
            moved_from = self._scan_plan() if self._carries_moves() else None
            withdraw(music.outranked, db, self.config, self.logger, moved_from)
        except Exception as exc:
            self.logger.warning(
                f"Taking out files that online pictures went before stopped: {exc}"
            )
            music.error = music.error or exc

    # The scanned drives' episode cards; None in a run that places none.
    _cards: Optional[List[dict]] = None

    def _place_episode_cards(
        self, db: ChubDB, only: Optional[Set[int]] = None
    ) -> List[CardPass]:
        """Every show's cards, or ``only`` these rows'; with the option off, those CHUB put anywhere come out."""
        plex, off = self.config.apply_method == "plex", not self.config.episode_cards
        passes: List[Union[CardUploader, CardPlacer]] = []
        if plex or off:
            passes.append(
                CardUploader(
                    db, self.logger, self.is_cancelled, only is not None, self.config
                )
            )
        if off or not plex:
            passes.append(
                CardPlacer(
                    self._kometa_config or self.config,
                    self.full_config.instances.sonarr,
                    db,
                    self.logger,
                    self._put_file,
                    self.is_cancelled,
                )
            )
        for cards in passes:  # a fault skips only that pass
            try:
                if off:
                    cards.clear_all()
                else:
                    cards.place(self._rows_in_scope(db), self._cards or [], only)
            except Exception as exc:
                self.logger.warning(f"Episode cards for {cards.goes_to} stopped: {exc}")
                cards.error = exc
            # One ERROR for them all: each can be a failure notification.
            if cards.counts["failed"]:
                failed = plural(cards.counts["failed"], "episode card")
                self.logger.error(f"{failed} failed, see the warnings above")
        return passes

    def _run_match_quality_pass(self, db: ChubDB) -> None:
        """Automatic refinement after matching: fuzzy near-miss flagging
        (local, always) plus TMDB id verification + AKA hydration (only when a
        TMDB apikey is configured). Failures never abort the run.
        """
        try:
            from backend.util.config import load_config
            from backend.util.tmdb import run_match_quality

            tmdb_cfg = load_config().tmdb
            summary = run_match_quality(db, tmdb_cfg, self.logger)
            if any(summary.values()):
                self.logger.info(
                    "Match-quality pass: "
                    f"{summary.get('fuzzy_flagged', 0)} fuzzy-flagged, "
                    f"{summary.get('id_mismatches', 0)} id mismatches, "
                    f"{summary.get('akas_hydrated', 0)} AKA-hydrated "
                    f"({summary.get('verified', 0)} ids verified)"
                )
        except Exception as exc:
            self.logger.warning(f"Match-quality pass skipped: {exc}")

    def _link_tmdb_collections(self, db: ChubDB) -> None:
        """Link unmatched collections to their TMDB collection; never aborts the run."""
        try:
            from backend.util.config import load_config
            from backend.util.tmdb import link_unmatched_collections

            link_unmatched_collections(db, load_config().tmdb, self.logger)
        except Exception as exc:
            self.logger.warning(f"TMDB collection links skipped: {exc}")

    # Rename_files reports across _MATCH_PROGRESS_CEILING_PCT..100. Update
    # less frequently than match — this phase is much shorter (only matched
    # assets, not the full media list).
    _RENAME_PROGRESS_EVERY = 100
    # Posters rename_files could not stage this run; read by the Run Summary.
    _rename_failures = 0
    # Per source, the destinations it has yet to reach; None outside _sources_in_use.
    _pending_dests: Optional[Dict[str, Set[str]]] = None
    # The Plex apply path's temp dir while apply_staging runs, else None.
    _staging_dir: Optional[str] = None
    # The settings apply_staging replaced: where Kometa's cards are.
    _kometa_config: Any = None

    def rename_files(self, db: ChubDB, progress_ceiling: int = 100) -> tuple:
        output: Dict[str, List[Dict[str, Any]]] = {
            "collection": [],
            "movie": [],
            "show": [],
            "artist": [],
            "album": [],
        }
        manifest = {"media_cache": [], "collections_cache": []}
        self._rename_failures = 0
        matched_assets = self.get_matched_assets(db=db)

        if matched_assets:
            self.logger.info("Renaming assets please wait...")
            total = len(matched_assets)
            rename_span = progress_ceiling - self._MATCH_PROGRESS_CEILING_PCT
            with (
                self._kept_sources_batch(),
                self._sources_in_use(matched_assets),
                progress(
                    matched_assets,
                    desc="Renaming assets",
                    total=total,
                    unit="assets",
                    logger=self.logger,
                ) as bar,
            ):
                for idx, item in enumerate(bar, 1):
                    if self.is_cancelled():
                        break
                    result = self.rename_file(item=item, db=db)
                    if result:
                        output.setdefault(item.get("asset_type", "movie"), []).append(
                            result
                        )

                    if item.get("asset_type") == "collection":
                        manifest["collections_cache"].append(item.get("id"))
                    else:
                        manifest["media_cache"].append(item.get("id"))

                    if idx % self._RENAME_PROGRESS_EVERY == 0 and idx != total:
                        self._report_progress(
                            self._MATCH_PROGRESS_CEILING_PCT
                            + int(idx / total * rename_span)
                        )
        # Pin at the rename ceiling (100 unless a post-rename phase like
        # asset_renamerr reserved the tail). The job_processor pins 100 on
        # completion, so the bar still lands exactly at done.
        self._report_progress(progress_ceiling)
        return output, manifest

    @staticmethod
    def _build_plex_notify_output(upload_result: Optional[dict]) -> dict:
        """The posters this run uploaded, for the notification: never the staged ones, which Plex may have or refuse."""
        out: Dict[str, List[Dict[str, Any]]] = {
            "collection": [],
            "movie": [],
            "show": [],
            "artist": [],
            "album": [],
        }
        payload = (upload_result or {}).get("payload") or {}
        for up in as_list(payload.get("uploaded")):
            asset_type = up.get("asset_type") or "movie"
            out.setdefault(asset_type, []).append(
                {
                    "title": up.get("title"),
                    "year": up.get("year"),
                    "season_number": up.get("season_number"),
                    "artist": up.get("artist"),
                    "in_plex": True,
                }
            )
        return out

    @staticmethod
    def _plex_notification(upload_result: Optional[dict], placed: List[dict]) -> dict:
        """The uploaded posters and what the side passes ``placed``, or one line on why there are none, and each server that failed as a whole."""
        output = PosterRenamerr._build_plex_notify_output(upload_result)
        add_placed(output, placed)
        errors = server_errors(upload_result)
        result = upload_result or {}
        if result.get("error_code") == "UPLOAD_EXCEPTION":
            errors.append(result["message"])
        payload = result.get("payload") or {}
        failed, absent = payload.get("unsent", 0), payload.get("not_in_plex", 0)
        if not any(output.values()):
            if failed or errors:
                why = "."
            elif absent:
                why = f" ({absent} {'has' if absent == 1 else 'have'} no match in Plex)."
            elif result.get("success"):
                why = " (nothing changed)."
            else:
                why = f" — {upload_skip_reason(upload_result)}"
                output["skipped"] = True
            output["empty_text"] = f"No posters were uploaded{why}"
        output["failed"] = failed
        output["server_errors"] = errors
        return output

    @staticmethod
    def _kometa_notification(output: dict, border_counts: Optional[dict]) -> dict:
        """The placed posters, or one line that names the ones only Border Replacerr touched, and its failures."""
        counts = border_counts or {}
        written = written_posters(output, counts)
        told = {**written, "failed": counts.get("failed", 0)}
        redone = counts.get("replaced", 0) + counts.get("removed", 0)
        if redone and not any(written.values()):
            told["empty_text"] = f"No new posters this run; Border Replacerr updated {redone}."
            told["redone"] = redone
        return told

    def _music_in_scope(self) -> bool:
        """Whether this run's instances can yield artist/album rows at all.

        Music media comes from Lidarr, so without a Lidarr instance the artist
        and album sections can only ever print "No artists to rename".
        """
        lidarr = getattr(getattr(self.full_config, "instances", None), "lidarr", None)
        return any(name in (lidarr or {}) for name in (self.config.instances or []))

    def _output_sections(self, output: Dict[str, List[Dict[str, Any]]]) -> List[str]:
        """The rename output's sections, in the order handle_output prints them."""
        # Never hide a section that actually has rows — the scope check only
        # suppresses the empty music headers on a Lidarr-less setup.
        music_scope = self._music_in_scope()
        return ["collection", "movie", "show"] + [
            t for t in ("artist", "album") if music_scope or output.get(t)
        ]

    def _rename_counts(self, output: Dict[str, List[Dict[str, Any]]]) -> Dict[str, int]:
        """Items per section with a line in the rename tables; a show counts once however many posters it got."""
        counts = {}
        for kind in self._output_sections(output):
            listed = [a for a in output.get(kind, []) if a.get("messages")]
            counts[kind] = len({_show_key(a) for a in listed}) if kind == "show" else len(listed)
        return counts

    def handle_output(self, output: Dict[str, List[Dict[str, Any]]]):
        headers = {
            "collection": "Collection",
            "movie": "Movie",
            "show": "Show",
            "artist": "Artist",
            "album": "Album",
        }
        for asset_type in self._output_sections(output):
            # Without messages: placed under its own name, with print_only_renames on.
            assets = [a for a in output.get(asset_type, []) if a.get("messages")]
            header = f"{headers.get(asset_type, asset_type.capitalize())}s"
            self.logger.info(create_table([[header]]))

            if not assets:
                # `header` is already plural (e.g. 'Shows'), don't double the s.
                self.logger.info(f"No {header.lower()} to rename\n")
                continue

            if asset_type == "show":
                grouped = {}
                for asset in assets:
                    key = _show_key(asset)
                    grouped.setdefault(key, []).extend(asset.get("messages", []))

                for (title, year, folder), messages in grouped.items():
                    display = f"{title} ({year})" if year else f"{title}"
                    self.logger.info(display)
                    for msg in messages:
                        self.logger.info(f"\t{msg}")
                    self.logger.info("")

            else:
                for asset in assets:
                    title = asset.get("title") or ""
                    year = asset.get("year")
                    display = f"{title} ({year})" if year else f"{title}"
                    self.logger.info(display)
                    for msg in asset.get("messages", []):
                        self.logger.info(f"\t{msg}")
                    self.logger.info("")

    @staticmethod
    def _classify_asset_record(record: dict, show_posters: dict) -> str:
        # Music records are pre-classified by the builder (artist/album) — the
        # show/movie/collection heuristics below don't apply to them.
        if record.get("music_kind"):
            return record["music_kind"]
        if marks_show(record):
            return "show"

        key = (record.get("normalized_title"), record.get("year"))
        if (
            record.get("year") is not None
            and key in show_posters
            and not PosterRenamerr._contradicts_id_hits(record, show_posters[key])
        ):
            return "show"

        # An IMDb id means it's a movie missing its year, not a collection.
        if record.get("year") is None and not record.get("imdb_id"):
            return "collection"

        return "movie"

    def _build_gdrive_style_map(self) -> dict:
        """
        Map normalized gdrive `location` -> style prefix from its `name`.

        e.g. config entry name="CL2K Solen", location="/kometa/posters/CL2K/Solen"
        -> {"/kometa/posters/CL2K/Solen": "CL2K"}. Used at scan time to
        stamp each poster_cache row with the curator style it came from.
        """
        full_config = getattr(self, "full_config", None)
        sync_cfg = getattr(full_config, "sync_gdrive", None)
        drive_map = build_drive_map(getattr(sync_cfg, "gdrive_list", None))
        return {
            loc: style for loc, name in drive_map.items() if (style := style_of(name))
        }

    @staticmethod
    def _resolve_style_for_path(path: str, style_map: dict) -> Optional[str]:
        """Return the style of the longest gdrive_list location that is an
        ancestor of `path`. None if no entry matches."""
        return resolve_drive_for_path(path, style_map)

    def _get_assets_files(
        self,
        source_dir: str,
        priority: int = 0,
        include_assets: bool = False,
        search_only: int = 0,
        music: bool = False,
        cards: Optional[List[dict]] = None,
    ):
        """Parse source_dir's images: assets only with include_assets, cards into ``cards``."""
        style_map = self._build_gdrive_style_map()
        asset_records = []
        for root, dirs, files in os.walk(source_dir):
            dirs.sort(key=str.lower)
            style = self._resolve_style_for_path(root, style_map)
            for fname in sorted(files, key=str.lower):
                if not fname.lower().endswith(ASSET_IMAGE_EXTENSIONS):
                    continue
                record = build_asset_record(
                    fname,
                    root,
                    style=style,
                    priority=priority,
                    search_only=search_only,
                    music_root=source_dir if music else None,
                )
                kind = record.get("image_type")
                # Episode cards are neither posters nor assets: keep them out.
                if kind == "card" and cards is not None:
                    cards.append(record)
                if kind == "card" or (not include_assets and kind != "poster"):
                    continue
                asset_records.append(record)

        classify_asset_records(asset_records)
        return asset_records

    # Asset count between merge-phase progress heartbeats. At ~150 assets/sec
    # on cold-cache rebuilds this yields one line every ~15-30 seconds, which
    # is a useful "still working" signal without flooding the log.
    _MERGE_PROGRESS_EVERY = 2500

    # merge_assets is the longest phase of a poster_renamerr run. Report
    # job progress across _SYNC_PROGRESS_CEILING_PCT..PROGRESS_CEILING_PCT
    # so the Jobs page UI doesn't sit at 10% for the entire scan. Remaining
    # 50%+ of the progress bar covers the matching + writeback phases.
    _MERGE_PROGRESS_CEILING_PCT = 50

    def merge_assets(self, source_dirs: List[str], db: ChubDB):
        # CONTRACT: source_dirs bottom-wins priority.
        # Each asset's `priority` is its source_dir's 0-based index in
        # this list. Top of list = 0, bottom = len-1. Higher value wins
        # in the match-phase queries (see poster_cache.py CONTRACT block).
        # If the priority stamp is removed or the iteration order is
        # randomized, tests/test_poster_renamerr.py::test_source_dirs_bottom_wins
        # will fail. Don't change without reading that test first.
        start_time = datetime.now()
        self.logger.info("Gathering all the posters, please wait...")
        source_dirs = source_dirs or self._scan_source_dirs()

        # Plan the progress curve: count total assets across all source_dirs
        # up front so each per-asset write contributes a proportional slice.
        # The dir-walk to count is fast (no DB ops) and lets us update job
        # progress smoothly instead of in big steps per source_dir.
        # Music source dirs (custom artist/album art) are scanned with the
        # music classifier appended after the regular dirs so their bottom-wins
        # priority is highest. They feed the same poster_cache.
        scan_plan = self._scan_plan(source_dirs)
        self._cards = [] if self.config.episode_cards else None

        per_dir_assets = []
        total_all = 0
        for idx, (source_dir, is_music) in enumerate(scan_plan):
            if self.is_cancelled():
                break
            assets = self._get_assets_files(
                source_dir,
                priority=idx,
                include_assets=getattr(self.config, "run_asset_renamerr", False),
                music=is_music,
                cards=self._cards,
            )
            per_dir_assets.append((source_dir, assets))
            total_all += len(assets)

        processed_all = 0
        for source_dir, assets in per_dir_assets:
            if self.is_cancelled():
                break
            if not assets:
                self.logger.warning(f"No assets found in '{source_dir}'")
                continue

            total = len(assets)
            self.logger.info(f"Processing {total} assets from '{source_dir}'")

            # The cache mirrors disk 1:1: one row per file in source_dirs.
            # db.poster.clear() ran before this merge, and the UNIQUE
            # constraint on (..., file) prevents duplicate-path inserts,
            # so we just upsert each parsed file as-is. No title-based
            # dedup (which previously wiped distinct shows sharing a
            # normalized title, e.g. The Traitors UK vs AU) and no
            # ID backfill from other rows (a row's fields should reflect
            # only what its own filename/folder yielded; ID inference
            # belongs in the match-to-media phase, not here).
            #
            # Writes are buffered and flushed via bulk_upsert at each
            # heartbeat boundary: one transaction per batch instead of a
            # fresh connection + commit(fsync) per row. merge_assets is the
            # longest phase of a run, so this is the dominant write-path win.
            batch: List[dict] = []
            for idx, asset in enumerate(assets, 1):
                batch.append(asset)
                processed_all += 1
                if idx % self._MERGE_PROGRESS_EVERY == 0 and idx != total:
                    db.poster.bulk_upsert(batch)
                    batch = []
                    self.logger.heartbeat(f"  Merged {idx} / {total} assets")
                    if total_all > 0:
                        merge_span = (
                            self._MERGE_PROGRESS_CEILING_PCT
                            - self._SYNC_PROGRESS_CEILING_PCT
                        )
                        self._report_progress(
                            self._SYNC_PROGRESS_CEILING_PCT
                            + int(processed_all / total_all * merge_span)
                        )
            if batch:
                db.poster.bulk_upsert(batch)

            self.logger.info(f"Finished merging {total} assets from '{source_dir}'")
        # Pin progress at the ceiling once all source_dirs are scanned so
        # subsequent phases visibly resume from a stable known point.
        self._report_progress(self._MERGE_PROGRESS_CEILING_PCT)

        duration = datetime.now() - start_time
        hours, remainder = divmod(duration.total_seconds(), 3600)
        minutes, seconds = divmod(remainder, 60)
        formatted_duration = f"{int(hours)}h {int(minutes)}m {int(seconds)}s"
        self.logger.info(f"Merge run time: {formatted_duration}")

    def _scan_plan(
        self, source_dirs: Optional[List[str]] = None
    ) -> List[Tuple[str, bool]]:
        """Each dir merge_assets scans, music or not; its index is its priority."""
        dirs = self._scan_source_dirs() if source_dirs is None else source_dirs
        music_dirs = list(getattr(self.config, "music_source_dirs", []) or [])
        return [(d, False) for d in dirs] + [(d, True) for d in music_dirs]

    def _gdrive_match_locations(self) -> List[str]:
        """gdrive_list locations folded into poster matching — every drive
        except those flagged `search_only` (browse-only "Extras" drives).

        Typically all GDrives are match sources, so they're included by default
        with no per-drive config; the rare browse-only drive opts out via the
        search_only flag."""
        full_config = getattr(self, "full_config", None)
        sync_cfg = getattr(full_config, "sync_gdrive", None)
        gdrive_list = getattr(sync_cfg, "gdrive_list", None) or []
        out: List[str] = []
        for entry in gdrive_list:
            loc = (getattr(entry, "location", "") or "").strip()
            if loc and not getattr(entry, "search_only", False):
                out.append(loc)
        return out

    def _scan_source_dirs(self) -> List[str]:
        """Directories poster_renamerr scans AND matches: the configured local
        source_dirs plus every matchable gdrive_list location, deduped by
        realpath (first occurrence wins).

        A drive already listed in source_dirs keeps its position (and its
        bottom-wins priority); auto-included drives append after, so a GDrive
        contributor drive wins over a plain local fallback dir — the usual
        intent. See the GDrive-as-source design."""
        ordered = list(getattr(self.config, "source_dirs", []) or [])
        ordered += self._gdrive_match_locations()
        seen: set = set()
        out: List[str] = []
        for d in ordered:
            if not d:
                continue
            rp = os.path.realpath(d).rstrip("/")
            if rp in seen:
                continue
            seen.add(rp)
            out.append(d)
        return out

    def _matchable_source_dirs(self) -> List[str]:
        """Realpath'd dirs that own *matchable* rows — poster_renamerr's scan
        set (local source_dirs + matchable gdrive locations) plus
        asset_renamerr's source_dirs. A gdrive_list folder under any of these is
        already indexed by a renamer scan and is excluded from the search-only
        gdrive pass."""
        full_config = getattr(self, "full_config", None)
        ar_cfg = getattr(full_config, "asset_renamerr", None)
        covered = self._scan_source_dirs() + list(
            getattr(ar_cfg, "source_dirs", []) or []
        )
        seen: set = set()
        out: List[str] = []
        for sd in covered:
            if not sd:
                continue
            rp = os.path.realpath(sd).rstrip("/")
            if rp not in seen:
                seen.add(rp)
                out.append(rp)
        return out

    def read_unchained_artwork(self, db: ChubDB, under: Optional[str] = None) -> None:
        """Put back the artwork a rebuild left out: Asset Renamerr on its own schedule may be matching it."""
        if getattr(self.config, "run_asset_renamerr", False) or self.is_cancelled():
            return
        from backend.modules.asset_renamerr import AssetRenamerr
        from backend.util.config import module_is_disabled

        if module_is_disabled("asset_renamerr"):
            return

        AssetRenamerr(logger=self.logger).scan_local_sources(db, under)

    def merge_gdrive_search_index(self, db: ChubDB):
        """Index gdrive_list locations that aren't a renamer source_dir into
        poster_cache as SEARCH-ONLY rows.

        These assets (e.g. an "Extras" drive the user downloads but hasn't
        wired into poster_renamerr/asset_renamerr) become findable in Assets
        Search across ALL image types, while ``search_only=1`` keeps them out
        of poster matching/apply (see poster_cache.py match-phase queries).
        Folders already owned by a source_dir are skipped — whole-location when
        the gdrive folder is/under a source_dir, and per-file when a source_dir
        nests under the gdrive folder — so the matchable rows merge_assets just
        wrote are never shadowed.
        """
        full_config = getattr(self, "full_config", None)
        sync_cfg = getattr(full_config, "sync_gdrive", None)
        gdrive_list = getattr(sync_cfg, "gdrive_list", None) or []
        if not gdrive_list:
            return

        owned = self._matchable_source_dirs()

        def _is_owned(path: str) -> bool:
            rp = os.path.realpath(path).rstrip("/")
            return any(rp == sd or rp.startswith(sd + os.sep) for sd in owned)

        indexed = 0
        for entry in gdrive_list:
            loc = (getattr(entry, "location", "") or "").strip()
            if not loc or not os.path.isdir(loc) or _is_owned(loc):
                continue
            # include_assets=True: Assets Search wants every local image type
            # (posters AND logos/backgrounds/squareart), independent of whether
            # Asset Renamerr is enabled.
            assets = self._get_assets_files(
                loc, priority=0, include_assets=True, search_only=1
            )
            # Drop assets owned by a nested source_dir, then batch the rest.
            to_index = [a for a in assets if not _is_owned(a["file"])]
            if to_index:
                db.poster.bulk_upsert(to_index)
                indexed += len(to_index)
        if indexed:
            self.logger.info(
                f"Indexed {indexed} search-only asset(s) from gdrive_list "
                "locations outside source_dirs"
            )

    def _orphan_pass_scan_roots(self) -> List[str]:
        """The directories the post-rename orphan-asset pass walks.

        CONTRACT: destination_dir only. source_dirs are deliberately
        OUT OF SCOPE — they're either (a) gdrive-synced (any deleted
        file gets re-downloaded on the next sync, producing pure
        delete/restore churn) or (b) user-owned personal folders
        whose contents CHUB has no authority to remove. The only
        directory CHUB owns the lifecycle of is destination_dir, so
        that's the only place orphan cleanup acts.

        If a future refactor re-adds source_dirs here, the test
        tests/test_poster_renamerr.py::test_orphan_pass_scan_roots_excludes_source_dirs
        will fail. Read that test and the rationale above before
        "fixing" it — this scoping is the contract, not a bug.
        """
        return [self.config.destination_dir] if self.config.destination_dir else []

    def run_border_replacerr(
        self,
        manifest: Optional[dict],
        progress_window=None,
        process_all=False,
        manifest_only=False,
    ):
        from backend.modules.border_replacerr import BorderReplacerr

        if process_all:
            self.logger.debug(
                "\nRunning border replacerr (full-library pass — re-bordering "
                "all matched media and collections, including already-moved "
                "posters; manifest counts are not representative).\n"
            )
        else:
            self.logger.debug(
                "\nRunning border replacerr:\n"
                f"  Media assets to process: {len(manifest.get('media_cache', []))}\n"
                f"  Collection assets to process: {len(manifest.get('collections_cache', []))}\n"
                f"  Total assets to process: {len(manifest.get('media_cache', [])) + len(manifest.get('collections_cache', []))}\n"
            )

        border = BorderReplacerr(logger=self.logger)
        # Drive the parent bar's reserved slice as posters complete.
        if progress_window is not None:
            border.set_job_context(
                getattr(self, "_job_id", None), getattr(self, "_job_db", None)
            )
            border.set_progress_window(*progress_window)
        counts = border.run(manifest, process_all=process_all, manifest_only=manifest_only)

        self.logger.info("Finished running border_replacerr.")
        return counts

    @staticmethod
    def _rows_now(db: ChubDB, items: List[dict]) -> Iterator[dict]:
        """The rows of ``items`` as they are now: a job waits for minutes, and a poster may be picked meanwhile."""
        for item in items:
            table = db.collection if item.get("asset_type") == "collection" else db.media
            row = table.get_by_id(item.get("id"))
            if row:
                yield row

    def _matched_now(self, db: ChubDB, items: List[dict]) -> List[dict]:
        """The rows of ``items`` that have a poster, or in their place the pick another instance has for the same Plex item."""
        log = self.logger.get_adapter("POSTER_ADHOC")
        held, matched = self._held_items(db), []
        for row in self._rows_now(db, items):
            pick = pick_over(row, held)
            if pick and not pick.get("picked_url") and not self._has_source(pick):
                warn_pick_gone(pick, "poster", pick.get("original_file"), log)
                continue
            if pick:
                log.info(
                    f"{pick.get('title')}: using the poster picked on"
                    f" {pick.get('instance_name')}, for the same Plex item"
                )
                row = pick
            if row.get("matched"):
                matched.append(row)
        return matched

    def run_poster_rename_adhoc(self, media_items: List[dict]) -> dict:
        """
        Process specific media items directly.
        This is the method for webhook/API processing.

        Args:
            media_items: List of media items to process

        Returns:
            dict: Processing results with renamed files and manifest
        """
        log = self.logger.get_adapter("POSTER_ADHOC")

        if not media_items:
            return {"success": False, "message": "No media items provided"}

        try:
            with ChubDB(logger=self.logger) as db:
                self.ensure_destination_dir()

                # Clear and rebuild poster cache for current session. The lock
                # spans clear+rebuild+match: a concurrent clear (second webhook
                # worker or the scheduled run) must not empty the cache while
                # this run's per-item match reads it (see _POSTER_CACHE_REBUILD_LOCK).
                with _POSTER_CACHE_REBUILD_LOCK:
                    db.poster.clear()
                    self.merge_assets(source_dirs=self._scan_source_dirs(), db=db)
                    # Index gdrive_list folders outside source_dirs as
                    # search-only so Assets Search covers all local assets.
                    self.merge_gdrive_search_index(db)
                    self.read_unchained_artwork(db)
                    for row in self._rows_now(db, media_items):
                        self.match_item(row, db, row.get("asset_type") == "collection")

                output = {
                    "collection": [],
                    "movie": [],
                    "show": [],
                    "artist": [],
                    "album": [],
                }
                manifest = {"media_cache": [], "collections_cache": []}
                ids = {row["id"] for row in media_items if row.get("id")}
                music: List[MusicUploader] = []
                if self._asks_online(db) and any(
                    row.get("asset_type") in MUSIC_SOURCES for row in media_items
                ):
                    music = [self.place_music_art(db, ids)]
                # One worker at a time writes files: two imports can share a poster.
                with _POSTER_CACHE_REBUILD_LOCK, self._kept_sources_batch():
                    matched = self._matched_now(db, media_items)
                    for item in self._without_online(matched):
                        # A border makes a placed poster differ from its source: only one not placed before is new.
                        new = not self.config.run_border_replacerr or self._needs_staging(item, db)
                        rename_result = self.rename_file(item=item, db=db)
                        if rename_result:
                            rename_result["new"] = new
                            asset_type = item.get("asset_type", "movie")
                            output.setdefault(asset_type, []).append(rename_result)
                            of_plex = asset_type == "collection"
                            kind = "collections_cache" if of_plex else "media_cache"
                            manifest[kind].append(item["id"])

                renamed = sum(len(items) for items in output.values())
                cards: List[CardPass] = []
                if self._cards is not None:
                    cards = self._place_episode_cards(db, only=ids)
                passes = [*music, *cards]

                log.info(
                    f"Processed {len(media_items)} media items, {len(matched)} matched"
                )

                # No notification here: poster_jobs._handle_post_rename_actions sends the
                # one, after the upload; a second here doubled every webhook's.
                return {
                    "success": True,
                    "output": output,
                    "manifest": manifest,
                    "placed": [item for side in passes for item in side.output],
                    "cards_wanted": sorted(set().union(*(c.wanted for c in cards))),
                    "cards_unlisted": sorted(
                        {card for each in cards for card in each.unlisted}
                    ),
                    "music_unlisted": sorted(
                        {server for each in music for server in each.unlisted}
                    ),
                    "notes": [note for side in passes for note in side.notes()],
                    "message": f"Successfully processed {len(matched)}/{len(media_items)} items",
                    "stats": {
                        "total_items": len(media_items),
                        "matched_items": len(matched),
                        "renamed_items": renamed,
                    },
                }

        except Exception as e:
            log.error(f"Error during adhoc poster rename: {e}", exc_info=True)
            return {
                "success": False,
                "message": failure_text("Poster rename", e),
            }

    def run(self):
        """Full scheduled run; PosterRenamerrConfig.apply_method says where matched posters go."""
        apply_method = getattr(self.config, "apply_method", "kometa")
        self._run_summary = RunSummary()
        failure: Optional[BaseException] = None
        try:
            # On the plex path this redirects output to a temp staging dir and
            # cleans it up on exit; on the kometa path it's a no-op.
            with self.apply_staging(), ChubDB(logger=self.logger) as db:
                if self.config.log_level == "debug":
                    print_settings(self.logger, self.config)

                self.ensure_destination_dir()
                if self.config.run_asset_renamerr:
                    from backend.modules.asset_renamerr import AssetRenamerr

                    # Before any poster lands, so an asset folder CHUB cannot write stops the run first.
                    AssetRenamerr(logger=self.logger).ensure_destination_writable()

                if self.config.dry_run:
                    self.logger.info(
                        create_table([["Dry Run"], ["NO CHANGES WILL BE MADE"]])
                    )

                # Declare the pipeline phases this run will execute (gated by
                # config) so the Jobs page shows each sub-step and its timing.
                phase_plan = []
                if self.config.sync_posters:
                    phase_plan.append("sync_gdrive")
                phase_plan += [
                    "merge cache",
                    "arr/collections sync",
                    "match",
                    "match-quality",
                    "tmdb collections",
                    *(["online music art"] if self._asks_online(db) else []),
                    "rename",
                    "episode cards",
                ]
                if self.config.report_unmatched_assets:
                    phase_plan.append("unmatched report")
                if apply_method == "kometa" and self.config.clean_orphan_assets:
                    phase_plan.append("orphan cleanup")
                if self.config.run_border_replacerr:
                    phase_plan.append("border_replacerr")
                if apply_method == "plex":
                    phase_plan.append("plex upload")
                if self.config.run_asset_renamerr:
                    phase_plan.append("asset_renamerr")
                phase_plan.append("poster sizes")
                self._declare_phases(phase_plan)

                if self.config.sync_posters:
                    with self._phase("sync_gdrive"):
                        self.sync_posters()
                else:
                    self.sync_posters()

                # Serialized against the webhook adhoc rebuild (see
                # _POSTER_CACHE_REBUILD_LOCK) so a clear can't wipe rows the
                # other path just inserted.
                with self._phase("merge cache"), _POSTER_CACHE_REBUILD_LOCK:
                    self.logger.info("Clearing poster cache for rebuild")
                    db.poster.clear()
                    self.merge_assets(source_dirs=self._scan_source_dirs(), db=db)
                    # Index gdrive_list folders outside source_dirs as
                    # search-only so Assets Search covers all local assets.
                    self.merge_gdrive_search_index(db)
                    self.read_unchained_artwork(db)
                    db.poster.prune_dimensions()
                    # Refresh planner stats before the match phase reads them.
                    db.poster.analyze()
                from backend.util.connector import build_instance_map

                with self._phase("arr/collections sync"):
                    connector = Connector(
                        db=db,
                        logger=self.logger,
                        instance_map=build_instance_map(self.config),
                    )
                    arr_results = connector.update_arr_database()
                    connector.update_collections_database()
                self._run_summary.arr(arr_results)

                # matching reads poster_cache per item; hold the rebuild lock so
                # a webhook clear() can't wipe it mid-match.
                with self._phase("match"), _POSTER_CACHE_REBUILD_LOCK:
                    match_counts = self.match_assets_to_media(db=db)
                self._run_summary.matching(match_counts)
                with self._phase("match-quality"):
                    self._run_match_quality_pass(db)
                with self._phase("tmdb collections"):
                    self._link_tmdb_collections(db)
                placed: List[dict] = []
                if self._asks_online(db):
                    with self._phase("online music art"):
                        music = self.place_music_art(db)
                    self._run_summary.music_art(music, self.config.dry_run)
                    placed += music.output
                # Post-rename tail allocation. rename always runs (small slice);
                # the heavy tail phases (border, asset) split the remainder so the
                # bar keeps advancing through them instead of pinning early. No
                # tail phase => rename runs the bar to 100 as before.
                _heavy = []
                if self.config.run_border_replacerr:
                    _heavy.append("border")
                if self.config.run_asset_renamerr:
                    _heavy.append("asset")
                rename_ceiling = 92 if _heavy else 100
                tail_windows: Dict[str, Tuple[int, int]] = {}
                if _heavy:
                    _span = (100 - rename_ceiling) / len(_heavy)
                    for _i, _name in enumerate(_heavy):
                        tail_windows[_name] = (
                            int(rename_ceiling + _i * _span),
                            int(rename_ceiling + (_i + 1) * _span),
                        )
                    # The last phase ends exactly at 100.
                    _last = _heavy[-1]
                    tail_windows[_last] = (tail_windows[_last][0], 100)
                with self._phase("rename"):
                    output, manifest = self.rename_files(
                        db, progress_ceiling=rename_ceiling
                    )
                self._run_summary.renames(self._rename_counts(output), self._rename_failures)
                with self._phase("episode cards"):
                    self._settle_episode_cards(db)
                    passes = self._place_episode_cards(db)
                    placed += [show for cards in passes for show in cards.output]
                    add_placed(output, placed)
                    for cards in passes:
                        self._run_summary.cards_placed(
                            cards, self.config.episode_cards, self.config.dry_run
                        )

                if self.config.report_unmatched_assets:
                    from backend.modules.unmatched_assets import UnmatchedAssets

                    with self._phase("unmatched report"):
                        unmatched_reporter = UnmatchedAssets(logger=self.logger)
                        with ChubDB(logger=self.logger) as unmatched_db:
                            unmatched_reporter.print_stats(unmatched_db)

                # Orphan cleanup walks the on-disk destination_dir, so it only
                # applies to the kometa path (the plex path keeps no files).
                if apply_method == "kometa" and self.config.clean_orphan_assets:
                    from backend.modules.asset_passes import run_orphan_assets_pass

                    with self._phase("orphan cleanup"):
                        cleanarr_logger = Logger(self.config.log_level, "cleanarr")
                        allowed_roots = self._orphan_pass_scan_roots()
                        # In dry-run, force report mode regardless of configured
                        # action — never delete during a dry-run. Otherwise defer
                        # to Poster Cleanarr's mode so a single setting governs
                        # both the standalone Cleanarr run and Renamerr's
                        # post-rename orphan pass (mirrors how Renamerr triggers
                        # Border Replacerr — downstream module owns its policy).
                        cleanarr_cfg = getattr(
                            self.full_config, "poster_cleanarr", None
                        )
                        mode = (
                            "report"
                            if self.config.dry_run
                            else (
                                getattr(cleanarr_cfg, "orphan_assets_mode", "report")
                                or "report"
                            )
                        )
                        instance_names = list(self.config.instances) + [
                            s.instance for s in (self.config.plex_scope or [])
                        ]
                        orphans = run_orphan_assets_pass(
                            db=db,
                            instances=instance_names,
                            asset_dirs=allowed_roots,
                            mode=mode,
                            logger=cleanarr_logger,
                            include_collections=True,
                            ignore_titles=list(
                                getattr(cleanarr_cfg, "orphan_ignore_titles", []) or []
                            ),
                            is_cancelled=self.is_cancelled,
                        )
                    self._run_summary.orphans(orphans)

                border_counts = None
                if self.config.run_border_replacerr:
                    with self._phase("border_replacerr"):
                        # kometa: full-library pass so a border-settings change
                        # re-borders the on-disk destination. plex: manifest
                        # subset ONLY — staged files are transient and only
                        # manifest assets upload; a full pass would re-encode
                        # Layer-A-skipped posters into dead temp paths from
                        # prior runs (leaking recreated dirs) for nothing.
                        border_counts = self.run_border_replacerr(
                            manifest,
                            progress_window=tail_windows.get("border"),
                            process_all=(apply_method != "plex"),
                            manifest_only=(apply_method == "plex"),
                        )
                    self._run_summary.border(border_counts)

                # The user's files go to Plex only on the "plex" path, and there only to servers
                # with add_posters. The notification below reads the result, not the staged set.
                upload_result: Optional[Dict[str, Any]] = None
                if apply_method == "plex":
                    with self._phase("plex upload"):
                        upload_result = PosterUploader(
                            db, self.logger, manifest, config=self.config
                        ).run()
                    self._run_summary.upload(upload_result)

                # Posters are reported before the chained asset step, so its failure can't drop them.
                # Every successful run notifies; one where nothing happened goes
                # out as "Nothing to report".
                # kometa: the rename output IS the outcome (files written for
                # Kometa), notify from it as before. plex: notify ONLY the
                # posters the uploader genuinely pushed — staged-but-skipped
                # and failed posters stay in the logs, so re-flow retries
                # can't spam the notification every schedule. When nothing
                # uploaded, a one-line heartbeat replaces the poster list.
                if any(output.values()):
                    self.handle_output(output)
                notify_output: Dict[str, Any] = self._kometa_notification(output, border_counts)
                if apply_method == "plex":
                    # A border that failed left no staged file, so the uploader counts it.
                    notify_output = self._plex_notification(upload_result, placed)
                failed = notify_output.get("failed", 0) + self._rename_failures
                steps = self._run_summary.failed_steps()
                notify_output = {**notify_output, "failed": failed, "failed_steps": steps}
                manager = NotificationManager(
                    self.full_config, self.logger, module_name="poster_renamerr"
                )
                manager.send_notification(notify_output)

                # Chained asset types reuse this run's gdrive sync, merge_assets scan and
                # media/Plex snapshot, so nothing is fetched twice. See AssetRenamerr.
                if self.config.run_asset_renamerr:
                    with self._phase("asset_renamerr"):
                        self.logger.info("Running asset_renamerr")
                        # Built here, not at the probe: asset settings saved during the poster pass apply.
                        asset_module = AssetRenamerr(logger=self.logger)
                        # Drives the reserved tail of the parent's progress bar; no-op without a job.
                        asset_module.set_job_context(
                            getattr(self, "_job_id", None),
                            getattr(self, "_job_db", None),
                        )
                        asset_module.set_progress_window(*tail_windows["asset"])
                        asset_output = asset_module.match_and_apply_assets(db)
                        # Same summary a standalone run prints; without it the
                        # chained path emits nothing above DEBUG.
                        asset_module.handle_output(asset_output)
                        self.logger.info("Finished running asset_renamerr")
                    self._run_summary.assets(asset_output)
                    # Notify under asset_renamerr so its own notification config
                    # governs (mirrors how each chained module owns its policy).
                    NotificationManager(
                        asset_module.full_config, self.logger, module_name="asset_renamerr"
                    ).send_notification(asset_module.notification(asset_output))

                # Last, so a first fill of every poster never delays the apply.
                from backend.util.poster_dimensions import refresh_poster_dimensions

                with self._phase("poster sizes"):
                    refresh_poster_dimensions(db, self.logger, self.is_cancelled)

        except KeyboardInterrupt as e:
            failure = e
            self.logger.info("Keyboard Interrupt detected. Exiting...")
            return
        except Exception as e:
            failure = e
            self.logger.error(f"\n\nAn error occurred: {e}\n", exc_info=True)
            # Propagate so the run is recorded as failed, as sync_gdrive does.
            raise
        finally:
            # Mark any declared-but-unreached phases skipped (e.g. an early
            # failure) so the Jobs timeline doesn't leave them stuck pending.
            self._finalize_phases()
            self._log_run_summary(failure)
            self.logger.log_outro()

    def _log_run_summary(self, failure: Optional[BaseException]) -> None:
        """Log the Run Summary; a fault here is a warning, never raised over the run's own error."""
        try:
            self._run_summary.log(
                self.logger,
                failure,
                self.phase_failure,
                self.is_cancelled(),
                dry_run=bool(self.config.dry_run),
            )
        except Exception as e:
            self.logger.warning(f"Could not log the run summary: {e}")
        finally:
            # Drop the failed phase's traceback and frames with the run.
            self.phase_failure = None
