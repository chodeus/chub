"""Imports told by webhook, then the scheduler's tick and the job queue, on a real database; no *arr is asked anything."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import webhooks
from backend.util.config import ChubConfig, InstanceDetail, InstancesConfig, TagarrConfig
from backend.util.database import ChubDB
from backend.util.module_orchestrator import ModuleOrchestrator
from backend.util.scheduler import ChubScheduler
from tests.conftest import StubLogger

FILM = {"eventType": "Download", "movie": {"id": 5, "title": "Heat", "year": 1995, "tmdbId": 949}}
SHOW = {"eventType": "Download", "series": {"id": 7, "title": "Dark", "year": 2017, "tvdbId": 1}}
ALBUM = {"eventType": "Download", "artist": {"id": 3, "name": "Low", "mbId": "m"}}
TAGARR = [("tagarr", "webhook", "pending")]


def _instance(last: int) -> InstanceDetail:
    return InstanceDetail(url=f"http://10.0.0.{last}:7878", api="key")


@pytest.fixture
def site(tmp_path, monkeypatch):
    """CHUB with three Radarr instances (one is off), two Sonarr and a Lidarr; Tagarr tags films4k and music after an import."""
    cfg = ChubConfig(
        instances=InstancesConfig(
            radarr={"films": _instance(1), "films4k": _instance(2), "off": _instance(5).model_copy(update={"enabled": False})},
            sonarr={"shows": _instance(3), "shows4k": _instance(4)},
            lidarr={"music": _instance(6)},
        ),
        tagarr=TagarrConfig(instances=["films4k", "music"], run_after_import=True),
    )
    for place in ("api.webhooks", "util.webhook_processor", "util.config"):
        monkeypatch.setattr(f"backend.{place}.load_config", lambda *_a, **_k: cfg)
    monkeypatch.setattr(webhooks.webhook_limiter, "_buckets", {})
    logger = StubLogger()
    app = FastAPI()
    app.state.logger = logger
    app.include_router(webhooks.router)
    with ChubDB(logger, db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        app.state.db = db
        scheduler = ChubScheduler(cfg, logger, ModuleOrchestrator(logger, db=db))

        def imports(body=FILM, sender="?instance=films4k"):
            """What CHUB's webhook answers to the import."""
            return TestClient(app).post(f"/api/webhooks/poster/add{sender}", json=body).json()["data"]["status"]

        def later(seconds):
            """The scheduler's tick, ``seconds`` after the last; then every module run in the queue."""
            db.module_due.execute_query("UPDATE module_due SET due_at = due_at - ?", (seconds,))
            scheduler._tick({})
            rows = db.worker.execute_query("SELECT payload, status FROM jobs WHERE type='module_run'", fetch_all=True)
            payloads = [(json.loads(row["payload"]), row["status"]) for row in rows or []]
            return [(payload["module_name"], payload["origin"], status) for payload, status in payloads]

        yield SimpleNamespace(cfg=cfg, db=db, logger=logger, imports=imports, later=later)


def test_tagarr_is_queued_two_minutes_after_an_import_in_an_instance_it_tags(site):
    answer = site.imports()
    too_soon = site.later(100)
    queued = site.later(30)
    still_asked = site.db.module_due.due()

    assert (answer, too_soon, queued, still_asked) == ("enqueued", [], TAGARR, [])


@pytest.mark.parametrize(
    "body, sender",
    [
        (FILM, "?instance=films"),
        (SHOW, "?instance=shows"),
        (SHOW, ""),
        ({**FILM, "eventType": "MovieAdded"}, "?instance=films4k"),
        (FILM, "?instance=off"),
    ],
    ids=[
        "an instance Tagarr does not tag",
        "an app Tagarr tags no instance of",
        "an app Tagarr tags no instance of, sender unclear",
        "a movie added, with no file yet",
        "an instance that is turned off",
    ],
)
def test_no_run_follows(site, body, sender):
    answer = site.imports(body, sender)
    queued = site.later(130)

    assert (answer, queued) == ("enqueued", [])


