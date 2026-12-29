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


def _can_go_home(rows: List[dict], drives: Drives) -> bool:
    """Whether the spots a move took the file of ``rows`` from are there and free; an empty one of ``drives`` may not be mounted."""
    homes = {row["staged_source"] for row in rows}
    return all(
        home and is_free(home) and not out_of_reach(home, drives) for home in homes
    )


def withdraw(
    ids: Iterable[int],
    db: ChubDB,
    config: Any,
    logger: Any,
    moved_from: Optional[Drives] = None,
) -> None:
    """Un-stage the media rows ``ids`` and take out their files that have another copy; those a move took from the drives ``moved_from`` go back there."""
    staged: Dict[str, List[dict]] = defaultdict(list)
    for row in filter(None, map(db.media.get_by_id, ids)):
        if row["renamed_file"]:
            staged[row["renamed_file"]].append(row)
    root = config.destination_dir
    stay = []
    for placed, rows in staged.items():
        # Those for which this may be the only copy.
        sole = [row for row in rows if not _is_spare(row, config.action_type)]
        if sole and (moved_from is None or not _can_go_home(sole, moved_from)):
            if os.path.isfile(placed):
                stay.append(placed)
            continue
        own = [row["id"] for row in rows]
        if config.apply_method != "plex":  # there it goes with the run
            home = sole[0]["staged_source"] if sole else None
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
