"""A run's message goes to the destinations that ask for its type: something to report, or nothing."""

import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import notifications as notifications_api
from backend.extensions.poster_self_heal.manifest import notification_formatters
from backend.modules.nohl import Nohl
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import ChubConfig, NotificationEvents, load_config
from backend.util.notification import NotificationManager

NEWS, QUIET = "https://discord.com/api/webhooks/1/news", "https://discord.com/api/webhooks/2/quiet"


@pytest.fixture
def told(monkeypatch):
    """told(module, output): which of the two channels, news or quiet, the run's message reached."""
    monkeypatch.setattr("backend.extensions.extension_notification_formatters", notification_formatters)
    posted = []
    monkeypatch.setattr(
        NotificationManager, "safe_post",
        lambda _self, url, _payload: posted.append(url) or SimpleNamespace(status_code=204, text=""),
    )
    config = ChubConfig.model_validate({"notifications": {"destinations": [
        {"id": "n", "modules": ["__ALL__"], "config": {"webhook": NEWS},
         "events": {"success": True, "nothing_to_report": False}},
        {"id": "q", "modules": ["__ALL__"], "config": {"webhook": QUIET},
         "events": {"success": False, "nothing_to_report": True}},
    ]}})

    def send(module, output):
        posted.clear()
        NotificationManager(config, logging.getLogger("chub.notification"), module).send_notification(output)
        return [{NEWS: "news", QUIET: "quiet"}[url] for url in posted]

    return send


def _uploaded(success=True, message="", placed=(), **payload):
    return PosterRenamerr._plex_notification(
        {"success": success, "message": message, "payload": payload}, list(placed)
    )


def _artwork(**entry):
    return {"logo": [{"title": "Dune", "year": 2021, "applied": False, "failed": False, **entry}]}


def _synced(failed=0, **counters):
    return {"total": 3, "succeeded": 3 - failed, "failed": failed, "elapsed": 5,
            "agg_counters": counters, "items": []}


def _searched(**run):
    return {"server_name": "Lidarr", "instance_type": "lidarr", "data": [], "budget": 5, "total_count": 9,
            "searches_attempted": 5, "items_searched": 1, "child_searches": 5, "pending_grabs": 1, **run}


def _grabbed():
    return _searched(data=[{"title": "Nirvana", "grabs": [{"download_id": "a"}]}])


def _nohl(*movies):
    scanned = {"/media": {"movies": list(movies), "series": []}}
    return {"scanned": scanned, "resolved": {},
            "summary": Nohl.build_summary(scanned, {}, {"movies": [], "series": []})}


def _unmatched(count):
    return {"summary": [["Type", "Total", "Unmatched", "Percent Complete"], ["Movies", 10, count, "x"]]}


def _relinked(*folders):
    return [{"source_dir": f"/media/{i}", **folder} for i, folder in enumerate(folders)]


STUCK = {"title": "Nirvana", "queue_imports": [{"state": "stuck", "messages": ["No files found"]}]}


@pytest.mark.parametrize("module, output", [
    ("poster_renamerr", _uploaded()),
    ("poster_renamerr", _uploaded(success=False, not_in_plex=2)),
    ("poster_renamerr", {}),
    ("asset_renamerr", {"logo": []}),
    ("asset_renamerr", _artwork()),
    ("sync_gdrive", _synced(copied=0)),
    ("poster_self_heal", {"scanned": 204}),
    ("upgradinatorr", {"lidarr": _searched()}),
    ("upgradinatorr", {"lidarr": _searched(inflight_finished={"label": "Nirvana", "state": "completed"})}),
    ("nohl", _nohl()),
    ("nestarr", []),
    ("jduparr", _relinked({}, {})),
    ("unmatched_assets", _unmatched(0)),
    ("unmatched_assets", {"summary": []}),
])
def test_a_run_where_nothing_happened_reaches_only_the_channel_that_wants_it(told, module, output):
    assert told(module, output) == ["quiet"]


@pytest.mark.parametrize("module, output", [
    ("poster_renamerr", _uploaded(uploaded=[{"title": "Dune", "asset_type": "movie"}])),
    ("poster_renamerr", _uploaded(success=False, unsent=1)),
    ("poster_renamerr", _uploaded(success=False, message="No Plex instances enabled for poster upload")),
    ("poster_renamerr", {"redone": 4, "empty_text": "Border Replacerr updated 4."}),
    ("asset_renamerr", _artwork(applied=True)),
    ("asset_renamerr", _artwork(failed=True)),
    ("asset_renamerr", {"server_errors": ["Plex did not answer"]}),
    ("sync_gdrive", _synced(copied=1)),
    ("sync_gdrive", _synced(failed=1)),
    ("poster_self_heal", {"scanned": 204, "pending": 1}),
    ("upgradinatorr", {"lidarr": _grabbed()}),
    ("upgradinatorr", {"lidarr": _searched(completed=[{"title": "Nirvana"}])}),
    ("upgradinatorr", {"lidarr": _searched(not_imported=[{"title": "Nirvana"}])}),
    ("upgradinatorr", {"lidarr": _searched(data=[STUCK])}),
    ("upgradinatorr", {"lidarr": _searched(searches_failed=1)}),
    ("upgradinatorr", {"lidarr": _searched(inflight_finished={"label": "Nirvana", "state": "failed"})}),
    ("nohl", _nohl({"title": "Dune", "year": 2021, "nohl": ["a.mkv"]})),
    ("nestarr", [{"type": "stray_folder"}]),
    ("jduparr", _relinked({}, {"sub_count": 2})),
    ("jduparr", _relinked({"error": "jdupes stopped"}, {})),
    ("unmatched_assets", _unmatched(1)),
])
def test_a_run_with_something_to_say_reaches_only_the_channel_that_wants_that(told, module, output):
    assert told(module, output) == ["news"]


def test_one_instance_with_news_makes_it_the_whole_runs_type(told):
    assert told("upgradinatorr", {"a": _searched(), "b": _grabbed(), "c": _searched()}) == ["news"]


def test_a_message_that_cannot_be_built_is_logged_and_never_stops_the_run(told, caplog):
    assert told("sync_gdrive", {"total": 1}) == []
    assert "Exception for discord" in caplog.text


@pytest.mark.parametrize("saved, wants", [
    ({"success": True, "failure": False}, True),
    ({"success": False, "failure": True}, False),
    ({}, True),
    ({"success": True, "nothing_to_report": False}, False),
    ({"success": False, "nothing_to_report": True}, True),
])
def test_a_config_from_before_the_type_existed_keeps_what_it_got(saved, wants):
    assert NotificationEvents.model_validate(saved).nothing_to_report is wants


def test_the_choice_is_saved_and_read_back(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    app = FastAPI()
    app.state.logger = logging.getLogger("chub.notification")
    monkeypatch.setattr(app.state.logger, "get_adapter", lambda _source: app.state.logger, raising=False)
    app.include_router(notifications_api.router)
    api = TestClient(app)
    wanted = {"success": True, "nothing_to_report": False, "failure": False}
    body = {"method": "discord", "modules": ["nohl"], "config": {"webhook": NEWS}}

    made = api.post("/api/notifications/destinations", json=body).json()["data"]["destination"]
    assert made["events"] == {**wanted, "nothing_to_report": True}
    api.put(f"/api/notifications/destinations/{made['id']}", json={**body, "events": wanted})

    [listed] = api.get("/api/notifications").json()["data"]["destinations"]
    [kept] = load_config().notifications.destinations
    assert (listed["events"], kept.events.model_dump()) == (wanted, wanted)
