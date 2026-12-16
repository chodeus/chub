# modules/asset_renamerr.py

import json
import os
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.util.base_module import ChubModule
from backend.modules.asset_moves import AssetMoves
from backend.util.connector import Connector
from backend.util.constants import ASSET_IMAGE_EXTENSIONS, illegal_chars_regex
from backend.util.database import ChubDB
from backend.util.helper import create_table, print_settings
from backend.util.logger import Logger
from backend.util.notification import NotificationManager
from backend.util.plex import PlexClient
from backend.util.plex_identity import item_identity, moved, parse_items
from backend.util.public_error import PublicError, failure_text
from backend.util.fanart import FanartClient
from backend.util.release_readiness import is_release_ready
from backend.util.path_safety import resolve_folder
from backend.util.file_ops import (
    copy_into_place,
    link_into_place,
    move_into_place,
    remove_superseded,
    stale_link,
    symlink_into_place,
)
from backend.util.writable import (
    WriteRefused,
    destination_refused,
    ensure_writable_dir,
    log_kept_sources,
    log_refusals,
    note_kept_source,
)

# The additional (non-poster) asset types this module manages. Banner is
# deliberately absent: Plex has no banner upload API and Kometa does not read
# banners from asset directories, so there is no path to apply one. ` - Banner`
# files are still *recognized* by asset_type_regex (so they're classified as
# banners and ignored, not mis-parsed as posters) but are never processed here.
ALL_ASSET_TYPES = ["logo", "squareart", "background"]

# image_type -> PlexClient method for the direct-upload path. Banner has no
# entry: plexapi exposes no uploadBanner.
IMAGE_TYPE_TO_PLEX_METHOD = {
    "logo": "upload_logo",
    "squareart": "upload_square_art",
    "background": "upload_art",
}

# image_type -> Kometa asset-name stem. "square" is its first-choice name,
# read since Kometa 2.4.5; seasons take background only (see the media loop).
IMAGE_TYPE_TO_KOMETA_NAME = {
    "logo": "logo",
    "background": "background",
    "squareart": "square",
}


def apply_capability(image_type: str, apply_method: str) -> Tuple[bool, str]:
    """Whether (image_type, apply_method) is actually applicable.

    Capability matrix (Plex API + Kometa asset directories):
        logo/background/squareart → plex ✓ / kometa ✓ (squareart needs Kometa 2.4.5+)

    Season level is narrower than this — see the media loop's carve-outs.
    (Banner is not a processable type — see ALL_ASSET_TYPES — but the generic
    branches below still return False for it defensively.)
    """
    if apply_method == "plex":
        if image_type in IMAGE_TYPE_TO_PLEX_METHOD:
            return True, ""
        return False, f"{image_type} is not uploadable to Plex directly"
    # kometa
    if image_type in IMAGE_TYPE_TO_KOMETA_NAME:
        return True, ""
    return False, (
        f"{image_type} is not read from Kometa asset directories "
        "(use apply method 'plex')"
    )


# image_type -> the key returned by FanartClient.get_images(). squareart and
# banner are absent from fanart.tv, so those types only ever resolve from local
# files even when "fanart" is a configured source.
FANART_IMAGE_KEY = {
    "logo": "logo",
    "background": "background",
}


class NoAssetWritten(PublicError):
    """Every asset the run tried was refused by its destination, so the job must not report success."""

    public = "no asset could be written"


