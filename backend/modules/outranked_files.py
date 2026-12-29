"""Takes the user's files that an online picture goes before out of Kometa's asset folder."""

import os
from typing import Any, Iterable, List, Optional

from backend.modules.poster_staging import Drives, out_of_reach
from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.file_ops import inside, remove_placed, removing_takes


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
    return (
        bool(home)
        and not os.path.lexists(home)
        and os.path.isdir(os.path.dirname(home))
        and not out_of_reach(home, drives)
    )


def withdraw(
    ids: Iterable[int],
    db: ChubDB,
    config: Any,
    logger: Any,
    moved_from: Optional[Drives] = None,
) -> None:
    """Un-stage the media rows ``ids`` and take out their files that have another copy; those a move took from the drives ``moved_from`` go back there."""
    going: List[dict] = []
    stay = set()
    for row in filter(None, map(db.media.get_by_id, ids)):
        if not row["renamed_file"]:
            continue
        if _is_spare(row, config.action_type) or (
            moved_from is not None and _can_go_home(row, moved_from)
        ):
            going.append(row)
        elif os.path.isfile(row["renamed_file"]):
            stay.add(row["renamed_file"])
    for row in going:  # all of them first: a file that another row records stays
        db.media.set_renamed_file(row["id"], None)
    if config.apply_method == "plex":
        return  # what is staged there goes with the run
    root = config.destination_dir
    for row in going:
        placed = row["renamed_file"]
        home = None if moved_from is None else row["staged_source"]
        remove_placed(placed, root, logger, db.records_placed_path, home)
        if os.path.lexists(placed) and inside(placed, root):
            db.media.set_renamed_file(row["id"], placed)  # the next run tries again
    if stay:
        logger.warning(
            f"{plural(len(stay), 'file')} of yours left in the asset folder: CHUB found no other copy."
            " Kometa can put it back over the online picture that goes before it: "
            + "; ".join(sorted(stay))
        )
