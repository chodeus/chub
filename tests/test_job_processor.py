"""Tests for the process_job dispatch in backend/util/job_processor.py and the jobs in poster_jobs.py."""

import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import backend.util.job_processor as jp
import backend.util.poster_jobs as pj
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import SyncResult
from backend.util.run_report import RunReport
from tests.conftest import StubLogger


def _logger():
    return SimpleNamespace(
        debug=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        get_adapter=lambda *a, **k: _logger(),
    )


def test_unknown_job_type_returns_structured_error():
    res = jp.process_job({"id": 1, "type": "bogus", "payload": "{}"}, _logger())
    assert res["success"] is False
    assert res["error_code"] == "UNKNOWN_JOB_TYPE"


def test_handler_exception_is_wrapped(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaboom")

    # Any dispatch handler raising must be caught and reported, never
    # propagated out of process_job (which would wedge the worker).
    monkeypatch.setattr(jp, "_process_cache_refresh_job", boom)
    res = jp.process_job({"id": 2, "type": "cache_refresh", "payload": "{}"}, _logger())
    assert res["success"] is False
    assert res["error_code"] == "JOB_EXCEPTION"
    assert res["message"] == "Job failed: unexpected error — see the server log"


def test_dispatch_routes_to_matching_handler(monkeypatch):
    seen = {}

    def fake_cache_refresh(payload, logger, job_id, db):
        seen["payload"] = payload
        seen["job_id"] = job_id
        return {"success": True, "message": "ok"}

    monkeypatch.setattr(jp, "_process_cache_refresh_job", fake_cache_refresh)
    res = jp.process_job(
        {"id": 7, "type": "cache_refresh", "payload": '{"k": "v"}'}, _logger()
    )
    assert res["success"] is True
    assert seen["payload"] == {"k": "v"}
    assert seen["job_id"] == 7


# --- _process_media_record: per-season has_content + monitored override ---
# Regression: the webhook path copied the show dict for each season and only set
# season_number, so an unaired season inherited the show-level has_content
# (any-season-has-files) and lost its own monitored flag — clobbering a correct
# full sync on every webhook. Mirrors connector._process_arr_media.


def _normalized_show():
    """Shape produced by normalize_arr_media(arr_type='sonarr'): show-level
    has_content is the any-season rollup; each season carries its own
    season_has_episodes (episodeFileCount) and monitored."""
    return {
        "title": "Heated Rivalry",
        "year": 2025,
        "monitored": True,
        "has_content": True,  # rollup: S1 has files
        "seasons": [
            {"season_number": 1, "monitored": True, "season_has_episodes": 6},
            {"season_number": 2, "monitored": False, "season_has_episodes": 0},
        ],
    }


def test_process_media_record_season_has_content_overrides_show():
    rows = pj._process_media_record(_normalized_show(), "show")
    by_season = {r["season_number"]: r for r in rows}
    # Show row keeps the rollup.
    assert by_season[None]["has_content"] is True
    # S1 has files; S2 (unaired, 0 files) must NOT inherit the show's True.
    assert by_season[1]["has_content"] is True
    assert by_season[2]["has_content"] is False


def test_process_media_record_season_monitored_overrides_show():
    rows = pj._process_media_record(_normalized_show(), "show")
    by_season = {r["season_number"]: r for r in rows}
    # S2 is unmonitored at the season level — must not inherit show monitored=True.
    assert by_season[2]["monitored"] is False
    assert by_season[1]["monitored"] is True


def test_process_media_record_season_without_monitored_key_keeps_show():
    show = _normalized_show()
    show["seasons"] = [{"season_number": 1, "season_has_episodes": 5}]  # no monitored
    rows = pj._process_media_record(show, "show")
    s1 = next(r for r in rows if r["season_number"] == 1)
    assert s1["monitored"] is True  # falls back to the show's flag, not False


def test_process_media_record_movie_passthrough():
    movie = {"title": "The Matrix", "year": 1999, "has_content": True}
    rows = pj._process_media_record(movie, "movie")
    assert rows == [movie]


# --- media_sync job: sequential arr + gentle Plex + collections + mappings ---


def _media_sync_conn(calls):
    """Build a Connector stub that appends a tag for each sync step it runs."""

    class _Conn:
        """Connector double whose forced plex walk must never be reached."""

        def __init__(self, *a, **k):
            """Expose a connection manager that records close_all_connections."""
            self.connection_manager = SimpleNamespace(
                close_all_connections=lambda: calls.append("close")
            )

        def update_arr_database(self):
            """Return one succeeding and one failing ARR sync result."""
            calls.append("arr")
            return [
                SyncResult("radarr_main", "radarr", success=True),
                SyncResult("sonarr_main", "sonarr", success=False, error_message="Sync failed"),
            ]

        def update_plex_database(self):  # the FORCED full walk — must NOT be used
            """Record the forbidden forced walk so the test can assert it never ran."""
            calls.append("plex_FORCED")
            return []

        def update_collections_database(self):
            """Record the collections sync step."""
            calls.append("coll")
            return [SyncResult("plex_main", "collections", success=True, error_message="could not read all of Movies")]

        def update_media_plex_mappings(self):
            """Record the media/plex mapping step."""
            calls.append("map")
            return {}

    return _Conn


def _cfg_with_plex(plex):
    """Minimal config double exposing only instances.plex."""
    return SimpleNamespace(instances=SimpleNamespace(plex=plex))


def _plex_detail():
    return SimpleNamespace(enabled=True, url="http://plex:32400", api="token")


def test_media_sync_uses_gentle_plex_refresh_not_forced_walk(monkeypatch):
    """Media sync takes the stale-gated plex refresh, never the forced full walk."""
    walked = SyncResult("plex_main", "plex", success=False, error_message="Connection failed")
    calls = []
    refresh_args = []
    monkeypatch.setattr("backend.util.connector.Connector", _media_sync_conn(calls))
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale",
        lambda db, cfg, logger, enabled, **k: refresh_args.append(enabled) or [walked],
    )
    cfg = _cfg_with_plex({"plex_main": _plex_detail()})
    monkeypatch.setattr("backend.util.config.load_config", lambda *a, **k: cfg)

    res = jp._process_media_sync_job({}, _logger(), 1, db=object())

    assert res["success"] is True
    assert "arr" in calls and "coll" in calls and "map" in calls
    assert "plex_FORCED" not in calls, (
        "must use the TTL-guarded refresh, not the forced walk"
    )
    assert refresh_args == [{"plex_main": []}], (
        "gentle Plex refresh called for the enabled instance"
    )
    assert calls[-1] == "close"
    assert res["data"] == {
        "synced": 1,
        "attempted": 2,
        "warnings": [
            "sonarr_main: Sync failed",
            "plex_main: Connection failed",
            "plex_main: could not read all of Movies",
        ],
    }


