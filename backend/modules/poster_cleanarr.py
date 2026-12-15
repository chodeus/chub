# modules/poster_cleanarr.py

import errno
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
import zipfile
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

from PIL import Image, UnidentifiedImageError

from backend.util.base_module import ChubModule
from backend.util.config import ChubConfig
from backend.util.connector import (
    plex_collections,
    resolve_instance_names,
    resync_media,
)
from backend.util.constants import (
    ASSET_IMAGE_EXTENSIONS,
    asset_type_regex,
    tmdb_id_regex,
    tvdb_id_regex,
)
from backend.util.database import ChubDB
from backend.util.file_ops import removing_takes
from backend.util.helper import create_table
from backend.util.logger import Logger
from backend.util.notification import NotificationManager
from backend.util.normalization import normalize_titles, parse_asset_filename
from backend.util.poster_cleanarr_settings import VALID_MODES
from backend.util.path_safety import containing_root, resolve_confined
from backend.util.public_error import PublicError
from backend.util.paths import get_config_dir

# EXIF tag id Kometa writes onto its generated overlay images. Used by the
# overlays_only mode to skip user-uploaded customs (which lack the tag).
KOMETA_OVERLAY_EXIF_TAG = 0x04BC
KOMETA_OVERLAY_EXIF_VALUE = "overlay"

# In-memory TTL cache for the read-only Kometa stale/orphan scan. A background
# job warms it via `scan_kometa_assets(force=True)`; the API reads it through
# `get_cached_kometa_assets()` so the (potentially large) asset-dir walk never
# runs on the FastAPI event loop. Mirrors the cache in util/plex_metadata.py.
_KOMETA_CACHE_TTL_SEC = 300
_kometa_cache_lock = threading.Lock()
_kometa_cache: Dict[str, Any] = {}
# Bumped by every invalidation: a scan that straddles one must not repopulate.
_kometa_cache_generation = 0


def _first_int_id(regex, names: Tuple[str, ...]) -> Optional[int]:
    """Return the first integer id `regex` finds across `names` (filename then
    folder), or None. Used to pull {tmdb-N}/{tvdb-N} off a raw asset path
    BEFORE normalization strips the id block."""
    for name in names:
        match = regex.search(name)
        if match:
            try:
                return int(match.group(1))
            except (ValueError, TypeError):
                return None
    return None


