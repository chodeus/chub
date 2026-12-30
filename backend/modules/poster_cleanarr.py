# modules/poster_cleanarr.py

import os
import shutil
import sqlite3
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional, Set, Tuple

from PIL import Image, UnidentifiedImageError

from backend.modules.asset_passes import AssetPasses
from backend.util.base_module import ChubModule
from backend.util.confined_fs import ConfinedFS
from backend.util.helper import create_table, format_bytes
from backend.util.instance_names import PLEX_TURNED_OFF, turned_off
from backend.util.logger import Logger
from backend.util.notification import NotificationManager
from backend.util.poster_cleanarr_settings import VALID_MODES, selected_plex_instance
from backend.util.public_error import PublicError
from backend.util.paths import get_config_dir

# EXIF tag id Kometa writes onto its generated overlay images. Used by the
# overlays_only mode to skip user-uploaded customs (which lack the tag).
KOMETA_OVERLAY_EXIF_TAG = 0x04BC
KOMETA_OVERLAY_EXIF_VALUE = "overlay"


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


RESTORE_DIR_NAME = "Poster Cleanarr Restore"
PLEX_DB_NAME = "com.plexapp.plugins.library.db"
DB_MAX_AGE_HOURS = 2
# Without a local copy the database comes from Plex, which can stall a busy Plex: wait for idle first.
PLEX_IDLE_WAIT = 30 * 60
PLEX_IDLE_POLL = 30

MODE_LABELS = {
    "report": {"ed": "Reported", "ing": "Reporting"},
    "move": {"ed": "Moved", "ing": "Moving"},
    "remove": {"ed": "Removed", "ing": "Removing"},
    "restore": {"ed": "Restored", "ing": "Restoring"},
    "clear": {"ed": "Cleared", "ing": "Clearing"},
    "nothing": {"ed": "Skipped", "ing": "Skipping"},
}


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


class PlexTurnedOff(PlexUnreadable):
    """The Plex server picked is turned off, so CHUB asks nothing of it."""

    public = PLEX_TURNED_OFF


class PlexTurnedOffAssetsLeft(PlexTurnedOff):
    """PlexTurnedOff, and an orphan or stale-duplicate pass fell short too."""

    public = f"{PlexTurnedOff.public}, and {AssetsLeft.public}"


class FilesAndAssetsLeft(FilesLeft):
    """FilesLeft, and an orphan or stale-duplicate pass fell short too."""

    public = f"{FilesLeft.public}, and {AssetsLeft.public}"


# The bloat pass falls short with one of these; each names the asset passes too
_AND_ASSETS_LEFT = {
    PlexUnreadable: PlexUnreadableAssetsLeft,
    PlexBusy: PlexBusyAssetsLeft,
    PlexTurnedOff: PlexTurnedOffAssetsLeft,
    FilesLeft: FilesAndAssetsLeft,
}


class PosterCleanarr(ChubModule):
    _dirs_refused = False  # set by _run_asset_passes, read by _shortfall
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
            unlisted = 0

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
                    bloat_list, unlisted = self._scan_bloat_images(metadata_dir, in_use)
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
                empty_dirs = ConfinedFS().clean_empty_dirs(
                    metadata_dir, None, self.logger
                )

            # === Report ===
            elapsed = time.time() - start_time
            output = self._build_output(
                {**bloat_stats, "unlisted": unlisted},
                orphan_stats,
                stale_stats,
                empty_dirs,
                elapsed,
                shortfall,
            )
            self._print_report(output)

            # === Notify ===
            has_activity = (
                bloat_stats.get("count", 0) > 0
                or orphan_stats.get("count", 0) > 0
                or stale_stats.get("count", 0) > 0
                or unlisted > 0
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
        from backend.util.plex_metadata import off_local_disk, plex_db_file

        self._refuse_turned_off()
        working_db = os.path.join(self.working_dir, PLEX_DB_NAME)
        if self.config.use_existing_db:
            usable, age_str = self._check_db_age(working_db)
            if usable:
                self.logger.info(f"Reusing existing database ({age_str} old)")
                return working_db
        source = plex_db_file(self.plex_path)
        off_disk = off_local_disk(source)
        if off_disk:
            where = f"at {source} is {off_disk}"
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

    def _refuse_turned_off(self) -> None:
        """PlexTurnedOff when the picked server is off; another's database would call every image bloat."""
        plex = self.full_config.instances.plex
        name = selected_plex_instance(self.config.instances, plex)
        if name is not None and turned_off(plex, name):
            self.logger.error(
                f"{name}: disabled in Settings → Instances; skipping the bloat image pass."
            )
            raise PlexTurnedOff()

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

        instance_name = selected_plex_instance(instances, plex_instances)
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
        from backend.util.plex_metadata import SAME_DISK_PATH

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
            f"{SAME_DISK_PATH} and CHUB copies it without asking Plex."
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
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Bloat images under Metadata, and how many folders could not be listed."""
        from backend.util.plex_metadata import unlisted_warning, walk_metadata

        bloat: List[Dict[str, Any]] = []
        unlisted: List[OSError] = []

        for root, dirs, files in walk_metadata(metadata_dir, onerror=unlisted.append):
            if self.is_cancelled():
                break

            # Skip Contents directories (Plex internal bundles)
            if "Contents" in root.split(os.sep):
                continue

            for filename in files:
                # Plex custom images have no extension; one Plex uses is not bloat
                if "." in filename or filename in in_use:
                    continue
                filepath = os.path.join(root, filename)
                try:
                    size = os.path.getsize(filepath)
                except OSError:
                    size = 0
                bloat.append({"path": filepath, "size": size, "name": filename})

        if unlisted:
            self.logger.warning(unlisted_warning(unlisted))
        return bloat, len(unlisted)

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

    def _run_asset_passes(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Orphan and stale-duplicate stats; keeps whether an asset dir was refused for _shortfall."""
        passes = AssetPasses(self.logger, self.is_cancelled)
        stats = passes.run(self.config, self.mode)
        self._dirs_refused = passes.dirs_refused
        return stats

    def _shortfall(
        self, bloat: Optional[CleanupFailed], *stats: Dict[str, Any]
    ) -> Optional[CleanupFailed]:
        """The run's failure: the bloat pass's, the asset passes', or both in one."""
        if not (self._dirs_refused or any(s.get("incomplete") for s in stats)):
            return bloat
        return _AND_ASSETS_LEFT[type(bloat)]() if bloat else AssetsLeft()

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
        shortfall: Optional[CleanupFailed],
    ) -> Dict[str, Any]:
        """Build structured output for logging and notifications."""
        return {
            "mode": self.mode,
            "bloat": {
                "count": bloat_stats.get("count", 0),
                "size": bloat_stats.get("total_size", 0),
                "size_human": format_bytes(bloat_stats.get("total_size", 0)),
                "ignored_non_overlay": bloat_stats.get("ignored_non_overlay", 0),
                "unlisted": bloat_stats.get("unlisted", 0),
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
            "shortfall": shortfall.public if shortfall else None,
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

        bloat = output["bloat"]
        for name, count in (
            ("Empty Directories", output["empty_dirs"]),
            ("Skipped (non-overlay)", bloat.get("ignored_non_overlay", 0)),
            ("Skipped (unlisted folders)", bloat.get("unlisted", 0)),
        ):
            if count > 0:
                summary_rows.append([name, str(count), "—"])

        self.logger.info(create_table(summary_rows))

        self.logger.info(f"\nCompleted in {output['elapsed']}s")

