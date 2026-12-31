"""The Kometa stale-duplicate and orphan asset passes, and the cache of their scan."""

import json
import os
import re
import stat
import threading
import time
from operator import itemgetter
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Set, Tuple

from backend.util.config import ChubConfig
from backend.util.confined_fs import ConfinedFS
from backend.util.connector import (
    ARR_KINDS,
    plex_collections,
    resolve_instance_names,
    resync_media,
)
from backend.util.constants import (
    ASSET_IMAGE_EXTENSIONS,
    before_episode,
    split_type_tag,
    tmdb_id_regex,
    tvdb_id_regex,
)
from backend.util.database import ChubDB
from backend.util.database.sync_state import COLLECTIONS_SCOPE
from backend.util.file_ops import removing_takes
from backend.util.helper import extract_mbid, format_bytes
from backend.util.lidarr_cache_scope import art_placing_lidarr, music_only_names
from backend.util.logger import Logger
from backend.util.normalization import (
    album_file_name,
    normalize_titles,
    parse_asset_filename,
)
from backend.util.path_safety import resolve_confined

ASSET_IMAGE_EXTS = ASSET_IMAGE_EXTENSIONS
ORPHAN_RESTORE_DIR_NAME = ".chub_orphan_restore"
VALID_ORPHAN_MODES = {"report", "move", "remove"}
VALID_STALE_MODES = {"report", "move", "remove"}
# What a flat placement adds after its folder name: "", "_logo", "_Season01_logo"..., then the extension.
_FLAT_SUFFIX = re.compile(r"(?:_[A-Za-z0-9]+)*\.\w+$")
# Dead-link breaker: at least this many links with more than this share broken means the link
# volume is likely unmounted, so the sweep is skipped rather than flag every good link.
DEAD_LINK_MIN_FOR_RATIO = 20
DEAD_LINK_MAX_BROKEN_RATIO = 0.5

# The scan job fills this cache and the API reads it, so the asset-dir walk never runs
# on the event loop. Mirrors the cache in util/plex_metadata.py.
_KOMETA_CACHE_TTL_SEC = 300
_kometa_cache_lock = threading.Lock()
_kometa_cache: Dict[str, Any] = {}
# Bumped by every invalidation: a scan that straddles one must not repopulate.
_kometa_cache_generation = 0


def get_cached_kometa_assets() -> Optional[Dict[str, Any]]:
    """The cached Kometa scan, or None when none is cached or it expired; never scans."""
    with _kometa_cache_lock:
        entry = _kometa_cache.get("kometa")
        if entry and (time.time() - entry["_ts"]) < _KOMETA_CACHE_TTL_SEC:
            return entry["data"]
    return None


def invalidate_kometa_assets_cache() -> None:
    """Drop the cached Kometa scan; call after anything moves or removes an asset."""
    global _kometa_cache_generation
    with _kometa_cache_lock:
        _kometa_cache.pop("kometa", None)
        _kometa_cache_generation += 1


def kometa_cache_generation() -> int:
    """Invalidations so far; a scan caches its result only if none came after it began."""
    with _kometa_cache_lock:
        return _kometa_cache_generation


def cache_kometa_scan(result: Dict[str, Any], generation: int) -> None:
    """Cache ``result`` unless an invalidation came after ``generation``."""
    with _kometa_cache_lock:
        if _kometa_cache_generation == generation:
            _kometa_cache["kometa"] = {"_ts": time.time(), "data": result}


def _disk_size(path: str) -> int:
    """Bytes in ``path``'s files, skipping links and hard-linked files, whose data another name may still hold."""
    files = (
        [os.path.join(r, f) for r, _d, fs in os.walk(path) for f in fs]
        if os.path.isdir(path) and not os.path.islink(path)
        else [path]
    )
    size = 0
    for f in files:
        try:
            st = os.lstat(f)
        except OSError:
            continue  # vanished mid-walk
        if not stat.S_ISLNK(st.st_mode) and st.st_nlink == 1:
            size += st.st_size
    return size


def _unlisted_text(scan: str, errors: List[OSError], what: str) -> str:
    """The ``scan`` could not list ``errors``' folders: how many, the first and why."""
    return (
        f"The {scan} scan could not list {len(errors)} {what}, such as "
        f"{errors[0].filename} ({errors[0].strerror}); their assets were not checked."
    )


def _unused_path(path: str, is_dir: bool) -> str:
    """``path``, or the first free ``<name> (n)`` beside it, so a move never replaces an earlier restore copy."""
    stem, ext = (path, "") if is_dir else os.path.splitext(path)
    n = 0
    while os.path.lexists(path):
        n += 1
        path = f"{stem} ({n}){ext}"
    return path


def _first_int_id(regex, names: Tuple[str, ...]) -> Optional[int]:
    """The id ``regex`` finds in the first of ``names`` that has one, or None."""
    for name in names:
        match = regex.search(name)
        if match:
            try:
                return int(match.group(1))
            except (ValueError, TypeError):
                return None
    return None


def _id_in_library(
    names: Tuple[str, str], tmdb_ids: Set[int], tvdb_ids: Set[int], mbids: Set[str]
) -> bool:
    """True when a tmdb, tvdb or mbid tag, read from the first of ``names`` with one, is in the library."""
    mbid = extract_mbid(names[0]) or extract_mbid(names[1])
    return (
        _first_int_id(tmdb_id_regex, names) in tmdb_ids
        or _first_int_id(tvdb_id_regex, names) in tvdb_ids
        or mbid in mbids
    )


def _asset_title(fname: str, folder: str = "") -> str:
    """A file's title without its "_logo" or "_S01E01" tag, told by ``folder`` too; a bare "S01E01" stays."""
    # The tag goes, so a flat "Title (Year)_logo.png" keys on the title, not "titlelogo"
    stem, ext = os.path.splitext(fname)  # apart, or " .png" counts as a word after the tag
    title = parse_asset_filename(split_type_tag(stem, folder)[1] + ext).strip(" -_")
    return before_episode(title) or title


def _name_key(stem: str) -> str:
    """The key of a file or folder name; the name itself when no key is left of it, as of "!!!" or "Specials"."""
    title = _asset_title(f"{stem}.jpg")
    return normalize_titles(title) or (title or stem).casefold()


