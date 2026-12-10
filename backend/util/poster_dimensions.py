"""Poster sizes for the low-resolution report: only new or changed files are read."""

import os
import stat
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional, Tuple

_READ_WORKERS = 8
_CHUNK = 500


def _read_size(path: str, logger: Any) -> Tuple[Optional[int], Optional[int]]:
    """Return the image header's (width, height), or (None, None) if unreadable."""
    from PIL import Image

    try:
        with Image.open(path) as img:
            return img.size
    except Exception as e:
        logger.debug(f"Could not read the size of {path}: {e}")
        return None, None


def refresh_poster_dimensions(
    db: Any, logger: Any, is_cancelled: Callable[[], bool]
) -> int:
    """Store sizes of new or changed poster files and copy them onto poster_cache."""
    stale, unreadable = [], []
    for path, known in db.poster.dimension_keys().items():
        try:
            st = os.stat(path)
        except FileNotFoundError:
            continue  # removed since the merge; the next merge drops its row
        except OSError as e:
            logger.debug(f"Could not read the size of {path}: {e}")
            unreadable.append(path)
            continue
        if stat.S_ISREG(st.st_mode) and (st.st_size, st.st_mtime_ns) != known:
            stale.append((path, st.st_size, st.st_mtime_ns))
    if stale:
        logger.info(f"Reading sizes of {len(stale)} new or changed poster file(s)")

    read = 0
    with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
        for start in range(0, len(stale), _CHUNK):
            if is_cancelled():
                break
            chunk = stale[start : start + _CHUNK]
            sizes = list(pool.map(lambda row: _read_size(row[0], logger), chunk))
            db.poster.save_dimensions(
                [(*row, *size) for row, size in zip(chunk, sizes)]
            )
            read += len(chunk)
            unreadable += [row[0] for row, size in zip(chunk, sizes) if size[0] is None]
    db.poster.apply_dimensions()

    if unreadable:
        logger.warning(
            f"{len(unreadable)} poster file(s) could not be read as images and are "
            f"left out of the low-resolution report; first: {unreadable[0]}"
        )
    if read < len(stale):
        logger.info(f"Poster sizes: cancelled after {read} of {len(stale)} file(s)")
    return read
