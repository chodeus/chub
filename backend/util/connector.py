import itertools
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from backend.util.arr import (
    ARRAuthenticationError,
    ARRConnectionError,
    create_arr_client,
)
from backend.util.config import (
    ChubConfig,
    config_write_lock,
    has_config_file,
    load_config,
    seed_plex_enabled_libraries,
)
from backend.util.database import ChubDB
from backend.util.database.sync_state import COLLECTIONS_SCOPE
from backend.util.helper import as_list, json_list
from backend.util.instance_names import name_taken
from backend.util.lidarr_cache_scope import uncached_lidarr
from backend.util.logger import Logger
from backend.util.plex import PlexClient
from backend.util.plex_index import warn_title_only
from backend.util.public_error import PublicError, failure_text, public_reason

# The media_cache column that holds each Plex guid kind's id.
_GUID_COLUMNS = {
    "tmdb": "tmdb_id",
    "tvdb": "tvdb_id",
    "imdb": "imdb_id",
    "mbid": "musicbrainz_id",
}


# Custom exceptions
class ConnectorError(PublicError):
    """Base exception for connector operations"""

    public = "sync error"


class InstanceConfigError(ConnectorError):
    """Raised when instance configuration is invalid"""

    public = "invalid instance settings"


class DatabaseSyncError(ConnectorError):
    """Raised when database synchronization fails"""

    public = "database sync failed"


class ConnectionPoolError(ConnectorError):
    """Raised when connection pool operations fail"""

    public = "could not connect"


@dataclass
class SyncResult:
    """Result of a sync operation"""

    instance_name: str
    instance_type: str
    success: bool
    items_processed: int = 0
    error_message: Optional[str] = None
    duration: float = 0.0
    libraries_read: List[str] = field(default_factory=list)  # Plex: read in full
    complete: bool = True  # False: a Plex library, or every one, was not read


@dataclass
class InstanceConfig:
    """Validated instance configuration"""

    name: str
    type: str  # 'radarr', 'sonarr', 'plex'
    url: str
    api_key: str
    libraries: Optional[List[str]] = None  # For Plex instances


class InstanceParser:
    """Parses and validates instance configurations"""

    @staticmethod
    def parse_instance_map(
        instance_map: Dict[str, Any], config: ChubConfig
    ) -> Dict[str, List[InstanceConfig]]:
        """
        Parse instance_map into validated InstanceConfig objects.

        Expected formats:
        - {'arrs': ['Radarr Test', 'Sonarr Test'], 'plex': {'plex_1': ['Test Movies', 'Test TV Shows']}}
        - {'plex': {'plex_1': {'library_names': ['Test Movies', 'Test TV Shows']}}}
        - {'arrs': ['Radarr Test']}
        """
        parsed_instances = {"arr": [], "plex": []}
        # Parse ARR instances
        arr_names = instance_map.get("arrs", [])
        if arr_names:
            parsed_instances["arr"] = InstanceParser._parse_arr_instances(
                arr_names, config
            )

        # Parse Plex instances
        plex_map = instance_map.get("plex", {})
        if plex_map:
            parsed_instances["plex"] = InstanceParser._parse_plex_instances(
                plex_map, config
            )
        return parsed_instances

    @staticmethod
    def _parse_arr_instances(
        arr_names: List[str], config: ChubConfig
    ) -> List[InstanceConfig]:
        """Parse ARR instance names into InstanceConfig objects"""
        instances = []

        for instance_name in arr_names:
            # Check in both Radarr and Sonarr configs
            instance_config = None
            instance_type = None

            if instance_name in config.instances.radarr:
                instance_config = config.instances.radarr[instance_name]
                instance_type = "radarr"
            elif instance_name in config.instances.sonarr:
                instance_config = config.instances.sonarr[instance_name]
                instance_type = "sonarr"
            elif instance_name in config.instances.lidarr:
                instance_config = config.instances.lidarr[instance_name]
                instance_type = "lidarr"

            if not instance_config:
                raise InstanceConfigError(
                    f"ARR instance '{instance_name}' not found in config"
                )

            if not getattr(instance_config, "enabled", True):
                continue

            if not instance_config.url or not instance_config.api:
                raise InstanceConfigError(
                    f"ARR instance '{instance_name}' missing URL or API key"
                )

            instances.append(
                InstanceConfig(
                    name=instance_name,
                    type=instance_type,
                    url=instance_config.url,
                    api_key=instance_config.api,
                )
            )

        return instances

    @staticmethod
    def _parse_plex_instances(
        plex_map: Dict[str, Union[List[str], Dict[str, List[str]]]], config: ChubConfig
    ) -> List[InstanceConfig]:
        """
        Parse Plex instance map into InstanceConfig objects.

        Supports two formats:
        - {'plex_1': ['Test Movies', 'Test TV Shows']}  # Simple list
        - {'plex_1': {'library_names': ['Test Movies', 'Test TV Shows']}}  # Dict format
        """
        instances = []
        for instance_name, plex_config in plex_map.items():
            if instance_name not in config.instances.plex:
                raise InstanceConfigError(
                    f"Plex instance '{instance_name}' not found in config"
                )

            plex_instance_config = config.instances.plex[instance_name]

            if not getattr(plex_instance_config, "enabled", True):
                continue

            if not plex_instance_config.url or not plex_instance_config.api:
                raise InstanceConfigError(
                    f"Plex instance '{instance_name}' missing URL or API key"
                )

            # Extract library names from different formats
            library_names = []
            if isinstance(plex_config, list):
                # Simple format: {'plex_1': ['Movies', 'TV Shows']}
                library_names = plex_config
            elif isinstance(plex_config, dict):
                # Dict format: {'plex_1': {'library_names': ['Movies', 'TV Shows']}}
                library_names = plex_config.get("library_names", [])
            else:
                raise InstanceConfigError(
                    f"Invalid format for Plex instance '{instance_name}'. Expected list or dict with 'library_names'"
                )

            instances.append(
                InstanceConfig(
                    name=instance_name,
                    type="plex",
                    url=plex_instance_config.url,
                    api_key=plex_instance_config.api,
                    libraries=library_names,
                )
            )

        return instances


class ConnectionManager:
    """Manages connections with connection pooling and retry logic"""

    def __init__(self, logger: Logger):
        self.logger = logger
        self._lock = threading.Lock()
        self._connections = {}

    @contextmanager
    def get_arr_client(self, instance_config: InstanceConfig):
        """Get ARR client with connection management"""
        cache_key = f"{instance_config.type}:{instance_config.name}"

        try:
            with self._lock:
                if cache_key not in self._connections:
                    arr_logger = self.logger.get_adapter(
                        f"{instance_config.type}:{instance_config.name}"
                    )
                    client = create_arr_client(
                        instance_config.url, instance_config.api_key, arr_logger
                    )

                    if not client or not client.is_connected():
                        raise ConnectionPoolError(
                            f"Failed to connect to {instance_config.type} instance '{instance_config.name}'"
                        )

                    self._connections[cache_key] = client

            yield self._connections[cache_key]

        except (ARRConnectionError, ARRAuthenticationError) as e:
            with self._lock:
                self._connections.pop(cache_key, None)
            raise ConnectionPoolError(f"ARR connection failed: {e}")
        except Exception as e:
            self.logger.error(f"Unexpected error with ARR client {cache_key}: {e}")
            raise

    @contextmanager
    def get_plex_client(self, instance_config: InstanceConfig):
        """Get Plex client with connection management"""
        cache_key = f"plex:{instance_config.name}"

        try:
            with self._lock:
                if cache_key not in self._connections:
                    plex_logger = self.logger.get_adapter(instance_config.name)
                    client = PlexClient(
                        instance_config.url, instance_config.api_key, plex_logger
                    )

                    if not client.is_connected():
                        raise ConnectionPoolError(
                            f"Failed to connect to Plex instance '{instance_config.name}'"
                        )

                    self._connections[cache_key] = client

            yield self._connections[cache_key]

        except Exception as e:
            with self._lock:
                self._connections.pop(cache_key, None)
            raise ConnectionPoolError(f"Plex connection failed: {e}")

    def close_all_connections(self):
        """Close all cached connections"""
        with self._lock:
            for key, client in self._connections.items():
                try:
                    if hasattr(client, "session") and client.session:
                        client.session.close()
                except Exception:  # noqa: S110 -- best-effort cleanup
                    pass
            self._connections.clear()


