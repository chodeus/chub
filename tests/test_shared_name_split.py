"""CHUB renames the second of two *arr apps with one name, and the modules that used it list the new name."""

import contextlib
import importlib
import io
import json
import os
import sqlite3
import threading
import zipfile
from types import SimpleNamespace

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.api import main as api_main  # noqa: E402
from backend.api import system  # noqa: E402
from backend.modules.asset_passes import AssetPasses  # noqa: E402
from backend.util import shared_names  # noqa: E402
from backend.util.config import (  # noqa: E402
    ChubConfig,
    ConfigError,
    InstanceDetail,
    LabelarrMapping,
    NestarrMapping,
    NestarrPlexInstance,
    ScheduleBlock,
    UpgradinatorrInstance,
    load_config,
    save_config,
)
from backend.util.database import ChubDB  # noqa: E402
from backend.util.logger import Logger  # noqa: E402
from backend.util.public_error import PublicError  # noqa: E402
from backend.util.scheduler import ChubScheduler  # noqa: E402
from backend.util.webhook_processor import WebhookProcessor  # noqa: E402
from tests.conftest import StubLogger  # noqa: E402

ARRS = ("radarr", "sonarr", "lidarr")
LISTS = [
    ("poster_renamerr", "instances"),
    ("asset_renamerr", "instances"),
    ("unmatched_assets", "instances"),
    ("poster_cleanarr", "orphan_instances"),
    ("renameinatorr", "instances"),
    ("health_checkarr", "instances"),
    ("queue_cleanarr", "instances"),
    ("tagarr", "instances"),
    ("nohl", "instances"),
]


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _saved(*kinds, extra=(), off=()):
    """Save a config with an app of each type named Main, which every module lists."""
    config = ChubConfig()
    for kind in kinds:
        getattr(config.instances, kind)["Main"] = InstanceDetail(url=f"http://{kind}", api="k", enabled=kind not in off)
    for kind, name in extra:
        getattr(config.instances, kind)[name] = InstanceDetail(url=f"http://{name}", api="k")
    for module, field in LISTS:
        setattr(getattr(config, module), field, ["Main"])
    config.upgradinatorr.instances_list = [UpgradinatorrInstance(instance="Main")]
    config.labelarr.mappings = [LabelarrMapping(app_instance="Main")]
    config.nestarr.library_mappings = [
        NestarrMapping(
            arr_instance="Main", plex_instances=[NestarrPlexInstance(instance="Plex", library_names=["Films"])]
        )
    ]
    config.poster_cleanarr.instances = config.plex_maintenance.instances = ["Main"]  # a Plex can share the name too
    config.instances.plex["Main"] = InstanceDetail(url="http://plex", api="k")
    save_config(config)
    return config


def _names(config):
    return {kind: list(getattr(config.instances, kind)) for kind in (*ARRS, "plex")}


def _backups(tmp_path):
    return sorted(p.name for p in tmp_path.glob("config.yml.*"))


def test_the_second_app_gets_its_own_name_and_the_modules_that_used_both_list_it(db, tmp_path):
    before = _saved("radarr", "sonarr", extra=[("sonarr", "Anime")])
    log = StubLogger()

    shared_names.rename_shared_names(db, log)

    config = load_config()
    assert _names(config) == {
        "radarr": ["Main"], "sonarr": ["Main (Sonarr)", "Anime"], "lidarr": [], "plex": ["Main"],
    }
    assert config.instances.sonarr["Main (Sonarr)"] == before.instances.sonarr["Main"]
    both = ["Main", "Main (Sonarr)"]
    assert {(m, f): getattr(getattr(config, m), f) for m, f in LISTS} == {
        **{key: both for key in LISTS}, ("nohl", "instances"): ["Main (Sonarr)"],
    }
    assert [entry.instance for entry in config.upgradinatorr.instances_list] == ["Main"]
    assert [mapping.app_instance for mapping in config.labelarr.mappings] == ["Main"]
    assert [(m.arr_instance, m.plex_instances[0].library_names) for m in config.nestarr.library_mappings] == [
        ("Main", ["Films"]), ("Main (Sonarr)", ["Films"]),
    ]
    assert config.poster_cleanarr.instances == config.plex_maintenance.instances == ["Main"]
    [warning] = log.messages["warning"]
    assert "'Main (Sonarr)'" in warning and "Radarr" in warning
    [backup] = _backups(tmp_path)
    assert load_config(str(tmp_path / backup)) == before