def test_media_sync_names_a_plex_step_that_stopped(monkeypatch):
    conn = _media_sync_conn([])
    conn.update_media_plex_mappings = lambda self: 1 / 0
    monkeypatch.setattr("backend.util.connector.Connector", conn)
    monkeypatch.setattr("backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: 1 / 0)
    cfg = _cfg_with_plex({"plex_main": _plex_detail()})
    monkeypatch.setattr("backend.util.config.load_config", lambda *a, **k: cfg)

    res = jp._process_media_sync_job({}, _logger(), 1, db=object())

    why = "failed: unexpected error — see the server log"
    assert res["data"]["warnings"][:2] == [f"Plex refresh {why}", f"Plex mapping update {why}"]


def test_media_sync_skips_plex_refresh_when_none_configured(monkeypatch):
    calls = []
    refresh_args = []
    monkeypatch.setattr("backend.util.connector.Connector", _media_sync_conn(calls))
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale",
        lambda db, cfg, logger, enabled, **k: refresh_args.append(enabled) or True,
    )
    monkeypatch.setattr(
        "backend.util.config.load_config", lambda *a, **k: _cfg_with_plex({})
    )

    res = jp._process_media_sync_job({}, _logger(), 1, db=object())

    assert res["success"] is True
    assert "arr" in calls
    assert refresh_args == [], "no Plex instances -> no refresh call"


def test_media_sync_syncs_every_configured_instance(monkeypatch):
    """Of the instances the caches hold, the connector gets each that is on and has a URL and a key."""
    maps = []

    class _Conn(_media_sync_conn([])):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            maps.append(k.get("instance_map"))

    monkeypatch.setattr("backend.util.connector.Connector", _Conn)
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *a, **k: []
    )
    cfg = ChubConfig()
    cfg.instances.radarr["radarr_main"] = InstanceDetail(url="http://radarr:7878", api="key")
    cfg.instances.sonarr["sonarr_off"] = InstanceDetail(
        url="http://sonarr:8989", api="key", enabled=False
    )
    cfg.instances.lidarr["lidarr_nokey"] = InstanceDetail(url="http://lidarr:8686", api="")
    # Read by a module, so only its missing key keeps it out.
    cfg.poster_renamerr.instances.append("lidarr_nokey")
    cfg.instances.plex["plex_main"] = InstanceDetail(url="http://plex:32400", api="token")
    cfg.instances.plex["plex_optout"] = InstanceDetail(
        url="http://plex2:32400", api="token", enabled_libraries=[]
    )
    monkeypatch.setattr("backend.util.config.load_config", lambda *a, **k: cfg)

    jp._process_media_sync_job({}, _logger(), 1, db=object())

    assert maps == [{"arrs": ["radarr_main"], "plex": {"plex_main": []}}]