def _folder_keys(path: str) -> Set[str]:
    """Keys of the folder ``path``: its name alone, and as an album's folder in its artist's."""
    parent, name = os.path.split(path.rstrip(os.sep))
    return {
        normalize_titles(name),
        _name_key(name),
        _name_key(f"{os.path.basename(parent)}_{name}"),
    }


def _music_keys(row: dict) -> Set[str]:
    """Keys of the names an artist's or an album's art goes by; an album's hold its artist."""
    album = f"_{album_file_name(row.get('title'))}" if row.get("asset_type") == "album" else ""
    artists = {row.get("folder"), row.get("parent_title")} - {None, ""}
    return {_name_key(f"{artist}{album}") for artist in artists}


def _live_id(
    name: str, canonical_by_id: Dict[Tuple[str, int], Set[str]]
) -> Optional[Tuple[str, int]]:
    """The {tvdb/tmdb} id in ``name`` naming a live media item, tvdb first."""
    for kind, regex in (("tvdb", tvdb_id_regex), ("tmdb", tmdb_id_regex)):
        m = regex.search(name)
        if m and (kind, int(m.group(1))) in canonical_by_id:
            return kind, int(m.group(1))
    return None


def _ext_key(name: str) -> str:
    """``name`` with an image extension lower-cased, so ``.PNG`` and ``.png`` meet."""
    stem, ext = os.path.splitext(name)
    return stem + ext.lower() if ext.lower() in ASSET_IMAGE_EXTS else name


def _flat_folders(name: str, flat: Optional["re.Match[str]"]) -> List[str]:
    """Every folder name ``name`` can be the placement of: itself, or a flat file's stem cut at each ``_`` of its suffix."""
    if flat is None:
        return [name]
    stem = name[: name.rindex(".")]
    return [
        stem[:i]
        for i in range(flat.start(), len(stem) + 1)
        if i == len(stem) or stem[i] == "_"
    ]


def _current_copies(
    asset_dir: str, folder: str, suffix: str, names: Dict[str, List[str]]
) -> List[str]:
    """Paths of ``folder``'s placement on disk: the folder, or its flat file under any image extension."""
    if suffix:
        stem = folder + suffix.rsplit(".", 1)[0]
        keys, is_copy = (
            [_ext_key(folder + suffix), *(stem + ext for ext in ASSET_IMAGE_EXTS)],
            os.path.isfile,
        )
    else:
        keys, is_copy = [folder], os.path.isdir
    # An unlisted key is still probed: a case-insensitive mount finds it under another case.
    entries = dict.fromkeys(e for k in keys for e in names.get(k, [k]))
    return [p for e in entries if is_copy(p := os.path.join(asset_dir, e))]


def _stale_plex_match_map(db: ChubDB, ids: list) -> dict:
    """{rating_key, title, year} for each of ``ids`` that media_cache maps to a Plex row."""
    # Title and year let the page match a stale entry whose cached rating_key Plex has since changed
    out: dict = {}
    if not ids:
        return out
    rows = db.media.execute_query(
        "SELECT m.tvdb_id AS tvdb_id, m.tmdb_id AS tmdb_id, "
        "p.plex_id AS plex_id, p.title AS title, p.year AS year "
        "FROM media_cache m JOIN plex_media_cache p ON m.plex_mapping_id = p.id "
        "WHERE m.plex_mapping_id IS NOT NULL",
        fetch_all=True,
    )
    wanted = set(ids)
    for r in rows or []:
        try:
            pid = int(r["plex_id"])
        except (ValueError, TypeError, KeyError):
            pid = None  # keep the title/year so the UI can still match by name
        for kind, raw in (("tvdb", r.get("tvdb_id")), ("tmdb", r.get("tmdb_id"))):
            try:
                key = (kind, int(raw)) if raw not in (None, "", 0) else None
            except (ValueError, TypeError):
                key = None
            if key in wanted:
                # plex_media_cache.year is TEXT; coerce to int so it lines up
                # with the bundle scan's integer year for the UI match.
                year_raw = r.get("year")
                try:
                    year_val = int(year_raw) if year_raw not in (None, "") else None
                except (ValueError, TypeError):
                    year_val = None
                out[key] = {
                    "rating_key": pid,
                    "title": r.get("title") or "",
                    "year": year_val,
                }
    return out


class _PassLog:
    """Item errors go to debug, one ERROR for all; after it, a new cause is an ERROR."""

    def __init__(self, logger: Logger) -> None:
        self._logger = logger
        self._first = ""
        self._reported = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._logger, name)

    def error(self, message: str, *args: Any, **kwargs: Any) -> None:
        if self._reported and message != self._first:
            self._logger.error(message, *args, **kwargs)
            return
        self._first = self._first or message
        self._logger.debug(message, *args, **kwargs)

    def left(self, what: str, left: int) -> bool:
        """One ERROR quoting the first error behind the ``left`` assets; True if any."""
        # Tallied refusals log no error here: report_refusals gives them their line
        if self._first:
            self._logger.error(
                f"{what} left {left} asset(s) in place, such as: "
                f"{self._first.rstrip('.')}; "
                "per-item detail at debug level."
            )
        self._reported = True
        return left > 0


