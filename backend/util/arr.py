import html
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import requests
from unidecode import unidecode
from urllib3.exceptions import ReadTimeoutError

from backend.util.constants import year_regex
from backend.util.helper import extract_year
from backend.util.normalization import normalize_titles
from backend.util.public_error import PublicError

logging.getLogger("requests").setLevel(logging.WARNING)

# wait_for_command_result outcomes.
COMMAND_COMPLETED = "completed"
COMMAND_FAILED = "failed"
COMMAND_TIMEOUT = "timeout"
COMMAND_UNREACHABLE = "unreachable"

def _positive_int_env(name: str, default: int) -> int:
    """Polling budget from env. Must not raise — this runs at import time, so a
    typo like `30m` would otherwise take down every importer of this module."""
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


COMMAND_POLL_SECONDS = 5
# Keep queue and run budgets separate: *arr serialises searches, and runs can be long.
COMMAND_QUEUE_TIMEOUT_SECONDS = _positive_int_env("ARR_COMMAND_QUEUE_TIMEOUT", 3600)
COMMAND_RUN_TIMEOUT_SECONDS = _positive_int_env("ARR_COMMAND_RUN_TIMEOUT", 3600)
COMMAND_MAX_POLL_ERRORS = 12
COMMAND_TERMINAL_FAILURES = ("failed", "aborted", "cancelled", "orphaned")
# Past 6 parallel reads Sonarr and Lidarr answer no faster and use more CPU (measured)
ARR_READ_THREADS = 6
# TrackedDownloadState values meaning the *arr is done with a queue row — nothing
# left to report or act on. Union of the Lidarr and Sonarr enums, which differ.
QUEUE_STATES_DONE = {"imported", "ignored"}
# States a download will not leave without someone intervening.
QUEUE_STATES_STUCK = {
    "downloadfailed",
    "downloadfailedpending",
    "failed",
    "failedpending",
    "importblocked",
    "importfailed",
}


def arr_api_version(service: Optional[str]) -> str:
    """API version path segment for an ARR service — Lidarr is still on v1."""
    return "v1" if (service or "").lower() == "lidarr" else "v3"


def relative_to(path: str, folder: str) -> str:
    """`path` relative to `folder` when it lies inside it, with no leading slash."""
    prefix = folder.rstrip("/") + "/"
    return (path[len(prefix) :] if path.startswith(prefix) else path).lstrip("/")


def classify_queue_row(record: Dict[str, Any]) -> str:
    """``done`` | ``stuck`` | ``pending`` for one *arr queue record."""
    state = str(record.get("trackedDownloadState") or "").strip().lower()
    if state in QUEUE_STATES_DONE:
        return "done"
    if state in QUEUE_STATES_STUCK:
        return "stuck"
    status = str(record.get("trackedDownloadStatus") or "").strip().lower()
    queue_status = str(record.get("status") or "").strip().lower()
    # Enum-drift guard: a finished download the *arr flags warning/error is stuck
    # even when its state name isn't one of the two sets above.
    if status in {"warning", "error"} and queue_status == "completed":
        return "stuck"
    return "pending"


# Custom exception types for specific error categories
class ARRConnectionError(PublicError):
    """Raised when cannot connect to ARR instance"""

    public = "could not connect"


class ARRAuthenticationError(PublicError):
    """Raised when API key is invalid or unauthorized"""

    public = "unauthorized: check the API key"