class Connector:
    """
    Enhanced connector class for CHUB v3 with proper instance_map support
    and improved error handling.
    """

    def __init__(
        self,
        db: Optional[ChubDB] = None,
        logger: Optional[Logger] = None,
        instance_map: Optional[Dict[str, Any]] = None,
    ):
        self.db = db
        self.config = load_config()
        self.logger = logger
        self.instance_map = instance_map

        # Enhanced components
        self.connection_manager = ConnectionManager(self.logger)
        self.spinner = itertools.cycle(["-", "\\", "|", "/"])
        # \r progress spinners only make sense on a TTY. Headless (container
        # stdout is a pipe) they never redraw and just spam the log, so gate
        # them and route the completion line through the logger instead.
        self._tty = sys.stdout.isatty()

        # Parse and validate instances using internal config
        try:
            self.parsed_instances = InstanceParser.parse_instance_map(
                self.instance_map, self.config
            )

        except InstanceConfigError as e:
            if self.logger:
                self.logger.error(f"Instance configuration error: {e}")
            raise

    def update_arr_database(self) -> List[SyncResult]:
        """Update ARR database with enhanced error handling"""
        logger = self.logger.get_adapter("arr") if self.logger else None
        arr_instances = self.parsed_instances.get("arr", [])

        if not arr_instances:
            if logger:
                logger.warning("No ARR instances found in instance_map")
            return []

        if logger:
            logger.info(f"Syncing {len(arr_instances)} ARR instances...")

        results = []
        for i, instance_config in enumerate(arr_instances, 1):
            if self._tty:
                sys.stdout.write(
                    f"\rIndexing '{instance_config.name}' ({i}/{len(arr_instances)})... {next(self.spinner)}"
                )
                sys.stdout.flush()

            result = self._sync_single_arr_instance(instance_config, logger)
            results.append(result)

            if not result.success and logger:
                logger.warning(
                    f"Failed to sync {instance_config.name}: {result.error_message}"
                )

            time.sleep(0.05)

        if self._tty:
            sys.stdout.write("\r" + " " * 80 + "\r")
        if logger:
            logger.info(f"ARR database sync complete. ({len(results)} instances)")

        # Backfill missing tmdb_id values for rows we just synced. No-op if
        # the user hasn't configured a TMDB API key. Running here (after all
        # instances) lets the in-process memo dedup IDs shared between
        # Radarr/Sonarr instances.
        try:
            from backend.util.tmdb import backfill_missing_tmdb_ids

            tmdb_cfg = load_config().tmdb
            synced_instances = [r.instance_name for r in results if r.success]
            if synced_instances:
                resolved = backfill_missing_tmdb_ids(
                    self.db,
                    tmdb_cfg,
                    logger or self.logger,
                    instance_names=synced_instances,
                )
                if resolved and logger:
                    logger.info(
                        f"TMDB backfill resolved {resolved} missing IDs across "
                        f"{len(synced_instances)} synced instances"
                    )
        except Exception as exc:
            (logger or self.logger).warning(f"TMDB backfill skipped: {exc}")

        self._record_sync_completion(results)
        return results

    @staticmethod
    def _failed_sync(
        name: str, kind: str, started: float, exc: BaseException, logger, what: str
    ) -> SyncResult:
        """A failed SyncResult: the error to the log, only its kind to the result."""
        # Sync results reach the browser through job results.
        if logger:
            logger.warning(f"{what} of {name} raised: {exc}")
        return SyncResult(
            instance_name=name,
            instance_type=kind,
            success=False,
            error_message=failure_text(what, exc),
            duration=time.time() - started,
        )

    def _sync_single_arr_instance(
        self, instance_config: InstanceConfig, logger
    ) -> SyncResult:
        """Sync a single ARR instance with comprehensive error handling"""
        start_time = time.time()

        try:
            with self.connection_manager.get_arr_client(instance_config) as client:
                asset_type = {
                    "Radarr": "movie",
                    "Sonarr": "show",
                    "Lidarr": "artist",
                }.get(client.instance_type, "show")

                # Get all media with built-in retry logic from improved ARR client.
                # Lidarr needs include_episode=True so each artist's albums are
                # fetched (one parallel /album call per artist) and surface as
                # asset_type="album" rows; Radarr/Sonarr carry their child data
                # in the main payload, so they stay on the cheap path.
                raw_media = client.get_all_media(
                    include_episode=(client.instance_type == "Lidarr")
                )
                if not raw_media:
                    return SyncResult(
                        instance_name=instance_config.name,
                        instance_type=instance_config.type,
                        success=False,
                        error_message="No media retrieved from instance",
                        duration=time.time() - start_time,
                    )

                # Process media data - this now preserves all metadata including genres and cast
                fresh_media = self._process_arr_media(raw_media, asset_type)

                # Sync to database with enhanced metadata
                # The sync_for_instance method will automatically use upsert_with_metadata
                # when genres or cast_data are present in the media items.
                #
                # Partition by each row's own asset_type before syncing.
                # sync_for_instance scopes its staleness comparison to one
                # (instance, asset_type) pair, so Lidarr's mixed artist/album
                # rows must be synced as two groups. Movies/shows are a single
                # group, so this is a no-op for them.
                try:
                    rows_by_type: Dict[str, List[Dict]] = {}
                    for row in fresh_media:
                        rows_by_type.setdefault(
                            row.get("asset_type") or asset_type, []
                        ).append(row)
                    # Always sync every asset_type this instance can emit, even
                    # when a type is empty this run — otherwise sync_for_instance
                    # (scoped to one asset_type) never runs for it and its stale
                    # rows are never purged. A Lidarr artist can drop all albums,
                    # so 'album' must still be synced (with []) to delete them.
                    types_to_sync = set(rows_by_type)
                    if asset_type == "artist":
                        types_to_sync |= {"artist", "album"}
                    else:
                        types_to_sync.add(asset_type)
                    for row_asset_type in types_to_sync:
                        self.db.media.sync_for_instance(
                            instance_config.name,
                            # Stored as media_cache.source — must be the lowercase
                            # service type (matches sync_state.scope and
                            # /instances/types), NOT client.instance_type which is
                            # title-cased ("Sonarr"); the mismatch broke the
                            # snapshot-age lookup and the by-instance type labels.
                            instance_config.type,
                            row_asset_type,
                            rows_by_type.get(row_asset_type, []),
                            logger,
                        )

                    return SyncResult(
                        instance_name=instance_config.name,
                        instance_type=instance_config.type,
                        success=True,
                        items_processed=len(fresh_media),
                        duration=time.time() - start_time,
                    )

                except Exception as db_error:
                    raise DatabaseSyncError(f"Database sync failed: {db_error}")

        except ConnectionPoolError as e:
            return self._failed_sync(
                instance_config.name,
                instance_config.type,
                start_time,
                e,
                logger,
                "Connection",
            )

        except DatabaseSyncError as e:
            return self._failed_sync(
                instance_config.name,
                instance_config.type,
                start_time,
                e,
                logger,
                "Sync",
            )

        except Exception as e:
            return self._failed_sync(
                instance_config.name,
                instance_config.type,
                start_time,
                e,
                logger,
                "Sync",
            )

    def _process_arr_media(self, raw_media: List[Dict], asset_type: str) -> List[Dict]:
        """Process raw ARR media data for database, preserving all metadata including genres and cast"""
        fresh_media = []

        if asset_type == "show":
            # Create entries for main show and each season, preserving all metadata
            for show in raw_media:
                # Main show entry - preserve all metadata fields
                show_row = dict(show)
                show_row["season_number"] = None
                fresh_media.append(show_row)

                # Season entries - inherit metadata from parent show
                for season in show.get("seasons", []):
                    season_row = dict(show)  # Copy all parent show metadata
                    season_row["season_number"] = season.get("season_number")
                    # Override has_content with per-season episode availability
                    # so unreleased/unaired seasons aren't flagged as unmatched.
                    season_row["has_content"] = (
                        season.get("season_has_episodes") or 0
                    ) > 0
                    # Per-season episode unit counts drive episode-level stats
                    # (Sonarr's native unit) — see media_cache stats fragments.
                    season_row["episode_files"] = season.get("episode_files")
                    season_row["aired_episodes"] = season.get("aired_episodes")
                    season_row["total_episodes"] = season.get("total_episodes")
                    # Override monitored with the per-season flag — Sonarr
                    # tracks this per season (e.g. user unmonitors Specials
                    # but keeps the main seasons monitored). Without this
                    # override, every season inherits the show's monitored
                    # state and `ignore_unmonitored` can't act on per-season
                    # decisions.
                    if season.get("monitored") is not None:
                        season_row["monitored"] = season.get("monitored")
                    # Preserve genres and cast_data from parent show for each season
                    if "genres" in show:
                        season_row["genres"] = show["genres"]
                    if "cast_data" in show:
                        season_row["cast_data"] = show["cast_data"]
                    fresh_media.append(season_row)
        elif asset_type == "artist":
            from backend.util.normalization import normalize_titles

            # Create entries for the main artist and each album. Albums become
            # first-class asset_type="album" rows keyed by their own MusicBrainz
            # ID (foreign_album_id) and scoped to the parent artist, so custom
            # album covers can be matched/applied independently. (This replaces
            # the older dormant "artist"+positional-season_number album rows,
            # which dropped the album identity and could never be matched.)
            for artist in raw_media:
                # Main artist entry - preserve all metadata fields
                artist_row = dict(artist)
                artist_row["season_number"] = None
                artist_row["parent_musicbrainz_id"] = None
                artist_row["parent_title"] = None
                fresh_media.append(artist_row)

                artist_title = artist.get("title")
                artist_mbid = artist.get("musicbrainz_id")

                # Album entries - inherit metadata from parent artist.
                # Coercing a malformed seasons to [] deletes this artist's
                # cached albums as stale. seasons=None is normal, though.
                seasons = artist.get("seasons")
                if seasons is not None and not isinstance(seasons, list):
                    raise ValueError(
                        f"Artist {artist.get('title')!r} returned a "
                        f"{type(seasons).__name__} for 'seasons'; refusing to "
                        "sync album rows from malformed data."
                    )
                for season in as_list(seasons):
                    album_title = season.get("album_title") or ""
                    album_row = dict(artist)  # Copy parent artist metadata
                    album_row["asset_type"] = "album"
                    album_row["season_number"] = None
                    album_row["title"] = album_title
                    album_row["normalized_title"] = normalize_titles(album_title)
                    # Album-level identity + parent linkage
                    album_row["musicbrainz_id"] = season.get("foreign_album_id")
                    album_row["parent_musicbrainz_id"] = artist_mbid
                    album_row["parent_title"] = artist_title
                    album_row["arr_id"] = season.get("album_id")
                    album_row["monitored"] = season.get("monitored")
                    # Override the inherited artist-level has_content with this
                    # album's own track-file presence (set in arr normalize), so
                    # each album row reflects whether *that* album is on disk.
                    album_row["has_content"] = season.get("has_content")
                    # Per-album release date drives missing-vs-upcoming in stats.
                    album_row["release_date"] = season.get("release_date")
                    # Parent artist's monitored flag — Library Statistics excludes
                    # albums under an unmonitored artist from "missing" (album_row's
                    # own `monitored` is the album's flag, set below).
                    album_row["artist_monitored"] = artist.get("monitored")
                    # Album titles don't share the artist's alternate titles.
                    album_row["alternate_titles"] = None
                    album_row["normalized_alternate_titles"] = None
                    # Preserve genres and cast_data from parent artist for each album
                    if "genres" in artist:
                        album_row["genres"] = artist["genres"]
                    if "cast_data" in artist:
                        album_row["cast_data"] = artist["cast_data"]
                    fresh_media.append(album_row)
        else:
            # For movies, data is already properly formatted
            fresh_media = raw_media

        return fresh_media

    def update_plex_database(self) -> List[SyncResult]:
        """Update Plex database with enhanced error handling"""
        logger = self.logger.get_adapter("plex") if self.logger else None
        plex_instances = self.parsed_instances.get("plex", [])
        if not plex_instances:
            if logger:
                logger.warning("No Plex instances found in instance_map")
            return []

        results = []
        for i, instance_config in enumerate(plex_instances, 1):
            if self._tty:
                sys.stdout.write(
                    f"\rIndexing Plex '{instance_config.name}' ({i}/{len(plex_instances)})... {next(self.spinner)}"
                )
                sys.stdout.flush()

            result = self._sync_single_plex_instance(instance_config, logger)
            results.append(result)

            if not result.success and logger:
                logger.warning(
                    f"Failed to sync {instance_config.name}: {result.error_message}"
                )

            time.sleep(0.05)

        if self._tty:
            sys.stdout.write("\r" + " " * 80 + "\r")
        if logger:
            logger.info(f"Plex database sync complete. ({len(results)} instances)")
        self._record_sync_completion(results)
        return results

    def _record_sync_completion(self, results: List[SyncResult]) -> None:
        """Stamp sync_state for each successfully synced instance so the
        freshness signal reflects the sync run rather than row churn.
        Non-critical: a failure here never fails the sync."""
        db = getattr(self, "db", None)
        if db is None:
            return
        try:
            for r in results:
                if r.success and r.complete:
                    db.sync_state.mark_synced(r.instance_type, r.instance_name)
        except Exception as exc:
            if self.logger:
                self.logger.warning(f"sync_state update skipped: {exc}")
        self._drop_deleted(results)

    def _drop_deleted(self, results: List[SyncResult]) -> None:
        """Remove what this sync wrote for instances that were deleted while it ran."""
        try:
            # The lock: a rename saves the config before it moves the rows.
            with config_write_lock():
                config = load_config()
                # Without its file the config lists no instance, as if each was deleted.
                if not has_config_file(config):
                    return
                for r in results:
                    kind = r.instance_type
                    if kind == COLLECTIONS_SCOPE:
                        kind = "plex"
                    if not name_taken(config.instances, r.instance_name, kind):
                        self.db.drop_instance(r.instance_name, kind)
        except Exception as exc:
            if self.logger:
                self.logger.warning(f"Could not check for instances deleted since: {exc}")

    def _sync_single_plex_instance(
        self, instance_config: InstanceConfig, logger
    ) -> SyncResult:
        """Sync a single Plex instance"""
        start_time = time.time()
        total_items = 0
        libraries_read = []

        try:
            with self.connection_manager.get_plex_client(instance_config) as client:
                # Get available libraries
                try:
                    all_libraries = client.get_libraries()
                except Exception as e:
                    raise ConnectionPoolError(f"Failed to fetch libraries: {e}")
                self._drop_gone_libraries(
                    self.db.plex, instance_config.name, all_libraries, logger
                )

                # Apply the instance-level opt-in allow-list BEFORE any per-caller
                # (plex_scope) selection, so a non-opted library is invisible to
                # every consumer of plex_media_cache.
                allowed_libraries = self._apply_instance_opt_in(
                    instance_config.name, all_libraries, logger
                )

                # Determine target libraries (per-caller scope narrows within the
                # allow-list; empty scope == all opted-in libraries)
                target_libraries = self._determine_target_libraries(
                    allowed_libraries, instance_config.libraries
                )

                if not target_libraries:
                    return SyncResult(
                        instance_name=instance_config.name,
                        instance_type=instance_config.type,
                        success=False,
                        error_message="No valid libraries found",
                        duration=time.time() - start_time,
                    )

                # Sync each library
                for library_name in target_libraries:
                    try:
                        fresh_media, unread = client.get_all_plex_media(
                            library_name=library_name,
                            logger=logger,
                            instance_name=instance_config.name,
                        )
                        where = f"Plex '{instance_config.name}' '{library_name}'"
                        # Even empty (emptied in Plex); an unread item prunes nothing
                        self.db.plex.sync_for_library(
                            instance_name=instance_config.name,
                            library_name=library_name,
                            fresh_media=fresh_media,
                            logger=logger,
                            prune=not unread,
                        )
                        if unread:
                            logger.error(
                                f"{where}: {len(unread)} item(s) could not be read, "
                                f"so no cached row was removed. First: {unread[0]}"
                            )
                        else:
                            libraries_read.append(library_name)
                        total_items += len(fresh_media)
                        warn_title_only(fresh_media, where, logger)

                    except Exception as e:
                        logger.warning(f"Failed to sync library '{library_name}': {e}")

                return SyncResult(
                    instance_name=instance_config.name,
                    instance_type=instance_config.type,
                    success=True,
                    items_processed=total_items,
                    duration=time.time() - start_time,
                    libraries_read=libraries_read,
                )

        except ConnectionPoolError as e:
            return self._failed_sync(
                instance_config.name,
                instance_config.type,
                start_time,
                e,
                logger,
                "Connection",
            )

        except Exception as e:
            return self._failed_sync(
                instance_config.name,
                instance_config.type,
                start_time,
                e,
                logger,
                "Sync",
            )

    def update_collections_database(self) -> List[SyncResult]:
        """Update Plex collections database"""
        logger = self.logger.get_adapter("plex") if self.logger else None
        plex_instances = self.parsed_instances.get("plex", [])
        if not plex_instances:
            if logger:
                logger.warning("No Plex instances found for collections sync")
            return []

        results = []
        for i, instance_config in enumerate(plex_instances, 1):
            if self._tty:
                sys.stdout.write(
                    f"\rIndexing collections '{instance_config.name}' ({i}/{len(plex_instances)})... {next(self.spinner)}"
                )
                sys.stdout.flush()

            result = self._sync_single_plex_collections(instance_config, logger)
            results.append(result)

            if not result.success and logger:
                logger.warning(
                    f"Failed to sync collections for {instance_config.name}: {result.error_message}"
                )

        if self._tty:
            sys.stdout.write("\r" + " " * 80 + "\r")
        if logger:
            logger.info(f"Collections sync complete. ({len(results)} instances)")
        self._record_sync_completion(results)
        return results

    def _sync_single_plex_collections(
        self, instance_config: InstanceConfig, logger
    ) -> SyncResult:
        """Sync collections for a single Plex instance"""
        start_time = time.time()
        total_collections = 0

        try:
            with self.connection_manager.get_plex_client(instance_config) as client:
                all_libraries = client.get_libraries()
                self._drop_gone_libraries(
                    self.db.collection, instance_config.name, all_libraries, logger
                )
                allowed_libraries = self._apply_instance_opt_in(
                    instance_config.name, all_libraries, logger
                )
                target_libraries = self._determine_target_libraries(
                    allowed_libraries, instance_config.libraries
                )

                # A Plex added again has no library on yet, so 0 of 0 is not a read.
                complete = 0 < len(allowed_libraries) == len(target_libraries)
                for library_name in target_libraries:
                    try:
                        collections = client.get_collections(
                            library_name, include_smart=True
                        )
                        if collections is None:
                            complete = False
                            continue  # gone since listed: its rows stay
                        # Even empty: a deleted last collection leaves the cache.
                        self.db.collection.sync_collections_cache(
                            instance_config.name, library_name, collections, logger
                        )
                        total_collections += len(collections)

                    except Exception as e:
                        complete = False
                        logger.warning(
                            f"Failed to sync collections for library '{library_name}': {e}"
                        )

                return SyncResult(
                    instance_name=instance_config.name,
                    instance_type=COLLECTIONS_SCOPE,
                    success=True,
                    items_processed=total_collections,
                    duration=time.time() - start_time,
                    complete=complete,
                )

        except Exception as e:
            return self._failed_sync(
                instance_config.name,
                COLLECTIONS_SCOPE,
                start_time,
                e,
                logger,
                "Collections sync",
            )

    @staticmethod
    def _normalize_library_name(name: str) -> str:
        return name.strip().lower() if isinstance(name, str) else ""

    @staticmethod
    def library_opted_in(detail: Any, library: str) -> bool:
        """Read-only opt-in check for one Plex library: an unset list (None) counts every library, as a sync does."""
        enabled = getattr(detail, "enabled_libraries", None)
        if enabled is None:
            return True
        norm = Connector._normalize_library_name
        return norm(library) in {norm(name) for name in enabled}

    def whole_server_collections(self) -> List[Dict[str, Any]]:
        """Each mapped Plex server's collections, opt-in aside; raises on failure."""
        rows = []
        for instance_config in self.parsed_instances.get("plex", []):
            with self.connection_manager.get_plex_client(instance_config) as client:
                # by section, not title: Plex lets two libraries share a name
                for section in client.collection_sections():
                    found = client.section_collections(section, section.title, True)
                    rows += [
                        {**row, "instance_name": instance_config.name} for row in found
                    ]
        return rows

    def unmatched_plex_items(
        self,
    ) -> Tuple[List[Dict[str, Any]], List[Tuple[str, Optional[str]]]]:
        """Each opted-in library's unmatched items, and the (instance, library) pairs unread: library None = all."""
        rows: List[Dict[str, Any]] = []
        unread: List[Tuple[str, Optional[str]]] = []
        for instance_config in self.parsed_instances.get("plex", []):
            name = instance_config.name
            try:
                with self.connection_manager.get_plex_client(instance_config) as client:
                    self._collect_unmatched(client, name, rows, unread)
            except ConnectionPoolError as e:
                self._warn_unread(f"Plex '{name}': unmatched items not read: {e}")
                unread.append((name, None))
        return rows, unread

    def _collect_unmatched(self, client, name: str, rows: list, unread: list) -> None:
        """Add one Plex instance's unmatched items to ``rows`` and its unread libraries to ``unread``."""
        opted_in = set(
            self._apply_instance_opt_in(name, client.get_libraries(), self.logger)
        )
        # by section, not title: Plex lets two libraries share a name
        for section in client.unmatched_sections():
            library = section.title
            if library not in opted_in:
                continue
            try:
                found = client.unmatched_items(section)
            except Exception as e:
                self._warn_unread(
                    f"Plex '{name}' '{library}': unmatched items not read: {e}"
                )
                unread.append((name, library))
                continue
            rows += [
                {**row, "instance_name": name, "library_name": library} for row in found
            ]

    def _warn_unread(self, message: str) -> None:
        if self.logger:
            self.logger.warning(message)

    @staticmethod
    def _drop_gone_libraries(cache, instance: str, live: List[str], logger) -> None:
        """Clear ``cache`` rows of each library Plex no longer lists, with a warning."""
        if not live:
            return  # no library listed at all: keep the cache (errors raise first)
        warn = logger.warning if logger else lambda _msg: None
        try:
            cached = cache.get_library_names_for_instance(instance)
            for lib in sorted(set(cached) - set(live)):
                cleared = cache.clear_library(instance, lib) or 0
                warn(
                    f"Plex '{instance}' no longer lists '{lib}': cleared {cleared} "
                    "cached row(s). If it was renamed, opt in its new name"
                )
        except Exception as e:
            warn(f"Could not clear Plex '{instance}' libraries it no longer lists: {e}")

    def _apply_instance_opt_in(
        self, instance_name: str, all_libraries: List[str], logger=None
    ) -> List[str]:
        """Restrict ``all_libraries`` to the instance's opt-in allow-list.

        This is the single ingestion chokepoint for the Plex library opt-in.
        Reads ``config.instances.plex[name].enabled_libraries`` (tri-state):

        - ``None``  — legacy/unset: SEED the allow-list with the currently-present
          libraries (so libraries added later stay hidden until opted in) and
          treat all as enabled for this run. Preserves existing behaviour on
          upgrade — no library silently disappears.
        - ``[]``    — opted out: return ``[]`` (fail closed; nothing is synced).
        - ``[...]`` — return the intersection with the live library list.

        A per-caller (plex_scope) selection is applied AFTER this, narrowing
        within the returned set. An instance missing from config fails closed
        (returns ``[]``) — a real sync only ever reaches here for a configured
        instance, so this guards a config race, not the legacy path.
        """
        detail = None
        try:
            detail = self.config.instances.plex.get(instance_name)
        except Exception:
            detail = None
        if detail is None:
            if logger:
                logger.debug(
                    "Plex '%s' not in config — opting out (fail closed)",
                    instance_name,
                )
            return []
        enabled = getattr(detail, "enabled_libraries", None)

        if enabled is None:
            seeded = seed_plex_enabled_libraries(instance_name, all_libraries)
            if seeded:
                # Keep the in-memory snapshot consistent for the rest of this run
                # (e.g. the collections pass) so it doesn't re-seed.
                detail.enabled_libraries = list(dict.fromkeys(all_libraries))
            if seeded and logger:
                logger.info(
                    "Seeded library opt-in for Plex '%s' with %d current "
                    "librar%s; new libraries stay hidden until opted in",
                    instance_name,
                    len(all_libraries),
                    "y" if len(all_libraries) == 1 else "ies",
                )
            return list(all_libraries)

        allowed = [lib for lib in all_libraries if self.library_opted_in(detail, lib)]
        if not allowed and logger:
            logger.debug(
                "Plex '%s' has no opted-in libraries — skipping", instance_name
            )
        return allowed

    def _determine_target_libraries(
        self, all_libraries: List[str], selected_libraries: Optional[List[str]]
    ) -> List[str]:
        """Determine which libraries to process"""
        if not selected_libraries:
            return all_libraries

        normalized_selected = {
            self._normalize_library_name(lib) for lib in selected_libraries
        }
        return [
            lib
            for lib in all_libraries
            if self._normalize_library_name(lib) in normalized_selected
        ]

    def update_media_plex_mappings(self) -> Dict[str, int]:
        """Map each cached row to a Plex row of its own type; returns the counts."""
        if self.logger:
            self.logger.info("Starting media-to-plex mapping update...")

        stats = {"updated": 0, "no_match": 0, "cleared": 0}

        try:
            plex_items = self.db.plex.get_all()
            media_items = self.db.media.get_all()

            if not media_items:
                if self.logger:
                    self.logger.info("No cached media to map to Plex")
                return stats

            if self.logger and plex_items:
                self.logger.debug(f"First plex_item keys: {list(plex_items[0].keys())}")

            # No Plex rows clears no mapping: an empty cache may be a failed read.
            if not plex_items:
                if self.logger:
                    self.logger.warning("No plex items found for mapping")
                return stats

            pending = self._remap(media_items, plex_items, stats)

            # Batched: per-row execute_query commits once per row, and the
            # first sync maps every row in media_cache.
            sql = "UPDATE media_cache SET plex_mapping_id = ? WHERE id = ?"
            for start in range(0, len(pending), 500):
                self.db.media.execute_transaction(
                    [(sql, params) for params in pending[start : start + 500]]
                )

            if self.logger:
                self.logger.info(
                    f"Plex mapping complete: {stats['updated']} new or changed, "
                    f"{stats['no_match']} no match, {stats['cleared']} stale mapping(s) cleared"
                )

        except Exception as e:
            if self.logger:
                self.logger.error(f"Error updating plex mappings: {e}")
            raise ConnectorError(f"Plex mapping update failed: {e}")

        return stats

    def _remap(
        self,
        media_items: List[Dict[str, Any]],
        plex_items: List[Dict[str, Any]],
        stats: Dict[str, int],
    ) -> List[Tuple[Optional[int], int]]:
        """The changed (plex_mapping_id, media row id) pairs; fills ``stats``."""
        by_type: Dict[str, List[Dict[str, Any]]] = {}
        for plex_item in plex_items:
            by_type.setdefault(plex_item.get("asset_type"), []).append(plex_item)
        # One index per type: a row is matched only against Plex rows of its own type.
        artists = by_type.get("artist", [])
        indexes = {
            kind: self._prepare_plex_index(rows, artists)
            for kind, rows in by_type.items()
        }
        entries = {
            kind: {entry["item"].get("id"): entry for entry in index[0]}
            for kind, index in indexes.items()
        }

        pending: List[Tuple[Optional[int], int]] = []
        for media_item in media_items:
            kind, mapped = media_item.get("asset_type"), media_item.get("plex_mapping_id")
            match = None
            if kind in by_type:
                match = self._find_plex_match(media_item, by_type[kind], indexes[kind])
            if match is None:
                # A stored mapping stays while its Plex row can still be the same item.
                entry = entries.get(kind, {}).get(mapped)
                if entry and self._may_stay_mapped(media_item, entry):
                    continue
                stats["no_match"] += 1
            if match != mapped:
                pending.append((match, media_item["id"]))
                stats["cleared" if match is None else "updated"] += 1
        return pending

    def _may_stay_mapped(self, media_item: Dict[str, Any], entry: Dict[str, Any]) -> bool:
        """Whether a Plex row holds the item's own folder, or nothing says it is another item."""
        folder = self._folder_marker(media_item, with_root=False)
        same = self._same_item(self._media_identity(media_item), entry)
        return same is not False or self._holds_folder(entry["item"], folder)

    def _media_identity(self, media_item: Dict[str, Any]) -> Dict[str, Any]:
        """A media row's ids by Plex guid kind, and the artist of an album row."""
        from backend.util.normalization import stored_title_key

        return {
            "ids": {
                kind: self._get_clean_id(media_item.get(column))
                for kind, column in _GUID_COLUMNS.items()
            },
            "artist": stored_title_key(media_item.get("parent_title")),
            "artist_id": self._get_clean_id(media_item.get("parent_musicbrainz_id")),
        }

    @staticmethod
    def _same_artist(media: Dict[str, Any], entry: Dict[str, Any]) -> bool:
        """Whether an album's artist agrees, by id or by name."""
        by_id = media["artist_id"] in entry["artist_ids"]
        # A name alone counts too: Plex can hold the right artist under another id.
        return by_id or media["artist"] == entry["artist"]

    @staticmethod
    def _same_item(media: Dict[str, Any], entry: Dict[str, Any]) -> Optional[bool]:
        """True when an id agrees, False when the artist or a non-album's ids differ, else None."""
        shared = [k for k, value in media["ids"].items() if value and entry["ids"][k]]
        if any(media["ids"][k] == entry["ids"][k] for k in shared):
            return True
        if not Connector._same_artist(media, entry):
            return False
        # An album's mbids always differ: Plex has the release's, Lidarr the group's.
        if entry["item"].get("asset_type") == "album":
            return None
        return False if shared else None

    def _artist_ids(self, artists: List[Dict[str, Any]]) -> Dict[tuple, Set[str]]:
        """The MusicBrainz ids of the Plex artists by (instance, library, name)."""
        ids: Dict[tuple, Set[str]] = {}
        for row in artists:
            guids = self._parse_plex_guids(row.get("guids", ""))
            mbid = self._get_clean_id(guids.get("mbid"))
            key = (row.get("instance_name"), row.get("library_name"), row.get("title"))
            if mbid:
                ids.setdefault(key, set()).add(mbid)
        return ids

    def _prepare_plex_index(self, plex_items, artists=()):
        """(entries, by id, by title) of Plex rows; ``artists`` serves the album rows."""
        from backend.util.normalization import stored_title_key

        artist_ids = self._artist_ids(artists)
        prepared = []
        id_index = {}
        title_index = {}
        for idx, plex_item in enumerate(plex_items):
            guids = self._parse_plex_guids(plex_item.get("guids", ""))
            entry = {
                "item": plex_item,
                "ids": {k: self._get_clean_id(guids.get(k)) for k in _GUID_COLUMNS},
                "artist": stored_title_key(plex_item.get("parent_title")),
                "artist_ids": artist_ids.get(
                    (
                        plex_item.get("instance_name"),
                        plex_item.get("library_name"),
                        plex_item.get("parent_title"),
                    ),
                    (),
                ),
                "season": plex_item.get("season_number"),
                "title": stored_title_key(plex_item.get("title")),
                "year": self._clean_year(plex_item.get("year")),
            }
            prepared.append(entry)
            for idtype, val in entry["ids"].items():
                if val:
                    id_index.setdefault((idtype, val), []).append(idx)
            # Title indexed unconditionally (incl. empty) so empty-title
            # title+year matches behave exactly as the old full scan.
            title_index.setdefault(entry["title"], []).append(idx)
        return prepared, id_index, title_index

    def _find_plex_match(self, media_item, plex_items, prepared_index=None):
        """The Plex row id by own folder, then id, then title; None when none fits."""
        from backend.util.helper import YEAR_MATCH_TOLERANCE
        from backend.util.normalization import stored_title_key

        # Extract media item data
        media = self._media_identity(media_item)
        media_season = media_item.get("season_number")
        media_title = stored_title_key(media_item.get("title"))
        media_year = self._clean_year(media_item.get("year"))

        # Build (or reuse) the normalized index, then examine only plausible
        # candidates (rows sharing an ID or the exact title) rather than every
        # Plex row. Membership is identical to the old full scan because the
        # predicate requires id_match OR title_match, both of which are indexed.
        if prepared_index is None:
            prepared_index = self._prepare_plex_index(plex_items)
        prepared, id_index, title_index = prepared_index

        cand_idx = set()
        for idtype, val in media["ids"].items():
            if val:
                cand_idx.update(id_index.get((idtype, val), ()))
        cand_idx.update(title_index.get(media_title, ()))

        # In Plex-row order; ``others`` share only the title: the own folder alone picks one.
        by_id, by_title, others = [], [], []
        for idx in sorted(cand_idx):
            entry = prepared[idx]
            # ±1 tolerance, and a missing year on either side does not block —
            # exact string equality wrongly dropped TV titles where ARR's
            # release year and Plex's first-air year differ, and yearless ARR
            # rows (e.g. "House of Anubis") never matched their yeared Plex
            # counterpart. Mirrors helper.is_match's year gate.
            year_match = (
                media_year is None
                or entry["year"] is None
                or abs(media_year - entry["year"]) <= YEAR_MATCH_TOLERANCE
            )

            if media_season == 0:
                season_match = entry["season"] is None or entry["season"] == 0
            else:
                season_match = media_season == entry["season"]

            same = self._same_item(media, entry)
            if not season_match:
                continue
            if same:
                by_id.append(entry)
            elif media_title == entry["title"]:
                (by_title if same is None and year_match else others).append(entry)

        by_title.sort(key=self._title_rank(media, media_item))
        ranked = by_id + by_title
        # A Specials row takes the show's own row only when Plex lists no Specials.
        ranked.sort(key=lambda entry: entry["season"] != media_season)
        ranked = [entry["item"] for entry in ranked]
        others = [entry["item"] for entry in others]
        # Plex may mount the root under another name, so then the own folder alone.
        marker = self._folder_marker(media_item)
        chosen = next(
            (
                row
                for folder in (marker, self._folder_marker(media_item, with_root=False))
                for row in ranked + others
                if self._holds_folder(row, folder)
            ),
            None,
        )
        if chosen is None and ranked:
            chosen = ranked[0]
            if len(ranked) > 1 and marker and self.logger:
                # Log ambiguity so users can spot unmerged multi-version items
                # whose file paths don't contain the ARR folder's tail.
                self.logger.debug(
                    f"⚠ Multiple Plex matches for '{media_item.get('title')}' "
                    f"({media_item.get('instance_name')}): "
                    f"rowids={[self._get_plex_rowid(row) for row in ranked]}, "
                    f"folder '{marker}' not in any file_paths. "
                    f"Falling back to first candidate."
                )
        if chosen is None:
            if self.logger:
                # DEBUG: an ARR row with no Plex counterpart is normal (announced,
                # upcoming, not downloaded), so a WARNING would fire for each one.
                self.logger.debug(
                    f"✗ No direct match found for '{media_item.get('title')}' "
                    f"season {media_season}"
                )
            return None
        return self._get_plex_rowid(chosen)

    def _title_rank(
        self, media: Dict[str, Any], media_item: Dict[str, Any]
    ) -> Callable[[Dict], tuple]:
        """A sort key for title hits: artist's id, nearest year, stored mapping."""
        from backend.util.helper import YEAR_MATCH_TOLERANCE

        # An album row has no year of its own, only its release date.
        released = str(media_item.get("release_date") or "")[:4]
        year = self._clean_year(media_item.get("year")) or self._clean_year(released)

        def rank(entry: Dict[str, Any]) -> tuple:
            known = year is not None and entry["year"] is not None
            gap = abs(year - entry["year"]) if known else 0
            # An unknown year beats a wrong one.
            tier = (0 if gap <= YEAR_MATCH_TOLERANCE else 2) if known else 1
            other_artist = media["artist_id"] not in entry["artist_ids"]
            other_row = entry["item"].get("id") != media_item.get("plex_mapping_id")
            return other_artist, tier, gap, other_row

        return rank

    @staticmethod
    def _folder_marker(media_item: Dict[str, Any], with_root: bool = True) -> str:
        """The "/root name/item folder/" its own Plex copy's path holds, or ""."""
        folder = media_item.get("folder")
        if not folder:
            return ""
        # The root's name tells a 1080p copy from a 4K one, whatever Plex's own mount.
        root_name = (media_item.get("root_folder") or "").rstrip("/").rsplit("/", 1)[-1]
        return f"/{root_name}/{folder}/" if root_name and with_root else f"/{folder}/"

    @staticmethod
    def _holds_folder(plex_item: Dict[str, Any], marker: str) -> bool:
        """Whether a path of the Plex row is, or is in, the folder ``marker`` names."""
        if not marker:
            return False
        # A movie row lists files; a show or artist row its folder, with no "/" last.
        return any(
            isinstance(path, str) and marker in f"{path}/"
            for path in json_list(plex_item.get("file_paths"))
        )

    def _get_plex_rowid(self, plex_item):
        """Get the database ID for a plex item"""
        return plex_item.get("id")

    def _parse_plex_guids(self, guids_str):
        """Parse Plex GUID string into structured data.

        Handles both formats:
        - New (dict): {"tmdb": "12345", "tvdb": "67890", "imdb": "tt12345"}
        - Old (list of URIs): ["com.plexapp.agents.themoviedb://12345", ...]
        """
        import json

        guids = {}
        if not guids_str:
            return guids

        try:
            parsed = json.loads(guids_str)

            # New format: already a dict with clean keys → use directly
            if isinstance(parsed, dict):
                for key in ("tmdb", "tvdb", "imdb", "mbid"):
                    val = parsed.get(key)
                    if val is not None:
                        guids[key] = str(val).split("?")[0]
                # If we got matches, return immediately
                if guids:
                    return guids
                # Otherwise fall through to URI parsing for legacy dict values

            # Old format: list of URI strings like "com.plexapp.agents.themoviedb://12345"
            guid_array = []
            if isinstance(parsed, list):
                guid_array = parsed
            elif isinstance(parsed, str):
                guid_array = [parsed]
            elif isinstance(parsed, dict):
                guid_array = list(parsed.values())

            for guid in guid_array:
                if not isinstance(guid, str):
                    continue
                # Strip old agent prefix if present, then extract provider://id
                clean = guid.replace("com.plexapp.agents.", "")
                if "themoviedb://" in clean:
                    guids["tmdb"] = clean.split("themoviedb://")[1].split("?")[0]
                elif "thetvdb://" in clean:
                    guids["tvdb"] = clean.split("thetvdb://")[1].split("?")[0]
                elif "imdb://" in clean:
                    guids["imdb"] = clean.split("imdb://")[1].split("?")[0]
                # New-style short URIs: tmdb://12345
                elif "tmdb://" in clean:
                    guids["tmdb"] = clean.split("tmdb://")[1].split("?")[0]
                elif "tvdb://" in clean:
                    guids["tvdb"] = clean.split("tvdb://")[1].split("?")[0]
                # MusicBrainz (Lidarr/Plex music agent): mbid://<uuid>
                elif "mbid://" in clean:
                    guids["mbid"] = clean.split("mbid://")[1].split("?")[0]

        except Exception:
            pass  # Return empty dict on parse error

        return guids

    def _get_clean_id(self, val):
        """An id as a comparable string, None when unknown (an *arr sends 0)."""
        unknown = (None, "null", "", "None", 0, "0")
        return str(val).strip().lower() if val not in unknown else None

    @staticmethod
    def _clean_year(val):
        """A year as an int, None when unknown, which never blocks a title match."""
        # An *arr with no date sends 0001-01-01.
        if val in (None, "", "None", 0, "0", "0001"):
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    def sync_all_databases(self) -> Dict[str, List[SyncResult]]:
        """Sync all databases and return results"""
        if self.logger:
            self.logger.info("Starting comprehensive database sync...")

        results = {}

        try:
            results["arr"] = self.update_arr_database()
            results["plex"] = self.update_plex_database()
            results["collections"] = self.update_collections_database()

            # Update plex mappings after both ARR and Plex data are synced
            try:
                mapping_stats = self.update_media_plex_mappings()
                results["mappings"] = mapping_stats
            except Exception as e:
                if self.logger:
                    self.logger.warning(f"Plex mapping update failed: {e}")
                results["mappings"] = {"error": failure_text("Plex mapping update", e)}

            if self.logger:
                # Only count sync results, not mapping results which is a dict
                sync_result_keys = ["arr", "plex", "collections"]
                total_successful = sum(
                    len([r for r in results.get(key, []) if r.success])
                    for key in sync_result_keys
                )
                total_attempted = sum(
                    len(results.get(key, [])) for key in sync_result_keys
                )

                self.logger.info(
                    f"Database sync complete: {total_successful}/{total_attempted} instances successful"
                )

        except Exception as e:
            if self.logger:
                self.logger.error(f"Error during comprehensive sync: {e}")
            raise ConnectorError(f"Comprehensive sync failed: {e}")
        finally:
            self.connection_manager.close_all_connections()

        return results

    def __enter__(self):
        """Context manager entry"""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - clean up connections"""
        self.connection_manager.close_all_connections()


def gather_media_and_collections(config: Any, db: ChubDB) -> List[dict]:
    """Collect media (ARR, from media_cache) + collections (Plex, from
    collections_cache) a poster/asset run matches against.

    - ARR instances -> all their media_cache rows.
    - plex_scope entries with match_collections -> their collections;
      empty library_names == all libraries of that instance.
    """
    all_media: List[dict] = []
    for name in getattr(config, "instances", []):
        if isinstance(name, str):
            media = db.media.get_by_instance(name)
            if media:
                all_media.extend(media)
    for scope in getattr(config, "plex_scope", []) or []:
        if not getattr(scope, "match_collections", False):
            continue
        libs = list(scope.library_names or [])
        if not libs:
            libs = db.collection.get_library_names_for_instance(scope.instance)
        for library_name in libs:
            collections = db.collection.get_by_instance_and_library(
                scope.instance, library_name
            )
            if collections:
                all_media.extend(collections)
    return all_media


def build_instance_map(config: Any) -> Dict[str, Any]:
    """Build {"arrs": [...], "plex": {name: [libraries]}} from the split
    `instances` (ARR strings) + `plex_scope` (Plex) fields. An empty
    `library_names` means all libraries (downstream `_determine_target_libraries`
    treats an empty selection as all)."""
    arrs = [i for i in getattr(config, "instances", []) if isinstance(i, str)]
    plex: Dict[str, list] = {}
    for scope in getattr(config, "plex_scope", []) or []:
        plex[scope.instance] = list(scope.library_names or [])
    return {"arrs": arrs, "plex": plex}


def build_sync_instance_map(config: ChubConfig, logger: Any = None) -> Dict[str, Any]:
    """instance_map of the enabled, configured instances the caches hold; Plex gets all opted-in libraries."""
    instances = config.instances
    arrs: List[str] = []
    plex: Dict[str, list] = {}
    left_out = uncached_lidarr(config)
    for kind in ("radarr", "sonarr", "lidarr", "plex"):
        for name, detail in (getattr(instances, kind, {}) or {}).items():
            if not getattr(detail, "enabled", True):
                continue
            if kind == "lidarr" and name in left_out:
                if logger:
                    logger.debug(f"Skipping lidarr '{name}': no module reads its cached music")
                continue
            if not detail.url or not detail.api:
                # InstanceParser raises on these, which would abort the whole sync
                if logger:
                    logger.warning(f"Skipping {kind} '{name}': missing URL or API key")
                continue
            if kind != "plex":
                arrs.append(name)
            elif getattr(detail, "enabled_libraries", None) != []:
                plex[name] = []
    return {"arrs": arrs, "plex": plex}


ARR_KINDS = ("radarr", "sonarr", "lidarr")


def resolve_instance_names(
    db: ChubDB,
    logger: Any,
    names: List[str],
    purpose: str = "this check",
    read_live: bool = False,
) -> Tuple[List[str], Optional[str]]:
    """Listed names mapped to configured instances: (names, None), or ([], why not)."""
    from backend.util.config import load_config  # call-time lookup: tests patch it

    try:
        known = load_config().instances
    except Exception as e:
        logger.error(f"Cannot load the config to check instances for {purpose}: {e}")
        return [], (
            f"Cannot load the config to check the instances for {purpose} "
            f"({public_reason(e)}) — see the server log."
        )
    # dict.fromkeys: a Radarr and a Plex instance may share a name
    configured = list(
        dict.fromkeys(
            name
            for kind in (*ARR_KINDS, "plex")
            for name in (getattr(known, kind, None) or {})
        )
    )
    by_folded: Dict[str, List[str]] = {}
    for name in configured:
        by_folded.setdefault(name.casefold(), []).append(name)

    resolved: List[str] = []
    unmatched: List[str] = []
    for name in names:
        folded = by_folded.get(str(name).casefold(), [])
        matches = [name] if name in configured else folded
        if len(matches) > 1:
            return [], (
                f"{name} in the instance list for {purpose} matches more than one "
                f"configured instance ({', '.join(matches)}). Pick the exact one in "
                "Settings."
            )
        if not matches:
            unmatched.append(name)
        elif matches[0] not in resolved:
            resolved.append(matches[0])
    refusal = _leftover_refusal(db, logger, unmatched, purpose, read_live)
    if refusal:
        return [], refusal
    if names and not resolved:
        return [], f"None of the instances listed for {purpose} is configured."
    return resolved, None


def _leftover_refusal(
    db: ChubDB, logger: Any, names: List[str], purpose: str, read_live: bool
) -> Optional[str]:
    """Why names matching no configured instance stop `purpose`; None if they don't."""
    if not names:
        return None
    if read_live:  # an empty cache says nothing about what a live read would find
        return (
            f"{', '.join(names)} in the instance list for {purpose} is not a "
            "configured instance, so CHUB cannot read it. Remove it from that list "
            "in Settings, or add the instance back."
        )
    try:
        cached = db.media.instance_names() + db.collection.instance_names()
        # Removing an instance drops its rows, but its posters can still be in use.
        cached += db.sync_state.instance_names()
    except Exception as e:
        logger.error(f"Cannot read the cached instance names: {e}")
        return (
            f"Cannot check what CHUB has cached for {', '.join(names)} "
            f"({public_reason(e)}) — see the server log."
        )
    cached_folded = {str(n).casefold() for n in cached}
    # Ignoring case: "OldRadarr" rows belong to a listed "oldradarr"
    removed = [n for n in names if str(n).casefold() in cached_folded]
    ignored = [n for n in names if n not in removed]  # holds nothing: leftover config
    if ignored:
        logger.warning(
            f"Ignoring {', '.join(ignored)} for {purpose}: not a configured instance, "
            "and CHUB has nothing cached for it."
        )
    if not removed:
        return None
    return (
        f"{', '.join(removed)} in the instance list for {purpose} is not a "
        "configured instance, but CHUB has a record of it, so its posters can still "
        "be in use. Remove it from that list in Settings, or add the instance back."
    )


