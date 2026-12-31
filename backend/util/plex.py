import html
import itertools
import os
import re
import sys
import time
import uuid
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import plexapi
import plexapi.utils as plexutils
from plexapi.exceptions import NotFound
from pathvalidate import sanitize_filename
from plexapi.server import PlexServer

from backend.util.config import get_config_path
from backend.util.helper import (
    YEAR_MATCH_TOLERANCE,
    collection_title_fields,
    progress,
)
from backend.util.normalization import normalize_titles, stored_title_key
from backend.util.plex_index import (
    PlexMediaIndex,
    _coerce_year,
    distinct_copies,
    media_kind,
    pick_collection,
)
from backend.util.ssrf_guard import is_safe_url

# plexapi defaults these to the MAC and hostname, which change per container —
# unpinned, every image update registers a new Plex device.
PLEX_IDENTITY_FILE = "plex_client_id"
PLEX_PRODUCT_NAME = "CHUB"
# Fallback when CONFIG_DIR is unreadable: stable, but shared across installs.
_PLEX_IDENTITY_FALLBACK = "chub"
# Dict rather than a bare flag so apply_plex_identity needs no `global`.
_plex_identity = {"applied": False}
# The library types PlexClient.unmatched_sections lists.
UNMATCHED_SECTION_TYPES = ("movie", "show", "artist")


def _plex_identity_path() -> str:
    return os.path.join(os.path.dirname(get_config_path()), PLEX_IDENTITY_FILE)


def _stable_plex_identifier(logger: Any = None) -> str:
    """Read this install's Plex client identifier, minting and persisting one once."""
    path = _plex_identity_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            existing = handle.read().strip()
        if existing:
            return existing
    except FileNotFoundError:
        pass  # First run — fall through and mint one.
    except OSError as exc:
        if logger:
            logger.warning(f"Could not read Plex identity file '{path}': {exc}")
        return _PLEX_IDENTITY_FALLBACK

    identifier = uuid.uuid4().hex
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(identifier)
    except OSError as exc:
        if logger:
            logger.warning(f"Could not persist Plex identity file '{path}': {exc}")
        return _PLEX_IDENTITY_FALLBACK
    return identifier


def apply_plex_identity(logger: Any = None) -> str:
    """Pin CHUB's X-Plex-* headers so a container rebuild reuses the same Plex device.

    Idempotent; called once from main.py before anything touches Plex.
    """
    if _plex_identity["applied"]:
        return plexapi.X_PLEX_IDENTIFIER

    identifier = _stable_plex_identifier(logger)
    plexapi.X_PLEX_IDENTIFIER = identifier
    plexapi.X_PLEX_PRODUCT = PLEX_PRODUCT_NAME
    plexapi.X_PLEX_DEVICE_NAME = PLEX_PRODUCT_NAME
    # Must mutate in place: plexapi/server.py does `from plexapi import
    # BASE_HEADERS`, so rebinding plexapi.BASE_HEADERS would never reach it.
    plexapi.BASE_HEADERS.update(plexapi.reset_base_headers())
    _plex_identity["applied"] = True
    if logger:
        logger.debug(f"Pinned Plex client identity ({identifier})")
    return identifier


def connect_plex_with_retry(
    url: str,
    token: str,
    logger: Any,
    *,
    instance_name: str = "",
    timeout: int = 30,
    max_retries: int = 5,
    backoff: int = 60,
    linear_backoff: bool = False,
) -> Optional[PlexServer]:
    """Connect to a Plex server with bounded retry; return the server or None.

    Single home for the server-level connect loop shared by the modules that
    need a raw ``PlexServer`` (poster_cleanarr, plex_maintenance) rather than the
    poster-upload-focused ``PlexClient``. An auth failure (401/unauthorized)
    returns None immediately — retrying won't help. ``linear_backoff=True`` waits
    ``backoff * attempt`` between tries (escalating); otherwise a flat ``backoff``.
    Instance *selection* stays with each caller (it differs by module); this only
    owns the connect+retry.
    """
    label = instance_name or url
    for attempt in range(1, max_retries + 1):
        try:
            logger.info(
                f"Connecting to Plex '{label}' at {url} "
                f"(attempt {attempt}/{max_retries})..."
            )
            server = PlexServer(url, token, timeout=timeout)
            _ = server.version
            logger.info(f"Connected to Plex server v{server.version}")
            return server
        except Exception as e:
            err_msg = str(e).lower()
            if "unauthorized" in err_msg or "401" in err_msg:
                logger.error(
                    f"Authentication failed for Plex '{label}'. Check your API token."
                )
                return None
            if attempt < max_retries:
                wait = backoff * attempt if linear_backoff else backoff
                logger.warning(f"Plex connection failed: {e}. Retrying in {wait}s...")
                time.sleep(wait)
            else:
                logger.error(
                    f"Failed to connect to Plex after {max_retries} attempts: {e}"
                )
                return None
    return None


_LEGACY_AGENT_GUID = re.compile(r"^com\.plexapp\.agents\.([a-z0-9]+)://([^?]+)")
_LEGACY_AGENT_SOURCE = {"thetvdb": "tvdb", "themoviedb": "tmdb", "imdb": "imdb"}
# tvdb2..tvdb5 are HAMA's season-mapping modes of the same TVDB id; anidb-N has no mapping.
_HAMA_ID = re.compile(r"^(tvdb|tmdb|tsdb|imdb)\d?-(\w+)$")


