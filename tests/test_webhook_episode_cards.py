"""Webhooks for one season's episodes, their due jobs run by the test; Sonarr, Plex, the full sync and notifications are faked."""

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import webhooks
from backend.util.poster_jobs import _process_poster_rename_job, _process_webhook_job
from tests.conftest import StubLogger
from tests.test_card_placer import (  # noqa: F401
    FOLDER,
    SERIES,
    SHOW,
    _cards,
    _episode,
    rig,
)
from tests.test_card_uploader import AGENCY, UPLOADED, _key, lib  # noqa: F401
from tests.test_episode_cards import _apply_through

SHOW_IN_SONARR = {
    "id": SERIES,
    "title": "The Agency",
    "year": 2024,
    "tvdbId": 430769,
    "path": f"/tv/{FOLDER}",
    "status": "continuing",
    "tags": [],
    "qualityProfileId": 1,
    "monitored": True,
    "alternateTitles": [],
    "statistics": {"episodeFileCount": 1},
    "seasons": [{"seasonNumber": 1, "statistics": {"episodeFileCount": 1}}],
}


RUN = {"webhook": _process_webhook_job, "poster_rename": _process_poster_rename_job}


class Season:
    """Sonarr imports the episodes of season 1 one by one, and tells CHUB of each."""

    def __init__(self, library, monkeypatch):
        self.rig, self.logger = library, StubLogger()
        self.imported = []
        episodes = library.sonarr.answer
        pages = {
            "series": [SHOW_IN_SONARR],
            str(SERIES): SHOW_IN_SONARR,
            "tag": [],
            "qualityprofile": [{"id": 1, "name": "HD"}],
        }

        def answer(url):
            page = urlparse(url).path.rsplit("/", 1)[-1]
            if page not in pages:
                return episodes(url)
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps(pages[page]).encode()
            return response

        library.sonarr.answer = answer
        library.cfg.general.webhook_secret = ""
        for place in ("api.webhooks", "util.webhook_processor"):
            monkeypatch.setattr(f"backend.{place}.load_config", lambda: library.cfg)
        monkeypatch.setattr(webhooks.webhook_limiter, "_buckets", {})
        self.app = FastAPI()
        self.app.state.logger = StubLogger()
        self.app.include_router(webhooks.router)

    def post(self, number, event="Download"):
        """What CHUB's webhook answers, once Sonarr has the episode."""
        self.imported.append(_episode(1, number))
        self.rig.sonarr.episodes[SERIES] = self.imported
        episode = {"id": number, "seasonNumber": 1, "episodeNumber": number}
        body = {"eventType": event, "series": SHOW_IN_SONARR}
        if event != "SeriesAdd":
            body["episodes"] = [episode]
        url = "/api/webhooks/poster/add?instance=sonarr1"
        with self.rig.db() as db:
            self.app.state.db = db
            return TestClient(self.app).post(url, json=body)

    def imports(self, number, event="Download"):
        """The status in that answer."""
        return self.post(number, event).json()["data"]["status"]

    def work(self, later=timedelta()):
        """Run the jobs due ``later``; how many there were."""
        now = (datetime.now(timezone.utc) + later).isoformat()
        due = "status='pending' AND (scheduled_at IS NULL OR scheduled_at <= ?)"
        jobs = self.rig.sql(f"SELECT id, type, payload FROM jobs WHERE {due}", now)
        for job in jobs:
            self.rig.sql("UPDATE jobs SET status='success' WHERE id=?", job["id"])
            with self.rig.db() as db:
                payload = json.loads(job["payload"])
                result = RUN[job["type"]](payload, self.logger, job["id"], db)
            assert result["success"], result
        return len(jobs)


@pytest.fixture
def season(rig, monkeypatch):  # noqa: F811
    return Season(rig, monkeypatch)


def test_every_episode_of_a_season_that_comes_in_gets_its_card(season):
    drive = season.rig.root / "CL2K"
    for name, card in _cards("S01E03", "S01E04").items():
        (drive / name).write_bytes(card)
    first, at_once = season.imports(1), season.work()
    assert (first, at_once) == ("enqueued", 1)
    assert season.rig.placed() == {f"{FOLDER}/S01E01.jpg": b"S01E01"}

    rest = [season.imports(number) for number in (2, 3, 4)]

    assert rest == ["enqueued", "debounced", "debounced"]
    jobs = [season.work(timedelta(minutes=wait)) for wait in (0, 9, 10)]
    assert jobs == [0, 0, 1]
    assert season.rig.placed() == {
        f"{FOLDER}/S01E0{n}.jpg": f"S01E0{n}".encode() for n in (1, 2, 3, 4)
    }


def test_a_webhook_whose_later_job_was_refused_can_come_again(season, monkeypatch):
    season.imports(1)
    refused = {"success": False, "message": "locked", "status": 503}
    with monkeypatch.context() as patch:
        worker = "backend.util.database.worker.DBWorker.enqueue_job"
        patch.setattr(worker, lambda *a, **k: refused)
        refusal = season.post(2)
    again = season.imports(2)
    assert (refusal.status_code, again) == (503, "enqueued")
    assert refusal.json()["error_code"] == "WEBHOOK_ENQUEUE_ERROR"


