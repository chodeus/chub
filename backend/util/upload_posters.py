import hashlib
import json
import os
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, Generator, Iterable, List, Mapping, Optional, Set, Tuple

from backend.util.config import PosterRenamerrConfig, load_config
from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.file_ops import copy_into_place, source_mtime
from backend.util.helper import progress, YEAR_MATCH_TOLERANCE
from backend.util.instance_names import turned_off
from backend.util.logger import Logger
from backend.util.public_error import PublicError, failure_text
from backend.util.plex_index import (
    PlexMediaIndex,
    _coerce_year,
    collection_sections,
    distinct_copies,
    media_kind,
    with_live_copies,
)
from backend.util.plex_identity import (
    after_skip,
    coverage_json,
    library_items,
    library_key,
    moved,
    parse_items,
    rematch_note,
)
from backend.util.plex import PlexClient


HIDDEN = "only in a Plex library that is not enabled in CHUB"


def _failed(reason: str) -> Dict[str, Any]:
    return {"success": False, "action": "failed", "reason": reason}


_ABSENT = {"success": False, "action": "absent", "reason": "No matching Plex entry found"}


def hidden_only(result: Optional[Dict[str, Any]]) -> str:
    """The libraries (see HIDDEN) that kept every poster of an upload out of Plex, or ""."""
    payload = (result or {}).get("payload") or {}
    hidden = payload.get("hidden") or {}
    # Any other skip is a poster Plex already has.
    in_plex = payload.get("updated", 0) + payload.get("skipped", 0) - sum(hidden.values())
    return "" if in_plex else ", ".join(hidden)


def server_errors(result: Optional[Dict[str, Any]]) -> List[str]:
    """Why each Plex server that failed as a whole got no poster of an upload."""
    payload = (result or {}).get("payload") or {}
    return [i["error"] for i in payload.get("instance_results") or [] if i.get("error")]


def upload_skip_reason(result: Optional[Dict[str, Any]]) -> str:
    """Why an upload placed nothing and failed nothing: its message, or that it never ran."""
    return (result or {}).get("message") or "upload did not run"


def no_server_text(plex_scope) -> str:
    """Why there is no server to upload to: all turned off, or none selected."""
    if upload_scopes(plex_scope):
        return "Every Plex server to upload to is turned off in Settings → Instances"
    return "No Plex instances enabled for poster upload"


def upload_scopes(plex_scope) -> Dict[str, List[str]]:
    """add_posters scopes merged per instance; [] (all libraries) wins over a list."""
    enabled: Dict[str, List[str]] = {}
    for scope in plex_scope or []:
        if not scope.add_posters:
            continue
        libraries = list(scope.library_names or [])
        current = enabled.get(scope.instance)
        if current is None:
            enabled[scope.instance] = libraries
        elif not current or not libraries:
            enabled[scope.instance] = []
        else:
            current.extend(lib for lib in libraries if lib not in current)
    return enabled


def upload_enabled_instances(
    plex_scope, plex_instances: Mapping[str, Any]
) -> Dict[str, List[str]]:
    """``upload_scopes`` without the servers turned off in Settings → Instances."""
    return {
        name: libraries
        for name, libraries in upload_scopes(plex_scope).items()
        if not turned_off(plex_instances, name)
    }


def upload_servers_off(plex_scope, plex_instances: Mapping[str, Any]) -> List[str]:
    """The servers ``upload_enabled_instances`` leaves out."""
    return [n for n in upload_scopes(plex_scope) if turned_off(plex_instances, n)]


def only_on_servers_off(
    row: Dict[str, Any],
    is_collection: bool,
    plex_scope,
    plex_instances: Mapping[str, Any],
    index_of: Callable[[str], Optional[PlexMediaIndex]],
) -> bool:
    """Whether ``row``'s image has no server on to go to: its own if a collection, else each whose snapshot holds it."""
    if is_collection:
        return turned_off(plex_instances, row.get("instance_name"))
    off = upload_servers_off(plex_scope, plex_instances)
    on = upload_enabled_instances(plex_scope, plex_instances)
    if not off or not on:
        return bool(off)

    def holds(name: str) -> bool:
        index = index_of(name)
        return index is not None and bool(index.resolve_row(row)[0])

    return any(map(holds, off)) and not any(map(holds, on))


def upload_index(db: ChubDB, instance: str) -> Optional[PlexMediaIndex]:
    """``instance``'s snapshot plus its synced collections; None without a snapshot."""
    rows = db.plex.get_by_instance(instance)
    if not rows:
        return None
    return PlexMediaIndex(rows + db.collection.get_by_instance(instance))


def file_sha256(path: str) -> Optional[str]:
    """sha256 of the file at ``path``; None when it can't be read."""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


class PosterUploadError(PublicError):
    """Base exception for poster upload operations"""

    public = "poster upload error"


class PlexConnectionError(PosterUploadError):
    """Raised when Plex connection fails"""

    public = "could not connect to Plex"


