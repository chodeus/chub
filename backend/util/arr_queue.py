"""The *arr download queue: read it whole, and judge what its stuck downloads need."""

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

from backend.util.arr import BaseARRClient, classify_queue_row
from backend.util.constants import plural
from backend.util.helper import as_list

# Bound on queue paging so a mispaginating *arr can't spin the run forever.
QUEUE_MAX_PAGES = 50
QUEUE_PAGE_SIZE = 200
# Lidarr names a protocol by its class; the other two use the plain word
TORRENT_PROTOCOLS = {"torrent", "torrentdownloadprotocol"}

# What a stuck download needs: review_download's answers
REDUNDANT = "redundant"
WAITING = "waiting"
NEEDS_YOU = "needs_you"
FAILED = "failed"

# Each file carries its own import time, which would keep one reason from matching the next
_IMPORT_TIME = re.compile(r"( already imported) at .+$")

# Every profile lists it, lowest: the *arr could not tell what the file is
_UNKNOWN_QUALITY = 0


class _Shape(NamedTuple):
    """How one *arr ties a queue row to the parts it holds (movie, episodes, tracks) and their files."""

    unit: str
    scope: str
    part: Optional[str]
    preview: str
    owner: str
    parts_path: str
    part_file: str
    files_path: str


_SHAPES = {
    "radarr": _Shape(
        unit="movie",
        scope="movieId",
        part="movieId",
        preview="movie",
        owner="movie",
        parts_path="movie/{}",
        part_file="movieFileId",
        files_path="moviefile?movieId={}",
    ),
    "sonarr": _Shape(
        unit="episode",
        scope="seriesId",
        part="episodeId",
        preview="episodes",
        owner="series",
        parts_path="episode?seriesId={}",
        part_file="episodeFileId",
        files_path="episodefile?seriesId={}",
    ),
    "lidarr": _Shape(
        unit="track",
        scope="albumId",
        part=None,  # the row names the album only, so all its tracks count
        preview="tracks",
        owner="artist",
        parts_path="track?albumId={}",
        part_file="trackFileId",
        files_path="trackfile?albumId={}",
    ),
}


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
    # Every file in a release repeats the same rejection, so collapse them.
    return list(dict.fromkeys(_IMPORT_TIME.sub(r"\1", m) for m in out))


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