def test_a_schedule_blocks_own_instance_list_gets_the_new_name_as_the_setting_does(db):
    config = _saved("radarr", "sonarr")
    config.schedule_blocks = {
        module: [ScheduleBlock(schedule="hourly(00)", overrides={"mode": "report", field: ["Main"]})]
        for module, field in (("nohl", "instances"), ("poster_cleanarr", "orphan_instances"))
    }
    config.schedule_blocks["tagarr"] = [ScheduleBlock(schedule="hourly(00)", overrides={"mode": "report"})]
    mapping = {"arr_instance": "Main", "plex_instances": []}
    config.schedule_blocks["nestarr"] = [ScheduleBlock(schedule="hourly(00)", overrides={"library_mappings": [mapping]})]
    save_config(config)

    shared_names.rename_shared_names(db, StubLogger())

    assert {module: block.overrides for module, [block] in load_config().schedule_blocks.items()} == {
        "nohl": {"mode": "report", "instances": ["Main (Sonarr)"]},
        "poster_cleanarr": {"mode": "report", "orphan_instances": ["Main", "Main (Sonarr)"]},
        "tagarr": {"mode": "report"},
        "nestarr": {"library_mappings": [mapping, {**mapping, "arr_instance": "Main (Sonarr)"}]},
    }


def test_only_poster_cleanarrs_list_is_read_in_any_case(db):
    config = _saved("radarr", "sonarr")
    config.poster_cleanarr.orphan_instances = config.tagarr.instances = ["main"]
    save_config(config)

    shared_names.rename_shared_names(db, StubLogger())

    after = load_config()
    assert after.poster_cleanarr.orphan_instances == ["main", "Main (Sonarr)"]
    assert after.tagarr.instances == ["main"]


@pytest.mark.parametrize("missing", ["url", "api"])
def test_an_app_without_a_url_or_key_is_left_as_it_is(db, tmp_path, missing):
    config = _saved("radarr", "sonarr")
    setattr(config.instances.sonarr["Main"], missing, "")
    save_config(config)

    shared_names.rename_shared_names(db, StubLogger())

    assert load_config() == config
    assert _backups(tmp_path) == []


MODULES = {
    "nohl": "Nohl",
    "renameinatorr": "Renameinatorr",
    "health_checkarr": "HealthCheckarr",
    "queue_cleanarr": "QueueCleanarr",
    "tagarr": "Tagarr",
    "upgradinatorr": "Upgradinatorr",
    "nestarr": "Nestarr",
}


@pytest.mark.parametrize("kinds", [ARRS[:2], ARRS[1:], ARRS[::2], ARRS], ids="+".join)
@pytest.mark.parametrize("name", MODULES)
def test_a_module_that_calls_the_apps_itself_reaches_the_same_ones_as_before(db, monkeypatch, name, kinds):
    monkeypatch.setattr("backend.util.database.get_db_path", lambda: db.db_path)
    module = importlib.import_module(f"backend.modules.{name}")
    asked = []
    monkeypatch.setattr(module, "create_arr_client", lambda url, *_a: asked.append(url))
    _saved(*kinds)

    def connects_to():
        asked.clear()
        with contextlib.suppress(PublicError):  # some end a run that reached no app with one
            getattr(module, MODULES[name])(logger=StubLogger()).run()
        return sorted(asked)

    before = connects_to()
    shared_names.rename_shared_names(db, StubLogger())
    after = connects_to()

    assert before
    assert after == before