class ARRRateLimitError(PublicError):
    """Raised when rate limited by ARR API.

    Optionally carries the server's Retry-After delay (seconds) so the
    retry loop can honor it instead of using its own backoff.
    """

    public = "rate limited"

    def __init__(self, message: str, retry_after: Optional[float] = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ARRTemporaryError(PublicError):
    """Raised for temporary failures that should be retried"""

    public = "temporary error on the instance"


class ARRPermanentError(PublicError):
    """Raised for permanent failures that should not be retried"""

    public = "the instance rejected the request"


@dataclass
class RetryConfig:
    """Configuration for retry behavior"""

    max_attempts: int = 5
    base_delay: float = 1.0
    max_delay: float = 60.0
    exponential_base: float = 2.0
    jitter: bool = True


def _connection_dropped(exception: Exception) -> bool:
    """A connection not made, or broken off: never a timeout or certificate error."""
    if isinstance(exception, requests.exceptions.ChunkedEncodingError):
        return True
    if not isinstance(exception, requests.exceptions.ConnectionError):
        return False
    # requests raises an answer that stalled part-way as a plain ConnectionError
    if exception.args and isinstance(exception.args[0], ReadTimeoutError):
        return False
    return not isinstance(
        exception, (requests.exceptions.Timeout, requests.exceptions.SSLError)
    )


class RetryHandler:
    """Handles exponential backoff retry logic with jitter"""

    def __init__(self, config: RetryConfig = None):
        self.config = config or RetryConfig()

    def calculate_delay(self, attempt: int) -> float:
        """Calculate delay for given attempt with exponential backoff and jitter"""
        delay = min(
            self.config.base_delay * (self.config.exponential_base**attempt),
            self.config.max_delay,
        )

        if self.config.jitter:
            import random

            delay *= 0.5 + 0.5 * random.random()  # Add 0-50% jitter

        return delay

    def should_retry(
        self, attempt: int, exception: Exception, method: str = "GET"
    ) -> bool:
        """Determine if we should retry based on attempt count and exception type"""
        # attempt counts from 0: the last one has nothing left to retry
        if attempt + 1 >= self.config.max_attempts:
            return False

        # A write that got a server error may already have been applied, so only a 429 retries it
        if method.upper() != "GET" and not isinstance(exception, ARRRateLimitError):
            return False

        # Don't retry permanent errors
        if isinstance(exception, (ARRAuthenticationError, ARRPermanentError)):
            return False

        # Retry temporary errors and connection issues
        if isinstance(
            exception, (ARRTemporaryError, ARRConnectionError, ARRRateLimitError)
        ):
            return True

        # A connection not made or broken off (an *arr restarting); not a timeout, which
        # already waited 10-60 s, nor a certificate error, which a retry cannot fix.
        return _connection_dropped(exception)


@contextmanager
def database_transaction(db_connection):
    """Context manager for database transactions with automatic rollback"""
    transaction = db_connection.begin()
    try:
        yield transaction
        transaction.commit()
    except Exception:
        transaction.rollback()
        raise
    finally:
        if hasattr(transaction, "close"):
            transaction.close()


class BaseARRClient:
    # The command rename_folders queues; each client names its own
    FOLDER_MOVE_COMMAND: Optional[str] = None
    # The command rename_files queues, and the key a rename preview entry gives its file id under
    RENAME_FILES_COMMAND = "RenameFiles"
    PREVIEW_FILE_ID: Optional[str] = None
    # The key /parse gives a parsed file name under; None where the parser reads only release titles (Lidarr)
    PARSE_INFO: Optional[str] = None
    # Commands that save an item's path or file records without waiting for disk access
    REFRESH_COMMANDS: Sequence[str] = ()
    # The endpoint and query field that list one item's file records; RenameFiles names the item in that field too
    FILE_RECORDS: Optional[Tuple[str, str]] = None
    # The bulk editor endpoint and its id field, for tag changes
    TAG_EDITOR: Optional[Tuple[str, str]] = None
    """Improved base class with better error handling"""

    api_version = "v3"  # Override in subclasses (e.g. LidarrClient uses "v1")

    # History event ids the completed-upgrade report reads. The same int means
    # different events per *arr, so subclasses MUST override all four. Ints
    # only: Lidarr rejects the string event names Radarr/Sonarr accept.
    history_import_event: Optional[int] = None
    history_upgrade_delete_event: Optional[int] = None
    history_failed_event: Optional[int] = None
    # Record field pairing an import to the delete it replaced.
    upgrade_pair_field: Optional[str] = None

    def __init__(self, url: str, api: str, logger: Any) -> None:
        self.logger = logger
        self.url = url.rstrip("/")
        self.api = api
        self.retry_handler = RetryHandler()
        self.session = None
        self.connect_status = False

        self.headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Api-Key": api,
        }
        self.max_retries = 5
        self.timeout = 60
        self.instance_type = None
        self.instance_name = None
        self.app_name = None
        self.app_version = None

        # Initialize with specific error handling
        try:
            self._initialize_session()
            self._verify_connection()
        except ARRAuthenticationError as e:
            self.logger.error(f"Authentication failed for {url}: {e}")
            raise
        except ARRConnectionError as e:
            self.logger.error(f"Connection failed for {url}: {e}")
            raise
        except Exception as e:
            self.logger.error(f"Unexpected error during initialization: {e}")
            raise ARRConnectionError(f"Failed to initialize ARR client: {e}")

    @property
    def api_base(self) -> str:
        """Base URL for API endpoints, respects per-client api_version."""
        return f"{self.url}/api/{self.api_version}"

    def is_connected(self) -> bool:
        """
        Returns True if client is connected to ARR instance, else False.
        """
        return self.connect_status

    def get_root_folders(self) -> Optional[List[Dict[str, Any]]]:
        """
        Get configured root folders from the ARR instance.

        Returns:
            Optional[List[Dict[str, Any]]]: List of root folder entries with 'path' keys.
        """
        endpoint = f"{self.api_base}/rootfolder"
        return self.make_get_request(endpoint)

    def get_health(self) -> Optional[List[Dict[str, Any]]]:
        """
        Get the health status of the ARR instance.

        Returns:
            Optional[List[Dict[str, Any]]]: List of health check entries.
        """
        endpoint = f"{self.api_base}/health"
        return self.make_get_request(endpoint)

    def get_command_state(self, command_id: int) -> Optional[Dict[str, Any]]:
        """The command's resource, or None when it is gone or unreadable."""
        # Not make_get_request: a poll's failed read is a WARNING, not a notification.
        endpoint = f"{self.api_base}/command/{command_id}"
        try:
            response = self.session.get(
                endpoint, timeout=getattr(self.session, "timeout", self.timeout)
            )
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as e:
            self.logger.warning(f"Could not read command {command_id}: {e}")
            return None
        return body if isinstance(body, dict) else None

    def wait_for_command_result(self, command_id: int, label: str = "") -> str:
        """Poll `command_id` until it settles. Returns one of COMMAND_COMPLETED,
        COMMAND_FAILED, COMMAND_TIMEOUT, COMMAND_UNREACHABLE.

        Queue time is budgeted separately from run time: the *arr runs search
        commands one at a time, so a command can sit queued far longer than it
        takes to run. Charging that wait to a single wall-clock budget made
        searches that later succeeded get reported as failures."""
        endpoint = f"{self.api_base}/command/{command_id}"
        tag = f"[{label}] " if label else ""
        who = self.instance_name or "instance"
        started_at = time.monotonic()
        queue_deadline = started_at + COMMAND_QUEUE_TIMEOUT_SECONDS
        run_deadline: Optional[float] = None
        consecutive_errors = 0
        last_status: Optional[str] = None

        while True:
            response = self.make_get_request(endpoint)

            # Not just None: make_get_request falls back to response.text when a
            # 200 body isn't JSON (a proxy's HTML page), and .get() on a str
            # would escape this loop and abort the whole search run.
            if not isinstance(response, dict):
                consecutive_errors += 1
                if consecutive_errors >= COMMAND_MAX_POLL_ERRORS:
                    self.logger.error(
                        f"{tag}Command {command_id}: {who} unreachable for "
                        f"{consecutive_errors} consecutive polls — giving up."
                    )
                    return COMMAND_UNREACHABLE
            else:
                consecutive_errors = 0
                status = response.get("status")

                if status == "completed":
                    self.logger.debug(
                        f"{tag}Command {command_id} completed in "
                        f"{int(time.monotonic() - started_at)}s."
                    )
                    return COMMAND_COMPLETED
                if status in COMMAND_TERMINAL_FAILURES:
                    self.logger.warning(
                        f"{tag}Command {command_id} reported '{status}' by {who}."
                    )
                    return COMMAND_FAILED

                if status != last_status:
                    if last_status == "queued" and run_deadline is None:
                        self.logger.info(
                            f"{tag}Command {command_id} started on {who} after "
                            f"{int(time.monotonic() - started_at)}s queued."
                        )
                    last_status = status
                # Anything past "queued" is executing — start the run budget.
                if run_deadline is None and status and status != "queued":
                    run_deadline = time.monotonic() + COMMAND_RUN_TIMEOUT_SECONDS

            now = time.monotonic()
            if run_deadline is None and now >= queue_deadline:
                self.logger.error(
                    f"{tag}Command {command_id} still QUEUED on {who} after "
                    f"{COMMAND_QUEUE_TIMEOUT_SECONDS // 60} min — it has not started "
                    "yet, so the search is being left for the next run."
                )
                return COMMAND_TIMEOUT
            if run_deadline is not None and now >= run_deadline:
                self.logger.error(
                    f"{tag}Command {command_id} still running on {who} after "
                    f"{COMMAND_RUN_TIMEOUT_SECONDS // 60} min — giving up waiting."
                )
                return COMMAND_TIMEOUT

            time.sleep(COMMAND_POLL_SECONDS)

    def wait_for_command(self, command_id: int) -> bool:
        """True only when the command reached 'completed'."""
        return self.wait_for_command_result(command_id) == COMMAND_COMPLETED

    def count_queued_commands(self, names: Sequence[str]) -> Optional[int]:
        """How many of `names` are queued/running right now. Used as a readiness
        gate so a run doesn't pile more searches onto a backed-up *arr.

        Returns None when the command list can't be read — 0 is reserved for a
        genuinely empty list, so callers must treat None as "not ready" rather
        than launching searches into an unknown state."""
        commands = self._commands(names)
        if commands is None:
            return None
        return sum(1 for c in commands if c.get("status") in ("queued", "started"))

    def _commands(self, names: Sequence[str]) -> Optional[List[Dict[str, Any]]]:
        """The listed commands named in `names`, or None when the list can't be read."""
        response = self.make_get_request(f"{self.api_base}/command")
        if not isinstance(response, list):
            self.logger.warning(
                f"Could not read the command list from "
                f"{self.instance_name or 'instance'} — treating it as not ready."
            )
            return None
        wanted = {n.lower() for n in names}
        return [
            c
            for c in response
            if isinstance(c, dict) and str(c.get("name", "")).lower() in wanted
        ]

    def command_ids(self, name: Optional[str]) -> Optional[Set[int]]:
        """IDs of the `name` commands listed now, so a wait can tell this run's from earlier ones."""
        commands = self._commands([name])
        return None if commands is None else {c.get("id") for c in commands}

    def wait_for_commands_to_finish(
        self,
        names: Sequence[str],
        label: str = "",
        ignore_ids: Optional[Set[int]] = None,
        require_success: bool = True,
    ) -> bool:
        """Poll until none of `names` is queued or running, skipping `ignore_ids`. False on a timeout, an unreadable command list or (with `require_success`) a failure."""
        tag = f"[{label}] " if label else ""
        who = self.instance_name or "instance"
        deadline = time.monotonic() + COMMAND_RUN_TIMEOUT_SECONDS
        unreadable = 0
        failed: Dict[Any, Dict[str, Any]] = {}

        while True:
            commands = self._commands(names)
            current = (
                None
                if commands is None
                else [c for c in commands if c.get("id") not in (ignore_ids or set())]
            )
            if current is not None:
                # The *arr drops a command from the list 5 min after it ends, so keep each failure as it shows up
                failed.update(
                    (c.get("id"), c)
                    for c in current
                    if c.get("status") in COMMAND_TERMINAL_FAILURES
                )
            if current is not None and not any(
                c.get("status") in ("queued", "started") for c in current
            ):
                if failed and require_success:
                    first = next(iter(failed.values()))
                    self.logger.warning(
                        f"{tag}{first.get('name')} on {who} ended '{first.get('status')}'."
                    )
                    return False
                return True
            unreadable = unreadable + 1 if commands is None else 0
            if unreadable >= COMMAND_MAX_POLL_ERRORS:
                self.logger.error(
                    f"{tag}Could not read {who}'s command list {unreadable} times in a row — giving up waiting."
                )
                return False
            if time.monotonic() >= deadline:
                self.logger.error(
                    f"{tag}{', '.join(names)} still running on {who} after "
                    f"{COMMAND_RUN_TIMEOUT_SECONDS // 60} min — giving up waiting."
                )
                return False
            time.sleep(COMMAND_POLL_SECONDS)

    def wait_for_refreshes(self, label: str = "") -> bool:
        """Poll until no refresh or rescan is queued or running, however each one ended."""
        return self.wait_for_commands_to_finish(
            self.REFRESH_COMMANDS, label, require_success=False
        )

    def refresh_and_wait(self, media_ids: List[int]) -> bool:
        """Refresh `media_ids`; True only when the refresh completed."""
        response = self.refresh_items(media_ids)
        return bool(
            isinstance(response, dict)
            and "id" in response
            and self.wait_for_command(response["id"])
        )

    def rename_files(self, media_id: int, file_ids: List[int]) -> Any:
        """Queue RenameFiles for one item's `file_ids`."""
        payload = {
            "name": self.RENAME_FILES_COMMAND,
            self.FILE_RECORDS[1]: media_id,
            "files": file_ids,
        }
        self.logger.debug(f"Rename payload: {payload}")
        return self.make_post_request(f"{self.api_base}/command", json=payload)

    def _read_or_none(
        self,
        endpoint: str,
        params: Optional[dict] = None,
        threadsafe: bool = False,
        missing: Any = None,
    ) -> Any:
        """GET `endpoint`; `missing` when the *arr says it isn't there (404), None when it can't be read."""
        try:
            return self._requester(threadsafe)(
                endpoint, headers=self.headers, params=params
            )
        except ARRPermanentError:
            return missing
        except ARRAuthenticationError:
            return None

    def get_media_files(
        self, folder: str, threadsafe: bool = False
    ) -> Optional[Set[str]]:
        """The media files the *arr sees under `folder`, relative to it; None when unreadable."""
        endpoint = f"{self.api_base}/filesystem/mediafiles"
        response = self._read_or_none(
            endpoint, params={"path": folder}, threadsafe=threadsafe, missing=[]
        )
        if not isinstance(response, list):
            return None
        # Radarr and Sonarr give relativePath; Lidarr gives only the full path
        names = (
            relative_to(f.get("relativePath") or f.get("path") or "", folder)
            for f in response
            if isinstance(f, dict)
        )
        return {name for name in names if name}

    def list_folders(self, path: str) -> Optional[Set[str]]:
        """The names of the folders directly inside `path`; None when unreadable."""
        endpoint = f"{self.api_base}/filesystem"
        response = self._read_or_none(endpoint, params={"path": path.rstrip("/") + "/"})
        directories = (
            response.get("directories") if isinstance(response, dict) else None
        )
        if not isinstance(directories, list):
            return None
        return {
            d["name"]
            for d in directories
            if isinstance(d, dict) and isinstance(d.get("name"), str)
        }

    def get_file_records(
        self, media_id: int, folder: str, threadsafe: bool = False
    ) -> Optional[Dict[int, str]]:
        """The *arr's file records for `media_id` as {file id: path relative to `folder`}; None when unreadable."""
        endpoint, field = self.FILE_RECORDS
        response = self._read_or_none(
            f"{self.api_base}/{endpoint}",
            params={field: media_id},
            threadsafe=threadsafe,
            missing=[],
        )
        if not isinstance(response, list):
            return None
        return {
            r["id"]: relative_to(r.get("relativePath") or r.get("path") or "", folder)
            for r in response
            if isinstance(r, dict) and "id" in r
        }

    def get_files_by_item(
        self, media_ids: List[int]
    ) -> Dict[int, Optional[List[Dict[str, Any]]]]:
        """Each item's full file records, read in parallel; None marks a failed read."""
        endpoint, field = self.FILE_RECORDS
        failed_in_a_row: List[int] = []

        def read(media_id: int) -> Optional[List[Dict[str, Any]]]:
            if len(failed_in_a_row) >= 3:  # the *arr is down: don't retry for every item
                return None
            records = self._read_or_none(
                f"{self.api_base}/{endpoint}",
                params={field: media_id},
                threadsafe=True,
                missing=[],
            )
            if not isinstance(records, list):
                failed_in_a_row.append(media_id)
                return None
            failed_in_a_row.clear()
            return records

        with ThreadPoolExecutor(max_workers=ARR_READ_THREADS) as pool:
            return dict(zip(media_ids, pool.map(read, media_ids)))

    def parse_name(
        self, name: str, threadsafe: bool = False
    ) -> Optional[Dict[str, Any]]:
        """What the arr's parser reads from the file `name`: {} when nothing (always on Lidarr), None when unreadable."""
        if not self.PARSE_INFO:
            return {}
        response = self._read_or_none(
            f"{self.api_base}/parse", params={"title": name}, threadsafe=threadsafe
        )
        if not isinstance(response, dict):
            return None
        info = response.get(self.PARSE_INFO)
        if info is None:
            return {}
        return info if isinstance(info, dict) else None

    def create_tag(self, tag: str) -> int:
        """
        Create a new tag.

        Args:
            tag (str): Tag label.
        Returns:
            int: Created tag ID.
        """
        payload = {"label": tag}
        self.logger.debug(f"Create tag payload: {payload}")
        endpoint = f"{self.api_base}/tag"
        response = self.make_post_request(endpoint, json=payload)
        # _request_with_retries returns None on a failed/unreachable request.
        # Raise a clear, catchable error instead of letting response["id"] blow
        # up with a confusing 'NoneType' is not subscriptable.
        if not isinstance(response, dict) or "id" not in response:
            raise RuntimeError(
                f"Failed to create tag '{tag}' on {self.api_base}: "
                f"no valid response from the ARR instance (unreachable?)."
            )
        return response["id"]

    def get_instance_name(self) -> Optional[str]:
        """Name, or None if unnamed or its status check fails; a rejected key raises."""
        try:
            status = self._get_system_status_with_retry()
        except ARRConnectionError:
            return None
        return status.get("instanceName") if status else None

    def get_system_status(self) -> Optional[Dict[str, Any]]:
        """
        Get ARR system status.

        Returns:
            Optional[Dict[str, Any]]: System status.
        """
        endpoint = f"{self.api_base}/system/status"
        return self.make_get_request(endpoint)

    def make_get_request(
        self,
        endpoint: str,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[dict] = None,
    ) -> Any:
        """
        Make a GET request to endpoint.

        Args:
            endpoint (str): API endpoint.
            headers (Optional[Dict[str, str]]): Headers.
            params (Optional[dict]): Query parameters.
        Returns:
            Any: Response or JSON.
        """
        return self._request_with_retries(
            "GET", endpoint, headers=headers, params=params
        )

    def make_post_request(
        self, endpoint: str, headers: Optional[Dict[str, str]] = None, json: Any = None
    ) -> Any:
        """
        Make a POST request to endpoint.

        Args:
            endpoint (str): API endpoint.
            headers (Optional[Dict[str, str]]): Headers.
            json (Any): JSON payload.
        Returns:
            Any: Response or JSON.
        """
        return self._request_with_retries("POST", endpoint, headers=headers, json=json)

    def make_put_request(
        self, endpoint: str, headers: Optional[Dict[str, str]] = None, json: Any = None
    ) -> Any:
        """
        Make a PUT request to endpoint.

        Args:
            endpoint (str): API endpoint.
            headers (Optional[Dict[str, str]]): Headers.
            json (Any): JSON payload.
        Returns:
            Any: Response or JSON.
        """
        return self._request_with_retries("PUT", endpoint, headers=headers, json=json)

    def make_delete_request(
        self, endpoint: str, json: Any = None, params: dict = None
    ) -> Any:
        """
        Make a DELETE request to endpoint.

        Args:
            endpoint (str): API endpoint.
            json (Any): JSON payload.
            params (dict): Query parameters.
        Returns:
            Any: Response or JSON.
        """
        return self._request_with_retries("DELETE", endpoint, json=json, params=params)

    def make_get_request_threadsafe(
        self,
        endpoint: str,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[dict] = None,
    ) -> Any:
        """Thread-safe GET for concurrent use.

        The shared self.session is not safe to use from multiple threads, so
        this runs on a private session (same headers/timeout) while reusing the
        standard retry + error handling. Use from ThreadPoolExecutor workers;
        prefer make_get_request on the single-threaded hot path.
        """
        session = requests.Session()
        session.headers.update(self.headers)
        session.timeout = getattr(self.session, "timeout", (10, 60))
        try:
            return self._request_with_retries(
                "GET", endpoint, headers=headers, params=params, session=session
            )
        finally:
            session.close()

    def _requester(self, threadsafe: bool):
        """Pick the GET requester — a private-session one when concurrent."""
        return self.make_get_request_threadsafe if threadsafe else self.make_get_request

    def get_tag_id_from_name(self, tag_name: str) -> int:
        """
        Retrieve a tag ID by its name, create if not exists.

        Args:
            tag_name (str): Tag name.
        Returns:
            int: Tag ID.
        """
        all_tags = self.get_all_tags() or []
        tag_name = tag_name.lower()
        for tag in all_tags:
            if tag["label"] == tag_name:
                tag_id = tag["id"]
                return tag_id
        tag_id = self.create_tag(tag_name)
        return tag_id

    def _edit_tags(self, media_ids: List[int], tag_ids: List[int], mode: str) -> Any:
        endpoint, id_field = self.TAG_EDITOR
        payload = {id_field: media_ids, "tags": tag_ids, "applyTags": mode}
        self.logger.debug(f"Tag {mode} payload: {payload}")
        return self.make_put_request(f"{self.api_base}/{endpoint}", json=payload)

    def add_tags_by_name(
        self, media_id: Union[int, List[int]], tag_names: Union[str, List[str]]
    ) -> Any:
        """Add tags by name, creating any the *arr lacks; None when the edit failed."""
        names = [tag_names] if isinstance(tag_names, str) else list(tag_names)
        ids = [media_id] if isinstance(media_id, int) else list(media_id)
        return self._edit_tags(ids, [self.get_tag_id_from_name(n) for n in names], "add")

    def remove_tags_by_name(
        self, media_ids: List[int], tag_names: Union[str, List[str]]
    ) -> Any:
        """Remove tags by name; a tag the *arr lacks is skipped, never created."""
        names = {n.lower() for n in ([tag_names] if isinstance(tag_names, str) else tag_names)}
        all_tags = self.get_all_tags()
        if all_tags is None:
            return None
        tag_ids = [t["id"] for t in all_tags if str(t.get("label", "")).lower() in names]
        if not tag_ids:
            return []
        return self._edit_tags(list(media_ids), tag_ids, "remove")

    def _initialize_session(self) -> None:
        """Initialize HTTP session with proper configuration"""
        try:
            self.session = requests.Session()
            self.session.headers.update(
                {
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-Api-Key": self.api,
                    "User-Agent": "CHUB/1.0",
                }
            )
            # Set reasonable timeouts
            self.session.timeout = (10, 60)  # (connect, read) timeouts
        except Exception as e:
            raise ARRConnectionError(f"Failed to initialize session: {e}")

    def _verify_connection(self) -> None:
        """Verify connection and get system status"""
        try:
            status = self._get_system_status_with_retry()
            if not status:
                raise ARRConnectionError("Could not retrieve system status")

            self.app_name = status.get("appName")
            self.app_version = status.get("version")
            self.instance_name = status.get("instanceName")
            self.connect_status = True

            self.logger.debug(
                f"Connected to {self.app_name} v{self.app_version} at {self.url}"
            )

        except ARRAuthenticationError:
            raise
        except Exception as e:
            raise ARRConnectionError(f"Connection verification failed: {e}")

    def _get_system_status_with_retry(self) -> Optional[Dict[str, Any]]:
        """Get system status with retry logic"""
        endpoint = f"{self.api_base}/system/status"

        for attempt in range(self.retry_handler.config.max_attempts):
            try:
                response = self.session.get(endpoint, timeout=self.session.timeout)

                # Handle specific HTTP status codes
                if response.status_code == 401:
                    raise ARRAuthenticationError("Invalid API key")
                elif response.status_code == 403:
                    raise ARRAuthenticationError("API key lacks necessary permissions")
                elif response.status_code == 429:
                    raise ARRRateLimitError("Rate limited")
                elif response.status_code >= 500:
                    raise ARRTemporaryError(f"Server error: {response.status_code}")

                response.raise_for_status()
                return response.json()

            except (ARRAuthenticationError, ARRPermanentError):
                # Don't retry authentication or permanent errors
                raise
            except Exception as e:
                if not self.retry_handler.should_retry(attempt, e):
                    # Not ERROR: a failed connect's own ERROR line carries this cause.
                    self.logger.warning(
                        f"Failed to get system status after {attempt + 1} attempts: {e}"
                    )
                    raise ARRConnectionError(f"System status check failed: {e}")

                delay = self.retry_handler.calculate_delay(attempt)
                self.logger.warning(
                    f"System status attempt {attempt + 1} failed, retrying in {delay:.2f}s: {e}"
                )
                time.sleep(delay)

        return None

    def _request_with_retries(
        self,
        method: str,
        endpoint: str,
        headers: Optional[Dict[str, str]] = None,
        json: Any = None,
        params: dict = None,
        session: Any = None,
    ) -> Any:
        """Enhanced request method with improved error handling and retries.

        Pass `session` to run on a private requests.Session (the shared
        self.session is not thread-safe); defaults to self.session.
        """
        req_session = session or self.session

        for attempt in range(self.retry_handler.config.max_attempts):
            response = None  # an earlier attempt's answer must not name this failure
            try:
                response = req_session.request(
                    method,
                    endpoint,
                    headers=headers,
                    json=json,
                    params=params,
                    timeout=getattr(req_session, "timeout", self.timeout),
                )

                # Handle specific status codes
                if response.status_code == 401:
                    raise ARRAuthenticationError("API request unauthorized")
                elif response.status_code == 403:
                    raise ARRAuthenticationError("API request forbidden")
                elif response.status_code == 404:
                    raise ARRPermanentError(f"Endpoint not found: {endpoint}")
                elif response.status_code == 429:
                    # Extract retry-after header if available
                    retry_after_raw = response.headers.get("Retry-After")
                    retry_after: Optional[float] = None
                    if retry_after_raw:
                        try:
                            retry_after = float(retry_after_raw)
                        except ValueError:
                            # RFC allows HTTP-date form; we don't try to
                            # parse it — fall back to the retry handler's
                            # default backoff.
                            retry_after = None
                    raise ARRRateLimitError(
                        f"Rate limited, retry after {retry_after}s"
                        if retry_after is not None
                        else "Rate limited",
                        retry_after=retry_after,
                    )
                elif response.status_code >= 500:
                    raise ARRTemporaryError(f"Server error: {response.status_code}")

                response.raise_for_status()

                # Return appropriate response type
                if method == "DELETE":
                    return response
                else:
                    try:
                        return response.json()
                    except ValueError as e:
                        self.logger.warning(f"Failed to parse JSON response: {e}")
                        return response.text

            except (ARRAuthenticationError, ARRPermanentError) as e:
                # Not retried; a GET/DELETE 404 is at DEBUG (see _log_request_failure)
                self._log_request_failure(
                    method, endpoint, e, attempt + 1, response, json, params
                )
                raise

            except Exception as e:
                if not self.retry_handler.should_retry(attempt, e, method):
                    self._log_request_failure(
                        method, endpoint, e, attempt + 1, response, json, params
                    )
                    return None

                # Honor server-supplied Retry-After when present, capped at
                # 60s so a misbehaving/hostile server can't stall us forever.
                server_delay = getattr(e, "retry_after", None)
                if server_delay is not None and server_delay > 0:
                    delay = min(float(server_delay), 60.0)
                else:
                    delay = self.retry_handler.calculate_delay(attempt)
                self.logger.warning(
                    f"{method} request attempt {attempt + 1} failed, retrying in {delay:.2f}s: {e}"
                )
                time.sleep(delay)

        return None

    def _log_request_failure(
        self,
        method: str,
        endpoint: str,
        exception: Exception,
        attempts: int,
        response: Any = None,
        payload: Any = None,
        params: Optional[dict] = None,
    ) -> None:
        """An ERROR per failure (a GET/DELETE 404 is none), so one notification."""
        # A GET/DELETE 404 means "not there", left to the caller; a write's is a failure
        quiet = isinstance(exception, ARRPermanentError) and method in ("GET", "DELETE")
        log = self.logger.debug if quiet else self.logger.error
        # Never `if response`: a requests.Response with a 4xx/5xx status is falsy.
        status = getattr(response, "status_code", None)
        answer = f"HTTP {status}" if status is not None else "no response"
        log(
            f"{method} request to {endpoint} failed after {attempts} attempt(s) "
            f"({answer}): {type(exception).__name__}: {exception}. "
            f"Hint: {self._get_error_hint(status)}"
        )
        if payload:
            self.logger.debug(f"Payload: {payload}")
        if params:
            self.logger.debug(f"Query Params: {params}")
        text = getattr(response, "text", None)
        if text:
            more = "..." if len(text) > 1000 else ""
            self.logger.debug(f"Response: {text[:1000]}{more}")

    def _get_error_hint(self, status_code: Optional[int]) -> str:
        """Get helpful error hints based on status code"""
        if not status_code:
            return "No HTTP response received. Check if the service is running and URL is correct."

        hints = {
            400: "Bad Request - Check request parameters and payload format",
            401: "Unauthorized - Verify API key is correct and has proper permissions",
            403: "Forbidden - API key may not have required permissions for this operation",
            404: "Not Found - Endpoint may be incorrect or resource doesn't exist",
            429: "Rate Limited - Reduce request frequency or implement backoff",
            500: "Internal Server Error - Check service logs, may be temporary",
            502: "Bad Gateway - Service may be behind a proxy with issues",
            503: "Service Unavailable - Service may be down or overloaded",
            504: "Gateway Timeout - Service may be slow to respond",
        }

        return hints.get(
            status_code, f"HTTP {status_code} - Check service documentation"
        )

    def get_all_tags(self) -> Optional[List[Dict[str, Any]]]:
        """Every tag; None on a failed read, which must not pass for "no tags"."""
        return self._get_list(f"{self.api_base}/tag")

    def _get_list(self, endpoint: str) -> Optional[List[Dict[str, Any]]]:
        """The list at ``endpoint``; None on a failed read or any other answer."""
        answer = self.make_get_request(endpoint)
        if answer is None or isinstance(answer, list):
            return answer
        # A login page answers 200 with text.
        self.logger.error(f"{endpoint} answered with something other than a list")
        return None

    def get_all_media(
        self, include_episode: bool = False
    ) -> Optional[List[Dict[str, Any]]]:
        """Every item, normalized; None on a failed read; a refused read raises."""
        items = self.get_media()
        if items is None:
            return None
        # Read only after the items: one outage, one ERROR.
        tags = self.get_all_tags() if items else []
        if tags is None:
            return None
        return self._normalize_all(items, tags, include_episode)

    def _get_one(self, resource: str, media_id: int, arr_type: str) -> Any:
        """One item, normalized with the tag list; None on a failed read; a refused one raises."""
        result = self.make_get_request(f"{self.api_base}/{resource}/{media_id}")
        tags = self.get_all_tags() if result else None
        if tags is None:
            return None
        return normalize_arr_media(result, tags, arr_type=arr_type, logger=self.logger)

    def get_quality_profiles(self) -> Optional[List[Dict[str, Any]]]:
        """Every quality profile, with no spaces around its name; None when the read failed."""
        profiles = self._get_list(f"{self.api_base}/qualityprofile")
        return profiles and [{**profile, "name": profile["name"].strip()} for profile in profiles]

    def get_quality_profile_names(self) -> Optional[Dict[str, int]]:
        """
        Get names and IDs of all quality profiles.

        Returns:
            Optional[Dict[str, int]]: Mapping of profile names to IDs.
        """
        dict_of_names_and_ids: Dict[str, int] = {}
        response = self.get_quality_profiles()
        if response:
            for profile in response:
                dict_of_names_and_ids[profile["name"]] = profile["id"]
            return dict_of_names_and_ids

    def add_profile_names(self, items: List[Dict[str, Any]]) -> None:
        """Give each item its ``quality_profile_name``; None when the profiles couldn't be read."""
        names = {i: name for name, i in (self.get_quality_profile_names() or {}).items()}
        for item in items:
            item["quality_profile_name"] = names.get(item.get("quality_profile"))

    # ---- notification ("Connect") provisioning --------------------------
    # Used by backend/util/webhook_provisioner.py. A failed or unreachable call
    # returns None (or False for delete) so callers surface it without raising.

    def get_notifications(self) -> Optional[List[Dict[str, Any]]]:
        """List the instance's notification ("Connect") entries."""
        return self.make_get_request(f"{self.api_base}/notification")

    def get_notification_schema(self) -> Optional[List[Dict[str, Any]]]:
        """Fetch the per-implementation notification schema templates, used to
        discover the exact ``fields`` shape for a Webhook connection on this arr
        version instead of hard-coding field names across app versions."""
        return self.make_get_request(f"{self.api_base}/notification/schema")

    def add_notification(self, body: Dict[str, Any], force_save: bool = False) -> Any:
        """Create a notification (POST). The arr runs a LIVE connection test
        against the receiver before saving unless ``force_save`` is set
        (``?forceSave=true``); a failed test rejects the save (400 -> None here)."""
        endpoint = f"{self.api_base}/notification"
        if force_save:
            endpoint += "?forceSave=true"
        return self.make_post_request(endpoint, json=body)

    def update_notification(
        self, notification_id: int, body: Dict[str, Any], force_save: bool = False
    ) -> Any:
        """Update a notification in place (PUT ``/notification/{id}``). Same
        live-test-before-save rule; never delete+recreate, so the arr keeps the
        entry's id and any unrelated user edits."""
        endpoint = f"{self.api_base}/notification/{notification_id}"
        if force_save:
            endpoint += "?forceSave=true"
        return self.make_put_request(endpoint, json=body)

    def delete_notification(self, notification_id: int) -> bool:
        """Delete a notification by id. True on a 2xx, else False."""
        resp = self.make_delete_request(
            f"{self.api_base}/notification/{notification_id}"
        )
        return bool(resp is not None and getattr(resp, "status_code", 500) < 300)

    def get_import_candidates(self, download_id: str) -> Optional[List[Dict[str, Any]]]:
        """Each file of a finished download as the *arr would import it; None when the read fails."""
        params = {"downloadId": download_id, "filterExistingFiles": "false"}
        files = self.make_get_request(f"{self.api_base}/manualimport", params=params)
        return files if isinstance(files, list) else None

    def move_queue_item_to_category(self, queue_id: int) -> bool:
        """Give the download its post-import category and drop it from the queue; the client keeps it."""
        # removeFromClient defaults to true and wins over changeCategory, so send every flag
        params = {
            "removeFromClient": "false",
            "changeCategory": "true",
            "blocklist": "false",
            "skipRedownload": "true",
        }
        endpoint = f"{self.api_base}/queue/{queue_id}"
        return self.make_delete_request(endpoint, params=params) is not None

    def get_history_since(self, date: str, event_type: int) -> Any:
        """Every history record of one event type since ``date`` (ISO-8601 UTC).

        Returns a bare list, not the paged envelope ``/history`` returns.
        """
        endpoint = f"{self.api_base}/history/since"
        params = {"date": date, "eventType": event_type}
        return self.make_get_request(endpoint, headers=self.headers, params=params)


