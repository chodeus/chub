# util/database/__init__.py

import sqlite3
import threading
from typing import List, Optional, Sequence, Tuple

from backend.util.paths import get_db_path
from backend.util.logger import Logger

from .border_state import BorderState
from .card_uploads import CardUploads
from .collection_cache import CollectionCache
from .db_base import DatabaseBase, escape_like
from .episode_cards import EpisodeCards
from .gdrive_preset_notice import GdrivePresetNotice
from .holiday import HolidayStatus
from .maintenance import DbMaintenance
from .media_asset_matches import MediaAssetMatches
from .media_cache import MediaCache
from .media_metadata import (
    INCOMPLETE_METADATA_FIELDS,
    NEVER_POPULATED_FIELDS,
    is_missing_value,
)
from .module_due import ModuleDue
from .music_art import MusicArtRecords
from .music_images_cache import MusicImagesCache
from .nohl_profiles import NohlProfiles
from .plex_cache import PlexCache
from .poster_cache import PosterCache
from .run_state import RunState
from .schema import SchemaManager
from .stats import Stats
from .sync_state import SyncState
from .system_health import SystemHealth
from .tagarr_files import TagarrFiles, TagarrProfiles, TagarrTags, TagarrUpgrades
from .tmdb_id_cache import TmdbIdCache
from .tmdb_details_cache import TmdbDetailsCache
from .tmdb_images_cache import TmdbImagesCache
from .fanart_images_cache import FanartImagesCache
from .upgradinatorr_grabs import UpgradinatorrGrabs
from .upgradinatorr_inflight import UpgradinatorrInflight
from .upgradinatorr_progress import UpgradinatorrProgress
from .webhook_cache import WebhookCache
from .worker import DBWorker

# An asset row of an item still in the cache: a deleted item's rows linger.
_LIVE_ASSET_ROW = (
    "((m.target_kind='media' AND m.target_id IN (SELECT id FROM media_cache))"
    " OR (m.target_kind='collection'"
    " AND m.target_id IN (SELECT id FROM collections_cache)))"
)

# records_pick's lookups, by table attribute; each column is indexed (schema.py)
_PICK_LOOKUPS = (
    (
        "media",
        "SELECT 1 FROM media_cache WHERE renamed_file=? AND user_confirmed=1 LIMIT 1",
    ),
    (
        "collection",
        "SELECT 1 FROM collections_cache"
        " WHERE renamed_file=? AND user_confirmed=1 LIMIT 1",
    ),
    (
        "media_asset_matches",
        "SELECT 1 FROM media_asset_matches m WHERE m.applied_path=?"
        f" AND m.user_confirmed=1 AND {_LIVE_ASSET_ROW} LIMIT 1",
    ),
)

# unstage_path's updates, by table attribute
_UNSTAGE = (
    (
        "media",
        "UPDATE media_cache SET renamed_file=NULL"
        " WHERE renamed_file=? AND user_confirmed IS NOT 1",
    ),
    (
        "collection",
        "UPDATE collections_cache SET renamed_file=NULL"
        " WHERE renamed_file=? AND user_confirmed IS NOT 1",
    ),
)


