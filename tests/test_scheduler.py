"""Tests for backend/util/scheduler.py — schedule format parsing & dispatch."""

from datetime import datetime
from types import SimpleNamespace

import pytest

import backend.util.scheduler as scheduler
from backend.util.config import InstanceDetail
from tests.conftest import StubLogger

# Re-exports kept as module-level names so the test bodies stay readable;
# they all live on `scheduler` so monkeypatching `scheduler.datetime` is
# still effective.
ChubScheduler = scheduler.ChubScheduler
_iter_monthly_entries = scheduler._iter_monthly_entries
_iter_weekly_entries = scheduler._iter_weekly_entries
_normalize_weekday = scheduler._normalize_weekday
check_schedule = scheduler.check_schedule
print_schedule_table = scheduler.print_schedule_table


# --- Weekday normalization ---


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("mon", "monday"),
        ("MON", "monday"),
        ("monday", "monday"),
        ("1", "monday"),
        ("7", "sunday"),
        ("0", "sunday"),
        ("fri", "friday"),
        ("Thurs", "thursday"),
    ],
)
def test_normalize_weekday(raw, expected):
    assert _normalize_weekday(raw) == expected


def test_normalize_weekday_unknown_passes_through_lowercased():
    assert _normalize_weekday("notaday") == "notaday"


# --- Weekly / Monthly entry iteration ---


def test_iter_weekly_entries_comma_form():
    out = list(_iter_weekly_entries("Mon,Fri@09:00"))
    assert ("monday", "09:00") in out
    assert ("friday", "09:00") in out


def test_iter_weekly_entries_pipe_form():
    out = list(_iter_weekly_entries("monday@09:00|friday@10:00"))
    assert ("monday", "09:00") in out
    assert ("friday", "10:00") in out


def test_iter_weekly_entries_skips_malformed():
    # No @ -> skipped
    out = list(_iter_weekly_entries("nodayhere"))
    assert out == []


def test_iter_monthly_entries_comma_form():
    out = list(_iter_monthly_entries("1,15@09:00"))
    assert ("1", "09:00") in out
    assert ("15", "09:00") in out


# --- check_schedule frequencies ---


class FixedNow(datetime):
    target = (2024, 5, 6, 9, 0)

    @classmethod
    def now(cls, tz=None):
        return cls(*cls.target, tzinfo=tz)