# --- plex-path upload failure: surfaced instead of swallowed ---
# _handle_post_rename_actions used to discard PosterUploader.run()'s result, so
# a failed synchronous webhook upload never failed anything and no retry ran.


def test_poster_rename_job_fails_when_upload_fails(monkeypatch):
    """A poster_rename job whose rename succeeded but whose upload failed must
    fail (UPLOAD_FAILED) so the worker's backoff retry re-stages + re-uploads."""
    monkeypatch.setattr(
        "backend.modules.poster_renamerr.PosterRenamerr", lambda logger: object()
    )
    monkeypatch.setattr(
        pj,
        "_adhoc_rename_and_post",
        lambda *a, **k: {
            "success": True,
            "output": {"x": 1},
            "upload_result": {"success": False, "message": "boom"},
        },
    )

    res = pj._process_poster_rename_job({"media_items": [{}]}, _logger(), 1)
    assert res["success"] is False
    assert res["error_code"] == "UPLOAD_FAILED"
    assert "boom" in res["message"]


def test_adhoc_rename_attaches_upload_result(monkeypatch):
    """The synchronous plex-path upload result rides along on the rename result
    (rename success is NOT flipped — each caller decides what a failed upload
    means for its job)."""
    from contextlib import contextmanager
    from types import SimpleNamespace as NS

    @contextmanager
    def _staging():
        yield None

    renamer = NS(
        apply_staging=_staging,
        run_poster_rename_adhoc=lambda items: {
            "success": True,
            "output": {"movie": [{"title": "Dune"}]},
            "manifest": {"media_cache": [1]},
        },
        config=NS(apply_method="plex", run_border_replacerr=False),
        full_config=None,
        _build_plex_notify_output=PosterRenamerr._build_plex_notify_output,
    )

    class _StubNotifier:
        def __init__(self, *a, **k):
            pass

        def send_notification(self, *a, **k):
            pass

    class _StubDB:
        def __init__(self, *a, **k):
            self.plex = NS(count=lambda: 1)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _StubUploader:
        def __init__(self, *a, **k):
            pass

        def run(self):
            return {"success": False, "message": "boom"}

    monkeypatch.setattr("backend.util.notification.NotificationManager", _StubNotifier)
    monkeypatch.setattr(pj, "_check_plex_upload_enabled", lambda cfg: True)
    monkeypatch.setattr(pj, "ChubDB", _StubDB)
    monkeypatch.setattr("backend.util.upload_posters.PosterUploader", _StubUploader)

    result = pj._adhoc_rename_and_post(renamer, [{}], _logger(), 1)
    assert result["success"] is True
    assert result["upload_result"]["success"] is False


def _outcome_renamer(apply_method="plex"):
    from contextlib import contextmanager
    from types import SimpleNamespace as NS

    @contextmanager
    def _staging():
        yield None

    return NS(
        apply_staging=_staging,
        run_poster_rename_adhoc=lambda items: {
            "success": True,
            "output": {"movie": [{"title": "Dune"}]},
            "manifest": {"media_cache": [1]},
        },
        config=NS(apply_method=apply_method, run_border_replacerr=False),
        full_config=None,
        _build_plex_notify_output=PosterRenamerr._build_plex_notify_output,
    )


def _outcome_notifier(notes):
    class _StubNotifier:
        def __init__(self, *a, **k):
            pass

        def send_notification(self, output):
            notes.append(output)

    return _StubNotifier


class _OutcomeDB:
    def __init__(self, *a, **k):
        from types import SimpleNamespace as NS

        self.plex = NS(count=lambda: 1)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_UPLOADED = {"success": True, "payload": {"uploaded": [{"title": "Dune", "asset_type": "movie"}]}}


def _uploader_returning(result):
    class _U:
        def __init__(self, *a, **k):
            pass

        def run(self):
            return result

    return _U


