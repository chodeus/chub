"""Shared pytest fixtures for CHUB test suite."""

import logging
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

# Test files import this as tests.conftest: reuse this load rather than run it a second time.
sys.modules.setdefault("tests.conftest", sys.modules[__name__])
_REPO = Path(__file__).resolve().parents[1]
# Set before any backend import reads them, so CHUB's config, database and logs go to a temp folder.
_STATE_DIR = tempfile.mkdtemp(prefix="chub-tests-")
os.environ["CONFIG_DIR"] = _STATE_DIR
os.environ["LOG_DIR"] = os.path.join(_STATE_DIR, "logs")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.util import paths  # noqa: E402
from backend.util.config import (  # noqa: E402
    ChubConfig,
    InstanceDetail,
    InstancesConfig,
    JduparrConfig,
    NohlConfig,
)
from backend.util.notification import ErrorNotifyHandler, NotificationManager  # noqa: E402
from backend.util.notification_formatting import message_parts  # noqa: E402

# Also moves the <repo>/config and <repo>/logs fallbacks and the legacy <repo>/config/chub.db.
paths._REPO_ROOT = Path(_STATE_DIR)


def _checkout_state() -> dict:
    """Each path under the checkout's config and log folders: a file's ctime, or -1 for a folder."""
    state = {}
    for folder in ("logs", "config", "tests/.cfgtmp"):
        root = _REPO / folder
        for path in (root, *root.rglob("*")) if root.exists() else ():
            try:
                st = path.lstat()
            except OSError:
                continue
            # ctime, not mtime: a write that restores mtime (os.utime, copy2) still moves ctime.
            state[str(path.relative_to(_REPO))] = -1 if stat.S_ISDIR(st.st_mode) else st.st_ctime_ns
    return state


_BEFORE = _checkout_state()


def pytest_sessionfinish(session):
    """Remove the tests' state folder, and fail the run if the checkout's config or log folders changed."""
    shutil.rmtree(_STATE_DIR, ignore_errors=True)
    after = _checkout_state()
    stray = sorted(p for p in _BEFORE.keys() | after.keys() if _BEFORE.get(p) != after.get(p))
    if not stray:
        return
    message = "These checkout paths changed during the test run; tests write under tmp_path: " + ", ".join(stray)
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter:
        reporter.write_line(message, red=True)
    else:
        sys.stderr.write(message + "\n")
    if session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def plex_config(**servers):
    """The part of ChubConfig that holds the Plex instances."""
    return SimpleNamespace(instances=SimpleNamespace(plex=servers))


def rename_instance(db, *args):
    """``db.rename_instance`` in a transaction of its own, as Settings runs it."""
    with db.media.get_connection() as conn:
        moved = db.rename_instance(conn, *args)
        conn.commit()
    return moved


class StubLogger:
    """Minimal logger that satisfies the interface used across modules."""

    def __init__(self):
        self.messages = {"debug": [], "info": [], "warning": [], "error": []}

    def debug(self, *args, **kwargs):
        if args:
            self.messages["debug"].append(args[0])

    def info(self, *args, **kwargs):
        if args:
            self.messages["info"].append(args[0])

    def warning(self, *args, **kwargs):
        if args:
            self.messages["warning"].append(args[0])

    def error(self, *args, **kwargs):
        if args:
            self.messages["error"].append(args[0])

    def log_outro(self):
        pass

    def get_adapter(self, *_a, **_kw):
        return self


@pytest.fixture(autouse=True)
def _reset_schedule_state():
    """Clear the scheduler's per-minute fired guard (module state) for each test."""
    from backend.util import scheduler

    scheduler._last_fired.clear()


@pytest.fixture(autouse=True)
def _no_mount_table(monkeypatch):
    """No disk reads as local unless a test lays out its own mount table (``local_disk``)."""
    monkeypatch.setattr("backend.util.plex_metadata.MOUNTINFO", os.devnull)