class RadarrClient(BaseARRClient):
    """Client for interacting with Radarr API."""

    PREVIEW_FILE_ID = "movieFileId"
    PARSE_INFO = "parsedMovieInfo"
    TAG_EDITOR = ("movie/editor", "movieIds")
    FOLDER_MOVE_COMMAND = "BulkMoveMovie"
    REFRESH_COMMANDS = ("RefreshMovie", "RescanMovie")
    FILE_RECORDS = ("moviefile", "movieId")

    history_import_event = 3  # downloadFolderImported
    history_upgrade_delete_event = 6  # movieFileDeleted
    history_failed_event = 4  # downloadFailed
    upgrade_pair_field = "movieId"

    def __init__(self, url: str, api: str, logger: Any) -> None:
        """
        Initialize the Radarr client.

        Args:
            url (str): API URL.
            api (str): API key.
            logger (Any): Logger instance.
        """
        super().__init__(url, api, logger)
        self.instance_type = "Radarr"

    def get_media(self) -> Optional[List[Dict[str, Any]]]:
        """
        Get all movies from Radarr with enhanced metadata.

        Returns:
            Optional[List[Dict[str, Any]]]: List of movies with full metadata including genres, ratings, etc.
        """
        # Use includeImages=false to reduce payload size while keeping metadata
        endpoint = f"{self.api_base}/movie?includeImages=false"
        return self._get_list(endpoint)

    def get_movie(self, media_id: int) -> Any:
        return self._get_one("movie", media_id, "radarr")

    def add_tags(self, media_id: Union[int, List[int]], tag_id: int) -> Any:
        """
        Add a tag to one or more movies.
        Args:
            media_id (Union[int, List[int]]): Movie ID(s).
            tag_id (int): Tag ID.
        Returns:
            Any: API response.
        """
        if isinstance(media_id, int):
            media_id = [media_id]
        payload = {"movieIds": media_id, "tags": [tag_id], "applyTags": "add"}
        self.logger.debug(f"Add tag payload: {payload}")
        endpoint = f"{self.api_base}/movie/editor"
        resp = self.make_put_request(endpoint, json=payload)
        if not resp:
            # _request_with_retries returns None on failure. Surface it: a
            # silently-failed tag means the item gets re-processed (re-searched)
            # next run, which can re-grab releases.
            self.logger.warning(
                f"add_tags: no response tagging media {media_id} on "
                f"{self.api_base} (instance unreachable?)."
            )
        return resp

    def remove_tags(self, media_ids: List[int], tag_id: int) -> Any:
        """
        Remove a tag from movies.
        Args:
            media_ids (List[int]): Movie IDs.
            tag_id (int): Tag ID.
        Returns:
            Any: API response.
        """
        payload = {"movieIds": media_ids, "tags": [tag_id], "applyTags": "remove"}
        self.logger.debug(f"Remove tag payload: {payload}")
        endpoint = f"{self.api_base}/movie/editor"
        return self.make_put_request(endpoint, json=payload)

    def get_rename_list(self, media_id: int, threadsafe: bool = False) -> Any:
        """
        Preview renaming for a movie.
        Args:
            media_id (int): Movie ID.
            threadsafe (bool): Use a private session for concurrent calls.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/rename?movieId={media_id}"
        return self._read_or_none(endpoint, threadsafe=threadsafe, missing=[])

    def rename_media(self, media_ids: List[int]) -> Any:
        """
        Trigger renaming of movies.
        Args:
            media_ids (List[int]): Movie IDs.
        Returns:
            Any: API response.
        """
        payload = {
            "name": "RenameMovie",
            "movieIds": media_ids,
        }
        self.logger.debug(f"Rename payload: {payload}")
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, json=payload)

    def set_quality_profile(self, media_ids: List[int], profile_id: int) -> Any:
        """Move movies to a quality profile, which starts no search; None when the edit failed."""
        payload = {"movieIds": media_ids, "qualityProfileId": profile_id}
        self.logger.debug(f"Quality profile payload: {payload}")
        return self.make_put_request(f"{self.api_base}/movie/editor", json=payload)

    def rename_folders(self, media_ids: List[int], root_folder_path: str) -> Any:
        """
        Rename folders for given movies.
        Args:
            media_ids (List[int]): Movie IDs.
            root_folder_path (str): Root folder path.
        Returns:
            Any: API response.
        """
        payload = {
            "movieIds": media_ids,
            "moveFiles": True,
            "rootFolderPath": root_folder_path,
        }
        self.logger.debug(f"Rename Folder Payload: {payload}")
        endpoint = f"{self.api_base}/movie/editor"
        return self.make_put_request(endpoint, json=payload)

    def refresh_items(self, media_ids: Union[int, List[int]]) -> Any:
        """
        Refresh one or more movies.
        Args:
            media_ids (Union[int, List[int]]): Movie IDs.
        Returns:
            Any: API response.
        """
        if isinstance(media_ids, int):
            media_ids = [media_ids]
        payload = {"name": "RefreshMovie", "movieIds": media_ids}
        self.logger.debug(f"Refresh payload: {payload}")
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, headers=self.headers, json=payload)

    def get_expected_folder(
        self, item: Dict[str, Any], threadsafe: bool = False
    ) -> Optional[str]:
        """The folder name Radarr's naming format gives the movie; "" when it has none, None when unreadable."""
        endpoint = f"{self.api_base}/movie/{item['media_id']}/folder"
        response = self._read_or_none(
            endpoint, threadsafe=threadsafe, missing={"folder": ""}
        )
        if not isinstance(response, dict):
            return None
        folder = response.get("folder")
        return folder if isinstance(folder, str) else ""

    def refresh_media(self) -> Any:
        """
        Refresh all movies.
        Returns:
            Any: API response.
        """
        payload = {
            "name": "RefreshMovie",
        }
        self.logger.debug(f"Refresh payload: {payload}")
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, headers=self.headers, json=payload)

    def search_media(self, media_ids: Union[int, List[int]]) -> Optional[Any]:
        """
        Trigger a search for one or more movies.
        Args:
            media_ids (Union[int, List[int]]): Movie IDs.
        Returns:
            Optional[Any]: API response or None if search fails.
        """
        self.logger.debug(f"Media ID: {media_ids}")
        endpoint = f"{self.api_base}/command"
        payloads = []
        if isinstance(media_ids, int):
            media_ids = [media_ids]
        payloads.append({"name": "MoviesSearch", "movieIds": media_ids})
        self.logger.debug(f"Search payload: {payloads}")
        result = None
        for payload in payloads:
            result = self.make_post_request(
                endpoint, headers=self.headers, json=payload
            )
        if result:
            return result
        else:
            self.logger.error(f"Search failed for media ID: {media_ids}")
            return None

    def get_movie_data(self, media_id: int) -> Any:
        """
        Get movie file data for a specific movie.
        Args:
            media_id (int): Movie ID.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/moviefile?movieId={media_id}"
        return self.make_get_request(endpoint, headers=self.headers)

    def get_grab_history(self, media_id: int) -> Any:
        """
        Get grab history for a movie.
        Args:
            media_id (int): Movie ID.
        Returns:
            Any: API response.
        """
        url_addon = f"movie?movieId={media_id}&eventType=grabbed&includeMovie=false"
        endpoint = f"{self.api_base}/history/{url_addon}"
        return self.make_get_request(endpoint, headers=self.headers)

    def get_queue(self, page: int = 1, page_size: int = 200) -> Any:
        """One page of the current queue from Radarr. Callers must paginate —
        the queue routinely exceeds a single page on a busy instance."""
        url_addon = f"page={page}&pageSize={page_size}&includeMovie=true"
        endpoint = f"{self.api_base}/queue?{url_addon}"
        return self.make_get_request(endpoint, headers=self.headers)

    def delete_media(
        self,
        media_id: int,
        delete_files: bool = False,
        add_import_exclusion: bool = False,
    ) -> Any:
        """
        Delete a movie from Radarr.

        Args:
            media_id (int): Movie ID.
            delete_files (bool): Remove files from disk.
            add_import_exclusion (bool): Prevent future imports.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/movie/{media_id}"
        params = {
            "deleteFiles": delete_files,
            "addImportExclusion": add_import_exclusion,
        }
        return self.make_delete_request(endpoint, params=params)

    def delete_movie_file(self, media_id: int) -> Any:
        """
        Delete a movie file by file ID.
        Args:
            media_id (int): Movie file ID.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/moviefile/{media_id}"
        return self.make_delete_request(endpoint)

    def get_wanted_missing(
        self, page: int = 1, page_size: int = 100, threadsafe: bool = False
    ) -> Any:
        """Get missing (wanted) movies from Radarr."""
        endpoint = f"{self.api_base}/wanted/missing"
        params = {
            "page": page,
            "pageSize": page_size,
            "sortKey": "movieMetadata.digitalRelease",
            "sortDirection": "descending",
            "monitored": "true",
        }
        return self._requester(threadsafe)(endpoint, params=params)

    def get_wanted_cutoff(
        self, page: int = 1, page_size: int = 100, threadsafe: bool = False
    ) -> Any:
        """Get cutoff-unmet movies from Radarr."""
        endpoint = f"{self.api_base}/wanted/cutoff"
        params = {
            "page": page,
            "pageSize": page_size,
            "sortKey": "movieMetadata.digitalRelease",
            "sortDirection": "descending",
            "monitored": "true",
        }
        return self._requester(threadsafe)(endpoint, params=params)

    def _normalize_all(
        self, items: List[Dict[str, Any]], tags: List[Dict[str, Any]], _episodes: bool
    ) -> List[Dict[str, Any]]:
        return [
            normalize_arr_media(item, tags, arr_type="radarr", logger=self.logger)
            for item in items
        ]


class SonarrClient(BaseARRClient):
    """Client for interacting with Sonarr API."""

    PREVIEW_FILE_ID = "episodeFileId"
    PARSE_INFO = "parsedEpisodeInfo"
    TAG_EDITOR = ("series/editor", "seriesIds")
    FOLDER_MOVE_COMMAND = "BulkMoveSeries"
    REFRESH_COMMANDS = ("RefreshSeries", "RescanSeries")
    FILE_RECORDS = ("episodefile", "seriesId")

    history_import_event = 3  # downloadFolderImported
    history_upgrade_delete_event = 5  # episodeFileDeleted
    history_failed_event = 4  # downloadFailed
    upgrade_pair_field = "episodeId"

    def __init__(self, url: str, api: str, logger: Any) -> None:
        """
        Initialize the Sonarr client.

        Args:
            url (str): API URL.
            api (str): API key.
            logger (Any): Logger instance.
        """
        super().__init__(url, api, logger)
        self.instance_type = "Sonarr"

    def get_media(self) -> Optional[List[Dict[str, Any]]]:
        """
        Get all series from Sonarr with enhanced metadata.

        Returns:
            Optional[List[Dict[str, Any]]]: List of series with full metadata including genres, ratings, etc.
        """
        # Use includeSeasonImages=false to reduce payload size while keeping metadata
        endpoint = f"{self.api_base}/series?includeSeasonImages=false"
        return self._get_list(endpoint)

    def get_show(self, media_id: int) -> Any:
        return self._get_one("series", media_id, "sonarr")

    def add_tags(self, media_id: Union[int, List[int]], tag_id: int) -> Any:
        """
        Add a tag to one or more series.
        Args:
            media_id (Union[int, List[int]]): Series ID(s).
            tag_id (int): Tag ID.
        Returns:
            Any: API response.
        """
        if isinstance(media_id, int):
            media_id = [media_id]
        payload = {"seriesIds": media_id, "tags": [tag_id], "applyTags": "add"}
        self.logger.debug(f"Add tag payload: {payload}")
        endpoint = f"{self.api_base}/series/editor"
        resp = self.make_put_request(endpoint, json=payload)
        if not resp:
            self.logger.warning(
                f"add_tags: no response tagging media {media_id} on "
                f"{self.api_base} (instance unreachable?)."
            )
        return resp

    def remove_tags(self, media_ids: List[int], tag_id: int) -> Any:
        """
        Remove a tag from series.
        Args:
            media_ids (List[int]): Series IDs.
            tag_id (int): Tag ID.
        Returns:
            Any: API response.
        """
        payload = {"seriesIds": media_ids, "tags": [tag_id], "applyTags": "remove"}
        self.logger.debug(f"Remove tag payload: {payload}")
        endpoint = f"{self.api_base}/series/editor"
        return self.make_put_request(endpoint, json=payload)

    def get_rename_list(self, media_id: int, threadsafe: bool = False) -> Any:
        """
        Preview renaming for a series.
        Args:
            media_id (int): Series ID.
            threadsafe (bool): Use a private session for concurrent calls.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/rename?seriesId={media_id}"
        return self._read_or_none(endpoint, threadsafe=threadsafe, missing=[])

    def rename_media(self, media_ids: List[int]) -> Any:
        """
        Trigger renaming of series.
        Args:
            media_ids (List[int]): Series IDs.
        Returns:
            Any: API response.
        """
        payload = {
            "name": "RenameSeries",
            "seriesIds": media_ids,
        }
        self.logger.debug(f"Rename payload: {payload}")
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, json=payload)

    def rename_folders(self, media_ids: List[int], root_folder_path: str) -> Any:
        """
        Rename folders for given series.
        Args:
            media_ids (List[int]): Series IDs.
            root_folder_path (str): Root folder path.
        Returns:
            Any: API response.
        """
        payload = {
            "seriesIds": media_ids,
            "moveFiles": True,
            "rootFolderPath": root_folder_path,
        }
        self.logger.debug(f"Rename Folder Payload: {payload}")
        endpoint = f"{self.api_base}/series/editor"
        return self.make_put_request(endpoint, json=payload)

    def refresh_items(self, media_ids: Union[int, List[int]]) -> Any:
        """
        Refresh one or more series.
        Args:
            media_ids (Union[int, List[int]]): Series IDs.
        Returns:
            Any: API response.
        """
        if isinstance(media_ids, int):
            media_ids = [media_ids]
        payload = {"name": "RefreshSeries", "seriesIds": media_ids}
        self.logger.debug(f"Refresh payload: {payload}")
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, headers=self.headers, json=payload)

    def get_expected_folder(
        self, item: Dict[str, Any], threadsafe: bool = False
    ) -> Optional[str]:
        """The folder name Sonarr's naming format gives the series; "" when it has none, None when unreadable."""
        endpoint = f"{self.api_base}/series/{item['media_id']}/folder"
        response = self._read_or_none(
            endpoint, threadsafe=threadsafe, missing={"folder": ""}
        )
        if not isinstance(response, dict):
            return None
        folder = response.get("folder")
        return folder if isinstance(folder, str) else ""

    def refresh_media(self) -> Any:
        """
        Refresh all series.
        Returns:
            Any: API response.
        """
        payload = {
            "name": "RefreshSeries",
        }
        self.logger.debug(f"Refresh payload: {payload}")
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, headers=self.headers, json=payload)

    def search_media(self, media_ids: Union[int, List[int]]) -> Optional[Any]:
        """
        Trigger a search for one or more series.
        Args:
            media_ids (Union[int, List[int]]): Series IDs.
        Returns:
            Optional[Any]: API response or None if search fails.
        """
        self.logger.debug(f"Media ID: {media_ids}")
        endpoint = f"{self.api_base}/command"
        payloads = []
        if isinstance(media_ids, int):
            media_ids = [media_ids]
        for id in media_ids:
            payloads.append({"name": "SeriesSearch", "seriesId": id})
        self.logger.debug(f"Search payload: {payloads}")
        result = None
        for payload in payloads:
            result = self.make_post_request(
                endpoint, headers=self.headers, json=payload
            )
        if result:
            return result
        else:
            self.logger.error(f"Search failed for media ID: {media_ids}")
            return None

    def search_season(self, media_id: int, season_number: int) -> Any:
        """
        Trigger a search for a specific season of a series.
        Args:
            media_id (int): Series ID.
            season_number (int): Season number.
        Returns:
            Any: API response.
        """
        payload = {
            "name": "SeasonSearch",
            "seriesId": media_id,
            "SeasonNumber": season_number,
        }
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, json=payload)

    def get_episode_data(self, media_id: int) -> Any:
        """
        Get episode file data for a specific series.
        Args:
            media_id (int): Series ID.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/episodefile?seriesId={media_id}"
        return self.make_get_request(endpoint, headers=self.headers)

    def get_episode_data_by_season(self, media_id: int, season_number: int) -> Any:
        """
        Get episode data for a specific season of a series.
        Args:
            media_id (int): Series ID.
            season_number (int): Season number.
        Returns:
            Any: API response.
        """
        endpoint = (
            f"{self.api_base}/episode?seriesId={media_id}&seasonNumber={season_number}"
        )
        return self.make_get_request(endpoint, headers=self.headers)

    def get_season_data(self, media_id: int) -> Any:
        """
        Get all episode data for a specific series.
        Args:
            media_id (int): Series ID.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/episode?seriesId={media_id}"
        return self.make_get_request(endpoint, headers=self.headers)

    def delete_episode_file(self, episode_file_id: int) -> Any:
        """
        Delete an episode file by file ID.
        Args:
            episode_file_id (int): Episode file ID.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/episodefile/{episode_file_id}"
        return self.make_delete_request(endpoint)

    def delete_episode_files(self, episode_file_ids: Union[int, List[int]]) -> Any:
        """
        Delete multiple episode files by their IDs.
        Args:
            episode_file_ids (Union[int, List[int]]): Episode file IDs.
        Returns:
            Any: API response.
        """
        if isinstance(episode_file_ids, int):
            episode_file_ids = [episode_file_ids]
        payload = {"episodeFileIds": episode_file_ids}
        self.logger.debug(f"Delete episode files payload: {payload}")
        endpoint = f"{self.api_base}/episodefile/bulk"
        return self.make_delete_request(endpoint, payload)

    def search_episodes(self, episode_ids: List[int]) -> Any:
        """
        Trigger a search for specific episodes.
        Args:
            episode_ids (List[int]): Episode IDs.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/command"
        payload = {"name": "EpisodeSearch", "episodeIds": episode_ids}
        self.logger.debug(f"Search payload: {payload}")
        return self.make_post_request(endpoint, json=payload)

    def get_grab_history(self, media_id: int) -> Any:
        """
        Get grab history for a series.
        Args:
            media_id (int): Series ID.
        Returns:
            Any: API response.
        """
        url_addon = f"series?seriesId={media_id}&eventType=grabbed&includeSeries=false&includeEpisode=false"
        endpoint = f"{self.api_base}/history/{url_addon}"
        return self.make_get_request(endpoint, headers=self.headers)

    def get_season_grab_history(self, media_id: int, season: int) -> Any:
        """
        Get grab history for a specific season of a series.
        Args:
            media_id (int): Series ID.
            season (int): Season number.
        Returns:
            Any: API response.
        """
        url_addon = f"series?seriesId={media_id}&seasonNumber={season}&eventType=grabbed&includeSeries=false&includeEpisode=false"
        endpoint = f"{self.api_base}/history/{url_addon}"
        return self.make_get_request(endpoint, headers=self.headers)

    def get_queue(self, page: int = 1, page_size: int = 200) -> Any:
        """One page of the current queue from Sonarr. Callers must paginate —
        the queue routinely exceeds a single page on a busy instance."""
        url_addon = f"page={page}&pageSize={page_size}&includeSeries=true"
        endpoint = f"{self.api_base}/queue?{url_addon}"
        return self.make_get_request(endpoint, headers=self.headers)

    def delete_media(
        self,
        media_id: int,
        delete_files: bool = False,
        add_import_list_exclusion: bool = False,
    ) -> Any:
        """
        Delete a series from Sonarr.

        Args:
            media_id (int): Series ID.
            delete_files (bool): Remove files from disk.
            add_import_list_exclusion (bool): Prevent future imports.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/series/{media_id}"
        params = {
            "deleteFiles": delete_files,
            "addImportListExclusion": add_import_list_exclusion,
        }
        return self.make_delete_request(endpoint, params=params)

    def get_wanted_missing(
        self, page: int = 1, page_size: int = 100, threadsafe: bool = False
    ) -> Any:
        """Get missing (wanted) episodes from Sonarr."""
        endpoint = f"{self.api_base}/wanted/missing"
        params = {
            "page": page,
            "pageSize": page_size,
            "sortKey": "episodes.airDateUtc",
            "sortDirection": "descending",
            "monitored": "true",
            "includeSeries": "true",
        }
        return self._requester(threadsafe)(endpoint, params=params)

    def get_wanted_cutoff(
        self, page: int = 1, page_size: int = 100, threadsafe: bool = False
    ) -> Any:
        """Get cutoff-unmet episodes from Sonarr."""
        endpoint = f"{self.api_base}/wanted/cutoff"
        params = {
            "page": page,
            "pageSize": page_size,
            "sortKey": "episodes.airDateUtc",
            "sortDirection": "descending",
            "monitored": "true",
            "includeSeries": "true",
        }
        return self._requester(threadsafe)(endpoint, params=params)

    def _fetch_per_series(
        self, endpoint: str, series_ids: List[int], max_workers: int = ARR_READ_THREADS
    ) -> Dict[int, Optional[List[Dict[str, Any]]]]:
        """GET ``/{endpoint}?seriesId=X`` for every series in parallel; None marks a failed fetch.

        Each thread uses its own ``requests.Session`` because ``requests.Session``
        is not safe to share across threads.
        """
        result: Dict[int, Optional[List[Dict[str, Any]]]] = {}
        if not series_ids:
            return result

        def fetch(sid: int):
            # Use the thread-safe requester (private session + the shared
            # retry/429/5xx ladder), so a transient error retries instead of
            # silently yielding an empty list for the whole series.
            data = self.make_get_request_threadsafe(
                f"{self.api_base}/{endpoint}?seriesId={sid}"
            )
            if data is None:
                self.logger.warning(
                    f"Failed to fetch /{endpoint} for series {sid} after retries"
                )
            return sid, data

        workers = min(max_workers, len(series_ids))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(fetch, sid): sid for sid in series_ids}
            for future in as_completed(futures):
                sid = futures[future]
                try:
                    sid, data = future.result()
                    result[sid] = data
                except Exception as e:
                    self.logger.warning(
                        f"Failed to fetch /{endpoint} for series {sid}: {e}"
                    )
                    result[sid] = None
        return result

    def get_episodes_by_series(
        self, series_ids: List[int], max_workers: int = ARR_READ_THREADS
    ) -> Dict[int, Optional[Dict[int, List[Dict[str, Any]]]]]:
        """Each series' episodes by season, in parallel; None for a failed series."""
        result: Dict[int, Optional[Dict[int, List[Dict[str, Any]]]]] = {}
        for sid, data in self._fetch_per_series(
            "episode", series_ids, max_workers
        ).items():
            if not isinstance(data, list):
                result[sid] = None
                continue
            by_season: Dict[int, List[Dict[str, Any]]] = {}
            for ep in data:
                by_season.setdefault(ep.get("seasonNumber"), []).append(ep)
            result[sid] = by_season
        return result

    def get_episode_files_by_series(
        self, series_ids: List[int]
    ) -> Dict[int, Optional[List[Dict[str, Any]]]]:
        """Episode-file records per series, fetched in parallel; None marks a failed fetch."""
        return self._fetch_per_series("episodefile", series_ids)

    def _normalize_all(
        self,
        items: List[Dict[str, Any]],
        tags: List[Dict[str, Any]],
        include_episode: bool,
    ) -> Optional[List[Dict[str, Any]]]:
        # Only for Sonarr, we can optionally pull episode data for each season.
        # Prefetch every series' episodes in parallel (one call per series),
        # then back episode_lookup with the in-memory map so normalization
        # makes no further HTTP calls.
        episode_lookup = None
        if include_episode and items:
            episode_map = self.get_episodes_by_series(
                [s["id"] for s in items if s.get("id") is not None]
            )
            if None in episode_map.values():
                return None  # a series without its episodes would read as empty

            def episode_lookup(media_id, season_number, _map=episode_map):
                return _map.get(media_id, {}).get(season_number, [])

        return [
            normalize_arr_media(
                item,
                tags,
                arr_type="sonarr",
                include_episode=include_episode,
                episode_lookup=episode_lookup,
                logger=self.logger,
            )
            for item in items
        ]

    def refresh_queue(self) -> Any:
        """
        Refresh the queue in Sonarr.
        Returns:
            Any: API response.
        """
        endpoint = f"{self.api_base}/command"
        payload = {"name": "RefreshMonitoredDownloads"}
        self.logger.debug(f"Refresh queue payload: {payload}")
        return self.make_post_request(endpoint, json=payload)


