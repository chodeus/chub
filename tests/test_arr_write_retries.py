"""A write that got a server error is never sent again; reads and rate-limited writes are."""

import io
import json
import socket

import pytest
import requests
import urllib3

from backend.util import arr as arr_mod
from backend.util.arr import (
    ARRAuthenticationError,
    ARRConnectionError,
    ARRPermanentError,
    ARRTemporaryError,
    BaseARRClient,
    RetryHandler,
)
from tests.conftest import StubLogger


def _response(status, body):
    """A real requests.Response: one with a 4xx/5xx status is falsy."""
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


class _Session:
    """Answers each request with the next status; an exception in the list is raised."""

    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.methods = []
        self.timeout = 5

    def request(self, method, endpoint, **_kwargs):
        self.methods.append(method)
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(status, Exception):
            raise status
        return _response(status, {"id": 1})

    def get(self, endpoint, **kwargs):
        return self.request("GET", endpoint, **kwargs)


def _client(monkeypatch, statuses):
    sleeps = []
    monkeypatch.setattr(arr_mod.time, "sleep", sleeps.append)
    client = BaseARRClient.__new__(BaseARRClient)
    client.logger = StubLogger()
    client.retry_handler = RetryHandler()
    client.session = _Session(statuses)
    client.timeout = 5
    client.url = "http://arr.test"
    client.api_version = "v3"
    client.sleeps = sleeps
    return client


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
@pytest.mark.parametrize("status", [500, 503])
def test_a_write_that_got_a_server_error_is_sent_once(monkeypatch, method, status):
    client = _client(monkeypatch, [status, 200])

    result = client._request_with_retries(method, "http://arr.test/api/v3/command")

    assert result is None
    assert client.session.methods == [method]


def test_a_read_that_got_a_server_error_is_tried_again(monkeypatch):
    client = _client(monkeypatch, [500, 200])

    result = client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert result == {"id": 1}
    assert client.session.methods == ["GET", "GET"]


@pytest.mark.parametrize("status", [400, 409])
def test_a_read_the_instance_refused_as_bad_is_not_tried_again(monkeypatch, status):
    client = _client(monkeypatch, [status, 200])

    result = client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert result is None
    assert client.session.methods == ["GET"]


def test_a_rate_limited_write_is_tried_again(monkeypatch):
    client = _client(monkeypatch, [429, 200])

    result = client._request_with_retries("POST", "http://arr.test/api/v3/command")

    assert result == {"id": 1}
    assert client.session.methods == ["POST", "POST"]


def test_retry_decisions_default_to_a_read():
    retry = RetryHandler().should_retry(0, ARRTemporaryError("Server error: 500"))

    assert retry is True


def test_a_read_that_keeps_failing_stops_after_its_last_try(monkeypatch):
    """Five tries and four waits: the last failure is reported, not retried."""
    client = _client(monkeypatch, [503])

    result = client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert result is None
    assert client.session.methods == ["GET"] * 5
    assert len(client.sleeps) == 4
    assert len(client.logger.messages["warning"]) == 4
    assert client.logger.messages["error"] == [
        "GET request to http://arr.test/api/v3/series failed after 5 attempt(s) "
        "(HTTP 503): ARRTemporaryError: Server error: 503. "
        "Hint: Service Unavailable - Service may be down or overloaded"
    ]


def test_a_failed_write_is_one_error_naming_its_status(monkeypatch):
    """The status the instance answered is named; payload and body go to DEBUG."""
    client = _client(monkeypatch, [500])

    client._request_with_retries(
        "POST", "http://arr.test/api/v3/command", json={"name": "RefreshSeries"}
    )

    assert client.logger.messages["error"] == [
        "POST request to http://arr.test/api/v3/command failed after 1 attempt(s) "
        "(HTTP 500): ARRTemporaryError: Server error: 500. "
        "Hint: Internal Server Error - Check service logs, may be temporary"
    ]
    assert client.logger.messages["debug"] == [
        "Payload: {'name': 'RefreshSeries'}",
        'Response: {"id": 1}',
    ]


