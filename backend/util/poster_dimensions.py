"""Poster sizes for the low-resolution report: only new or changed files are read."""

import os
import stat
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, List, Optional, Tuple, Union

_READ_WORKERS = 8
_CHUNK = 500


def _read_size(path: str) -> Union[Tuple[int, int], Exception]:
    """Return the image header's (width, height), or the error that stopped it."""
    from PIL import Image

    try:
        with Image.open(path) as img:
            return img.size
    except Exception as e:
        return e


def _changed_files(db: Any, logger: Any, under: Optional[str]) -> Tuple[list, list]:
    """Return (new or changed (path, size, mtime) rows, (path, error) stat failures)."""
    stale, failed = [], []
    for path, known in db.poster.dimension_keys(under).items():
        try:
            st = os.stat(path)
        except FileNotFoundError:
            continue  # removed since the merge; the next merge drops its row
        except OSError as e:
            logger.debug(f"Could not read the size of {path}: {e}")
            failed.append((path, e))
            continue
        if stat.S_ISREG(st.st_mode) and (st.st_size, st.st_mtime_ns) != known:
            stale.append((path, st.st_size, st.st_mtime_ns))
    return stale, failed


def _rows_to_save(
    chunk: list, results: list, not_images: List[str], failed: list, logger: Any
) -> list:
    """Rows to store: sizes, None for a non-image, no key for an I/O failure."""
    rows = []
    for (path, size, mtime), res in zip(chunk, results):
        if isinstance(res, tuple):
            rows.append((path, size, mtime, *res))
            continue
        logger.debug(f"Could not read the size of {path}: {res}")
        # Pillow's decoder errors carry no errno; permission and I/O errors do.
        if isinstance(res, OSError) and res.errno is not None:
            rows.append((path, None, None, None, None))  # no key: read again next run
            failed.append((path, res))
        else:
            rows.append((path, size, mtime, None, None))
            not_images.append(path)
    return rows


def _warn(logger: Any, not_images: List[str], failed: list) -> None:
    """One warning per cause, naming the count and the first file."""
    if not_images:
        logger.warning(
            f"{len(not_images)} poster file(s) are not readable images and are "
            f"left out of the low-resolution report; first: {not_images[0]}"
        )
    if failed:
        path, err = failed[0]
        logger.warning(
            f"{len(failed)} poster file(s) could not be opened and are left out of "
            f"the low-resolution report until a run can read them; first: {path} "
            f"({getattr(err, 'strerror', None) or err})"
        )


def refresh_poster_dimensions(
    db: Any,
    logger: Any,
    is_cancelled: Callable[[], bool],
    under: Optional[str] = None,
) -> int:
    """Store sizes of new or changed poster files (under `under`) onto poster_cache."""
    stale, failed = _changed_files(db, logger, under)
    db.poster.save_dimensions([(path, None, None, None, None) for path, _ in failed])
    if stale:
        logger.info(f"Reading sizes of {len(stale)} new or changed poster file(s)")

    read, not_images = 0, []
    with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
        for start in range(0, len(stale), _CHUNK):
            if is_cancelled():
                break
            chunk = stale[start : start + _CHUNK]
            results = list(pool.map(_read_size, (row[0] for row in chunk)))
            db.poster.save_dimensions(
                _rows_to_save(chunk, results, not_images, failed, logger)
            )
            read += len(chunk)
    db.poster.apply_dimensions()

    _warn(logger, not_images, failed)
    if read < len(stale):
        logger.info(f"Poster sizes: cancelled after {read} of {len(stale)} file(s)")
    return read