def test_adhoc_rename_notifies_on_upload_success_not_failure(monkeypatch):
    """The notification fires only on the real OUTCOME: once when the poster
    actually uploads to Plex, and NOT when the upload fails (terminal failures
    are reported by the on-failure error handler instead)."""
    notes = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier(notes)
    )
    monkeypatch.setattr(pj, "_check_plex_upload_enabled", lambda cfg: True)
    monkeypatch.setattr(pj, "ChubDB", _OutcomeDB)

    # Successful upload → notify once.
    monkeypatch.setattr(
        "backend.util.upload_posters.PosterUploader",
        _uploader_returning(_UPLOADED),
    )
    pj._adhoc_rename_and_post(_outcome_renamer(), [{}], _logger(), 1)
    assert len(notes) == 1

    # Failed upload → NO notification (the storm case; failure handled elsewhere).
    monkeypatch.setattr(
        "backend.util.upload_posters.PosterUploader",
        _uploader_returning({"success": False, "message": "boom"}),
    )
    pj._adhoc_rename_and_post(_outcome_renamer(), [{}], _logger(), 2)
    assert len(notes) == 1  # still 1


@pytest.mark.parametrize(
    "updated, unchanged, notified", [(0, 0, 0), (1, 0, 1), (0, 1, 0)]
)
def test_a_poster_kept_out_of_plex_by_the_settings_is_not_notified(
    updated, unchanged, notified, tmp_path, monkeypatch
):
    """The uploader's own result: one film only in a hidden library, and maybe one Plex has."""
    from backend.util.upload_posters import (
        HIDDEN,
        InstanceResult,
        PosterUploader,
        UploadResult,
    )

    uploads = [UploadResult("Alien", "movie", True, "hidden", HIDDEN, "Movies 4K")]
    uploads += [UploadResult("Dune", "movie", True, "updated", "", "Movies")] * updated
    uploads += [UploadResult("Dune", "movie", True, "skipped", "", "Movies")] * unchanged
    uploader = object.__new__(PosterUploader)
    uploader.logger, uploader.manifest = StubLogger(), {}
    uploader._year_discrepancies = []
    result = uploader._compile_final_result([InstanceResult("plex1", True, True, uploads)])
    notes = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier(notes)
    )
    monkeypatch.setattr(pj, "_check_plex_upload_enabled", lambda cfg: True)
    monkeypatch.setattr(pj, "ChubDB", _OutcomeDB)
    monkeypatch.setattr(
        "backend.util.upload_posters.PosterUploader", _uploader_returning(result)
    )

    pj._adhoc_rename_and_post(_outcome_renamer(), [{}], _logger(), 1)

    assert (result["success"], len(notes)) == (True, notified)
    said = "\n".join(uploader.logger.messages["info"])
    assert f"Not uploaded, {HIDDEN}:\n  • Movies 4K: 1" in said


@pytest.mark.parametrize("add_posters, notified", [(False, 0), (True, 1)])
def test_no_server_set_to_receive_posters_sends_no_notification(add_posters, notified, monkeypatch):
    from backend.util.config import PlexScope

    notes = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier(notes)
    )
    monkeypatch.setattr(pj, "ChubDB", _OutcomeDB)
    monkeypatch.setattr(
        "backend.util.upload_posters.PosterUploader", _uploader_returning(_UPLOADED)
    )
    renamer = _outcome_renamer()
    renamer.config.plex_scope = [PlexScope(instance="plex1", add_posters=add_posters)]

    result = pj._adhoc_rename_and_post(renamer, [{}], _logger(), 1)

    assert (result["success"], len(notes)) == (True, notified)


def test_adhoc_rename_kometa_notifies_on_write(monkeypatch):
    """The kometa apply path has no Plex upload — the write to destination_dir IS
    the successful outcome, so it still notifies once."""
    notes = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier(notes)
    )

    pj._adhoc_rename_and_post(
        _outcome_renamer(apply_method="kometa"), [{}], _logger(), 1
    )
    assert len(notes) == 1


_SKIP_AS_ROOT = pytest.mark.skipif(os.getuid() == 0, reason="root writes to a 0o555 folder")


def _refusing_renamer(tmp_path, monkeypatch):
    """A kometa renamer whose border step is a real manifest-scoped border run into a read-only folder."""
    from tests.test_border_replacerr import _colour_run

    kometa = tmp_path / "kometa"
    kometa.mkdir()
    br, _encodes, _saves = _colour_run(
        tmp_path, monkeypatch, [kometa / "Daredevil (2015)" / "poster.jpg"]
    )
    renamer = _outcome_renamer(apply_method="kometa")
    renamer.config.run_border_replacerr = True
    renamer.run_poster_rename_adhoc = lambda items: {
        "success": True,
        "output": {"show": [{"title": "Marvel's Daredevil"}]},
        "manifest": {"media_cache": [1], "collections_cache": []},
    }
    # Mirrors PosterRenamerr.run_border_replacerr: border.run(manifest, process_all=False).
    renamer.run_border_replacerr = lambda manifest: br.run(manifest, process_all=False)
    return renamer, kometa