def test_the_cached_rows_follow_and_upgradinatorrs_stay_with_the_first_app(db):
    _saved("radarr", "sonarr")
    db.sync_state.mark_synced("radarr", "Main")
    db.sync_state.mark_synced("sonarr", "Main")
    db.upgradinatorr_inflight.stage("Main", 7, None, 5, "Dune")

    shared_names.rename_shared_names(db, StubLogger())

    synced = {
        (kind, name): db.sync_state.age_seconds(kind, name) is not None
        for kind in ("radarr", "sonarr")
        for name in ("Main", "Main (Sonarr)")
    }
    assert synced == {
        ("radarr", "Main"): True, ("radarr", "Main (Sonarr)"): False,
        ("sonarr", "Main"): False, ("sonarr", "Main (Sonarr)"): True,
    }
    assert db.upgradinatorr_inflight.get("Main")["label"] == "Dune"


def test_an_app_already_called_that_leaves_the_next_number(db):
    _saved("radarr", "sonarr", extra=[("lidarr", "main (sonarr)")])

    shared_names.rename_shared_names(db, StubLogger())

    assert _names(load_config())["sonarr"] == ["Main (Sonarr 2)"]


@pytest.mark.parametrize("kinds", [("radarr",), ("radarr", "plex")], ids="+".join)
def test_a_config_without_a_shared_name_is_not_written(db, tmp_path, kinds):
    _saved(*kinds)
    path = tmp_path / "config.yml"
    before = (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)

    shared_names.rename_shared_names(db, StubLogger())

    assert (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino) == before
    assert _backups(tmp_path) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to a read-only folder")
def test_a_config_that_cannot_be_backed_up_is_left_as_it_is(db, tmp_path, monkeypatch):
    _saved("radarr", "sonarr")
    before = (tmp_path / "config.yml").read_bytes()
    log = StubLogger()
    tmp_path.chmod(0o500)
    try:
        shared_names.rename_shared_names(db, log)
    finally:
        tmp_path.chmod(0o700)

    assert (tmp_path / "config.yml").read_bytes() == before
    [failure] = log.messages["error"]
    assert "still share a name" in failure


TITLES = {"radarr": "Film One", "sonarr": "Show One"}


@pytest.fixture
def posters(db, tmp_path):
    """A Radarr and a Sonarr named Main with one cached title each, and a folder with both posters."""
    _saved("radarr", "sonarr")
    folder = tmp_path / "assets"
    folder.mkdir()
    for kind, asset_type in (("radarr", "movie"), ("sonarr", "show")):
        title = TITLES[kind]
        db.media.execute_query(
            "INSERT INTO media_cache (identity_key, instance_name, source, title, normalized_title, asset_type) "
            "VALUES (?, 'Main', ?, ?, ?, ?)",
            (f"Main|{asset_type}|{title}", kind, title, title.lower().replace(" ", ""), asset_type),
        )
        db.sync_state.mark_synced(kind, "Main")
        (folder / f"{title}.png").write_bytes(b"x")
    return folder


def _left_after_orphan_removal(db, folder, module, field):
    """The posters that the module's saved list keeps, by the real orphan pass in remove mode."""
    names = getattr(getattr(load_config(), module), field)
    AssetPasses(StubLogger())._run_orphan_pass(db, names, [str(folder)], "remove", False, StubLogger())
    return sorted(p.stem for p in folder.glob("*.png"))


ORPHAN_LISTS = [("poster_cleanarr", "orphan_instances"), ("poster_renamerr", "instances")]


@pytest.mark.parametrize("module, field", ORPHAN_LISTS)
def test_the_orphan_removal_keeps_the_posters_of_both_apps(db, posters, module, field):
    shared_names.rename_shared_names(db, StubLogger())

    left = _left_after_orphan_removal(db, posters, module, field)
    assert _names(load_config())["sonarr"] == ["Main (Sonarr)"]
    assert left == ["Film One", "Show One"]


def test_the_orphan_removal_takes_the_posters_of_an_app_that_is_not_listed(db, posters):
    shared_names.rename_shared_names(db, StubLogger())
    config = load_config()
    config.poster_cleanarr.orphan_instances = ["Main"]
    save_config(config)

    left = _left_after_orphan_removal(db, posters, "poster_cleanarr", "orphan_instances")

    assert left == ["Film One"]


