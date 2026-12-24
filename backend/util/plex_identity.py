"""Which Plex item a cached row is, and which one an upload reached."""

import json
from typing import Any, Dict, Iterable, List, Optional, Set

from backend.util.helper import json_list

# The media_cache column that holds each Plex guid kind's id.
GUID_COLUMNS = {
    "tmdb": "tmdb_id",
    "tvdb": "tvdb_id",
    "imdb": "imdb_id",
    "mbid": "musicbrainz_id",
}


def clean_id(value: Any) -> Optional[str]:
    """An id as a comparable string, None when unknown (an *arr sends 0)."""
    unknown = (None, "null", "", "None", 0, "0")
    return str(value).strip().lower() if value not in unknown else None


def row_ids(row: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """A media row's id of each Plex guid kind."""
    return {kind: clean_id(row.get(column)) for kind, column in GUID_COLUMNS.items()}


def ids_agree(
    mine: Dict[str, Optional[str]], theirs: Dict[str, Optional[str]]
) -> Optional[bool]:
    """True when an id agrees, False when each shared kind differs, None without one."""
    shared = [kind for kind, value in mine.items() if value and theirs.get(kind)]
    return any(mine[kind] == theirs[kind] for kind in shared) if shared else None


def folder_marker(row: Dict[str, Any], with_root: bool = True) -> str:
    """The "/root name/item folder/" its own Plex copy's path holds, or ""."""
    folder = row.get("folder")
    if not folder:
        return ""
    # The root's name tells a 1080p copy from a 4K one, whatever Plex's own mount.
    root_name = (row.get("root_folder") or "").rstrip("/").rsplit("/", 1)[-1]
    return f"/{root_name}/{folder}/" if root_name and with_root else f"/{folder}/"


def holds_folder(entry: Dict[str, Any], marker: str) -> bool:
    """Whether a path of the Plex row is, or is in, the folder ``marker`` names."""
    if not marker:
        return False
    # A movie row lists files; a show or artist row its folder, with no "/" last.
    return any(
        isinstance(path, str) and marker in f"{path}/"
        for path in json_list(entry.get("file_paths"))
    )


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
    """A recorded {key: identity} map ("" = item unknown); anything else reads as nothing recorded."""
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): v for k, v in parsed.items() if isinstance(v, str)}


def _legacy_names(value: Any) -> List[str]:
    """Bare library names of a record written before keys named the server."""
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return []
    return [str(v) for v in parsed] if isinstance(parsed, list) else []


def coverage(row: Dict[str, Any], holders: Dict[str, str]) -> Dict[str, str]:
    """Each "instance/library" the poster's current bytes reached -> its Plex items; a legacy name counts for its holder."""
    covered = parse_items(row.get("uploaded_items"))
    for name in _legacy_names(row.get("uploaded_libraries")):
        if name in holders:
            covered.setdefault(f"{holders[name]}/{name}", "")
    return covered


def coverage_json(
    keys: Iterable[str], current: Dict[str, Optional[str]], recorded: Dict[str, str]
) -> str:
    """uploaded_items for ``keys``: the item known now, else the one on record, else ""."""
    items = {k: current.get(k) or recorded.get(k) or "" for k in keys}
    return json.dumps(items, sort_keys=True)


def moved(recorded: Dict[str, str], current: Dict[str, Optional[str]]) -> Set[str]:
    """Keys now holding a known Plex item the record lacks; nothing known on record or now is not moved."""
    return {
        k
        for k, identity in current.items()
        if identity
        and recorded.get(k)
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
