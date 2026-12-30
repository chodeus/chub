"""A run's message goes to the destinations that ask for its type: something to report, or nothing."""

import logging
from functools import partial
from itertools import product
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import notifications as notifications_api
from backend.modules import asset_direct_apply, upgradinatorr
from backend.modules.nohl import Nohl
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import (
    ChubConfig,
    InstanceDetail,
    NotificationEvents,
    PlexScope,
    load_config,
)
from backend.util.database import ChubDB
from backend.util.notification import NotificationManager
from tests.conftest import StubLogger
from tests.test_asset_renamerr import make_module
from tests.test_config import make_upgradinatorr
from tests.test_upgradinatorr_inflight import _movie, _settings, _SlowARR

NEWS, QUIET = "https://discord.com/api/webhooks/1/news", "https://discord.com/api/webhooks/2/quiet"


@pytest.fixture
def told(monkeypatch):
    """told(module, output): which channel, news or quiet, the run's message reached; told.said is its text."""
    posted = []
    monkeypatch.setattr(
        NotificationManager, "safe_post",
        lambda _self, url, payload: posted.append((url, payload)) or SimpleNamespace(status_code=204, text=""),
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
        send.said = posted[0][1]["embeds"][0]["description"] if posted else None
        return [{NEWS: "news", QUIET: "quiet"}[url] for url, _payload in posted]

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
    ("upgradinatorr", {"lidarr": _searched()}),
    ("upgradinatorr", {"lidarr": _searched(inflight_finished={"label": "Nirvana", "state": "completed"})}),
    ("upgradinatorr", {"lidarr": _searched(searches_deferred=1)}),
    ("upgradinatorr", {"lidarr": _searched(release_holds={"days": 7, "too_new": 2})}),
    ("nohl", _nohl()),
    ("jduparr", _relinked({}, {})),
    ("unmatched_assets", _unmatched(0)),
    ("unmatched_assets", {"summary": []}),
])
def test_a_run_where_nothing_happened_reaches_only_the_channel_that_wants_it(told, module, output):
    reached = told(module, output)
    assert reached == ["quiet"]


@pytest.mark.parametrize("module, output", [
    ("poster_renamerr", _uploaded(uploaded=[{"title": "Dune", "asset_type": "movie"}])),
    ("poster_renamerr", _uploaded(success=False, unsent=1)),
    ("poster_renamerr", _uploaded(success=False, message="No Plex instances enabled for poster upload")),
    ("poster_renamerr", {"redone": 4, "empty_text": "Border Replacerr updated 4."}),
    ("poster_renamerr", {"failed_steps": ["Online music art"]}),
    ("poster_renamerr", {"other_work": ["Orphan cleanup: 1 orphan removed"]}),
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
    ("upgradinatorr", {"lidarr": _searched(rotation_done=True, tag_name="checked")}),
    ("upgradinatorr", {"lidarr": _searched(searches_attempted=0, inflight_running="Nirvana")}),
    ("nohl", _nohl({"title": "Dune", "year": 2021, "nohl": ["a.mkv"]})),
    ("nestarr", [{"type": "stray_folder"}]),
    ("jduparr", _relinked({}, {"sub_count": 2})),
    ("jduparr", _relinked({"error": "jdupes stopped"}, {})),
    ("unmatched_assets", _unmatched(1)),
])
def test_a_run_with_something_to_say_reaches_only_the_channel_that_wants_that(told, module, output):
    reached = told(module, output)
    assert reached == ["news"]


def test_one_instance_with_news_makes_it_the_whole_runs_type(told):
    reached = told("upgradinatorr", {"a": _searched(), "b": _grabbed(), "c": _searched()})
    assert reached == ["news"]


@pytest.mark.parametrize("queued, why", [
    (None, "its command queue could not be read"),
    (3, "3 search commands already queued or running"),
])
def test_searches_the_arr_held_back_are_something_to_report(told, tmp_path, monkeypatch, queued, why):
    monkeypatch.setattr(upgradinatorr, "ChubDB", partial(ChubDB, db_path=str(tmp_path / "chub.db")))
    app = _SlowARR([_movie(1)])
    app.count_queued_commands = lambda _names: queued
    run = make_upgradinatorr(dry_run=False).process_instance("radarr", _settings(), app)
    reached = told("upgradinatorr", {"radarr": run})
    assert reached == ["news"]
    assert f"Upgrade search skipped: {why}" in told.said


