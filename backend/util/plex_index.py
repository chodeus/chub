"""Shared in-memory index over CHUB's ``plex_media_cache`` rows.

Both the poster uploader and the asset-renamerr "plex" apply path need to map a
matched media/collection row to the Plex library entries that should receive
artwork. Resolving that with a live ``section.search(title, year)`` per item —
per art type, per library — is slow and noisy (it re-searches the same item for
logo, background, square art, and every season, and searches wrong-type
libraries that can never hold it).

``PlexMediaIndex`` builds the lookup ONCE from the already-synced
``plex_media_cache`` snapshot, keyed guid-first (tmdb/imdb/tvdb) with a
normalized-title fallback, split by media type so a movie is never looked up
against a show library. Each key maps to a *list* of entries because the same
title can live in more than one enabled library on a single server (e.g. a
"Movies" and a separate "Movies 4K" library) — every copy must receive the art.

This module is the single source of truth for that keying; callers that need
fresher data than the cache provides layer a lazy live fallback on top (see
asset_renamerr) — the index is the fast path, not the only path.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, TypeVar

from backend.util.helper import YEAR_MATCH_TOLERANCE
from backend.util.normalization import stored_title_key
from backend.util.plex_identity import (
    GUID_COLUMNS,
    clean_id,
    folder_marker,
    holds_folder,
    ids_agree,
    row_ids,
)

# Priority order of match keys per media type (highest-confidence first). Guids
# beat titles; tvdb leads for shows (Sonarr's native id), tmdb for movies.
MOVIE_PRIORITY_KEYS = ["tmdb", "imdb", "title"]
SHOW_PRIORITY_KEYS = ["tvdb", "tmdb", "imdb", "title"]
SEASON_PRIORITY_KEYS = ["tvdb", "tmdb", "imdb", "title"]
# No title: the *arr title is what the live search already tries, and it can differ from Plex's.
SHOW_GUID_KEYS = ["tvdb", "tmdb", "imdb"]
COLLECTION_PRIORITY_KEYS = ["title"]
# Music: MusicBrainz id is the cross-source anchor; fall back to a normalized
# title (parent-scoped for albums, see _search_values / resolve).
ARTIST_PRIORITY_KEYS = ["mbid", "title"]
ALBUM_PRIORITY_KEYS = ["mbid", "title"]
_VIDEO_SECTIONS = ("movie", "show")


def collection_sections(library_type: Optional[str]) -> Tuple[str, ...]:
    """Section types sharing a collection's poster: movie + show, or its own type."""
    if not library_type or library_type in _VIDEO_SECTIONS:
        return _VIDEO_SECTIONS
    return (library_type,)


def collections_of_kind(
    collections: Dict[Tuple[str, ...], Dict[str, List[Dict]]], row: Dict
) -> Dict[str, List[Dict]]:
    """The collection title index of ``row``'s kind of library."""
    return collections.get(collection_sections(row.get("library_type")), {})


_ROW_KINDS = ("movie", "collection", "artist", "album")


def media_kind(row: Dict) -> Optional[str]:
    """The index ``row`` resolves in: a show row with a season number is a season."""
    asset_type = row.get("asset_type")
    if asset_type == "show":
        return "show" if row.get("season_number") is None else "season"
    return asset_type if asset_type in _ROW_KINDS else None


def distinct_copies(entries: Iterable[Dict]) -> List[Dict]:
    """Each Plex copy once: by library and ratingKey, by library if title-searched."""
    seen: Set[Tuple[str, Optional[str]]] = set()
    copies: List[Dict] = []
    for entry in entries:
        library = entry.get("library_name")
        key = (library, entry.get("plex_id") or None)
        if library and key not in seen:
            seen.add(key)
            copies.append(entry)
    return copies


def with_live_copies(indexed: List[Dict], live: List[Dict]) -> List[Dict]:
    """``indexed``, but what Plex has now for each library ``live`` found the item in: a snapshot lacks a copy added since."""
    found = {entry.get("library_name") for entry in live}
    known = {(entry.get("library_name"), entry.get("plex_id")): entry for entry in indexed}
    # A live row lacks what only the snapshot reads, such as the labels.
    return [entry for entry in indexed if entry.get("library_name") not in found] + [
        {**known.get((entry.get("library_name"), entry.get("plex_id")), {}), **entry}
        for entry in live
    ]


T = TypeVar("T")


def pick_collection(
    alike: List[T], title: str, title_of: Callable[[T], Any]
) -> List[T]:
    """``alike`` (one library's): those titled exactly ``title``, else a lone one."""
    exact = [c for c in alike if title_of(c) == title]
    # Several alike-titled, none exact: no way to tell which one is meant.
    return exact or (alike if len(alike) == 1 else [])