def stuck_downloads(records: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """The stuck rows, one list per download: a season pack has a row per episode."""
    downloads: Dict[str, List[Dict[str, Any]]] = {}
    for row in records:
        if row.get("downloadId") and classify_queue_row(row) == "stuck":
            downloads.setdefault(str(row["downloadId"]), []).append(row)
    return list(downloads.values())


def _library_files(
    app: BaseARRClient, shape: _Shape, scopes: Set[int]
) -> Optional[Dict[int, Optional[Dict[str, Any]]]]:
    """Each part under ``scopes`` to its file record, None for no file; None when a read fails."""
    library: Dict[int, Optional[Dict[str, Any]]] = {}
    for scope in scopes:
        parts = app.make_get_request(f"{app.api_base}/{shape.parts_path.format(scope)}")
        files = app.make_get_request(f"{app.api_base}/{shape.files_path.format(scope)}")
        if isinstance(parts, dict):  # Radarr's one movie
            parts = [parts]
        if not isinstance(parts, list) or not isinstance(files, list):
            return None
        by_id = {record["id"]: record for record in files}
        library.update((p["id"], by_id.get(p.get(shape.part_file))) for p in parts)
    return library


def _current_profile(
    app: BaseARRClient, shape: _Shape, row: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """The quality profile the row's movie, series or artist has now; None when a read fails."""
    # Not the row's own copy: Sonarr and Lidarr can keep the one they first tracked the download with
    owner_id = row.get(f"{shape.owner}Id")
    owner = app.make_get_request(f"{app.api_base}/{shape.owner}/{owner_id}")
    if not isinstance(owner, dict):
        return None
    profile_id = owner.get("qualityProfileId")
    profile = app.make_get_request(f"{app.api_base}/qualityprofile/{profile_id}")
    return profile if isinstance(profile, dict) else None


def _score(profile: Dict[str, Any], formats: Any) -> Optional[int]:
    """The custom format score the profile gives; None when the *arr lists no formats field."""
    if not isinstance(formats, list):
        return None
    ids = {f["id"] for f in formats}
    return sum(i["score"] for i in profile["formatItems"] if i["format"] in ids)


def _standing(
    profile: Dict[str, Any], record: Dict[str, Any]
) -> Optional[Tuple[int, Tuple[int, int]]]:
    """(place in the profile, (real, version)); None for a quality unknown or not in the profile."""
    model = record.get("quality") or {}
    quality_id = (model.get("quality") or {}).get("id")
    if quality_id in (None, _UNKNOWN_QUALITY):
        return None
    revision = model.get("revision") or {}
    # The profile lists worst first, and the *arr ranks the qualities of one group as equal
    for place, item in enumerate(as_list(profile.get("items"))):
        members = item.get("items") or [item]
        if any((m.get("quality") or {}).get("id") == quality_id for m in members):
            return place, (revision.get("real", 0), revision.get("version", 1))
    return None


def _as_good(
    profile: Dict[str, Any], have: Dict[str, Any], offer: Dict[str, Any]
) -> bool:
    """Whether the library's file is at least as good as the offered one, by quality, revision and score."""
    ours, theirs = _standing(profile, have), _standing(profile, offer)
    if ours is None or theirs is None:
        return False
    if ours[0] != theirs[0]:
        return ours[0] > theirs[0]
    our_score, their_score = have.get("customFormatScore"), offer.get("customFormatScore")
    if our_score is None or their_score is None:
        return False
    return ours[1] >= theirs[1] and our_score >= their_score


def _describe(record: Dict[str, Any]) -> str:
    quality = ((record.get("quality") or {}).get("quality") or {}).get("name")
    return f"{quality or 'unknown quality'}, score {record.get('customFormatScore')}"


def _why_not_movable(row: Dict[str, Any], arr: str) -> Optional[str]:
    """Why CHUB can't take the download out of the queue and keep it seeding, or None."""
    if str(row.get("protocol") or "").lower() not in TORRENT_PROTOCOLS:
        return "not a torrent"
    if not row.get("downloadClientHasPostImportCategory"):
        client = row.get("downloadClient") or "its download client"
        return f"{client} has no post-import category set in {arr}"
    return None


def _why_not_covered(
    arr: str,
    shape: _Shape,
    profile: Dict[str, Any],
    library: Dict[int, Optional[Dict[str, Any]]],
    covered: Set[int],
    offers: List[Dict[str, Any]],
) -> Optional[str]:
    """Which part of the download the library lacks or holds a worse file for, or None."""
    pairs = []
    for offer in offers:
        found = offer.get(shape.preview)
        parts = [found] if isinstance(found, dict) else as_list(found)
        name = offer.get("relativePath") or offer.get("name")
        if not parts:
            return f"{name} matches no {shape.unit} in the library"
        pairs.extend((name, offer, part["id"]) for part in parts)
    needed = covered | {part_id for _name, _offer, part_id in pairs}
    elsewhere = len(needed - library.keys())
    if elsewhere:
        parts = plural(elsewhere, shape.unit)
        return f"{arr} matches {parts} of it to another edition or title"
    missing = sum(library[part_id] is None for part_id in needed)
    if missing:
        return f"the library has no file for {plural(missing, shape.unit)} of it"
    for name, offer, part_id in pairs:
        have = library[part_id]
        if not _as_good(profile, have, offer):
            return f"{name} ({_describe(offer)}) may beat your file ({_describe(have)})"
    return None


def _judge(app: BaseARRClient, rows: List[Dict[str, Any]]) -> Tuple[str, str]:
    """(REDUNDANT, NEEDS_YOU or FAILED, why), whatever the download's age."""
    row, arr = rows[0], app.instance_name
    refused = _why_not_movable(row, arr)
    if refused:
        return NEEDS_YOU, refused

    shape = _SHAPES[str(app.instance_type).lower()]
    scopes = {r.get(shape.scope) for r in rows}
    covered = {r.get(shape.part) for r in rows} if shape.part else set()
    if None in scopes | covered:
        return NEEDS_YOU, f"{arr} doesn't say which {shape.unit} it is for"
    offers = app.get_import_candidates(row["downloadId"])
    if offers is None:
        return FAILED, f"{arr} couldn't read its files"
    if not offers:
        return NEEDS_YOU, f"{arr} finds no files in it"
    library = _library_files(app, shape, scopes)
    if library is None:
        return FAILED, f"the {arr} library couldn't be read"
    profile = _current_profile(app, shape, row)
    if profile is None:
        return FAILED, f"its {arr} quality profile couldn't be read"

    # Lidarr's preview lists no formats, so its row's stand in
    offers = [
        {**o, "customFormatScore": _score(profile, o.get("customFormats", row.get("customFormats")))}
        for o in offers
    ]
    reason = _why_not_covered(
        arr, shape, profile, library, covered if shape.part else set(library), offers
    )
    if reason:
        return NEEDS_YOU, reason
    return REDUNDANT, "the library already has as good a file for all of it"


def review_download(
    app: BaseARRClient,
    rows: List[Dict[str, Any]],
    min_age_hours: int,
    now: Optional[datetime] = None,
) -> Tuple[str, str]:
    """(REDUNDANT, WAITING, NEEDS_YOU or FAILED, why) for one stuck download, read live from the *arr."""
    status, reason = _judge(app, rows)
    if status == REDUNDANT and min_age_hours > 0:
        age = queue_row_age_hours(rows[0], now)
        if age is None:
            return NEEDS_YOU, f"{app.instance_name} doesn't say when it was grabbed"
        if age < min_age_hours:
            return WAITING, f"grabbed less than {plural(min_age_hours, 'hour')} ago"
    return status, reason