class LidarrClient(BaseARRClient):
    """Client for interacting with Lidarr API (uses API v1)."""

    PREVIEW_FILE_ID = "trackFileId"
    TAG_EDITOR = ("artist/editor", "artistIds")
    FOLDER_MOVE_COMMAND = "BulkMoveArtist"
    # RescanFolders takes disk access, so the queue already keeps it off renames and moves
    REFRESH_COMMANDS = ("RefreshArtist",)
    FILE_RECORDS = ("trackfile", "artistId")

    api_version = "v1"
    # 8 is the album-level import; 3 is trackFileImported, which fires per
    # track and would report one album as a dozen upgrades.
    history_import_event = 8  # downloadImported
    history_upgrade_delete_event = 5  # trackFileDeleted
    history_failed_event = 4  # downloadFailed
    upgrade_pair_field = "albumId"

    def __init__(self, url: str, api: str, logger: Any) -> None:
        super().__init__(url, api, logger)
        self.instance_type = "Lidarr"

    def get_media(self) -> Optional[List[Dict[str, Any]]]:
        """Get all artists from Lidarr."""
        endpoint = f"{self.api_base}/artist"
        return self._get_list(endpoint)

    def get_artist(self, media_id: int) -> Any:
        """One artist with its albums, normalized; None on a failed read; a refused one raises."""
        artist = self.make_get_request(f"{self.api_base}/artist/{media_id}")
        tags = self.get_all_tags() if artist else None
        found = None if tags is None else self._normalize_all([artist], tags, True)
        return found[0] if found else None

    def get_albums(self, artist_id: int) -> Optional[List[Dict[str, Any]]]:
        """Get all albums for an artist."""
        endpoint = f"{self.api_base}/album?artistId={artist_id}"
        return self.make_get_request(endpoint)

    def get_albums_by_id(
        self, album_ids: List[int], chunk: int = 100
    ) -> Optional[List[Dict[str, Any]]]:
        """The albums with these ids, ``chunk`` per request; None if any request fails."""
        # Never send an empty albumIds: Lidarr answers that with the WHOLE library.
        ids = list(dict.fromkeys(album_ids))
        albums: List[Dict[str, Any]] = []
        for start in range(0, len(ids), chunk):
            page = self.make_get_request(
                f"{self.api_base}/album",
                params={"albumIds": ids[start : start + chunk]},
            )
            if not isinstance(page, list):
                return None
            albums.extend(page)
        return albums

    def add_tags(self, media_id: Union[int, List[int]], tag_id: int) -> Any:
        """Add a tag to one or more artists."""
        if isinstance(media_id, int):
            media_id = [media_id]
        payload = {"artistIds": media_id, "tags": [tag_id], "applyTags": "add"}
        self.logger.debug(f"Add tag payload: {payload}")
        endpoint = f"{self.api_base}/artist/editor"
        return self.make_put_request(endpoint, json=payload)

    def remove_tags(self, media_ids: List[int], tag_id: int) -> Any:
        """Remove a tag from artists."""
        payload = {"artistIds": media_ids, "tags": [tag_id], "applyTags": "remove"}
        self.logger.debug(f"Remove tag payload: {payload}")
        endpoint = f"{self.api_base}/artist/editor"
        return self.make_put_request(endpoint, json=payload)

    def search_media(self, media_ids: Union[int, List[int]]) -> Optional[Any]:
        """Trigger a search for one or more artists."""
        self.logger.debug(f"Media ID: {media_ids}")
        endpoint = f"{self.api_base}/command"
        if isinstance(media_ids, int):
            media_ids = [media_ids]
        result = None
        for artist_id in media_ids:
            payload = {"name": "ArtistSearch", "artistId": artist_id}
            self.logger.debug(f"Search payload: {payload}")
            result = self.make_post_request(
                endpoint, headers=self.headers, json=payload
            )
        if result:
            return result
        else:
            self.logger.error(f"Search failed for media ID: {media_ids}")
            return None

    def search_album(self, album_ids: Union[int, List[int]]) -> Optional[Any]:
        """Trigger a search for one or more albums."""
        if isinstance(album_ids, int):
            album_ids = [album_ids]
        payload = {"name": "AlbumSearch", "albumIds": album_ids}
        self.logger.debug(f"Album search payload: {payload}")
        endpoint = f"{self.api_base}/command"
        result = self.make_post_request(endpoint, headers=self.headers, json=payload)
        if result:
            return result
        else:
            self.logger.error(f"Album search failed for IDs: {album_ids}")
            return None

    def get_queue(self, page: int = 1, page_size: int = 200) -> Any:
        """One page of the current queue from Lidarr. Callers must paginate —
        the queue routinely exceeds a single page on a busy instance."""
        url_addon = f"page={page}&pageSize={page_size}&includeArtist=true"
        endpoint = f"{self.api_base}/queue?{url_addon}"
        return self.make_get_request(endpoint, headers=self.headers)

    def get_grab_history(self, media_id: int) -> Any:
        """Get grab history for an artist."""
        endpoint = f"{self.api_base}/history/artist"
        params = {
            "artistId": media_id,
            "eventType": "grabbed",
            "includeArtist": "false",
            "includeAlbum": "true",
            "includeTrack": "false",
        }
        return self.make_get_request(endpoint, headers=self.headers, params=params)

    def get_album_grab_history(self, album_id: int) -> Any:
        """Grab history for one album. Lidarr's /history binds albumId/eventType
        and silently ignores filterKey/filterValue — those return the WHOLE library."""
        endpoint = f"{self.api_base}/history"
        params = {
            "page": 1,
            "pageSize": 200,
            "sortKey": "date",
            "sortDirection": "descending",
            "albumId": album_id,
            "eventType": 1,  # EntityHistoryEventType.Grabbed
            "includeArtist": "false",
            "includeAlbum": "true",
            "includeTrack": "false",
        }
        return self.make_get_request(endpoint, headers=self.headers, params=params)

    def _fetch_albums_by_artist(
        self, artist_ids: List[int], max_workers: int = ARR_READ_THREADS
    ) -> Dict[int, Optional[List[Dict[str, Any]]]]:
        """Each artist's albums, fetched in parallel; None for a failed artist."""
        result: Dict[int, Optional[List[Dict[str, Any]]]] = {}
        if not artist_ids:
            return result

        def fetch(aid: int):
            # Thread-safe requester (private session + shared retry ladder) so a
            # transient error retries rather than dropping the artist's albums.
            data = self.make_get_request_threadsafe(
                f"{self.api_base}/album?artistId={aid}"
            )
            if not isinstance(data, list):
                self.logger.warning(f"Failed to fetch albums for artist {aid}")
                return aid, None
            return aid, data

        workers = min(max_workers, len(artist_ids))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(fetch, aid): aid for aid in artist_ids}
            for future in as_completed(futures):
                aid = futures[future]
                try:
                    aid, albums = future.result()
                    result[aid] = albums
                except Exception as e:
                    self.logger.warning(f"Failed to fetch albums for artist {aid}: {e}")
                    result[aid] = None
        return result

    def _normalize_all(
        self,
        items: List[Dict[str, Any]],
        tags: List[Dict[str, Any]],
        include_episode: bool,
    ) -> Optional[List[Dict[str, Any]]]:
        """Every artist, with its albums when asked; None when one's albums failed."""
        # Prefetch every artist's albums in parallel (one call per artist),
        # then back album_lookup with the in-memory map so normalization makes
        # no further HTTP calls.
        album_lookup = None
        if include_episode and items:
            album_map = self._fetch_albums_by_artist(
                [a["id"] for a in items if a.get("id") is not None]
            )
            if None in album_map.values():
                return None  # an artist without its albums would read as empty

            def album_lookup(artist_id, _season_number=None, _map=album_map):
                return _map.get(artist_id, [])

        return [
            normalize_arr_media(
                item,
                tags,
                arr_type="lidarr",
                include_episode=include_episode,
                episode_lookup=album_lookup,
                logger=self.logger,
            )
            for item in items
        ]

    def get_wanted_missing(
        self, page: int = 1, page_size: int = 100, threadsafe: bool = False
    ) -> Any:
        """Get missing (wanted) albums from Lidarr."""
        endpoint = f"{self.api_base}/wanted/missing"
        params = {
            "page": page,
            "pageSize": page_size,
            "includeArtist": "true",
            "monitored": "true",
        }
        return self._requester(threadsafe)(endpoint, params=params)

    def get_wanted_cutoff(
        self, page: int = 1, page_size: int = 100, threadsafe: bool = False
    ) -> Any:
        """Get cutoff-unmet albums from Lidarr."""
        endpoint = f"{self.api_base}/wanted/cutoff"
        params = {
            "page": page,
            "pageSize": page_size,
            "includeArtist": "true",
            "monitored": "true",
        }
        return self._requester(threadsafe)(endpoint, params=params)

    def refresh_items(self, media_ids: Union[int, List[int]]) -> Any:
        """Refresh metadata for one or more artists."""
        if isinstance(media_ids, int):
            media_ids = [media_ids]
        payload = {"name": "RefreshArtist", "artistIds": media_ids}
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, json=payload)

    def refresh_and_wait(self, media_ids: List[int]) -> bool:
        """Refresh `media_ids`, then wait for the folder rescan that refresh queues."""
        # The refresh completes before the RescanFolders it queues has run
        earlier_scans = self.command_ids("RescanFolders")
        if earlier_scans is None or not super().refresh_and_wait(media_ids):
            return False
        return self.wait_for_commands_to_finish(
            ["RescanFolders"], "rescan", ignore_ids=earlier_scans
        )

    def get_expected_folder(
        self, item: Dict[str, Any], threadsafe: bool = False
    ) -> Optional[str]:
        """The folder name Lidarr's naming format gives the artist; "" when it has none, None when unreadable."""
        # Lidarr has no artist folder endpoint; a lidarr: lookup returns the library artist with its folder
        mbid = item.get("musicbrainz_id")
        if not mbid:
            return ""
        endpoint = f"{self.api_base}/artist/lookup"
        response = self._read_or_none(
            endpoint,
            params={"term": f"lidarr:{mbid}"},
            threadsafe=threadsafe,
            missing=[],
        )
        if not isinstance(response, list):
            return None
        matches = [
            a
            for a in response
            if isinstance(a, dict) and a.get("id") == item["media_id"]
        ]
        folder = matches[0].get("folder") if len(matches) == 1 else ""
        return folder if isinstance(folder, str) else ""

    def delete_media(
        self,
        media_id: int,
        delete_files: bool = False,
        add_import_list_exclusion: bool = False,
    ) -> Any:
        """Delete an artist from Lidarr."""
        endpoint = f"{self.api_base}/artist/{media_id}"
        params = {
            "deleteFiles": delete_files,
            "addImportListExclusion": add_import_list_exclusion,
        }
        return self.make_delete_request(endpoint, params=params)

    def delete_track_file(self, track_file_ids: Union[int, List[int]]) -> Any:
        """Delete one or more track files by their file IDs.

        Mirrors Sonarr's ``delete_episode_files`` (bulk endpoint). Used by NoHL
        to remove the wasteful non-hardlinked library copy before re-grabbing a
        properly linked release. Operates on track *files* only — the artist and
        album records are untouched.
        """
        if isinstance(track_file_ids, int):
            track_file_ids = [track_file_ids]
        payload = {"trackFileIds": track_file_ids}
        self.logger.debug(f"Delete track files payload: {payload}")
        endpoint = f"{self.api_base}/trackfile/bulk"
        return self.make_delete_request(endpoint, payload)

    def get_rename_list(self, media_id: int, threadsafe: bool = False) -> Any:
        """
        Preview renaming for an artist's tracks.

        Args:
            media_id (int): Artist ID.
            threadsafe (bool): Use a private session for concurrent calls.
        Returns:
            Any: List of rename items, each with ``trackFileId`` plus
                ``existingPath``/``newPath``.
        """
        endpoint = f"{self.api_base}/rename?artistId={media_id}"
        return self._read_or_none(endpoint, threadsafe=threadsafe, missing=[])

    def rename_media(self, media_ids: List[int]) -> Any:
        """
        Trigger renaming of artists' track files.

        This renames the *library* copy to the existing naming scheme; it never
        edits tags/content and respects hardlinks (the seeded download copy is a
        separate hardlink to the same inode, untouched).

        Args:
            media_ids (List[int]): Artist IDs.
        Returns:
            Any: API response.
        """
        payload = {"name": "RenameArtist", "artistIds": media_ids}
        self.logger.debug(f"Rename payload: {payload}")
        endpoint = f"{self.api_base}/command"
        return self.make_post_request(endpoint, json=payload)

    def rename_folders(self, media_ids: List[int], root_folder_path: str) -> Any:
        """
        Rename/move folders for given artists to the current naming scheme.

        Args:
            media_ids (List[int]): Artist IDs.
            root_folder_path (str): Root folder path.
        Returns:
            Any: API response.
        """
        payload = {
            "artistIds": media_ids,
            "moveFiles": True,
            "rootFolderPath": root_folder_path,
        }
        self.logger.debug(f"Rename Folder Payload: {payload}")
        endpoint = f"{self.api_base}/artist/editor"
        return self.make_put_request(endpoint, json=payload)


