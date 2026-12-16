"""The Plex item an upload reached: a re-matched or re-added item no longer shows it."""

import json
from typing import Any, Dict, Optional, Set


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


def moved(recorded: Dict[str, str], current: Dict[str, str]) -> Set[str]:
    """Keys whose Plex item is not the one on record; a key with nothing on record is not moved."""
    return {
        k
        for k, identity in current.items()
        if k in recorded and recorded[k] != identity
    }