class AssetRenamerr(ChubModule):
    """Apply additional Plex asset types — logo, square art, background —
    to matched media. (Banner is intentionally unsupported: Plex has no banner
    upload API and Kometa does not read banners from asset directories.)

    Reuses poster_renamerr's scan/match machinery (assets live in poster_cache
    tagged with image_type) and PlexClient/FanartClient. Images come from an
    ordered ``sources`` preference (local g-drive files and/or fanart.tv; first
    hit wins) and are applied either directly to Plex (uploadLogo/uploadSquareArt/
    uploadArt) or renamed into a Kometa assets directory.

    The core, ``match_and_apply_assets``, is callable two ways:
      - standalone via ``run()`` (does its own gdrive sync + scan + media load);
      - chained from poster_renamerr (``run_asset_renamerr``), which has already
        synced gdrive, scanned source_dirs into poster_cache (image_type-aware),
        and populated media_cache — so no second sync/scan/fetch is incurred.
    """

    # Report Jobs-page progress every N media items during match_and_apply.
    _PROGRESS_EVERY = 25

    def __init__(self, logger: Optional[Logger] = None) -> None:
        super().__init__(logger=logger)
        self._plex_clients: Dict[str, Optional[PlexClient]] = {}

    # ----- config helpers -------------------------------------------------

    def _active_asset_types(self) -> List[str]:
        configured = self.config.asset_types or ALL_ASSET_TYPES
        return [t for t in ALL_ASSET_TYPES if t in configured]

    def _sources(self) -> List[str]:
        """Ordered source preference (first match wins). Defaults to local."""
        return [
            s for s in (self.config.sources or ["local"]) if s in ("local", "fanart")
        ]

    def _enabled_plex_instances(self) -> List[Tuple[str, List[str]]]:
        """(instance_name, library_names) for each Plex entry that opted in.

        Mirrors poster_renamerr: only Plex instances whose per-instance
        ``add_posters`` flag is set receive direct uploads on the "plex" apply
        path. (Existing configs that predate this flag must tick it to keep
        uploading — surfaced in the module's settings UI.)
        """
        out: List[Tuple[str, List[str]]] = []
        for scope in self.config.plex_scope or []:
            if scope.add_posters:
                out.append((scope.instance, list(scope.library_names or [])))
        return out

    # media asset_type -> the Plex library type that can actually hold it.
    # Artists and albums both live in "artist" (music) libraries.
    _PLEX_SECTION_TYPE = {
        "movie": "movie",
        "show": "show",
        "artist": "artist",
        "album": "artist",
    }

    def _get_plex_index(self, db: ChubDB, instance_name: str):
        """Build (once per run, cached) a PlexMediaIndex over this instance's
        plex_media_cache snapshot. Returns None if the cache has no rows for the
        instance (callers then fall back to a live search)."""
        cache = getattr(self, "_plex_index_cache", None)
        if cache is None:
            cache = {}
            self._plex_index_cache = cache
        if instance_name not in cache:
            from backend.util.plex_index import PlexMediaIndex

            rows = db.plex.get_by_instance(instance_name) or []
            cache[instance_name] = PlexMediaIndex(rows) if rows else None
        return cache[instance_name]

    def _index_resolved_targets(
        self, db: ChubDB, instance_name: str, media: dict
    ) -> Optional[List[dict]]:
        """Use the guid-first PlexMediaIndex to return the Plex cache ENTRIES on
        this instance that ACTUALLY hold ``media`` (guid match beats title+year,
        so we upload only where the item exists). Each entry carries the Plex
        ``plex_id`` (ratingKey) plus the Plex-side title/year — so the upload can
        target the exact item by ratingKey instead of re-searching by the *arr
        title, which often differs from Plex's (e.g. Radarr 'Aliens vs Predator:
        Requiem' vs Plex 'AVPR: Aliens vs Predator - Requiem').

        Returns a list of entries (one per library, possibly empty = "not in
        the snapshot"), or None when no snapshot exists; the caller searches
        live in either case.
        """
        index = self._get_plex_index(db, instance_name)
        if index is None:
            return None
        asset_type = media.get("asset_type")
        season_number = media.get("season_number")
        if asset_type == "movie":
            media_type = "movie"
        elif asset_type == "show":
            media_type = "season" if season_number is not None else "show"
        elif asset_type in ("artist", "album"):
            media_type = asset_type
        else:
            return None  # collections resolve via their own instance/library
        entries, _key = index.resolve(
            media, media_type=media_type, season_number=season_number
        )
        # One entry per library (the index lists every copy).
        seen: Set[str] = set()
        out: List[dict] = []
        for e in entries:
            lib = e.get("library_name")
            if lib and lib not in seen:
                seen.add(lib)
                out.append(e)
        return out

    def _resolve_apply_targets(
        self, db: ChubDB, media: dict, is_collection: bool
    ) -> List[Tuple[str, List[dict]]]:
        """(instance, [targets]) the direct apply should upload to, where each
        target is a dict ``{library_name, title, year, plex_id}`` describing how
        to locate the item in that library.

        Collections keep their stored instance/library. For movies/shows, prefer
        the PlexMediaIndex (guid-first) and carry the matched item's Plex
        ``plex_id`` (ratingKey) + Plex title/year — so the upload targets the
        EXACT item by ratingKey rather than re-searching by the *arr title,
        which frequently differs from Plex's (e.g. Radarr 'Aliens vs Predator:
        Requiem' vs Plex 'AVPR: Aliens vs Predator - Requiem'). Fall back
        per-instance to a live type-filtered search (by *arr title, no plex_id)
        when the index has no snapshot or does not hold the item yet. Single
        source of truth for both the upload loop and the per-library
        idempotency key-set, so they can't drift.
        """
        media_title = media.get("title")
        media_year = self._media_year(media)
        if is_collection:
            return [
                (
                    media.get("instance_name"),
                    [
                        {
                            "library_name": media.get("library_name"),
                            "title": media_title,
                            "year": media_year,
                            "plex_id": None,
                        }
                    ],
                )
            ]

        expected = self._PLEX_SECTION_TYPE.get(media.get("asset_type"))
        out: List[Tuple[str, List[dict]]] = []
        for instance_name, opted_libs in self._enabled_plex_instances():
            resolved = self._index_resolved_targets(db, instance_name, media)
            if not resolved:
                # No snapshot, or the snapshot predates this item: live type-filtered search.
                client = self._plex_client_for(instance_name)
                getter = getattr(client, "section_type", None) if client else None
                targets: List[dict] = []
                for lib in opted_libs:
                    if not lib:
                        continue
                    st = getter(lib) if (getter and expected) else None
                    if st is None or st == expected:
                        targets.append(
                            {
                                "library_name": lib,
                                "title": media_title,
                                "year": media_year,
                                "plex_id": None,
                            }
                        )
            else:
                # Index hit: keep entries whose library is opted-in, carrying the
                # Plex ratingKey + Plex title/year (falling back to *arr values
                # only when the cache row omits them).
                opted = {lib for lib in opted_libs if lib}
                targets = [
                    {
                        "library_name": e.get("library_name"),
                        "title": e.get("title") or media_title,
                        "year": (
                            e.get("year")
                            if e.get("year") not in (None, "", "None")
                            else media_year
                        ),
                        "plex_id": e.get("plex_id"),
                        "plex_guid": e.get("plex_guid"),
                    }
                    for e in resolved
                    if not opted or e.get("library_name") in opted
                ]
            if targets:
                out.append((instance_name, targets))
        return out

    def _direct_target_lib_keys(
        self, db: ChubDB, media: dict, is_collection: bool
    ) -> Set[str]:
        """The set of "instance/library" keys a direct apply should cover for
        this item — used both to upload and to decide whether a prior apply is
        still complete (per-library backfill). Resolved via the same index-first
        path as the upload loop so the expected set matches what _apply_direct
        will actually attempt."""
        return set(self._direct_targets(db, media, is_collection))

    def _direct_targets(
        self, db: ChubDB, media: dict, is_collection: bool
    ) -> Dict[str, Optional[str]]:
        """Each "instance/library" a direct apply targets -> its indexed Plex item, or None."""
        keys: Dict[str, Optional[str]] = {}
        for instance_name, targets in self._resolve_apply_targets(
            db, media, is_collection
        ):
            for tgt in targets:
                lib = tgt.get("library_name")
                if lib:
                    keys[f"{instance_name}/{lib}"] = item_identity(tgt)
        return keys

    @staticmethod
    def _rematched(
        prev: Optional[dict], targets: Dict[str, Optional[str]]
    ) -> Set[str]:
        """Libraries whose Plex item was re-matched or re-added since the record."""
        current = {k: v for k, v in targets.items() if v}
        return moved(parse_items((prev or {}).get("applied_items")), current)

    @staticmethod
    def _items_json(
        targets: Dict[str, Optional[str]], libs, recorded: Dict[str, str]
    ) -> Optional[str]:
        """JSON of the Plex item in each of ``libs``: the indexed one, else the one on record."""
        items = {
            k: targets.get(k) or recorded[k]
            for k in libs
            if targets.get(k) or k in recorded
        }
        return json.dumps(items, sort_keys=True) if items else None

    def _note_applied_items(
        self,
        db: ChubDB,
        prev: dict,
        media: dict,
        is_collection: bool,
        key: Tuple[str, int, str],
    ) -> None:
        """Add the indexed Plex items a skipped direct asset sits on to its record."""
        targets = self._direct_targets(db, media, is_collection)
        recorded = parse_items(prev.get("applied_items"))
        # A library out of this run's targets keeps its entry: a skip leaves applied_libraries as it was.
        current = self._items_json(targets, set(targets) | set(recorded), recorded)
        if parse_items(current) != recorded:
            db.media_asset_matches.set_applied_items(*key, current)

    def _plex_client_for(self, instance_name: str) -> Optional[PlexClient]:
        """Build (and cache) a connected PlexClient for an instance, or None."""
        if instance_name in self._plex_clients:
            return self._plex_clients[instance_name]
        plex_cfg = self.full_config.instances.plex.get(instance_name)
        client = None
        if plex_cfg and plex_cfg.url and plex_cfg.api:
            candidate = PlexClient(plex_cfg.url, plex_cfg.api, self.logger)
            if candidate.is_connected():
                client = candidate
            else:
                self.logger.error(
                    f"Failed to connect to Plex instance '{instance_name}'"
                )
                # Don't cache the failure: a blip at the start of a run would
                # otherwise keep the instance dead for the rest of it.
                return None
        self._plex_clients[instance_name] = client
        return client

    # ----- media gathering (mirrors poster_renamerr.match_assets_to_media) -

    def _gather_media(self, db: ChubDB) -> List[dict]:
        from backend.util.connector import gather_media_and_collections

        return gather_media_and_collections(self.config, db)

    @staticmethod
    def _media_year(media: dict) -> Any:
        year = media.get("year")
        try:
            return int(year) if year not in (None, "", "None") else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _kometa_folder(media: dict) -> str:
        """Folder name Kometa expects for this item's assets.

        Prefer the *arr folder basename when present (matches how poster
        assets are foldered); otherwise fall back to "Title (Year)".
        """
        folder = media.get("folder")
        if folder:
            return os.path.basename(str(folder).rstrip("/"))
        title = media.get("title") or ""
        year = AssetRenamerr._media_year(media)
        return f"{title} ({year})" if year else title

    # ----- scan (standalone path only) ------------------------------------

    def _scan_local_sources(self, db: ChubDB) -> None:
        """Scan source_dirs and upsert asset rows (image_type != poster) into
        poster_cache. Standalone path only — when chained from poster_renamerr
        the shared merge_assets scan has already populated these rows.

        Posters (suffix-less files) are intentionally skipped here so this run
        never disturbs the poster rows that poster_renamerr owns. A full
        poster_renamerr run remains the authoritative clear-and-rebuild of the
        shared cache.
        """
        from backend.modules.poster_renamerr import build_asset_record

        active = set(self._active_asset_types())
        regular = self.config.source_dirs or []
        music_dirs = list(getattr(self.config, "music_source_dirs", []) or [])
        scan_plan = [(d, False) for d in regular] + [(d, True) for d in music_dirs]
        for priority, (source_dir, is_music) in enumerate(scan_plan):
            if not source_dir or not os.path.isdir(source_dir):
                self.logger.warning(f"Source dir not found: '{source_dir}'")
                continue
            # Drop stale asset rows for this source_dir before re-inserting.
            deleted = db.poster.delete_asset_rows_by_path_prefix(source_dir)
            self.logger.debug(f"Cleared {deleted} stale asset rows for '{source_dir}'")
            records = []
            for root, dirs, files in os.walk(source_dir):
                dirs.sort(key=str.lower)
                for fname in sorted(files, key=str.lower):
                    if not fname.lower().endswith(ASSET_IMAGE_EXTENSIONS):
                        continue
                    record = build_asset_record(
                        fname,
                        root,
                        priority=priority,
                        music_root=source_dir if is_music else None,
                    )
                    if record.get("image_type") in active:
                        # classify asset_type per-record; music records are
                        # pre-classified (artist/album) by the builder.
                        record["asset_type"] = self._classify(record)
                        records.append(record)
            # Batch the upserts: one transaction per chunk, not per row.
            count = db.poster.bulk_upsert(records)
            self.logger.info(f"Scanned {count} asset files from '{source_dir}'")

    @staticmethod
    def _classify(record: dict) -> str:
        if record.get("music_kind"):
            return record["music_kind"]
        if record.get("season_number") is not None or record.get("tvdb_id"):
            return "show"
        # Mirrors poster_renamerr._classify_asset_record — keep the two in step.
        if record.get("year") is None and not record.get("imdb_id"):
            return "collection"
        return "movie"

    # ----- source resolution ----------------------------------------------

    def _resolve_source(
        self,
        media: dict,
        db: ChubDB,
        image_type: str,
        is_collection: bool,
        fanart_client: Optional[FanartClient],
        conn=None,
        moves: Optional[AssetMoves] = None,
    ) -> Optional[Tuple[str, Optional[str], Optional[str]]]:
        """Resolve one (media, image_type) to an image, honouring the ordered
        ``sources`` preference. Returns ``(source, file, url)`` for the first
        source that yields one, or None.

        ``conn`` (optional) is a reused read-only poster_cache connection — the
        loop passes one so the per-item candidate lookups don't each open a
        fresh connection.
        """
        for source in self._sources():
            if source == "local":
                path = self._local_file(
                    media, db, image_type, is_collection, conn, moves
                )
                if path:
                    return ("local", path, None)
            elif source == "fanart":
                fanart_key = FANART_IMAGE_KEY.get(image_type)
                # fanart has no squareart/banner; collections aren't supported.
                if not fanart_key or is_collection or not fanart_client:
                    continue
                images = fanart_client.get_images(
                    media, language=self.config.tmdb_language
                )
                url = (images or {}).get(fanart_key)
                if url:
                    return ("fanart", None, url)
        return None

    @staticmethod
    def _local_file(
        media: dict,
        db: ChubDB,
        image_type: str,
        is_collection: bool,
        conn,
        moves: Optional[AssetMoves] = None,
    ) -> Optional[str]:
        """Best match on disk or moved this run; a gone root keeps its cached rows."""
        from backend.modules.poster_renamerr import PosterRenamerr

        found = PosterRenamerr.find_asset_candidate(
            media, db, image_type=image_type, is_collection=is_collection, conn=conn
        )
        for cand in found.get("matched_candidates") or []:
            file = cand.get("file")
            if file and os.path.isfile(file):
                return file
            went = moves.went(file) if moves and file else None
            if went:
                return went
        return None

    # ----- apply ----------------------------------------------------------

    @staticmethod
    def _picked_since(
        db: ChubDB,
        conn: sqlite3.Connection,
        target_kind: str,
        target_id: int,
        image_type: str,
        locked: Optional[dict],
    ) -> bool:
        """True when the user has picked this asset, or re-picked another file, since ``locked`` was read."""
        now = db.media_asset_matches.get_one(target_kind, target_id, image_type, conn=conn) or {}
        if not now.get("user_confirmed"):
            return False
        if not (locked and locked.get("user_confirmed")):
            return True
        return now.get("matched_file") != locked.get("matched_file")

    def _already_applied(
        self,
        db: ChubDB,
        prev: Optional[dict],
        apply_method: str,
        source: str,
        file: Optional[str],
        url: Optional[str],
        src_mtime: Optional[float],
        media: Optional[dict] = None,
        is_collection: bool = False,
        image_type: Optional[str] = None,
    ) -> bool:
        """True when this asset was already applied with the same source and the
        source hasn't changed — so we can skip re-applying it. Never skip on a
        dry run (we still want the would-do report).

        ``prev`` is the preloaded media_asset_matches row for this
        (target, image_type), or None — looked up from the run's applied_map so
        this is a per-item DB read no longer.
        """
        if self.config.dry_run:
            return False
        recorded = self._recorded_libraries(
            prev, apply_method, source, file, url, src_mtime
        )
        if recorded is None:
            return False
        # Kometa: the placed entry must still be there (a link need not resolve), be no link the File Action
        # stopped placing, and, when a run can place it, sit where it lands now.
        if apply_method == "kometa":
            applied_path = prev.get("applied_path")
            if not applied_path or not os.path.lexists(applied_path):
                return False
            if stale_link(applied_path, self.config.action_type):
                return False
            if media is not None and image_type and not self._at_current_target(media, image_type, applied_path):
                return False
        # For the plex path, only skip if EVERY currently-targeted library
        # already received it; otherwise re-apply so a newly-added or
        # previously-failed library copy gets backfilled (mirrors the poster
        # uploaded_libraries logic), and while each library's Plex item is the one it reached.
        if apply_method == "plex" and media is not None:
            targets = self._direct_targets(db, media, is_collection)
            if not set(targets).issubset(recorded) or self._rematched(prev, targets):
                return False
        return True

    def _recorded_libraries(
        self,
        prev: Optional[dict],
        apply_method: str,
        source: str,
        file: Optional[str],
        url: Optional[str],
        src_mtime: Optional[float],
    ) -> Optional[Set[str]]:
        """Libraries an earlier apply of this same, unchanged source reached; None if there was none."""
        if not prev or prev.get("match_status") != "applied":
            return None
        if prev.get("applied_method") != apply_method or prev.get("source") != source:
            return None
        if source == "fanart":
            same = bool(url) and prev.get("matched_url") == url
        else:  # local: same file + unchanged mtime
            same = (
                bool(file)
                and prev.get("matched_file") == file
                and prev.get("source_mtime") is not None
                and src_mtime is not None
                and float(prev.get("source_mtime")) == float(src_mtime)
            )
        if not same:
            return None
        try:
            return set(json.loads(prev.get("applied_libraries") or "[]"))
        except (ValueError, TypeError):
            self.logger.debug(
                "Could not parse applied_libraries "
                f"{prev.get('applied_libraries')!r}; treating as unapplied"
            )
            return set()

    def _apply_direct_remaining(
        self,
        db: ChubDB,
        media: dict,
        image_type: str,
        file: Optional[str],
        url: Optional[str],
        is_collection: bool,
        prev: Optional[dict],
        source: str,
        src_mtime: Optional[float],
    ) -> Tuple[bool, str, List[str]]:
        """_apply_direct, skipping libraries this same unchanged source already reached; records the union."""
        targets = self._direct_targets(db, media, is_collection)
        recorded = (
            self._recorded_libraries(prev, "plex", source, file, url, src_mtime) or set()
        )
        gone = self._rematched(prev, targets) & recorded
        if gone:
            label = str(media.get("title"))
            if media.get("season_number") is not None:
                label += f" season {media['season_number']}"
            dry = self.config.dry_run
            self.logger.info(
                f"{'[DRY RUN] ' if dry else ''}'{label}' was re-matched or re-added in Plex "
                f"({', '.join(sorted(gone))}): {'would upload' if dry else 'uploading'} "
                f"its {image_type} again"
            )
        # Only libraries still targeted count: a library dropped from plex_scope must not linger
        done = (recorded & set(targets)) - gone
        applied, detail, new = self._apply_direct(
            db, media, image_type, file, url, is_collection, skip_libs=done
        )
        if not done:
            return applied, detail, new
        libs = sorted(done | set(new))
        # The libraries reached before still hold it, so the asset stays applied
        return True, ", ".join(libs), libs

    def _apply_direct(
        self,
        db: ChubDB,
        media: dict,
        image_type: str,
        file: Optional[str],
        url: Optional[str],
        is_collection: bool,
        skip_libs: Optional[Set[str]] = None,
    ) -> Tuple[bool, str, List[str]]:
        method_name = IMAGE_TYPE_TO_PLEX_METHOD.get(image_type)
        if not method_name:
            return False, "banner is not uploadable via Plex; use Kometa apply", []

        title = media.get("title")
        year = self._media_year(media)
        season_number = media.get("season_number")

        # Index-first (guid-matched, only libraries that actually hold the item);
        # live type-filtered fallback when the snapshot is missing or lacks the item.
        targets = self._resolve_apply_targets(db, media, is_collection)

        # Upload to EVERY matching library, not just the first — an item that
        # lives in both a 1080p and a 4K library should get the asset in both.
        # Each target carries the Plex ratingKey (plex_id) + Plex title/year, so
        # the upload hits the exact item; fall back to the media's own
        # title/year when a target omits them (lazy/no-index path).
        applied_to: List[str] = []
        for instance_name, lib_targets in targets:
            client = self._plex_client_for(instance_name)
            if not client:
                continue
            for tgt in lib_targets:
                lib = tgt.get("library_name")
                if not lib or f"{instance_name}/{lib}" in (skip_libs or ()):
                    continue
                ok = getattr(client, method_name)(
                    lib,
                    tgt.get("title") or title,
                    filepath=file,
                    url=url,
                    year=(tgt.get("year") if tgt.get("year") is not None else year),
                    is_collection=is_collection,
                    season_number=season_number,
                    dry_run=self.config.dry_run,
                    plex_id=tgt.get("plex_id"),
                )
                if ok:
                    applied_to.append(f"{instance_name}/{lib}")
        if applied_to:
            return True, ", ".join(applied_to), applied_to
        return False, "not found in any configured Plex library", []

    def _apply_kometa(
        self,
        media: dict,
        image_type: str,
        source: str,
        file: Optional[str],
        url: Optional[str],
        refusals: Optional[List[WriteRefused]] = None,
        kept_sources: Optional[List[OSError]] = None,
        keep_source: bool = False,
    ) -> Tuple[bool, str]:
        """Place one asset for Kometa by action_type, or by copy with ``keep_source``; ``refusals``/``kept_sources`` collect at DEBUG."""
        # Kometa applies LOCAL files only — fanart art is never downloaded to
        # disk (it's Plex-only, streamed straight to Plex). fanart is already
        # filtered out of the Kometa source set in match_and_apply_assets, so
        # this is a defensive guard.
        if source == "fanart":
            return False, "fanart art is Plex-only and is never downloaded for Kometa"
        src = file
        if not src:
            return False, "no local source file to apply"
        new_path, why = self._kometa_path(media, image_type, src)
        if new_path is None:
            return False, why

        action = "copy" if keep_source else self.config.action_type
        # A move takes a link, never the file it points at; the other actions work on the final file.
        src = resolve_folder(src) if action == "move" else os.path.realpath(src)
        if not self.config.dry_run:
            try:
                os.makedirs(os.path.dirname(new_path), exist_ok=True)
                kept = self._file_op(src, new_path, action)
            except OSError as exc:
                line = f"Asset file op failed for {src} -> {new_path}: {exc}"
                if refusals is not None and destination_refused(exc, new_path):
                    self.logger.debug(line)
                    refusals.append(WriteRefused(new_path, exc))
                else:
                    self.logger.warning(line)
                return False, failure_text("file op", exc)
            if kept is not None:
                note_kept_source(self.logger, kept, kept_sources)
        return True, new_path

    def _drop_superseded(self, db: ChubDB, prev: Optional[dict], new_path: str) -> None:
        """Remove the file ``prev`` placed for Kometa now that ``new_path`` replaces it, unless a row still records it."""
        cfg = self.config
        old = (prev or {}).get("applied_path")
        if cfg.dry_run or cfg.apply_method == "plex" or not old or prev.get("applied_method") != "kometa":
            return
        remove_superseded(old, new_path, cfg.destination_dir, self.logger, db.records_placed_path)

    def _kometa_path(self, media: dict, image_type: str, src: str) -> Tuple[Optional[str], str]:
        """Where a Kometa apply of ``src`` lands, resolved: ``(path, "")``, or ``(None, why not)``."""
        dest_root = self.config.destination_dir
        if not dest_root:
            return None, "no destination_dir configured for Kometa apply"
        ext = os.path.splitext(src)[1] or ".png"
        folder = self._kometa_folder(media)

        # Kometa asset-name stem. Season-level assets on a show use Kometa's
        # "Season##_<stem>" form; only background reaches here at season level.
        stem = IMAGE_TYPE_TO_KOMETA_NAME.get(image_type, image_type)
        season_number = media.get("season_number")
        if media.get("asset_type") == "show" and season_number is not None:
            stem = f"Season{int(season_number):02d}_{stem}"
        elif media.get("asset_type") == "album":
            # Album assets live in the ARTIST's folder, so key them by album
            # title — otherwise every album collides on background.ext.
            album = illegal_chars_regex.sub("", media.get("title") or "").strip()
            if not album:
                return None, "album has no title to name its asset after"
            stem = f"{album}_{stem}"

        if self.config.asset_folders:
            dest_dir = os.path.join(dest_root, folder)
            new_name = f"{stem}{ext}"
        else:
            dest_dir = dest_root
            new_name = f"{folder}_{stem}{ext}"

        # Guard the full path, not dest_dir: `folder` is *arr/Plex data and also feeds new_name when asset_folders is off.
        # Folder resolved, name kept: a link already placed here is replaced, not followed.
        real_base = os.path.realpath(dest_root)
        new_path = resolve_folder(os.path.join(dest_dir, new_name))
        if not new_path.startswith(real_base + os.sep):
            return None, f"path traversal blocked for folder '{folder}'"
        return new_path, ""

    def apply_chosen_asset(
        self,
        db: ChubDB,
        target_kind: str,
        media: dict,
        image_type: str,
        file: str,
    ) -> Tuple[bool, str]:
        """Apply one user-chosen artwork file to a single (media, image_type)
        immediately, the same way a full run would, and lock it.

        Mirrors the poster picker's inline apply (api.posters.apply_match): copy
        to the Kometa destination or upload straight to Plex per the module's
        apply_method, record provenance in media_asset_matches, and set the
        user_confirmed lock so future runs reuse this exact file instead of
        re-resolving. Returns (applied, detail)."""
        is_collection = target_kind == "collection"
        apply_method = self.config.apply_method
        try:
            src_mtime: Optional[float] = os.stat(file).st_mtime
        except OSError as exc:
            self.logger.debug(f"Could not stat chosen asset '{file}': {exc}")
            src_mtime = None

        target_id = media.get("id")
        if target_id is not None:
            # Lock to this file before applying, whatever the outcome: the run loop's mid-run check sees the pick
            # while its file lands, and a failed apply (e.g. Plex briefly unreachable) is retried with this file.
            db.media_asset_matches.set_user_confirmed(
                target_kind, target_id, image_type, True, matched_file=file
            )
        applied_libs: Optional[List[str]] = None
        prev = None
        if apply_method == "plex":
            applied, detail, applied_libs = self._apply_direct(
                db, media, image_type, file, None, is_collection
            )
        else:
            prev = db.media_asset_matches.get_one(target_kind, target_id, image_type) if target_id is not None else None
            applied, detail = self._apply_kometa(media, image_type, "local", file, None)

        if target_id is not None:
            db.media_asset_matches.upsert(
                target_kind=target_kind,
                target_id=target_id,
                image_type=image_type,
                source="local",
                matched_file=file,
                matched_url=None,
                source_mtime=src_mtime,
                applied_method=apply_method,
                applied_path=detail if applied else None,
                applied_libraries=(
                    json.dumps(sorted(applied_libs)) if applied_libs else None
                ),
                applied_items=(
                    self._items_json(
                        self._direct_targets(db, media, is_collection), applied_libs, {}
                    )
                    if applied_libs
                    else None
                ),
                match_status="applied" if applied else "failed",
                detail=detail,
            )
        if applied:
            self._drop_superseded(db, prev, detail)
        return applied, detail

    def _placed_file(self, row: Optional[dict]) -> Optional[str]:
        """The file a match row placed for Kometa, while it is still there (its source may be gone, as after a move)."""
        placed = (row or {}).get("applied_path")
        if self.config.apply_method == "kometa" and placed and os.path.exists(placed):
            return placed
        return None

    @staticmethod
    def _never_applies(media: dict, image_type: str, apply_method: str) -> bool:
        """True for art no provider has (season/album logos) or Kometa never reads."""
        show = media.get("asset_type") == "show"
        season = show and media.get("season_number") is not None
        if image_type == "logo":
            return season or media.get("asset_type") == "album"
        return image_type == "squareart" and apply_method == "kometa" and season

    def _lands_on_pick(
        self, db: ChubDB, media: dict, image_type: str, file: Optional[str]
    ) -> bool:
        """Kometa apply: True when ``file`` would land on a path a pick records."""
        if not (self.config.apply_method == "kometa" and file):
            return False
        target, _why = self._kometa_path(media, image_type, file)
        return target is not None and db.records_pick(target)

    def _at_current_target(self, media: dict, image_type: str, placed: str) -> bool:
        """True when ``placed`` is where a Kometa apply would land now, or there is nowhere to land it."""
        target, _why = self._kometa_path(media, image_type, placed)
        return target in (None, resolve_folder(placed))

    def _file_op(self, src: str, dest: str, action_type: str) -> Optional[OSError]:
        """Place ``src`` at ``dest`` by action_type; returns why a moved source stayed, when it did."""
        kept = None
        if action_type == "move":
            kept = move_into_place(src, dest)
        elif action_type == "hardlink":
            link_into_place(src, dest)
        elif action_type == "symlink":
            symlink_into_place(src, dest)
        else:  # copy (default)
            copy_into_place(src, dest)
        self.logger.debug(f"[{action_type.upper()}] {dest} ← {src}")
        return kept

    # ----- orchestration --------------------------------------------------

    def ensure_destination_writable(self) -> None:
        """Create the Kometa destination, or raise why CHUB cannot write there; not in dry run."""
        dest = self.config.destination_dir
        if self.config.apply_method != "kometa" or self.config.dry_run or not dest:
            return
        ensure_writable_dir(dest, self.logger)

    def match_and_apply_assets(self, db: ChubDB) -> Dict[str, List[dict]]:
        """Match every configured image_type for every media item and apply it.

        Assumes poster_cache (asset rows) and media_cache are already populated
        — run() / the poster_renamerr chain hook are responsible for that.
        Returns an output dict grouped by image_type for notifications.
        """
        apply_method = self.config.apply_method

        # Resolve which configured types are actually applicable for this apply
        # method ONCE (banner is never applicable; squareart needs "plex").
        # Warn once per skipped type rather than emitting a line per media item.
        applicable: List[str] = []
        for image_type in self._active_asset_types():
            capable, why = apply_capability(image_type, apply_method)
            if capable:
                applicable.append(image_type)
            else:
                self.logger.warning(f"Skipping '{image_type}': {why}")

        output: Dict[str, List[dict]] = {t: [] for t in applicable}
        if not applicable:
            self.logger.warning("No applicable asset types for this apply method.")
            return output

        # Kometa has ONE global asset_folders toggle; a per-module mismatch
        # writes half the tree in a layout it never reads, and fails silently.
        if apply_method == "kometa":
            poster_cfg = getattr(self.full_config, "poster_renamerr", None)
            poster_folders = getattr(poster_cfg, "asset_folders", None)
            mismatched = poster_folders != self.config.asset_folders
            if poster_folders is not None and mismatched:
                self.logger.warning(
                    f"asset_folders mismatch: poster_renamerr={poster_folders}, "
                    f"asset_renamerr={self.config.asset_folders}. Kometa has a "
                    "single asset_folders setting, so one of these layouts will "
                    "not be read. Make them match your Kometa config."
                )

        all_media = self._gather_media(db)
        if not all_media:
            self.logger.warning("No media or collections found for asset matching.")
            return output

        # Clear logos are show-level only (see the season skip in the media
        # loop). Purge any season+logo rows recorded by older runs so existing
        # Unmatched artwork counts self-heal without a manual reset. Dry runs
        # don't write rows, so don't delete on them either.
        if not self.config.dry_run:
            purged = db.media_asset_matches.purge_season_logos()
            if purged:
                self.logger.info(
                    f"Removed {purged} season+logo rows from artwork coverage "
                    "(clear logos are show-level only)"
                )

        # On the plex path, resolve upload targets from the plex_media_cache via
        # PlexMediaIndex (guid-first). Refresh that snapshot once up front (TTL-
        # guarded, so a chained poster_renamerr run that just walked Plex isn't
        # re-walked), then reset any stale per-run index so it rebuilds from the
        # fresh rows. A lazy live search still covers items added post-refresh.
        if apply_method == "plex" and not self.config.dry_run:
            self._plex_index_cache = {}
            try:
                from backend.util.plex_refresh import refresh_plex_cache_if_stale

                enabled = {name: libs for name, libs in self._enabled_plex_instances()}
                refresh_plex_cache_if_stale(db, self.full_config, self.logger, enabled)
            except Exception as exc:
                # Never fail the run on a refresh hiccup — the index falls back
                # to whatever snapshot exists, and per-item lazy search covers
                # misses.
                self.logger.warning(
                    f"Plex cache refresh skipped ({exc}); using existing snapshot."
                )

        # fanart.tv is a PLEX-ONLY source: its art is streamed straight to Plex
        # (Plex fetches the URL) and is never written to disk. Kometa needs
        # local files, so using fanart there would mean downloading/storing a
        # copy — against fanart.tv's API use — so Kometa uses local g-drive
        # assets only and the fanart client is simply never created for it.
        fanart_client = None
        if "fanart" in self._sources():
            if apply_method != "plex":
                self.logger.info(
                    "fanart.tv source ignored for Kometa apply — fanart art is "
                    "only applied via direct-to-Plex upload (never downloaded to "
                    "disk). Kometa uses local g-drive assets only; switch "
                    "apply_method to 'plex' to use fanart."
                )
            else:
                fanart_client = FanartClient(self.full_config.fanart, db, self.logger)
                if not fanart_client.enabled:
                    self.logger.info(
                        "fanart.tv source requested but no personal API key is "
                        "configured; add your fanart.tv key in settings. Falling "
                        "back to local sources only."
                    )
                    fanart_client = None

        # Preload every match row once into an in-memory map, keyed by
        # (target_kind, target_id, image_type). The idempotency check + the
        # missing-row guard used to do a single-row DB read (get_one) per
        # (item, image_type) — thousands of connections on a large library.
        # One query + dict lookups replaces all of them.
        applied_map: Dict[Tuple[str, int, str], dict] = {}
        for _row in db.media_asset_matches.get_all():
            _tid = _row.get("target_id")
            if _tid is not None:
                applied_map[
                    (_row.get("target_kind"), int(_tid), _row.get("image_type"))
                ] = _row

        total = len(all_media)
        # One reused read-only connection for the loop's poster_cache lookups
        # (find_asset_candidate fires several per item). This replaces the
        # per-query connect/PRAGMA/close churn with a single connect for the
        # whole loop. Read-only (query_only); closed after the loop — on an
        # exception it's reclaimed on GC, which is safe for a read connection.
        poster_conn = db.poster.open_read_connection()
        moves = AssetMoves.load(
            self.config, all_media, applied_map, applicable, db.records_pick
        )
        refusals: List[WriteRefused] = []
        kept_sources: List[OSError] = []
        attempted = 0
        for idx, media in enumerate(all_media, 1):
            if self.is_cancelled():
                break
            # Report Jobs-page progress over the media loop (the dominant phase:
            # it hits Plex/TMDB per item). No-op when chained from poster_renamerr
            # (that instance has no job context); active on a standalone run.
            if idx % self._PROGRESS_EVERY == 0 or idx == total:
                self._report_progress(int(idx / total * 100))

            is_collection = media.get("asset_type") == "collection"
            target_kind = "collection" if is_collection else "media"
            target_id = media.get("id")

            # Release-readiness gate (Plex apply only): an unreleased or
            # undownloaded *arr item has nothing in Plex to attach artwork to,
            # so a direct upload can only ever fail with "not found in any
            # configured Plex library". Skip it instead of recording a noisy
            # false-positive failure — the unmatched report already hides these
            # via the same shared gate (release_readiness). The Kometa path is
            # exempt: it writes to asset folders by name regardless of Plex.
            if apply_method == "plex" and not is_release_ready(media):
                self.logger.debug(
                    f"↳ skipping {media.get('title')}: not released / no "
                    "downloaded file — nothing in Plex to apply artwork to"
                )
                continue

            for image_type in applicable:
                # Never recorded, so it never sits in Unmatched as "missing".
                if self._never_applies(media, image_type, apply_method):
                    continue
                # Manual-pick lock: when the user chose a specific file in the
                # picker, reuse it verbatim instead of re-resolving — a re-run
                # must never overwrite a locked pick (mirrors poster_renamerr's
                # user_confirmed early-return). Falls back to auto-resolution once
                # the locked file is gone, unless a Kometa run still has its copy.
                locked = (
                    applied_map.get((target_kind, int(target_id), image_type))
                    if target_id is not None
                    else None
                )
                # applied_map predates the loop: re-check for a pick made or changed since before applying or writing over it.
                unlocked_at_start = not (locked and locked.get("user_confirmed"))
                picked = (
                    locked.get("matched_file")
                    if locked and locked.get("user_confirmed")
                    else None
                )
                placed = self._placed_file(locked)
                if picked and os.path.exists(picked):
                    resolved: Optional[Tuple[str, Optional[str], Optional[str]]] = (
                        "local",
                        picked,
                        None,
                    )
                elif picked and placed:
                    resolved = None  # Kometa still has the pick: never re-resolve over it
                elif moves.held(media, image_type):
                    # Under move a placed file stands, as a staged poster does: only a
                    # newer one placed for this media elsewhere replaces it.
                    resolved = moves.sibling(
                        media, image_type, placed, (locked or {}).get("source_mtime")
                    )
                else:
                    # No source of its own left (as after a move): the newest file
                    # placed for this media elsewhere, when newer than its own.
                    resolved = self._resolve_source(
                        media,
                        db,
                        image_type,
                        is_collection,
                        fanart_client,
                        conn=poster_conn,
                        moves=moves,
                    ) or moves.sibling(
                        media, image_type, placed, (locked or {}).get("source_mtime")
                    )
                if not resolved and placed:
                    if self._at_current_target(media, image_type, placed) and not stale_link(
                        placed, self.config.action_type
                    ):
                        continue
                    # No source is left (as after a move) and the destination changed or is a stale link: place from the file last placed.
                    resolved = ("local", placed, None)
                if not resolved:
                    # No source artwork anywhere for this (item, type). Record a
                    # "missing" row so the Unmatched view can derive coverage
                    # purely from this table — a reset empties it (→ all counts 0)
                    # and the next run repopulates it. Don't downgrade an item
                    # that's already applied (e.g. the art lives in Plex but the
                    # local source later vanished), and never persist on a dry run
                    # (media_asset_matches drives idempotency — see below).
                    if (
                        target_id is not None
                        and not self.config.dry_run
                        and not self._picked_since(
                            db, poster_conn, target_kind, target_id, image_type, locked
                        )
                    ):
                        prev = applied_map.get(
                            (target_kind, int(target_id), image_type)
                        )
                        if not (prev and prev.get("match_status") == "applied"):
                            db.media_asset_matches.upsert(
                                target_kind=target_kind,
                                target_id=target_id,
                                image_type=image_type,
                                match_status="missing",
                                detail="no source artwork found",
                                unless_locked=unlocked_at_start,
                            )
                    continue
                source, file, url = resolved

                # Idempotency: skip when this exact asset was already applied and
                # hasn't changed since — so a scheduled run (or the chained
                # run_asset_renamerr) doesn't re-push every logo/art to Plex and
                # re-fetch every TMDB URL on every pass. Local files compare by
                # mtime; TMDB by URL.
                src_mtime = (
                    moves.source_mtime(file) if source == "local" and file else None
                )
                prev = (
                    applied_map.get((target_kind, int(target_id), image_type))
                    if target_id is not None
                    else None
                )
                if target_id is not None and self._already_applied(
                    db,
                    prev,
                    apply_method,
                    source,
                    file,
                    url,
                    src_mtime,
                    media=media,
                    is_collection=is_collection,
                    image_type=image_type,
                ):
                    self.logger.debug(
                        f"↳ unchanged, skipping {image_type} for {media.get('title')}"
                    )
                    if apply_method == "plex":
                        key = (target_kind, target_id, image_type)
                        self._note_applied_items(db, prev, media, is_collection, key)
                    continue
                if (
                    target_id is not None
                    and not self.config.dry_run
                    and self._picked_since(
                        db, poster_conn, target_kind, target_id, image_type, locked
                    )
                ):
                    self.logger.debug(
                        f"↳ {image_type} for {media.get('title')} was picked during this run, keeping the pick"
                    )
                    continue
                if not picked and self._lands_on_pick(db, media, image_type, file):
                    self.logger.debug(
                        f"↳ {image_type} for {media.get('title')} lands on a picked"
                        " file, keeping the pick"
                    )
                    continue

                applied_libs: Optional[List[str]] = None
                carry = placed is not None and file == placed
                # A carry records the row's source file, not the placed copy it carries,
                # so a file saved there again still replaces it.
                origin = (prev or {}).get("matched_file") if carry else file
                if apply_method == "plex":
                    applied, detail, applied_libs = self._apply_direct_remaining(
                        db,
                        media,
                        image_type,
                        file,
                        url,
                        is_collection,
                        prev,
                        source,
                        src_mtime,
                    )
                else:
                    attempted += 1
                    # Copy, never move, a file another item placed (lent) or still
                    # records (a carry under move); _drop_superseded keeps it then.
                    shared = moves.lent(file, placed) or (
                        carry
                        and self.config.action_type == "move"
                        and db.records_placed_path(placed, own=(target_kind, target_id, image_type))
                    )
                    applied, detail = self._apply_kometa(
                        media, image_type, source, file, url, refusals, kept_sources, keep_source=shared
                    )

                # On a dry run, NEVER persist match state: media_asset_matches
                # drives idempotency (_already_applied), so recording a dry-run
                # as "applied" would make the next REAL run skip an item that
                # was never actually uploaded. We still report it in the output
                # (marked "would apply") so the dry-run preview is complete.
                # A failed carry leaves the row on the file still placed, so the next run retries it.
                carry_failed = carry and not applied
                if target_id is not None and not self.config.dry_run and not carry_failed:
                    db.media_asset_matches.upsert(
                        target_kind=target_kind,
                        target_id=target_id,
                        image_type=image_type,
                        source=source,
                        matched_file=origin,
                        matched_url=url,
                        source_mtime=src_mtime,
                        applied_method=apply_method,
                        applied_path=detail if applied else None,
                        applied_libraries=(
                            json.dumps(sorted(applied_libs)) if applied_libs else None
                        ),
                        applied_items=(
                            self._items_json(
                                self._direct_targets(db, media, is_collection),
                                applied_libs,
                                parse_items((prev or {}).get("applied_items")),
                            )
                            if applied_libs
                            else None
                        ),
                        match_status="applied" if applied else "failed",
                        # Persist the outcome detail on BOTH paths so a failed
                        # apply can explain itself in the Needs-Review view.
                        detail=detail,
                        unless_locked=unlocked_at_start,
                    )
                    if applied:
                        self._drop_superseded(db, prev, detail)
                        moves.add(
                            media,
                            image_type,
                            detail,
                            source=file,
                            mtime=src_mtime,
                            pick=file == picked or (carry and picked is not None),
                        )

                output[image_type].append(
                    {
                        "title": media.get("title"),
                        "year": self._media_year(media),
                        "source": source,
                        "applied": applied,
                        "dry_run": self.config.dry_run,
                        "reason": detail,
                    }
                )
                if applied:
                    prefix = "[DRY RUN] would apply" if self.config.dry_run else "✓"
                    self.logger.debug(
                        f"{prefix} {image_type} [{source}] "
                        f"{media.get('title')} -> {detail}"
                    )
        poster_conn.close()
        log_kept_sources(self.logger, kept_sources, "asset")
        log_refusals(self.logger, refusals, "asset")
        if refusals and len(refusals) == attempted:
            raise NoAssetWritten(
                f"All {attempted} asset(s) asset renamerr tried were refused by their destination"
            ) from refusals[0]
        return output

    def handle_output(self, output: Dict[str, List[dict]]) -> None:
        # When print_only_renames is set, list only the assets actually applied
        # (suppress the per-item lines for unchanged/failed) — the header +
        # "N/M applied" count is always shown so the run is still summarised.
        only_applied = bool(getattr(self.config, "print_only_renames", False))
        dry = bool(getattr(self.config, "dry_run", False))
        for image_type, entries in output.items():
            applied = [e for e in entries if e.get("applied")]
            self.logger.info(create_table([[image_type.capitalize()]]))
            if not entries:
                self.logger.info(f"No {image_type} assets matched\n")
                continue
            verb = "would be applied" if dry else "applied"
            self.logger.info(
                f"{len(applied)}/{len(entries)} {image_type} assets {verb}"
            )
            shown = applied if only_applied else entries
            for e in shown:
                title = e.get("title") or ""
                year = e.get("year")
                display = f"{title} ({year})" if year else title
                # On a dry run an "applied" item is only a projection — show
                # "⊘ would apply" so the preview can't be mistaken for a real
                # upload (a genuine miss stays "✗").
                if e.get("applied"):
                    mark = "⊘ would apply" if dry else "✓"
                else:
                    mark = "✗"
                self.logger.info(f"\t{mark} {display} — {e.get('reason')}")
            self.logger.info("")

    def run(self) -> None:
        try:
            with ChubDB(logger=self.logger) as db:
                self._report_progress(0)
                if self.config.log_level == "debug":
                    print_settings(self.logger, self.config)

                if self.config.dry_run:
                    self.logger.info(
                        create_table([["Dry Run"], ["NO CHANGES WILL BE MADE"]])
                    )
                # One error for a mount CHUB cannot write, before the sync and scan.
                self.ensure_destination_writable()

                # Declare the phases this run will execute (gated by config) so
                # the Jobs page shows each sub-step and its timing.
                phase_plan = []
                if self.config.sync_assets:
                    phase_plan.append("sync_gdrive")
                if "local" in self._sources():
                    phase_plan.append("scan")
                phase_plan += ["arr/collections sync", "match & apply"]
                self._declare_phases(phase_plan)

                if self.config.sync_assets:
                    # try/except is OUTSIDE the phase so a sync failure marks the
                    # phase 'error' (accurate timeline) while the outer handler
                    # swallows it — sync is non-fatal, the run still continues.
                    try:
                        with self._phase("sync_gdrive"):
                            self.logger.info("Running sync_gdrive")
                            from backend.modules.sync_gdrive import SyncGDrive

                            sync = SyncGDrive(logger=self.logger)
                            # Sync drives the bar's 0..10 slice as folders
                            # complete; the rest of this run drives 10..100.
                            sync.set_job_context(
                                getattr(self, "_job_id", None),
                                getattr(self, "_job_db", None),
                            )
                            sync.set_progress_window(0, 10)
                            sync.run()
                            self.logger.info("Finished running sync_gdrive")
                    except Exception as exc:
                        self.logger.error(f"sync_gdrive failed: {exc}")
                    # Reserve the sync slice: the remaining phases (scan /
                    # arr-collections / match & apply) report into 10..100.
                    self.set_progress_window(10, 100)

                if "local" in self._sources():
                    with self._phase("scan"):
                        self._scan_local_sources(db)

                from backend.util.connector import build_instance_map

                with self._phase("arr/collections sync"):
                    connector = Connector(
                        db=db,
                        logger=self.logger,
                        instance_map=build_instance_map(self.config),
                    )
                    connector.update_arr_database()
                    connector.update_collections_database()

                with self._phase("match & apply"):
                    output = self.match_and_apply_assets(db)
                self.handle_output(output)

                manager = NotificationManager(
                    self.full_config, self.logger, module_name="asset_renamerr"
                )
                manager.send_notification(output)
                self._report_progress(100)
        except KeyboardInterrupt:
            self.logger.info("Asset Renamerr interrupted. Exiting...")
        except Exception:
            self.logger.error("\n\nAn error occurred:\n", exc_info=True)
            # Propagate so the run is recorded as failed, as poster_renamerr does.
            raise
        finally:
            # Mark any declared-but-unreached phases skipped so the Jobs
            # timeline doesn't leave them stuck pending after an early failure.
            self._finalize_phases()