@_SKIP_AS_ROOT
def test_poster_rename_job_fails_with_the_reason_when_its_folder_refuses(
    tmp_path, monkeypatch
):
    """The poster never landed, so the job fails with the real reason and nothing is notified."""
    renamer, kometa = _refusing_renamer(tmp_path, monkeypatch)
    notes = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier(notes)
    )
    monkeypatch.setattr(
        "backend.modules.poster_renamerr.PosterRenamerr", lambda logger: renamer
    )
    kometa.chmod(0o555)
    try:
        res = pj._process_poster_rename_job({"media_items": [{}]}, _logger(), 1)
    finally:
        kometa.chmod(0o755)

    assert (res["success"], res.get("error_code"), res.get("message")) == (
        False,
        "POST_RENAME_FAILED",
        "Poster apply failed: permission denied — see the server log",
    )
    assert notes == []


def _refused_webhook(tmp_path, monkeypatch, enqueue, in_plex=True, event="Download"):
    """A real webhook job for one show whose kometa folder refuses its poster."""
    from types import SimpleNamespace as NS

    renamer, kometa = _refusing_renamer(tmp_path, monkeypatch)
    stored = [{"title": "Marvel's Daredevil", "tvdb_id": 281662, "season_number": None}]
    db = NS(
        media=NS(get_by_title_year_instance=lambda *a: stored),
        plex=NS(get_all=lambda: []),
        worker=NS(enqueue_job=enqueue),
    )

    class _Processor:
        config = ChubConfig()

        def __init__(self, logger):
            pass

        def _validate_webhook(self, data, client):
            info = {"type": "sonarr", "name": "Sonarr", "url": "u", "api": "k"}
            return {"success": True, "instance_info": info, "media_id": 1}

        def wait_for_plex_availability(self, *a, **k):
            return in_plex

    arr = NS(
        is_connected=lambda: True,
        get_show=lambda mid: {"title": "Marvel's Daredevil", "year": 2015},
        add_profile_names=lambda items: None,
        session=NS(close=lambda: None),
    )
    monkeypatch.setattr("backend.util.webhook_processor.WebhookProcessor", _Processor)
    monkeypatch.setattr("backend.util.arr.create_arr_client", lambda *a: arr)
    monkeypatch.setattr(
        "backend.modules.poster_renamerr.PosterRenamerr", lambda **k: renamer
    )
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier([])
    )
    monkeypatch.setattr(pj, "_process_media_record", lambda media, typ: [media])
    monkeypatch.setattr(pj, "_update_media_record", lambda *a: None)
    monkeypatch.setattr(pj, "_instance_force_reupload", lambda info: False)
    kometa.chmod(0o555)
    try:
        webhook = {"webhook_data": {"eventType": event}}
        return pj._process_webhook_job(webhook, _logger(), 1, db)
    finally:
        kometa.chmod(0o755)


@_SKIP_AS_ROOT
@pytest.mark.parametrize(
    "in_plex, event, minutes",
    [(True, "Download", 1), (False, "Download", 10), (False, "SeriesAdd", 1)],
    ids=["found", "scan-outlasted-the-wait", "pre-download-add"],
)
def test_webhook_retry_waits_longer_when_plex_outlasted_the_wait(
    tmp_path, monkeypatch, in_plex, event, minutes
):
    """A scan still running after the wait gets 10 minutes before the upload retry."""
    queued = []

    def _enqueue(table, payload, job_type, scheduled_at=None):
        queued.append(datetime.fromisoformat(scheduled_at))
        return {"success": True, "message": "Job enqueued successfully", "data": {}}

    before = datetime.now(timezone.utc)
    result = _refused_webhook(tmp_path, monkeypatch, _enqueue, in_plex, event)
    after = datetime.now(timezone.utc)

    assert result["success"] is True
    assert len(queued) == 1
    wait = timedelta(minutes=minutes)
    assert before + wait <= queued[0] <= after + wait


@_SKIP_AS_ROOT
def test_webhook_queues_a_retry_naming_the_poster_it_could_not_apply(
    tmp_path, monkeypatch
):
    queued = []

    def _enqueue(table, payload, job_type, scheduled_at=None):
        queued.append(job_type)
        return {"success": True, "message": "Job enqueued successfully", "data": {"job_id": 7}}

    result = _refused_webhook(tmp_path, monkeypatch, _enqueue)

    assert (result["success"], result["message"]) == (
        True,
        "Webhook processed successfully: Marvel's Daredevil "
        "(poster not applied; retry queued)",
    )
    assert queued == ["poster_rename"]


def _enqueue_raises(*a, **k):
    raise RuntimeError("database is locked")


def _enqueue_reports_failure(*a, **k):
    # The shape DBWorker.enqueue_job returns when its insert fails.
    return {
        "success": False,
        "message": "Enqueuing the job failed: database is locked — see the server log",
        "error_code": "ENQUEUE_JOB_ERROR",
    }