def create_arr_client(
    url: str, api: str, logger: Any
) -> Optional[Union[RadarrClient, SonarrClient, LidarrClient]]:
    """
    Factory to create a Radarr, Sonarr, or Lidarr client.

    Probes the instance's system/status endpoint to detect the app type.
    Radarr and Sonarr use API v3; Lidarr uses API v1, so the factory tries
    v3 first and falls back to a v1 probe if v3 fails.

    Args:
        url (str): API URL.
        api (str): API key.
        logger (Any): Logger instance.
    Returns:
        Optional client or None on failure.
    """

    logger = logger.get_adapter("ARR")

    class SilentLogger:
        def debug(self, *args, **kwargs):
            pass

        def info(self, *args, **kwargs):
            pass

        def warning(self, *args, **kwargs):
            pass

        def error(self, *args, **kwargs):
            pass

    # Try v3 probe (Radarr / Sonarr)
    temp = None
    try:
        temp = BaseARRClient(url, api, SilentLogger())
        if temp.connect_status:
            if temp.app_name == "Radarr":
                return RadarrClient(url, api, logger)
            if temp.app_name == "Sonarr":
                return SonarrClient(url, api, logger)
            if temp.app_name == "Lidarr":
                # Lidarr shouldn't respond on v3 but handle it just in case
                return LidarrClient(url, api, logger)
    except (ARRConnectionError, ARRAuthenticationError):
        pass  # v3 probe failed — fall through to v1
    finally:
        if temp is not None and temp.session is not None:
            try:
                temp.session.close()
            except Exception:
                # Cleanup-only path; a session-close error must not mask
                # the real probe exception that's already unwinding.
                pass

    # v3 failed — try v1 probe for Lidarr
    session = None
    try:
        clean_url = url.rstrip("/")
        session = requests.Session()
        session.headers.update(
            {
                "X-Api-Key": api,
                "Accept": "application/json",
            }
        )
        resp = session.get(f"{clean_url}/api/v1/system/status", timeout=10)
        if resp.ok:
            data = resp.json()
            if data.get("appName") == "Lidarr":
                return LidarrClient(url, api, logger)
    except Exception:
        # v1 probe failed too — fall through to the "unknown ARR" log
        # below. We intentionally don't surface the inner exception
        # because the caller only needs the "no client" signal.
        pass
    finally:
        if session is not None:
            session.close()

    logger.error("Unknown ARR type or connection failed")
    return None


