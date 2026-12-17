"""A library read that failed is None, never an empty library."""

import json

import pytest
import requests

from backend.util import arr as arr_mod
from backend.util.arr import LidarrClient, RadarrClient, RetryHandler, SonarrClient
from tests.conftest import StubLogger

CLIENTS = [
    pytest.param(RadarrClient, "movie", id="radarr"),
    pytest.param(SonarrClient, "series", id="sonarr"),
    pytest.param(LidarrClient, "artist", id="lidarr"),
]


class LibrarySession:
    """Answers each request by the first path segment after the API version."""

    def __init__(self, answers):
        self.answers = answers
        self.paths = []
        self.timeout = 5

    def request(self, method, endpoint, **_kwargs):
        path = endpoint.split("/api/", 1)[1].split("/", 1)[1].split("?")[0]
        self.paths.append(path)
        status, body = self.answers[path]
        response = requests.Response()
        response.status_code = status
        text = body if isinstance(body, str) else json.dumps(body)
        response._content = text.encode()
        return response

    def get(self, endpoint, **kwargs):
        return self.request("GET", endpoint, **kwargs)


def library_client(monkeypatch, cls, answers):
    """A real client whose HTTP answers come from ``answers``."""
    monkeypatch.setattr(arr_mod.time, "sleep", lambda _s: None)
    client = cls.__new__(cls)
    client.logger = StubLogger()
    client.retry_handler = RetryHandler()
    client.session = LibrarySession(answers)
    client.timeout = 5
    client.url = "http://arr.test"
    return client


@pytest.mark.parametrize("cls, resource", CLIENTS)
@pytest.mark.parametrize(
    "answer",
    [(500, {"message": "database is locked"}), (200, "<html>login</html>")],
    ids=["server-error", "not-json"],
)
def test_a_library_that_could_not_be_read_is_none(monkeypatch, cls, resource, answer):
    client = library_client(monkeypatch, cls, {resource: answer})

    assert client.get_all_media() is None
    assert "tag" not in client.session.paths


@pytest.mark.parametrize("cls, resource", CLIENTS)
def test_an_empty_library_is_an_empty_list(monkeypatch, cls, resource):
    client = library_client(monkeypatch, cls, {resource: (200, [])})

    assert client.get_all_media() == []
    assert client.logger.messages["error"] == []


@pytest.mark.parametrize("cls, resource", CLIENTS)
def test_a_library_read_names_each_item_and_its_tags(monkeypatch, cls, resource):
    item = {"id": 5, "title": "Arrival", "path": "/media/Arrival", "tags": [3]}
    client = library_client(
        monkeypatch,
        cls,
        {resource: (200, [item]), "tag": (200, [{"id": 3, "label": "keep"}])},
    )

    media = client.get_all_media()

    assert [(m["arr_id"], m["title"], m["tags"]) for m in media] == [
        (5, "Arrival", ["keep"])
    ]