def _runs(db):
    """The overrides of each module run on record."""
    rows = db.worker.execute_query("SELECT payload FROM jobs WHERE type = 'module_run'", fetch_all=True)
    return {run["module_name"]: run.get("overrides") for run in (json.loads(row["payload"]) for row in rows)}


def _enqueue(db, module, overrides=None):
    payload = {"module_name": module} if overrides is None else {"module_name": module, "overrides": overrides}
    return db.worker.enqueue_job("jobs", payload, job_type="module_run")["data"]["job_id"]


def test_a_queued_an_interrupted_and_a_failed_run_list_the_new_name(db):
    _saved("radarr", "sonarr")
    _enqueue(db, "poster_cleanarr", {"mode": "remove", "orphan_instances": ["main"]})
    db.worker.claim_next_job("jobs")  # running when CHUB stops
    failed = _enqueue(db, "tagarr", {"instances": ["Main"], "dry_run": True})
    db.worker.execute_query("UPDATE jobs SET status = 'error' WHERE id = ?", (failed,))
    _enqueue(db, "nohl", {"instances": ["Main"]})
    _enqueue(db, "renameinatorr", {"instances": ["Other"]})
    _enqueue(db, "health_checkarr")

    shared_names.rename_shared_names(db, StubLogger())

    assert _runs(db) == {
        "poster_cleanarr": {"mode": "remove", "orphan_instances": ["main", "Main (Sonarr)"]},
        "tagarr": {"instances": ["Main", "Main (Sonarr)"], "dry_run": True},
        "nohl": {"instances": ["Main (Sonarr)"]},
        "renameinatorr": {"instances": ["Other"]},
        "health_checkarr": None,
    }


def _save_fails(_db, monkeypatch):
    def full(_config):
        raise ConfigError("Failed to save configuration")

    monkeypatch.setattr(shared_names, "save_config", full)


def _database_fails_part_way(db, _monkeypatch):
    db.media.execute_query("ALTER TABLE tagarr_tags RENAME TO away")


def _commit_fails(db, monkeypatch):
    class Full:
        def __init__(self, conn):
            self.execute = conn.execute

        def commit(self):
            raise sqlite3.OperationalError("database or disk is full")

    connect = db.media.get_connection

    @contextlib.contextmanager
    def full():
        with connect() as conn:
            yield Full(conn)

    monkeypatch.setattr(db.media, "get_connection", full)


@pytest.mark.parametrize("fault", [_save_fails, _database_fails_part_way, _commit_fails])
def test_a_rename_that_fails_part_way_changes_nothing(db, tmp_path, posters, monkeypatch, fault):
    # A removed Sonarr's confirmed row already has the key that the rename gives to the confirmed "Show One".
    db.media.execute_query("UPDATE media_cache SET user_confirmed = 1 WHERE source = 'sonarr'")
    db.media.execute_query(
        "INSERT INTO media_cache (identity_key, instance_name, source, title, normalized_title, asset_type, user_confirmed) "
        "VALUES ('Main (Sonarr)|show|Show One', 'Main (Sonarr)', 'sonarr', 'Show One', 'showone', 'show', 1)"
    )
    _enqueue(db, "nohl", {"instances": ["Main"]})
    before, rows = load_config(), db.media.get_all()
    log = StubLogger()

    with monkeypatch.context() as patch:
        fault(db, patch)
        shared_names.rename_shared_names(db, log)

    [failure] = log.messages["error"]
    assert "still share a name" in failure
    assert load_config() == before
    assert _backups(tmp_path) == []
    assert db.media.get_all() == rows
    assert _runs(db) == {"nohl": {"instances": ["Main"]}}
    for module, field in ORPHAN_LISTS:
        left = _left_after_orphan_removal(db, posters, module, field)
        assert left == ["Film One", "Show One"]


def test_a_rename_that_failed_is_done_at_the_next_start(db, posters, monkeypatch):
    with monkeypatch.context() as patch:
        _save_fails(db, patch)
        shared_names.rename_shared_names(db, StubLogger())

    shared_names.rename_shared_names(db, StubLogger())

    assert _names(load_config())["sonarr"] == ["Main (Sonarr)"]
    assert sorted((row["instance_name"], row["title"]) for row in db.media.get_all()) == [
        ("Main", "Film One"), ("Main (Sonarr)", "Show One"),
    ]


