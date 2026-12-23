"""Match an item Plex left unmatched, or wait for a match or refresh to land."""

import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.util.helper import extract_ids

MAX_CANDIDATES = 5
# Plex applies a match or a refresh a moment after the call returns.
GUID_WAIT_SECONDS = 15


def path_id_queries(item: Any) -> List[str]:
    """The ids in the innermost part of the item's path that names any, as match-search titles, best first for its type."""
    path = next(iter(item.locations), None) or ""
    order = ("tvdb", "tmdb", "imdb") if item.type == "show" else ("tmdb", "imdb")
    # innermost first: a film nested in another film's folder carries both ids
    for part in reversed(re.split(r"[\\/]", path)):
        tmdb, tvdb, imdb = extract_ids(part)
        ids = {"tmdb": tmdb, "tvdb": tvdb, "imdb": imdb}
        if any(ids.values()):
            return [f"{kind}-{ids[kind]}" for kind in order if ids[kind]]
    return []


def search(item: Any) -> Tuple[Optional[str], List[Any]]:
    """(query, results): the first path id Plex finds something for, else no query and Plex's own search; MAX_CANDIDATES at most."""
    for query in path_id_queries(item):
        found = item.matches(title=query, year="")
        if found:
            return query, found[:MAX_CANDIDATES]
    return None, item.matches()[:MAX_CANDIDATES]


def candidates(item: Any) -> Dict[str, Any]:
    """``search`` as the browser gets it: the query used and each result's guid, name, year and score."""
    query, found = search(item)
    return {
        "query": query,
        "candidates": [
            {"guid": r.guid, "name": r.name, "year": r.year, "score": r.score}
            for r in found
        ],
    }


def apply(item: Any, guid: str) -> bool:
    """Match ``item`` to the result ``guid`` of a fresh ``search``; False when that search does not list it."""
    chosen = next((r for r in search(item)[1] if r.guid == guid), None)
    if chosen is None:
        return False
    item.fixMatch(searchResult=chosen)
    return True


def settled_guid(
    client: Any, plex_id: Any, settled: Callable[[str], bool]
) -> Optional[str]:
    """Re-read the item until ``settled(guid)`` or a read ends past GUID_WAIT_SECONDS: its last guid, or None once Plex has no such item."""
    deadline = time.monotonic() + GUID_WAIT_SECONDS
    while True:
        item = client.item_by_key(plex_id)
        guid = item.guid if item is not None else None
        if guid is None or settled(guid) or time.monotonic() >= deadline:
            return guid
        time.sleep(1)