def _coerce_year(value: Any) -> Optional[int]:
    """Best-effort int year from a cache/asset field that may be int, the TEXT
    "2007", or an empty/None/"None" placeholder. Returns None when absent or
    unparseable so callers can treat "no year" as "can't disambiguate"."""
    if value in (None, "", "None", "null"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_guids(value: Any) -> Dict[str, Any]:
    """A plex_media_cache row's ``guids`` may be a dict or a JSON string."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}
    return {}


def _title_key(entry: Dict, title: str, stored: str) -> Optional[str]:
    return stored_title_key(entry.get(title)) or entry.get(stored)


def _another_item(asset: Dict, entry: Dict) -> bool:
    """Whether a title hit has other ids than ``asset`` and is not in its folder."""
    # An album's mbids always differ: Plex has the release's, Lidarr the group's.
    if entry.get("asset_type") == "album":
        return False
    guids = _coerce_guids(entry.get("guids"))
    theirs = {kind: clean_id(guids.get(kind)) for kind in GUID_COLUMNS}
    if ids_agree(row_ids(asset), theirs) is not False:
        return False
    return not holds_folder(entry, folder_marker(asset, with_root=False))


# The ids that find a film or a series without its title, from the key lists above.
_ID_KEYS = {
    "movie": tuple(key for key in MOVIE_PRIORITY_KEYS if key != "title"),
    "show": tuple(SHOW_GUID_KEYS),
    "tvshow": tuple(SHOW_GUID_KEYS),
}
_ID_NAMES = {"tmdb": "TMDB", "imdb": "IMDb", "tvdb": "TVDB"}
IDLESS_NAMED = 15


def _title_only(row: Dict) -> bool:
    keys = _ID_KEYS.get(row.get("asset_type"))
    if not keys:
        return False
    guids = _coerce_guids(row.get("guids"))
    return not any(guids.get(key) for key in keys)


def _item_key(row: Dict) -> Any:
    return row.get("series_plex_id") or row.get("plex_id")


def _label(row: Dict) -> str:
    year = row.get("year")
    return f"{row.get('title')} ({year})" if year else str(row.get("title"))


def warn_title_only(rows: List[Dict], where: str, logger: Any) -> None:
    """Warn about the films and series in ``rows`` that no id reaches, naming a few."""
    found = [row for row in rows if _title_only(row)]
    if not found or not logger:
        return
    ids = "/".join(_ID_NAMES[key] for key in _ID_KEYS[found[0]["asset_type"]])
    names = list({_item_key(row): _label(row) for row in found}.values())
    more = len(names) - IDLESS_NAMED
    logger.warning(
        f"{where}: {len(names)} item(s) have no {ids} id, so posters reach them "
        f"by title only: {'; '.join(names[:IDLESS_NAMED])}"
        + (f" and {more} more (debug log lists them all)" if more > 0 else "")
    )
    if more > 0:
        logger.debug(f"{where}: every item with no id: {'; '.join(names)}")


class PlexMediaIndex:
    """Type-separated, guid-first index over plex_media_cache rows.

    Build once per instance snapshot, then call :meth:`resolve` per media row.
    """

    def __init__(self, media_cache: List[Dict]) -> None:
        self.movies: Dict[str, List[Dict]] = {}
        self.shows: Dict[str, List[Dict]] = {}
        self.seasons: Dict[str, List[Dict]] = {}
        self.collections: Dict[Tuple[str, ...], Dict[str, List[Dict]]] = {}
        self.artists: Dict[str, List[Dict]] = {}
        self.albums: Dict[str, List[Dict]] = {}
        self._build(media_cache or [])

    # ----- build ----------------------------------------------------------

    @staticmethod
    def _add(index: Dict[str, List[Dict]], key: str, entry: Dict) -> None:
        index.setdefault(key, []).append(entry)

    def _build(self, media_cache: List[Dict]) -> None:
        for entry in media_cache:
            try:
                typ = entry.get("asset_type")
                # In ASCII, as *arr rows are stored: Plex keeps a name's own script.
                norm_title = _title_key(entry, "title", "normalized_title")
                guids = _coerce_guids(entry.get("guids", {}))

                if typ == "movie":
                    if norm_title:
                        self._add(self.movies, f"title:{norm_title}", entry)
                    if guids.get("tmdb"):
                        self._add(self.movies, f"tmdb:{guids['tmdb']}", entry)
                    if guids.get("imdb"):
                        self._add(self.movies, f"imdb:{guids['imdb']}", entry)

                elif typ in ("show", "tvshow"):
                    season_num = entry.get("season_number")
                    if season_num in (None, "null"):
                        # Series main entry.
                        if norm_title:
                            self._add(self.shows, f"title:{norm_title}", entry)
                        for gt in ("tmdb", "imdb", "tvdb"):
                            if guids.get(gt):
                                self._add(self.shows, f"{gt}:{guids[gt]}", entry)
                    else:
                        # Season entry — every key carries a ":S{n}" suffix.
                        if norm_title:
                            self._add(
                                self.seasons,
                                f"title:{norm_title}:S{season_num}",
                                entry,
                            )
                        for gt in ("tmdb", "imdb", "tvdb"):
                            if guids.get(gt):
                                self._add(
                                    self.seasons,
                                    f"{gt}:{guids[gt]}:S{season_num}",
                                    entry,
                                )

                elif typ == "collection":
                    if norm_title:
                        kind = collection_sections(entry.get("library_type"))
                        self._add(
                            self.collections.setdefault(kind, {}),
                            f"title:{norm_title}",
                            entry,
                        )

                elif typ == "artist":
                    # MBID keys are lower-cased on both build and lookup sides
                    # (Plex guids can be mixed-case; media_cache/extract_mbid are
                    # lower) so an MBID match never silently falls back to title.
                    if guids.get("mbid"):
                        self._add(
                            self.artists, f"mbid:{str(guids['mbid']).lower()}", entry
                        )
                    if norm_title:
                        self._add(self.artists, f"title:{norm_title}", entry)

                elif typ == "album":
                    if guids.get("mbid"):
                        self._add(
                            self.albums, f"mbid:{str(guids['mbid']).lower()}", entry
                        )
                    # Scope the album title under its artist so identically
                    # named albums ("Greatest Hits") across artists don't
                    # collide. Fall back to the bare album title only when the
                    # parent is unknown.
                    parent_norm = _title_key(
                        entry, "parent_title", "parent_normalized_title"
                    )
                    if norm_title and parent_norm:
                        self._add(
                            self.albums,
                            f"title:{parent_norm}::{norm_title}",
                            entry,
                        )
                    elif norm_title:
                        self._add(self.albums, f"title:{norm_title}", entry)
            except Exception:
                # A single malformed row must not abort the whole index build.
                continue

    # ----- lookup ---------------------------------------------------------

    @staticmethod
    def _disambiguate_by_year(
        entries: List[Dict], asset_year: Optional[int]
    ) -> List[Dict]:
        """Drop same-title collisions of the clearly-wrong year.

        A title-only match can return more than one item that shares a
        normalized title but is a different release (e.g. "3:10 to Yuma" 1957
        vs 2007). Without the year we'd hand back every copy and the caller
        could upload the wrong-year poster — or, when only the wrong-year item
        is in Plex, upload to it because Plex hasn't scanned ours yet.

        A candidate is dropped ONLY when both it and the asset carry a year and
        they differ by more than ``YEAR_MATCH_TOLERANCE`` (Plex's year can lag
        *arr/TMDB by a year — production vs release — so the same ±1 tolerance
        the live search uses applies here). Candidates with no year are kept, so
        a metadata gap can never cause a false skip. When nothing is dropped the
        original list is returned unchanged; when a wrong-year copy IS dropped
        the (possibly empty) survivors are returned — an empty result means the
        caller should treat it as a miss rather than match the wrong year.
        """
        target = _coerce_year(asset_year)
        if target is None:
            return entries
        kept: List[Dict] = []
        dropped_wrong_year = False
        for e in entries:
            ey = _coerce_year(e.get("year"))
            if ey is None or abs(ey - target) <= YEAR_MATCH_TOLERANCE:
                kept.append(e)
            else:
                dropped_wrong_year = True
        return kept if dropped_wrong_year else entries

    @staticmethod
    def _same_collection(entries: List[Dict], title: Optional[str]) -> List[Dict]:
        """``pick_collection`` in each library the title hit reaches."""
        held: Dict[Any, List[Dict]] = {}
        for entry in entries:
            held.setdefault(entry.get("library_name"), []).append(entry)
        kept: List[Dict] = []
        for copies in held.values():
            kept += pick_collection(copies, title, lambda e: e.get("title"))
        return kept

    @staticmethod
    def _title_targets(entries: List[Dict], values: Dict[str, Any]) -> List[Dict]:
        """A title hit's targets; a collection skips the id and year checks."""
        if any(e.get("asset_type") == "collection" for e in entries):
            return PlexMediaIndex._same_collection(entries, values.get("exact_title"))
        entries = [e for e in entries if not _another_item(values["asset"], e)]
        return PlexMediaIndex._disambiguate_by_year(entries, values.get("year"))

    @staticmethod
    def _match(
        index: Dict[str, List[Dict]], priority_keys: List[str], values: Dict[str, Any]
    ) -> Tuple[List[Dict], Optional[str]]:
        """(copies, key) for the first key with a target, or ([], None)."""
        for key in priority_keys:
            value = values.get(key)
            if value and f"{key}:{value}" in index:
                entries = index[f"{key}:{value}"]
                if key == "title":
                    entries = PlexMediaIndex._title_targets(entries, values)
                    if not entries:
                        return [], None
                return entries, key.upper()
        return [], None

    @staticmethod
    def _search_values(
        asset: Dict, *, season_number: Optional[int] = None,
        title_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build the guid/title lookup values from a media/asset row. Season
        rows suffix EVERY key with ":S{n}" so guid keys match the season index
        (a bare guid would collide across a show's seasons)."""
        title = asset.get("title", "")
        values: Dict[str, Any] = {
            "tmdb": str(asset.get("tmdb_id")) if asset.get("tmdb_id") else None,
            "imdb": asset.get("imdb_id"),
            "tvdb": str(asset.get("tvdb_id")) if asset.get("tvdb_id") else None,
            "mbid": (str(asset.get("musicbrainz_id")).lower()
                     if asset.get("musicbrainz_id") else None),
            "title": title_override or (stored_title_key(title) if title else None),
            # Two collections whose titles normalize alike (see _same_collection).
            "exact_title": title,
            "asset": asset,
            # Carried for title-match year-disambiguation (see _match). Inert for
            # guid hits; None when the row has no year, which keeps current
            # behavior.
            "year": _coerce_year(asset.get("year")),
        }
        if season_number is not None:
            for k in ("tmdb", "imdb", "tvdb"):
                if values.get(k):
                    values[k] = f"{values[k]}:S{season_number}"
            # Season keys need the :S{n} suffix; an explicit override already
            # arrives pre-suffixed from the caller.
            if not title_override and values.get("title"):
                values["title"] = f"{values['title']}:S{season_number}"
        return values

    def resolve(
        self,
        asset: Dict,
        *,
        media_type: Optional[str],
        season_number: Optional[int] = None,
        title_override: Optional[str] = None,
    ) -> Tuple[List[Dict], Optional[str]]:
        """Each copy of ``asset`` in the ``media_type`` index; ([], None) on a miss."""
        values = self._search_values(
            asset, season_number=season_number, title_override=title_override
        )
        if media_type == "movie":
            return self._match(self.movies, MOVIE_PRIORITY_KEYS, values)
        if media_type == "season":
            entries, key = self._match(self.seasons, SEASON_PRIORITY_KEYS, values)
            return (entries, key) if entries else self.show_for_season(self.shows, asset)
        if media_type in ("show", "tvshow"):
            return self._match(self.shows, SHOW_PRIORITY_KEYS, values)
        if media_type == "collection":
            index = collections_of_kind(self.collections, asset)
            return self._match(index, COLLECTION_PRIORITY_KEYS, values)
        if media_type == "artist":
            return self._match(self.artists, ARTIST_PRIORITY_KEYS, values)
        if media_type == "album":
            # Album titles are matched parent-scoped ("{artist}::{album}") to
            # avoid cross-artist collisions; MBID (when present) wins first.
            album_norm = stored_title_key(asset.get("title"))
            parent_norm = stored_title_key(asset.get("parent_title"))
            scoped = f"{parent_norm}::{album_norm}" if parent_norm else album_norm
            album_values = self._search_values(asset, title_override=scoped)
            return self._match(self.albums, ALBUM_PRIORITY_KEYS, album_values)
        return [], None

    def resolve_row(self, row: Dict) -> Tuple[List[Dict], Optional[str]]:
        """:meth:`resolve` in the index of ``row``'s own kind (``media_kind``)."""
        return self.resolve(
            row, media_type=media_kind(row), season_number=row.get("season_number")
        )

    @staticmethod
    def show_for_season(
        shows: Dict[str, List[Dict]], asset: Dict
    ) -> Tuple[List[Dict], Optional[str]]:
        """Show entries by guid for a season not in the snapshot yet; Plex fetches it via their ratingKey."""
        values = PlexMediaIndex._search_values(asset)
        entries, key = PlexMediaIndex._match(shows, SHOW_GUID_KEYS, values)
        # Under its own name: the show's ratingKey and guid are not the season's Plex identity.
        return [{**e, "plex_guid": None, "show_guid": e.get("plex_guid")} for e in entries], key

    def is_empty(self) -> bool:
        return not (
            self.movies
            or self.shows
            or self.seasons
            or self.collections
            or self.artists
            or self.albums
        )
