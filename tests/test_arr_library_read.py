"""A failed library read is None, never empty; a refused item list raises."""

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
    """Answers each request by its path after the API version, query left off."""

    def __init__(self, answers):
        self.answers = answers
        self.paths = []
        self.headers = {}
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

    def close(self):
        pass


def library_client(monkeypatch, cls, answers):
    """A real client whose HTTP answers come from ``answers``."""
    monkeypatch.setattr(arr_mod.time, "sleep", lambda _s: None)
    client = cls.__new__(cls)
    client.logger = StubLogger()
    client.retry_handler = RetryHandler()
    client.session = LibrarySession(answers)
    client.headers = {}
    client.timeout = 5
    client.url = "http://arr.test"
    # the per-series and per-artist reads each open a private session
    monkeypatch.setattr(arr_mod.requests, "Session", lambda: LibrarySession(answers))
    return client


@pytest.mark.parametrize("cls, resource", CLIENTS)
@pytest.mark.parametrize(
    "answer",
    [(500, {"message": "database is locked"}), (200, "<html>login</html>")],
    ids=["server-error", "not-json"],
)
def test_a_library_that_could_not_be_read_is_none(monkeypatch, cls, resource, answer):
    client = library_client(monkeypatch, cls, {resource: answer})

    media = client.get_all_media()

    assert media is None
    assert "tag" not in client.session.paths


@pytest.mark.parametrize("cls, resource", CLIENTS)
def test_an_empty_library_is_an_empty_list(monkeypatch, cls, resource):
    client = library_client(monkeypatch, cls, {resource: (200, [])})

    media = client.get_all_media()

    assert media == []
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


@pytest.mark.parametrize("cls, resource", CLIENTS)
@pytest.mark.parametrize(
    "answer",
    [(500, {"message": "database is locked"}), (200, "<html>login</html>")],
    ids=["server-error", "not-json"],
)
def test_a_library_whose_tags_could_not_be_read_is_none(
    monkeypatch, cls, resource, answer
):
    """Named by id, a tag reads as gone: Labelarr would take its label off in Plex."""
    item = {"id": 5, "title": "Arrival", "path": "/media/Arrival", "tags": [3]}
    answers = {resource: (200, [item]), f"{resource}/5": (200, item), "tag": answer}
    client = library_client(monkeypatch, cls, answers)
    get_one = {"movie": "get_movie", "series": "get_show", "artist": "get_artist"}

    library = client.get_all_media()
    one = getattr(client, get_one[resource])(5)

    assert library is None
    assert one is None
    assert client.logger.messages["error"], "a job says that the log names why"


@pytest.mark.parametrize(
    "answer, profiles, names",
    [
        ((200, [{"id": 4, "name": "UHD"}]), [{"id": 4, "name": "UHD"}], {"UHD": 4}),
        ((500, {"message": "database is locked"}), None, None),
        ((200, "<html>login</html>"), None, None),
    ],
    ids=["read", "server-error", "not-json"],
)
def test_quality_profiles_that_could_not_be_read_are_none(monkeypatch, answer, profiles, names):
    client = library_client(monkeypatch, RadarrClient, {"qualityprofile": answer})

    read = client.get_quality_profiles()
    read_names = client.get_quality_profile_names()

    assert read == profiles
    assert read_names == names


SERIES = {
    "id": 7,
    "title": "Severance",
    "path": "/tv/Severance",
    "tags": [],
    "seasons": [{"seasonNumber": 1, "monitored": True}],
}
ARTIST = {"id": 3, "artistName": "Low", "path": "/music/Low", "tags": []}
EPISODES = [
    {"id": 1, "seasonNumber": 1, "episodeNumber": 1, "monitored": True},
    {"id": 2, "seasonNumber": 1, "episodeNumber": 2, "monitored": False},
]


def test_a_series_carries_its_episodes_by_season(monkeypatch):
    client = library_client(
        monkeypatch,
        SonarrClient,
        {"series": (200, [SERIES]), "tag": (200, []), "episode": (200, EPISODES)},
    )

    [series] = client.get_all_media(include_episode=True)

    assert [
        [ep["episode_number"] for ep in season["episode_data"]]
        for season in series["seasons"]
    ] == [[1, 2]]


def test_an_artist_carries_its_albums(monkeypatch):
    client = library_client(
        monkeypatch,
        LidarrClient,
        {
            "artist": (200, [ARTIST]),
            "tag": (200, []),
            "album": (200, [{"id": 30, "title": "Things We Lost"}]),
        },
    )

    [artist] = client.get_all_media(include_episode=True)

    assert [album["album_title"] for album in artist["seasons"]] == ["Things We Lost"]


@pytest.mark.parametrize(
    "cls, answers",
    [
        pytest.param(
            SonarrClient,
            {"series": (200, [SERIES]), "tag": (200, []), "episode": (500, {})},
            id="sonarr-episodes",
        ),
        pytest.param(
            LidarrClient,
            {"artist": (200, [ARTIST]), "tag": (200, []), "album": (500, {})},
            id="lidarr-albums",
        ),
        pytest.param(
            LidarrClient,
            {"artist": (200, [ARTIST]), "tag": (200, []), "album": (200, "<html/>")},
            id="lidarr-albums-not-json",
        ),
        pytest.param(
            SonarrClient,
            {"series": (200, [SERIES]), "tag": (200, []), "episode": (401, {})},
            id="sonarr-episodes-refused",
        ),
        pytest.param(
            LidarrClient,
            {"artist": (200, [ARTIST]), "tag": (200, []), "album": (401, {})},
            id="lidarr-albums-refused",
        ),
    ],
)
def test_an_item_whose_children_could_not_be_read_fails_the_library_read(
    monkeypatch, cls, answers
):
    """A series without its episodes, or an artist without its albums, is no library."""
    client = library_client(monkeypatch, cls, answers)

    media = client.get_all_media(include_episode=True)

    assert media is None