@_SKIP_AS_ROOT
@pytest.mark.parametrize("enqueue", [_enqueue_raises, _enqueue_reports_failure], ids=["raises", "returns-failure"])
def test_webhook_fails_when_its_retry_cannot_be_queued(tmp_path, monkeypatch, enqueue):
    """Nothing else would retry the poster, so the job must not end as success."""
    result = _refused_webhook(tmp_path, monkeypatch, enqueue)

    assert (result["success"], result.get("error_code"), result["message"]) == (
        False,
        "POST_RENAME_FAILED",
        "Webhook for Marvel's Daredevil failed: poster not applied, "
        "and its retry could not be queued",
    )


def test_an_upload_that_raises_is_a_failed_apply(monkeypatch):
    class _Unreachable:
        def __init__(self, *a, **k):
            pass

        def run(self):
            raise ConnectionError("plex.local refused the connection")

    notes = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier(notes)
    )
    monkeypatch.setattr(pj, "_check_plex_upload_enabled", lambda cfg: True)
    monkeypatch.setattr(pj, "ChubDB", _OutcomeDB)
    monkeypatch.setattr("backend.util.upload_posters.PosterUploader", _Unreachable)

    result = pj._adhoc_rename_and_post(_outcome_renamer(), [{}], _logger(), 1)

    assert result.get("upload_result") == {
        "success": False,
        "message": "Poster apply failed: could not connect — see the server log",
        "error_code": "POST_RENAME_FAILED",
    }
    assert notes == []


def test_a_failed_notification_keeps_an_applied_poster_a_success(monkeypatch):
    class _Down:
        def __init__(self, *a, **k):
            pass

        def send_notification(self, output):
            raise ConnectionError("discord.com refused the connection")

    monkeypatch.setattr("backend.util.notification.NotificationManager", _Down)

    result = pj._adhoc_rename_and_post(
        _outcome_renamer(apply_method="kometa"), [{}], _logger(), 1
    )

    assert result["success"] is True
    assert "upload_result" not in result


def test_labelarr_bulk_job_reports_a_refused_sync_as_a_failure(monkeypatch):
    """A bulk sync that refused to run must not be reported as a successful job."""

    class _Labelarr:
        def __init__(self, logger=None):
            pass

        def labelarr_bulk_sync_adhoc(self, **kwargs):
            return {
                "success": False,
                "message": "Could not refresh radarr_main; nothing was synced.",
                "error_code": "ARR_REFRESH_FAILED",
                "data": {"total": 1, "succeeded": 0, "failed": 1, "changed": 0},
            }

    monkeypatch.setattr("backend.modules.labelarr.Labelarr", _Labelarr)

    res = jp._process_labelarr_bulk_sync_job(
        {"source_instance": "radarr_main", "media_cache_ids": [1]}, _logger(), 1
    )

    assert (res["success"], res["error_code"]) == (False, "ARR_REFRESH_FAILED")


def _plex_row(title, tvdb, season=None, year="2015"):
    from backend.util.normalization import normalize_titles

    return {
        "instance_name": "plex1",
        "asset_type": "show",
        "library_name": "TV",
        "title": title,
        "normalized_title": normalize_titles(title),
        "season_number": season,
        "year": year,
        "guids": {"tvdb": tvdb},
        "plex_guid": "plex://show/daredevil",
        "plex_id": "7" if season is None else f"7{season}",
    }


def test_webhook_wait_also_looks_under_the_plex_title(monkeypatch):
    from types import SimpleNamespace as NS

    stored = [
        {"title": "Marvel's Daredevil", "tvdb_id": 281662, "season_number": None},
        {"title": "Marvel's Daredevil", "tvdb_id": 281662, "season_number": 2},
    ]
    db = NS(
        media=NS(get_by_title_year_instance=lambda *a: stored),
        plex=NS(get_all=lambda: [_plex_row("Daredevil", "281662")]),
    )
    waits = []

    class _Processor:
        config = ChubConfig()

        def __init__(self, logger):
            pass

        def _validate_webhook(self, data, client):
            info = {"type": "sonarr", "name": "Sonarr", "url": "u", "api": "k"}
            return {"success": True, "instance_info": info, "media_id": 1, "season_number": 2}

        def wait_for_plex_availability(self, *a, **k):
            waits.append(k)

    arr = NS(
        is_connected=lambda: True,
        get_show=lambda mid: {"title": "Marvel's Daredevil", "year": 2015},
        add_profile_names=lambda items: None,
        session=NS(close=lambda: None),
    )
    monkeypatch.setattr("backend.util.webhook_processor.WebhookProcessor", _Processor)
    monkeypatch.setattr("backend.util.arr.create_arr_client", lambda *a: arr)
    monkeypatch.setattr("backend.modules.poster_renamerr.PosterRenamerr", lambda **k: NS(config=ChubConfig().poster_renamerr))
    monkeypatch.setattr(pj, "_process_media_record", lambda media, typ: [media])
    monkeypatch.setattr(pj, "_update_media_record", lambda *a: None)
    monkeypatch.setattr(pj, "_instance_force_reupload", lambda info: False)
    monkeypatch.setattr(pj, "_adhoc_rename_and_post", lambda *a, **k: {"success": True})

    result = pj._process_webhook_job({"webhook_data": {}}, _logger(), 1, db)

    assert result["success"] is True
    assert waits[0]["plex_matches"] == [("Daredevil", 2015, "plex://show/daredevil")]


