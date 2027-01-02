# modules/labelarr.py

import json
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.util.arr import create_arr_client
from backend.util.arr_instances import (
    WHOLE_ITEM_TYPES,
    instance_detail,
    row_kind,
    whole_item,
    wrong_client,
)
from backend.util.base_module import ChubModule
from backend.util.connector import Connector, resync_media
from backend.util.database import ChubDB
from backend.util.helper import create_table, print_settings
from backend.util.import_runs import AFTER_TAGARR
from backend.util.instance_names import arr_kind, arr_turned_off
from backend.util.logger import Logger
from backend.util.notification import NotificationManager
from backend.util.plex import PlexClient
from backend.util.public_error import failure_text, public_reason


class Labelarr(ChubModule):
    def __init__(self, logger: Optional[Logger] = None) -> None:
        """
        Standard constructor using dependency injection.

        Args:
            logger: Logger instance
        """
        super().__init__(logger=logger)

    def _parse_tags(self, raw: Any) -> List[str]:
        """
        Safely convert a stored tags field (list or JSON string) into a list[str].

        Args:
            raw: Raw tags data from database (list, JSON string, or other)

        Returns:
            List of string tags, empty list if parsing fails
        """
        if isinstance(raw, list):
            return [t for t in raw if isinstance(t, str)]
        if isinstance(raw, str):
            try:
                val = json.loads(raw)
                if isinstance(val, list):
                    return [t for t in val if isinstance(t, str)]
            except Exception:
                logger = getattr(self, "logger", None)
                if logger:
                    logger.debug(f"Could not parse tags JSON: {raw!r}")
                return []
        return []

    @staticmethod
    def _refuse_row(
        media_item: Dict[str, Any], source_instance: str
    ) -> Optional[Dict[str, Any]]:
        """The failure reply for a row this sync must not tag, or None."""
        name = media_item.get("instance_name")
        if name != source_instance:
            return {
                "success": False,
                "message": f"Media item {media_item.get('id')} belongs to "
                f"{name}, not {source_instance}",
                "error_code": "INSTANCE_MISMATCH",
            }
        if not row_kind(media_item):
            return {
                "success": False,
                "message": f"The *arr type of '{media_item.get('title')}' is not "
                "recorded; refresh the media cache and try again",
                "error_code": "NOT_TAGGABLE",
            }
        if not whole_item(media_item):
            return {
                "success": False,
                "message": "Labelarr tags whole movies, series and artists only",
                "error_code": "NOT_TAGGABLE",
            }
        return None

    def _write_arr_tags(
        self, media_item: Dict[str, Any], add: List[str], remove: List[str]
    ) -> Optional[str]:
        """Apply the tag changes to the row's own *arr item; why it failed, or None."""
        name, arr_id = media_item.get("instance_name"), media_item.get("arr_id")
        if not arr_id:
            return f"it has no {name} id in the media cache; refresh the media cache and try again"
        detail = instance_detail(self.full_config.instances, media_item)
        if detail is None:
            return f"{name} is not configured"
        client = create_arr_client(detail.url, detail.api, self.logger)
        try:
            return self._apply_tags(client, media_item, add, remove)
        finally:
            session = getattr(client, "session", None)
            if session is not None:
                session.close()

    def _apply_tags(
        self, client: Any, media_item: Dict[str, Any], add: List[str], remove: List[str]
    ) -> Optional[str]:
        """Remove then add tags through ``client``; why it failed, or None."""
        name, arr_id, kind = (
            media_item.get("instance_name"),
            media_item.get("arr_id"),
            row_kind(media_item),
        )
        if not client or not client.is_connected():
            return f"could not connect to {name}"
        mismatch = wrong_client(client, kind, name)
        if mismatch:
            return mismatch
        # Remove before add, the order media_cache.change_tags applies them in.
        writes = (
            ("removing", "removed", remove, lambda: client.remove_tags_by_name([arr_id], remove)),
            ("adding", "added", add, lambda: client.add_tags_by_name(arr_id, add)),
        )
        landed = ""
        # A request that runs out of retries returns None instead of raising.
        for verb, past, tags, write in writes:
            if not tags:
                continue
            try:
                confirmed = write()
            except Exception as e:
                self.logger.error(f"{verb} tags on {kind} item {arr_id} in {name}: {e}")
                return f"{landed}{verb} tags in {name} failed: {public_reason(e)} — see the server log"
            if confirmed is None:
                return f"{landed}{name} did not confirm {verb} {', '.join(tags)} — see the server log"
            landed = f"{name} {past} {', '.join(tags)}, but "
        return None

    def _parse_labels(self, raw: Any) -> List[str]:
        """Parse labels (same format as tags)."""
        return self._parse_tags(raw)

    def _build_instance_map(self) -> Dict[str, Any]:
        """
        Build the instance map for Connector from self.config.mappings.

        Returns:
            Dictionary mapping instance types to their configurations
            Format: {'arrs': [instance_names], 'plex': {instance: [libraries]}}
        """
        arrs = set()
        plex_map: Dict[str, set] = {}

        for mapping in getattr(self.config, "mappings", []) or []:
            if getattr(mapping, "enabled", True) is False:
                continue
            app_instance = getattr(mapping, "app_instance", None)
            if isinstance(app_instance, str) and app_instance.strip():
                arrs.add(app_instance)

            plex_instances = getattr(mapping, "plex_instances", []) or []
            for pi in plex_instances:
                # Support both attr-style and dict-style entries
                inst = (
                    getattr(pi, "instance", None)
                    if hasattr(pi, "instance")
                    else (pi.get("instance") if isinstance(pi, dict) else None)
                )
                libs = (
                    getattr(pi, "library_names", None)
                    if hasattr(pi, "library_names")
                    else (pi.get("library_names") if isinstance(pi, dict) else None)
                )
                if not inst:
                    continue
                if inst not in plex_map:
                    plex_map[inst] = set()
                if libs:
                    for name in libs:
                        if isinstance(name, str) and name.strip():
                            plex_map[inst].add(name)

        result: Dict[str, object] = {}
        if arrs:
            result["arrs"] = sorted(arrs)
        if plex_map:
            # Use the simple accepted form: {'plex': {'inst': ['Lib1', 'Lib2']}}
            result["plex"] = {
                inst: sorted(list(libs)) for inst, libs in plex_map.items()
            }
        return result

    @staticmethod
    def _rows_by_plex_id(db: ChubDB) -> Dict[int, List[Dict[str, Any]]]:
        """The movies, series, artists and albums mapped to each Plex row, by its id."""
        index: Dict[int, List[Dict[str, Any]]] = {}
        for row in db.media.get_all():
            if row.get("plex_mapping_id") is None:
                continue
            if whole_item(row) or row.get("asset_type") == "album":
                index.setdefault(row["plex_mapping_id"], []).append(row)
        return index

    def _mapping_types(self, db: ChubDB, app_instance: str) -> Set[str]:
        """The Plex types the instance's items are; none when nothing is cached for it."""
        # Names are unique only within a type: the first is the one Connector syncs.
        instances = self.full_config.instances
        kind = arr_kind(instances, app_instance)
        rows = db.media.get_by_instance(app_instance) or []
        if not any(row_kind(row) == kind and whole_item(row) for row in rows):
            return set()
        return {"artist", "album"} if kind == "lidarr" else {WHOLE_ITEM_TYPES[kind]}

    @staticmethod
    def _labels_of(mapping: Any) -> List[str]:
        """The mapping's labels, as a list."""
        return mapping.labels if isinstance(mapping.labels, list) else [mapping.labels]

    def _label_sources(self) -> Dict[Tuple[str, str, str], Set[str]]:
        """Per Plex instance, library and lowercase label: the instances whose mappings name them."""
        sources: Dict[Tuple[str, str, str], Set[str]] = {}
        # A paused mapping and a turned-off instance count too: neither may take a label off a film another holds
        for mapping in self.config.mappings:
            for plex in mapping.plex_instances:
                for library in plex.library_names:
                    for label in self._labels_of(mapping):
                        sources.setdefault((plex.instance, library, label.lower()), set()).add(mapping.app_instance)
        return sources

    def _tags_that_count(self, arr_items: List[Dict[str, Any]], mapped: Optional[Set[str]]) -> Set[str]:
        """The lowercase tags of the item's copies in the ``mapped`` instances; of every copy when it has none there."""
        counted = [a for a in arr_items if a.get("instance_name") in (mapped or ())] or arr_items
        tags = (tag for a in counted for tag in self._parse_tags(a.get("tags", [])))
        return {tag.lower() for tag in tags if isinstance(tag, str)}

    def _sync_item_or_skip(
        self, plex_client, plex_item, labels_lower, db, plex_mapping_index, sources
    ) -> Optional[Dict[str, Any]]:
        """sync_to_plex for one full-run item; a failed write is logged and returned as failed."""
        try:
            return self.sync_to_plex(
                plex_client=plex_client,
                plex_item=plex_item,
                labels_lower=labels_lower,
                db=db,
                plex_mapping_index=plex_mapping_index,
                sources=sources,
            )
        except Exception as e:
            self.logger.error(f"Label sync failed for '{plex_item.get('title')}': {e}")
            return {"add_remove": {}, "failed": True}

    def sync_to_plex(
        self,
        plex_client: PlexClient,
        plex_item: Dict[str, Any],
        labels_lower: Dict[str, str],
        db: ChubDB,
        sources: Dict[Tuple[str, str, str], Set[str]],
        plex_mapping_index: Optional[Dict[int, List[Dict[str, Any]]]] = None,
        override_dry_run: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Sync labels for a SINGLE Plex item using connector-based mapping.

        Args:
            plex_client: Connected PlexClient instance
            plex_item: Database row dictionary from db.plex
            labels_lower: Mapping of lowercase labels to original-cased labels
            db: ChubDB instance for database operations
            sources: _label_sources(); for a label it does not name, every copy of the item counts
            plex_mapping_index: Pre-built index mapping plex_mapping_id to media rows
            override_dry_run: If set, overrides self.config.dry_run for this call

        Returns:
            Dictionary containing title, year, and add_remove changes if any occurred,
            None if no changes were made
        """
        dry_run = (
            override_dry_run if override_dry_run is not None else self.config.dry_run
        )
        # Only label root items: movies or root show rows (no season context)
        asset_type = plex_item.get("asset_type")
        if (
            asset_type == "show"
            and plex_item.get("season_number") not in (None, "", "None")
        ) or asset_type in ("season", "episode"):
            return None

        plex_labels = self._parse_labels(plex_item.get("labels"))
        new_labels = list(plex_labels)
        plex_label_set = {lbl.lower() for lbl in plex_labels if isinstance(lbl, str)}

        # Get the corresponding ARR media item using plex_mapping_id (connector-based approach)
        plex_item_id = plex_item.get("id")

        # Find ARR media item that points to this plex item
        if plex_mapping_index is None:
            plex_mapping_index = self._rows_by_plex_id(db)
        arr_items = plex_mapping_index.get(plex_item_id, [])

        if not arr_items:
            # No ARR mapping found: remove any of the target labels that exist in Plex
            add_remove: Dict[str, str] = {}
            labels_to_remove: List[str] = []
            for label_lc, label in labels_lower.items():
                if label_lc in plex_label_set:
                    add_remove[label] = "remove"
                    labels_to_remove.append(label)
                    new_labels = [
                        li
                        for li in new_labels
                        if not (isinstance(li, str) and li.lower() == label_lc)
                    ]
                    plex_label_set.discard(label_lc)

            if not add_remove:
                return None

            self.logger.debug(
                f"{'[DRY RUN] ' if dry_run else ''}Sync '{plex_item.get('title')}' "
                f"({plex_item.get('year')}) [NO MAPPING]: {add_remove}"
            )

            plex_client.batch_update_labels(plex_item, [], labels_to_remove, dry_run)

            if not dry_run:
                updated_item = dict(plex_item)
                updated_item["labels"] = new_labels
                db.plex.upsert(updated_item)
                self.logger.debug(
                    f"Updated plex_cache labels for row {plex_item.get('id')}"
                )

            return {
                "title": plex_item.get("title"),
                "year": plex_item.get("year"),
                "add_remove": add_remove,
            }

        place = (plex_item.get("instance_name"), plex_item.get("library_name"))
        add_remove: Dict[str, str] = {}
        labels_to_add: List[str] = []
        labels_to_remove: List[str] = []

        for label_lc, label in labels_lower.items():
            in_arr = label_lc in self._tags_that_count(arr_items, sources.get((*place, label_lc)))
            in_plex = label_lc in plex_label_set

            if in_arr and not in_plex:
                # An album's tags are its artist's: it can lose a label with them, not gain one.
                if asset_type == "album":
                    continue
                add_remove[label] = "add"
                labels_to_add.append(label)
                new_labels.append(label)
                plex_label_set.add(label_lc)
            elif in_plex and not in_arr:
                add_remove[label] = "remove"
                labels_to_remove.append(label)
                new_labels = [
                    li
                    for li in new_labels
                    if not (isinstance(li, str) and li.lower() == label_lc)
                ]
                plex_label_set.discard(label_lc)

        if not add_remove:
            return None

        self.logger.debug(
            f"{'[DRY RUN] ' if dry_run else ''}Sync '{plex_item.get('title')}' "
            f"({plex_item.get('year')}) [MAPPED]: {add_remove}"
        )

        # Apply all label changes in a single Plex search to avoid race conditions
        plex_client.batch_update_labels(
            plex_item, labels_to_add, labels_to_remove, dry_run
        )

        if not dry_run:
            updated_item = dict(plex_item)
            updated_item["labels"] = new_labels
            db.plex.upsert(updated_item)
            self.logger.debug(
                f"Updated plex_cache labels for row {plex_item.get('id')}"
            )

        return {
            "title": plex_item.get("title"),
            "year": plex_item.get("year"),
            "add_remove": add_remove,
        }

    def handle_messages(self, data_dict: List[Dict[str, Any]]) -> None:
        """
        Display label synchronization results in a formatted table.

        Args:
            data_dict: List of sync result dictionaries containing title, year, and add_remove data
        """
        table: List[List[str]] = [["Results"]]
        self.logger.info(create_table(table))

        label_changes: Dict[tuple, List[str]] = defaultdict(list)
        for item in data_dict:
            for label, action in item["add_remove"].items():
                key = (label, action)
                label_changes[key].append(f"{item['title']} ({item['year']})")

        for (label, action), items in label_changes.items():
            verb = "added to" if action == "add" else "removed from"
            self.logger.info(f"\nLabel: {label} has been {verb}:")
            for entry in items:
                self.logger.info(f"  - {entry}")

    def run(self) -> None:
        """
        Main execution method for the Labelarr module.

        Synchronizes labels between ARR applications (Radarr/Sonarr) and Plex libraries
        based on configured mappings. Processes each mapping independently to ensure
        proper label management across different media types and instances.

        Raises:
            KeyboardInterrupt: When user interrupts execution
            Exception: For any other errors during processing
        """
        try:
            with ChubDB(logger=self.logger) as db:
                if self.config.log_level.lower() == "debug":
                    print_settings(self.logger, self.config)

                if self.config.dry_run:
                    table = [["Dry Run"], ["NO CHANGES WILL BE MADE"]]
                    self.logger.info(create_table(table))

                # Build instance map for Connector based on self.config.mappings
                instance_map = self._build_instance_map()

                # Refresh Database for the targeted instances/libraries and update mappings
                with Connector(
                    db=db,
                    logger=self.logger,
                    instance_map=instance_map,
                ) as connector:
                    connector.update_arr_database()
                    # Refresh the Plex snapshot through the shared TTL guard
                    # (general.plex_cache_ttl_seconds) so back-to-back runs reuse
                    # a fresh snapshot instead of re-walking Plex every time. The
                    # guard checks freshness per (instance, library), so any
                    # library this run needs that hasn't been walked within the
                    # window is still refreshed — labelarr's mapping pass below
                    # reads the snapshot directly and has no live per-item
                    # fallback, so a missing library must not be silently skipped.
                    from backend.util.plex_refresh import refresh_plex_cache_if_stale

                    refresh_plex_cache_if_stale(
                        db,
                        self.full_config,
                        self.logger,
                        instance_map.get("plex", {}),
                        # A run Tagarr asked for reads Plex afresh: the tagged item may be newer than the snapshot
                        ttl_seconds=0 if self.origin == AFTER_TAGARR else None,
                    )
                    # Update media-plex mappings using connector approach
                    connector.update_media_plex_mappings()

                output: List[Dict] = []

                plex_mapping_index = self._rows_by_plex_id(db)
                sources = self._label_sources()

                for mapping in self.config.mappings:
                    # Check cancel at every loop level, not only per item.
                    if self.is_cancelled():
                        break
                    if getattr(mapping, "enabled", True) is False:
                        self.logger.debug(
                            f"Skipping disabled labelarr mapping for "
                            f"{mapping.app_instance!r}"
                        )
                        continue
                    app_instance = mapping.app_instance
                    if arr_turned_off(self.full_config.instances, app_instance):
                        self.logger.info(f"{app_instance}: disabled; skipping.")
                        continue
                    labels_lower = {label.lower(): label for label in self._labels_of(mapping)}

                    allowed_types = self._mapping_types(db, app_instance)
                    if not allowed_types:
                        self.logger.warning(
                            f"Skipping '{app_instance}': nothing is cached for it, so "
                            "its labels in Plex stay as they are"
                        )
                        continue

                    # For each Plex instance/library in this mapping, pull items and sync one-by-one
                    for plex_instance in mapping.plex_instances:
                        if self.is_cancelled():
                            break
                        instance_name = plex_instance.instance
                        library_names = plex_instance.library_names

                        plex_conn = self.full_config.instances.plex.get(instance_name)
                        if plex_conn is None:
                            self.logger.warning(
                                f"Plex instance '{instance_name}' referenced by "
                                f"mapping '{app_instance}' is not configured, skipping"
                            )
                            continue
                        if not plex_conn.enabled:
                            self.logger.info(f"{instance_name}: disabled; skipping.")
                            continue
                        plex_client = PlexClient(
                            plex_conn.url, plex_conn.api, self.logger
                        )

                        if not plex_client.is_connected():
                            continue

                        plex_data: List[Dict] = []
                        for library in library_names:
                            raw_rows = (
                                db.plex.get_by_instance_and_library(
                                    instance_name, library
                                )
                                or []
                            )
                            for row in raw_rows:
                                # Only operate on root items: movies or root show rows (season_number empty)
                                asset_type = row.get("asset_type")
                                if asset_type == "show" and row.get(
                                    "season_number"
                                ) not in (None, "", "None"):
                                    continue
                                if asset_type in ("season", "episode"):
                                    continue
                                # Enforce allowed asset types for this mapping (prevents movie mapping touching shows and vice versa)
                                if asset_type and asset_type not in allowed_types:
                                    continue
                                plex_data.append(row)

                        # Deduplicate by plex_id just in case
                        _seen_ids = set()
                        _deduped: List[Dict] = []
                        for row in plex_data:
                            pid = row.get("plex_id")
                            if pid in _seen_ids:
                                continue
                            _seen_ids.add(pid)
                            _deduped.append(row)
                        plex_data = _deduped

                        for plex_item in plex_data:
                            if self.is_cancelled():
                                self.logger.info(
                                    "Cancellation requested, stopping label sync"
                                )
                                break
                            result = self._sync_item_or_skip(
                                plex_client,
                                plex_item,
                                labels_lower,
                                db,
                                plex_mapping_index,
                                sources,
                            )
                            if result:
                                output.append(result)

                if output:
                    self.handle_messages(output)
                    manager = NotificationManager(
                        self.full_config, self.logger, module_name="labelarr"
                    )
                    manager.send_notification(output)
                else:
                    self.logger.info("No labels to sync to Plex")

        except KeyboardInterrupt:
            self.logger.info("Keyboard Interrupt detected. Exiting...")
            return
        except Exception:
            self.logger.error("\n\nAn error occurred:\n", exc_info=True)
            self.logger.error("\n\n")
        finally:
            self.logger.log_outro()

    def labelarr_sync_adhoc(
        self,
        source_instance: str,
        media_cache_id: int,
        tag_actions: Dict[str, List[str]],
        plex_instance: Optional[str] = None,
        plex_mapping_id: Optional[int] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """
        Perform ad-hoc tag sync for a specific media item.
        Similar to poster_renamerr.run_poster_rename_adhoc().

        Args:
            source_instance: ARR instance name
            media_cache_id: Media cache ID
            tag_actions: Dict with 'add' and 'remove' lists of tags
            plex_instance: Target Plex instance
            plex_mapping_id: Optional Plex mapping ID
            dry_run: Whether to perform a dry run

        Returns:
            Dict with sync results
        """
        log = self.logger.get_adapter("LABELARR_ADHOC")
        log.info(f"Starting adhoc tag sync for media {media_cache_id}")

        try:
            with ChubDB(logger=self.logger) as db:
                # Get the specific media item
                media_item = db.media.get_by_id(media_cache_id)
                if not media_item:
                    return {
                        "success": False,
                        "message": f"Media item {media_cache_id} not found",
                        "error_code": "MEDIA_NOT_FOUND",
                    }
                refused = self._refuse_row(media_item, source_instance)
                if refused:
                    return refused

                # Get the corresponding Plex item
                if plex_mapping_id:
                    plex_item = db.plex.get_by_id(plex_mapping_id)
                    if plex_item and not plex_instance:
                        plex_instance = plex_item.get("instance_name")
                else:
                    # Use existing connector mapping logic
                    from backend.util.connector import Connector

                    # Validate plex_instance and create minimal instance map for this operation
                    if not plex_instance or plex_instance in ("undefined", "null", ""):
                        # Get first available plex instance as fallback
                        available_plex = list(self.full_config.instances.plex.keys())
                        if available_plex:
                            plex_instance = available_plex[0]
                        else:
                            return {
                                "success": False,
                                "message": "No Plex instances available for sync",
                                "error_code": "NO_PLEX_INSTANCES",
                            }

                    instance_map = {
                        "arrs": [source_instance],
                        "plex": {plex_instance: []},  # Empty libraries = all libraries
                    }

                    with Connector(
                        db=db, logger=self.logger, instance_map=instance_map
                    ) as connector:
                        # Update mappings if needed
                        connector.update_media_plex_mappings()

                    # Get updated media item with mapping
                    media_item = db.media.get_by_id(media_cache_id)
                    plex_mapping_id = media_item.get("plex_mapping_id")

                    if plex_mapping_id:
                        plex_item = db.plex.get_by_id(plex_mapping_id)
                    else:
                        plex_item = None

                if not plex_item:
                    return {
                        "success": False,
                        "message": f"No matching Plex item found for media {media_item.get('title')}",
                        "error_code": "PLEX_ITEM_NOT_FOUND",
                    }

                # Connect to Plex
                plex_config = self.full_config.instances.plex.get(plex_instance)
                if plex_config is None:
                    return {
                        "success": False,
                        "message": f"Plex instance '{plex_instance}' not found",
                        "error_code": "PLEX_INSTANCE_NOT_FOUND",
                    }
                plex_client = PlexClient(plex_config.url, plex_config.api, self.logger)

                if not plex_client.is_connected():
                    return {
                        "success": False,
                        "message": f"Failed to connect to Plex instance '{plex_instance}'",
                        "error_code": "PLEX_CONNECTION_FAILED",
                    }

                # Compare against the labels Plex has now, before any ARR tag write
                live_labels = plex_client.current_labels(plex_item)
                if live_labels is None:
                    return {
                        "success": False,
                        "message": f"'{plex_item.get('title')}' was not found in Plex",
                        "error_code": "PLEX_ITEM_NOT_FOUND",
                    }
                plex_item = {**plex_item, "labels": live_labels}

                tags_to_add = tag_actions.get("add", [])
                tags_to_remove = tag_actions.get("remove", [])

                # Update the media_cache database with new tags if there are changes
                if tags_to_add or tags_to_remove:
                    log.info(
                        f"Updating media_cache with tags: add={tags_to_add}, remove={tags_to_remove}"
                    )

                    if not dry_run:
                        # The cache and Plex follow only a write the *arr confirmed.
                        reason = self._write_arr_tags(media_item, tags_to_add, tags_to_remove)
                        if reason:
                            log.warning(f"Tags for media {media_cache_id} not changed: {reason}")
                            return {
                                "success": False,
                                "message": f"Tag sync for '{media_item.get('title')}' "
                                f"failed: {reason}",
                                "error_code": "ARR_TAG_WRITE_FAILED",
                            }
                        log.info(f"{source_instance} confirmed the tags for media {media_cache_id}")
                        updated = db.media.change_tags(media_cache_id, tags_to_add, tags_to_remove)
                        log.debug(
                            f"Updated media_cache record {media_cache_id} with new tags: {updated}"
                        )

                # Only the tags named in tag_actions are managed here; any
                # other tag on the item must be left untouched in Plex, the
                # same way run() only syncs the configured mapping.labels.
                managed_tags = list(dict.fromkeys(tags_to_add + tags_to_remove))
                labels_lower = {tag.lower(): tag for tag in managed_tags}
                # A label that no mapping names follows the copy being edited
                sources = self._label_sources()
                place = (plex_item.get("instance_name"), plex_item.get("library_name"))
                for label_lc in labels_lower:
                    sources.setdefault((*place, label_lc), {source_instance})

                # Execute sync using labelarr's existing business logic (connector-based)
                sync_result = self.sync_to_plex(
                    plex_client=plex_client,
                    plex_item=plex_item,
                    labels_lower=labels_lower,
                    db=db,
                    sources=sources,
                    override_dry_run=dry_run,
                )

                # Process result
                if sync_result:
                    log.info(
                        f"Sync completed with changes: {sync_result['add_remove']}"
                    )
                    return {
                        "success": True,
                        "message": "Tag sync completed successfully",
                        "data": {
                            "title": sync_result["title"],
                            "year": sync_result["year"],
                            "changes": sync_result["add_remove"],
                            "media_cache_id": media_cache_id,
                            "plex_mapping_id": plex_item.get("id"),
                            "tag_actions": tag_actions,
                        },
                    }
                else:
                    log.info("No changes needed - tags already in sync")
                    return {
                        "success": True,
                        "message": "No changes needed - tags already in sync",
                        "data": {
                            "title": plex_item.get("title"),
                            "year": plex_item.get("year"),
                            "changes": {},
                            "media_cache_id": media_cache_id,
                            "plex_mapping_id": plex_item.get("id"),
                            "tag_actions": tag_actions,
                        },
                    }

        except Exception as e:
            log.error(f"Labelarr adhoc sync failed: {e}", exc_info=True)
            return {
                "success": False,
                "message": failure_text("Labelarr sync", e),
                "error_code": "LABELARR_SYNC_FAILED",
            }

    @staticmethod
    def _bulk_result(
        total: int, succeeded: int, changed: int, failures: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """The bulk sync's reply, naming each failed item's reason."""
        result = {
            "success": not failures,
            "message": (
                f"Bulk labelarr sync complete: "
                f"{succeeded} succeeded, {len(failures)} failed, "
                f"{changed} items with changes"
            ),
            "data": {
                "total": total,
                "succeeded": succeeded,
                "failed": len(failures),
                "changed": changed,
                "failures": failures,
            },
        }
        if failures:
            result["error_code"] = "LABELARR_ITEMS_FAILED"
            # A failed job keeps only its message, so the reasons go in it (a few; the rest are logged).
            shown = "; ".join(f"media {f['media_cache_id']}: {f['message']}" for f in failures[:3])
            more = f"; {len(failures) - 3} more in the server log" if len(failures) > 3 else ""
            result["message"] = (
                failures[0]["message"] if total == 1 else f"{result['message']}. {shown}{more}"
            )
        return result

    def labelarr_bulk_sync_adhoc(
        self,
        source_instance: str,
        media_cache_ids: List[int],
        tag_actions: Dict[str, List[str]],
        plex_instance: Optional[str] = None,
        dry_run: bool = False,
        notify: bool = True,
    ) -> Dict[str, Any]:
        """Process many media items in one job, optionally send one summary.

        Mirrors `labelarr_sync_adhoc` for a list of media_cache_ids,
        accumulating per-item results into the same output shape that
        `run()` builds (list of {title, year, add_remove}).

        Args:
            notify: When True (default) send one aggregate Discord/
                Notifiarr/Email summary at the end. /labelarr/bulk-sync
                uses the default. /labelarr/sync (single item) sets it
                False — UI toast is the user's feedback for that path
                and a per-click Discord ping would be noise.
        """
        log = self.logger.get_adapter("LABELARR_BULK")
        log.info(f"Bulk-syncing tags for {len(media_cache_ids)} media items")

        # Resolve the target Plex instance once.
        resolved_plex_instance = plex_instance
        if not resolved_plex_instance or resolved_plex_instance in (
            "undefined",
            "null",
            "",
        ):
            available_plex = list(self.full_config.instances.plex.keys())
            resolved_plex_instance = available_plex[0] if available_plex else None

        # Tags and the item list come from media_cache: re-sync the source first
        with ChubDB(logger=self.logger) as db:
            if not resync_media(
                db, self.logger, [source_instance], purpose="the Labelarr sync"
            ):
                return {
                    "success": False,
                    "message": (
                        f"Could not refresh {source_instance}; nothing was synced."
                    ),
                    "error_code": "ARR_REFRESH_FAILED",
                    "data": {
                        "total": len(media_cache_ids),
                        "succeeded": 0,
                        "failed": len(media_cache_ids),
                        "changed": 0,
                    },
                }

        # Build the media->Plex mapping ONCE for the whole batch, then resolve
        # every item's plex_mapping_id up front. Previously each per-item
        # labelarr_sync_adhoc call (no mapping id) opened a fresh ChubDB +
        # Connector + PlexClient and reloaded the full plex/media caches to
        # rebuild the mapping — repeated for every id (the endpoint allows up to
        # 1000). Passing the resolved id makes each call take the cheap lookup
        # branch. On any failure we fall back to the old per-item resolution.
        mapping_ids: Dict[int, Optional[int]] = {}
        if resolved_plex_instance:
            try:
                from backend.util.connector import Connector

                instance_map = {
                    "arrs": [source_instance],
                    "plex": {resolved_plex_instance: []},
                }
                with ChubDB(logger=self.logger) as db:
                    with Connector(
                        db=db, logger=self.logger, instance_map=instance_map
                    ) as connector:
                        connector.update_media_plex_mappings()
                    for mid in media_cache_ids:
                        row = db.media.get_by_id(mid)
                        mapping_ids[mid] = row.get("plex_mapping_id") if row else None
            except Exception as e:
                log.warning(
                    f"Bulk mapping prebuild failed; falling back to per-item "
                    f"resolution: {e}"
                )

        output: List[Dict[str, Any]] = []
        failures: List[Dict[str, Any]] = []
        succeeded = 0

        for media_cache_id in media_cache_ids:
            result = self.labelarr_sync_adhoc(
                source_instance=source_instance,
                media_cache_id=media_cache_id,
                tag_actions=tag_actions,
                plex_instance=resolved_plex_instance,
                plex_mapping_id=mapping_ids.get(media_cache_id),
                dry_run=dry_run,
            )
            if result.get("success"):
                succeeded += 1
                data = result.get("data") or {}
                changes = data.get("changes") or {}
                # Only include items that actually changed; "no changes
                # needed" rows would inflate the summary without info.
                if changes:
                    output.append(
                        {
                            "title": data.get("title"),
                            "year": data.get("year"),
                            "add_remove": changes,
                        }
                    )
            else:
                failures.append(
                    {"media_cache_id": media_cache_id, "message": result.get("message")}
                )
                log.warning(f"Labelarr sync of media {media_cache_id}: {result.get('message')}")

        if output and notify:
            try:
                self.handle_messages(output)
                manager = NotificationManager(
                    self.full_config, self.logger, module_name="labelarr"
                )
                failed = [{"add_remove": {}, "failed": True}] * len(failures)
                manager.send_notification(output + failed)
            except Exception as e:
                log.debug(f"labelarr bulk notification failed: {e}")

        return self._bulk_result(len(media_cache_ids), succeeded, len(output), failures)
