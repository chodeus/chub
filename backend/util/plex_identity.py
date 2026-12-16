"""The Plex item an upload reached: a re-matched or re-added item no longer shows it."""

import json
from typing import Any, Dict, Iterable, Optional, Set


def item_identity(entry: Dict[str, Any]) -> Optional[str]:
    """The index entry's "ratingKey:guid"; None when either is unknown."""
    plex_id, guid = entry.get("plex_id"), entry.get("plex_guid")
    return f"{plex_id}:{guid}" if plex_id and guid else None


def library_key(
    entry: Dict[str, Any], instance_name: Optional[str] = None
) -> Optional[str]:
    """The entry's "instance/library"; the entry names its own instance unless one is given."""
    instance = instance_name or entry.get("instance_name")
    library = entry.get("library_name")
    return f"{instance}/{library}" if instance and library else None


def library_items(
    entries: Iterable[Dict[str, Any]], instance_name: Optional[str] = None
) -> Dict[str, Optional[str]]:
    """Each "instance/library" of ``entries`` -> the identities of every copy there; None while one is unknown."""
    copies: Dict[str, Set[Optional[str]]] = {}
    for entry in entries:
        key = library_key(entry, instance_name)
        if key:
            copies.setdefault(key, set()).add(item_identity(entry))
    return {
        k: None if None in ids else ",".join(sorted(ids)) for k, ids in copies.items()
    }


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
    """Keys now holding a known Plex item the record lacks; nothing on record or unknown now is not moved."""
    return {
        k
        for k, identity in current.items()
        if identity
        and k in recorded
        and set(identity.split(",")) - set(recorded[k].split(","))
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


def after_skip(
    current: Dict[str, Optional[str]], recorded: Dict[str, str]
) -> Optional[str]:
    """The record once a skip notes the items known now, every entry kept; None when it stays the same."""
    noted = items_json(current, set(current) | set(recorded), recorded)
    return noted if parse_items(noted) != recorded else None


def rematch_note(
    media: Dict[str, Any], keys: Iterable[str], image: str, dry_run: bool
) -> str:
    """The log line for an image uploaded again because its Plex item changed."""
    label = str(media.get("title"))
    if media.get("season_number") is not None:
        label += f" season {media['season_number']}"
    return (
        f"{'[DRY RUN] ' if dry_run else ''}'{label}' was re-matched or re-added in Plex "
        f"({', '.join(sorted(keys))}): {'would upload' if dry_run else 'uploading'} "
        f"its {image} again"
    )