def test_check_schedule_hourly_match(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    assert check_schedule("x", "hourly(0)", None) is True


def test_check_schedule_hourly_no_match(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    assert check_schedule("x", "hourly(30)", None) is False


def test_check_schedule_daily(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    assert check_schedule("x", "daily(09:00)", None) is True
    assert check_schedule("x", "daily(10:00)", None) is False


def test_check_schedule_daily_pipe_form(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    assert check_schedule("x", "daily(08:00|09:00|10:00)", None) is True


def test_check_schedule_weekly(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    # FixedNow = Monday 9am
    assert check_schedule("x", "weekly(monday@09:00)", None) is True
    assert check_schedule("x", "weekly(tuesday@09:00)", None) is False


def test_check_schedule_monthly(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    # FixedNow = day 6
    assert check_schedule("x", "monthly(6@09:00)", None) is True
    assert check_schedule("x", "monthly(7@09:00)", None) is False


def test_check_schedule_range_inside(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    # FixedNow = 2024-05-06
    assert check_schedule("x", "range(5/1-5/31)", None) is True


def test_check_schedule_range_outside(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    assert check_schedule("x", "range(1/1-1/31)", None) is False


@pytest.mark.parametrize("schedule", ["daily(|09:00)", "range(|5/1-5/31)"])
def test_check_schedule_skips_empty_segments(monkeypatch, schedule):
    # validate_schedule accepts these, so a stored one must still fire.
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    result = check_schedule("x", schedule, None)
    assert result is True


@pytest.mark.parametrize(
    "target, expected",
    [
        ((2024, 12, 31, 9, 0), True),
        ((2025, 1, 1, 9, 0), True),
        ((2025, 1, 2, 23, 59), True),
        ((2025, 1, 3, 0, 0), False),
        ((2024, 7, 1, 9, 0), False),
    ],
)
def test_check_schedule_range_crosses_new_year(monkeypatch, target, expected):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    monkeypatch.setattr(FixedNow, "target", target)
    result = check_schedule("x", "range(12/30-01/02)", None)
    assert result is expected


@pytest.mark.parametrize(
    "target, expected",
    [
        ((2024, 6, 5, 9, 0), True),
        ((2024, 6, 10, 23, 59), True),
        ((2024, 6, 11, 0, 0), False),
        ((2024, 6, 14, 23, 59), False),
        ((2024, 6, 15, 0, 0), True),
    ],
)
def test_check_schedule_range_wraps_inside_one_month(monkeypatch, target, expected):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    monkeypatch.setattr(FixedNow, "target", target)
    result = check_schedule("x", "range(06/15-06/10)", None)
    assert result is expected


def test_check_schedule_bad_format_returns_false(stub_logger):
    """No parens at all -> falls into ValueError handler."""
    assert check_schedule("x", "garbage", stub_logger) is False


def test_check_schedule_bad_format_with_none_logger_does_not_raise():
    """Error paths must tolerate logger=None (the signature allows it)."""
    assert check_schedule("x", "garbage", None) is False
    assert check_schedule("x", "daily(not-a-time)", None) is False


def test_check_schedule_unknown_frequency_returns_false(stub_logger):
    assert check_schedule("x", "yearly(2024)", stub_logger) is False


# --- print_schedule_table ---


def test_print_schedule_table_no_logger():
    # Should be a no-op when logger is None
    print_schedule_table(None, {"x": "daily(09:00)"})


def test_print_schedule_table_with_logger(stub_logger):
    print_schedule_table(stub_logger, {"a": "daily(09:00)", "b": "weekly(mon@09:00)"})
    assert len(stub_logger.messages["info"]) >= 1


def _save(monkeypatch, cfg):
    """Make ``cfg`` the saved config, which every tick reads."""
    cfg.general = SimpleNamespace(disabled_modules=[])
    cfg.instances = SimpleNamespace(sync_schedule="")
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)


# --- ChubScheduler skip-when-running ---


class FakeOrchRunning:
    def __init__(self):
        self.calls = []

    def get_module_status(self, name):
        return {"running": True}

    def run_module_async(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"success": True, "data": {}}


def test_scheduler_skips_currently_running(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={"upgradinatorr": "daily(09:00)"},
        upgradinatorr=SimpleNamespace(instances_list=[]),
    )
    orch = FakeOrchRunning()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert orch.calls == []


class FakeOrchOK:
    def __init__(self):
        self.calls = []

    def get_module_status(self, name):
        return {"running": False}

    def run_module_async(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"success": True, "data": {}}


def test_scheduler_enqueues_due_module(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={"nohl": "daily(09:00)"},
        upgradinatorr=SimpleNamespace(instances_list=[]),
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    names = [c[0][0] for c in orch.calls]
    assert "nohl" in names


def test_scheduler_failed_queue_does_not_raise(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)

    class FakeOrchFail:
        def get_module_status(self, name):
            return {"running": False}

        def run_module_async(self, *a, **kw):
            return {"success": False, "message": "queue full"}

    cfg = SimpleNamespace(
        schedule={"nohl": "daily(09:00)"},
        upgradinatorr=SimpleNamespace(instances_list=[]),
    )
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=FakeOrchFail())
    # Should swallow the failure without raising
    s._tick(cfg.schedule)


def test_scheduler_upgradinatorr_profile_disabled_skipped(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={},
        upgradinatorr=SimpleNamespace(
            instances_list=[
                SimpleNamespace(
                    label="disabled",
                    enabled=False,
                    schedule="daily(09:00)",
                    instance="radarr_main",
                )
            ]
        ),
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert orch.calls == []


def test_scheduler_upgradinatorr_profile_no_schedule_skipped(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={},
        upgradinatorr=SimpleNamespace(
            instances_list=[
                SimpleNamespace(
                    label="p", enabled=True, schedule="", instance="radarr_main"
                )
            ]
        ),
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert orch.calls == []


def test_scheduler_does_not_double_run_upgradinatorr(monkeypatch):
    """If upgradinatorr was already queued via top-level schedule, skip profile dispatch."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={"upgradinatorr": "daily(09:00)"},
        upgradinatorr=SimpleNamespace(
            instances_list=[
                SimpleNamespace(
                    label="p",
                    enabled=True,
                    schedule="daily(09:00)",
                    instance="radarr_main",
                )
            ]
        ),
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    # Only one call, no profile-level dispatch
    assert len(orch.calls) == 1
    assert orch.calls[0][0][0] == "upgradinatorr"
    # Args/kwargs should be plain "scheduled" origin, not profile overrides
    assert orch.calls[0][0][1] == "scheduled"


@pytest.mark.parametrize(
    "queued, level, line",
    [
        (True, "info", "Running scheduled Upgradinatorr profile(s): p"),
        (False, "error", "Failed to queue Upgradinatorr profiles: busy"),
    ],
)
def test_a_profile_run_logs_its_outcome_at_its_level_or_prints_it(
    monkeypatch, capsys, stub_logger, queued, level, line
):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    profile = SimpleNamespace(label="p", enabled=True, schedule="daily(09:00)")
    cfg = SimpleNamespace(upgradinatorr=SimpleNamespace(instances_list=[profile]))
    orch = FakeOrchOK()
    if not queued:
        orch.run_module_async = lambda *a, **k: {"success": False, "message": "busy"}
    for logger in (stub_logger, None):
        scheduler._last_fired.clear()
        s = ChubScheduler(cfg, logger=logger, module_orchestrator=orch)
        s._tick_upgradinatorr_profiles(set())
    printed = capsys.readouterr().out.splitlines()
    assert line in stub_logger.messages[level]
    assert printed[-1] == f"[SCHEDULER] {line}"


# --- ChubScheduler multi-block schedules (schedule_blocks) ---


def test_scheduler_schedule_block_fires_with_overrides(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={},
        upgradinatorr=SimpleNamespace(instances_list=[]),
        schedule_blocks={
            "poster_cleanarr": [
                SimpleNamespace(
                    label="daily report",
                    enabled=True,
                    schedule="daily(09:00)",
                    overrides={"mode": "report"},
                ),
            ]
        },
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert len(orch.calls) == 1
    args, kwargs = orch.calls[0]
    assert args[0] == "poster_cleanarr"
    assert kwargs["overrides"] == {"mode": "report"}


def test_scheduler_schedule_block_disabled_and_empty_skipped(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={},
        upgradinatorr=SimpleNamespace(instances_list=[]),
        schedule_blocks={
            "poster_cleanarr": [
                SimpleNamespace(
                    label="off",
                    enabled=False,
                    schedule="daily(09:00)",
                    overrides={"mode": "remove"},
                ),
                SimpleNamespace(
                    label="no-sched", enabled=True, schedule="", overrides={}
                ),
            ]
        },
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert orch.calls == []


def test_scheduler_schedule_block_skips_already_queued(monkeypatch):
    """A top-level schedule already queued the module — blocks must not re-fire."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={"poster_cleanarr": "daily(09:00)"},
        upgradinatorr=SimpleNamespace(instances_list=[]),
        schedule_blocks={
            "poster_cleanarr": [
                SimpleNamespace(
                    label="b",
                    enabled=True,
                    schedule="daily(09:00)",
                    overrides={"mode": "remove"},
                ),
            ]
        },
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert len(orch.calls) == 1
    args, _ = orch.calls[0]
    assert args[1] == "scheduled"  # top-level origin, not a block dispatch


def test_scheduler_schedule_blocks_merge_overrides_last_wins(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={},
        upgradinatorr=SimpleNamespace(instances_list=[]),
        schedule_blocks={
            "poster_cleanarr": [
                SimpleNamespace(
                    label="a",
                    enabled=True,
                    schedule="daily(09:00)",
                    overrides={"mode": "report", "orphan_assets_enabled": True},
                ),
                SimpleNamespace(
                    label="b",
                    enabled=True,
                    schedule="weekly(monday@09:00)",
                    overrides={"mode": "remove"},
                ),
            ]
        },
    )
    orch = FakeOrchOK()
    _save(monkeypatch, cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert len(orch.calls) == 1
    _, kwargs = orch.calls[0]
    assert kwargs["overrides"] == {"mode": "remove", "orphan_assets_enabled": True}


# --- media_sync scheduled from Instances settings ---


def _media_sync_scheduler(enq):
    """A ChubScheduler whose orchestrator.db.worker records enqueue_job calls."""
    worker = SimpleNamespace(
        enqueue_job=lambda table, payload, job_type: (
            enq.append((table, payload, job_type)) or {"success": True}
        )
    )
    orch = SimpleNamespace(db=SimpleNamespace(worker=worker))
    sch = object.__new__(ChubScheduler)
    sch.module_orchestrator = orch
    sch.logger = None
    return sch


def test_tick_media_sync_enqueues_job_when_due(monkeypatch):
    """When the Instances-page sync schedule is due, a `media_sync` JOB is
    enqueued (not a module run) — it logs to General, not a module log."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)  # Mon 09:00
    enq = []
    _media_sync_scheduler(enq)._tick_media_sync("daily(09:00)")
    assert any(job_type == "media_sync" for (_t, _p, job_type) in enq)


def test_tick_media_sync_skips_when_schedule_empty(monkeypatch):
    """Empty sync_schedule = disabled — nothing is enqueued."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    enq = []
    _media_sync_scheduler(enq)._tick_media_sync("")
    assert enq == []


def test_tick_media_sync_skips_when_not_due(monkeypatch):
    """A schedule that doesn't match the current time enqueues nothing."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)  # 09:00
    enq = []
    _media_sync_scheduler(enq)._tick_media_sync("daily(03:00)")
    assert enq == []


def test_health_snapshot_reads_live_config_not_the_init_capture(
    tmp_path, monkeypatch
):
    """A reload must reach the next probe pass — swap load_config, not mutate."""
    from backend.util.database import ChubDB

    stale = SimpleNamespace(
        instances=SimpleNamespace(
            plex={},
            radarr={"gone": SimpleNamespace(url="http://radarr:7878", api="k")},
            sonarr={},
            lidarr={},
        )
    )
    live = SimpleNamespace(
        instances=SimpleNamespace(plex={}, radarr={}, sonarr={}, lidarr={})
    )
    monkeypatch.setattr("backend.util.config.load_config", lambda *a, **k: live)
    monkeypatch.setattr(
        "backend.util.scheduler.SCHEDULER_HEALTH_RETENTION_DAYS", 30, raising=False
    )

    calls = []
    monkeypatch.setattr(
        "requests.get", lambda *a, **k: calls.append(a) or SimpleNamespace(ok=True, status_code=200)
    )

    class _Log:
        def __getattr__(self, _):
            return lambda *a, **k: None

        def get_adapter(self, *_a, **_kw):
            return self

    s = ChubScheduler(stale, logger=_Log(), module_orchestrator=SimpleNamespace())
    db_path = str(tmp_path / "chub.db")
    real_init = ChubDB.__init__
    monkeypatch.setattr(
        ChubDB,
        "__init__",
        lambda self, logger, quiet=False: real_init(self, _Log(), db_path=db_path),
    )

    s._write_health_snapshot()

    assert calls == []  # the removed instance was not probed
    with ChubDB(_Log()) as db:
        assert db.system_health.recent_snapshots() == []  # and nothing was recorded


def test_a_probe_error_records_only_its_kind(tmp_path, monkeypatch):
    """Snapshots reach the dashboard: the kind of failure, never its text."""
    from backend.util.database import ChubDB

    cfg = SimpleNamespace(
        instances=SimpleNamespace(
            plex={},
            radarr={"Radarr": InstanceDetail(url="http://radarr:7878", api="k")},
            sonarr={},
            lidarr={},
        )
    )
    monkeypatch.setattr("backend.util.config.load_config", lambda *a, **k: cfg)

    def boom(*a, **k):
        raise ValueError("http://radarr:7878/api?apikey=hunter2")

    monkeypatch.setattr("requests.get", boom)
    monkeypatch.setattr("backend.util.ssrf_guard.is_safe_url", lambda url: (True, None))

    class _Log:
        def __getattr__(self, _):
            return lambda *a, **k: None

        def get_adapter(self, *_a, **_kw):
            return self

    s = ChubScheduler(cfg, logger=_Log(), module_orchestrator=SimpleNamespace())
    db_path = str(tmp_path / "chub.db")
    real_init = ChubDB.__init__
    monkeypatch.setattr(
        ChubDB,
        "__init__",
        lambda self, logger, quiet=False: real_init(self, _Log(), db_path=db_path),
    )

    s._write_health_snapshot()

    with ChubDB(_Log()) as db:
        [row] = db.system_health.recent_snapshots()
    assert (row["status"], row["error"]) == ("error", "unexpected error")


@pytest.fixture
def health(tmp_path, monkeypatch):
    """The scheduler's health check with one Radarr: ``status`` is its answer, ``pass_time`` ticks once a minute."""
    from backend.util.database import ChubDB

    radarr = {"Radarr": InstanceDetail(url="http://radarr:7878", api="k")}
    cfg = SimpleNamespace(instances=SimpleNamespace(plex={}, radarr=radarr, sonarr={}, lidarr={}))
    env = SimpleNamespace(status=503, minute=0, checked=[], instances=cfg.instances)
    log = StubLogger()

    def answer(*_a, **_k):
        env.checked.append(env.minute)
        if isinstance(env.status, Exception):
            raise env.status
        return SimpleNamespace(ok=env.status == 200, status_code=env.status)

    def pass_time(minutes):
        """The minutes at which it asked Radarr."""
        env.checked.clear()
        for _ in range(minutes):
            env.minute += 1
            env.scheduler._system_tick()
        return list(env.checked)

    monkeypatch.setattr("backend.util.config.load_config", lambda *_a, **_k: cfg)
    monkeypatch.setattr("requests.get", answer)
    monkeypatch.setattr("backend.util.ssrf_guard.is_safe_url", lambda _url: (True, None))
    monkeypatch.setattr(scheduler, "time", SimpleNamespace(monotonic=lambda: env.minute * 60.0))
    now_running = lambda target, **_k: SimpleNamespace(start=target)  # noqa: E731
    monkeypatch.setattr(scheduler, "threading", SimpleNamespace(Thread=now_running))
    real_init, db_path = ChubDB.__init__, str(tmp_path / "chub.db")
    monkeypatch.setattr(ChubDB, "__init__", lambda self, logger, quiet=False: real_init(self, log, db_path=db_path))
    env.scheduler, env.pass_time = ChubScheduler(cfg, logger=log, module_orchestrator=SimpleNamespace()), pass_time
    env.db = lambda: ChubDB(log)
    return env


@pytest.mark.parametrize("status", [503, ValueError("reset")], ids=["unhealthy", "error"])
def test_a_check_that_finds_an_instance_down_is_repeated_ever_later(health, status):
    health.status = status

    checked = health.pass_time(24 * 60)

    waits = [later - earlier for earlier, later in zip(checked, checked[1:])]
    assert (checked[0], waits) == (1, [5, 10, 20, 40, 80, 160, 320, 360, 360])


def test_an_instance_back_up_shows_within_minutes_and_is_then_asked_every_six_hours(health):
    health.pass_time(3)
    health.status = 200
    checked = health.pass_time(12 * 60)

    assert checked == [6, 366]
    with health.db() as db:
        latest = db.system_health.recent_snapshots()[0]
    assert latest["status"] == "healthy"


def test_a_later_failure_starts_again_with_a_short_wait(health):
    health.pass_time(40)
    health.status = 200
    [healthy_at] = health.pass_time(60)
    health.status = 503
    checked = health.pass_time(400)

    assert checked == [healthy_at + minutes for minutes in (360, 365, 375, 395)]


def test_a_check_that_fails_itself_is_repeated_soon(health, monkeypatch):
    health.status = 200
    monkeypatch.setattr(ChubScheduler, "_prune_old_health_snapshots", lambda _self: None)
    real = ChubScheduler._write_health_snapshot
    answers = [lambda _self: 1 / 0]
    monkeypatch.setattr(ChubScheduler, "_write_health_snapshot", lambda self: (answers.pop() if answers else real)(self))

    checked = health.pass_time(60)

    assert checked == [6]


def test_no_instances_are_nothing_to_ask_again_soon(health):
    health.instances.radarr.clear()
    ran = []
    health.scheduler._prune_old_health_snapshots = lambda: ran.append(health.minute)

    health.pass_time(400)

    assert ran == [1, 361]


def test_tick_skips_everything_when_config_is_unreadable(monkeypatch):
    """Fail closed: a config read failure must not empty the disabled set and
    auto-run every module the admin turned off, destructive ones included."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={"nohl": "hourly(00)"},
        upgradinatorr=SimpleNamespace(instances_list=[]),
    )
    orch = FakeOrchOK()

    import backend.util.config as config_mod

    def _boom():
        raise OSError("config.yml is mid-write")

    monkeypatch.setattr(config_mod, "load_config", _boom)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert orch.calls == []


def test_disabled_module_does_not_run_via_schedule_blocks(monkeypatch):
    """"Hard-disabled modules never auto-run" was enforced only on the plain
    schedule loop; schedule_blocks and upgradinatorr profiles bypassed it."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={},
        schedule_blocks={"nohl": [{"schedule": "hourly(00)", "label": "b1"}]},
        upgradinatorr=SimpleNamespace(instances_list=[]),
        general=SimpleNamespace(disabled_modules=["nohl"]),
        instances=SimpleNamespace(sync_schedule=""),
    )
    orch = FakeOrchOK()

    import backend.util.config as config_mod

    monkeypatch.setattr(config_mod, "load_config", lambda: cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert orch.calls == []


def test_disabled_upgradinatorr_does_not_run_via_profile_schedules(monkeypatch):
    """Same invariant on the third dispatch path."""
    monkeypatch.setattr(scheduler, "datetime", FixedNow)
    cfg = SimpleNamespace(
        schedule={},
        schedule_blocks={},
        upgradinatorr=SimpleNamespace(
            instances_list=[{"enabled": True, "schedule": "hourly(00)", "name": "p1"}]
        ),
        general=SimpleNamespace(disabled_modules=["upgradinatorr"]),
        instances=SimpleNamespace(sync_schedule=""),
    )
    orch = FakeOrchOK()

    import backend.util.config as config_mod

    monkeypatch.setattr(config_mod, "load_config", lambda: cfg)
    s = ChubScheduler(cfg, logger=None, module_orchestrator=orch)
    s._tick(cfg.schedule)
    assert orch.calls == []
