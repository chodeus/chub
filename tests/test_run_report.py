"""What a module's run tells the Jobs page, and how it is kept with the job."""

import json
from types import SimpleNamespace

import pytest

from backend.util.config import ChubConfig, InstanceDetail
from backend.util.database import ChubDB
from backend.util.job_processor import request_cancellation
from backend.util.notification_formatting import message_parts
from backend.util.run_report import RunReport, plain_sections, told
from tests.conftest import StubLogger
from tests.test_poster_cleanarr_run_fails import _run_job_once
from tests.test_upgradinatorr_notification import _run, _upgrade


def _sections(module_name, output):
    return plain_sections(message_parts(module_name, output))


def test_an_upgrade_reads_as_one_line_before_and_one_after():
    [summary, upgrade] = _sections("upgradinatorr", {"radarr": _run(completed=[_upgrade(1)])})

    assert summary["heading"] == "Radarr"
    assert upgrade == {
        "heading": "Movie 1 (2001) — upgraded",
        "lines": [
            "Release: Movie.1.2001.1080p.BluRay-GRP",
            "Before: WEBDL-1080p · CF: 1080p, AMZN, DD+ · Score: 900",
            "After: Bluray-1080p · CF: 1080p, BHDStudio, DTS-HD MA, HD Bluray Tier 01 · Score: 1715",
        ],
    }


def test_a_title_reads_as_it_is_written_without_discords_marks():
    rows = [{"title": "Harbor: *Dawn* [Uncut]_2", "year": 2021, "add_remove": {"kids": "add"}}]

    assert _sections("labelarr", rows) == [
        {"heading": "kids: added to 1 item", "lines": ["Harbor: *Dawn* [Uncut]_2 (2021)"]}
    ]


def test_a_list_too_long_for_one_field_stays_one_list():
    rows = [
        {"title": f"{'Long Winter ' * 8}{n}", "year": 2016, "add_remove": {"kids": "add"}} for n in range(20)
    ]
    assert len(message_parts("labelarr", rows)[0]["fields"]) > 1

    [section] = _sections("labelarr", rows)

    titles = ", ".join(f"{row['title']} (2016)" for row in rows)
    assert section == {"heading": "kids: added to 20 items", "lines": [titles]}


class _Module(RunReport):
    def __init__(self, cancelled=False):
        self.logger = StubLogger()
        self.config = SimpleNamespace(dry_run=False)
        self.is_cancelled = lambda: cancelled


_LABELLED = [{"title": "Long Winter", "year": 2016, "add_remove": {"kids": "add"}}]


def test_a_run_with_nothing_to_report_says_so():
    module = _Module()

    module.report("labelarr", [], nothing="No labels to sync to Plex.")

    assert told(module) == {"notes": ["No labels to sync to Plex."]}
    assert module.logger.messages["info"] == ["No labels to sync to Plex."]


@pytest.mark.parametrize("case", ["a result", "a warning", "cancelled"])
def test_a_run_that_did_not_check_it_all_never_says_there_was_nothing(case):
    module = _Module(cancelled=case == "cancelled")
    if case == "a warning":
        module.warn("plex_main: connection failed.")

    module.report("labelarr", _LABELLED if case == "a result" else [], nothing="No labels to sync to Plex.")

    assert "notes" not in told(module)


def test_a_report_that_cannot_be_worded_does_not_fail_the_run():
    module = _Module()

    module.report("labelarr", [{"add_remove": 5}], nothing="No labels to sync to Plex.")

    assert told(module) == {}
    assert module.logger.messages["warning"][0].startswith("This run has no details on the Jobs page: ")


def test_what_one_run_tells_is_not_told_by_the_next():
    first, second = _Module(), _Module()

    first.note("radarr-uhd: disabled; skipping.")

    assert (told(first), told(second)) == ({"notes": ["radarr-uhd: disabled; skipping."]}, {})


def _stored(row):
    return json.loads(row["result"])["data"]


@pytest.fixture
def config(tmp_path, monkeypatch):
    """The saved config every module of a job reads."""
    cfg = ChubConfig()
    cfg.instances.radarr["radarr-uhd"] = InstanceDetail(url="http://radarr:7878", api="key")
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.database.get_db_path", lambda: str(tmp_path / "chub.db"))
    return cfg


def test_a_failed_job_keeps_what_its_run_told(tmp_path, monkeypatch, config):
    config.queue_cleanarr.instances = ["radarr-uhd", "old-radarr"]
    monkeypatch.setattr("backend.modules.queue_cleanarr.create_arr_client", lambda *_a: None)

    row = _run_job_once(tmp_path, {"module_name": "queue_cleanarr"})

    assert row["status"] == "error"
    warnings = ["Instance 'old-radarr' not found in config. Skipping.", "radarr-uhd: connection failed."]
    assert (_stored(row)["dry_run"], _stored(row)["warnings"]) == (True, warnings)


def test_a_run_cancelled_on_the_page_keeps_what_it_told(tmp_path, monkeypatch, config):
    config.queue_cleanarr.instances = ["radarr-uhd"]

    def cancelled_while_connecting(*_a):
        with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
            job = db.worker.get_running_module_job("queue_cleanarr")
            assert request_cancellation(job["job_id"])
            assert db.worker.cancel_running_job(job["job_id"], "2027-01-02T00:00:00+00:00")

    monkeypatch.setattr("backend.modules.queue_cleanarr.create_arr_client", cancelled_while_connecting)

    row = _run_job_once(tmp_path, {"module_name": "queue_cleanarr"})

    assert (row["status"], row["completed_at"]) == ("cancelled", "2027-01-02T00:00:00+00:00")
    assert _stored(row)["warnings"] == ["radarr-uhd: connection failed."]