def resync_media(
    db: ChubDB,
    logger: Any,
    names: List[str],
    purpose: str = "this check",
) -> bool:
    """Re-sync media_cache for the ARR names in `names`; False = do not trust it."""
    from backend.util.config import load_config  # call-time lookup, so tests can patch it

    try:
        known = load_config().instances
    except Exception as e:
        logger.error(f"Cannot load the config to refresh media for {purpose} ({e}).")
        return False
    arr_defs = {
        name: detail
        for kind in ARR_KINDS
        for name, detail in (getattr(known, kind, None) or {}).items()
    }
    plex_defs = known.plex or {}
    arrs = [name for name in names if name in arr_defs]
    # Cached rows of a name that cannot be re-synced (renamed, removed or disabled
    # instance) stay stale, so a check built on them would act on old data
    stuck = [name for name in names if name not in arr_defs and name not in plex_defs]
    stuck += [name for name in arrs if not getattr(arr_defs[name], "enabled", True)]
    if stuck:
        logger.error(
            f"Cannot refresh {', '.join(stuck)}: not a configured, enabled instance. "
            f"Skipping {purpose} rather than using stale data."
        )
        return False
    if not arrs:
        return True
    try:
        with Connector(
            db=db, logger=logger, instance_map={"arrs": arrs, "plex": {}}
        ) as connector:
            results = connector.update_arr_database()
    except Exception as e:
        logger.error(
            f"Could not refresh {', '.join(arrs)} for {purpose} ({e}); "
            "skipping it rather than using stale data."
        )
        return False
    failed = sorted({r.instance_name for r in results if not r.success})
    if failed:
        logger.error(
            f"Could not refresh {', '.join(failed)} for {purpose}; "
            "skipping it rather than using stale data."
        )
        return False
    return True


def plex_collections(
    db: ChubDB, logger: Any, names: List[str], purpose: str
) -> Optional[List[Dict[str, Any]]]:
    """Every collection on the Plex servers `names`, opt-in aside; None = unreadable."""
    from backend.util.config import load_config  # call-time lookup, tests patch it

    try:
        known = load_config().instances.plex or {}
    except Exception as e:
        logger.error(f"Cannot load the config to read collections for {purpose} ({e}).")
        return None
    stuck = [
        n for n in names if n not in known or not getattr(known[n], "enabled", True)
    ]
    if stuck:
        logger.error(
            f"Cannot read the collections of {', '.join(stuck)}: not a configured, "
            f"enabled Plex instance. Skipping {purpose}."
        )
        return None
    instance_map = {"arrs": [], "plex": {n: [] for n in names}}
    try:
        with Connector(db=db, logger=logger, instance_map=instance_map) as connector:
            return connector.whole_server_collections()
    except Exception as e:
        logger.error(
            f"Could not read the collections of {', '.join(names)} for {purpose} "
            f"({e}); skipping it."
        )
        return None
