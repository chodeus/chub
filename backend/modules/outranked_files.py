"""Takes the user's music files that are no longer used out of Kometa's asset folder."""

import os
from collections import defaultdict
from functools import partial
from typing import Any, Dict, Iterable, List, Optional

from backend.modules.poster_staging import Drives, out_of_reach
from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.file_ops import inside, is_free, remove_placed, removing_takes


def _is_spare(row: dict, action_type: str) -> bool:
    """Whether the file that ``row``'s staged one came from is still there."""
    # Under move, one of unknown source may be the only copy.
    known = row["staged_source"] or (action_type != "move" and row["original_file"])
    return (
        bool(known)
        and os.path.isfile(known)
        and not removing_takes(row["renamed_file"], known)
    )


def _can_go_home(row: dict, drives: Drives) -> bool:
    """Whether the spot a move took ``row``'s file from is there and free; an empty one of ``drives`` may not be mounted."""
    home = row["staged_source"]
    return bool(home) and is_free(home) and not out_of_reach(home, drives)


def withdraw(
    ids: Iterable[int],
    db: ChubDB,
    config: Any,
    logger: Any,
    moved_from: Optional[Drives] = None,
) -> None:
    """Un-stage the media rows ``ids`` and take out their files that have another copy; those a move took from the drives ``moved_from`` go back there."""
    going: Dict[str, List[dict]] = defaultdict(list)
    stay = set()
    for row in filter(None, map(db.media.get_by_id, ids)):
        if not row["renamed_file"]:
            continue
        if _is_spare(row, config.action_type) or (
            moved_from is not None and _can_go_home(row, moved_from)
        ):
            going[row["renamed_file"]].append(row)
        elif os.path.isfile(row["renamed_file"]):
            stay.add(row["renamed_file"])
    root = config.destination_dir
    for placed, rows in going.items():
        own = [row["id"] for row in rows]
        if config.apply_method != "plex":  # there it goes with the run
            home = None if moved_from is None else rows[0]["staged_source"]
            recorded = partial(db.records_placed_path, own_media=own)
            remove_placed(placed, root, logger, recorded, home)
            if os.path.lexists(placed) and inside(placed, root):
                continue  # still on record: the next run tries again
        for row_id in own:
            db.media.set_renamed_file(row_id, None)
    if stay:
        logger.warning(
            f"{plural(len(stay), 'music file')} no longer used, but left in the asset folder"
            " where Kometa can still use it: CHUB found no other copy of "
            + "; ".join(sorted(stay))
        )
