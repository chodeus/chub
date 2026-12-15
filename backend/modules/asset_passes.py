"""What the Kometa stale and orphan passes share, and the cache of their scan."""

import json
import os
import stat
import threading
import time
from functools import cached_property
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.util.config import ChubConfig
from backend.util.confined_fs import ConfinedFS
from backend.util.constants import ASSET_IMAGE_EXTENSIONS
from backend.util.database import ChubDB
from backend.util.logger import Logger
from backend.util.path_safety import resolve_confined

ASSET_IMAGE_EXTS = ASSET_IMAGE_EXTENSIONS
ORPHAN_RESTORE_DIR_NAME = ".chub_orphan_restore"

# In-memory TTL cache for the read-only Kometa stale/orphan scan. A background
# job warms it via `scan_kometa_assets(force=True)`; the API reads it through
# `get_cached_kometa_assets()` so the (potentially large) asset-dir walk never
# runs on the FastAPI event loop. Mirrors the cache in util/plex_metadata.py.
_KOMETA_CACHE_TTL_SEC = 300
_kometa_cache_lock = threading.Lock()
_kometa_cache: Dict[str, Any] = {}
# Bumped by every invalidation: a scan that straddles one must not repopulate.
_kometa_cache_generation = 0


def get_cached_kometa_assets() -> Optional[Dict[str, Any]]:
    """Return the cached Kometa stale/orphan scan, or None if unscanned/stale.
    Walk-free read path for the API — never triggers a scan."""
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
    """What the stale and orphan passes share; a base of PosterCleanarr, which sets logger."""

    # Class level because shim callers build the module with object.__new__,
    # skipping __init__.
    _dirs_refused = False  # a refused or unlisted asset dir, or no live config
    _unlisted_notes: Tuple[str, ...] = ()  # each unlisted-folder message, for the page
    logger: Logger

    @cached_property
    def _fs(self) -> ConfinedFS:
        """Confined file ops and their refusal tally, built on first use (shims too)."""
        return ConfinedFS()

    def _live_config(self, logger: Logger) -> Optional[ChubConfig]:
        """Config as it is on disk now, or None (logged) so callers fail closed."""
        # Never self.full_config: that snapshot is taken at construction, so a
        # root removed since would still authorize. Lazy import keeps it patchable.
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
            self._dirs_refused = True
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
                self._dirs_refused = True
                continue
            authorized.append(str(real))
        return authorized

    def _report_unlisted(
        self, unlisted: List[OSError], scan: str, asset_dirs: List[str]
    ) -> None:
        """Unlisted asset dirs: ERROR + _dirs_refused; folders inside them: WARNING."""
        # A folder gone since it was found holds nothing left to check
        unread = [e for e in unlisted if not isinstance(e, FileNotFoundError)]
        roots = [e for e in unread if e.filename in asset_dirs]
        if roots:
            text = _unlisted_text(scan, roots, "asset dir(s)")
            self.logger.error(text)
            self._unlisted_notes += (text,)
            self._dirs_refused = True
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
        """Titles of `instances`: media plus `collections`, or the cache if kept."""
        wanted = set(instances)
        titles: Set[str] = set()

        def _absorb(row: dict) -> None:
            if row.get("instance_name") not in wanted:
                return
            nt = row.get("normalized_title")
            if nt:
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
        if include_collections and collections is None:
            collections = db.collection.get_all()
        for row in collections or ():
            _absorb(row)

        return titles

    def _build_library_id_sets(
        self, db: ChubDB, instances: List[str]
    ) -> Tuple[Set[int], Set[int]]:
        """Sets of (tmdb_ids, tvdb_ids) across media_cache for the configured
        instances. Collections are deliberately excluded: a collection's
        tmdb_id is a TMDB *collection* id, a different namespace from a movie's
        tmdbId, so mixing them risks a false ID match."""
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
