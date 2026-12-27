"""Whether a row's staged poster still shows its match, and what a poster or art pick holds."""

import os
from typing import Callable, Iterable, Optional, Sequence, Set, Tuple

from backend.util.constants import parse_asset_type
from backend.util.database import ChubDB
from backend.util.database.media_cache import MediaCache
from backend.util.file_ops import source_mtime
from backend.util.helper import is_id_match_reason, is_match
from backend.util.plex_index import collection_sections

# Each scanned dir and whether it holds music; its index is its priority (bottom wins).
Drives = Sequence[Tuple[str, bool]]


def is_card(path: str) -> bool:
    """True for an episode title card, never a poster to keep."""
    folder = os.path.basename(os.path.dirname(path))
    name = os.path.splitext(os.path.basename(path))[0]
    return parse_asset_type(name, folder)[0] == "card"


def staged_from_elsewhere(
    row: dict, action_type: str, drives: Callable[[], Drives], db: ChubDB
) -> bool:
    """True when the file staged for ``row`` may not be its match's."""
    staged_from = row.get("staged_source")
    if not staged_from:
        # Staged before the upgrade: restage, which compares first. Not under move,
        # where the staged poster may be the only copy left.
        return action_type != "move"
    if staged_from == row.get("original_file"):
        return False
    picked = bool(row.get("user_confirmed"))
    # A pick is never ranked; a source still there was matched over; a card never stays.
    if picked or os.path.lexists(staged_from) or is_card(staged_from):
        return True
    # Gone (moved, deleted, renamed): kept while it matches and outranks the winner.
    wins = _still_wins(staged_from, row, drives(), db)
    if wins is None:
        # Outside every scanned dir: under move it may be the only copy left.
        return action_type != "move"
    return not wins


def kept_gone(
    row: dict, action_type: str, drives: Callable[[], Drives], db: ChubDB
) -> Optional[str]:
    """``row``'s staged file while it keeps a gone poster over the match's own."""
    staged, gone = row.get("renamed_file"), row.get("staged_source")
    if not (staged and gone and os.path.isfile(staged)):
        return None
    if gone == row.get("original_file"):
        return None
    return None if staged_from_elsewhere(row, action_type, drives, db) else staged


def _still_wins(
    gone: str, row: dict, drives: Drives, db: ChubDB
) -> Optional[bool]:
    """Whether ``gone`` matches and beats the match step's pick; None if unscanned."""
    from backend.modules.poster_renamerr import PosterRenamerr  # it imports this module

    old = _record(gone, drives)
    if old is None:
        return None
    matched, old_reason = is_match(old, dict(row))
    if not matched:
        return False
    found = PosterRenamerr.find_asset_candidate(
        row, db, is_collection=row.get("asset_type") == "collection"
    )
    if not found["candidate"]:
        return True
    pair = [(old, old_reason), (found["candidate"], found["win_reason"])]
    if row.get("asset_type") == "collection":
        pair = PosterRenamerr._own_title_first(pair, row)
        if len(pair) == 1:
            return pair[0][0] is old
    beside_id_hit = found["beside_id_hit"] or is_id_match_reason(old_reason)
    old_rank, new_rank = (
        # An id hit outranks a title poster of its priority: those are not fetched.
        PosterRenamerr._match_rank(passed, beside_id_hit)[:2]
        + (is_id_match_reason(passed[1]),)
        for passed in pair
    )
    return old_rank > new_rank


def _record(path: str, drives: Drives) -> Optional[dict]:
    """``path``'s poster cache record as its scan builds it; None outside every scan."""
    drive = _drive_of(path, drives)
    if drive is None:
        return None
    from backend.modules.poster_renamerr import build_asset_record

    priority, root, music = drive
    return build_asset_record(
        os.path.basename(path),
        os.path.dirname(path),
        priority=priority,
        music_root=root if music else None,
    )


def _drive_of(path: str, drives: Drives) -> Optional[Tuple[int, str, bool]]:
    """(priority, dir, music) of the last scanned dir holding ``path``, as cached."""
    real = os.path.realpath(path)
    found = None
    for priority, (root, music) in enumerate(drives):
        if real.startswith(os.path.realpath(root).rstrip(os.sep) + os.sep):
            found = (priority, root, music)
    return found


def source_updated(
    source: Optional[str], staged: str, recorded: Optional[float]
) -> bool:
    """Whether ``source`` changed: its mtime unlike the recorded one, if any."""
    mtime = source_mtime(source)
    if mtime is None:
        return False  # no source to stage from
    if recorded is not None:
        return float(recorded) != mtime
    # Staged before mtimes were recorded: a source written after its staged file.
    staged_mtime = source_mtime(staged)
    return staged_mtime is not None and mtime > staged_mtime


def note_source_mtime(row: dict, db: ChubDB) -> None:
    """Record a matched row's missing source mtime once it is judged current."""
    if row.get("staged_source_mtime") is not None or not row.get("matched"):
        return
    mtime = source_mtime(row.get("staged_source"))
    if mtime is not None:
        table = db.collection if row.get("asset_type") == "collection" else db.media
        table.set_staged_source_mtime(row["id"], mtime)


def plex_item(row: dict) -> str:
    """One key for the rows whose uploads reach the same Plex items."""
    if row.get("asset_type") == "collection":
        # Rows of one exact title and library kind upload to the same collections.
        kinds = collection_sections(row.get("library_type"))
        return f"collection|{kinds}|{row.get('title')}"
    return MediaCache.media_identity(row)


def picked_items(db: ChubDB) -> Set[str]:
    """The Plex item of every poster pick."""
    picks = [*db.media.get_user_confirmed(), *db.collection.get_user_confirmed()]
    return {plex_item(row) for row in picks}


def held_by_pick(row: dict, picked: Set[str]) -> bool:
    """True when ``row`` is no pick and a pick uploads to the same Plex items."""
    return not row.get("user_confirmed") and plex_item(row) in picked


def art_key(media: dict, image_type: str) -> Tuple[str, str]:
    """One key for the art of every row whose uploads reach the same Plex items."""
    if media.get("asset_type") == "collection":
        # A collection's art goes to its own library only: its row is its item.
        return f"collection|{media.get('id')}", image_type
    return MediaCache.media_identity(media), image_type


def _pick_in_plex(match: dict) -> bool:
    """True for a media row's art pick that an upload to Plex applied."""
    return bool(
        match.get("user_confirmed")
        and match.get("target_kind") == "media"
        and match.get("applied_method") == "plex"
        and match.get("match_status") == "applied"
    )


def picked_art(db: ChubDB, matches: Iterable[dict]) -> Set[Tuple[str, str]]:
    """The art key of every pick Plex already got."""
    picked = set()
    for match in filter(_pick_in_plex, matches):
        media = db.media.get_by_id(match["target_id"])
        if media:  # the pick can outlive its media row
            picked.add(art_key(media, match.get("image_type")))
    return picked


def art_held_by_pick(
    media: dict,
    image_type: str,
    match: Optional[dict],
    picked: Set[Tuple[str, str]],
) -> bool:
    """True when this art is no pick and Plex has a pick of its type for the same items."""
    if not picked or (match or {}).get("user_confirmed"):
        return False
    return art_key(media, image_type) in picked
