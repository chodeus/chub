"""The stored GDrive sync time, and which drives the statistics list."""

import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import posters
from backend.modules.sync_gdrive import SyncGDrive
from backend.util.config import ConfigParseError, clear_config_cache
from backend.util.database import ChubDB
from backend.util.database.db_base import DatabaseBase
from tests.conftest import StubLogger

# Stands in for the rclone binary: `config create` works, `sync` ends as told.
FAKE_RCLONE = """#!/bin/sh
[ "$1" = sync ] || exit 0
echo "$@" > "$CONFIG_DIR/rclone-args"
[ -z "$FAKE_RCLONE_COPIES" ] || {
  echo x > "$CONFIG_DIR/posters/Movies/$FAKE_RCLONE_COPIES"
  echo "2026/12/27 13:00:00 INFO  : $FAKE_RCLONE_COPIES: Copied (new)"
}
exit "${FAKE_RCLONE_EXIT:-0}"
"""
# Noon local time: gather_folder_stats dates a file in the host's time zone.
FILE_TIME = datetime(2020, 9, 13, 12).timestamp()
LISTS = ("sources/gdrive/search", "gdrive/stats", "stats")


class Server:
    """The shipped sync module and poster API over one config folder."""

    def __init__(self, root, monkeypatch):
        self.root = root
        self.monkeypatch = monkeypatch
        rclone = root / "rclone"
        rclone.write_text(FAKE_RCLONE)
        rclone.chmod(0o755)
        monkeypatch.setenv("CONFIG_DIR", str(root))
        monkeypatch.setenv("RCLONE_PATH", str(rclone))
        # Create the file now: without it get_db_path may pick a developer's own chub.db.
        DatabaseBase.init_schema(str(root / "chub.db"))

    def configure(self, *names, dry_run=False):
        drives = [
            {"name": n, "id": f"id-{n}", "location": str(self.root / "posters" / n)}
            for n in names
        ]
        for drive in drives:
            poster = os.path.join(drive["location"], "Dune (2021).jpg")
            os.makedirs(drive["location"], exist_ok=True)
            with open(poster, "w") as f:
                f.write("x")
            os.utime(poster, (FILE_TIME, FILE_TIME))
        config = {"sync_gdrive": {"gdrive_list": drives, "dry_run": dry_run}}
        (self.root / "config.yml").write_text(yaml.safe_dump(config))
        clear_config_cache()

    def sync(self, exit_code=0):
        self.monkeypatch.setenv("FAKE_RCLONE_EXIT", str(exit_code))
        syncer = SyncGDrive(logger=StubLogger())
        if exit_code:
            with pytest.raises(RuntimeError, match="GDrive sync failed"):
                syncer.run(notify=False)
        else:
            syncer.run(notify=False)

    def request(self, method, path, body=None):
        with ChubDB(StubLogger(), quiet=True) as db:
            app = FastAPI()
            app.state.logger, app.state.db = StubLogger(), db
            app.include_router(posters.router)
            response = TestClient(app).request(method, f"/api/posters/{path}", json=body)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def drives(self, path):
        data = self.request("GET", path)
        rows = data.get("sources", data.get("gdrive_stats"))
        return {os.path.basename(row["location"]): row for row in rows}


@pytest.fixture
def server(tmp_path, monkeypatch):
    yield Server(tmp_path, monkeypatch)
    clear_config_cache()


@pytest.mark.parametrize("path", LISTS)
def test_a_finished_sync_is_dated_by_its_own_time_not_the_newest_file(server, path):
    server.configure("Movies")

    server.sync()

    row = server.drives(path)["Movies"]
    age = datetime.now(timezone.utc) - datetime.fromisoformat(row["last_synced"])
    assert timedelta(0) <= age < timedelta(minutes=1)
    assert row["last_updated"] == "20200913"


@pytest.mark.parametrize("exit_code, dry_run", [(1, False), (0, True)], ids=["failed", "dry-run"])
def test_a_failed_or_dry_run_sync_records_no_time(server, exit_code, dry_run):
    server.configure("Movies", dry_run=dry_run)

    server.sync(exit_code)

    row = server.drives("stats")["Movies"]
    assert (row["file_count"], row["last_synced"]) == (1, None)


