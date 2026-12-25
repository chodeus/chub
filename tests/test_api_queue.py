"""GET /api/queue/stuck: the real route, module and *arr clients over a fake *arr, with a config file on disk."""

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import queue as queue_api
from backend.util.config import ChubConfig, InstanceDetail, save_config
from tests.conftest import StubLogger
from tests.test_queue_cleanarr import (  # noqa: F401  (arr is a fixture)
    APPS,
    REMUX_1080P,
    WEB_1080P,
    _album,
    _hours_ago,
    _movie,
    _quality,
    _season,
    arr,
)


@pytest.fixture
def read_page(monkeypatch, tmp_path):
    """The page's data for a saved config that has the three *arrs."""
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(queue_api, "get_module_logger", lambda *_a: StubLogger())

    def _read(enabled=True, **settings):
        config = ChubConfig()
        for kind, (url, _name, _version) in APPS.items():
            getattr(config.instances, kind)[f"my_{kind}"] = InstanceDetail(url=url, api="secret-key", enabled=enabled)
        settings = {"instances": [f"my_{kind}" for kind in APPS], **settings}
        for key, value in settings.items():
            setattr(config.queue_cleanarr, key, value)
        save_config(config)
        app = FastAPI()
        app.include_router(queue_api.router)
        response = TestClient(app).get("/api/queue/stuck")
        assert response.status_code == 200
        assert "secret-key" not in response.text
        return response.json()["data"]

    return _read


def test_each_download_comes_with_its_instance_its_need_and_what_the_arr_says(arr, read_page):  # noqa: F811
    _movie(arr, _quality(REMUX_1080P), _quality(WEB_1080P))
    _season(arr, {1: 11, 2: 12, 3: 0})
    _album(arr, {7: 70}, added=_hours_ago(1))

    page = read_page(dry_run=False)

    assert page["downloads"] == [
        {
            "instance": "my_radarr (Radarr)",
            "id": 850431386,
            "title": "Some Movie 1990",
            "status": "would_move",
            "reason": "the library already has as good a file for all of it",
            "messages": ["Not an upgrade for existing file(s)"],
        },
        {
            "instance": "my_sonarr (Sonarr)",
            "id": 101,
            "title": "Show S05",
            "status": "needs_you",
            "reason": "the library has no file for 1 episode of it",
            "messages": ["Not an upgrade for existing file(s)"],
        },
        {
            "instance": "my_lidarr (Lidarr)",
            "id": 77,
            "title": "Artist - Album",
            "status": "waiting",
            "reason": "grabbed less than 24 hours ago",
            "messages": ["Not an upgrade for existing file(s)"],
        },
    ]
    assert page["read"] == ["my_radarr (Radarr)", "my_sonarr (Sonarr)", "my_lidarr (Lidarr)"]
    assert (page["unread"], page["instances_selected"], page["dry_run"]) == ([], True, False)


def test_reading_the_page_moves_nothing_even_with_dry_run_off(arr, read_page):  # noqa: F811
    _movie(arr, _quality(REMUX_1080P), _quality(WEB_1080P))

    read_page(dry_run=False)

    assert arr.writes == []


def test_an_unread_queue_is_named_and_the_others_still_show(arr, read_page):  # noqa: F811
    _movie(arr, _quality(REMUX_1080P), _quality(WEB_1080P))
    arr.answer("sonarr", "queue", 500)

    page = read_page()

    assert page["unread"] == ["my_sonarr (Sonarr)"]
    assert [d["instance"] for d in page["downloads"]] == ["my_radarr (Radarr)"]


def test_no_instance_picked_reads_no_queue(arr, read_page):  # noqa: F811
    _movie(arr, _quality(REMUX_1080P), _quality(WEB_1080P))

    page = read_page(instances=None)

    assert (page["downloads"], page["unread"], page["instances_selected"]) == ([], [], False)


def test_a_picked_instance_that_is_disabled_is_named(arr, read_page):  # noqa: F811
    page = read_page(enabled=False)

    assert (page["read"], page["unread"], page["instances_selected"]) == ([], [], True)
    assert page["unusable"] == ["my_radarr", "my_sonarr", "my_lidarr"]


def test_a_picked_instance_that_is_gone_is_named_beside_one_that_was_read(arr, read_page):  # noqa: F811
    page = read_page(instances=["my_radarr", "deleted_radarr"])

    assert page["read"] == ["my_radarr (Radarr)"]
    assert page["unusable"] == ["deleted_radarr"]


def test_a_download_the_arr_cannot_read_is_not_left_for_you_to_remove(arr, read_page):  # noqa: F811
    _movie(arr, _quality(REMUX_1080P), _quality(WEB_1080P))
    arr.answer("radarr", "manualimport/HASH1", 500)

    [download] = read_page()["downloads"]

    assert download["status"] == "failed"