@dataclass
class UploadResult:
    """Result of a single upload operation"""

    asset_title: str
    asset_type: str
    success: bool
    action: str  # 'updated', 'skipped', 'hidden' (see _live_fallback_targets), 'absent' and 'missing' (see _settle_absent), 'failed'
    reason: str
    library_name: Optional[str] = None
    match_type: Optional[str] = None
    # Carried so the caller's notification can render "Title (Year)" /
    # "Season NN" for genuinely uploaded posters without re-querying the DB.
    year: Optional[Any] = None
    season_number: Optional[Any] = None
    artist: Optional[str] = None  # an album's
    row: Optional[Tuple[str, int]] = None  # its kind and database id, the same on every server


@dataclass
class InstanceResult:
    """Result for a single Plex instance"""

    instance_name: str
    enabled: bool
    connected: bool
    uploads: List[UploadResult]
    error_message: Optional[str] = None


@dataclass(frozen=True)
class PosterFile:
    """This pass's staged poster; ``on_record``: its upload record holds these bytes."""

    file_hash: Optional[str]
    mtime: Optional[float]
    on_record: bool
    by_mtime: bool


class PosterUploader:
    """Enhanced poster uploader with improved error handling and logging"""

    def __init__(
        self,
        db: ChubDB,
        logger: Optional[Logger] = None,
        manifest: Optional[Dict] = None,
        force: bool = False,
        refresh_plex: bool = True,
        verify_skips: bool = False,
        config: Optional[PosterRenamerrConfig] = None,
    ):
        self.full_config = load_config()
        # A run passes its own: a schedule block can override the saved settings.
        self.config = config or self.full_config.poster_renamerr
        self.db = db
        self.logger = logger or Logger(self.config.log_level, "poster_uploader")
        self.logger = self.logger.get_adapter("poster_uploader")
        self.manifest = manifest or {}
        self.force = force
        # Item-scoped runs only: a live search per item, and a Plex call per target an unchanged poster would skip.
        self.verify_skips = verify_skips
        # When False, reuse the existing plex_media_cache snapshot instead of
        # re-fetching the whole Plex library. Used by the interactive manual
        # "apply this one poster now" path so a click doesn't trigger a full
        # library sync; the cached snapshot from the last run is good enough,
        # and if it can't locate the item the match is still saved + locked and
        # applies on the next run.
        self.refresh_plex = refresh_plex

        # Cache for connections
        self._plex_clients = {}
        # Live library-type map per instance, for the webhook/manual LIVE
        # fallback when an item isn't in the cached snapshot. Filled on first use.
        self._live_lib_types: Dict[str, Dict[str, Optional[str]]] = {}
        # This pass's Plex server.
        self._server: Optional[str] = None

        # ID-matched uploads whose on-disk folder year (from *arr) disagrees
        # with the Plex item's year by more than the normal lag. Accumulated
        # across instances within a run and surfaced in the final summary.
        self._year_discrepancies: List[Dict[str, Any]] = []

    def run(self) -> Dict[str, Any]:
        """
        Main entry point for poster uploading with improved error handling.

        Returns:
            Dict with comprehensive results and minimal verbose logging
        """
        try:
            # Parse instance configuration
            enabled_instances = self._get_enabled_instances()

            if not enabled_instances:
                message = no_server_text(self.config.plex_scope)
                self.logger.info(message)
                return self._create_result(
                    success=False,
                    message=message,
                    error_code="NO_ENABLED_INSTANCES",
                )

            # Update Plex database once for all instances (skippable for the
            # interactive single-item apply, which reuses the cached snapshot).
            if self.refresh_plex:
                self._update_plex_database(enabled_instances)

            # Process each enabled instance
            instance_results = []
            for instance_name, library_names in enabled_instances.items():
                result = self._process_instance(instance_name, library_names)
                instance_results.append(result)

            # Generate final result
            return self._compile_final_result(instance_results)

        except Exception as e:
            self.logger.error(f"Poster upload failed: {e}", exc_info=True)
            return self._create_result(
                success=False,
                message=failure_text("Poster upload", e),
                error_code="UPLOAD_EXCEPTION",
            )
        finally:
            self._cleanup_connections()

    def _get_enabled_instances(self) -> Dict[str, List[str]]:
        """Get enabled Plex instances with their library names"""
        plex = self.full_config.instances.plex
        enabled_instances = upload_enabled_instances(self.config.plex_scope, plex)
        for name in upload_servers_off(self.config.plex_scope, plex):
            self.logger.info(f"{name}: disabled; skipping.")
        disabled_instances = [
            scope.instance
            for scope in self.config.plex_scope or []
            if not scope.add_posters
        ]

        # Log disabled instances once, concisely
        if disabled_instances:
            self.logger.debug(f"Disabled instances: {', '.join(disabled_instances)}")

        return enabled_instances

    def _update_plex_database(self, enabled_instances: Dict[str, List[str]]):
        """Refresh the Plex snapshot for enabled instances.

        Routed through the shared TTL guard (general.plex_cache_ttl_seconds)
        so a chained run that just walked Plex — e.g. poster_renamerr →
        upload — reuses the fresh snapshot instead of re-walking the whole
        library. A lazy per-item live lookup at apply time still covers items
        added in the gap.
        """
        from backend.util.plex_refresh import refresh_plex_cache_if_stale

        try:
            refresh_plex_cache_if_stale(
                self.db, self.full_config, self.logger, enabled_instances
            )
        except Exception as e:
            raise PosterUploadError(f"Failed to update Plex database: {e}")

    def _process_instance(
        self, instance_name: str, library_names: List[str]
    ) -> InstanceResult:
        """Process a single Plex instance"""
        try:
            # Get Plex configuration
            plex_config = self.full_config.instances.plex.get(instance_name)
            if not plex_config:
                return InstanceResult(
                    instance_name=instance_name,
                    enabled=True,
                    connected=False,
                    uploads=[],
                    error_message=f"Configuration not found for instance '{instance_name}'",
                )

            # Connect to Plex
            with self._get_plex_client(
                instance_name, plex_config.url, plex_config.api
            ) as plex_client:
                if not plex_client.is_connected():
                    return InstanceResult(
                        instance_name=instance_name,
                        enabled=True,
                        connected=False,
                        uploads=[],
                        error_message=f"Failed to connect to Plex instance '{instance_name}'",
                    )

                index = upload_index(self.db, instance_name)
                if index is None:
                    return InstanceResult(
                        instance_name=instance_name,
                        enabled=True,
                        connected=True,
                        uploads=[],
                        error_message=f"No media cache found for instance '{instance_name}'",
                    )

                # Process assets
                self._server = instance_name
                assets = self._get_assets_from_manifest()
                upload_results = self._sync_all_assets(
                    assets, plex_client, index, self.config.dry_run
                )

                return InstanceResult(
                    instance_name=instance_name,
                    enabled=True,
                    connected=True,
                    uploads=upload_results,
                )

        except Exception as e:
            self.logger.error(f"Error processing instance '{instance_name}': {e}")
            return InstanceResult(
                instance_name=instance_name,
                enabled=True,
                connected=False,
                uploads=[],
                error_message=failure_text(f"Instance {instance_name}", e),
            )

    @contextmanager
    def _get_plex_client(
        self, instance_name: str, url: str, api: str
    ) -> Generator[PlexClient, None, None]:
        """Get or create Plex client with connection caching"""
        if instance_name not in self._plex_clients:
            client = PlexClient(url, api, self.logger)
            if not client.is_connected():
                raise PlexConnectionError(
                    f"Failed to connect to Plex instance '{instance_name}'"
                )
            self._plex_clients[instance_name] = client

        yield self._plex_clients[instance_name]

    def _get_assets_from_manifest(self) -> List[Dict]:
        """Get assets from manifest with error handling"""
        assets = []

        # Process media assets
        for asset_id in self.manifest.get("media_cache", []):
            try:
                asset = self.db.media.get_by_id(asset_id)
                if asset:
                    assets.append(asset)
                else:
                    self.logger.warning(f"Media asset ID {asset_id} not found")
            except Exception as e:
                self.logger.error(f"Error retrieving media asset {asset_id}: {e}")

        # Process collection assets
        for asset_id in self.manifest.get("collections_cache", []):
            try:
                asset = self.db.collection.get_by_id(asset_id)
                if asset:
                    assets.append(asset)
                else:
                    self.logger.warning(f"Collection asset ID {asset_id} not found")
            except Exception as e:
                self.logger.error(f"Error retrieving collection asset {asset_id}: {e}")

        return assets

    # Each kind's progress bar, in the order a run uploads them.
    _KINDS = {
        "movie": ("Syncing movie posters", "movie"),
        "show": ("Syncing series posters", "series"),
        "season": ("Syncing season posters", "season"),
        "collection": ("Syncing collection posters", "collection"),
        "artist": ("Syncing artist posters", "artist"),
        "album": ("Syncing album covers", "album"),
    }

    def _sync_all_assets(
        self,
        assets: List[Dict],
        plex_client: PlexClient,
        index: PlexMediaIndex,
        dry_run: bool,
    ) -> List[UploadResult]:
        """Upload each matched asset, a kind at a time in ``_KINDS`` order."""
        kinds: Dict[Optional[str], List[Dict]] = {}
        for asset in assets:
            if asset.get("matched") == 1:
                kinds.setdefault(media_kind(asset), []).append(asset)
        results: List[UploadResult] = []
        for kind, (desc, unit) in self._KINDS.items():
            batch = kinds.get(kind)
            if not batch:
                continue
            with progress(
                batch, desc=desc, total=len(batch), unit=unit, logger=self.logger
            ) as bar:
                for asset in bar:
                    result = self._sync_single_asset(asset, plex_client, index, dry_run)
                    results.append(replace(result, row=(kind, asset.get("id"))))
        return results

    def _sync_single_asset(
        self,
        asset: Dict,
        plex_client: PlexClient,
        index: PlexMediaIndex,
        dry_run: bool,
    ) -> UploadResult:
        """Sync a single asset with comprehensive error handling"""

        asset_title = asset.get("title", "Unknown")
        asset_type = asset.get("asset_type", "unknown")
        season_number = asset.get("season_number")
        poster_path = asset.get("renamed_file")
        if not poster_path:
            # Nullable for a matched row whose poster was never staged. The
            # hash fallback would reach open(None) — and skip it under dry_run.
            return UploadResult(
                asset_title=asset_title,
                asset_type=asset_type,
                success=False,
                action="failed",
                reason="Could not read poster file",
            )

        try:
            matched_entries, match_type, miss = self._plex_entries(
                plex_client, asset, index
            )
            if not matched_entries:
                return UploadResult(asset_title, asset_type, **miss)

            # Every Plex copy gets the poster: each library (HD and 4K), each copy.
            targets = distinct_copies(matched_entries)
            lib_label = ", ".join(
                dict.fromkeys(str(t.get("library_name")) for t in targets)
            )

            # Judged per "server/library": a library this hash has not reached on
            # this server, or whose Plex item was re-matched or re-added, owes it.
            server = self._server
            current_items = library_items(targets, server)
            record = parse_items(asset.get("uploaded_items"))
            gone = moved(record, current_items)
            owed = (set(current_items) - set(record)) | gone

            poster = self._poster_file(asset, poster_path, dry_run)
            if poster is None:
                return UploadResult(
                    asset_title=asset_title,
                    asset_type=asset_type,
                    success=False,
                    action="failed",
                    reason="Could not read poster file",
                )
            if poster.on_record and not self.force:
                upload_targets = self._owed_targets(
                    plex_client, asset, targets, owed
                )
                if not upload_targets:
                    skipped = UploadResult(
                        asset_title=asset_title,
                        asset_type=asset_type,
                        success=True,
                        action="skipped",
                        reason=self._note_skip(
                            asset, poster, record, current_items, dry_run
                        ),
                        library_name=lib_label,
                        match_type=match_type,
                    )
                    return replace(skipped, **miss)
            else:
                upload_targets = targets
            # New bytes reset the record; the same bytes keep it, forced or not.
            base = record if poster.on_record else {}

            if gone:
                self.logger.info(rematch_note(asset, gone, "poster", dry_run))
            # Hashed before the uploads: a source replaced meanwhile must stage again.
            source_hash = None if dry_run else self._source_file_hash(asset)
            uploaded_libs: List[str] = []
            reached: Set[str] = set()
            refused: Set[str] = set()
            errors = False
            for entry in upload_targets:
                key = library_key(entry, server)
                sent = self._push(plex_client, asset, entry, poster_path, dry_run)
                if not sent:
                    refused.add(key)
                    errors |= sent is False
                    continue
                uploaded_libs.append(str(entry.get("library_name")))
                reached.add(key)

            if uploaded_libs:
                # Never persist in dry-run — a pretend upload must not write the
                # hash/mtime or covered-library set, or a later real run would
                # skip the asset as already done.
                if not dry_run:
                    # A library where any copy refused it stays owed.
                    covered = (set(base) | reached) - refused
                    self._update_asset_database(
                        asset,
                        poster.file_hash,
                        poster.mtime,
                        uploaded_items=coverage_json(covered, current_items, record),
                        source_file_hash=source_hash,
                    )

                self._note_year_discrepancy(asset, matched_entries, match_type)

                updated = UploadResult(
                    asset_title=asset_title,
                    asset_type=asset_type,
                    success=True,
                    action="updated",
                    reason="Successfully uploaded",
                    library_name=", ".join(dict.fromkeys(uploaded_libs)),
                    match_type=match_type,
                    year=asset.get("year"),
                    season_number=asset.get("season_number"),
                    artist=asset.get("parent_title"),
                )
                return replace(updated, **miss)
            else:
                return UploadResult(
                    asset_title=asset_title,
                    asset_type=asset_type,
                    **self._unsent(errors, season_number),
                    library_name=lib_label,
                    match_type=match_type,
                )

        except Exception as e:
            self.logger.warning(f"Error processing asset '{asset_title}': {e}")
            return UploadResult(
                asset_title=asset_title,
                asset_type=asset_type,
                success=False,
                action="failed",
                reason=failure_text("Processing", e),
            )

    @staticmethod
    def _unsent(errors: bool, season_number: Optional[int]) -> Dict[str, Any]:
        """UploadResult fields of a poster that none of the Plex items found for it took."""
        if errors:
            return _failed("Upload to Plex failed")
        if season_number is not None:
            return {**_ABSENT, "reason": "Season not found in Plex yet"}
        return _ABSENT

    def _poster_file(
        self, asset: Dict, poster_path: str, dry_run: bool
    ) -> Optional[PosterFile]:
        """Trusts an unforced same mtime, else hashes the file (None if unreadable)."""
        try:
            mtime: Optional[float] = os.stat(poster_path).st_mtime
        except OSError:
            mtime = None
        record_hash = asset.get("file_hash")
        record_mtime = asset.get("file_mtime")
        if (
            not self.force
            and record_mtime is not None
            and mtime is not None
            and float(record_mtime) == float(mtime)
        ):
            return PosterFile(record_hash, mtime, on_record=True, by_mtime=True)
        file_hash = self._compute_file_hash(poster_path, dry_run)
        if not file_hash:
            return None
        return PosterFile(file_hash, mtime, file_hash == record_hash, by_mtime=False)

    def _note_skip(
        self,
        asset: Dict,
        poster: PosterFile,
        record: Dict[str, str],
        current_items: Dict[str, Optional[str]],
        dry_run: bool,
    ) -> str:
        """Record a skip's Plex items (never in dry-run); returns why it skipped."""
        if poster.by_mtime:
            noted = after_skip(current_items, record)
            if noted is not None and not dry_run:
                self._update_asset_database(
                    asset, poster.file_hash, uploaded_items=noted
                )
            return "File unchanged (mtime)"
        # Same bytes, new or unknown mtime: refresh the fast-path key too.
        if not dry_run:
            self._update_asset_database(
                asset,
                poster.file_hash,
                poster.mtime,
                uploaded_items=coverage_json(record, current_items, record),
                source_file_hash=self._source_file_hash(asset),
            )
        return "File unchanged"

    def _push(
        self,
        plex_client: PlexClient,
        asset: Dict,
        entry: Dict,
        poster_path: str,
        dry_run: bool,
    ) -> Optional[bool]:
        """Upload to one target, then the steps that apply; see PlexClient._upload_artwork."""
        asset_type = asset.get("asset_type")
        ok = plex_client.upload_poster(
            library_name=entry["library_name"],
            item_title=entry["title"],
            poster_path=poster_path,
            year=entry.get("year"),
            is_collection=asset_type == "collection",
            season_number=asset.get("season_number"),
            dry_run=dry_run,
            plex_id=entry.get("plex_id"),
            row=asset,
        )
        if not ok:
            return ok
        if asset_type == "artist":
            self._lock_artist_art(plex_client, entry, dry_run)
        # Optional LMA disk sidecars (image-only, refresh-proof).
        if asset_type in ("artist", "album") and getattr(
            self.config, "music_lma_sidecars", False
        ):
            self._write_music_sidecar(asset_type, poster_path, entry, dry_run)
        # Every item this upload reached loses its Overlay label.
        if self._has_overlay(entry):
            reached = {**entry, "season_number": asset.get("season_number")}
            plex_client.remove_label(reached, "Overlay", dry_run)
        # Be gentle on Plex: optional inter-upload delay between each
        # real upload (never after a skip, never in dry-run).
        if not dry_run:
            self._throttle()
        return True

    def _lock_artist_art(
        self, plex_client: PlexClient, entry: Dict, dry_run: bool = False
    ) -> None:
        """Lock an artist's thumb and art when opted in: Plex's music agent reverts them to album art on refresh."""
        if getattr(self.config, "music_lock_artist_art", False):
            plex_client.lock_field(
                library_name=entry["library_name"],
                item_title=entry["title"],
                fields=["thumb", "art"],
                year=entry.get("year"),
                dry_run=dry_run,
                plex_id=entry.get("plex_id"),
            )

    @staticmethod
    def _source_file_hash(asset: Dict) -> Optional[str]:
        """sha256 of ``original_file`` for Poster Renamerr's skip; "" makes it stage again."""
        path, staged_from = asset.get("original_file"), asset.get("staged_source")
        if not path:
            return None
        source_hash = file_sha256(path)
        staged_at = asset.get("staged_source_mtime")
        if staged_at is None:
            return source_hash
        if staged_from != path:
            # A gone poster kept over this match stays (staged_from_elsewhere ranked it).
            kept = not asset.get("user_confirmed") and not os.path.lexists(staged_from or "")
            return source_hash if kept else ""
        # Read after the hash: a source replaced while it was read must stage again.
        return source_hash if source_mtime(path) == staged_at else ""

    # Plex section type(s) an asset of each type can live in — targets the LIVE
    # fallback at only the right kind of library. A collection's: collection_sections.
    _PLEX_TYPE_FOR_ASSET = {
        "movie": ("movie",),
        "show": ("show",),
        "artist": ("artist",),
        "album": ("artist",),
    }

    def _plex_entries(
        self, plex_client: PlexClient, asset: Dict, index: PlexMediaIndex
    ) -> Tuple[List[Dict], Optional[str], Dict[str, Any]]:
        """The asset's entries in Plex, how they were matched, and UploadResult fields for what is missing, else {}."""
        entries, match_type = index.resolve_row(asset)
        if not entries:
            entries, miss = self._live_fallback_targets(plex_client, asset)
            return entries, "LIVE", miss
        if self.verify_skips and asset.get("asset_type") in ("movie", "show"):
            entries, miss = self._with_copies_now(plex_client, asset, entries)
            return entries, match_type, miss
        return entries, match_type, {}

    def _search_live(
        self, plex_client: PlexClient, asset: Dict, known: Iterable[Dict] = ()
    ) -> Tuple[List[Dict], Dict[str, Any]]:
        """The asset's entries in Plex now, and UploadResult fields for what could not be read, else {}."""
        asset_type = asset.get("asset_type")
        plex_types = (
            collection_sections(asset.get("library_type"))
            if asset_type == "collection"
            else self._PLEX_TYPE_FOR_ASSET.get(asset_type, ())
        )
        # Per Plex server: the asset's instance_name is its *arr instance.
        cache_key = str(getattr(plex_client, "url", None) or id(plex_client))
        try:
            libs = self._live_libraries_of_types(plex_client, cache_key, plex_types)
        except Exception:  # get_libraries logged it
            return [], _failed("Could not read the list of Plex libraries")
        found, unread = plex_client.find_live(libs, asset, known)
        season = asset.get("season_number")
        if self.verify_skips and season is not None:
            found, unseen = plex_client.season_rows(found, season)
            unread = unread + unseen
        unread = [lib for lib in dict.fromkeys(unread) if self._opted_in(lib)]
        if unread:
            return found, _failed(f"Could not search Plex library {', '.join(unread)}")
        return found, {}

    def _opted_in(self, library_name: Any) -> bool:
        detail = self.full_config.instances.plex.get(self._server)
        return Connector.library_opted_in(detail, library_name)

    def _live_fallback_targets(
        self, plex_client: PlexClient, asset: Dict
    ) -> Tuple[List[Dict], Dict[str, Any]]:
        """An item the snapshot lacks: its entries in Plex now, and UploadResult fields for what is missing, else {}."""
        found, miss = self._search_live(plex_client, asset)
        entries = [e for e in found if self._opted_in(e["library_name"])]
        if entries and not self.verify_skips:
            return entries, {}  # the library not read stays owed to the next run
        if entries or miss:
            return entries, miss
        if found:
            # Not a failure: the settings leave its library out.
            return [], {
                "success": True,
                "action": "hidden",
                "reason": HIDDEN,
                "library_name": ", ".join(dict.fromkeys(e["library_name"] for e in found)),
            }
        return [], _ABSENT

    def _with_copies_now(
        self, plex_client: PlexClient, asset: Dict, indexed: List[Dict]
    ) -> Tuple[List[Dict], Dict[str, Any]]:
        """See with_live_copies: the import that sent a webhook can be a copy newer than the snapshot."""
        found, miss = self._search_live(plex_client, asset, indexed)
        live = [e for e in found if self._opted_in(e["library_name"])]
        if asset.get("season_number") is not None and not miss:
            # Every library was read: a show standing in for its season does not have it.
            indexed = [e for e in indexed if e.get("season_number") is not None]
        copies = with_live_copies(indexed, live)
        return copies, miss if copies else _ABSENT

    def _live_libraries_of_types(
        self, plex_client: PlexClient, cache_key: str, plex_types: Tuple[str, ...]
    ) -> List[str]:
        """Instance libraries of ``plex_types``, or of a type Plex could not say."""
        type_map = self._live_lib_types.get(cache_key)
        if type_map is None:
            names = plex_client.get_libraries()
            type_map = {name: plex_client.section_type(name) for name in names}
            if None not in type_map.values():  # else the next asset reads them again
                self._live_lib_types[cache_key] = type_map
        return [name for name, typ in type_map.items() if typ in (None, *plex_types)]

    def _owed_targets(
        self,
        plex_client: PlexClient,
        asset: Dict,
        targets: List[Dict],
        owed_keys: Set[str],
    ) -> List[Dict]:
        """Targets an unchanged poster still owes: ``owed_keys`` libraries, plus (verify_skips) copies showing no upload."""
        owed = [t for t in targets if library_key(t, self._server) in owed_keys]
        if not self.verify_skips:
            return owed
        for t in targets:
            if t in owed:
                continue
            missing = plex_client.copies_without_upload(
                t["library_name"],
                t["title"],
                year=t.get("year"),
                is_collection=asset.get("asset_type") == "collection",
                season_number=asset.get("season_number"),
                plex_id=t.get("plex_id"),
                row=asset,
            )
            for rating_key in missing or []:
                self.logger.info(
                    f"Plex shows no uploaded poster for '{t['title']}' in "
                    f"'{t['library_name']}'; uploading it again"
                )
                # Only that copy: a title-searched target can cover several.
                owed.append({**t, "plex_id": rating_key})
        return owed

    def _note_year_discrepancy(
        self,
        asset: Dict,
        matched_entries: List[Dict],
        match_type: Optional[str],
    ) -> None:
        """Warn when a poster was matched to Plex by a unique ID (tmdb/tvdb/imdb)
        but the on-disk folder year (from Radarr/Sonarr) disagrees with the Plex
        item's year by more than the normal ±tolerance lag.

        The upload itself is correct — a guid match is authoritative (see
        ``PlexMediaIndex._match``), so we trust the ID over the folder year. But
        a large year gap signals stale metadata on one side (a wrong ID entered,
        or an un-refreshed Plex item) that the user may want to reconcile. A
        TITLE match is already year-disambiguated upstream and can never reach
        here with a mismatch, so only guid matches are inspected. Recorded once
        per asset and only on an actual upload, so unchanged files don't re-warn
        every run."""
        if not match_type or match_type.upper() in ("TITLE", "LIVE"):
            return
        folder_year = _coerce_year(asset.get("year"))
        if folder_year is None:
            return
        for entry in matched_entries:
            plex_year = _coerce_year(entry.get("year"))
            if (
                plex_year is None
                or abs(plex_year - folder_year) <= YEAR_MATCH_TOLERANCE
            ):
                continue
            title = str(asset.get("title") or "Unknown")
            descriptor = {
                "title": title,
                "folder_year": folder_year,
                "plex_year": plex_year,
                "match_type": match_type,
            }
            if descriptor not in self._year_discrepancies:
                self._year_discrepancies.append(descriptor)
            self.logger.warning(
                f"Year discrepancy: matched '{title}' by {match_type} and uploaded, "
                f"but Plex year {plex_year} differs from the Radarr/Sonarr folder "
                f"year {folder_year} — uploaded by ID, review for stale metadata"
            )
            return

    def _throttle(self) -> None:
        """Sleep the configured inter-upload delay (poster_renamerr.upload_delay_ms)."""
        delay_ms = int(getattr(self.config, "upload_delay_ms", 0) or 0)
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)

    def _update_asset_database(
        self,
        asset: Dict,
        file_hash: str,
        file_mtime: Optional[float] = None,
        source_file_hash: Optional[str] = None,
        uploaded_items: Optional[str] = None,
    ):
        """Persist the upload record: hashes, mtime and the "server/library" -> Plex items reached."""
        try:
            if asset.get("asset_type") == "collection":
                self.db.collection.update(
                    title=asset.get("title"),
                    year=asset.get("year"),
                    library_name=asset.get("library_name"),
                    instance_name=asset.get("instance_name"),
                    matched_value=None,
                    original_file=None,
                    renamed_file=None,
                    file_hash=file_hash,
                    file_mtime=file_mtime,
                    uploaded_items=uploaded_items,
                    source_file_hash=source_file_hash,
                    id=asset.get("id"),
                )
            else:
                self.db.media.update(
                    asset_type=asset.get("asset_type"),
                    title=asset.get("title"),
                    year=asset.get("year"),
                    instance_name=asset.get("instance_name"),
                    matched_value=None,
                    season_number=asset.get("season_number"),
                    original_file=None,
                    renamed_file=None,
                    file_hash=file_hash,
                    file_mtime=file_mtime,
                    uploaded_items=uploaded_items,
                    source_file_hash=source_file_hash,
                    id=asset.get("id"),
                )
        except Exception as e:
            self.logger.error(
                f"Failed to update database for asset '{asset.get('title')}': {e}"
            )

    @staticmethod
    def _settle_absent(instance_results: List[InstanceResult]) -> List[InstanceResult]:
        """A title one server lacks is missing only when no other server has it."""
        has = {u.row for result in instance_results for u in result.uploads if u.success}
        return [
            replace(
                result,
                uploads=[
                    replace(u, action="missing") if u.action == "absent" and u.row not in has else u
                    for u in result.uploads
                ],
            )
            for result in instance_results
        ]

    def _compile_final_result(
        self, instance_results: List[InstanceResult]
    ) -> Dict[str, Any]:
        """Compile final result with clean summary logging"""
        instance_results = self._settle_absent(instance_results)
        total_updated = 0
        total_skipped = 0
        total_failed = 0
        successful_instances = 0
        # Per-poster record of every GENUINE upload this run (action ==
        # 'updated'), across instances. The scheduled plex path notifies from
        # this — never from the staged/rename output — so a skipped or failed
        # poster can't masquerade as an upload in Discord/Notifiarr.
        uploaded_records: List[Dict[str, Any]] = []

        for instance_result in instance_results:
            if instance_result.connected and not instance_result.error_message:
                successful_instances += 1

                updated_results = [
                    r for r in instance_result.uploads if r.action == "updated"
                ]
                updated = len(updated_results)
                skipped = len(
                    [r for r in instance_result.uploads if r.action in ("skipped", "hidden")]
                )
                failed = len(
                    [r for r in instance_result.uploads if r.action in ("failed", "missing")]
                )
                uploaded_records.extend(
                    {
                        "title": r.asset_title,
                        "year": r.year,
                        "asset_type": r.asset_type,
                        "season_number": r.season_number,
                        "artist": r.artist,
                        "library_name": r.library_name,
                        "instance": instance_result.instance_name,
                    }
                    for r in updated_results
                )

                total_updated += updated
                total_skipped += skipped
                total_failed += failed

                # Log instance summary concisely
                self.logger.info(
                    f"{instance_result.instance_name}: {updated} updated, {skipped} skipped, {failed} failed"
                )

        # Log overall summary
        self.logger.info(
            f"Upload summary: {total_updated} updated, {total_skipped} skipped, {total_failed} failed"
        )

        # Surface ID-matched uploads whose *arr folder year disagrees with Plex.
        # These uploaded correctly (the ID is authoritative); the warning just
        # flags stale metadata worth reconciling.
        if self._year_discrepancies:
            self.logger.warning(
                f"{len(self._year_discrepancies)} ID-matched upload(s) had a year "
                "mismatch between the Radarr/Sonarr folder and Plex (uploaded "
                "correctly by ID — review for stale metadata):\n"
                + "\n".join(
                    f"  • {d['title']}: folder {d['folder_year']} vs Plex "
                    f"{d['plex_year']} ({d['match_type']})"
                    for d in self._year_discrepancies
                )
            )

        uploads = [u for r in instance_results for u in r.uploads]
        failed_details = [
            f"  • {u.asset_title}: {u.reason}" for u in uploads if u.action in ("failed", "missing")
        ]
        # Of "failed": what the notification tells apart, each poster once for all servers.
        unsent = {u.row for u in uploads if u.action == "failed"}
        not_in_plex = {u.row for u in uploads if u.action == "missing"} - unsent
        if failed_details:
            self.logger.info("Failed uploads:\n" + "\n".join(failed_details))
        hidden = Counter(u.library_name for u in uploads if u.action == "hidden")
        if hidden:
            self.logger.info(
                f"Not uploaded, {HIDDEN}:\n"
                + "\n".join(f"  • {lib}: {count}" for lib, count in hidden.items())
            )

        # Determine overall success
        overall_success = total_failed == 0 and successful_instances > 0
        message = f"Upload complete: {total_updated} updated, {total_skipped} skipped, {total_failed} failed"

        return self._create_result(
            success=overall_success,
            message=". ".join(
                [message, *(r.error_message for r in instance_results if r.error_message)]
            ),
            error_code=None if overall_success else "UPLOAD_FAILURES",
            payload={
                "updated": total_updated,
                "skipped": total_skipped,
                "failed": total_failed,
                "unsent": len(unsent),
                "not_in_plex": len(not_in_plex),
                "hidden": dict(hidden),
                "uploaded": uploaded_records,
                "year_discrepancies": list(self._year_discrepancies),
                "instances_processed": successful_instances,
                "instance_results": [
                    {
                        "instance": r.instance_name,
                        "enabled": r.enabled,
                        "connected": r.connected,
                        "uploads": len(r.uploads),
                        "error": r.error_message,
                    }
                    for r in instance_results
                ],
            },
        )

    def _create_result(
        self,
        success: bool,
        message: str,
        error_code: Optional[str],
        payload: Optional[Dict] = None,
    ) -> Dict[str, Any]:
        """Create standardized result dictionary"""
        return {
            "success": success,
            "message": message,
            "error_code": error_code,
            "payload": {"manifest": self.manifest, **(payload or {})},
        }

    def _cleanup_connections(self):
        """Clean up cached connections"""
        self._plex_clients.clear()

    def _write_music_sidecar(
        self, asset_type: str, poster_path: str, entry: Dict, dry_run: bool
    ) -> None:
        """Copy a poster/cover into the Plex music library folder as a Local
        Media Assets sidecar — ``cover.jpg`` for albums, ``artist-poster.jpg``
        for artists. Writes an image file ONLY (never audio), into a folder that
        must already exist inside the Plex library. Non-fatal on any error.
        """
        try:
            paths = entry.get("file_paths")
            if isinstance(paths, str):
                paths = json.loads(paths or "[]")
            folders = [p for p in (paths or []) if p and os.path.isdir(p)]
            if not folders:
                return
            name = "cover.jpg" if asset_type == "album" else "artist-poster.jpg"
            for folder in folders:
                dest = os.path.join(folder, name)
                if dry_run:
                    self.logger.debug(f"[DRY RUN] Would write music sidecar {dest}")
                    continue
                copy_into_place(poster_path, dest, keep_mode=False)
                self.logger.debug(f"[MUSIC_SIDECAR] {dest}")
        except Exception as e:
            self.logger.warning(
                f"Music sidecar write failed for '{entry.get('title')}': {e}"
            )

    @staticmethod
    def _compute_file_hash(poster_path: str, dry_run: bool = False) -> Optional[str]:
        """Compute file hash with proper error handling"""
        if dry_run:
            return "dry_run_hash"
        return file_sha256(poster_path)

    @staticmethod
    def _has_overlay(item: Dict) -> bool:
        """Check if item has overlay label"""
        labels = item.get("labels", [])
        if isinstance(labels, str):
            try:
                labels = json.loads(labels)
            except (json.JSONDecodeError, TypeError):
                labels = []
        return "Overlay" in labels
