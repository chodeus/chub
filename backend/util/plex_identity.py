"""The Plex item an upload reached: a re-matched or re-added item no longer shows it."""

import json
from typing import Any, Dict, Iterable, Optional, Set


def item_identity(entry: Dict[str, Any]) -> Optional[str]:
    """The index entry's "ratingKey:guid"; None when either is unknown."""
    plex_id, guid = entry.get("plex_id"), entry.get("plex_guid")
    return f"{plex_id}:{guid}" if plex_id and guid else None


def parse_items(value: Any) -> Dict[str, str]:
    """A recorded {key: identity} map; anything else reads as nothing recorded."""
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): v for k, v in parsed.items() if isinstance(v, str) and v}


def moved(recorded: Dict[str, str], current: Dict[str, Optional[str]]) -> Set[str]:
    """Keys whose known Plex item is not the one on record; nothing on record or unknown now is not moved."""
    return {
        k
        for k, identity in current.items()
        if identity and k in recorded and recorded[k] != identity
    }


def items_json(
    current: Dict[str, Optional[str]], keys: Iterable[str], recorded: Dict[str, str]
) -> Optional[str]:
    """JSON of the Plex item for each of ``keys``: the known one now, else the one on record."""
    items = {
        k: current.get(k) or recorded[k]
        for k in keys
        if current.get(k) or k in recorded
    }
    return json.dumps(items, sort_keys=True) if items else None