def test_plex_matches_come_from_the_snapshot_by_guid():
    from types import SimpleNamespace as NS

    rows = [_plex_row("Daredevil", "281662"), _plex_row("Daredevil", "281662", 1)]
    db = NS(plex=NS(get_all=lambda: rows))
    show = {"title": "Marvel's Daredevil", "tvdb_id": 281662, "season_number": None, "asset_type": "show"}
    stored = [show, {**show, "season_number": 1}]

    matches, known = pj._snapshot_copies(db, stored, "show", 1)
    unreadable = pj._snapshot_copies(NS(plex=None), stored, "show", 1)

    assert matches == [("Daredevil", 2015, "plex://show/daredevil")]
    assert (known, unreadable) == ({"plex1": ["71"]}, ([], {}))


def test_item_scoped_upload_rechecks_the_posters_it_would_skip(monkeypatch):
    seen = {}

    class _Uploader:
        def __init__(self, *a, **k):
            seen.update(k)

        def run(self):
            return {"success": True}

    monkeypatch.setattr(
        "backend.util.notification.NotificationManager", _outcome_notifier([])
    )
    monkeypatch.setattr(pj, "_check_plex_upload_enabled", lambda cfg: True)
    monkeypatch.setattr(pj, "ChubDB", _OutcomeDB)
    monkeypatch.setattr("backend.util.upload_posters.PosterUploader", _Uploader)

    pj._adhoc_rename_and_post(_outcome_renamer(), [{}], _logger(), 1)

    assert seen["verify_skips"] is True


def test_a_title_only_snapshot_match_adds_no_plex_title():
    from types import SimpleNamespace as NS

    rows = [{**_plex_row("Shōgun", None, year="1980"), "guids": {}}]
    db = NS(plex=NS(get_all=lambda: rows))
    stored = {"title": "Shogun", "year": 1980, "season_number": None, "asset_type": "show"}

    assert pj._snapshot_copies(db, stored, "show", None) == ([], {"plex1": ["7"]})


_SECRET = "http://radarr:7878/api?apikey=hunter2"


class _Raising:
    def __init__(self, *args, **kwargs):
        raise RuntimeError(_SECRET)


def _raise(*args, **kwargs):
    raise RuntimeError(_SECRET)



@pytest.mark.parametrize(
    "handler, target, replacement, payload, what",
    [
        (
            "_process_webhook_job",
            "backend.util.webhook_processor.WebhookProcessor",
            _Raising,
            {},
            "Webhook processing",
        ),
        (
            "_process_media_sync_job",
            "backend.util.config.load_config",
            _raise,
            {},
            "media_sync",
        ),
        (
            "_process_labelarr_bulk_sync_job",
            "backend.modules.labelarr.Labelarr",
            _Raising,
            {"source_instance": "radarr", "media_cache_ids": [1]},
            "Bulk labelarr sync",
        ),
        (
            "_process_cache_refresh_job",
            "backend.util.connector.Connector",
            _Raising,
            {},
            "Cache refresh",
        ),
    ],
)
def test_a_failed_job_reports_only_the_kind(
    handler, target, replacement, payload, what, monkeypatch
):
    monkeypatch.setattr(target, replacement)

    res = getattr(jp, handler)(payload, _logger(), 7, None)

    assert res["success"] is False
    assert res["message"] == f"{what} failed: unexpected error — see the server log"


