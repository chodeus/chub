"""The bloat pass copies Plex's database itself; off a local disk it asks Plex only once Plex is idle."""

import os
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from backend.modules import poster_cleanarr
from backend.modules.poster_cleanarr import (
    PlexBusy,
    PlexBusyAssetsLeft,
    PlexUnreadable,
    PosterCleanarr,
)
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.plex_metadata import plex_db_file
from tests.conftest import StubLogger

POSTERS = os.path.join("Metadata", "Movies", "a", "x.bundle", "Uploads", "posters")
_EMPTY = {"count": 0, "total_size": 0}


def _plex(tmp_path, wal_row=None):
    """Plex's folder: posters old, new and bloat, its DB naming 'old'; returns the open writer."""
    plex = tmp_path / "plex"
    for name in ("old", "new", "bloat"):
        poster = plex / POSTERS / name
        poster.parent.mkdir(parents=True, exist_ok=True)
        poster.write_bytes(b"x")
    db = plex_db_file(str(plex))
    os.makedirs(os.path.dirname(db))
    writer = sqlite3.connect(db)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(
        "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, user_thumb_url TEXT, user_art_url TEXT)"
    )
    writer.execute("INSERT INTO metadata_items (user_thumb_url) VALUES ('upload://posters/old')")
    writer.commit()
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    if wal_row:
        writer.execute("INSERT INTO metadata_items (user_thumb_url) VALUES (?)", (wal_row,))
        writer.commit()
    return plex, writer


def _module(tmp_path, plex, passes=(_EMPTY, _EMPTY)):
    """A Report run on ``plex`` whose Plex instance is 'plex'."""
    m = object.__new__(PosterCleanarr)
    m.logger = StubLogger()
    m._cancel_event = None
    m.mode = "report"
    m.plex_path = str(plex)
    m.working_dir = str(tmp_path / "work")
    os.makedirs(m.working_dir)
    m.full_config = ChubConfig()
    m.full_config.instances.plex["plex"] = InstanceDetail(url="http://plex:32400", api="token")
    m.config = SimpleNamespace(
        instances=["plex"],
        timeout=600,
        use_existing_db=False,
        overlays_only=False,
        target_paths=None,
        excluded_libraries=[],
    )
    m._run_asset_passes = lambda: passes
    return m


class _Plex:
    """Plex as plexapi shows it: each read of ``activities`` takes the next list of task titles."""

    _baseurl = "http://plex:32400"
    _token = "token"

    def __init__(self, *busy):
        self.busy = list(busy)
        self.asked = 0

    @property
    def activities(self):
        self.asked += 1
        titles = self.busy.pop(0) if self.busy else []
        return [SimpleNamespace(title=t, type="library.update") for t in titles]


@pytest.fixture
def plex_api(monkeypatch, tmp_path):
    """Plex over HTTP: the connection, and its database download, recorded with when it came."""
    served = tmp_path / "served.db"
    con = sqlite3.connect(served)
    con.execute(
        "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, user_thumb_url TEXT, user_art_url TEXT)"
    )
    con.execute("INSERT INTO metadata_items (user_thumb_url) VALUES ('upload://posters/old')")
    con.commit()
    con.close()
    api = SimpleNamespace(server=_Plex(), downloads=[])

    def get(url, **_kw):
        api.downloads.append((url, api.server.asked))
        body = served.read_bytes()
        return SimpleNamespace(
            headers={"content-length": str(len(body))},
            raise_for_status=lambda: None,
            iter_content=lambda chunk_size: [body],
        )

    monkeypatch.setattr("backend.util.plex.connect_plex_with_retry", lambda *a, **k: api.server)
    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr(poster_cleanarr, "PLEX_IDLE_POLL", 0)
    return api


def _reported(m):
    return sorted(
        os.path.basename(line.split("] ", 1)[1].rsplit(" (", 1)[0])
        for line in m.logger.messages["debug"]
        if line.startswith("  [REPORT]")
    )


def test_on_a_local_disk_plex_is_never_asked_and_its_newest_writes_count(
    tmp_path, local_disk, plex_api
):
    plex, writer = _plex(tmp_path, wal_row="upload://posters/new")
    m = _module(tmp_path, plex)

    output = m.run()
    writer.close()

    assert (_reported(m), output["bloat"]["count"]) == (["bloat"], 1)
    assert (plex_api.downloads, plex_api.server.asked) == ([], 0)


def test_a_copy_that_fails_on_a_local_disk_asks_an_idle_plex_instead(
    tmp_path, local_disk, plex_api
):
    plex, writer = _plex(tmp_path)
    writer.close()
    with open(plex_db_file(str(plex)), "wb") as db:
        db.write(b"not a database" * 100)
    m = _module(tmp_path, plex)

    m.run()

    copied = [w for w in m.logger.messages["warning"] if w.startswith("Could not copy Plex's database")]
    assert len(copied) == 1
    assert plex_api.downloads == [("http://plex:32400/diagnostics/databases", 1)]
    assert (_reported(m), m.logger.messages["error"]) == (["bloat", "new"], [])


