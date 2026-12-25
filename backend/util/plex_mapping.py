"""Connector's media-to-Plex mapping: which cached Plex row each cached media row is."""

from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from backend.util.instance_connections import ConnectorError
from backend.util.plex_identity import (
    GUID_COLUMNS,
    clean_id,
    folder_marker,
    holds_folder,
    ids_agree,
    row_ids,
)


class PlexMapping:
    """Connector's matching half; uses its db and logger."""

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
        folder = folder_marker(media_item, with_root=False)
        same = self._same_item(self._media_identity(media_item), entry)
        return same is not False or holds_folder(entry["item"], folder)

    def _media_identity(self, media_item: Dict[str, Any]) -> Dict[str, Any]:
        """A media row's ids by Plex guid kind, and the artist of an album row."""
        from backend.util.normalization import stored_title_key

        return {
            "ids": row_ids(media_item),
            "artist": stored_title_key(media_item.get("parent_title")),
            "artist_id": clean_id(media_item.get("parent_musicbrainz_id")),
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
        agree = ids_agree(media["ids"], entry["ids"])
        if agree:
            return True
        if not PlexMapping._same_artist(media, entry):
            return False
        # An album's mbids always differ: Plex has the release's, Lidarr the group's.
        if entry["item"].get("asset_type") == "album":
            return None
        return agree

    def _artist_ids(self, artists: List[Dict[str, Any]]) -> Dict[tuple, Set[str]]:
        """The MusicBrainz ids of the Plex artists by (instance, library, name)."""
        ids: Dict[tuple, Set[str]] = {}
        for row in artists:
            guids = self._parse_plex_guids(row.get("guids", ""))
            mbid = clean_id(guids.get("mbid"))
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
                "ids": {k: clean_id(guids.get(k)) for k in GUID_COLUMNS},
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
        marker = folder_marker(media_item)
        chosen = next(
            (
                row
                for folder in (marker, folder_marker(media_item, with_root=False))
                for row in ranked + others
                if holds_folder(row, folder)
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
