"""Which artists and albums have no good picture in Plex, for Unmatched Assets."""

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Set

from backend.modules.music_uploader import (
    LOCAL,
    SHOWS_NONE,
    SHOWS_POOR,
    item_key,
)
from backend.util.config import MUSIC_SOURCES, ChubConfig
from backend.util.music_art import key_is_set
from backend.util.upload_posters import upload_enabled_instances

_LACKS = {
    SHOWS_NONE: "No picture in Plex",
    SHOWS_POOR: "The picture in Plex is from Last.fm",
}


def _servers(config: ChubConfig) -> Set[str]:
    """The Plex servers that get online pictures; not one with every library off."""
    scope, plex = config.poster_renamerr.plex_scope, config.instances.plex
    return {
        name
        for name in upload_enabled_instances(scope, plex)
        if getattr(plex.get(name), "enabled_libraries", None) != []
    }


def _online_kinds(config: ChubConfig) -> Set[str]:
    """The kinds, "artist" and "album", with an online source that can be asked."""
    return {
        kind
        for kind in MUSIC_SOURCES
        for source in getattr(config.poster_renamerr, f"{kind}_sources")
        if source != LOCAL and key_is_set(config, source)
    }


def music_gaps(
    config: ChubConfig,
    media: Iterable[Dict[str, Any]],
    records: List[Dict[str, Any]],
) -> Dict[int, str]:
    """What each artist and album of an online kind lacks, "" for nothing, by row id; not in it: one that no run has seen in Plex."""
    servers, posters = _servers(config), config.poster_renamerr
    shown: Dict[str, Set[str]] = defaultdict(set)
    for record in records:
        if record["instance_name"] in servers:
            shown[record["musicbrainz_id"]].add(record["state"])
    kinds = _online_kinds(config)
    gaps = {}
    for row in media:
        kind = row["asset_type"]
        if kind not in kinds:
            continue
        own = LOCAL in getattr(posters, f"{kind}_sources") or row.get("user_confirmed")
        states = shown.get(item_key(row)[1])
        if row.get("picked_url") or (row.get("matched") and own):
            gaps[row["id"]] = ""
        elif states:
            gaps[row["id"]] = next(
                (why for s, why in _LACKS.items() if s in states), ""
            )
    return gaps
