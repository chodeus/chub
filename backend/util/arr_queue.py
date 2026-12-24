"""The *arr download queue, read whole."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.util.arr import BaseARRClient
from backend.util.helper import as_list

# Bound on queue paging so a mispaginating *arr can't spin the run forever.
QUEUE_MAX_PAGES = 50
QUEUE_PAGE_SIZE = 200


def parse_arr_datetime(value: Any) -> Optional[datetime]:
    """An *arr UTC timestamp, or None when it isn't parseable: treat that as unknown, never as old."""
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def queue_row_age_hours(
    record: Dict[str, Any], now: Optional[datetime] = None
) -> Optional[float]:
    """Hours since the *arr grabbed the release; None when it doesn't say."""
    added = parse_arr_datetime(record.get("added"))
    if added is None:
        return None
    reference = now or datetime.now(timezone.utc)
    return (reference - added).total_seconds() / 3600.0


def queue_status_messages(record: Dict[str, Any]) -> List[str]:
    """The *arr's own reasons for a queue row, flattened to plain strings."""
    out: List[str] = []
    for entry in as_list(record.get("statusMessages")):
        if not isinstance(entry, dict):
            continue
        messages = [str(m).strip() for m in as_list(entry.get("messages")) if m]
        if messages:
            out.extend(messages)
        elif entry.get("title"):
            out.append(str(entry["title"]).strip())
    # Every track in a release repeats the same rejection, so collapse them.
    return list(dict.fromkeys(out))


def read_queue(app: BaseARRClient, logger: Any) -> Optional[List[Dict[str, Any]]]:
    """Every queue row across all pages, or None when any page can't be read."""
    out: List[Dict[str, Any]] = []
    for page in range(1, QUEUE_MAX_PAGES + 1):
        try:
            queue = app.get_queue(page=page, page_size=QUEUE_PAGE_SIZE)
        except Exception as e:
            logger.warning(f"Could not read the {app.instance_name} queue ({e}).")
            return None
        # None/""/[] is a failed page, not the end of the queue: a partial read
        # would pass for the whole queue.
        if not isinstance(queue, dict):
            logger.warning(
                f"{app.instance_name} returned a {type(queue).__name__} for "
                "its queue, not the expected object."
            )
            return None
        records = queue.get("records")
        if records is not None and not isinstance(records, list):
            logger.warning(
                f"{app.instance_name} returned a non-list queue 'records' field."
            )
            return None
        # Past the end the *arrs send their last page again, under its own number
        if queue.get("page", page) != page:
            return out
        page_rows = as_list(records)
        out.extend(r for r in page_rows if isinstance(r, dict))
        # A short page is the end of the queue and doesn't depend on
        # totalRecords, which the *arrs report stale.
        if len(page_rows) < QUEUE_PAGE_SIZE:
            return out
    # Same rule as a failed page: rows past the cap were never seen.
    logger.warning(
        f"Stopped reading the {app.instance_name} queue at "
        f"{QUEUE_MAX_PAGES} pages, so none of it is used."
    )
    return None