def test_off_a_local_disk_an_idle_plex_is_asked_at_once(tmp_path, plex_api):
    plex, writer = _plex(tmp_path)
    writer.close()
    m = _module(tmp_path, plex)

    m.run()

    assert plex_api.downloads == [("http://plex:32400/diagnostics/databases", 1)]
    assert _reported(m) == ["bloat", "new"]
    assert (
        f"Plex's database at {plex_db_file(str(plex))} is on an unknown filesystem, "
        "not a local disk, so it is downloaded from Plex once Plex is idle."
    ) in m.logger.messages["info"]


def test_off_a_local_disk_plex_is_asked_only_once_its_tasks_end(tmp_path, plex_api):
    plex, writer = _plex(tmp_path)
    writer.close()
    plex_api.server.busy = [["Scanning Music"], ["Scanning Music"]]
    m = _module(tmp_path, plex)

    m.run()

    assert plex_api.downloads == [("http://plex:32400/diagnostics/databases", 3)]
    waits = [i for i in m.logger.messages["info"] if i.startswith("Plex is busy")]
    assert waits == [
        "Plex is busy (Scanning Music); waiting for it to finish before asking for its database."
    ]
    assert _reported(m) == ["bloat", "new"]


@pytest.mark.parametrize(
    "asset_passes,failure",
    [((_EMPTY, _EMPTY), PlexBusy), (({"incomplete": True}, _EMPTY), PlexBusyAssetsLeft)],
    ids=["bloat-only", "asset-pass-too"],
)
def test_a_plex_busy_for_the_whole_wait_is_never_asked(
    tmp_path, plex_api, monkeypatch, asset_passes, failure
):
    plex, writer = _plex(tmp_path)
    writer.close()
    monkeypatch.setattr(poster_cleanarr, "PLEX_IDLE_WAIT", 0)
    plex_api.server.busy = [["Updating Metadata", "Butler tasks"]]
    m = _module(tmp_path, plex, passes=asset_passes)

    with pytest.raises(PlexBusy) as raised:
        m.run()

    assert type(raised.value) is failure
    assert raised.value.public.startswith("Plex stayed busy, so its database was not downloaded")
    assert (plex_api.downloads, _reported(m)) == ([], [])
    (error,) = m.logger.messages["error"]
    assert "(Butler tasks, Updating Metadata)" in error
    assert "/mnt/cache/appdata/plex" in error


def test_a_plex_that_cannot_say_what_it_is_doing_is_never_asked(
    tmp_path, plex_api, monkeypatch
):
    plex, writer = _plex(tmp_path)
    writer.close()

    def refused(_self):
        raise ConnectionError("refused")

    monkeypatch.setattr(_Plex, "activities", property(refused))
    m = _module(tmp_path, plex)

    with pytest.raises(PlexUnreadable) as raised:
        m.run()

    assert type(raised.value) is PlexUnreadable
    assert plex_api.downloads == []
    assert [e for e in m.logger.messages["error"] if "Could not ask Plex" in e]


@pytest.mark.parametrize("busy", [[["Scanning Music"]] * 5, []], ids=["plex-busy", "plex-idle"])
def test_a_cancelled_run_never_asks_plex(tmp_path, plex_api, busy):
    plex, writer = _plex(tmp_path)
    writer.close()
    plex_api.server.busy = busy
    m = _module(tmp_path, plex)
    m._cancel_event = threading.Event()
    m._cancel_event.set()

    output = m.run()

    assert (output["bloat"]["count"], plex_api.downloads) == (0, [])
    assert m.logger.messages["error"] == []


def test_a_local_disk_without_plex_s_database_asks_plex(tmp_path, local_disk, plex_api):
    plex, writer = _plex(tmp_path)
    writer.close()
    os.remove(plex_db_file(str(plex)))
    m = _module(tmp_path, plex)

    m.run()

    assert plex_api.downloads == [("http://plex:32400/diagnostics/databases", 1)]
    assert _reported(m) == ["bloat", "new"]


def test_a_recent_copy_is_reused_without_copying_or_asking(tmp_path, local_disk, plex_api):
    plex, writer = _plex(tmp_path, wal_row="upload://posters/new")
    writer.close()
    m = _module(tmp_path, plex)
    m.config.use_existing_db = True
    os.replace(tmp_path / "served.db", os.path.join(m.working_dir, poster_cleanarr.PLEX_DB_NAME))

    m.run()

    assert (_reported(m), plex_api.downloads) == (["bloat", "new"], [])
    assert [i for i in m.logger.messages["info"] if i.startswith("Reusing existing database")]


def test_cancel_cuts_a_pause_short_even_if_plex_then_goes_idle(tmp_path, plex_api, monkeypatch):
    plex, writer = _plex(tmp_path)
    writer.close()
    monkeypatch.setattr(poster_cleanarr, "PLEX_IDLE_POLL", 60)
    plex_api.server.busy = [["Scanning Music"]]
    m = _module(tmp_path, plex)
    m._cancel_event = threading.Event()
    timer = threading.Timer(0.2, m._cancel_event.set)
    timer.start()

    started = time.monotonic()
    m.run()
    timer.cancel()

    assert time.monotonic() - started < 10
    assert (plex_api.server.asked, plex_api.downloads) == (1, [])