def format_bytes(size: int) -> str:
    """Format byte count into human-readable string."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


def _normalize_lib(name: str) -> str:
    """Case-insensitive library-name key (mirrors Connector._normalize_library_name)."""
    return name.strip().lower() if isinstance(name, str) else ""


def _held_files(restore_dir: str) -> Tuple[List[str], List[str], List[OSError]]:
    """Undotted .jpgs outside hidden folders, those in one, and each listing error."""
    held: List[str] = []
    hidden: List[str] = []
    unlisted: List[OSError] = []
    # os.walk, not glob: glob '**' follows a folder link out of the restore folder.
    for root, _dirs, files in os.walk(restore_dir, onerror=unlisted.append):
        parts = os.path.relpath(root, restore_dir).split(os.sep)
        in_hidden = any(p.startswith(".") and p != os.curdir for p in parts)
        (hidden if in_hidden else held).extend(
            os.path.join(root, name)
            for name in files
            if name.endswith(".jpg") and not name.startswith(".")
        )
    return held, hidden, unlisted


def _tally_files(folder: str) -> Tuple[int, int]:
    """How many files are under ``folder``, and their total size."""
    count = total_size = 0
    for root, _dirs, files in os.walk(folder):
        for filename in files:
            count += 1
            try:
                total_size += os.path.getsize(os.path.join(root, filename))
            except OSError:
                pass  # counted; its size is unknown
    return count, total_size


def _bundle_root(path: str) -> Optional[str]:
    """The realpath'd ``.bundle`` directory enclosing a Plex metadata file.

    Returns None when the path isn't inside a ``.bundle`` (never happens for a
    scanned bloat file, but the caller then treats it as "library unknown").
    """
    cur = os.path.dirname(os.path.realpath(path))
    while cur and not cur.endswith(".bundle"):
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent
    return cur or None


VALID_ORPHAN_MODES = {"report", "move", "remove"}
VALID_STALE_MODES = {"report", "move", "remove"}
ASSET_IMAGE_EXTS = ASSET_IMAGE_EXTENSIONS
RESTORE_DIR_NAME = "Poster Cleanarr Restore"
ORPHAN_RESTORE_DIR_NAME = ".chub_orphan_restore"
# What a flat placement adds after its folder name: "", "_logo", "_Season01_logo"..., then the extension.
_FLAT_SUFFIX = re.compile(r"(?:_[A-Za-z0-9]+)*\.\w+$")
PLEX_DB_NAME = "com.plexapp.plugins.library.db"
DB_MAX_AGE_HOURS = 2
# Without a local copy the database comes from Plex, which can stall a busy Plex: wait for idle first.
PLEX_IDLE_WAIT = 30 * 60
PLEX_IDLE_POLL = 30

# Dead-symlink sweep circuit-breaker: if at least this many links are scanned
# and more than this fraction are broken, assume the link target volume is
# unmounted (which makes EVERY link look broken) rather than the assets being
# stale — skip the sweep instead of mass-flagging good links.
DEAD_LINK_MIN_FOR_RATIO = 20
DEAD_LINK_MAX_BROKEN_RATIO = 0.5

MODE_LABELS = {
    "report": {"ed": "Reported", "ing": "Reporting"},
    "move": {"ed": "Moved", "ing": "Moving"},
    "remove": {"ed": "Removed", "ing": "Removing"},
    "restore": {"ed": "Restored", "ing": "Restoring"},
    "clear": {"ed": "Cleared", "ing": "Clearing"},
    "nothing": {"ed": "Skipped", "ing": "Skipping"},
}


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
        # Refused paths log no error here: _report_refusals gives them their line
        if self._first:
            self._logger.error(
                f"{what} left {left} asset(s) in place, such as: "
                f"{self._first.rstrip('.')}; "
                "per-item detail at debug level."
            )
        self._reported = True
        return left > 0


class CleanupFailed(PublicError):
    """The run could not do what its mode asks, so its job must not report success."""

    public = "the cleanup could not finish"
    retryable = False  # a retry would rerun any pass that already ran
    already_logged = True  # each is logged as an ERROR where it is found

    def __init__(self) -> None:
        super().__init__(self.public)  # job and CLI logs print str(e)


class UnknownMode(CleanupFailed):
    """The mode is none of VALID_MODES."""

    public = "unknown mode"


class PlexPathMissing(CleanupFailed):
    """plex_path is unset, missing, or lacks the folders the mode needs."""

    public = "the Plex path is not set or not a Plex data folder"


class PlexUnreadable(CleanupFailed):
    """No Plex server or database to read, so the bloat pass could not run."""

    public = "Plex data could not be read"


class RestoreDirPending(CleanupFailed):
    """Report, Move and Remove wait until the restore directory is emptied."""

    public = "the restore directory holds moved images: run Restore or Clear first"


class RestoreDirLinked(CleanupFailed):
    """Restore refuses a restore directory that is a link."""

    public = "the restore directory is a link, not a folder: nothing was restored"


class FilesLeft(CleanupFailed):
    """Some files the mode acts on were left as they were; raised after the report."""

    public = "some files could not be moved, restored or removed"


class AssetsLeft(CleanupFailed):
    """An orphan or stale-duplicate pass could not check or clean every asset."""

    public = "the orphan or stale-duplicate pass could not finish"


class PlexUnreadableAssetsLeft(PlexUnreadable):
    """PlexUnreadable, and an orphan or stale-duplicate pass fell short too."""

    public = f"{PlexUnreadable.public}, and {AssetsLeft.public}"


class PlexBusy(PlexUnreadable):
    """Plex showed tasks at every check of the wait, so its database was never asked for."""

    public = "Plex stayed busy, so its database was not downloaded"


class PlexBusyAssetsLeft(PlexBusy):
    """PlexBusy, and an orphan or stale-duplicate pass fell short too."""

    public = f"{PlexBusy.public}, and {AssetsLeft.public}"


class FilesAndAssetsLeft(FilesLeft):
    """FilesLeft, and an orphan or stale-duplicate pass fell short too."""

    public = f"{FilesLeft.public}, and {AssetsLeft.public}"


# The bloat pass falls short with one of these; each names the asset passes too
_AND_ASSETS_LEFT = {
    PlexUnreadable: PlexUnreadableAssetsLeft,
    PlexBusy: PlexBusyAssetsLeft,
    FilesLeft: FilesAndAssetsLeft,
}


class PosterCleanarr(ChubModule):
    # Per-pass refusal tally behind _refuse/_report_refusals. Class level because
    # shim callers build the module with object.__new__, skipping __init__.
    _refused_paths = 0
    _dirs_refused = False  # a refused or unlisted asset dir, or no live config
    _unlisted_notes: Tuple[str, ...] = ()  # each unlisted-folder message, for the page
    _cancel_event: Optional[threading.Event] = None

    def __init__(self, logger: Optional[Logger] = None) -> None:
        super().__init__(logger=logger)
        self.plex_path: str = getattr(self.config, "plex_path", "")
        self.mode: str = getattr(self.config, "mode", "report")
        self.working_dir: str = self._get_working_dir()

    def _get_working_dir(self) -> str:
        """Get working directory for DB storage."""
        working = os.path.join(get_config_dir(), "poster_cleanarr")
        os.makedirs(working, exist_ok=True)
        return working

    # =========================================================================
    # Main entry
    # =========================================================================

    def run(self) -> Optional[Dict[str, Any]]:
        """Run the cleanup; its counts, as the report and notification show them."""
        try:
            start_time = time.time()
            metadata_dir = (
                os.path.join(self.plex_path, "Metadata") if self.plex_path else ""
            )
            restore_dir = (
                os.path.join(self.plex_path, RESTORE_DIR_NAME) if self.plex_path else ""
            )
            self._check_runnable(restore_dir)
            # Raised once the asset passes and the report have run.
            shortfall: Optional[CleanupFailed] = None

            # Banner
            label = MODE_LABELS.get(self.mode, {})
            table = [
                ["Poster Cleanarr"],
                [
                    f"Mode: {self.mode.capitalize()} — {label.get('ing', '')} bloat images"
                ],
            ]
            self.logger.info(create_table(table))

            # === Bloat image operations ===
            bloat_stats = {"count": 0, "total_size": 0, "files": []}

            if self.mode in ("report", "move", "remove"):
                try:
                    db_path = self._plex_db_path()  # None once the run is cancelled
                except PlexUnreadable as failed:
                    db_path, shortfall = None, failed
                if db_path is not None:
                    # Query in-use images
                    db_start = time.time()
                    in_use = self._query_in_use_images(db_path)
                    db_elapsed = time.time() - db_start
                    self.logger.info(
                        f"Found {len(in_use)} in-use images in Plex DB ({db_elapsed:.1f}s)"
                    )

                    # Scan for bloat
                    scan_start = time.time()
                    bloat_list = self._scan_bloat_images(metadata_dir, in_use)
                    scan_elapsed = time.time() - scan_start
                    flagged = len(bloat_list)  # unfiltered, for the 0 in-use check

                    # target_paths override: the API enqueues jobs with a
                    # specific subset when the user selected tiles in the
                    # Poster Cleanarr UI. Filter the bloat list so only
                    # those files are processed. When unset, full library.
                    target_paths = getattr(self.config, "target_paths", None)
                    if isinstance(target_paths, list) and target_paths:
                        wanted = {os.path.realpath(p) for p in target_paths}
                        before = len(bloat_list)
                        bloat_list = [
                            b
                            for b in bloat_list
                            if os.path.realpath(b["path"]) in wanted
                        ]
                        self.logger.info(
                            f"target_paths restricted to {len(bloat_list)} of {before} bloat files"
                        )

                    # Library opt-out (excluded_libraries): drop bloat whose
                    # owning Plex library the user opted out of. This is a
                    # post-classification set-difference — exactly like the
                    # target_paths block above — so it can only REMOVE
                    # candidates, never add one. It NEVER touches the in-use set
                    # (get_in_use_hashes stays global), so an excluded library's
                    # live artwork is still protected regardless. Fail-OPEN: a
                    # bloat file whose bundle can't be resolved to a library is
                    # treated as not-excluded (kept as a candidate = status quo).
                    excluded_libs = {
                        _normalize_lib(n)
                        for n in (
                            getattr(self.config, "excluded_libraries", None) or []
                        )
                        if _normalize_lib(n)
                    }
                    if excluded_libs and bloat_list:
                        from backend.util.plex_metadata import (
                            build_bundle_section_map,
                        )

                        section_map = build_bundle_section_map(db_path, metadata_dir)
                        before = len(bloat_list)
                        kept = []
                        for b in bloat_list:
                            root = _bundle_root(b["path"])
                            lib = section_map.get(root) if root else None
                            if lib is not None and _normalize_lib(lib) in excluded_libs:
                                continue
                            kept.append(b)
                        bloat_list = kept
                        self.logger.info(
                            f"library opt-out excluded {before - len(bloat_list)} of "
                            f"{before} bloat files in libraries {sorted(excluded_libs)}"
                        )

                    total_size = sum(b["size"] for b in bloat_list)
                    self.logger.info(
                        f"Found {len(bloat_list)} bloat images ({format_bytes(total_size)}) "
                        f"in {scan_elapsed:.1f}s"
                    )

                    # Empty in-use set = failed DB read (best-effort), not an
                    # empty library — every mode would flag all artwork as bloat.
                    if not in_use and flagged:
                        self.logger.error(
                            "Plex reported 0 in-use images while "
                            f"{flagged} on-disk images were flagged as "
                            "bloat — treating this as a failed Plex DB read, not "
                            f"an empty library, and skipping '{self.mode}' so no "
                            "custom artwork is reported or removed as bloat. "
                            "Verify the Plex database is readable and re-run."
                        )
                        shortfall = PlexUnreadable()
                    else:
                        # Execute mode
                        bloat_stats = self._execute_mode(
                            bloat_list, self.mode, metadata_dir, restore_dir
                        )

            elif self.mode == "restore":
                bloat_stats = self._execute_restore(restore_dir, metadata_dir)

            elif self.mode == "clear":
                bloat_stats = self._execute_clear(restore_dir)
            if bloat_stats.get("incomplete"):
                shortfall = FilesLeft()

            # === Orphan + stale-duplicate asset cleanup ===
            orphan_stats, stale_stats = self._run_asset_passes()
            shortfall = self._shortfall(shortfall, orphan_stats, stale_stats)

            # === Clean empty directories ===
            empty_dirs = 0
            if self.mode in ("move", "remove") and metadata_dir:
                empty_dirs = self._clean_empty_dirs(metadata_dir)

            # === Report ===
            elapsed = time.time() - start_time
            output = self._build_output(
                bloat_stats, orphan_stats, stale_stats, empty_dirs, elapsed
            )
            self._print_report(output)

            # === Notify ===
            has_activity = (
                bloat_stats.get("count", 0) > 0
                or orphan_stats.get("count", 0) > 0
                or stale_stats.get("count", 0) > 0
            )
            if has_activity:
                try:
                    manager = NotificationManager(
                        self.full_config, self.logger, module_name="poster_cleanarr"
                    )
                    manager.send_notification(output)
                except Exception as e:
                    self.logger.error(f"Failed to send notification: {e}")
            if shortfall is not None:
                raise shortfall
            return output

        except KeyboardInterrupt:
            self.logger.info("Keyboard Interrupt detected. Exiting...")
            return None
        except CleanupFailed:
            raise  # logged where it was found
        except Exception as e:
            self.logger.error("\n\nAn error occurred:\n", exc_info=True)
            raise CleanupFailed() from e  # not retried; public_reason reads e's kind
        finally:
            self.logger.log_outro()

    def _check_runnable(self, restore_dir: str) -> None:
        """Raise unless the mode is known, Plex is set up and no restore is pending."""
        if self.mode not in VALID_MODES:
            self.logger.error(
                f"Invalid mode '{self.mode}'. Must be one of: {', '.join(sorted(VALID_MODES))}"
            )
            raise UnknownMode()
        if self.mode != "nothing" and not self._validate_plex_path():
            raise PlexPathMissing()
        if self.mode in ("move", "remove", "report") and os.path.isdir(restore_dir):
            self.logger.error(
                f"Cannot run in '{self.mode}' mode while '{RESTORE_DIR_NAME}' directory exists. "
                f"Run in 'restore' mode to recover files or 'clear' mode to delete them first."
            )
            raise RestoreDirPending()

    # =========================================================================
    # Plex path validation
    # =========================================================================

    def _validate_plex_path(self) -> bool:
        """Validate plex_path exists and has expected structure."""
        if not self.plex_path:
            self.logger.error(
                "plex_path is not configured. Set it in poster_cleanarr config."
            )
            return False
        if not os.path.isdir(self.plex_path):
            self.logger.error(f"Plex path does not exist: {self.plex_path}")
            return False

        if self.mode in ("report", "move", "remove"):
            metadata_dir = os.path.join(self.plex_path, "Metadata")
            if not os.path.isdir(metadata_dir):
                self.logger.error(f"Metadata directory not found: {metadata_dir}")
                return False

        return True

    # =========================================================================
    # Plex connection
    # =========================================================================

    def _plex_db_path(self) -> Optional[str]:
        """The Plex database to scan, None once cancelled; PlexUnreadable once the reason is logged."""
        from backend.util.plex_metadata import (
            LOCAL_FILESYSTEMS,
            filesystem_of,
            plex_db_file,
        )

        working_db = os.path.join(self.working_dir, PLEX_DB_NAME)
        if self.config.use_existing_db:
            usable, age_str = self._check_db_age(working_db)
            if usable:
                self.logger.info(f"Reusing existing database ({age_str} old)")
                return working_db
        source = plex_db_file(self.plex_path)
        disk = filesystem_of(source)
        if disk not in LOCAL_FILESYSTEMS:
            where = (
                f"at {source} is on {disk or 'an unknown filesystem'}, not a local disk"
            )
        elif self._copy_plex_db(source, working_db):
            return working_db
        else:
            where = f"at {source} could not be copied"
        self.logger.info(
            f"Plex's database {where}, so it is downloaded from Plex once Plex is idle."
        )
        plex_server = self._get_plex_server()  # logs why it has none
        if plex_server is None:
            raise PlexUnreadable()
        if not self._wait_until_idle(plex_server):
            return None
        db_path = self._download_db(plex_server, working_db)
        if db_path is None:
            self.logger.error("Failed to retrieve Plex database. Aborting image scan.")
            raise PlexUnreadable()
        return db_path

    def _get_plex_server(self):
        """Select the configured Plex instance and connect (with retry).

        Selection is module-specific (tolerates Radarr/Sonarr entries mixed into
        the same `instances` list for the orphan-asset comparison set); the
        connect+retry loop is the shared plex.connect_plex_with_retry.
        """
        instances = self.config.instances
        plex_instances = self.full_config.instances.plex

        if not instances:
            # Require an explicit instance selection — never auto-pick. Module
            # wiring should be intentional, not inferred from "there's only
            # one configured anyway."
            self.logger.error(
                "No Plex instances selected for poster_cleanarr. "
                "Pick one in Settings → Modules → Poster Cleanarr → Plex Instances "
                f"(available: {sorted(plex_instances) or 'none'})."
            )
            return None

        # Pick the first configured instance that is a Plex one.
        instance_name = next((n for n in instances if n in plex_instances), None)
        if instance_name is None:
            self.logger.error(
                "No Plex instance found among the selected instances "
                f"{list(instances)}. Available Plex instances: {sorted(plex_instances) or 'none'}."
            )
            return None

        instance_detail = plex_instances[instance_name]
        url = instance_detail.url
        token = instance_detail.api

        if not url or not token:
            self.logger.error(
                f"Plex instance '{instance_name}' is missing url or api token."
            )
            return None

        from backend.util.plex import connect_plex_with_retry

        return connect_plex_with_retry(
            url,
            token,
            self.logger,
            instance_name=instance_name,
            timeout=self.config.timeout,
            linear_backoff=True,  # preserve poster_cleanarr's escalating wait
        )

    # =========================================================================
    # Plex database retrieval
    # =========================================================================

    def _copy_plex_db(self, source: str, working_db: str) -> bool:
        """Copy Plex's database from its folder without asking Plex; False once the reason is logged."""
        from backend.util.plex_metadata import snapshot_db

        self.logger.info(f"Copying Plex's database from {source}...")
        start = time.time()
        try:
            snapshot_db(source, working_db)
        except (OSError, sqlite3.Error) as e:
            self.logger.warning(f"Could not copy Plex's database from {source}: {e}")
            return False
        self.logger.info(f"Database copied ({time.time() - start:.1f}s).")
        return True

    def _wait_until_idle(self, plex_server) -> bool:
        """True once Plex is idle, False on cancel; PlexBusy after PLEX_IDLE_WAIT, PlexUnreadable if Plex can't say."""
        deadline = time.monotonic() + PLEX_IDLE_WAIT
        told: List[str] = []
        while True:
            if self.is_cancelled():
                return False
            try:
                tasks = sorted(
                    {a.title or a.type or "a task" for a in plex_server.activities}
                )
            except Exception as e:
                self.logger.error(
                    f"Could not ask Plex what it is doing, so its database was not downloaded: {e}"
                )
                raise PlexUnreadable() from e
            if not tasks:
                return True
            if time.monotonic() >= deadline:
                break
            if tasks != told:
                self.logger.info(
                    f"Plex is busy ({', '.join(tasks)}); waiting for it to finish "
                    "before asking for its database."
                )
                told = tasks
            self._pause(PLEX_IDLE_POLL)
        self.logger.error(
            f"Plex was still busy after {PLEX_IDLE_WAIT // 60} minutes ({', '.join(tasks)}), "
            "so its database was not downloaded: asking a busy Plex for it can stall Plex. "
            "Give CHUB and Plex the same local-disk path to Plex's folder (on Unraid, "
            "a pool path such as /mnt/cache/appdata/plex for both, not /mnt/user) and "
            "CHUB copies it without asking Plex."
        )
        raise PlexBusy()

    def _pause(self, seconds: float) -> None:
        """Sleep ``seconds``, waking early on cancel."""
        if self._cancel_event is None:
            time.sleep(seconds)
        else:
            self._cancel_event.wait(seconds)

    def _check_db_age(self, db_path: str) -> Tuple[bool, str]:
        """Check if database file exists and is less than DB_MAX_AGE_HOURS old."""
        if not os.path.exists(db_path):
            return False, ""
        mtime = os.path.getmtime(db_path)
        age_seconds = time.time() - mtime
        age_hours = age_seconds / 3600
        age_minutes = int(age_seconds / 60)

        if age_hours < DB_MAX_AGE_HOURS:
            return True, f"{age_minutes}m"
        return False, f"{age_minutes}m"

    def _download_db(self, plex_server, dest_path: str) -> Optional[str]:
        """Download Plex database via API."""
        try:
            self.logger.info("Downloading Plex database via API...")
            temp_dir = os.path.join(self.working_dir, "temp")
            os.makedirs(temp_dir, exist_ok=True)

            # Request database backup from Plex
            url = f"{plex_server._baseurl}/diagnostics/databases"
            headers = {
                "X-Plex-Token": plex_server._token,
                "Accept": "application/octet-stream",
            }

            import requests

            response = requests.get(
                url, headers=headers, stream=True, timeout=self.config.timeout
            )
            response.raise_for_status()

            # Save to temp file
            temp_file = os.path.join(temp_dir, "plex_db_download")
            total_size = int(response.headers.get("content-length", 0))
            downloaded = 0
            last_logged_pct = -1

            with open(temp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        pct = int(downloaded / total_size * 100)
                        if pct % 20 == 0 and pct != last_logged_pct:
                            self.logger.info(f"Downloading database... {pct}%")
                            last_logged_pct = pct

            # Check if it's a ZIP or raw DB
            try:
                with zipfile.ZipFile(temp_file, "r") as zf:
                    # Find the database file in the ZIP
                    db_files = [
                        n
                        for n in zf.namelist()
                        if "com.plexapp.plugins.library.db" in n
                        or n.startswith("databaseBackup")
                    ]
                    if db_files:
                        # Validate extracted path stays within temp_dir (zip traversal protection)
                        target_path = os.path.realpath(
                            os.path.join(temp_dir, db_files[0])
                        )
                        if not target_path.startswith(
                            os.path.realpath(temp_dir) + os.sep
                        ):
                            self.logger.error(
                                f"Zip path traversal detected: {db_files[0]}"
                            )
                            shutil.rmtree(temp_dir, ignore_errors=True)
                            return None
                        zf.extract(db_files[0], temp_dir)
                        extracted = os.path.join(temp_dir, db_files[0])
                        shutil.move(extracted, dest_path)
                    else:
                        self.logger.error("Database file not found in ZIP archive.")
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        return None
            except zipfile.BadZipFile:
                # Not a ZIP, treat as raw database
                shutil.move(temp_file, dest_path)

            # Cleanup temp
            shutil.rmtree(temp_dir, ignore_errors=True)

            self.logger.info("Database downloaded successfully.")
            return dest_path

        except Exception as e:
            self.logger.error(f"Failed to download database: {e}")
            return None

    # =========================================================================
    # Image analysis
    # =========================================================================

    def _query_in_use_images(self, db_path: str) -> Set[str]:
        """Query Plex for in-use image filenames.

        Delegates to the single canonical scan in plex_metadata so the set of
        protected columns (IN_USE_IMAGE_COLUMNS — thumb/art/banner/clear-logo/
        square-art) stays identical to the API-side bloat report and can't drift.
        """
        from backend.util.plex_metadata import get_in_use_hashes

        return get_in_use_hashes(db_path, logger=self.logger)

    def _scan_bloat_images(
        self, metadata_dir: str, in_use: Set[str]
    ) -> List[Dict[str, Any]]:
        """Walk Metadata directory and find bloat images."""
        from backend.util.plex_metadata import walk_metadata

        bloat: List[Dict[str, Any]] = []

        for root, dirs, files in walk_metadata(metadata_dir):
            if self.is_cancelled():
                break

            # Skip Contents directories (Plex internal bundles)
            if "Contents" in root.split(os.sep):
                continue

            for filename in files:
                # Plex custom images have no file extension (no dot in name)
                if "." in filename:
                    continue

                # If filename is not in the in-use set, it's bloat
                if filename not in in_use:
                    filepath = os.path.join(root, filename)
                    try:
                        size = os.path.getsize(filepath)
                    except OSError:
                        size = 0
                    bloat.append({"path": filepath, "size": size, "name": filename})

        return bloat

    # =========================================================================
    # Mode execution
    # =========================================================================

    @staticmethod
    def _is_kometa_overlay(path: str) -> bool:
        """True if the image at `path` carries Kometa's overlay EXIF marker.

        Plex uploads are stored extensionless, which `Image.open` handles fine
        (PIL detects format from magic bytes). Anything we can't open or read
        EXIF from is treated as "not a Kometa overlay" so overlays_only mode
        leaves it alone — that's the conservative direction (skip rather than
        delete on uncertainty)."""
        try:
            with Image.open(path) as img:
                exif = img.getexif()
                return exif.get(KOMETA_OVERLAY_EXIF_TAG) == KOMETA_OVERLAY_EXIF_VALUE
        except (UnidentifiedImageError, OSError, ValueError):
            return False

    def _execute_mode(
        self,
        bloat_list: List[Dict[str, Any]],
        mode: str,
        metadata_dir: str,
        restore_dir: str,
    ) -> Dict[str, Any]:
        """Execute the chosen mode on bloat files."""
        count = 0
        total_size = 0
        label = MODE_LABELS.get(mode, {})
        overlays_only = bool(getattr(self.config, "overlays_only", False))
        ignored_non_overlay = 0
        failed = 0

        if not bloat_list:
            self.logger.info("No bloat images found. Plex metadata is clean!")
            return {"count": 0, "total_size": 0, "mode": mode}

        if overlays_only:
            self.logger.info(
                f"overlays_only enabled — only files with the Kometa overlay "
                f"EXIF tag (0x{KOMETA_OVERLAY_EXIF_TAG:04x} == '{KOMETA_OVERLAY_EXIF_VALUE}') will be {label.get('ed', 'processed').lower()}."
            )
        self.logger.info(
            f"{label.get('ing', 'Processing')} {len(bloat_list)} bloat images..."
        )

        for item in bloat_list:
            if self.is_cancelled():
                break

            filepath = item["path"]
            size = item["size"]

            if overlays_only and not self._is_kometa_overlay(filepath):
                self.logger.debug(
                    f"  [SKIP non-overlay] {filepath} (no Kometa EXIF tag)"
                )
                ignored_non_overlay += 1
                continue

            if mode == "report":
                # Per-file audit at DEBUG only — at INFO this drowns the log
                # (3k+ lines per run). INFO carries summary + errors.
                self.logger.debug(f"  [REPORT] {filepath} ({format_bytes(size)})")
                count += 1
                total_size += size

            elif mode == "move":
                try:
                    self._move_file(filepath, metadata_dir, restore_dir)
                    # Destructive ops stay at INFO deliberately — users must be
                    # able to audit what was moved/deleted without debug mode
                    # (pinned by test_execute_mode_remove_logs_per_file_at_info).
                    self.logger.info(f"  [MOVE] {os.path.basename(filepath)}")
                    count += 1
                    total_size += size
                except Exception as e:
                    failed += self._left_in_place(filepath, "move", e)

            elif mode == "remove":
                try:
                    os.remove(filepath)
                    self.logger.info(f"  [REMOVE] {os.path.basename(filepath)}")
                    count += 1
                    total_size += size
                except Exception as e:
                    failed += self._left_in_place(filepath, "remove", e)

        if overlays_only and ignored_non_overlay:
            self.logger.info(
                f"overlays_only: skipped {ignored_non_overlay} non-overlay file(s)."
            )
        self.logger.info(
            f"{label.get('ed', 'Processed')} {count} bloat images ({format_bytes(total_size)})"
        )
        self.logger.info(f"   → bloat scan: {count} {mode}d")
        return {
            "count": count,
            "total_size": total_size,
            "mode": mode,
            "ignored_non_overlay": ignored_non_overlay,
            "incomplete": self._report_left(mode, failed),
        }

    def _report_left(self, mode: str, failed: int) -> bool:
        """Log one ERROR for the bloat files ``mode`` left in place; True if any."""
        if failed:
            self.logger.error(
                f"Could not {mode} {failed} bloat image(s); "
                "per-file detail at debug level."
            )
        return failed > 0

    def _left_in_place(self, filepath: str, verb: str, e: Exception) -> bool:
        """Debug-log a failed move or remove; False when the file was gone already."""
        if isinstance(e, FileNotFoundError) and not os.path.lexists(filepath):
            name = os.path.basename(filepath)
            self.logger.info(f"  [GONE] {name} was already deleted")
            return False
        self.logger.debug(f"Failed to {verb} {filepath}: {e}")
        return True

    def _execute_restore(self, restore_dir: str, metadata_dir: str) -> Dict[str, Any]:
        """Restore previously moved files from restore directory."""
        if not os.path.isdir(restore_dir):
            self.logger.info(
                f"No '{RESTORE_DIR_NAME}' directory found. Nothing to restore."
            )
            return {"count": 0, "total_size": 0, "mode": "restore"}
        if os.path.islink(restore_dir):
            self.logger.error(
                f"'{RESTORE_DIR_NAME}' is a link, not the folder Move makes: nothing "
                "restored. Replace it with the real folder to restore from it."
            )
            raise RestoreDirLinked()

        count = 0
        total_size = 0
        restore_files, hidden, unlisted = _held_files(restore_dir)

        self.logger.info(f"Restoring {len(restore_files)} files...")

        failed = 0
        for filepath in restore_files:
            if self.is_cancelled():  # the rest stay held for the next Restore
                break
            try:
                size = os.path.getsize(filepath)
                self._restore_file(filepath, restore_dir, metadata_dir)
                self.logger.debug(f"  [RESTORE] {filepath} ({format_bytes(size)})")
                count += 1
                total_size += size
            except Exception as e:
                failed += 1
                self.logger.debug(f"Failed to restore {filepath}: {e}")

        self.logger.info(f"Restored {count} files ({format_bytes(total_size)})")
        cancelled = self.is_cancelled()
        kept = self._report_held(failed, hidden, unlisted) or cancelled
        removed = not kept and self._remove_restore_dir(restore_dir)
        if removed:
            self.logger.info(f"Removed '{RESTORE_DIR_NAME}' directory.")
        return {
            "count": count,
            "total_size": total_size,
            "mode": "restore",
            "incomplete": not (removed or cancelled),
        }

    def _report_held(
        self, failed: int, hidden: List[str], unlisted: List[OSError]
    ) -> bool:
        """One ERROR per problem that keeps the restore directory; True if any."""
        if failed:
            self.logger.error(
                f"{failed} file(s) failed to restore; "
                "per-file detail at debug level. "
                f"Keeping '{RESTORE_DIR_NAME}' directory for retry."
            )
        if hidden:
            self.logger.error(
                f"'{RESTORE_DIR_NAME}' holds {len(hidden)} image(s) in hidden folders, "
                f"which Restore does not put back, such as {hidden[0]}. Keeping the "
                "directory: move out any you want, then run Clear."
            )
        if unlisted:
            self.logger.error(
                f"Could not list {len(unlisted)} folder(s) in '{RESTORE_DIR_NAME}', "
                f"such as {unlisted[0].filename} ({unlisted[0].strerror}). Keeping "
                "the directory: run Restore again once it can be read."
            )
        return bool(failed or hidden or unlisted)

    def _remove_restore_dir(self, restore_dir: str) -> bool:
        """Delete the restore directory; False, logged, when any of it stays."""
        try:
            shutil.rmtree(restore_dir)
        except OSError as e:
            self.logger.error(f"Failed to remove restore directory: {e}")
            return False
        return True

    def _execute_clear(self, restore_dir: str) -> Dict[str, Any]:
        """Permanently delete the restore directory."""
        if not os.path.isdir(restore_dir):
            self.logger.info(
                f"No '{RESTORE_DIR_NAME}' directory found. Nothing to clear."
            )
            return {"count": 0, "total_size": 0, "mode": "clear"}

        count, total_size = _tally_files(restore_dir)
        removed = self._remove_restore_dir(restore_dir)
        if removed:
            self.logger.info(
                f"Cleared '{RESTORE_DIR_NAME}' directory: "
                f"{count} files ({format_bytes(total_size)})"
            )
        else:
            # rmtree stops at its first error: count only what it removed
            left, left_size = _tally_files(restore_dir)
            count, total_size = count - left, total_size - left_size
        return {
            "count": count,
            "total_size": total_size,
            "mode": "clear",
            "incomplete": not removed,
        }

    # =========================================================================
    # File operations
    # =========================================================================

    def _move_file(self, src: str, metadata_dir: str, restore_dir: str) -> None:
        """Move a file to restore directory preserving structure, appending .jpg suffix."""
        relative = os.path.relpath(src, metadata_dir)
        dest = os.path.join(restore_dir, relative) + ".jpg"
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(src, dest)

    def _restore_file(self, src: str, restore_dir: str, metadata_dir: str) -> None:
        """Restore a file from restore directory, stripping .jpg suffix."""
        relative = os.path.relpath(src, restore_dir)
        # Strip .jpg suffix that was added during move
        if relative.endswith(".jpg"):
            relative = relative[:-4]
        dest = os.path.join(metadata_dir, relative)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(src, dest)

    # =========================================================================
    # Orphan asset cleanup
    # =========================================================================

    def _shortfall(
        self, bloat: Optional[CleanupFailed], *stats: Dict[str, Any]
    ) -> Optional[CleanupFailed]:
        """The run's failure: the bloat pass's, the asset passes', or both in one."""
        if not (self._dirs_refused or any(s.get("incomplete") for s in stats)):
            return bloat
        return _AND_ASSETS_LEFT[type(bloat)]() if bloat else AssetsLeft()

    def _run_asset_passes(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Orphan and stale-duplicate passes, after refreshing the media they compare against."""
        orphan_stats: Dict[str, Any] = {"count": 0, "total_size": 0}
        stale_stats: Dict[str, Any] = {"count": 0, "total_size": 0}
        orphans_on = getattr(self.config, "orphan_assets_enabled", False)
        stale_on = getattr(self.config, "stale_duplicates_enabled", False)
        # Restore, Clear and a run already cancelled skip both passes, whatever is set.
        if (
            self.mode in ("restore", "clear")
            or self.is_cancelled()
            or not (orphans_on or stale_on)
        ):
            return orphan_stats, stale_stats
        # Selection from this run's config, so per-run overrides survive
        scope = self._orphan_scope(self.config)
        with ChubDB(logger=self.logger) as db:
            scope, _ = _refresh_libraries(db, self.logger, scope, "the asset check")
            if scope is None:  # why is logged where the refresh failed
                return (
                    {**orphan_stats, "incomplete": orphans_on},
                    {**stale_stats, "incomplete": stale_on},
                )
            if orphans_on and not self.is_cancelled():
                orphan_stats = self._orphan_pass_with_collections(db, scope)
            if stale_on and not self.is_cancelled():
                stale_stats = self._run_stale_pass(
                    db=db,
                    instances=scope["instances"],
                    asset_dirs=scope["asset_dirs"],
                    mode=getattr(self.config, "stale_duplicates_mode", "report"),
                    logger=self.logger,
                )
        return orphan_stats, stale_stats

    def _orphan_pass_with_collections(
        self, db: ChubDB, scope: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Orphan pass; with Include Collections, incomplete if Plex can't be read."""
        mode = getattr(self.config, "orphan_assets_mode", "report")
        # First, so a pass that cannot run is skipped, not failed by the Plex read
        skip = self._orphan_pass_skip(mode, scope["asset_dirs"], self.logger)
        if skip:
            return skip
        scope, _ = _with_collections(db, self.logger, scope, "the asset check")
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

    def _refuse(self, logger: Logger, message: str) -> None:
        """Tally one refusal, keeping its per-path detail at debug."""
        self._refused_paths += 1
        logger.debug(message)

    def _report_refusals(self, logger: Logger, what: str) -> None:
        """Log one ERROR carrying the tallied refusals, then reset the tally."""
        if self._refused_paths:
            logger.error(
                f"{what}: refused {self._refused_paths} path(s) resolving outside "
                "the allowed roots or their base dir; per-path detail at debug level."
            )
        self._refused_paths = 0

    def _confined_target(
        self, path: str, config: Optional[ChubConfig], logger: Logger
    ) -> Optional[str]:
        """Realpath of `path` if inside a live allowed root, else None (tallied)."""
        real = resolve_confined(path, config) if config is not None else None
        if real is None:
            self._refuse(
                logger,
                f"Target resolves outside the allowed roots, refusing to touch: {path}",
            )
            return None
        return str(real)

    def _walk_open_dir(
        self, real_dir: str, named_dir: str, config: ChubConfig, logger: Logger
    ) -> Optional[int]:
        """Descriptor on `real_dir` (`named_dir` resolved), walked down from `named_dir`'s root."""
        # The root is the trust ANCHOR: its own ancestors are unverifiable from
        # here, so confinement starts at it and every step below refuses a link.
        root = containing_root(os.path.normpath(named_dir), config)
        if root is None:
            logger.error(f"Refusing to open {real_dir}: no allowed root contains it")
            return None
        # Anchored by NAME: a component swapped to a link must not move the walk
        # into whichever other allowed root it now resolves into.
        if real_dir != str(root) and not real_dir.startswith(str(root) + os.sep):
            logger.error(f"Refusing to open {named_dir}: it resolves outside {root}")
            return None
        flags = (
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            dir_fd = os.open(str(root), flags)
        except OSError as e:
            logger.error(f"Refusing to open {real_dir}: root {root} not openable ({e})")
            return None
        rel = os.path.relpath(real_dir, str(root))
        for name in [c for c in rel.split(os.sep) if c and c != os.curdir]:
            try:
                # NEVER re-open the whole string: O_NOFOLLOW only guards the last
                # component, so an intermediate one swapped to a link would escape.
                nxt = os.open(name, flags, dir_fd=dir_fd)
            except OSError as e:
                logger.error(
                    f"Refusing to open {real_dir}: '{name}' is not a plain "
                    f"directory reached from {root} ({e})"
                )
                os.close(dir_fd)
                return None
            os.close(dir_fd)
            dir_fd = nxt
        return dir_fd

    def _confined_parent_fd(
        self, path: str, config: Optional[ChubConfig], logger: Logger
    ) -> Optional[int]:
        """Descriptor on `path`'s confined parent, or None (logged); caller closes."""
        if self._confined_target(path, config, logger) is None:
            return None
        # Confine the PARENT, not the leaf: the leaf is what we act on, and
        # naming it through this descriptor is what closes the race.
        parent = self._confined_target(os.path.dirname(path), config, logger)
        if parent is None or config is None:
            return None
        dir_fd = self._walk_open_dir(parent, os.path.dirname(path), config, logger)
        if dir_fd is None:
            return None
        try:
            # Kept as a cheap SECONDARY check — the walk above is the barrier;
            # this still catches the parent being renamed after it was opened.
            opened, authorized = os.fstat(dir_fd), os.stat(parent)
            if (opened.st_dev, opened.st_ino) != (authorized.st_dev, authorized.st_ino):
                logger.error(f"Refusing to touch {path}: its parent changed under us")
                os.close(dir_fd)
                return None
        except OSError as e:
            logger.error(f"Refusing to touch {path}: parent unverifiable ({e})")
            os.close(dir_fd)
            return None
        return dir_fd

    def _remove_confined(
        self, path: str, config: Optional[ChubConfig], logger: Logger
    ) -> bool:
        """Unlink `path` by name through a descriptor pinned to its confined parent."""
        dir_fd = self._confined_parent_fd(path, config, logger)
        if dir_fd is None:
            return False
        try:
            # NEVER resolve-then-unlink: that deletes a symlink's TARGET. The
            # name is resolved by the kernel against dir_fd, so it can't escape.
            os.unlink(os.path.basename(path), dir_fd=dir_fd)
            return True
        except OSError as e:
            logger.error(f"Failed to remove {path}: {e}")
            return False
        finally:
            os.close(dir_fd)

    def _rmtree_confined(
        self, folder: str, config: Optional[ChubConfig], logger: Logger
    ) -> bool:
        """rmtree `folder` by name through a descriptor on its confined parent."""
        dir_fd = self._confined_parent_fd(folder, config, logger)
        if dir_fd is None:
            return False
        try:
            shutil.rmtree(os.path.basename(folder), dir_fd=dir_fd)
            return True
        except OSError as e:
            logger.error(f"Failed to remove {folder}: {e}")
            return False
        finally:
            os.close(dir_fd)

    def _rmdir_confined(self, dir_path: str, config: ChubConfig) -> bool:
        """rmdir `dir_path` by name through a descriptor on its confined parent."""
        dir_fd = self._confined_parent_fd(dir_path, config, self.logger)
        if dir_fd is None:
            return False
        try:
            # OSError propagates: the sweep's own handler explains the count gap.
            os.rmdir(os.path.basename(dir_path), dir_fd=dir_fd)
            return True
        finally:
            os.close(dir_fd)

    def _anchored_rename(
        self, src: str, dest: str, config: Optional[ChubConfig], logger: Logger
    ) -> Optional[bool]:
        """rename `src` to `dest` through both confined parents; None = cross-device."""
        src_fd = self._confined_parent_fd(src, config, logger)
        if src_fd is None:
            return False
        try:
            dest_parent = self._confined_target(os.path.dirname(dest), config, logger)
            if dest_parent is None or config is None:
                return False
            dest_fd = self._walk_open_dir(
                dest_parent, os.path.dirname(dest), config, logger
            )
            if dest_fd is None:
                return False
            try:
                # Both ends resolved by the kernel against a pinned descriptor,
                # so neither parent can be swapped for a link after the check.
                os.rename(
                    os.path.basename(src),
                    os.path.basename(dest),
                    src_dir_fd=src_fd,
                    dst_dir_fd=dest_fd,
                )
                return True
            except OSError as e:
                if e.errno == errno.EXDEV:
                    return None
                logger.error(f"Failed to move {src}: {e}")
                return False
            finally:
                os.close(dest_fd)
        finally:
            os.close(src_fd)

    def _move_confined(
        self, src: str, dest: str, config: Optional[ChubConfig], logger: Logger
    ) -> bool:
        """Move `src` to `dest`, anchored to both parents; copies only across devices."""
        renamed = self._anchored_rename(src, dest, config, logger)
        if renamed is not None:
            return renamed
        # Cross-device has no anchored primitive: this copy+unlink re-resolves
        # both paths, the one case the descriptor pin cannot cover.
        logger.debug(f"Anchored rename unavailable across devices: {src} -> {dest}")
        try:
            shutil.move(src, dest)
            return True
        except OSError as e:
            logger.error(f"Failed to move {src}: {e}")
            return False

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
            remove = self._rmtree_confined if is_dir else self._remove_confined
            if not remove(path, config, log):
                return False
            log.info(f"  [{tag}REMOVED] {path}")
            return True
        rel = os.path.relpath(path, asset_dir)
        dest = _unused_path(
            os.path.join(asset_dir, ORPHAN_RESTORE_DIR_NAME, rel), is_dir
        )
        if self._confined_target(path, config, log) is None:
            return False
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
        except OSError as e:
            log.error(f"Failed to move {path}: {e}")
            return False
        if not self._move_confined(path, dest, config, log):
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
        ignore_keys = {
            normalize_titles(t) for t in (ignore_titles or []) if t and t.strip()
        }
        ignore_keys.discard("")

        logger.info(
            f"Comparison set: {len(titles)} normalized titles, "
            f"{len(tmdb_ids)} tmdb / {len(tvdb_ids)} tvdb ids across "
            f"{len(instances)} instance(s)."
            + (f" Ignoring {len(ignore_keys)} title(s)." if ignore_keys else "")
        )

        orphans = self._scan_orphan_assets(
            valid_dirs, titles, tmdb_ids, tvdb_ids, ignore_keys
        )
        total_size = sum(item["size"] for item in orphans)
        logger.info(f"Found {len(orphans)} orphan assets ({format_bytes(total_size)}).")
        return orphans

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
        self._report_refusals(logger, "Stale-duplicate cleanup")
        empty = 0
        if touched:
            invalidate_kometa_assets_cache()
            # Re-read before the sweep too, and skip it entirely on None: the
            # weaker base_dir-only floor is for the bloat pass, not for this one.
            sweep_config = self._live_config(log)  # a loss left() named stays one ERROR
            if sweep_config is not None:
                empty = sum(self._clean_empty_dirs(d, sweep_config) for d in touched)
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
        """Detect + act on stale-duplicate asset folders. Mirrors
        _run_orphan_pass's guards: invalid mode / empty asset_dirs / no
        instances all abort to a no-op."""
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
                "Stale-duplicate cleanup enabled but no instances selected; "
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

    def _scan_orphan_assets(
        self,
        asset_dirs: List[str],
        library_titles: Set[str],
        tmdb_ids: Optional[Set[int]] = None,
        tvdb_ids: Optional[Set[int]] = None,
        ignore_keys: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Walk each asset_dir and collect images whose media can't be found in
        the library. A file is flagged as an orphan ONLY when nothing matches —
        every check below can only spare a file, never flag one, mirroring the
        upstream asset_cleanup script's spare-only matching.

        One exception precedes the spare-only checks: a SYMLINK whose target no
        longer exists (a stale link left after a rename, or one whose source was
        removed) is flagged regardless of title — a broken link is dead weight
        even if its name still matches the library. Broken links are tallied
        against total links so an unmounted target (every link looks broken)
        trips a circuit-breaker rather than mass-flagging good links.

        Matching, in priority order, per file:

          1. Ignore list — a normalized title in `ignore_keys` is always spared.
          2. ID match — a ``{tmdb-N}``/``{tvdb-N}`` tag on the filename or parent
             folder whose id is in the library's cached ids spares the file
             (the most reliable signal). An id MISS is neutral: it falls through
             to the title check rather than flagging, so a stale/renamed id
             whose title still matches is kept.
          3. Title — matched by EITHER the filename-derived title OR the parent
             folder's title (asset-type tag stripped first). This keeps Kometa
             asset_folders layouts safe: ``<Title (Year)>/logo.png`` resolves
             via the folder, ``<Title (Year)>_logo.png`` via the filename — so
             asset_renamerr's additional artwork and Kometa's own
             ``poster.jpg``/``logo.png`` aren't mis-flagged.
        """
        tmdb_ids = tmdb_ids or set()
        tvdb_ids = tvdb_ids or set()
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
                for fname in files:
                    if not fname.lower().endswith(ASSET_IMAGE_EXTS):
                        continue
                    # Strip an asset-type tag (" - Logo"/"_Background"/…) so a
                    # flat "Title (Year)_logo.png" keys on the media title, not
                    # "titlelogo".
                    parsed = asset_type_regex.sub("", parse_asset_filename(fname))
                    parsed = parsed.strip(" -_")
                    key = normalize_titles(parsed)
                    if not key and not folder_key:
                        continue

                    fpath = os.path.join(root, fname)

                    # 0. Dead symlink — flag a link whose target is gone BEFORE
                    # the spare-only checks below, so a stale link is caught even
                    # when its title still matches. Tallied for the circuit-
                    # breaker; healthy links fall through to normal matching.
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

                    # 1. Ignore list — always spared.
                    if key in ignore_keys or folder_key in ignore_keys:
                        continue

                    # 2. ID match — extract the id from the RAW filename
                    # (preferred) or folder, before normalization strips it.
                    # A hit spares the file; a miss falls through to the title
                    # check (spare-only — never flags on an id miss alone).
                    names = (fname, folder_raw)
                    tmdb_id = _first_int_id(tmdb_id_regex, names)
                    if tmdb_id is not None and tmdb_id in tmdb_ids:
                        continue
                    tvdb_id = _first_int_id(tvdb_id_regex, names)
                    if tvdb_id is not None and tvdb_id in tvdb_ids:
                        continue

                    # 3. Title — filename- or folder-derived.
                    if key in library_titles or folder_key in library_titles:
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

        # Fold in confirmed dead links — unless an implausibly large share of
        # links are broken, which means the target volume is likely unmounted
        # (not that the links are stale): skip the sweep to avoid mass deletion.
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
        self._report_refusals(logger, "Orphan cleanup")
        # Prune empty dirs left behind by move/remove, on a re-read config: the
        # loop above can run for minutes, and None must skip the sweep entirely.
        empty_dirs = 0
        if touched_dirs:
            invalidate_kometa_assets_cache()
            sweep_config = self._live_config(log)  # a loss left() named stays one ERROR
            if sweep_config is not None:
                empty_dirs = sum(
                    self._clean_empty_dirs(d, sweep_config) for d in touched_dirs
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

    # =========================================================================
    # Empty directory cleanup
    # =========================================================================

    def _clean_empty_dirs(
        self, base_dir: str, config: Optional[ChubConfig] = None
    ) -> int:
        """Remove empty dirs bottom-up, never escaping `base_dir`; `config` confines further."""
        count = 0
        # Trailing sep so a sibling like `<base>_old` can't pass the prefix test.
        floor = os.path.realpath(base_dir).rstrip(os.sep) + os.sep
        for root, dirs, files in os.walk(base_dir, topdown=False):
            for dir_name in dirs:
                dir_path = os.path.join(root, dir_name)
                try:
                    if os.listdir(dir_path):
                        continue
                    # base_dir is the ONLY floor the bloat pass has (it passes no
                    # config), so it is checked before the allowed-roots check.
                    if not os.path.realpath(dir_path).startswith(floor):
                        self._refuse(
                            self.logger,
                            f"Refusing to remove {dir_path}: it resolves outside "
                            f"the tree being pruned ({base_dir})",
                        )
                        continue
                    # Confine at the rmdir, not at the walk: a component swapped
                    # to a symlink mid-sweep resolves outside the roots.
                    if config is None:
                        # The bloat pass passes no config, so it has no allowed
                        # root to anchor against — the floor above is its guard.
                        os.rmdir(dir_path)
                    elif not self._rmdir_confined(dir_path, config):
                        continue
                    count += 1
                except OSError as e:
                    # Dir vanished, became non-empty, or permissions — skip,
                    # but leave a trace so the count discrepancy is explainable.
                    self.logger.debug(f"Could not remove empty dir {dir_path}: {e}")
        self._report_refusals(self.logger, "Empty-dir sweep")
        return count

    # =========================================================================
    # Reporting
    # =========================================================================

    def _build_output(
        self,
        bloat_stats: Dict[str, Any],
        orphan_stats: Dict[str, Any],
        stale_stats: Dict[str, Any],
        empty_dirs: int,
        elapsed: float,
    ) -> Dict[str, Any]:
        """Build structured output for logging and notifications."""
        return {
            "mode": self.mode,
            "bloat": {
                "count": bloat_stats.get("count", 0),
                "size": bloat_stats.get("total_size", 0),
                "size_human": format_bytes(bloat_stats.get("total_size", 0)),
                "ignored_non_overlay": bloat_stats.get("ignored_non_overlay", 0),
            },
            "orphan": {
                "count": orphan_stats.get("count", 0),
                "size": orphan_stats.get("total_size", 0),
                "size_human": format_bytes(orphan_stats.get("total_size", 0)),
                "mode": orphan_stats.get("mode", ""),
                "skipped": bool(orphan_stats.get("skipped")),
            },
            "stale": {
                "count": stale_stats.get("count", 0),
                "size": stale_stats.get("total_size", 0),
                "size_human": format_bytes(stale_stats.get("total_size", 0)),
                "mode": stale_stats.get("mode", ""),
                "skipped": bool(stale_stats.get("skipped")),
            },
            "empty_dirs": empty_dirs,
            "elapsed": round(elapsed, 1),
        }

    @staticmethod
    def _pass_row(name: str, stats: Dict[str, Any]) -> Optional[List[str]]:
        """The report row of an asset pass; None when the pass is off."""
        if not (stats["count"] > 0 or stats.get("mode")):
            return None
        if stats.get("skipped"):
            return [f"{name} (Skipped)", "—", "—"]
        label = MODE_LABELS.get(stats.get("mode", "report"), {}).get("ed", "Processed")
        return [f"{name} ({label})", str(stats["count"]), stats["size_human"]]

    def _print_report(self, output: Dict[str, Any]) -> None:
        """Print formatted summary report."""
        mode_label = MODE_LABELS.get(output["mode"], {}).get("ed", "Processed")

        summary_rows = [
            ["Category", "Count", "Space Recovered"],
            [
                f"Bloat Images ({mode_label})",
                str(output["bloat"]["count"]),
                output["bloat"]["size_human"],
            ],
        ]

        for name, key in (("Orphan Assets", "orphan"), ("Stale Duplicates", "stale")):
            row = self._pass_row(name, output[key])
            if row:
                summary_rows.append(row)

        if output["empty_dirs"] > 0:
            summary_rows.append(
                [
                    "Empty Directories",
                    str(output["empty_dirs"]),
                    "—",
                ]
            )

        ignored_non_overlay = output["bloat"].get("ignored_non_overlay", 0)
        if ignored_non_overlay:
            summary_rows.append(
                [
                    "Skipped (non-overlay)",
                    str(ignored_non_overlay),
                    "—",
                ]
            )

        self.logger.info(create_table(summary_rows))

        self.logger.info(f"\nCompleted in {output['elapsed']}s")


def run_orphan_assets_pass(
    db: ChubDB,
    instances: List[str],
    asset_dirs: List[str],
    mode: str,
    logger: Logger,
    include_collections: bool = True,
    ignore_titles: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Shared entry point used by poster_renamerr (and any future caller) to
    invoke the orphan-asset cleanup without spinning up a full PosterCleanarr
    instance. Reuses the same implementation by binding a minimal shim that
    exposes the helper methods.
    """
    cleanarr = PosterCleanarr.__new__(PosterCleanarr)
    cleanarr.logger = logger
    return cleanarr._run_orphan_pass(
        db=db,
        instances=instances,
        asset_dirs=asset_dirs,
        mode=mode,
        include_collections=include_collections,
        logger=logger,
        ignore_titles=ignore_titles,
    )


def run_stale_duplicates_pass(
    db: ChubDB,
    instances: List[str],
    asset_dirs: List[str],
    mode: str,
    logger: Logger,
) -> Dict[str, Any]:
    """Shared entry point so poster_renamerr (or any future caller) can run the
    stale-duplicate pass without a full PosterCleanarr instance."""
    cleanarr = PosterCleanarr.__new__(PosterCleanarr)
    cleanarr.logger = logger
    return cleanarr._run_stale_pass(
        db=db, instances=instances, asset_dirs=asset_dirs, mode=mode, logger=logger
    )


def _stale_plex_match_map(db: ChubDB, ids: list) -> dict:
    """Map ('tvdb'|'tmdb', id) -> {rating_key, title, year} for live media, via
    media_cache.plex_mapping_id -> plex_media_cache. The Plex title+year let the
    UI attach a stale folder to its poster row even when the cached rating_key
    has drifted from Plex's live metadata (a re-add / re-match mints a new key,
    so the cached plex_id no longer matches the on-disk bundle). Missing
    mappings are simply absent from the result."""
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


def _refresh_orphan_scope(
    db: ChubDB, logger: Logger, scope: Dict[str, Any], purpose: str
) -> Tuple[Optional[Dict[str, Any]], str]:
    """`scope` with instances resolved and re-synced, or (None, why not)."""
    scope, why = _refresh_libraries(db, logger, scope, purpose)
    if scope is None:
        return None, why
    return _with_collections(db, logger, scope, purpose)


def _refresh_libraries(
    db: ChubDB, logger: Logger, scope: Dict[str, Any], purpose: str
) -> Tuple[Optional[Dict[str, Any]], str]:
    """`scope` with its Library Instances resolved and re-synced, or (None, why not)."""
    names, refusal = (
        resolve_instance_names(db, logger, scope["instances"], purpose)
        if scope["instances"]
        else (
            [],
            f"No Library Instances are selected for {purpose}: pick your "
            "Radarr/Sonarr instances under Library Instances in the Poster "
            "Cleanarr settings.",
        )
    )
    if refusal:
        logger.error(refusal)
        return None, refusal
    if not resync_media(db, logger, names, purpose=purpose):
        return None, (
            f"Could not refresh {', '.join(names)} for {purpose}; check that each "
            "instance is enabled and reachable."
        )
    return {**scope, "instances": names}, ""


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
    """Walk the Kometa assets dir once and return {stale, orphans, stats}.

    Read-only — never deletes. Detection reuses PosterCleanarr so this matches
    the cleanup job exactly. Cached for `_KOMETA_CACHE_TTL_SEC` unless `force`;
    the background `kometa_assets_scan` job calls this with force=True on a
    worker thread so the asset-dir walk never blocks the event loop.
    """
    if not force:
        cached = get_cached_kometa_assets()
        if cached is not None:
            return cached

    from backend.util.config import load_config

    with _kometa_cache_lock:
        started_generation = _kometa_cache_generation
    scope = PosterCleanarr._orphan_scope(load_config().poster_cleanarr)
    # The page keeps its old lists on a failed scan; an empty one would read as "all cleaned up"
    scope, why = _refresh_libraries(db, logger, scope, "the Kometa scan")
    if scope is None:
        raise RuntimeError(why)
    instances = scope["instances"]
    asset_dirs = scope["asset_dirs"]
    ca = PosterCleanarr.__new__(PosterCleanarr)
    ca.logger = logger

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
    with _kometa_cache_lock:
        if _kometa_cache_generation == started_generation:
            _kometa_cache["kometa"] = {"_ts": time.time(), "data": result}
    return result


def _scan_orphans(
    ca: "PosterCleanarr", db: ChubDB, logger: Logger, scope: Dict[str, Any]
) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """The job's orphan set, which the UI deletes from, or (None, why) without it."""
    scope, why = _with_collections(db, logger, scope, "the Kometa scan")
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
    ca = PosterCleanarr.__new__(PosterCleanarr)
    ca.logger = logger
    scope = PosterCleanarr._orphan_scope(config.poster_cleanarr)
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
    removed = ca._remove_confined(item["path"], config, logger)
    if removed:
        logger.info(f"UI orphan delete: {item['path']}")
        parent = os.path.dirname(item["path"])
        # Never prune a configured asset dir, including one nested inside another.
        asset_roots = {
            os.path.realpath(os.path.expanduser(d)) for d in scope["asset_dirs"]
        }
        if parent not in asset_roots:
            try:
                ca._rmdir_confined(parent, config)
            except OSError:
                pass  # the folder still holds other assets
    # After the unlink, so a scan straddling it never caches the deleted file.
    invalidate_kometa_assets_cache()
    ca._report_refusals(logger, "Orphan delete")
    if not removed:
        return "failed", _orphan_rows(orphans)
    return "deleted", _orphan_rows([o for o in orphans if o["path"] != path])