class AssetPasses:
    """The Kometa stale and orphan passes for one run, scan or delete."""

    def __init__(
        self, logger: Logger, is_cancelled: Callable[[], bool] = lambda: False
    ) -> None:
        self.logger = logger
        self.is_cancelled = is_cancelled
        self._fs = ConfinedFS()  # confined file ops and their refusal tally
        self.dirs_refused = False  # a refused or unlisted asset dir, or no live config
        # Each unlisted-folder message, for the page
        self._unlisted_notes: Tuple[str, ...] = ()

    def run(self, config: Any, mode: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Orphan and stale-duplicate passes, after refreshing the media they compare against."""
        orphan_stats: Dict[str, Any] = {"count": 0, "total_size": 0}
        stale_stats: Dict[str, Any] = {"count": 0, "total_size": 0}
        orphans_on = getattr(config, "orphan_assets_enabled", False)
        stale_on = getattr(config, "stale_duplicates_enabled", False)
        # Restore, Clear and a run already cancelled skip both passes, whatever is set.
        if (
            mode in ("restore", "clear")
            or self.is_cancelled()
            or not (orphans_on or stale_on)
        ):
            return orphan_stats, stale_stats
        # Selection from this run's config, so per-run overrides survive
        scope = self._orphan_scope(config)
        with ChubDB(logger=self.logger) as db:
            scope, _ = _refresh_libraries(db, self.logger, scope, "the asset check")
            if scope is None:  # why is logged where the refresh failed
                return (
                    {**orphan_stats, "incomplete": orphans_on},
                    {**stale_stats, "incomplete": stale_on},
                )
            if orphans_on and not self.is_cancelled():
                orphan_stats = self._orphan_pass_with_collections(db, scope, config)
            if stale_on and not self.is_cancelled():
                stale_stats = self._run_stale_pass(
                    db=db,
                    instances=scope["instances"],
                    asset_dirs=scope["asset_dirs"],
                    mode=getattr(config, "stale_duplicates_mode", "report"),
                    logger=self.logger,
                )
        return orphan_stats, stale_stats

    def _orphan_pass_with_collections(
        self, db: ChubDB, scope: Dict[str, Any], config: Any
    ) -> Dict[str, Any]:
        """Orphan pass; with Include Collections, incomplete if Plex can't be read."""
        mode = getattr(config, "orphan_assets_mode", "report")
        # First, so a pass that cannot run is skipped, not failed by the Plex read
        skip = self._orphan_pass_skip(mode, scope["asset_dirs"], self.logger)
        if skip:
            return skip
        scope, _ = _with_kept_art(db, self.logger, scope, "the asset check")
        if scope is None:
            skipped = {"count": 0, "total_size": 0, "mode": mode, "skipped": True}
            return {**skipped, "incomplete": True}
        if self.is_cancelled():  # cancelled during the collections read
            return {"count": 0, "total_size": 0}
        return self._run_orphan_pass(db=db, mode=mode, logger=self.logger, **scope)

    @staticmethod
    def _orphan_scope(config: Any) -> Dict[str, Any]:
        """Orphan-pass inputs from a cleanarr config: the job, UI scan and UI delete must agree."""
        return {
            "instances": list(getattr(config, "orphan_instances", []) or []),
            "plex_instances": list(getattr(config, "instances", []) or []),
            "asset_dirs": list(getattr(config, "asset_dirs", []) or []),
            "include_collections": bool(getattr(config, "include_collections", True)),
            "ignore_titles": list(getattr(config, "orphan_ignore_titles", []) or []),
        }

    def _live_config(self, logger: Logger) -> Optional[ChubConfig]:
        """Config as it is on disk now, or None (logged) so callers fail closed."""
        # Never a config kept from construction: a root removed since would still
        # authorize. Lazy import keeps it patchable.
        from backend.util.config import load_config

        try:
            return load_config()
        except Exception as e:
            logger.error(
                f"Cannot authorize paths against the allowed roots ({e}); "
                "skipping cleanup instead of acting on unverified paths."
            )
            return None

    def _clear_asset(
        self,
        path: str,
        asset_dir: str,
        is_dir: bool,
        mode: str,
        log: _PassLog,
        tag: str,
    ) -> bool:
        """Move ``path`` into its restore folder, or remove it; False when it stays."""
        # Re-read per item, not once per batch: a root dropped from config
        # mid-run must stop the REST of the batch. load_config is mtime-cached.
        config = self._live_config(log)
        if config is None:  # logged through log, so left() names the cause
            return False
        if mode == "remove":
            remove = self._fs.rmtree_confined if is_dir else self._fs.remove_confined
            if not remove(path, config, log):
                return False
            log.info(f"  [{tag}REMOVED] {path}")
            return True
        rel = os.path.relpath(path, asset_dir)
        dest = _unused_path(
            os.path.join(asset_dir, ORPHAN_RESTORE_DIR_NAME, rel), is_dir
        )
        if self._fs.confined_target(path, config, log) is None:
            return False
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
        except OSError as e:
            log.error(f"Failed to move {path}: {e}")
            return False
        if not self._fs.move_confined(path, dest, config, log):
            return False
        # Destructive ops stay at INFO: an audit trail without debug mode.
        log.info(f"  [{tag}MOVED] {path} -> {dest}")
        return True

    def _authorized_asset_dirs(
        self, asset_dirs: List[str], logger: Logger
    ) -> List[str]:
        """Existing asset_dirs re-resolved inside the live config's allowed roots."""
        # Re-authorized here because the API confines at enqueue but a worker
        # acts later; an unloadable config returns [] so nothing is deleted.
        config = self._live_config(logger)
        if config is None:
            self.dirs_refused = True
            return []

        authorized: List[str] = []
        for d in asset_dirs:
            if not os.path.isdir(d):
                logger.warning(f"asset_dir does not exist, skipping: {d}")
                continue
            real = resolve_confined(d, config)
            if real is None:
                logger.error(
                    f"asset_dir resolves outside the allowed roots, "
                    f"refusing to clean it: {d}"
                )
                self.dirs_refused = True
                continue
            authorized.append(str(real))
        return authorized

    def _report_unlisted(
        self, unlisted: List[OSError], scan: str, asset_dirs: List[str]
    ) -> None:
        """Unlisted asset dirs: ERROR + dirs_refused; folders inside them: WARNING."""
        # A folder gone since it was found holds nothing left to check
        unread = [e for e in unlisted if not isinstance(e, FileNotFoundError)]
        roots = [e for e in unread if e.filename in asset_dirs]
        if roots:
            text = _unlisted_text(scan, roots, "asset dir(s)")
            self.logger.error(text)
            self._unlisted_notes += (text,)
            self.dirs_refused = True
        inner = [e for e in unread if e.filename not in asset_dirs]
        # A locked recycle bin or lost+found inside one must not fail every run
        if inner:
            text = _unlisted_text(scan, inner, "folder(s) inside the asset dirs")
            self.logger.warning(text)
            self._unlisted_notes += (text,)

    def _build_library_title_set(
        self,
        db: ChubDB,
        instances: List[str],
        include_collections: bool,
        collections: Optional[List[dict]] = None,
    ) -> Set[str]:
        """Titles of `instances`: media, plus the cached collections if kept; `collections` = those Plex has now."""
        wanted = set(instances)
        titles: Set[str] = set()

        def _absorb(row: dict) -> None:
            if row.get("instance_name") not in wanted:
                return
            kind = row.get("asset_type")
            if kind in ("artist", "album"):
                titles.update(_music_keys(row))
            nt = row.get("normalized_title")
            # Never an album's title alone: it would keep the poster of a gone film of that name
            if nt and kind != "album":
                titles.add(nt)
            raw_alt = row.get("normalized_alternate_titles")
            if not raw_alt:
                return
            try:
                parsed_alt = (
                    json.loads(raw_alt) if isinstance(raw_alt, str) else raw_alt
                )
            except (ValueError, TypeError):
                parsed_alt = []
            if isinstance(parsed_alt, list):
                for piece in parsed_alt:
                    if isinstance(piece, str) and piece:
                        titles.add(piece)

        for row in db.media.get_all():
            _absorb(row)
        cached = db.collection.get_all() if include_collections else []
        if collections is not None:
            # Only the cache has a collection's English TMDB name, which its poster may carry
            key = itemgetter("instance_name", "library_name", "title")
            live = {key(c) for c in collections}
            cached = [c for c in cached if key(c) in live]
        for row in [*cached, *(collections or ())]:
            _absorb(row)

        return titles

    def _build_library_id_sets(
        self, db: ChubDB, instances: List[str]
    ) -> Tuple[Set[int], Set[int]]:
        """(tmdb_ids, tvdb_ids) of the media rows in ``instances``."""
        # Never collections: their tmdb_id is a TMDB collection id, which could match a movie's
        wanted = set(instances)
        tmdb_ids: Set[int] = set()
        tvdb_ids: Set[int] = set()
        for row in db.media.get_all():
            if row.get("instance_name") not in wanted:
                continue
            tmdb = row.get("tmdb_id")
            tvdb = row.get("tvdb_id")
            try:
                if tmdb not in (None, "", 0):
                    tmdb_ids.add(int(tmdb))
            except (ValueError, TypeError):
                pass  # non-numeric / malformed id — skip it
            try:
                if tvdb not in (None, "", 0):
                    tvdb_ids.add(int(tvdb))
            except (ValueError, TypeError):
                pass  # non-numeric / malformed id — skip it
        return tmdb_ids, tvdb_ids

    @staticmethod
    def _library_mbids(db: ChubDB, instances: List[str]) -> Set[str]:
        """MusicBrainz ids of the artists and albums in ``instances``."""
        wanted = set(instances)
        return {
            str(row["musicbrainz_id"]).lower()
            for row in db.media.get_all()
            if row.get("instance_name") in wanted and row.get("musicbrainz_id")
        }

    def _build_canonical_folder_map(
        self, db: ChubDB, instances: List[str]
    ) -> Dict[Tuple[str, int], Set[str]]:
        """Map ('tvdb'|'tmdb', id) to every canonical folder name (media_cache.folder) its main rows in `instances` give it."""
        wanted = set(instances)
        out: Dict[Tuple[str, int], Set[str]] = {}
        for row in db.media.get_all():
            if row.get("instance_name") not in wanted:
                continue
            if row.get("season_number") is not None:
                continue
            folder = row.get("folder")
            if not folder:
                continue
            for kind, raw in (
                ("tvdb", row.get("tvdb_id")),
                ("tmdb", row.get("tmdb_id")),
            ):
                try:
                    if raw not in (None, "", 0):
                        out.setdefault((kind, int(raw)), set()).add(folder)
                except (ValueError, TypeError):
                    continue
        return out

    def _scan_stale_duplicates(
        self,
        asset_dirs: List[str],
        canonical_by_id: Dict[Tuple[str, int], Set[str]],
    ) -> List[Dict[str, Any]]:
        """Stale-duplicate entries for the top-level folders and flat files in ``asset_dirs`` (see _stale_entry)."""
        out: List[Dict[str, Any]] = []
        unlisted: List[OSError] = []
        for asset_dir in asset_dirs:
            if not os.path.isdir(asset_dir):
                continue
            try:
                entries = sorted(os.listdir(asset_dir))
            except OSError as e:
                unlisted.append(e)
                continue
            names: Dict[str, List[str]] = {}
            for n in entries:
                names.setdefault(_ext_key(n), []).append(n)
            for name in entries:
                entry = self._stale_entry(asset_dir, name, canonical_by_id, names)
                if entry is not None:
                    out.append(entry)
        self._report_unlisted(unlisted, "stale-duplicate", asset_dirs)
        return out

    @staticmethod
    def _stale_entry(
        asset_dir: str,
        name: str,
        canonical_by_id: Dict[Tuple[str, int], Set[str]],
        names: Dict[str, List[str]],
    ) -> Optional[Dict[str, Any]]:
        """The stale-duplicate entry for one top-level name in ``asset_dir`` (listed in ``names`` by _ext_key), or None."""
        flat = _FLAT_SUFFIX.search(name) if name.lower().endswith(ASSET_IMAGE_EXTS) else None
        ident = _live_id(name[: flat.start()] if flat else name, canonical_by_id)
        if ident is None:
            return None  # no live id match -> orphan-pass territory, not stale
        folders = canonical_by_id[ident]
        full = os.path.join(asset_dir, name)
        cuts = _flat_folders(name, flat)
        if not folders.isdisjoint(cuts):
            return None  # a current placement, wherever its suffix starts
        if not (os.path.isfile if flat else os.path.isdir)(full):
            return None
        # Each place the suffix can start names another asset: every one needs a current copy.
        copies = {
            cut: [
                (f, p)
                for f in sorted(folders)
                for p in _current_copies(asset_dir, f, name[len(cut) :], names)
            ]
            for cut in cuts
        }
        # A current name showing this entry (the same entry, or a link to or into it) keeps it.
        shown = any(
            removing_takes(full, p) for hits in copies.values() for _f, p in hits
        )
        gap = next((c for c in cuts if not copies[c]), None)
        present = not shown and gap is None
        if present:
            folder, path = copies[cuts[0]][0]
            canonical = os.path.basename(path)
        else:
            folder = min(folders)
            canonical = folder + name[len(gap or cuts[0]) :]
        return {
            "folder": full,
            "asset_dir": asset_dir,
            "name": name,
            "canonical": canonical,
            "canonical_folder": folder,
            "canonical_present": present,
            "is_dir": flat is None,
            "id": ident,
            "size": _disk_size(full),
        }

    def _execute_stale_mode(
        self, dupes: List[Dict[str, Any]], mode: str, logger: Logger
    ) -> Dict[str, Any]:
        """report/move/remove stale duplicates; move/remove keep one with no separate current copy on disk."""
        count = left = 0
        total_size = 0
        touched: Set[str] = set()
        log = _PassLog(logger)
        for d in dupes:
            if self.is_cancelled():  # the rest wait for the next run
                break
            folder = d["folder"]
            size = d.get("size", 0)
            if mode == "report":
                logger.info(f"  [STALE DUP] {folder} (current: {d['canonical']})")
                count += 1
                total_size += size
                continue
            if not d.get("canonical_present"):
                logger.info(
                    f"  [STALE KEPT] {folder} — no separate copy of "
                    f"'{d['canonical']}' on disk; keeping it"
                )
                continue
            if not self._clear_asset(
                folder, d["asset_dir"], d["is_dir"], mode, log, "STALE "
            ):
                left += 1
                continue
            count += 1
            total_size += size
            touched.add(d["asset_dir"])
        incomplete = log.left("Stale-duplicate cleanup", left)
        self._fs.report_refusals(logger, "Stale-duplicate cleanup")
        empty = 0
        if touched:
            invalidate_kometa_assets_cache()
            # Re-read before the sweep too, and skip it entirely on None: the
            # weaker base_dir-only floor is for the bloat pass, not for this one.
            sweep_config = self._live_config(log)  # a loss left() named stays one ERROR
            if sweep_config is not None:
                empty = sum(
                    self._fs.clean_empty_dirs(d, sweep_config, self.logger)
                    for d in touched
                )
        logger.info(
            f"   → stale duplicates: {count} {mode}d"
            + (f", {empty} empty dir(s) pruned" if empty else "")
        )
        return {
            "count": count,
            "total_size": total_size,
            "mode": mode,
            "incomplete": incomplete,
        }

    def _run_stale_pass(
        self,
        db: ChubDB,
        instances: List[str],
        asset_dirs: List[str],
        mode: str,
        logger: Logger,
    ) -> Dict[str, Any]:
        """Find stale-duplicate assets in ``asset_dirs`` and act on them per ``mode``."""
        skipped = {"count": 0, "total_size": 0, "mode": mode, "skipped": True}
        if mode not in VALID_STALE_MODES:
            logger.error(
                f"Invalid stale_duplicates_mode '{mode}'. "
                f"Must be one of: {', '.join(sorted(VALID_STALE_MODES))}"
            )
            return skipped

        if not asset_dirs:
            logger.warning(
                "Stale-duplicate cleanup enabled but asset_dirs is empty; skipping."
            )
            return skipped

        valid_dirs = self._authorized_asset_dirs(asset_dirs, logger)
        if not valid_dirs:
            return skipped

        if not instances:
            logger.error(
                "Stale-duplicate cleanup enabled but no Radarr or Sonarr instance selected; "
                "cannot build a comparison set."
            )
            return {"count": 0, "total_size": 0, "mode": mode, "incomplete": True}
        canonical = self._build_canonical_folder_map(db, instances)
        if not canonical:
            logger.warning(
                "No canonical folders for the configured instances — check that "
                "the orphan instances name your Radarr/Sonarr instances."
            )
            return skipped
        dupes = self._scan_stale_duplicates(valid_dirs, canonical)
        total = sum(d["size"] for d in dupes)
        logger.info(
            f"Found {len(dupes)} stale duplicate(s) ({format_bytes(total)})."
        )
        return self._execute_stale_mode(dupes, mode, logger)

    def _run_orphan_pass(
        self,
        db: ChubDB,
        instances: List[str],
        asset_dirs: List[str],
        mode: str,
        include_collections: bool,
        logger: Logger,
        ignore_titles: Optional[List[str]] = None,
        collections: Optional[List[dict]] = None,
    ) -> Dict[str, Any]:
        """Act on assets matching no library title; callers refresh the cache first."""
        skip = self._orphan_pass_skip(mode, asset_dirs, logger)
        if skip:
            return skip

        if not instances:
            logger.error(
                "Orphan asset cleanup enabled but no instances selected; "
                "cannot build a comparison set."
            )
            skipped = {"count": 0, "total_size": 0, "mode": mode, "skipped": True}
            return {**skipped, "incomplete": True}

        orphans = self._find_orphans(
            db,
            instances,
            asset_dirs,
            include_collections,
            logger,
            ignore_titles,
            collections,
        )
        if orphans is None:
            return {"count": 0, "total_size": 0, "mode": mode, "skipped": True}
        return self._execute_orphan_mode(orphans, mode, logger)

    @staticmethod
    def _orphan_pass_skip(
        mode: str, asset_dirs: List[str], logger: Logger
    ) -> Optional[Dict[str, Any]]:
        """Skipped stats when the orphan pass cannot run as set, else None."""
        if mode not in VALID_ORPHAN_MODES:
            logger.error(
                f"Invalid orphan_assets_mode '{mode}'. "
                f"Must be one of: {', '.join(sorted(VALID_ORPHAN_MODES))}"
            )
            return {"count": 0, "total_size": 0, "mode": mode, "skipped": True}
        if not asset_dirs:
            logger.warning(
                "Orphan asset cleanup enabled but asset_dirs is empty; skipping."
            )
            return {"count": 0, "total_size": 0, "mode": mode, "skipped": True}
        return None

    def _find_orphans(
        self,
        db: ChubDB,
        instances: List[str],
        asset_dirs: List[str],
        include_collections: bool,
        logger: Logger,
        ignore_titles: Optional[List[str]] = None,
        collections: Optional[List[dict]] = None,
    ) -> Optional[List[Dict[str, Any]]]:
        """Orphans in the authorized `asset_dirs`; None when the comparison set can't be trusted."""
        valid_dirs = self._authorized_asset_dirs(asset_dirs, logger)
        if not valid_dirs:
            return None

        titles = self._build_library_title_set(
            db, instances, include_collections, collections
        )
        if not titles:
            logger.warning(
                "Library title set is empty for the configured instances — check "
                "that the orphan instances name your Radarr/Sonarr/Lidarr instances. "
                "Skipping to avoid mass deletion."
            )
            return None

        tmdb_ids, tvdb_ids = self._build_library_id_sets(db, instances)
        mbids = self._library_mbids(db, instances)
        # After the reads: an instance deleted before them has no rows to protect its posters.
        names, refusal = resolve_instance_names(
            db, logger, instances, "the orphan check"
        )
        refusal = refusal or _unread_refusal(
            db, names, with_collections=include_collections and collections is None
        )
        if refusal:
            logger.error(refusal)
            return None
        ignore_keys = {
            normalize_titles(t) for t in (ignore_titles or []) if t and t.strip()
        }
        ignore_keys.discard("")

        logger.info(
            f"Comparison set: {len(titles)} normalized titles, "
            f"{len(tmdb_ids)} tmdb / {len(tvdb_ids)} tvdb / {len(mbids)} MusicBrainz ids across "
            f"{len(instances)} instance(s)."
            + (f" Ignoring {len(ignore_keys)} title(s)." if ignore_keys else "")
        )

        orphans = self._scan_orphan_assets(
            valid_dirs, titles, tmdb_ids, tvdb_ids, ignore_keys, mbids
        )
        total_size = sum(item["size"] for item in orphans)
        logger.info(f"Found {len(orphans)} orphan assets ({format_bytes(total_size)}).")
        return orphans

    def _scan_orphan_assets(
        self,
        asset_dirs: List[str],
        library_titles: Set[str],
        tmdb_ids: Optional[Set[int]] = None,
        tvdb_ids: Optional[Set[int]] = None,
        ignore_keys: Optional[Set[str]] = None,
        mbids: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Images in ``asset_dirs`` that no check spares, and dead links unless the breaker trips."""
        # Check 0 flags a dead link first; checks 1-3 can only spare a file, never flag one
        ids = (tmdb_ids or set(), tvdb_ids or set(), mbids or set())
        ignore_keys = ignore_keys or set()
        orphans: List[Dict[str, Any]] = []
        dead_links: List[Dict[str, Any]] = []
        unlisted: List[OSError] = []
        total_links = 0
        for asset_dir in asset_dirs:
            restore_real = os.path.realpath(
                os.path.join(asset_dir, ORPHAN_RESTORE_DIR_NAME)
            )
            for root, dirs, files in os.walk(asset_dir, onerror=unlisted.append):
                # Don't scan the restore subdir itself.
                root_real = os.path.realpath(root)
                if root_real == restore_real or root_real.startswith(
                    restore_real + os.sep
                ):
                    dirs[:] = []
                    continue
                folder_raw = os.path.basename(root.rstrip(os.sep))
                # Parent-folder title — in Kometa asset_folders layouts the media
                # title lives on the folder, not the bare asset filename.
                folder_key = normalize_titles(folder_raw)
                folder_known = not library_titles.isdisjoint(_folder_keys(root))
                for fname in files:
                    if not fname.lower().endswith(ASSET_IMAGE_EXTS):
                        continue
                    parsed = _asset_title(fname, folder_raw)
                    key = normalize_titles(parsed)
                    if not key and not folder_key:
                        continue

                    fpath = os.path.join(root, fname)

                    # 0. Dead link: flagged before checks 1-3, even when its title matches;
                    # counted for the breaker. A live link falls through to them.
                    if os.path.islink(fpath):
                        total_links += 1
                        if not os.path.exists(fpath):  # exists() follows the link
                            dead_links.append(
                                {
                                    "path": fpath,
                                    "asset_dir": asset_dir,
                                    "parsed": parsed,
                                    "key": key,
                                    "size": 0,
                                    "reason": "dead_link",
                                }
                            )
                            continue

                    # 1. Ignore list: spares any file check 0 did not flag.
                    if key in ignore_keys or folder_key in ignore_keys:
                        continue

                    # 2. ID match on the filename's id, else the folder's, read RAW before normalization
                    # strips it. A hit spares the file; a miss falls through to the title check.
                    if _id_in_library((fname, folder_raw), *ids):
                        continue

                    # 3. Title — filename- or folder-derived.
                    if folder_known or (key or _name_key(os.path.splitext(fname)[0])) in library_titles:
                        continue

                    orphans.append(
                        {
                            "path": fpath,
                            "asset_dir": asset_dir,
                            "parsed": parsed,
                            "key": key,
                            "size": _disk_size(fpath),
                        }
                    )
        self._report_unlisted(unlisted, "orphan", asset_dirs)

        # Fold in the dead links unless so many are broken that their volume is
        # likely unmounted: then skip them rather than flag good links.
        if dead_links:
            breaker_tripped = (
                total_links >= DEAD_LINK_MIN_FOR_RATIO
                and len(dead_links) / total_links > DEAD_LINK_MAX_BROKEN_RATIO
            )
            if breaker_tripped:
                self.logger.warning(
                    f"Dead-symlink sweep skipped: {len(dead_links)}/{total_links} "
                    "links appear broken — likely an unmounted link target, not "
                    "stale assets. Check the source mount and re-run."
                )
            else:
                self.logger.info(
                    f"Dead-symlink sweep: {len(dead_links)} broken link(s) flagged."
                )
                orphans.extend(dead_links)
        return orphans

    def _execute_orphan_mode(
        self, orphans: List[Dict[str, Any]], mode: str, logger: Logger
    ) -> Dict[str, Any]:
        """Dispatch report/move/remove on the orphan-asset list."""
        count = left = 0
        total_size = 0
        touched_dirs: Set[str] = set()
        log = _PassLog(logger)

        for item in orphans:
            if self.is_cancelled():  # the rest wait for the next run
                break
            path = item["path"]
            size = item["size"]
            if mode == "report":
                label = "DEAD LINK" if item.get("reason") == "dead_link" else "ORPHAN"
                logger.info(f"  [{label}] {path} (parsed='{item['parsed']}')")
                count += 1
                total_size += size
                continue
            # Orphans are files: the walk lists a folder link under dirs
            if not self._clear_asset(path, item["asset_dir"], False, mode, log, ""):
                left += 1
                continue
            count += 1
            total_size += size
            touched_dirs.add(item["asset_dir"])

        incomplete = log.left("Orphan cleanup", left)
        self._fs.report_refusals(logger, "Orphan cleanup")
        # Prune empty dirs left behind by move/remove, on a re-read config: the
        # loop above can run for minutes, and None must skip the sweep entirely.
        empty_dirs = 0
        if touched_dirs:
            invalidate_kometa_assets_cache()
            sweep_config = self._live_config(log)  # a loss left() named stays one ERROR
            if sweep_config is not None:
                empty_dirs = sum(
                    self._fs.clean_empty_dirs(d, sweep_config, self.logger)
                    for d in touched_dirs
                )

        logger.info(
            f"   → orphan scan: {count} {mode}d"
            + (f", {empty_dirs} empty dir(s) pruned" if empty_dirs else "")
        )
        return {
            "count": count,
            "total_size": total_size,
            "mode": mode,
            "found": len(orphans),
            "incomplete": incomplete,
        }


def _unread_refusal(
    db: ChubDB, names: List[str], with_collections: bool
) -> Optional[str]:
    """Why ``names`` cannot be compared: a library not read yet. None when all are."""
    from backend.util.config import load_config  # call-time lookup: tests patch it

    config = load_config().instances
    reads = [(kind, kind, db.media) for kind in ARR_KINDS]
    if with_collections:
        reads.append(("plex", COLLECTIONS_SCOPE, db.collection))
    unread = []
    for kind, scope, table in reads:
        cached, configured = table.instance_names(), getattr(config, kind, None) or {}
        for name in (n for n in names if n in configured):
            # Nothing reads an instance that is off: only removed rows count against it.
            detail = configured[name]
            off = not detail.enabled or detail.enabled_libraries == []
            has_rows = off or name in cached
            if not db.sync_state.is_read(scope, name, has_rows):
                unread.append(name)
    if not unread:
        return None
    return (
        f"CHUB has not read the whole library of {', '.join(unread)} yet, so the "
        "orphan check cannot tell which posters are in use. Sync it on the Instances "
        "page. If that does not help, check that it is enabled, reachable and not "
        "empty, and that a Plex has its libraries enabled, or take it off the "
        "instance list."
    )


def run_orphan_assets_pass(
    db: ChubDB,
    instances: List[str],
    asset_dirs: List[str],
    mode: str,
    logger: Logger,
    include_collections: bool = True,
    ignore_titles: Optional[List[str]] = None,
    is_cancelled: Callable[[], bool] = lambda: False,
) -> Dict[str, Any]:
    """The orphan pass on its own, as poster_renamerr runs it after a rename."""
    cleanarr = AssetPasses(logger, is_cancelled)
    return cleanarr._run_orphan_pass(
        db=db,
        instances=instances,
        asset_dirs=asset_dirs,
        mode=mode,
        include_collections=include_collections,
        logger=logger,
        ignore_titles=ignore_titles,
    )


def _refresh_orphan_scope(
    db: ChubDB, logger: Logger, scope: Dict[str, Any], purpose: str
) -> Tuple[Optional[Dict[str, Any]], str]:
    """`scope` for the re-check of one listed file, or (None, why not)."""
    scope, why = _refresh_libraries(db, logger, scope, purpose)
    if scope is None:
        return None, why
    # A large Lidarr takes minutes to sync, and the scan that listed the file has synced it already
    synced = [n for n in scope["music"] if db.sync_state.age_seconds("lidarr", n) is not None]
    return _with_kept_art(db, logger, scope, purpose, synced)


def _refresh_libraries(
    db: ChubDB, logger: Logger, scope: Dict[str, Any], purpose: str
) -> Tuple[Optional[Dict[str, Any]], str]:
    """`scope` with its Radarr and Sonarr re-synced and its Lidarrs under "music", or (None, why not)."""
    from backend.util.config import load_config  # call-time lookup: tests patch it

    names, refusal = (
        resolve_instance_names(db, logger, scope["instances"], purpose)
        if scope["instances"]
        else (
            [],
            f"No Library Instances are selected for {purpose}: pick your "
            "Radarr/Sonarr/Lidarr instances under Library Instances in the Poster "
            "Cleanarr settings.",
        )
    )
    if refusal:
        logger.error(refusal)
        return None, refusal
    config = load_config()
    music = music_only_names(config)
    # Music has no tmdb or tvdb id, so the stale pass must not wait for a Lidarr
    arrs = [n for n in names if n not in music]
    if not resync_media(db, logger, arrs, purpose=purpose):
        return None, (
            f"Could not refresh {', '.join(arrs)} for {purpose}; check that each "
            "instance is enabled and reachable."
        )
    lidarrs = [n for n in names if n in music]
    lidarrs += [n for n in art_placing_lidarr(config) if n not in names]
    return {**scope, "instances": arrs, "music": lidarrs}, ""


def _with_kept_art(
    db: ChubDB, logger: Logger, scope: Dict[str, Any], purpose: str, synced: Iterable[str] = ()
) -> Tuple[Optional[Dict[str, Any]], str]:
    """`scope` plus its Lidarrs, re-synced but for the ``synced`` ones, and its collections, or (None, why)."""
    scope = dict(scope)
    music = scope.pop("music")
    unsynced = [n for n in music if n not in synced]
    if not resync_media(db, logger, unsynced, purpose=purpose):
        why = (
            f"Could not refresh {', '.join(unsynced)} for {purpose}; check that each is enabled, "
            "reachable and has artists. The orphan check needs each Lidarr that is selected in "
            "Poster Cleanarr, Poster Renamerr or Asset Renamerr."
        )
        logger.error(why)
        return None, why
    scope["instances"] = scope["instances"] + music
    return _with_collections(db, logger, scope, purpose)


def _with_collections(
    db: ChubDB, logger: Logger, scope: Dict[str, Any], purpose: str
) -> Tuple[Optional[Dict[str, Any]], str]:
    """`scope` plus its Plex instances' live collections when kept, or (None, why)."""
    scope = dict(scope)
    plex = scope.pop("plex_instances")
    if not scope["include_collections"]:
        return scope, ""
    names, refusal = (
        resolve_instance_names(db, logger, plex, purpose, read_live=True)
        if plex
        else (
            [],
            f"Include Collections is on, but no Plex instance is selected for "
            f"{purpose}: pick one under Plex Instance(s) in the Poster Cleanarr "
            "settings, or turn Include Collections off.",
        )
    )
    if refusal:
        logger.error(refusal)
        return None, refusal
    collections = plex_collections(db, logger, names, purpose)
    if collections is None:
        return None, (
            f"Could not read the collections of {', '.join(names)} for {purpose}; "
            "check that each instance is enabled and reachable."
        )
    instances = scope["instances"] + names
    return {**scope, "instances": instances, "collections": collections}, ""


def scan_kometa_assets(
    db: ChubDB, logger: Logger, *, force: bool = False
) -> Dict[str, Any]:
    """Scan the Kometa asset dirs read-only; ``force`` skips the cached result."""
    # Walks the asset dirs: call it on a worker thread (the kometa_assets_scan job), never the event loop
    if not force:
        cached = get_cached_kometa_assets()
        if cached is not None:
            return cached

    from backend.util.config import load_config

    started_generation = kometa_cache_generation()
    scope = AssetPasses._orphan_scope(load_config().poster_cleanarr)
    # The page keeps its old lists on a failed scan; an empty one would read as "all cleaned up"
    scope, why = _refresh_libraries(db, logger, scope, "the Kometa scan")
    if scope is None:
        raise RuntimeError(why)
    instances = scope["instances"]
    asset_dirs = scope["asset_dirs"]
    ca = AssetPasses(logger)

    canonical = ca._build_canonical_folder_map(db, instances)
    stale_raw = ca._scan_stale_duplicates(asset_dirs, canonical)
    match = _stale_plex_match_map(db, [d["id"] for d in stale_raw])
    stale = [
        {
            "rating_key": (match.get(d["id"]) or {}).get("rating_key"),
            "plex_title": (match.get(d["id"]) or {}).get("title", ""),
            "plex_year": (match.get(d["id"]) or {}).get("year"),
            "name": d["name"],
            "canonical": d["canonical"],
            "canonical_folder": d["canonical_folder"],
            "canonical_present": d["canonical_present"],
            "size": d["size"],
            "folder": d["folder"],
            "asset_dir": d["asset_dir"],
            # d["id"] is a ("tvdb"|"tmdb", int) tuple — flatten to the same
            # "<src>:<id>" form find_duplicates emits as `identity`.
            "identity": f"{d['id'][0]}:{d['id'][1]}",
        }
        for d in stale_raw
    ]

    orphans, orphan_error = _scan_orphans(ca, db, logger, scope)
    result = {
        "stale": stale,
        "orphans": orphans,
        "orphan_error": orphan_error,
        "unlisted": list(ca._unlisted_notes),
        "stats": {"stale_count": len(stale), "orphan_count": _count(orphans)},
    }
    cache_kometa_scan(result, started_generation)
    return result


def _scan_orphans(
    ca: AssetPasses, db: ChubDB, logger: Logger, scope: Dict[str, Any]
) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """The job's orphan set, which the UI deletes from, or (None, why) without it."""
    scope, why = _with_kept_art(db, logger, scope, "the Kometa scan")
    if scope is None:
        return None, why
    orphans = ca._find_orphans(db, logger=logger, **scope)
    if orphans is None:  # why is logged where the comparison set failed
        return None, (
            "Could not check the orphans: no asset directory could be read, or "
            "there were no titles to compare against. See the server log."
        )
    return _orphan_rows(orphans), ""


def _count(rows: Optional[List[Dict[str, Any]]]) -> Optional[int]:
    """How many ``rows``; None when they could not be scanned."""
    return None if rows is None else len(rows)


def _orphan_rows(orphans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Orphans in the shape the Poster Cleanarr page lists them."""
    return [
        {"path": o["path"], "parsed": o.get("parsed"), "size": o["size"]}
        for o in orphans
    ]


def delete_orphan_asset(
    db: ChubDB, path: str, config: ChubConfig, logger: Logger
) -> Tuple[
    Literal["deleted", "not_orphan", "failed", "unavailable"],
    Optional[List[Dict[str, Any]]],
]:
    """Remove one file only if the cleanup job would flag it now; also returns the orphans left."""
    ca = AssetPasses(logger)
    scope = AssetPasses._orphan_scope(config.poster_cleanarr)
    scope, _ = _refresh_orphan_scope(db, logger, scope, "the orphan delete")
    if scope is None:
        return "unavailable", None
    orphans = ca._find_orphans(db, logger=logger, **scope)
    # An untrusted comparison set gives no verdict and no list: an empty one would
    # read as "nothing left" and wipe the page's list.
    if orphans is None:
        return "unavailable", None
    # Exact match against a fresh scan, never a confinement check alone: the
    # allowed roots also cover media dirs.
    item = next((o for o in orphans if o["path"] == path), None)
    if item is None:
        # This re-check is fresher than a cached scan that may still list the path.
        invalidate_kometa_assets_cache()
        return "not_orphan", _orphan_rows(orphans)
    removed = ca._fs.remove_confined(item["path"], config, logger)
    if removed:
        logger.info(f"UI orphan delete: {item['path']}")
        parent = os.path.dirname(item["path"])
        # Never prune a configured asset dir, including one nested inside another.
        asset_roots = {
            os.path.realpath(os.path.expanduser(d)) for d in scope["asset_dirs"]
        }
        if parent not in asset_roots:
            try:
                ca._fs.rmdir_confined(parent, config, logger)
            except OSError:
                pass  # the folder still holds other assets
    # After the unlink, so a scan straddling it never caches the deleted file.
    invalidate_kometa_assets_cache()
    ca._fs.report_refusals(logger, "Orphan delete")
    if not removed:
        return "failed", _orphan_rows(orphans)
    return "deleted", _orphan_rows([o for o in orphans if o["path"] != path])
