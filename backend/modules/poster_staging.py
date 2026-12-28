"""Whether a row's staged poster still shows its match, and what a poster or art pick holds."""

import os
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from backend.util.constants import parse_asset_type
from backend.util.database import ChubDB
from backend.util.database.media_cache import MediaCache
from backend.util.file_ops import source_mtime
from backend.util.helper import is_id_match_reason, is_match
from backend.util.plex_index import collection_sections
from backend.util.release_readiness import is_release_ready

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


def _oldest_first(rows: Iterable[dict]) -> List[dict]:
    """Of two picks for one Plex item, Plex shows the later one: in a dict built in this order, that one stays."""
    return sorted(rows, key=lambda row: row.get("matched_at") or "")


def picked_items(db: ChubDB) -> Dict[str, dict]:
    """The row of every poster pick, by its Plex item."""
    picks = [*db.media.get_user_confirmed(), *db.collection.get_user_confirmed()]
    return {plex_item(row): row for row in _oldest_first(picks)}


def pick_over(row: dict, picked: Dict[str, dict]) -> Optional[dict]:
    """The pick that uploads to the same Plex items as ``row``; None when there is none or ``row`` is a pick."""
    return None if row.get("user_confirmed") else picked.get(plex_item(row))


def _row_key(row: dict) -> Tuple[bool, int]:
    """Media and collection rows are numbered apart."""
    return row.get("asset_type") == "collection", row["id"]


def with_picks(rows: List[dict], picked: Dict[str, dict]) -> List[dict]:
    """``rows``, then the picks over them made on any other row, as on an instance the settings leave out."""
    own = {_row_key(row) for row in rows}
    over = {_row_key(pick): pick for row in rows if (pick := pick_over(row, picked))}
    return [*rows, *(pick for key, pick in over.items() if key not in own)]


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


# By art key, the media row a pick was made on and the picked file.
ArtPicks = Dict[Tuple[str, str], Tuple[dict, Optional[str]]]


def picked_art(db: ChubDB, matches: Iterable[dict]) -> ArtPicks:
    """Every art pick Plex already got."""
    picked = {}
    for match in _oldest_first(filter(_pick_in_plex, matches)):
        media = db.media.get_by_id(match["target_id"])
        if media:  # the pick can outlive its media row
            key = art_key(media, match.get("image_type"))
            picked[key] = media, match.get("matched_file")
    return picked


def art_for_plex(
    targets: List[dict], picked: ArtPicks, image_types: List[str], logger: Any
) -> List[Tuple[dict, List[str]]]:
    """(row, its image types) for each of ``targets`` that can be in Plex, then for the picks made on any other row of their items."""
    ready = [media for media in targets if is_release_ready(media)]
    if len(targets) > len(ready):
        logger.debug(
            f"↳ skipping {len(targets) - len(ready)} item(s): not released / no "
            "downloaded file — nothing in Plex to apply artwork to"
        )
    work = [(media, image_types) for media in ready]
    if not picked:
        return work
    own = {_row_key(media) for media in ready}
    wanted = {art_key(media, image_type) for media in ready for image_type in image_types}
    for key, (row, file) in picked.items():
        if key not in wanted or _row_key(row) in own:
            continue
        if file and os.path.exists(file):
            work.append((row, [key[1]]))
        else:
            # Its row would fall back to other art, over the pick Plex still shows.
            logger.warning(
                f"{row.get('title')}: the file picked as its {key[1]} on"
                f" {row.get('instance_name')} is gone; pick another one"
            )
    return work


def art_held_by_pick(
    media: dict,
    image_type: str,
    match: Optional[dict],
    picked: ArtPicks,
) -> bool:
    """True when this art is no pick and Plex has a pick of its type for the same items."""
    if not picked or (match or {}).get("user_confirmed"):
        return False
    return art_key(media, image_type) in picked
