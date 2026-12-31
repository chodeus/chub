"""Asset Renamerr's direct apply: upload art straight to the Plex items that hold it."""

import time
from functools import partial
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.instance_names import PLEX_TURNED_OFF
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex, distinct_copies, with_live_copies
from backend.util.plex_identity import (
    after_skip,
    items_json,
    library_items,
    moved,
    parse_items,
    rematch_note,
)
from backend.util.public_error import failure_text
from backend.util.upload_posters import (
    PlexConnectionError,
    no_server_text,
    only_on_servers_off,
    upload_enabled_instances,
    upload_servers_off,
)

# How long a Plex server that did not answer is left alone before the next try.
PLEX_RETRY_SECONDS = 60

# image_type -> PlexClient method for the direct-upload path. Banner has no
# entry: plexapi exposes no uploadBanner.
IMAGE_TYPE_TO_PLEX_METHOD = {
    "logo": "upload_logo",
    "squareart": "upload_square_art",
    "background": "upload_art",
}
SEARCH_FAILED = "could not search"
UPLOAD_FAILED = "the upload failed for"
NOT_FOUND = "not found in"


def absent_from_plex(why: str) -> bool:
    """Whether art did not land only because Plex lacks its title."""
    return why.startswith(NOT_FOUND)


class DirectApply:
    """AssetRenamerr's Plex upload path; uses its config, full_config, logger, _plex_clients, _media_year and _recorded_libraries."""

    # A webhook's run: what Plex answered for each (server, row), looked up now; None in a full run, which trusts its Plex cache.
    _live_answers: Optional[Dict[Tuple[str, Any], List[dict]]] = None

    def _enabled_plex_instances(self) -> List[Tuple[str, List[str]]]:
        """(instance_name, library_names) of each Plex server uploaded to, as poster_renamerr reads them."""
        plex = self.full_config.instances.plex
        return list(upload_enabled_instances(self.config.plex_scope, plex).items())

    def _servers_off(self) -> List[str]:
        """The Plex servers art would go to if they weren't turned off."""
        return upload_servers_off(
            self.config.plex_scope, self.full_config.instances.plex
        )

    def _only_on_servers_off(
        self, db: ChubDB, media: dict, is_collection: bool
    ) -> bool:
        """See only_on_servers_off."""
        return only_on_servers_off(
            media,
            is_collection,
            self.config.plex_scope,
            self.full_config.instances.plex,
            partial(self._get_plex_index, db),
        )

    def _with_a_server_on(self, db: ChubDB, all_media: List[dict]) -> List[dict]:
        """``all_media`` less the items only on Plex servers turned off; logs what that leaves out."""
        for name in self._servers_off():
            self.logger.info(f"{name}: disabled; skipping.")
        kept = [
            media
            for media in all_media
            if not self._only_on_servers_off(
                db, media, media.get("asset_type") == "collection"
            )
        ]
        if len(kept) < len(all_media):
            self.logger.info(
                f"Did not apply art to {len(all_media) - len(kept)} item(s): their "
                "Plex server is turned off in Settings → Instances"
            )
        return kept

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
        return distinct_copies(index.resolve_row(media)[0])

    def _resolve_apply_targets(
        self, db: ChubDB, media: dict, is_collection: bool
    ) -> List[Tuple[str, List[dict]]]:
        """(instance, [{library_name, title, year, plex_id}]) to upload to: a collection's own, else index hits by ratingKey, else a live search (always one for a run of a few rows); uploads and records both read it."""
        media_title = media.get("title")
        media_year = self._media_year(media)
        if is_collection:
            if self._only_on_servers_off(db, media, is_collection):
                return []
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
                            "unread": False,
                        }
                    ],
                )
            ]

        out: List[Tuple[str, List[dict]]] = []
        for instance_name, opted_libs in self._enabled_plex_instances():
            resolved = self._index_resolved_targets(db, instance_name, media)
            opted = {lib for lib in opted_libs if lib}
            if resolved:
                resolved = [e for e in resolved if not opted or e.get("library_name") in opted]
                if self._live_answers is not None:
                    live = self._live_entries(instance_name, opted_libs, media, resolved)
                    resolved = with_live_copies(resolved, [e for e in live if not e.get("unread")])
            else:
                # No snapshot, or the snapshot predates this item.
                resolved = self._live_entries(instance_name, opted_libs, media)
            # Plex's ratingKey and title/year: the *arr's can differ (Radarr 'Aliens vs Predator: Requiem', Plex 'AVPR: ...').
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
                    "unread": e.get("unread", False),
                }
                for e in resolved
            ]
            if targets:
                out.append((instance_name, targets))
        return out

    def _live_entries(
        self, instance_name: str, libraries: List[str], media: dict, known: Sequence[dict] = ()
    ) -> List[dict]:
        """See _search_plex; a webhook's run asks once per row, so its images don't each wait out a slow library."""
        if self._live_answers is None:
            return self._search_plex(instance_name, libraries, media, known)
        key = (instance_name, media.get("id"))
        if key not in self._live_answers:
            self._live_answers[key] = self._search_plex(instance_name, libraries, media, known)
        return self._live_answers[key]

    def _search_plex(
        self, instance_name: str, libraries: List[str], media: dict, known: Sequence[dict]
    ) -> List[dict]:
        """``media``'s entries in Plex now, and an ``unread`` one per failed library."""
        client = self._plex_client_for(instance_name)
        # No library named means every one, as for an index hit.
        named = list(filter(None, libraries)) or self._every_library(client)
        if not named:
            return [{"library_name": "all libraries", "unread": True}]
        detail = self.full_config.instances.plex.get(instance_name)
        wanted = [lib for lib in named if Connector.library_opted_in(detail, lib)]
        if not client:
            entries, unread = [], wanted
        else:
            kinds = (None, self._PLEX_SECTION_TYPE.get(media.get("asset_type")))
            entries, unread = client.find_live(
                [lib for lib in wanted if client.section_type(lib) in kinds], media, known
            )
        return entries + [{"library_name": lib, "unread": True} for lib in unread]

    def _backgrounds_shown(self, artists: List[dict]) -> Optional[Dict[int, bool]]:
        """By row id, whether all of an artist's Plex copies show a background; without those Plex lacks, None when not each server said."""
        servers = self._enabled_plex_instances() if artists else []
        if not servers:
            return None
        shown: Dict[int, bool] = {}
        has_music = False
        for name, libraries in servers:
            try:
                listed = self._listed_artists(name, libraries)
            except Exception as exc:
                self.logger.warning(
                    f"Plex server '{name}' did not list its artists, so this run does not check "
                    f"which of them lack a background: {exc}"
                )
                return None
            has_music = has_music or bool(listed)
            index = PlexMediaIndex(listed)
            for artist in artists:
                for copy in index.resolve_row(artist)[0]:
                    shown[artist["id"]] = shown.get(artist["id"], True) and bool(copy["art"])
        if not has_music:
            self.logger.warning(
                "No Plex library Asset Renamerr uploads to holds an artist. For artist backgrounds, "
                "pick your music library under Plex Libraries in its settings."
            )
        return shown

    def _listed_artists(self, instance_name: str, libraries: List[str]) -> List[dict]:
        """The artists Plex has now in ``libraries``, or in all when none is named."""
        client = self._plex_client_for(instance_name)
        if not client:
            raise PlexConnectionError("it did not answer")
        detail = self.full_config.instances.plex.get(instance_name)
        named = set(filter(None, libraries))
        return [
            row
            for section in client.collection_sections()
            if section.type == "artist"
            and (not named or section.title in named)
            and Connector.library_opted_in(detail, section.title)
            for row in client.music_rows(section, "artist")
        ]

    @staticmethod
    def _every_library(client: Optional[PlexClient]) -> List[str]:
        """The server's libraries; [] when Plex can't list them."""
        try:
            return client.get_libraries() if client else []
        except Exception:  # get_libraries logged it
            return []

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

    def servers_down(self) -> List[str]:
        """Each Plex server that did not answer, in the words the poster upload uses."""
        return [failure_text(f"Instance {name}", PlexConnectionError()) for name in self._plex_down]

    def notification(self, output: Dict[str, List[dict]]) -> Dict[str, Any]:
        """``output`` as its notification shows it: with the Plex servers that did not answer, or why there is none."""
        told: Dict[str, Any] = {**output, "server_errors": self.servers_down()}
        if self.config.apply_method == "plex" and not self._enabled_plex_instances():
            told["skipped"] = no_server_text(self.config.plex_scope)
        return told

    def _plex_client_for(self, instance_name: str) -> Optional[PlexClient]:
        """Build (and cache) a connected PlexClient for an instance, or None."""
        if instance_name in self._plex_clients:
            return self._plex_clients[instance_name]
        # A server that drops packets costs 30 s a try, and one image asks several times.
        failed_at = self._plex_down.get(instance_name)
        if failed_at is not None and time.monotonic() - failed_at < PLEX_RETRY_SECONDS:
            return None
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
                # Kept for a minute only: a blip must not cost the rest of the run.
                self._plex_down[instance_name] = time.monotonic()
                return None
        self._plex_down.pop(instance_name, None)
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
    ) -> Tuple[bool, str, List[str], str]:
        """_apply_direct minus the libraries this same source already reached: the union on record, and why nothing new landed, or ""."""
        targets = self._direct_targets(db, media, is_collection)
        recorded = (
            self._recorded_libraries(prev, "plex", source, file, url, src_mtime) or set()
        )
        gone = self._rematched(prev, targets) & recorded
        if gone:
            self.logger.info(
                rematch_note(media, gone, image_type, self.config.dry_run)
            )
        # Only libraries still targeted, or on a server turned off, count: one dropped from plex_scope must not linger
        off = tuple(f"{name}/" for name in self._servers_off())
        done = {k for k in recorded if k in targets or k.startswith(off)} - gone
        applied, detail, new = self._apply_direct(
            db, media, image_type, file, url, is_collection, skip_libs=done
        )
        why = "" if applied else detail
        if not done:
            return applied, detail, new, why
        libs = sorted(done | set(new))
        # The libraries reached before still hold it, so the asset stays applied
        return True, ", ".join(libs), libs, why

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

        # Index-first (guid-matched, only libraries that actually hold the item);
        # live type-filtered fallback when the snapshot is missing or lacks the item.
        targets = self._resolve_apply_targets(db, media, is_collection)
        if not targets and self._only_on_servers_off(db, media, is_collection):
            return False, PLEX_TURNED_OFF, []

        # Every matching library, not just the first: a 1080p and a 4K copy both get it.
        applied_to: List[str] = []
        missed: Dict[str, List[str]] = {}  # why -> the libraries it did not land in
        for instance_name, lib_targets in targets:
            client = self._plex_client_for(instance_name)
            for tgt in lib_targets:
                key = f"{instance_name}/{tgt.get('library_name')}"
                if not tgt.get("library_name") or key in (skip_libs or ()):
                    continue
                why = self._send(
                    client,
                    method_name,
                    tgt,
                    filepath=file,
                    url=url,
                    is_collection=is_collection,
                    season_number=media.get("season_number"),
                    dry_run=self.config.dry_run,
                    row=media,
                )
                if why:
                    missed.setdefault(why, []).append(key)
                else:
                    applied_to.append(key)
        if applied_to:
            landed = list(dict.fromkeys(applied_to))
            # A library where a copy refused it stays off the record, so the next run tries it again.
            owed = {key for keys in missed.values() for key in keys}
            return True, ", ".join(landed), [k for k in landed if k not in owed]
        # Failures first: absent_from_plex reads the start, as a library's name can hold any text.
        reasons = [
            f"{why} {', '.join(dict.fromkeys(missed[why]))}" for why in sorted(missed, key=NOT_FOUND.__eq__)
        ]
        return False, "; ".join(reasons) or f"{NOT_FOUND} any configured Plex library", []

    @staticmethod
    def _send(
        client: Optional[PlexClient], method_name: str, target: dict, **art: Any
    ) -> str:
        """Upload to one target; why it did not land there, or "" once it has."""
        if not client:
            return "could not connect to Plex for"
        if target["unread"]:
            return SEARCH_FAILED
        sent = getattr(client, method_name)(
            target["library_name"],
            target["title"],
            year=target["year"],
            plex_id=target["plex_id"],
            **art,
        )
        if sent:
            return ""
        return UPLOAD_FAILED if sent is False else NOT_FOUND