def legacy_agent_ids(guid: Any) -> Dict[str, str]:
    """tmdb/tvdb/imdb from a legacy agent's guid string (HAMA, the retired TheTVDB/TheMovieDB/IMDb agents)."""
    match = _LEGACY_AGENT_GUID.match(str(guid or "").strip().lower())
    if not match:
        return {}
    agent, value = match.groups()
    if agent == "hama":
        hama = _HAMA_ID.match(value)
        if not hama:
            return {}
        source, value = hama.groups()
        source = "tmdb" if source == "tsdb" else source
    else:
        source = _LEGACY_AGENT_SOURCE.get(agent)
    valid = value.startswith("tt") if source == "imdb" else value.isdigit()
    return {source: value} if source and valid else {}


def _search_exact(section: Any, title: str, **filters: Any) -> list:
    """The section's items whose stored title key is that of ``title``."""
    # A music search finds artists: an album would match the artist it is named after.
    if getattr(section, "type", None) == "artist":
        return []
    # title= also matches substrings here.
    wanted = stored_title_key(title)
    found = section.search(title=title, **filters)
    return [i for i in found if stored_title_key(i.title) == wanted]


def item_guids(item: Any) -> Dict[str, str]:
    """An item's ids: a legacy agent's item.guid, then its Guid children, which win."""
    guids = legacy_agent_ids(getattr(item, "guid", None))
    guids.update(
        {
            g.id.split("://")[0]: g.id.split("://")[1]
            for g in getattr(item, "guids", [])
            if "://" in g.id
        }
    )
    return guids


def years_in_plex(year: Any) -> Tuple[int, ...]:
    """The years Plex can have for a film or show of ``year`` (see YEAR_MATCH_TOLERANCE); () when it is not known."""
    known = _coerce_year(year)
    if not known:
        return ()
    return tuple(range(known - YEAR_MATCH_TOLERANCE, known + YEAR_MATCH_TOLERANCE + 1))


def _plain_words(name: str) -> str:
    """The longest part of ``name`` without punctuation: Plex's search tells ’ from ', and finds words from a name's start or a space."""
    parts = re.findall(r"(?:^|(?<=\s))\w[\w\s]*", name)
    return max((part.strip() for part in parts), key=len, default="")


def music_search(title: str, artist: Optional[str] = None) -> Dict[str, str]:
    """What finds an artist or album in Plex; an album with no plain words, as “Heroes”, by its ``artist``."""
    for field, name in (("title", title), ("artist.title", artist)):
        words = _plain_words(name or "")
        if words:
            return {field: words}
    return {"title": title}


def plex_row(
    item: Any, section: Any, asset_type: str, instance_name: Optional[str] = None
) -> Dict[str, Any]:
    """A found item as a PlexMediaIndex row: a search carries its ids (includeGuids)."""
    item._autoReload = False  # a None year or no guids would fetch the item again from Plex
    artist = getattr(item, "parentTitle", None)
    return {
        "plex_id": str(item.ratingKey),
        "plex_guid": getattr(item, "guid", None),
        "instance_name": instance_name,
        "asset_type": asset_type,
        "library_name": section.title,
        "library_type": section.type,
        "title": item.title,
        "normalized_title": normalize_titles(item.title),
        "parent_title": artist,
        "parent_normalized_title": normalize_titles(artist) if artist else None,
        "season_number": None,
        "year": str(getattr(item, "year", None) or ""),
        "guids": item_guids(item),
        "file_paths": list(getattr(item, "locations", None) or []),
    }


def _seasons_numbered(show: Any, season_number: Any) -> list:
    """``show``'s seasons of this number; a failed read raises, it is not a missing season."""
    return [s for s in show.seasons() if s.index == int(season_number)]