@pytest.fixture
def local_disk(tmp_path, monkeypatch):
    """A mount table that puts tmp_path on a local zfs disk."""
    table = tmp_path / "mountinfo"
    table.write_text(
        f"1 0 0:1 / / rw - overlay overlay rw\n2 1 0:2 / {tmp_path} rw - zfs cache/appdata rw\n"
    )
    monkeypatch.setattr("backend.util.plex_metadata.MOUNTINFO", str(table))
    return table


@pytest.fixture
def stub_logger():
    return StubLogger()


@pytest.fixture
def empty_config():
    """A ChubConfig with no instances or paths configured."""
    return ChubConfig()


@pytest.fixture
def config_with_roots(tmp_path):
    """Build a config with concrete filesystem roots pinned under tmp_path."""
    posters_src = tmp_path / "posters_src"
    posters_dst = tmp_path / "posters_dst"
    nohl_src = tmp_path / "nohl_src"
    jdup_src = tmp_path / "jdup_src"
    for d in (posters_src, posters_dst, nohl_src, jdup_src):
        d.mkdir()

    config = ChubConfig()
    config.poster_renamerr.source_dirs = [str(posters_src)]
    config.poster_renamerr.destination_dir = str(posters_dst)
    config.nohl = NohlConfig(source_dirs=[str(nohl_src)])
    config.jduparr = JduparrConfig(source_dirs=[str(jdup_src)])
    return config, tmp_path


@pytest.fixture
def tightening_config(monkeypatch):
    """Factory: patch load_config to authorize `allowed` for the first N calls, then nothing."""

    def _install(allowed, authorized_calls=1):
        calls = []

        def _load():
            calls.append(1)
            config = ChubConfig()
            if len(calls) <= authorized_calls:
                config.poster_renamerr.source_dirs = [str(allowed)]
            return config

        monkeypatch.setattr("backend.util.config.load_config", _load)
        return calls

    return _install


@pytest.fixture
def instances_config():
    return InstancesConfig(
        radarr={
            "radarr_main": InstanceDetail(url="http://radarr:7878", api="abc"),
        },
        sonarr={
            "sonarr_main": InstanceDetail(url="http://sonarr:8989", api="def"),
        },
        plex={
            "plex_main": InstanceDetail(url="http://plex:32400", api="token"),
        },
    )


class _NoopConnector:
    """Connector double: every sync succeeds, changes nothing, finds no collections."""

    def __init__(self, db=None, logger=None, instance_map=None):
        self.instance_map = instance_map or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def update_arr_database(self):
        return [
            SimpleNamespace(instance_name=name, success=True)
            for name in self.instance_map.get("arrs", [])
        ]

    def update_collections_database(self):
        return [
            SimpleNamespace(instance_name=name, success=True)
            for name in self.instance_map.get("plex", {})
        ]

    def whole_server_collections(self):
        return []


@pytest.fixture
def noop_media_resync(monkeypatch):
    """resync_media and plex_collections succeed without contacting any app."""
    monkeypatch.setattr("backend.util.connector.Connector", _NoopConnector)


@pytest.fixture
def umask_022():
    """Pin the umask, so a new file's mode (0o644) differs from a 0o600 source's."""
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


def catch_alerts(monkeypatch, module_name: str, config) -> tuple:
    """``(module_logger, alerts)``: each failure alert its errors send, as ``(event, module, text)``."""
    alerts, logger = [], logging.getLogger(module_name)

    def send(_manager, output, event="success", match_module=None):
        alerts.append((event, match_module, output["error_message"]))
        return {"success": True}

    monkeypatch.setattr(NotificationManager, "send_notification", send)
    monkeypatch.setattr(logger, "handlers", [ErrorNotifyHandler(config)])
    return logger, alerts


def discord_text(module_name: str, output) -> dict:
    """A module's notification as Discord shows it: ``{heading: text}``, the description under ""."""
    parts = message_parts(module_name, output)
    shown = {}
    for payload in NotificationManager.build_discord_payload(module_name, parts, "now"):
        for embed in payload["embeds"]:
            if embed["description"]:
                shown[""] = embed["description"]
            for field in embed["fields"]:  # a list over the limit goes on under a blank heading
                shown[field["name"]] = "\n".join(filter(None, [shown.get(field["name"]), field["value"]]))
    return shown