def test_chub_renames_as_it_starts_and_every_run_after_that_has_the_new_name(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    config = _saved("radarr", "sonarr")
    config.schedule_blocks["nohl"] = [ScheduleBlock(schedule="cron(* * * * *)", overrides={"instances": ["Main"]})]
    save_config(config)
    with ChubDB(StubLogger()) as database:
        _enqueue(database, "nohl", {"instances": ["Main"]})
        database.worker.claim_next_job("jobs")  # the stop interrupts this run, and the next start repeats it
    repeated, done = [], threading.Event()

    def process(job, _logger, _db):
        repeated.append(json.loads(job["payload"])["overrides"])
        done.set()
        return {"success": True}

    monkeypatch.setattr(api_main, "process_job", process)
    queued = []
    orchestrator = SimpleNamespace(
        db=None,
        get_module_status=lambda _name: {"running": False},
        run_module_async=lambda name, _origin, overrides=None: queued.append((name, overrides)) or {"success": True},
    )
    scheduler = ChubScheduler(load_config(), None, orchestrator)  # made before the web server, as main.py does
    logger = Logger(log_level="INFO", module_name="general")
    monkeypatch.setattr(api_main.app.state, "logger", logger, raising=False)
    monkeypatch.setattr(api_main.app.state, "module_orchestrator", orchestrator, raising=False)
    monkeypatch.setattr("backend.util.scheduler._last_fired", {}, raising=False)

    with TestClient(api_main.app):
        scheduler._tick({})
        done.wait(15)

    assert _names(load_config())["sonarr"] == ["Main (Sonarr)"]
    assert repeated == [{"instances": ["Main (Sonarr)"]}]
    assert queued == [("nohl", {"instances": ["Main (Sonarr)"]})]


def _webhook(instance, media_type):
    processor = WebhookProcessor.__new__(WebhookProcessor)
    processor.config, processor.logger = load_config(), StubLogger()
    return processor._find_arr_instance({"instance_override": instance}, media_type).get("url")


def test_a_webhook_that_still_sends_the_old_name_finds_the_renamed_app(db):
    _saved("radarr", "sonarr")
    before = (_webhook("Main", "movie"), _webhook("Main", "series"))

    shared_names.rename_shared_names(db, StubLogger())

    assert before == ("http://radarr", "http://sonarr")
    assert (_webhook("Main", "movie"), _webhook("Main", "series")) == before
    assert _webhook("Other", "series") is None


@pytest.mark.parametrize(
    "extra, off, reached",
    [
        ([("lidarr", "main (sonarr)")], (), "http://sonarr"),  # renamed to Main (Sonarr 2)
        ([("sonarr", "Main (Sonarr)")], (), None),  # either Sonarr could be the one
        ([], ("sonarr",), None),
    ],
    ids=["numbered", "two fit", "switched off"],
)
def test_the_old_name_never_reaches_another_app(db, extra, off, reached):
    _saved("radarr", "sonarr", extra=extra, off=off)

    shared_names.rename_shared_names(db, StubLogger())

    assert _webhook("Main", "series") == reached


@pytest.mark.parametrize("sent", ["Main", "main"])
def test_a_switched_off_app_is_not_replaced_by_one_with_a_longer_name(db, sent):
    _saved("sonarr", extra=[("sonarr", "Main (Sonarr)")], off=("sonarr",))

    assert _webhook(sent, "series") is None


def test_a_restored_backup_with_a_shared_name_is_split_at_once(db, tmp_path):
    _saved("radarr", "sonarr")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as backup:
        backup.write(tmp_path / "config.yml", "config.yml")
    save_config(ChubConfig())
    app = FastAPI()
    app.state.logger, app.state.db = StubLogger(), db
    app.include_router(system.router)

    restored = TestClient(app).post("/api/restore", files={"file": ("backup.zip", archive.getvalue(), "application/zip")})

    assert restored.status_code == 200
    assert _names(load_config())["sonarr"] == ["Main (Sonarr)"]