class PlexClient:
    def __init__(self, url: str, api_token: str, logger: Any):
        """
        Handles connection to Plex and all API operations.
        """
        self.url = url
        self.api_token = api_token
        self.logger = logger
        self.plex = None
        self.connect()

    def connect(self) -> None:
        """
        Attempts to connect to the Plex server.
        """
        safe, reason = is_safe_url(self.url)
        if not safe:
            self.logger.error(f"Refused Plex connection to {self.url}: {reason}")
            self.plex = None
            return
        try:
            self.plex = PlexServer(self.url, self.api_token)

            _ = self.plex.version
            self.logger.debug(f"Connected to Plex at {self.url}")
        except Exception as e:
            self.logger.error(f"Failed to connect to Plex: {e}")
            self.plex = None

    def is_connected(self) -> bool:
        return self.plex is not None

    def get_libraries(self) -> list:
        """
        Returns a list of all library names on this Plex server.
        """
        try:
            return [section.title for section in self.plex.library.sections()]
        except Exception as e:
            self.logger.error(f"Failed to fetch libraries: {e}")
            raise  # [] would read as a server with no libraries

    def collection_sections(self) -> List[Any]:
        """The library sections that can hold collections: all but photo ones."""
        return [s for s in self.plex.library.sections() if s.type != "photo"]

    def section_type(self, library_name: str) -> Optional[str]:
        """Return a library's Plex content type ('movie', 'show', 'artist', …),
        or None if it can't be resolved. Cached per client so callers can cheaply
        skip type-incompatible libraries (e.g. a movie against a 'show' library)
        instead of issuing a doomed search. None = "unknown, don't filter".
        """
        if not hasattr(self, "_section_type_cache"):
            self._section_type_cache: Dict[str, Optional[str]] = {}
        if library_name in self._section_type_cache:
            return self._section_type_cache[library_name]
        try:
            typ = self.plex.library.section(library_name).type
        except Exception as e:
            self.logger.debug(f"Could not resolve type for library '{library_name}': {e}")
            return None  # not cached: the next call retries
        self._section_type_cache[library_name] = typ
        return typ

    def unmatched_sections(self) -> List[Any]:
        """The film, show and music library sections."""
        return [
            s for s in self.plex.library.sections() if s.type in UNMATCHED_SECTION_TYPES
        ]

    def unmatched_items(self, section: Any) -> List[Dict[str, Any]]:
        """What Plex's Unmatched filter lists in the plexapi ``section``, each with its guid scheme; raises if Plex can't answer."""
        return [
            {
                "plex_id": str(item.ratingKey),
                "asset_type": section.type,
                "title": item.title,
                "year": getattr(item, "year", None),
                "path": next(iter(item.locations), None),
                # local = no match; the filter also lists music held under a MusicBrainz id (mbid)
                "guid_scheme": item.guid.partition("://")[0],
            }
            for item in section.search(unmatched=True)
        ]

    def item_by_key(self, plex_id: Any) -> Optional[Any]:
        """The item with this ratingKey, read from Plex now; None when Plex has none."""
        found = self._fetch_by_rating_key(plex_id)
        return found[0] if found else None

    def show_episodes(self, plex_id: Any) -> List[Any]:
        """The episodes of the show with this ratingKey; [] when Plex has no such show."""
        show = self.item_by_key(plex_id)
        return show.episodes() if show else []

    def get_collections(
        self,
        library_name: str,
        include_smart: bool = False,
    ) -> Optional[List[Dict[str, Any]]]:
        """``library_name``'s collections as dicts; None if the library is missing."""
        try:
            library = self.plex.library.section(library_name)
        except NotFound:
            self.logger.error(
                f"Error: Library '{library_name}' not found, check your settings and try again."
            )
            return None
        return self.section_collections(library, library_name, include_smart)

    def section_collections(
        self, library: Any, library_name: str, include_smart: bool = False
    ) -> List[Dict[str, Any]]:
        """Collections of the plexapi section ``library``, one dict each."""
        collections_data: List[Dict[str, Any]] = []
        collections = library.search(libtype="collection")
        if not include_smart:
            collections = [c for c in collections if not c.smart]

        with progress(
            collections,
            desc=f"Processing Plex collections in '{library_name}'",
            total=len(collections),
            unit="collection",
            logger=self.logger,
            leave=False,
        ) as inner:
            for collection in inner:
                titles = collection_title_fields(collection.title)
                title_unescaped = titles["title"]
                # Use pathvalidate rather than the bare regex so the folder name
                # is safe across Linux + Windows + Samba shares (handles
                # reserved names like CON/AUX, max-length truncation, and
                # trailing dots/spaces on top of the illegal-char strip).
                folder = (
                    sanitize_filename(title_unescaped, platform="universal")
                    or title_unescaped
                )
                # plexapi's Collection exposes neither a flat `year` nor
                # tmdb/imdb/tvdb attributes (only minYear/maxYear + .guids), so
                # those getattrs always returned None — collections are matched
                # by title. Take the earliest-item year from minYear when Plex
                # provides it; leave the external ids null.
                year = getattr(collection, "minYear", None)
                tmdb_id = None
                imdb_id = None
                tvdb_id = None
                media_item = {
                    **titles,
                    # As in Plex: the title above has its accents and scripts spelled in ASCII.
                    "plex_title": html.unescape(collection.title),
                    "location": library_name,
                    "year": year,
                    "folder": folder,
                    "library_name": library_name,
                    "library_type": library.type,
                    "library_language": library.language,
                    "asset_type": "collection",
                    "tmdb_id": tmdb_id,
                    "imdb_id": imdb_id,
                    "tvdb_id": tvdb_id,
                    # A re-created collection has a new ratingKey and guid.
                    "plex_id": str(collection.ratingKey),
                    "plex_guid": collection.guid,
                }
                collections_data.append(media_item)

        self.logger.info(
            f"Processed {len(collections)} collections in '{library_name}'"
        )

        return collections_data

    def get_all_plex_media(
        self,
        library_name: str,
        logger: Any,
        instance_name: str,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """One library's rows for the cache, and a line per item it could not read."""
        section = self.plex.library.section(library_name)
        typ = section.type
        all_entries = self.fetch_all_plex_media_with_paging(logger, section)
        items = []
        unread: List[str] = []

        with progress(
            all_entries,
            desc=f"Indexing '{library_name}'",
            total=len(all_entries),
            unit=typ,
            logger=logger,
        ) as bar:
            for item in bar:
                guids = item_guids(item)
                # plexapi exposes `year` even when unset (as None) — coerce to
                # an empty string so downstream matchers don't compare against
                # the literal "None". Hits hardest on artists, which never
                # carry a year.
                item_year = str(getattr(item, "year", None) or "")
                try:
                    if typ == "movie":
                        file_paths = []
                        for media in getattr(item, "media", []) or []:
                            for part in getattr(media, "parts", []) or []:
                                f = getattr(part, "file", None)
                                if f:
                                    file_paths.append(f)
                        items.append(
                            {
                                "plex_id": str(item.ratingKey),
                                "instance_name": instance_name,
                                "asset_type": typ,
                                "library_name": library_name,
                                "title": item.title,
                                "normalized_title": normalize_titles(item.title),
                                "season_number": None,
                                "year": item_year,
                                "guids": guids,
                                "plex_guid": getattr(item, "guid", None),
                                "labels": [
                                    label.tag for label in getattr(item, "labels", [])
                                ],
                                "edition_title": getattr(item, "editionTitle", None),
                                "file_paths": file_paths,
                            }
                        )
                    elif typ in ("show", "tvshow"):
                        # Series-level folder locations — used by _find_plex_match
                        # to disambiguate duplicate series (e.g. 1080p + 4K libs
                        # that share GUIDs but live under different roots).
                        # Seasons inherit the parent's locations so that
                        # season-level matches disambiguate the same way.
                        show_paths = list(getattr(item, "locations", []) or [])

                        # Main show row (season_number=None)
                        items.append(
                            {
                                "plex_id": str(item.ratingKey),
                                "instance_name": instance_name,
                                "asset_type": typ,
                                "library_name": library_name,
                                "title": item.title,
                                "normalized_title": normalize_titles(item.title),
                                "season_number": None,
                                "year": item_year,
                                "guids": guids,
                                "plex_guid": getattr(item, "guid", None),
                                "labels": [
                                    label.tag for label in getattr(item, "labels", [])
                                ],
                                "file_paths": show_paths,
                            }
                        )
                        # Add a row for every season (with correct season_number)
                        for season in item.seasons():
                            items.append(
                                {
                                    "plex_id": str(season.ratingKey),
                                    "instance_name": instance_name,
                                    "asset_type": typ,
                                    "library_name": library_name,
                                    "title": item.title,
                                    "normalized_title": normalize_titles(item.title),
                                    "season_number": (
                                        int(season.index)
                                        if season.index is not None
                                        else None
                                    ),
                                    "year": item_year,
                                    "guids": guids,
                                    # Season art lives in the show's bundle.
                                    "plex_guid": getattr(item, "guid", None),
                                    "labels": [
                                        label.tag
                                        for label in getattr(item, "labels", [])
                                    ],
                                    "file_paths": show_paths,
                                    # Not stored: the title-only count folds seasons in.
                                    "series_plex_id": str(item.ratingKey),
                                }
                            )
                    elif typ == "artist":
                        # Artist-level folder locations, same role as show_paths.
                        # Music libraries rarely have duplicates, but this
                        # closes the ingest gap consistently.
                        artist_paths = list(getattr(item, "locations", []) or [])
                        items.append(
                            {
                                "plex_id": str(item.ratingKey),
                                "instance_name": instance_name,
                                "asset_type": typ,
                                "library_name": library_name,
                                "title": item.title,
                                "normalized_title": normalize_titles(item.title),
                                "season_number": None,
                                "year": item_year,
                                "guids": guids,
                                "plex_guid": getattr(item, "guid", None),
                                "labels": [
                                    label.tag for label in getattr(item, "labels", [])
                                ],
                                "file_paths": artist_paths,
                            }
                        )
                        # Emit a row per album so custom album covers have a
                        # target. Albums carry their own mbid:// guid; we scope
                        # them to the parent artist for collision-proof title
                        # matching. Kept inside the paged walk (one albums() call
                        # per artist) to bound API cost.
                        artist_norm = normalize_titles(item.title)
                        for album in item.albums():
                            album_guids = {
                                g.id.split("://")[0]: g.id.split("://")[1]
                                for g in getattr(album, "guids", [])
                                if "://" in g.id
                            }
                            items.append(
                                {
                                    "plex_id": str(album.ratingKey),
                                    "instance_name": instance_name,
                                    "asset_type": "album",
                                    "library_name": library_name,
                                    "title": album.title,
                                    "normalized_title": normalize_titles(album.title),
                                    "parent_title": item.title,
                                    "parent_normalized_title": artist_norm,
                                    "season_number": None,
                                    "year": str(getattr(album, "year", None) or ""),
                                    "guids": album_guids,
                                    "plex_guid": getattr(album, "guid", None),
                                    "labels": [
                                        label.tag
                                        for label in getattr(album, "labels", [])
                                    ],
                                    "file_paths": list(
                                        getattr(album, "locations", []) or []
                                    ),
                                }
                            )
                except Exception as e:
                    unread.append(f"'{getattr(item, 'title', '')}': {e}")
                    logger.debug(f"Error processing item {unread[-1]}")

        return items, unread

    def music_rows(self, section: Any, kind: str) -> List[Dict[str, Any]]:
        """The "artist" or "album" items of a music section as PlexMediaIndex rows, each with the ``thumb`` and ``art`` it shows, if any."""
        items = self.fetch_all_plex_media_with_paging(self.logger, section, kind, 1000)
        return [
            {**plex_row(item, section, kind), "thumb": item.thumb, "art": item.art} for item in items
        ]

    def fetch_all_plex_media_with_paging(
        self, logger, section, libtype: Optional[str] = None, page: Optional[int] = None
    ):
        all_entries = []
        key = f"/library/sections/{section.key}/all?includeGuids=1&type={plexutils.searchType(libtype or section.type)}"
        container_start = 0
        container_size = page or plexapi.X_PLEX_CONTAINER_SIZE
        spinner = itertools.cycle(["-", "\\", "|", "/"])  # A simple rotating spinner
        # The \r spinner only makes sense on a TTY. In a container (stdout is a
        # pipe) it never redraws — it just accumulates and glues onto the next
        # writer's line. Skip it when headless; emit one summary to the module
        # log instead.
        interactive = sys.stdout.isatty()

        # Terminate on a short/empty page rather than trusting the server-reported
        # totalSize (which can be stale or under-report under concurrent edits and
        # would silently truncate the walk). totalSize is kept only as a progress
        # hint for the spinner line.
        while True:
            data = section._server.query(
                key,
                headers={
                    "X-Plex-Container-Start": str(container_start),
                    "X-Plex-Container-Size": str(container_size),
                },
            )
            subresults = section.findItems(data, initpath=key)
            total_size = plexutils.cast(
                int, data.attrib.get("totalSize") or data.attrib.get("size")
            ) or len(subresults)

            librarySectionID = plexutils.cast(int, data.attrib.get("librarySectionID"))
            if librarySectionID:
                for item in subresults:
                    item.librarySectionID = librarySectionID

            all_entries.extend(subresults)
            container_start += container_size

            # --- Spinner/Status line (interactive TTY only) ---
            if interactive:
                spin = next(spinner)
                msg = f"{spin} Loading: {len(all_entries)}/{total_size} items from {section.type.title()} for '{section.title}'..."
                sys.stdout.write("\r" + msg.ljust(60))
                sys.stdout.flush()

            # A page shorter than the requested container size (incl. empty) is
            # the definitive end-of-list signal.
            if len(subresults) < container_size:
                break

        if interactive:
            print()  # Move to next line after done
        else:
            logger.debug(
                f"Loaded {len(all_entries)} items from {section.type.title()} for '{section.title}'"
            )
        return all_entries

    def _fetch_by_rating_key(self, plex_id: Any, season_number: Any = None):
        """Items for a ratingKey ([] when its show lacks the season); None when Plex lacks the key."""
        try:
            rating_key = int(plex_id)
        except (TypeError, ValueError):
            return None
        try:
            item = self.plex.fetchItem(rating_key)
        except NotFound:
            return None
        if item is None:
            return None
        if season_number is not None and getattr(item, "TYPE", None) == "show":
            # The show is known: a title search could only find a different show.
            return _seasons_numbered(item, season_number)
        return [item]

    def find_live(
        self, libraries: Iterable[str], row: Dict[str, Any], known: Iterable[Dict[str, Any]] = ()
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """``row``'s entries in Plex now, by its title, a ``known`` entry's Plex guid or else its year, and the libraries not read."""
        guids = dict.fromkeys(e.get("plex_guid") or e.get("show_guid") for e in known)
        searches = [{"title": row.get("title")}, *({"guid": guid} for guid in guids if guid)]
        dated = media_kind(row) in ("movie", "show", "season")
        years = years_in_plex(row.get("year")) if dated else ()
        entries: List[Dict[str, Any]] = []
        unread: List[str] = []
        for library in libraries:
            try:
                found = [e for by in searches for e in self._find_in(library, row, **by)]
                # A German library has "Spirited Away" under a title that search does not know.
                found = found or self._find_in(library, row, years=years)
            except Exception as e:
                self.logger.warning(
                    f"Could not search Plex library '{library}' for '{row.get('title')}': {e}"
                )
                unread.append(library)
            else:
                entries += found
        return distinct_copies(entries), unread

    def season_rows(
        self, shows: Iterable[Dict[str, Any]], season_number: Any
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """The season's own row for each of ``find_live``'s shows that has it, and the libraries not read."""
        rows: List[Dict[str, Any]] = []
        unread: List[str] = []
        for show in shows:
            try:
                seasons = self._fetch_by_rating_key(show["plex_id"], season_number)
            except Exception as e:
                self.logger.warning(f"Could not read the seasons of '{show['title']}': {e}")
                unread.append(show["library_name"])
                continue
            rows += [
                {**show, "plex_id": str(s.ratingKey), "plex_guid": getattr(s, "parentGuid", None),
                 "season_number": int(season_number)}
                for s in seasons or []
            ]
        return [row for row in rows if row["library_name"] not in unread], unread

    def _find_in(
        self,
        library_name: str,
        row: Dict[str, Any],
        title: Optional[str] = None,
        guid: Optional[str] = None,
        years: Tuple[int, ...] = (),
    ) -> List[Dict[str, Any]]:
        """``row``'s entries among what one library has for ``title``, the Plex ``guid`` or ``years``, picked as the index does."""
        kind = media_kind(row)
        if not kind or not (title or guid or years):
            return []
        # A season is uploaded through its show, as in PlexMediaIndex.show_for_season.
        libtype = "show" if kind == "season" else kind
        if not hasattr(self, "_live_rows"):
            self._live_rows: Dict[tuple, List[Dict[str, Any]]] = {}
        artist = row.get("parent_title")
        key = (library_name, libtype, title, guid, years, artist)
        if key not in self._live_rows:
            self._live_rows[key] = self._search_rows(*key)
        # The search finds every title that holds these words: the index picks.
        entries, _ = PlexMediaIndex(self._live_rows[key]).resolve(
            row, media_type=libtype
        )
        if kind == "season":
            return [{**entry, "plex_guid": None} for entry in entries]
        return entries

    def _search_rows(
        self,
        library_name: str,
        libtype: str,
        title: Optional[str],
        guid: Optional[str],
        years: Tuple[int, ...],
        artist: Optional[str],
    ) -> List[Dict[str, Any]]:
        """What Plex finds for ``title``, ``guid`` or ``years`` now, as index rows."""
        section = self.plex.library.section(library_name)
        by: Dict[str, Any] = {"guid": guid, "title": title, "year": list(years)}
        # Films and shows are found by their year instead, see find_live.
        if title and libtype in ("artist", "album"):
            by = music_search(title, artist)
        found = section.search(libtype=libtype, **{k: v for k, v in by.items() if v})
        rows = [plex_row(item, section, libtype) for item in found]
        # A search leaves out a show's or artist's folder, which tells namesakes apart.
        for row in rows if libtype in ("show", "artist") else ():
            if guid or stored_title_key(row["title"]) == stored_title_key(title):
                item = self.plex.fetchItem(int(row["plex_id"]))
                row["file_paths"] = list(item.locations or [])
        return rows

    def _locate_known(
        self,
        library_name: str,
        item_title: str,
        plex_id: Any,
        season_number: Any,
        row: Optional[Dict[str, Any]],
    ) -> Optional[list]:
        """The ratingKey's items, or ``row``'s once it is gone; None: search by title."""
        if plex_id is None:
            return None
        located = self._fetch_by_rating_key(plex_id, season_number)
        if located is not None:
            return located
        self.logger.debug(f"ratingKey {plex_id} is no longer in '{library_name}'")
        if row is None:
            return None
        # Plex can title it differently than the *arr does.
        for title in dict.fromkeys((item_title, row.get("title"))):
            entries = self._find_in(library_name, row, title)
            if entries:
                found = (self._fetch_by_rating_key(e["plex_id"], season_number) for e in entries)
                return [item for items in found for item in items or []]
        return []

    def _locate_targets(
        self,
        library_name: str,
        item_title: str,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        edition: Any = None,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> list:
        """Cached front for :meth:`_locate_targets_uncached`.

        Plex library contents don't change mid-run, yet a single item is
        resolved over and over — logo, background, square art, and each season
        all pass the SAME locate parameters, differing only in which upload
        method runs afterwards. Re-searching each time is wasted work and was
        the source of the duplicated "not found" log spam. Memoize per client
        (asset/poster runs build a fresh client each time, so the cache is
        naturally per-run) so every (library, title, year, season, edition,
        plex_id) is searched — and logged — at most once.
        """
        if not hasattr(self, "_locate_cache"):
            self._locate_cache: Dict[tuple, list] = {}
        key = (
            library_name,
            item_title,
            year,
            bool(is_collection),
            season_number,
            edition,
            plex_id,
        )
        if key not in self._locate_cache:
            self._locate_cache[key] = self._locate_targets_uncached(
                library_name,
                item_title,
                year=year,
                is_collection=is_collection,
                season_number=season_number,
                edition=edition,
                plex_id=plex_id,
                row=row,
            )
        return self._locate_cache[key]

    def _locate_targets_uncached(
        self,
        library_name: str,
        item_title: str,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        edition: Any = None,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> list:
        """The Plex items to upload to: by ``plex_id``, then ``row``, then title and year."""
        located = self._locate_known(library_name, item_title, plex_id, season_number, row)
        if located is not None:
            return located

        section = self.plex.library.section(library_name)

        if is_collection:
            # title= also matches substrings: "Star Wars" finds "LEGO Star Wars".
            wanted = normalize_titles(item_title)
            alike = [
                c
                for c in section.search(title=item_title, libtype="collection")
                if normalize_titles(c.title) == wanted
            ]
            items = pick_collection(alike, item_title, lambda c: c.title)
            if not items:
                # Not an error: _locate_targets is called per-library across every
                # library on the instance, so a miss just means the item lives in
                # a different library. The caller handles "no targets anywhere".
                self.logger.debug(
                    f"Collection '{item_title}' not found in '{library_name}'"
                    + (f" ({len(alike)} alike-titled, none exact)" if alike else "")
                )
                return []
            return items[:1]

        # TV Shows / Movies
        titled = partial(_search_exact, section, item_title)
        # plexapi rejects year=None.
        items = titled() if year is None else titled(year=year)
        if not items and year is not None:
            # Year drift: Plex's year can differ from *arr/TMDB by a year
            # (production vs. release year), so a strict year= search misses an
            # item that IS in this library. Retry title-only and accept a
            # confident match: an unambiguous single hit, or same-title hits
            # within ±1 year. The library is already type-correct, so this
            # won't pull a same-named item of the wrong kind.
            candidates = titled()
            if len(candidates) == 1:
                # Reject a clear year mismatch; keep yearless candidates
                # (metadata gap). Malformed non-empty years fail closed.
                lone_year = getattr(candidates[0], "year", None)
                try:
                    year_compatible = (
                        lone_year is None
                        or abs(int(lone_year) - int(year)) <= YEAR_MATCH_TOLERANCE
                    )
                except (TypeError, ValueError):
                    year_compatible = lone_year in (None, "")
                if year_compatible:
                    items = candidates
                else:
                    self.logger.debug(
                        f"'{item_title}' lone title match in '{library_name}' "
                        f"rejected: year {lone_year} vs requested {year}"
                    )
            elif candidates:
                try:
                    target_year = int(year)
                    items = [
                        c
                        for c in candidates
                        if getattr(c, "year", None) is not None
                        and abs(int(c.year) - target_year) <= YEAR_MATCH_TOLERANCE
                    ]
                except (TypeError, ValueError):
                    items = []
            if items:
                self.logger.debug(
                    f"'{item_title}' matched in '{library_name}' via year-tolerant "
                    f"fallback (requested year={year})"
                )
        if not items:
            # Debug, not error — expected when the item is in another library on
            # this instance (e.g. a Film searched against TV Programmes / Anime).
            self.logger.debug(
                f"Item '{item_title}' not found in '{library_name}' (year={year})"
            )
            return []

        # Edition-aware matching: if edition is specified, find the matching
        # edition and narrow targets to that one item.
        # Otherwise, if multiple items share the same title+year (e.g. a
        # 1080p and a 4K copy that Plex never merged), upload to ALL of
        # them so both copies get the same artwork. Picking items[0]
        # silently skipped the sibling.
        if edition and len(items) > 1:
            edition_match = next(
                (
                    c
                    for c in items
                    if getattr(c, "editionTitle", None)
                    and c.editionTitle.lower() == str(edition).lower()
                ),
                None,
            )
            targets = [edition_match] if edition_match else [items[0]]
        elif edition:
            candidate_edition = getattr(items[0], "editionTitle", None)
            if candidate_edition and candidate_edition.lower() != str(edition).lower():
                self.logger.debug(
                    f"Edition mismatch for '{item_title}': wanted '{edition}', "
                    f"found '{candidate_edition}'"
                )
            targets = [items[0]]
        else:
            targets = items
            if len(items) > 1:
                self.logger.debug(
                    f"'{item_title}' ({year}) has {len(items)} Plex items; "
                    f"uploading artwork to all copies."
                )

        if season_number is not None:
            # Narrow to the matching season on every target show.
            seasons_out = [
                s for tgt in targets for s in _seasons_numbered(tgt, season_number)
            ]
            if not seasons_out:
                # Debug, not error: the show may simply not have this season in
                # this library (e.g. a missing Season 0 / specials), or it lives
                # in another library. Caller aggregates across libraries.
                self.logger.debug(
                    f"Season {season_number} not found for '{item_title}' in '{library_name}'"
                )
            return seasons_out

        return targets

    def _upload_artwork(
        self,
        method_name: str,
        art_label: str,
        library_name: str,
        item_title: str,
        *,
        filepath: Optional[str] = None,
        url: Optional[str] = None,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        edition: Any = None,
        dry_run: bool = False,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> Optional[bool]:
        """Upload to each target; False: Plex failed, None: the library lacks the item."""
        try:
            targets = self._locate_targets(
                library_name,
                item_title,
                year=year,
                is_collection=is_collection,
                season_number=season_number,
                edition=edition,
                plex_id=plex_id,
                row=row,
            )
            if not targets:
                return None
            if not dry_run:
                for tgt in targets:
                    method = getattr(tgt, method_name)
                    if url:
                        method(url=url)
                    else:
                        method(filepath=filepath)
            return True
        except Exception as e:
            self.logger.error(
                f"Failed to upload {art_label} for '{item_title}' in '{library_name}': {e}"
            )
            return False

    def copies_without_upload(
        self,
        library_name: str,
        item_title: str,
        *,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> Optional[List[str]]:
        """ratingKeys of the target copies with no uploaded poster selected; None when Plex can't say."""
        try:
            targets = self._locate_targets(
                library_name,
                item_title,
                year=year,
                is_collection=is_collection,
                season_number=season_number,
                plex_id=plex_id,
                row=row,
            )
            if not targets:
                return None
            missing = []
            for tgt in targets:
                selected = next((p for p in tgt.posters() if p.selected), None)
                # Any upload counts (ours, Kometa's overlay, the user's own).
                if not str(getattr(selected, "ratingKey", "")).startswith("upload://"):
                    missing.append(str(tgt.ratingKey))
            return missing
        except Exception as e:
            self.logger.debug(
                f"Could not read the selected poster for '{item_title}' in '{library_name}': {e}"
            )
            return None

    def reset_upload(
        self,
        library_name: str,
        item_title: str,
        ours: Callable[[str, Callable[[], Optional[bytes]]], bool],
        *,
        year: Any = None,
        season_number: Any = None,
        plex_id: Any = None,
        dry_run: bool = False,
    ) -> Optional[List[str]]:
        """Per copy what reset_copy says; None on error."""
        try:
            targets = self._locate_targets(
                library_name,
                item_title,
                year=year,
                season_number=season_number,
                plex_id=plex_id,
            )
            return [self.reset_copy(tgt, ours, dry_run) for tgt in targets]
        except Exception as e:
            self.logger.debug(
                f"Could not reset the poster of '{item_title}' in '{library_name}': {e}"
            )
            return None

    def reset_copy(
        self,
        target: Any,
        ours: Callable[[str, Callable[[], Optional[bytes]]], bool],
        dry_run: bool,
    ) -> str:
        """Select Plex's own poster (unlocked) when ``ours`` owns the one shown: "reset", else why not."""
        posters = target.posters()
        selected = next((p for p in posters if p.selected), None)
        if selected is None:
            return "none"  # not proof Plex shows its own
        shown = str(selected.ratingKey)
        if not shown.startswith("upload://"):
            return "own"
        if not ours(shown, lambda: self._poster_bytes(selected)):
            return "upload"
        own = next(
            (p for p in posters if not str(p.ratingKey).startswith("upload://")), None
        )
        if own is None:
            return "only"  # ours, and Plex has none of its own yet
        if not dry_run:
            target.setPoster(own)
            target.unlockPoster()
        return "reset"

    def _poster_bytes(self, poster: Any) -> Optional[bytes]:
        """The bytes Plex serves for ``poster`` (plexapi's token header); 404 = None."""
        plex = self.plex
        response = plex._session.get(
            plex.url(poster.key), headers=plex._headers(), timeout=plex._timeout
        )
        if response.status_code == 404:
            self.logger.debug(f"Plex has no file for poster {poster.ratingKey}")
            return None
        response.raise_for_status()  # anything else: reset_upload waits a run
        return response.content

    def upload_poster(
        self,
        library_name: str,
        item_title: str,
        poster_path: str,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        edition: Any = None,
        dry_run: bool = False,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> Optional[bool]:
        """
        Upload a poster to Plex using plexapi's built-in methods.
        Supports uploading to a series season if season_number is given,
        and targeting a specific movie edition via editionTitle.
        ``plex_id`` (the cached ratingKey) targets the exact item directly.
        """
        return self._upload_artwork(
            "uploadPoster",
            "poster",
            library_name,
            item_title,
            filepath=poster_path,
            year=year,
            is_collection=is_collection,
            season_number=season_number,
            edition=edition,
            dry_run=dry_run,
            plex_id=plex_id,
            row=row,
        )

    def upload_logo(
        self,
        library_name: str,
        item_title: str,
        *,
        filepath: Optional[str] = None,
        url: Optional[str] = None,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        edition: Any = None,
        dry_run: bool = False,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> Optional[bool]:
        """Upload a logo (plexapi uploadLogo). Accepts a local filepath or
        a remote url (e.g. a TMDB image URL)."""
        return self._upload_artwork(
            "uploadLogo",
            "logo",
            library_name,
            item_title,
            filepath=filepath,
            url=url,
            year=year,
            is_collection=is_collection,
            season_number=season_number,
            edition=edition,
            dry_run=dry_run,
            plex_id=plex_id,
            row=row,
        )

    def upload_art(
        self,
        library_name: str,
        item_title: str,
        *,
        filepath: Optional[str] = None,
        url: Optional[str] = None,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        edition: Any = None,
        dry_run: bool = False,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> Optional[bool]:
        """Upload background/fanart (plexapi uploadArt). Local filepath or url."""
        return self._upload_artwork(
            "uploadArt",
            "background",
            library_name,
            item_title,
            filepath=filepath,
            url=url,
            year=year,
            is_collection=is_collection,
            season_number=season_number,
            edition=edition,
            dry_run=dry_run,
            plex_id=plex_id,
            row=row,
        )

    def upload_square_art(
        self,
        library_name: str,
        item_title: str,
        *,
        filepath: Optional[str] = None,
        url: Optional[str] = None,
        year: Any = None,
        is_collection: bool = False,
        season_number: Any = None,
        edition: Any = None,
        dry_run: bool = False,
        plex_id: Any = None,
        row: Optional[Dict[str, Any]] = None,
    ) -> Optional[bool]:
        """Upload square art (plexapi uploadSquareArt). Local filepath or url."""
        return self._upload_artwork(
            "uploadSquareArt",
            "squareart",
            library_name,
            item_title,
            filepath=filepath,
            url=url,
            year=year,
            is_collection=is_collection,
            season_number=season_number,
            edition=edition,
            dry_run=dry_run,
            plex_id=plex_id,
            row=row,
        )

    def lock_field(
        self,
        library_name: str,
        item_title: str,
        fields: List[str],
        *,
        year: Any = None,
        season_number: Any = None,
        dry_run: bool = False,
        plex_id: Any = None,
    ) -> bool:
        """Lock one or more metadata fields (e.g. ``thumb``, ``art``) on a Plex
        item so a metadata refresh can't overwrite a user-selected image.

        Used for music artists: Plex's music agent otherwise re-derives an
        artist's image from album art on refresh, reverting a custom poster.
        Targets the exact item by ``plex_id`` (ratingKey) when available. This
        edits Plex metadata only — it never touches files.
        """
        try:
            targets = self._locate_targets(
                library_name,
                item_title,
                year=year,
                season_number=season_number,
                plex_id=plex_id,
            )
            if not targets:
                return False
            if not dry_run:
                edits = {f"{field}.locked": 1 for field in fields}
                for tgt in targets:
                    tgt.edit(**edits)
            return True
        except Exception as e:
            self.logger.error(
                f"Failed to lock {fields} for '{item_title}' in "
                f"'{library_name}': {e}"
            )
            return False

    def remove_label(
        self,
        matched_entry: Dict[str, Any],
        label_name: str = "Overlay",
        dry_run: bool = False,
    ) -> None:
        """Remove a label from each item an upload for ``matched_entry`` reaches."""
        try:
            title = matched_entry.get("title")
            library = matched_entry.get("library_name")
            # The upload's own lookup (cached): ratingKey first, title if it went stale.
            items = self._locate_targets(
                library,
                title,
                year=matched_entry.get("year"),
                is_collection=matched_entry.get("asset_type") == "collection",
                season_number=matched_entry.get("season_number"),
                plex_id=matched_entry.get("plex_id"),
            )
            if not items:
                self.logger.error(f"Item '{title}' not found in '{library}'")
                return

            for item in items:
                if dry_run:
                    self.logger.info(
                        f"[DRY RUN] Would remove label '{label_name}' from '{title}' in '{library}'"
                    )
                    continue
                try:
                    item.removeLabel(label_name)
                except Exception as e:
                    self.logger.error(
                        f"Failed to remove label '{label_name}' from '{title}' in '{library}': {e}"
                    )
                    continue
                self.logger.debug(
                    f"Removed label '{label_name}' from '{title}' in '{library}'"
                )
        except Exception as e:
            self.logger.error(
                f"Failed to remove label '{label_name}' from '{matched_entry.get('title', '')}': {e}"
            )

    def _label_target(self, entry: Dict[str, Any]):
        """Label target: the exact ratingKey, else a title search; None when gone."""
        plex_id = entry.get("plex_id")
        if plex_id is not None:
            located = self._fetch_by_rating_key(plex_id, entry.get("season_number"))
        else:
            located = self._locate_targets_uncached(
                entry.get("library_name"),
                entry.get("title"),
                year=entry.get("year"),
                is_collection=entry.get("asset_type") == "collection",
                season_number=entry.get("season_number"),
            )
        return located[0] if located else None

    def current_labels(self, entry: Dict[str, Any]) -> Optional[List[str]]:
        """Labels Plex holds now; None when the item is gone. A failed lookup raises."""
        target = self._label_target(entry)
        if target is None:
            return None
        return [label.tag for label in (getattr(target, "labels", None) or [])]

    def batch_update_labels(
        self,
        matched_entry: Dict[str, Any],
        labels_to_add: List[str],
        labels_to_remove: List[str],
        dry_run: bool = False,
    ) -> None:
        """Write labels to _label_target's item; raises if gone or a write fails."""
        title = matched_entry.get("title")
        library = matched_entry.get("library_name")
        item = self._label_target(matched_entry)
        if item is None:
            raise LookupError(f"'{title}' is no longer in Plex library '{library}'")

        if dry_run:
            for label in labels_to_add:
                self.logger.info(
                    f"[DRY RUN] Would add label '{label}' to '{title}' in '{library}'"
                )
            for label in labels_to_remove:
                self.logger.info(
                    f"[DRY RUN] Would remove label '{label}' from '{title}' "
                    f"in '{library}'"
                )
            return
        for label in labels_to_add:
            item.addLabel(label)
            self.logger.debug(f"Added label '{label}' to '{title}' in '{library}'")
        for label in labels_to_remove:
            item.removeLabel(label)
            self.logger.debug(f"Removed label '{label}' from '{title}' in '{library}'")