def test_a_failed_sync_lists_the_posters_it_did_copy(server, monkeypatch):
    server.configure("Movies")
    server.sync()
    monkeypatch.setenv("FAKE_RCLONE_COPIES", "Arrival (2016).jpg")

    server.sync(exit_code=1)

    with ChubDB(StubLogger(), quiet=True) as db:
        rows = db.poster.execute_query("SELECT title FROM poster_cache", fetch_all=True)
    assert sorted(row["title"] for row in rows) == ["Arrival", "Dune"]


def test_the_time_of_the_last_finished_sync_is_kept(server):
    server.configure("Movies")
    server.sync()
    earlier = "2026-01-02T03:04:05+00:00"
    with ChubDB(StubLogger(), quiet=True) as db:
        db.stats.execute_query("UPDATE gdrive_stats SET last_synced=?", (earlier,))

    server.sync(exit_code=1)
    after_failure = server.drives("stats")["Movies"]
    assert after_failure["last_synced"] == earlier
    server.configure("Movies", dry_run=True)
    server.sync()
    after_dry_run = server.drives("stats")["Movies"]
    recounted = server.drives("gdrive/stats")["Movies"]
    assert after_dry_run["last_synced"] == recounted["last_synced"] == earlier

    server.configure("Movies")
    server.sync()
    after_sync = server.drives("stats")["Movies"]
    assert after_sync["last_synced"] > earlier


@pytest.mark.parametrize("path", LISTS)
def test_a_removed_drive_leaves_the_statistics_and_returns_with_its_time(server, path):
    server.configure("Movies", "Extras")
    server.sync()
    synced = server.drives(path)
    assert set(synced) == {"Movies", "Extras"}

    server.configure("Movies")
    without_extras = server.drives(path)
    assert set(without_extras) == {"Movies"}

    server.configure("Movies", "Extras")
    returned = server.drives(path)
    assert returned["Extras"]["last_synced"] == synced["Extras"]["last_synced"]


@pytest.mark.parametrize("path", LISTS)
def test_another_google_folder_at_the_same_location_has_no_sync_until_its_own(server, path):
    server.configure("Movies")
    server.sync()
    config = (server.root / "config.yml").read_text()
    assert config.count("id: id-Movies") == 1
    (server.root / "config.yml").write_text(config.replace("id-Movies", "id-Other"))
    clear_config_cache()

    before_sync = server.drives(path)["Movies"]
    assert before_sync["last_synced"] is None
    server.sync(exit_code=1)
    after_failure = server.drives(path)["Movies"]
    assert after_failure["last_synced"] is None
    server.sync()
    after_sync = server.drives(path)["Movies"]
    assert after_sync["last_synced"] is not None


@pytest.mark.parametrize("path", LISTS)
def test_a_drive_is_listed_before_its_first_sync(server, path):
    server.configure("Movies")
    server.sync()

    server.configure("Movies", "Extras")

    drives = server.drives(path)
    assert set(drives) == {"Movies", "Extras"}
    assert drives["Extras"]["last_synced"] is None


def test_deleting_a_drives_local_folder_forgets_its_sync(server):
    server.configure("Movies", "Extras")
    server.sync()
    folder = server.drives("stats")["Extras"]["location"]

    server.request("POST", "gdrive/delete-local", {"location": folder})

    for path in ("sources/gdrive/search", "gdrive/stats"):
        drives = server.drives(path)
        assert (drives["Extras"]["file_count"], drives["Extras"]["last_synced"]) == (0, None)
        assert drives["Movies"]["last_synced"] is not None


def test_a_database_from_before_the_sync_time_gets_the_column(server):
    server.configure("Movies")
    server.sync()
    path = str(server.root / "chub.db")
    conn = sqlite3.connect(path)
    for column in ("last_synced", "synced_id"):
        conn.execute(f"ALTER TABLE gdrive_stats DROP COLUMN {column}")
    conn.close()

    DatabaseBase.init_schema(path, force=True)

    row = server.drives("stats")["Movies"]
    assert (row["file_count"], row["last_synced"]) == (1, None)


@pytest.mark.parametrize("path", LISTS)
def test_an_unreadable_config_is_not_shown_as_a_server_without_drives(server, path):
    server.configure("Movies")
    server.sync()
    (server.root / "config.yml").write_text("sync_gdrive: [")
    clear_config_cache()

    with pytest.raises(ConfigParseError):
        server.drives(path)


def test_a_sync_gives_rclone_a_one_minute_timeout(server):
    server.configure("Posters")
    server.sync()

    assert " --timeout=60s " in (server.root / "rclone-args").read_text()