def test_no_run_follows_an_import_while_the_switch_is_off(site):
    site.cfg.tagarr.run_after_import = False
    site.imports()
    queued = site.later(130)

    assert queued == []


def test_tagarr_runs_when_chub_cannot_tell_which_of_the_app_s_instances_sent_the_import(site):
    site.imports(sender="")
    queued = site.later(130)

    assert queued == TAGARR


def test_tagarr_runs_after_an_import_in_a_lidarr_that_poster_renamerr_does_not_select(site):
    answer = site.imports(ALBUM, "?instance=music")
    queued = site.later(130)

    assert (answer, queued) == ("enqueued", TAGARR)


def test_the_imports_of_a_burst_share_one_run_that_follows_the_first(site):
    site.imports()
    site.later(100)
    site.imports({**FILM, "movie": {**FILM["movie"], "id": 6, "title": "Ronin", "tmdbId": 8195}})
    queued = site.later(30)

    assert queued == TAGARR


def test_a_second_import_of_one_film_inside_the_debounce_window_gets_its_own_run(site):
    site.imports()
    site.later(130)
    site.db.worker.mark_job_complete("jobs", site.db.worker.claim_next_job("jobs", "module_run")["id"], {})

    answer = site.imports()
    queued = site.later(130)

    assert (answer, queued) == ("debounced", [("tagarr", "webhook", "success"), *TAGARR])


@pytest.mark.parametrize("state", ["running", "pending"], ids=["running", "waiting, with other settings"])
def test_an_import_with_another_tagarr_run_in_the_queue_gets_a_run_of_its_own_once_that_one_ends(site, state):
    queue = site.db.worker
    other = ModuleOrchestrator(site.logger, db=site.db).run_module_async("tagarr", "web", overrides={"dry_run": True})
    if state == "running":
        queue.claim_next_job("jobs", "module_run")
    site.imports()
    beside_the_other = site.later(130)
    queue.claim_next_job("jobs", "module_run")
    queue.mark_job_complete("jobs", other["data"]["job_id"], {})
    too_soon = site.later(50)
    a_minute_on = site.later(10)

    assert beside_the_other == [("tagarr", "web", state)]
    assert too_soon == [("tagarr", "web", "success")]
    assert a_minute_on == [("tagarr", "web", "success"), *TAGARR]


def test_a_run_asked_for_with_no_delay_is_queued_at_the_next_tick_under_its_origin(site):
    site.db.module_due.mark("labelarr", "tagarr")
    queued = site.later(0)

    assert queued == [("labelarr", "tagarr", "pending")]


def test_a_module_that_is_turned_off_is_not_queued_and_not_asked_for_again(site):
    site.cfg.general.disabled_modules = ["tagarr"]
    site.imports()
    while_off = site.later(130)
    site.cfg.general.disabled_modules = []
    back_on = site.later(60)

    assert (while_off, back_on, site.logger.messages["error"]) == ([], [], [])


def test_a_run_that_cannot_be_queued_is_logged_and_tried_again_a_minute_later(site, monkeypatch):
    site.imports()
    refused = {"success": False, "message": "database is locked", "error_code": "DB_ENQUEUE_ERROR"}
    with monkeypatch.context() as locked:
        locked.setattr(site.db.worker, "enqueue_job", lambda **_k: refused)
        while_locked = site.later(130)
    logged = list(site.logger.messages["error"])
    too_soon = site.later(50)
    a_minute_on = site.later(10)

    assert (while_locked, logged) == ([], ["Failed to enqueue tagarr: database is locked"])
    assert (too_soon, a_minute_on) == ([], TAGARR)


def test_the_webhook_is_still_queued_when_the_run_cannot_be_asked_for(site, monkeypatch):
    def broken(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(site.db.module_due, "mark", broken)
    answer = site.imports()

    assert answer == "enqueued"
    assert site.logger.messages["warning"] == ["Tagarr was not queued for this import: disk full"]