class ChubDB:
    """
    Main database context manager providing clean access to all database operations.

    Usage:
        with ChubDB(logger) as db:
            results = db.run_state.get_all()

    Features:
    - Lazy initialization of database interfaces
    - Automatic worker cleanup on exit
    - Schema initialization on first use
    - Quiet mode for frequently polled operations
    """

    def __init__(
        self, logger: Logger, db_path: Optional[str] = None, quiet: bool = False
    ):
        """
        Initialize database context manager.

        Args:
            logger: Logger instance for database operations
            db_path: Optional custom database path (defaults to config/chub.db)
            quiet: Suppress debug logging for frequently polled operations
        """
        self.logger = logger
        self.quiet = quiet
        self._initialized = False
        self._schema_initialized = False

        # Determine database path
        if db_path:
            self.db_path = db_path
        else:
            self.db_path = get_db_path()

        # The lock guards the check-then-set in _get_interface: API handlers and
        # worker threads share one ChubDB, and constructing re-runs init_schema.
        self._interfaces = {}
        self._interfaces_lock = threading.Lock()

        # Track created workers for cleanup
        self.created_workers: List[DBWorker] = []

    def __enter__(self) -> "ChubDB":
        """Context manager entry - marks database as ready for use."""
        self._initialized = True
        if not self.quiet:
            self.logger.get_adapter("DATABASE").debug("Database context initialized")
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """Context manager exit - ensures proper cleanup of resources."""
        if not self.quiet:
            self.logger.get_adapter("DATABASE").debug("Cleaning up database context")

        # Clean up workers
        self._cleanup_workers()

        # Clear interfaces
        self._interfaces.clear()
        self._initialized = False

    def _ensure_initialized(self) -> None:
        """Ensure database context is properly initialized."""
        if not self._initialized:
            raise RuntimeError("ChubDB must be used within a context manager")

    def _ensure_schema_initialized(self) -> None:
        """Lazy initialization of database schema."""
        if not self._schema_initialized:
            try:
                DatabaseBase(logger=self.logger, db_path=self.db_path).init_schema(
                    self.db_path
                )
                self._schema_initialized = True
                if not self.quiet:
                    self.logger.get_adapter("DATABASE").debug(
                        "Database schema initialized"
                    )
            except Exception as e:
                self.logger.get_adapter("DATABASE").error(
                    f"Failed to initialize database schema: {e}"
                )
                raise

    def _get_interface(self, interface_name: str, interface_class):
        """
        Generic interface getter with lazy loading.

        Args:
            interface_name: Name of the interface for caching
            interface_class: Class to instantiate for the interface

        Returns:
            Database interface instance
        """
        self._ensure_initialized()
        self._ensure_schema_initialized()

        if interface_name not in self._interfaces:
            with self._interfaces_lock:
                # Re-check inside the lock (another thread may have built it).
                if interface_name not in self._interfaces:
                    self._interfaces[interface_name] = interface_class(
                        logger=self.logger, db_path=self.db_path
                    )

        return self._interfaces[interface_name]

    def extension_interface(self, interface_name: str, interface_class):
        """Public accessor for extension-owned database interfaces.

        Extensions (backend/extensions) can't add properties to ChubDB, so
        they reach their interfaces through this instead — same lazy
        caching as the core properties below.
        """
        return self._get_interface(interface_name, interface_class)

    def _cleanup_workers(self) -> None:
        """Clean up all created workers with proper error handling."""
        for worker in self.created_workers:
            try:
                if hasattr(worker, "running") and worker.running:
                    worker.close()
                    if not self.quiet:
                        self.logger.get_adapter("DATABASE").debug(
                            f"Closed worker: {getattr(worker, 'worker_name', 'UNKNOWN')}"
                        )
            except Exception as e:
                self.logger.get_adapter("DATABASE").warning(
                    f"Error closing worker: {e}"
                )

        self.created_workers.clear()

    # Database interface properties with lazy loading
    @property
    def media(self) -> MediaCache:
        """Access to media cache operations."""
        return self._get_interface("media", MediaCache)

    @property
    def plex(self) -> PlexCache:
        """Access to Plex cache operations."""
        return self._get_interface("plex", PlexCache)

    @property
    def collection(self) -> CollectionCache:
        """Access to collection cache operations."""
        return self._get_interface("collection", CollectionCache)

    @property
    def poster(self) -> PosterCache:
        """Access to poster cache operations."""
        return self._get_interface("poster", PosterCache)

    @property
    def border(self) -> BorderState:
        """Access to border-replacerr skip-gate state."""
        return self._get_interface("border", BorderState)

    @property
    def media_asset_matches(self) -> MediaAssetMatches:
        """Access to per-(media, image_type) asset match provenance."""
        return self._get_interface("media_asset_matches", MediaAssetMatches)

    @property
    def run_state(self) -> RunState:
        """Access to run state operations."""
        return self._get_interface("run_state", RunState)

    @property
    def stats(self) -> Stats:
        """Access to statistics operations."""
        return self._get_interface("stats", Stats)

    @property
    def module_due(self) -> ModuleDue:
        """The module runs an event asked for."""
        return self._get_interface("module_due", ModuleDue)

    @property
    def sync_state(self) -> SyncState:
        """Access to per-instance last-completed-sync timestamps."""
        return self._get_interface("sync_state", SyncState)

    @property
    def gdrive_preset_notice(self) -> GdrivePresetNotice:
        """Access to the preset ids the new-GDrive-preset notice no longer shows."""
        return self._get_interface("gdrive_preset_notice", GdrivePresetNotice)

    @property
    def system_health(self) -> SystemHealth:
        """Access to the scheduler's periodic instance-health snapshots."""
        return self._get_interface("system_health", SystemHealth)

    @property
    def maintenance(self) -> DbMaintenance:
        """Access to whole-file database operations (row counts, pages, VACUUM)."""
        return self._get_interface("maintenance", DbMaintenance)

    @property
    def holiday(self) -> HolidayStatus:
        """Access to holiday status operations."""
        return self._get_interface("holiday", HolidayStatus)

    @property
    def webhook_cache(self) -> WebhookCache:
        """Access to persistent webhook dedup cache."""
        return self._get_interface("webhook_cache", WebhookCache)

    @property
    def upgradinatorr_progress(self) -> UpgradinatorrProgress:
        """Access to Upgradinatorr per-child progress tracking."""
        return self._get_interface("upgradinatorr_progress", UpgradinatorrProgress)

    @property
    def upgradinatorr_grabs(self) -> UpgradinatorrGrabs:
        """Access to Upgradinatorr grabs awaiting an import outcome."""
        return self._get_interface("upgradinatorr_grabs", UpgradinatorrGrabs)

    @property
    def upgradinatorr_inflight(self) -> UpgradinatorrInflight:
        """The search each Upgradinatorr instance's last run stopped waiting on."""
        return self._get_interface("upgradinatorr_inflight", UpgradinatorrInflight)

    @property
    def card_uploads(self) -> CardUploads:
        """The episode title cards CHUB uploaded to Plex."""
        return self._get_interface("card_uploads", CardUploads)

    @property
    def music_art(self) -> MusicArtRecords:
        """The pictures CHUB found or put on artists and albums in Plex."""
        return self._get_interface("music_art", MusicArtRecords)

    @property
    def episode_cards(self) -> EpisodeCards:
        """The episode title cards CHUB put in place."""
        return self._get_interface("episode_cards", EpisodeCards)

    @property
    def nohl_profiles(self) -> NohlProfiles:
        """The quality profiles Nohl leaves out, as each instance last had them."""
        return self._get_interface("nohl_profiles", NohlProfiles)

    @property
    def tagarr_files(self) -> TagarrFiles:
        """The Dolby Vision layers Tagarr has read."""
        return self._get_interface("tagarr_files", TagarrFiles)

    @property
    def tagarr_tags(self) -> TagarrTags:
        """The tags Tagarr added itself."""
        return self._get_interface("tagarr_tags", TagarrTags)

    @property
    def tagarr_profiles(self) -> TagarrProfiles:
        """The quality profiles Tagarr moved movies out of."""
        return self._get_interface("tagarr_profiles", TagarrProfiles)

    @property
    def tagarr_upgrades(self) -> TagarrUpgrades:
        """The upgrade profile Tagarr last saw each movie in."""
        return self._get_interface("tagarr_upgrades", TagarrUpgrades)

    @property
    def tmdb_id_cache(self) -> TmdbIdCache:
        """Access to TMDB external-ID lookup cache."""
        return self._get_interface("tmdb_id_cache", TmdbIdCache)

    @property
    def tmdb_details_cache(self) -> TmdbDetailsCache:
        """Access to TMDB details cache (id verification / AKA hydration)."""
        return self._get_interface("tmdb_details_cache", TmdbDetailsCache)

    @property
    def tmdb_images_cache(self) -> TmdbImagesCache:
        """Access to TMDB images cache (logo / background URLs)."""
        return self._get_interface("tmdb_images_cache", TmdbImagesCache)

    @property
    def fanart_images_cache(self) -> FanartImagesCache:
        """Access to fanart.tv images cache (logo / background URLs)."""
        return self._get_interface("fanart_images_cache", FanartImagesCache)

    @property
    def music_images(self) -> MusicImagesCache:
        """Access to the online music pictures cache."""
        return self._get_interface("music_images", MusicImagesCache)

    @property
    def worker(self) -> DBWorker:
        """Access to default worker operations."""
        return self._get_interface(
            "worker", lambda **kwargs: DBWorker(worker_name="DEFAULT", **kwargs)
        )

    def create_worker(
        self,
        logger: Optional[Logger] = None,
        num_workers: int = 1,
        worker_name: str = "UNNAMED",
        job_type_filter: Optional[str] = None,
    ) -> DBWorker:
        """
        Create a new database worker for background operations.

        Args:
            logger: Optional logger (defaults to database logger)
            num_workers: Number of worker threads
            worker_name: Name for the worker (for logging/debugging)
            job_type_filter: Optional filter for specific job types

        Returns:
            Configured DBWorker instance

        Raises:
            RuntimeError: If called outside context manager
        """
        self._ensure_initialized()

        worker_logger = logger or self.logger

        if not self.quiet:
            self.logger.get_adapter("DATABASE").debug(
                f"Creating worker: '{worker_name}'"
            )

        try:
            worker = DBWorker(
                db_path=self.db_path,
                logger=worker_logger,
                num_workers=num_workers,
                worker_name=worker_name,
                job_type_filter=job_type_filter,
            )

            # Track for cleanup
            self.created_workers.append(worker)
            return worker

        except Exception as e:
            self.logger.get_adapter("DATABASE").error(
                f"Failed to create worker '{worker_name}': {e}"
            )
            raise

    def rename_instance(
        self, conn: sqlite3.Connection, old_name: str, new_name: str, service: str, *, holds_name: bool = True
    ) -> int:
        """Move the ``service`` instance's cached rows to its new name; the caller commits. ``holds_name`` False: the bare name stands for another *arr."""
        self._ensure_initialized()
        if not old_name or not new_name or old_name == new_name:
            return 0

        # OR REPLACE below: a removed instance that had new_name can have left rows.
        # (table, type_column) — type_column None means single-service; which
        # services those apply to is in single_service below.
        tables = [
            ("media_cache", "source"),
            ("system_health_snapshots", "service"),
            ("sync_state", "scope"),
            ("tagarr_files", "arr_type"),
            ("tagarr_tags", "arr_type"),
            ("tagarr_profiles", "arr_type"),
            ("tagarr_upgrades", "arr_type"),
            ("nohl_profiles", "arr_type"),
            ("plex_media_cache", None),
            ("collections_cache", None),
            ("episode_card_uploads", None),
            ("music_art", None),
            ("upgradinatorr_progress", None),
            ("upgradinatorr_grabs", None),
            ("upgradinatorr_inflight", None),
        ]
        # Upgradinatorr runs against all three *arrs — omitting one here orphans
        # its rows under the old instance name on rename.
        upgradinatorr = {"radarr", "sonarr", "lidarr"} if holds_name else set()
        single_service = {
            "plex_media_cache": {"plex"},
            "collections_cache": {"plex"},
            "episode_card_uploads": {"plex"},
            "music_art": {"plex"},
            "upgradinatorr_progress": upgradinatorr,
            "upgradinatorr_grabs": upgradinatorr,
            "upgradinatorr_inflight": upgradinatorr,
        }

        # Never commit part of it: with rows under both names, the orphan pass removes posters still in use.
        total = 0
        for table, type_col in tables:
            allowed = single_service.get(table)
            if allowed is not None and service not in allowed:
                continue
            if type_col:
                # Match the type column case-insensitively: historical rows may
                # carry a title-cased source (e.g. "Radarr") from before source
                # normalization, and an exact match would skip them — leaving a
                # ghost instance behind after a rename.
                types = self.sync_state.scopes(service.lower())
                marks = ", ".join("?" * len(types))
                sql = (
                    f"UPDATE OR REPLACE {table} SET instance_name = ? "  # noqa: S608 (table is a fixed literal)
                    f"WHERE instance_name = ? AND lower({type_col}) IN ({marks})"
                )
                params: tuple = (new_name, old_name, *types)
            else:
                sql = f"UPDATE OR REPLACE {table} SET instance_name = ? WHERE instance_name = ?"  # noqa: S608
                params = (new_name, old_name)
            total += conn.execute(sql, params).rowcount
        self.media.rekey_instance(new_name, conn)
        return total

    def drop_instance(self, name: str, service: str) -> int:
        """Delete the library and the modules' records of ``name``, which no configured instance has."""
        self._ensure_initialized()
        # First: the orphan check refuses a listed name by this record once the rows are gone.
        self.sync_state.forget(service, name)
        # The modules' records too: a new instance of the name reuses the media ids.
        # Table names are fixed literals.
        return sum(
            self.media.execute_query(f"DELETE FROM {table} WHERE instance_name=?", (name,)) or 0  # noqa: S608
            for table in (
                "media_cache",
                "plex_media_cache",
                "collections_cache",
                "episode_card_uploads",
                "music_art",
                "tagarr_files",
                "tagarr_tags",
                "tagarr_profiles",
                "tagarr_upgrades",
                "nohl_profiles",
                "upgradinatorr_progress",
                "upgradinatorr_grabs",
                "upgradinatorr_inflight",
            )
        )

    def records_placed_path(
        self,
        path: str,
        own: Optional[Tuple[str, int, str]] = None,
        own_media: Sequence[int] = (),
    ) -> bool:
        """True when a poster row but for the media rows ``own_media``, a card row, or a live item's asset row other than ``own`` (kind, id, image type), records ``path``; True on a database error."""
        try:
            self._ensure_initialized()
            assets = (
                "SELECT 1 FROM media_asset_matches m"
                f" WHERE m.applied_path=? AND {_LIVE_ASSET_ROW}"
            )
            if own:
                assets += " AND NOT (m.target_kind=? AND m.target_id=? AND m.image_type=?)"
            media = (
                "SELECT 1 FROM media_cache WHERE renamed_file=?"
                f" AND id NOT IN ({','.join('?' * len(own_media))}) LIMIT 1"
            )
            checks = (
                (self.media, media, (path, *own_media)),
                (self.collection, "SELECT 1 FROM collections_cache WHERE renamed_file=? LIMIT 1", (path,)),
                (self.media_asset_matches, assets + " LIMIT 1", (path, *(own or ()))),
            )
            return self.episode_cards.holds(path) or any(
                table.execute_query(sql, args, fetch_one=True) for table, sql, args in checks
            )
        except sqlite3.Error as e:
            self.logger.get_adapter("DATABASE").warning(f"Keeping {path}: could not check whether a row records it: {e}")
            return True

    def records_pick(self, path: str) -> bool:
        """True when a live poster or asset pick records ``path``, or on a DB error."""
        try:
            self._ensure_initialized()
            return any(
                getattr(self, table).execute_query(sql, (path,), fetch_one=True)
                for table, sql in _PICK_LOOKUPS
            )
        except sqlite3.Error as e:
            self.logger.get_adapter("DATABASE").warning(
                f"Treating {path} as picked: could not check whether it was picked: {e}"
            )
            return True

    def unstage_path(self, path: str) -> None:
        """Un-stage the non-pick poster rows recording ``path``: each restages."""
        try:
            self._ensure_initialized()
            for table, sql in _UNSTAGE:
                getattr(self, table).execute_query(sql, (path,))
        except sqlite3.Error as e:
            self.logger.get_adapter("DATABASE").warning(
                f"Keeping {path}: could not un-stage the rows that record it: {e}"
            )

    def close(self) -> None:
        """
        Manually close the database context.
        Useful for cleanup without exiting context manager.
        """
        if self._initialized:
            self._cleanup_workers()
            self._interfaces.clear()


# Utility function for simple database operations
def with_database(logger: Logger, quiet: bool = False):
    """
    Decorator/context helper for simple database operations.

    Args:
        logger: Logger instance
        quiet: Suppress debug logging

    Returns:
        ChubDB context manager

    Usage:
        # As context manager
        with with_database(logger) as db:
            results = db.run_state.get_all()

        # As decorator (for future use)
        @with_database(logger)
        def my_db_operation(db):
            return db.stats.get_summary()
    """
    return ChubDB(logger=logger, quiet=quiet)


__all__ = [
    "DatabaseBase",
    "DbMaintenance",
    "SchemaManager",
    "PlexCache",
    "CollectionCache",
    "PosterCache",
    "RunState",
    "Stats",
    "SyncState",
    "GdrivePresetNotice",
    "SystemHealth",
    "ChubDB",
    "DBWorker",
    "HolidayStatus",
    "MediaCache",
    "MediaAssetMatches",
    "WebhookCache",
    "INCOMPLETE_METADATA_FIELDS",
    "NEVER_POPULATED_FIELDS",
    "is_missing_value",
    "escape_like",
    "with_database",
]