class _Plex:
    """A Plex server that has Dune, or does not answer; ``lands`` is what an upload to each library returns."""

    def __init__(self, answers=True, has=("Dune",), lands=None):
        self.answers, self.has, self.lands = answers, has, lands or {"Movies": True}

    def __call__(self, *_address):
        return self

    def is_connected(self):
        return self.answers

    def get_libraries(self):
        return list(self.lands)

    def section_type(self, _library):
        return "movie"

    def find_live(self, *_media):
        return [], []

    def upload_logo(self, library, _title, **_art):
        return self.lands[library]


@pytest.mark.parametrize("scope, server, plex, reached, said", [
    ({"add_posters": False}, {}, _Plex(), "news",
     "No new artwork this run — No Plex instances enabled for poster upload\nNot applied: 1 logo"),
    ({}, {"enabled": False}, _Plex(), "news",
     "No new artwork this run — Every Plex server to upload to is turned off in Settings → Instances"),
    ({}, None, _Plex(), "news", "No new artwork this run.\nNot applied: 1 logo (1 failed, see the server log)"),
    ({}, {}, _Plex(lands={"Movies": False}), "news",
     "No new artwork this run.\nNot applied: 1 logo (1 failed, see the server log)"),
    ({}, {}, _Plex(lands={"Films; 4K": None, "Movies": False}), "news",
     "No new artwork this run.\nNot applied: 1 logo (1 failed, see the server log)"),
    ({}, {}, _Plex(lands={"Films; 4K": None}), "quiet", "No new artwork this run.\nNot applied: 1 logo"),
    ({}, {}, _Plex(has=()), "quiet", "No new artwork this run.\nNot applied: 1 logo"),
])
def test_artwork_that_could_not_go_to_plex_is_something_to_report(
    told, tmp_path, monkeypatch, scope, server, plex, reached, said
):
    """All but a title Plex lacks; ``server`` None is one selected here but gone from Settings → Instances."""
    monkeypatch.setattr(asset_direct_apply, "PlexClient", plex)
    monkeypatch.setattr("backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: None)
    (tmp_path / "Dune_logo.png").write_bytes(b"x")
    dune = {"title": "Dune", "normalized_title": "dune", "year": 2021}
    with ChubDB(logger=StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.poster.upsert({**dune, "asset_type": "movie", "tmdb_id": 438631, "tvdb_id": None, "imdb_id": None,
                          "season_number": None, "folder": "x", "file": str(tmp_path / "Dune_logo.png"),
                          "style": None, "priority": 0, "image_type": "logo"})
        db.media.upsert({**dune, "alternate_titles": "[]", "tmdb_id": 438631, "folder": "Dune (2021)",
                         "status": "released", "has_content": 1}, "movie", "radarr", "radarr1")
        for plex_id, (title, library) in enumerate(product(plex.has, plex.lands), 501):
            db.plex.upsert({**dune, "title": title, "instance_name": "plex1", "plex_id": str(plex_id),
                            "library_name": library, "asset_type": "movie", "season_number": None,
                            "labels": [], "guids": {"tmdb": "438631"}})
        module = make_module(
            apply_method="plex", asset_types=["logo"], sources=["local"], instances=["radarr1"],
            plex_scope=[
                PlexScope(**{"instance": "plex1", "library_names": list(plex.lands), "add_posters": True, **scope})
            ],
        )
        module.full_config = ChubConfig()
        if server is not None:
            module.full_config.instances.plex["plex1"] = InstanceDetail(url="http://plex1", api="x", **server)
        output = module.match_and_apply_assets(db)
    sent = told("asset_renamerr", module.notification(output))
    assert (sent, told.said) == ([reached], said)


def test_artwork_for_kometa_needs_no_plex_server(told):
    module = make_module(apply_method="kometa")
    module.full_config = ChubConfig()
    reached = told("asset_renamerr", module.notification({"logo": []}))
    assert (reached, told.said) == (["quiet"], "No new artwork this run.")


def test_a_message_that_cannot_be_built_is_logged_and_never_stops_the_run(told, caplog):
    reached = told("sync_gdrive", {"total": 1})
    assert reached == []
    assert "Exception for discord" in caplog.text


@pytest.mark.parametrize("saved, wants", [
    ({"success": True, "failure": False}, True),
    ({"success": False, "failure": True}, False),
    ({}, True),
    ({"success": True, "nothing_to_report": False}, False),
    ({"success": False, "nothing_to_report": True}, True),
])
def test_success_decides_for_both_until_the_type_itself_is_saved(saved, wants):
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