def extract_poster_url(item: dict) -> Optional[str]:
    """
    Extract poster URL from ARR response images array.

    Looks for the first available poster image from:
    1. 'poster' coverType
    2. Any image with URL if no poster found

    Args:
        item: ARR API response item

    Returns:
        Optional[str]: Poster URL or None if no suitable image found
    """
    images = item.get("images", [])
    if not images:
        return None

    # First priority: find image with coverType 'poster'
    for image in images:
        if image.get("coverType") == "poster":
            # Prefer remoteUrl over url for external accessibility
            poster_url = image.get("remoteUrl") or image.get("url")
            if poster_url:
                return poster_url

    # Fallback: use the first image with a URL
    for image in images:
        poster_url = image.get("remoteUrl") or image.get("url")
        if poster_url:
            return poster_url

    return None


def first_release_date(item: Dict[str, Any], keys: Sequence[str], year: Any) -> Optional[str]:
    """The earliest of these *arr date fields as YYYY-MM-DD, else 1 January of ``year``."""
    dates = sorted(str(item[key])[:10] for key in keys if item.get(key))
    if dates:
        return dates[0]
    return f"{year:04d}-01-01" if isinstance(year, int) and year > 0 else None


def normalize_arr_media(
    item, tags, arr_type, include_episode=False, episode_lookup=None, logger=None
):
    """
    Normalize a single ARR media item (Radarr/Sonarr/Lidarr) into a unified dict structure.
    - arr_type: "radarr", "sonarr", or "lidarr"
    - include_episode: (sonarr only) whether to pull episode data
    - episode_lookup: func(media_id, season_number) -> episode list (for Sonarr)
    - logger: Optional logger for debugging metadata extraction
    """

    def extract_language_code(language_obj):
        """Extract language code from ARR language object or return as string."""
        if language_obj is None:
            return None
        if isinstance(language_obj, dict):
            # ARR returns language as dict like {"id": 1, "name": "English"}
            return language_obj.get("name", str(language_obj))
        return str(language_obj)

    tag_lookup = {tag.get("id"): tag.get("label") for tag in tags or []}
    tags_field = item.get("tags") or []
    tag_names = [tag_lookup.get(tid, str(tid)) for tid in tags_field if tid is not None]

    alt_titles_field = item.get("alternateTitles") or []
    alternate_titles = [t.get("title", "") for t in alt_titles_field if t]
    normalized_alternate_titles = [normalize_titles(t) for t in alternate_titles]

    title_val = item.get("title", "")
    if year_regex.search(title_val or ""):
        title = year_regex.sub("", title_val or "")
        year = extract_year(title_val or "")
    else:
        title = title_val or ""
        year = item.get("year")

    folder = os.path.basename(
        os.path.normpath(item.get("path", "") or item.get("folderPath"))
    )

    # Extract poster URL from images
    poster_url = extract_poster_url(item)

    if arr_type == "radarr":
        movie_file = item.get("movieFile") or {}
        file_id = movie_file.get("id")

        # Extract additional metadata for advanced search filtering
        certification = item.get("certification")

        # Extract studio/network from production companies or studio
        studio = item.get("studio") or ""
        if not studio:
            # Try to get from production companies if available
            companies = item.get("productionCompanies", [])
            if companies and isinstance(companies, list):
                # Extract name from company dict if it's a dict, otherwise use as string
                first_company = companies[0]
                if isinstance(first_company, dict):
                    studio = first_company.get("name", str(first_company))
                else:
                    studio = str(first_company)
            elif companies:
                studio = str(companies)

        # Extract genres - handle both list of strings and list of objects
        genres = []
        genre_data = item.get("genres", [])
        if isinstance(genre_data, list):
            for genre in genre_data:
                if isinstance(genre, str):
                    genres.append(genre)
                elif isinstance(genre, dict) and genre.get("name"):
                    genres.append(genre["name"])

        # Skip user ratings - inconsistent between Radarr/Sonarr
        user_rating = None

        # Debug logging for extracted metadata
        if logger and (genres or certification or studio):
            logger.debug(
                f"Extracted metadata for {item.get('title')}: "
                f"genres={genres}, rating={certification}, studio={studio}"
            )

        return {
            "title": unidecode(html.unescape(title or "")),
            "year": year,
            "media_id": item.get("id"),
            "arr_id": item.get("id"),  # ARR media ID for direct API operations
            "tmdb_id": item.get("tmdbId"),
            "imdb_id": item.get("imdbId"),
            "monitored": item.get("monitored"),
            "status": item.get("status"),
            "root_folder": item.get("rootFolderPath"),
            "quality_profile": item.get("qualityProfileId"),
            "normalized_title": normalize_titles(title_val or ""),
            "path": item.get("path"),
            "path_name": os.path.basename(item.get("path", "") or ""),
            "original_title": item.get("originalTitle"),
            "secondary_year": item.get("secondaryYear"),
            "alternate_titles": alternate_titles,
            "normalized_alternate_titles": normalized_alternate_titles,
            "file_id": file_id,
            "folder": folder,
            "media_file": movie_file.get("relativePath"),  # e.g. "Movie (2003).mkv"
            "normalized_folder": normalize_titles(folder or ""),
            "has_file": item.get("hasFile"),
            "has_content": bool(item.get("hasFile")),
            "release_date": first_release_date(
                item, ("inCinemas", "digitalRelease", "physicalRelease"), year
            ),
            "tags": tag_names,
            "seasons": None,
            "season_numbers": None,
            "poster_url": poster_url,
            # Advanced search filtering fields
            "rating": certification,  # Content rating (PG, R, etc.)
            "user_rating": user_rating,  # User/critic rating
            "studio": studio,  # Production studio
            "edition": None,  # Not typically available from ARR
            "runtime": item.get("runtime"),  # Duration in minutes
            "language": extract_language_code(
                item.get("originalLanguage")
            ),  # Original language
            "genre": json.dumps(genres) if genres else None,  # JSON string of genres
        }
    elif arr_type == "lidarr":
        # Build album list (analogous to Sonarr seasons)
        album_list = []
        if include_episode and episode_lookup:
            albums_raw = episode_lookup(item.get("id")) or []
            for idx, album in enumerate(albums_raw):
                album_stats = album.get("statistics") or {}
                album_list.append(
                    {
                        "season_number": idx,  # Position index for compatibility
                        "album_id": album.get("id"),
                        "album_title": album.get("title", ""),
                        "foreign_album_id": album.get("foreignAlbumId", ""),
                        "monitored": album.get("monitored", False),
                        # Album is "in library" when any track file is present —
                        # the Lidarr analogue of a movie's hasFile / a season's
                        # episodeFileCount. Drives has_content on the album row.
                        "has_content": bool(
                            album_stats.get("trackFileCount")
                            or album_stats.get("sizeOnDisk")
                        ),
                        # ISO date portion of the album's releaseDate — gates
                        # "missing" vs "upcoming" in stats (a future album isn't
                        # missing, it's not out yet). None when Lidarr has no date.
                        "release_date": (album.get("releaseDate") or "")[:10] or None,
                        "episode_data": [],  # Albums don't have sub-items to search
                    }
                )

        # Extract genres
        genres = []
        genre_data = item.get("genres", [])
        if isinstance(genre_data, list):
            for genre in genre_data:
                if isinstance(genre, str):
                    genres.append(genre)
                elif isinstance(genre, dict) and genre.get("name"):
                    genres.append(genre["name"])

        # Debug logging
        if logger and genres:
            logger.debug(
                f"Extracted metadata for {item.get('artistName')}: genres={genres}"
            )

        artist_name = item.get("artistName") or item.get("name") or title or ""

        return {
            "title": unidecode(html.unescape(artist_name)),
            "year": year,
            "media_id": item.get("id"),
            "arr_id": item.get("id"),
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "musicbrainz_id": item.get("foreignArtistId"),
            "monitored": item.get("monitored"),
            "status": item.get("status"),
            "root_folder": item.get("rootFolderPath"),
            "quality_profile": item.get("qualityProfileId")
            or item.get("metadataProfileId"),
            "normalized_title": normalize_titles(artist_name),
            "path": item.get("path"),
            "path_name": os.path.basename(item.get("path", "") or ""),
            "original_title": None,
            "secondary_year": None,
            "alternate_titles": alternate_titles,
            "normalized_alternate_titles": normalized_alternate_titles,
            "file_id": None,
            "folder": folder,
            "normalized_folder": normalize_titles(folder or ""),
            "has_file": None,
            # Artist is "in library" when it has any track files on disk
            # (statistics aggregate over all its albums). Per-album presence is
            # carried separately on each album row via the album_list above.
            "has_content": bool(
                (item.get("statistics") or {}).get("trackFileCount")
                or (item.get("statistics") or {}).get("sizeOnDisk")
            ),
            "tags": tag_names,
            "seasons": album_list if album_list else None,
            "season_numbers": None,
            "poster_url": poster_url,
            "rating": None,
            "user_rating": None,
            "studio": item.get("disambiguation") or "",
            "edition": None,
            "runtime": None,
            "language": None,
            "genre": json.dumps(genres) if genres else None,
        }
    else:
        season_list = []
        for season in item.get("seasons", []) or []:
            season_number = season.get("seasonNumber")
            episode_list = []
            if include_episode and episode_lookup and season_number is not None:
                episode_data = episode_lookup(item.get("id"), season_number) or []
                episode_list = [
                    {
                        "episode_number": ep.get("episodeNumber"),
                        "monitored": ep.get("monitored"),
                        "episode_file_id": ep.get("episodeFileId"),
                        "episode_id": ep.get("id"),
                        "has_file": ep.get("hasFile"),
                    }
                    for ep in episode_data
                    if ep
                ]
            try:
                stats = season.get("statistics") or {}
                # `episodeCount` from Sonarr is the count of AIRED episodes,
                # not downloaded ones — so a current-season show with no
                # files still has episodeCount > 0. `episodeFileCount` is
                # what we actually want for has_content: episodes present
                # on disk. Without this distinction, unmatched_assets shows
                # every future season the user hasn't grabbed yet.
                status = stats.get("episodeCount", 0) == stats.get(
                    "totalEpisodeCount", 0
                )
                season_stats = stats.get("episodeFileCount", 0)
                # Episode-unit counts for Library Statistics:
                #   episode_files  = downloaded (on disk)
                #   aired_episodes = aired/available (Sonarr's episodeCount)
                #   total_episodes = all incl. unaired (totalEpisodeCount)
                # missing = aired - downloaded; upcoming = total - aired.
                aired_episodes = stats.get("episodeCount", 0)
                total_episodes = stats.get("totalEpisodeCount", 0)
            except Exception:
                status = False
                season_stats = 0
                aired_episodes = 0
                total_episodes = 0
            season_list.append(
                {
                    "season_number": season_number,
                    "monitored": season.get("monitored"),
                    "season_pack": status,
                    "season_has_episodes": season_stats,
                    "episode_files": season_stats,
                    "aired_episodes": aired_episodes,
                    "total_episodes": total_episodes,
                    "episode_data": episode_list,
                }
            )
        # Extract additional metadata for advanced search filtering (Sonarr)
        certification = item.get("certification")

        # Extract network/studio
        network = item.get("network") or item.get("studio") or ""

        # Extract genres - handle both list of strings and list of objects
        genres = []
        genre_data = item.get("genres", [])
        if isinstance(genre_data, list):
            for genre in genre_data:
                if isinstance(genre, str):
                    genres.append(genre)
                elif isinstance(genre, dict) and genre.get("name"):
                    genres.append(genre["name"])

        # Skip user ratings - inconsistent between Radarr/Sonarr
        user_rating = None

        # Debug logging for extracted metadata
        if logger and (genres or certification or network):
            logger.debug(
                f"Extracted metadata for {item.get('title')}: "
                f"genres={genres}, rating={certification}, network={network}"
            )

        # Calculate average runtime from seasons if available
        avg_runtime = item.get("runtime")
        if not avg_runtime and season_list:
            # Try to calculate from season data if available
            total_runtime = 0
            episode_count = 0
            for season in season_list:
                stats = season.get("statistics", {})
                if stats.get("totalEpisodeCount"):
                    # Estimate based on typical TV episode length (varies by genre/network)
                    total_runtime += (
                        stats.get("totalEpisodeCount", 0) * 45
                    )  # Assume 45 min episodes
                    episode_count += stats.get("totalEpisodeCount", 0)

            if episode_count > 0:
                avg_runtime = total_runtime // episode_count

        return {
            "title": unidecode(html.unescape(title or "")),
            "year": year,
            "media_id": item.get("id"),
            "arr_id": item.get("id"),  # ARR media ID for direct API operations
            "tmdb_id": item.get("tmdbId"),
            "tvdb_id": item.get("tvdbId"),
            "imdb_id": item.get("imdbId"),
            "monitored": item.get("monitored"),
            "status": item.get("status"),
            "root_folder": item.get("rootFolderPath"),
            "quality_profile": item.get("qualityProfileId"),
            "normalized_title": normalize_titles(title_val or ""),
            "path": item.get("path"),
            "path_name": os.path.basename(item.get("path", "") or ""),
            "original_title": item.get("originalTitle"),
            "secondary_year": item.get("secondaryYear"),
            "alternate_titles": alternate_titles,
            "normalized_alternate_titles": normalized_alternate_titles,
            "file_id": None,
            "folder": folder,
            "normalized_folder": normalize_titles(folder or ""),
            "has_file": None,
            "release_date": first_release_date(item, ("firstAired",), year),
            "has_content": any(
                (s.get("season_has_episodes") or 0) > 0 for s in season_list
            ),
            "tags": tag_names,
            "season_number": None,
            "media_folder": None,
            "seasons": season_list,
            "poster_url": poster_url,
            # Advanced search filtering fields
            "rating": certification,  # Content rating (TV-MA, TV-14, etc.)
            "user_rating": user_rating,  # User/critic rating
            "studio": network,  # TV Network/Studio
            "edition": None,  # Not typically available from ARR
            "runtime": avg_runtime,  # Average episode runtime in minutes
            "language": extract_language_code(
                item.get("originalLanguage")
            ),  # Original language
            "genre": json.dumps(genres) if genres else None,  # JSON string of genres
        }