def test_a_module_that_raises_records_only_the_kind(monkeypatch):
    finished = []

    class _Module(RunReport):
        config = None

        def __init__(self, logger):
            pass

        def set_job_context(self, job_id, db):
            pass

    monkeypatch.setattr("backend.modules.MODULES", {"fake": _Module})
    monkeypatch.setattr("backend.util.config.load_config", _raise)
    monkeypatch.setattr(jp, "_run_module_once", _raise)
    db = SimpleNamespace(
        run_state=SimpleNamespace(
            record_run_start=lambda *a, **k: None,
            record_run_finish=lambda *a, **k: finished.append(k["message"]),
        )
    )

    res = jp._process_module_run_job({"module_name": "fake"}, _logger(), 0, db)

    expected = "Module fake failed: unexpected error — see the server log"
    assert (res["message"], res["data"]["error"], finished) == (expected, expected, [expected])


def test_a_module_run_job_that_raises_reports_only_the_kind(monkeypatch):
    class _Broken(dict):
        def __contains__(self, key):
            raise RuntimeError(_SECRET)

    monkeypatch.setattr("backend.modules.MODULES", _Broken())

    res = jp._process_module_run_job({"module_name": "fake"}, _logger(), 0, None)

    assert res["message"] == "Module run job failed: unexpected error — see the server log"


@pytest.mark.parametrize(
    "returned, kept",
    [({"bloat": {"count": 10, "ignored_non_overlay": 2073}}, True), (None, False)],
    ids=["counts", "none"],
)
def test_a_module_run_job_keeps_the_counts_run_returns(
    monkeypatch, tmp_path, returned, kept
):
    """The page reads them back from GET /api/jobs/{id} once the job ends."""
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api import jobs as jobs_router
    from backend.util.database import ChubDB

    class _Module(RunReport):
        config = None

        def __init__(self, logger):
            pass

        def set_job_context(self, job_id, db):
            pass

        def run(self):
            return returned

    monkeypatch.setattr("backend.modules.MODULES", {"fake": _Module})
    monkeypatch.setattr("backend.util.config.load_config", _raise)
    with ChubDB(_logger(), db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        db.worker.enqueue_job("jobs", {"module_name": "fake"}, job_type="module_run")
        job = db.worker.claim_next_job("jobs")
        res = jp._process_module_run_job({"module_name": "fake"}, _logger(), 0, db)
        db.worker.mark_job_complete("jobs", job["id"], res)
        app = FastAPI()
        app.state.logger = _logger()
        app.state.db = db
        app.include_router(jobs_router.router)

        body = TestClient(app).get(f"/api/jobs/{job['id']}").json()

    data = json.loads(body["data"]["job"]["result"])["data"]
    assert data.get("result") == (returned if kept else None)
    assert ("result" in data) is kept


@pytest.mark.parametrize(
    "status, attempts, error, errors",
    [
        (404, 1, "Job failed: Media item 7 not found in Radarr", 0),
        (503, 3, "Job failed: Could not read media item 7 from Radarr", 3),
    ],
    ids=["gone", "unreadable"],
)
def test_a_webhook_for_a_movie_the_arr_cannot_give_says_why(
    monkeypatch, tmp_path, status, attempts, error, errors
):
    """Gone (404): one try, no notification. Unreadable: retried, one ERROR a try."""
    from backend.util.arr import RadarrClient
    from backend.util.database import ChubDB
    from tests.conftest import StubLogger
    from tests.test_arr_write_retries import _client

    log = StubLogger()
    arr = RadarrClient.__new__(RadarrClient)
    arr.__dict__.update(_client(monkeypatch, [status]).__dict__, connect_status=True)
    arr.logger, arr.session.close = log, lambda: None

    class _Processor:
        config = ChubConfig()

        def __init__(self, logger):
            pass

        def _validate_webhook(self, data, client):
            info = {"type": "radarr", "name": "Radarr", "url": "u", "api": "k"}
            return {"success": True, "instance_info": info, "media_id": 7}

    monkeypatch.setattr("backend.util.webhook_processor.WebhookProcessor", _Processor)
    monkeypatch.setattr("backend.util.arr.create_arr_client", lambda *a: arr)
    monkeypatch.setattr("backend.util.config.module_is_disabled", lambda name: False)

    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        worker = db.worker
        worker.logger, worker.job_type_filter = log, "webhook"
        payload = {"webhook_data": {"eventType": "Download"}}
        jid = worker.enqueue_job("jobs", payload, job_type="webhook")["data"]["job_id"]

        def run(job, _log):
            worker.running = False  # one job a pass: an empty queue polls forever
            return jp.process_job(job, log, db)

        for _ in range(5):
            if worker.get_job_by_id("jobs", jid)["status"] != "pending":
                break
            worker.execute_query("UPDATE jobs SET scheduled_at=NULL WHERE id=?", (jid,))
            worker.running = True
            worker.process_pending_jobs("jobs", run)
        row = worker.get_job_by_id("jobs", jid)

    assert (row["status"], row["attempts"], row["error"]) == ("error", attempts, error)
    assert len(log.messages["error"]) == errors