@pytest.mark.parametrize("method", ["kometa", "plex"])
@pytest.mark.parametrize("cards, second", [(True, "enqueued"), (False, "debounced")])
def test_a_season_has_a_later_job_only_for_its_cards(
    season, monkeypatch, method, cards, second
):
    season.rig.options.episode_cards = cards
    _apply_through(season.rig.root, monkeypatch, season.rig.cfg, method, "kometa")
    told = [season.imports(1), season.imports(2)]
    assert told == ["enqueued", second]


@pytest.fixture
def plex_season(lib, monkeypatch):  # noqa: F811
    """Season 1 of The Agency, two episodes of it in Plex with their cards."""
    lib.run()
    lib.card(f"{SHOW} - S01E03.jpg", b"three")
    lib.card(f"{SHOW} - S01E09.jpg", b"not out yet")
    return Season(lib.rig, monkeypatch), lib


@pytest.mark.parametrize("sonarr_lists", [True, False])
def test_a_new_episode_plex_lists_minutes_later_gets_its_card(
    plex_season, sonarr_lists
):
    season, library = plex_season
    season.imports(3)
    if not sonarr_lists:
        season.rig.sonarr.episodes[SERIES] = None
    at_once, before = season.work(), library.plex.cards()
    library.plex.add("203", "Three", AGENCY, 1, 3)
    later = [season.work(timedelta(minutes=wait)) for wait in (9, 10, 30)]
    assert (at_once, later, before) == (1, [0, 1, 0], UPLOADED)
    told = "Import not seen on plex1, uploading again in 10 min"
    assert told in season.logger.messages["info"]
    assert library.plex.cards() == {**UPLOADED, "203": _key(b"three")}


def test_the_later_job_waits_for_every_import_it_stands_for(plex_season):
    season, library = plex_season
    library.card(f"{SHOW} - S01E04.jpg", b"four")
    library.plex.add("203", "Three", AGENCY, 1, 3)
    season.imports(3)
    season.work()
    told = [season.imports(number) for number in (1, 2, 4)]
    at_its_time = season.work(timedelta(minutes=10))
    library.plex.add("204", "Four", AGENCY, 1, 4)
    season.work(timedelta(minutes=20))
    assert (told, at_its_time) == (["enqueued", "debounced", "debounced"], 1)
    assert library.plex.cards()["204"] == _key(b"four")


@pytest.mark.parametrize("has_file, later", [(True, 1), (False, 0)])
def test_only_an_episode_sonarr_has_a_file_for_is_looked_for(
    plex_season, has_file, later
):
    season, library = plex_season
    library.plex.add("203", "Three", AGENCY, 1, 3)
    season.imported.append({**_episode(1, 9), "hasFile": has_file})
    season.imports(3)
    jobs = [season.work(), season.work(timedelta(minutes=10))]
    assert jobs == [1, later]


def test_a_series_added_to_sonarr_queues_no_later_look(plex_season):
    season, _ = plex_season
    season.imported += [_episode(1, 3), _episode(1, 9)]
    season.imports(9, event="SeriesAdd")
    jobs = [season.work(), season.work(timedelta(minutes=30))]
    assert jobs == [1, 0]


def test_a_dry_run_queues_no_later_look(plex_season):
    season, library = plex_season
    library.options.dry_run = True
    season.imports(3)
    jobs = [season.work(), season.work(timedelta(minutes=30))]
    assert jobs == [1, 0]


def test_a_show_new_to_plex_gets_its_cards_once_it_is_there(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr("backend.util.webhook_processor.time.sleep", lambda _s: None)
    (lib.drive / f"{SHOW}.jpg").unlink()  # its poster alone would try again too
    lib.rig.sql("UPDATE plex_media_cache SET guids = '{}', title = 'Andor'")
    kept, lib.plex.items = lib.plex.items, {}
    season = Season(lib.rig, monkeypatch)
    season.imports(1)
    at_once = season.work()
    lib.plex.items = kept
    later = season.work(timedelta(minutes=10))
    assert (at_once, later, lib.plex.cards()) == (1, 1, UPLOADED)


def test_an_episode_plex_has_already_needs_one_job(plex_season):
    season, library = plex_season
    library.plex.add("203", "Three", AGENCY, 1, 3)
    season.imports(3)
    jobs = [season.work(), season.work(timedelta(minutes=30))]
    assert (jobs, library.plex.cards()["203"]) == ([1, 0], _key(b"three"))


def test_an_episode_that_never_comes_to_plex_is_looked_for_once_more(plex_season):
    season, _ = plex_season
    season.imports(3)
    jobs = [season.work(timedelta(minutes=wait)) for wait in (0, 10, 60)]
    assert jobs == [1, 1, 0]


def test_a_second_copy_without_the_new_episode_is_looked_at_again(plex_season):
    season, library = plex_season
    library.add_4k()
    library.plex.add("203", "Three", AGENCY, 1, 3)
    season.imports(3)
    season.work()
    library.plex.add("213", "Three in 4K", "111", 1, 3)
    season.work(timedelta(minutes=10))
    assert library.plex.cards()["213"] == _key(b"three")


def test_a_series_added_twice_has_one_job(season):
    body = {"eventType": "SeriesAdd", "series": SHOW_IN_SONARR}
    url = "/api/webhooks/poster/add?instance=sonarr1"
    with season.rig.db() as db:
        season.app.state.db = db
        client = TestClient(season.app)
        told = [client.post(url, json=body).json()["data"]["status"] for _ in "12"]
    assert told == ["enqueued", "debounced"]
