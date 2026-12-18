"""Asset Renamerr's direct apply: upload art straight to the Plex items that hold it."""

from typing import Any, Dict, List, Optional, Set, Tuple

from backend.util.database import ChubDB
from backend.util.plex import PlexClient
from backend.util.plex_identity import (
    after_skip,
    items_json,
    library_items,
    moved,
    parse_items,
    rematch_note,
)

# image_type -> PlexClient method for the direct-upload path. Banner has no
# entry: plexapi exposes no uploadBanner.
IMAGE_TYPE_TO_PLEX_METHOD = {
    "logo": "upload_logo",
    "squareart": "upload_square_art",
    "background": "upload_art",
}


class DirectApply:
    """AssetRenamerr's Plex upload path; uses its config, full_config, logger, _plex_clients, _media_year and _recorded_libraries."""

    def _enabled_plex_instances(self) -> List[Tuple[str, List[str]]]:
        """(instance_name, library_names) of each plex_scope entry with add_posters set, as poster_renamerr reads them."""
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
        """This run's PlexMediaIndex of the instance's plex_media_cache rows; None without rows (callers search live)."""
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
        """The Plex cache entries this instance's index matches to ``media`` (ids first, then title), one per library and ratingKey; [] = not in the snapshot, None = no snapshot (the caller searches live either way)."""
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
        # Every copy, once each (mirrors PosterUploader's (library, plex_id) dedupe).
        seen: Set[Tuple[str, Any]] = set()
        out: List[dict] = []
        for e in entries:
            key = (e.get("library_name"), e.get("plex_id"))
            if key[0] and key not in seen:
                seen.add(key)
                out.append(e)
        return out

    def _resolve_apply_targets(
        self, db: ChubDB, media: dict, is_collection: bool
    ) -> List[Tuple[str, List[dict]]]:
        """(instance, [{library_name, title, year, plex_id}]) to upload to: a collection's own, else index hits by ratingKey, else a live search; uploads and records both read it."""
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
                            "plex_id": media.get("plex_id"),
                            "plex_guid": media.get("plex_guid"),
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
                # Plex's ratingKey and title/year: the *arr's can differ (Radarr 'Aliens vs Predator: Requiem', Plex 'AVPR: ...').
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

    def _direct_targets(
        self, db: ChubDB, media: dict, is_collection: bool
    ) -> Dict[str, Optional[str]]:
        """Each "instance/library" a direct apply targets -> its indexed Plex items (see library_items)."""
        keys: Dict[str, Optional[str]] = {}
        for instance_name, targets in self._resolve_apply_targets(
            db, media, is_collection
        ):
            keys.update(library_items(targets, instance_name))
        return keys

    @staticmethod
    def _rematched(
        prev: Optional[dict], targets: Dict[str, Optional[str]]
    ) -> Set[str]:
        """Libraries whose Plex item was re-matched or re-added since the record."""
        return moved(parse_items((prev or {}).get("applied_items")), targets)

    def _applied_items_json(
        self,
        db: ChubDB,
        media: dict,
        is_collection: bool,
        applied_libs,
        prev: Optional[dict] = None,
    ) -> Optional[str]:
        """applied_items for an upsert, over the libraries the asset reached (see items_json)."""
        if not applied_libs:
            return None
        targets = self._direct_targets(db, media, is_collection)
        return items_json(
            targets, applied_libs, parse_items((prev or {}).get("applied_items"))
        )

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
        noted = after_skip(targets, parse_items(prev.get("applied_items")))
        if noted is not None:
            db.media_asset_matches.set_applied_items(*key, noted)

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
            self.logger.info(
                rematch_note(media, gone, image_type, self.config.dry_run)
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

        # Every matching library, not just the first: a 1080p and a 4K copy both get it.
        applied_to: List[str] = []
        refused: Set[str] = set()
        for instance_name, lib_targets in targets:
            client = self._plex_client_for(instance_name)
            if not client:
                continue
            for tgt in lib_targets:
                lib = tgt.get("library_name")
                key = f"{instance_name}/{lib}"
                if not lib or key in (skip_libs or ()):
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
                    applied_to.append(key)
                else:
                    refused.add(key)
        if applied_to:
            landed = list(dict.fromkeys(applied_to))
            # A library where a copy refused it stays off the record, so the next run tries it again.
            return True, ", ".join(landed), [k for k in landed if k not in refused]
        return False, "not found in any configured Plex library", []