def test_a_failure_with_no_answer_does_not_name_an_earlier_status(monkeypatch):
    """A 503 then a read timeout: the error says no response came."""
    slow = requests.ReadTimeout("Read timed out")
    client = _client(monkeypatch, [503, slow])

    client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert client.session.methods == ["GET", "GET"]
    assert client.logger.messages["error"] == [
        "GET request to http://arr.test/api/v3/series failed after 2 attempt(s) "
        "(no response): ReadTimeout: Read timed out. "
        "Hint: No HTTP response received. Check if the service is running and URL "
        "is correct."
    ]


def test_a_status_check_that_keeps_failing_names_the_server_error(monkeypatch):
    """The connect check stops after its last try with the error it got."""
    client = _client(monkeypatch, [503])

    with pytest.raises(ARRConnectionError, match="Server error: 503"):
        client._get_system_status_with_retry()

    assert client.session.methods == ["GET"] * 5
    assert len(client.sleeps) == 4


def test_a_connect_that_keeps_failing_is_one_error_line(monkeypatch):
    """The connect failure is the one ERROR (one notification); the check warns."""
    monkeypatch.setattr(arr_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        requests.Session, "get", lambda self, url, **kw: _response(503, {})
    )
    logger = StubLogger()

    with pytest.raises(ARRConnectionError):
        BaseARRClient("http://arr.test", "key", logger)

    assert logger.messages["error"] == [
        "Connection failed for http://arr.test: Connection verification failed: "
        "System status check failed: Server error: 503"
    ]


def test_an_instance_name_that_cannot_be_read_is_none(monkeypatch):
    client = _client(monkeypatch, [503])

    name = client.get_instance_name()

    assert name is None


def test_a_read_whose_connection_was_refused_is_tried_again(monkeypatch):
    refused = requests.ConnectionError("Connection refused")
    client = _client(monkeypatch, [refused, 200])

    result = client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert result == {"id": 1}
    assert client.session.methods == ["GET", "GET"]


def test_a_write_whose_connection_was_refused_is_sent_once(monkeypatch):
    refused = requests.ConnectionError("Connection refused")
    client = _client(monkeypatch, [refused, 200])

    result = client._request_with_retries("POST", "http://arr.test/api/v3/command")

    assert result is None
    assert client.session.methods == ["POST"]


@pytest.mark.parametrize(
    "failure",
    [
        requests.ReadTimeout("Read timed out"),
        requests.ConnectTimeout("Connect timed out"),
        requests.exceptions.SSLError("certificate verify failed"),
    ],
    ids=["read-timeout", "connect-timeout", "certificate"],
)
def test_a_read_that_timed_out_or_failed_its_certificate_is_not_tried_again(
    monkeypatch, failure
):
    client = _client(monkeypatch, [failure, 200])

    result = client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert result is None
    assert client.session.methods == ["GET"]
    assert client.sleeps == []


def test_a_connect_refused_once_still_connects(monkeypatch):
    """An *arr restarting refuses the first status check; the next try connects."""
    monkeypatch.setattr(arr_mod.time, "sleep", lambda _s: None)
    answers = [
        requests.ConnectionError("Connection refused"),
        _response(200, {"appName": "Sonarr", "instanceName": "Sonarr"}),
    ]

    def get(_session, _url, **_kwargs):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(requests.Session, "get", get)

    client = BaseARRClient("http://arr.test", "key", StubLogger())

    assert client.connect_status is True
    assert client.instance_name == "Sonarr"


class _Stalled(io.RawIOBase):
    """A socket that sent the headers, then nothing within the read timeout."""

    def readable(self):
        return True

    def readinto(self, _buffer):
        raise socket.timeout("timed out")


def _whole():
    return io.BytesIO(b'{"id": 1}'.ljust(100))


def _broken_off():
    return io.BytesIO(b'{"id":')


class _Adapter(requests.adapters.HTTPAdapter):
    """Real requests and urllib3 over a fake socket: each answer's body in turn."""

    def __init__(self, bodies):
        super().__init__()
        self.bodies, self.sent = list(bodies), 0

    def send(self, request, **_kwargs):
        self.sent += 1
        raw = urllib3.HTTPResponse(
            body=self.bodies.pop(0)(),
            headers={"Content-Length": "100"},
            status=200,
            preload_content=False,
        )
        return self.build_response(request, raw)


