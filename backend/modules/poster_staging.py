"""Whether the poster staged for a row still shows that row's match."""

import os
from typing import Callable, Optional, Sequence, Tuple

from backend.util.constants import parse_asset_type
from backend.util.helper import is_id_match_reason, is_match

# Each scanned dir and whether it holds music; its index is its priority (bottom wins).
Drives = Sequence[Tuple[str, bool]]


def is_card(path: str) -> bool:
    """True for an episode title card, never a poster to keep."""
    folder = os.path.basename(os.path.dirname(path))
    name = os.path.splitext(os.path.basename(path))[0]
    return parse_asset_type(name, folder)[0] == "card"


def staged_from_elsewhere(
    row: dict, action_type: str, drives: Callable[[], Drives]
) -> bool:
    """True when the file staged for ``row`` may not be its match's."""
    staged_from = row.get("staged_source")
    if not staged_from:
        # Staged before the upgrade: restage, which compares first. Not under move,
        # where the staged poster may be the only copy left.
        return action_type != "move"
    if staged_from == row.get("original_file"):
        return False
    # A source still there was matched over; a card never stays.
    if os.path.lexists(staged_from) or is_card(staged_from):
        return True
    # Gone (moved, deleted or renamed): it stays only while it would still win.
    return not _still_wins(staged_from, row, drives())


def _still_wins(gone: str, row: dict, drives: Drives) -> bool:
    """True when ``gone`` would outrank the row's match: firm first, then priority."""
    from backend.modules.poster_renamerr import PosterRenamerr  # it imports this module

    old = _record(gone, drives)
    matched, old_reason = is_match(old, dict(row)) if old else (False, "")
    new = _record(row.get("original_file"), drives)
    if not (matched and new):
        return matched
    # The match step's own verdict on the new match, read from its row.
    ranked = ((old, old_reason), (new, row.get("match_reason") or ""))
    beside_id_hit = any(is_id_match_reason(reason) for _poster, reason in ranked)
    old_rank, new_rank = (
        PosterRenamerr._match_rank(passed, beside_id_hit)[:2] for passed in ranked
    )
    return old_rank > new_rank


def _record(path: Optional[str], drives: Drives) -> Optional[dict]:
    """``path``'s poster cache record as its scan builds it; None outside every scan."""
    drive = _drive_of(path, drives) if path else None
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


def source_mtime(path: Optional[str]) -> Optional[float]:
    """``path``'s mtime, None when it cannot be read."""
    try:
        return os.path.getmtime(path) if path else None
    except OSError:
        return None


def source_updated(
    source: Optional[str], staged: str, recorded: Optional[float]
) -> bool:
    """True when ``source`` changed since it was staged to ``staged``."""
    mtime = source_mtime(source)
    if mtime is None:
        return False  # no source to stage from
    if recorded is not None:
        return float(recorded) != mtime
    # Staged before mtimes were recorded: a source written after its staged file.
    staged_mtime = source_mtime(staged)
    return staged_mtime is not None and mtime > staged_mtime