def _over_requests(monkeypatch, bodies):
    client = _client(monkeypatch, [200])
    adapter = _Adapter(bodies)
    client.session = requests.Session()
    client.session.mount("http://", adapter)
    return client, adapter


def test_a_read_whose_answer_broke_off_is_tried_again(monkeypatch):
    """An *arr restarting mid-answer: requests raises ChunkedEncodingError."""
    client, adapter = _over_requests(monkeypatch, [_broken_off, _whole])

    result = client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert result == {"id": 1}
    assert adapter.sent == 2


def test_a_read_whose_answer_stalled_is_not_tried_again(monkeypatch):
    """A timeout part-way through the answer, which requests calls ConnectionError."""
    client, adapter = _over_requests(monkeypatch, [_Stalled, _whole])

    result = client._request_with_retries("GET", "http://arr.test/api/v3/series")

    assert result is None
    assert adapter.sent == 1
    assert client.sleeps == []


_REFUSED = "GET request to http://arr.test/api/v3/series failed after 1 attempt(s) "


def _refused(monkeypatch, status, raised):
    """A read the *arr refused for good, sent once; returns the client."""
    client = _client(monkeypatch, [status])
    with pytest.raises(raised):
        client._request_with_retries(
            "GET", "http://arr.test/api/v3/series", params={"term": "x"}
        )
    return client


def test_a_rejected_key_is_one_error_naming_its_status(monkeypatch):
    client = _refused(monkeypatch, 401, ARRAuthenticationError)

    assert client.session.methods == ["GET"]
    assert client.logger.messages["error"] == [
        _REFUSED + "(HTTP 401): ARRAuthenticationError: API request unauthorized. "
        "Hint: Unauthorized - Verify API key is correct and has proper permissions"
    ]
    assert client.logger.messages["debug"] == [
        "Query Params: {'term': 'x'}",
        'Response: {"id": 1}',
    ]


def test_a_read_that_404s_is_left_to_the_caller_and_logged_at_debug(monkeypatch):
    """A read's 404 can mean "not there": no ERROR, so no failure notification."""
    client = _refused(monkeypatch, 404, ARRPermanentError)

    assert client.session.methods == ["GET"]
    assert client.logger.messages["error"] == []
    assert client.logger.messages["debug"] == [
        _REFUSED + "(HTTP 404): ARRPermanentError: Endpoint not found: "
        "http://arr.test/api/v3/series. Hint: Not Found - Endpoint may be "
        "incorrect or resource doesn't exist",
        "Query Params: {'term': 'x'}",
        'Response: {"id": 1}',
    ]


@pytest.mark.parametrize(
    "method, errors",
    [("DELETE", 0), ("POST", 1), ("PUT", 1)],
    ids=["delete", "post", "put"],
)
def test_a_write_that_404s_is_a_failure_but_a_delete_is_already_done(
    monkeypatch, method, errors
):
    client = _client(monkeypatch, [404])

    with pytest.raises(ARRPermanentError):
        client._request_with_retries(method, "http://arr.test/api/v3/movie/7")

    assert len(client.logger.messages["error"]) == errors


@pytest.mark.parametrize(
    "client_type, one",
    [
        (arr_mod.RadarrClient, "get_movie"),
        (arr_mod.SonarrClient, "get_show"),
        (arr_mod.LidarrClient, "get_artist"),
    ],
    ids=["radarr", "sonarr", "lidarr"],
)
@pytest.mark.parametrize("every", [True, False], ids=["all", "one"])
def test_an_unreadable_arr_is_one_error_not_one_per_read(
    monkeypatch, client_type, one, every
):
    """The tag list is not read after the media read failed: one ERROR per outage."""
    arr = client_type.__new__(client_type)
    arr.__dict__.update(_client(monkeypatch, [503]).__dict__)

    got = arr.get_all_media() if every else getattr(arr, one)(7)

    assert (got or None, len(arr.logger.messages["error"])) == (None, 1)
