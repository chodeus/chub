"""A poster_cleanarr run that cannot do its mode fails its job."""

import os
from types import SimpleNamespace

import pytest

from backend.modules.poster_cleanarr import (
    RESTORE_DIR_NAME,
    CleanupFailed,
    FilesLeft,
    PlexPathMissing,
    PlexUnreadable,
    PosterCleanarr,
    UnknownMode,
)
from backend.util import job_processor as jp
from backend.util.config import ChubConfig
from backend.util.database import ChubDB
from tests.conftest import StubLogger

_EMPTY = {"count": 0, "total_size": 0}


def _module(tmp_path, monkeypatch, mode):
    """A run on a Plex folder under tmp_path; returns it and the asset passes it ran."""
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    m = object.__new__(PosterCleanarr)
    m.logger = StubLogger()
    m._cancel_event = None
    m.mode = mode
    m.plex_path = str(plex)
    m.full_config = ChubConfig()
    m.config = SimpleNamespace(
        local_db=False,
        use_existing_db=False,
        ignore_running=False,
        overlays_only=False,
        target_paths=None,
        excluded_libraries=[],
    )
    passes = []
    monkeypatch.setattr(
        m, "_run_asset_passes", lambda: passes.append(mode) or (_EMPTY, _EMPTY)
    )
    return m, passes


def _config_for(monkeypatch, plex):
    """Saved config whose poster_cleanarr reads the Plex folder ``plex``."""
    cfg = ChubConfig()
    cfg.poster_cleanarr.plex_path = str(plex)
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: cfg)


def test_a_failed_cleanup_job_is_not_run_again(tmp_path, monkeypatch):
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    (plex / RESTORE_DIR_NAME).mkdir()
    _config_for(monkeypatch, plex)
    payload = {"module_name": "poster_cleanarr", "overrides": {"mode": "move"}}
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        job_id = db.worker.enqueue_job("jobs", payload, job_type="module_run")["data"][
            "job_id"
        ]

        def process(job, log):
            db.worker.running = False  # the loop ends after this one attempt
            return jp.process_job(job, log, db)

        db.worker.running = True
        db.worker.process_pending_jobs("jobs", process)
        row = db.worker.get_job_by_id("jobs", job_id)

    assert (row["status"], row["attempts"]) == ("error", 1)


@pytest.mark.parametrize(
    "mode, linked, refusal",
    [
        (
            "move",
            False,
            "the restore directory holds moved images: run Restore or Clear first",
        ),
        (
            "restore",
            True,
            "the restore directory is a link, not a folder: nothing was restored",
        ),
    ],
    ids=["move-while-a-restore-is-pending", "restore-from-a-linked-dir"],
)
def test_a_refused_run_fails_its_job(tmp_path, monkeypatch, mode, linked, refusal):
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    held = tmp_path / "held" if linked else plex / RESTORE_DIR_NAME
    (held / "Movies").mkdir(parents=True)
    (held / "Movies" / "p.jpg").write_bytes(b"x")
    if linked:
        (plex / RESTORE_DIR_NAME).symlink_to(held, target_is_directory=True)
    _config_for(monkeypatch, plex)
    payload = {"module_name": "poster_cleanarr", "overrides": {"mode": mode}}
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        res = jp._process_module_run_job(payload, StubLogger(), 0, db)

    assert (res["success"], res["message"]) == (
        False,
        f"Module poster_cleanarr failed: {refusal} — see the server log",
    )
    assert (held / "Movies" / "p.jpg").read_bytes() == b"x"
    assert not (plex / "Metadata" / "Movies" / "p").exists()


@pytest.mark.parametrize(
    "mode, plex_path, refusal",
    [
        ("tidy", None, UnknownMode),
        ("move", "", PlexPathMissing),
        ("remove", "missing", PlexPathMissing),
    ],
    ids=["unknown-mode", "no-plex-path", "plex-path-gone"],
)
def test_a_run_that_cannot_start_fails(tmp_path, monkeypatch, mode, plex_path, refusal):
    m, passes = _module(tmp_path, monkeypatch, mode)
    if plex_path is not None:
        m.plex_path = plex_path and str(tmp_path / plex_path)

    with pytest.raises(CleanupFailed) as raised:
        m.run()

    assert (type(raised.value), str(raised.value), passes) == (
        refusal,
        refusal.public,
        [],
    )


def test_a_run_that_cannot_reach_plex_fails(tmp_path, monkeypatch):
    m, passes = _module(tmp_path, monkeypatch, "remove")
    monkeypatch.setattr(m, "_get_plex_server", lambda: None)

    with pytest.raises(PlexUnreadable):
        m.run()

    assert passes == []


def test_a_run_whose_plex_database_cannot_be_read_fails_after_the_asset_passes(
    tmp_path, monkeypatch
):
    m, passes = _module(tmp_path, monkeypatch, "move")
    monkeypatch.setattr(m, "_get_plex_server", lambda: object())
    monkeypatch.setattr(m, "_get_plex_database", lambda server: None)
    executed = []
    monkeypatch.setattr(m, "_execute_mode", lambda *a: executed.append(a))

    with pytest.raises(PlexUnreadable):
        m.run()

    assert (executed, passes) == ([], ["move"])


def _bloat(m, monkeypatch, in_use, paths):
    """Plex reads as ``in_use`` and flags ``paths`` as bloat."""
    monkeypatch.setattr(m, "_get_plex_server", lambda: object())
    monkeypatch.setattr(m, "_get_plex_database", lambda server: "plex.db")
    monkeypatch.setattr(m, "_query_in_use_images", lambda db_path: in_use)
    bloat = [{"path": str(p), "size": 1} for p in paths]
    monkeypatch.setattr(m, "_scan_bloat_images", lambda metadata_dir, used: bloat)


@pytest.mark.skipif(os.getuid() == 0, reason="root removes from a 0o555 folder")
@pytest.mark.parametrize("mode", ["move", "remove"])
def test_a_run_that_leaves_bloat_in_place_fails_after_the_report(
    tmp_path, monkeypatch, mode
):
    m, passes = _module(tmp_path, monkeypatch, mode)
    movies = tmp_path / "plex" / "Metadata" / "Movies"
    (movies / "a").mkdir(parents=True)
    (movies / "a" / "done").write_bytes(b"x")
    (movies / "b").mkdir()
    (movies / "b" / "stuck").write_bytes(b"x")
    _bloat(m, monkeypatch, {"live"}, [movies / "a" / "done", movies / "b" / "stuck"])
    (movies / "b").chmod(0o555)
    try:
        with pytest.raises(FilesLeft):
            m.run()
    finally:
        (movies / "b").chmod(0o755)

    assert (
        (movies / "a" / "done").exists(),
        (movies / "b" / "stuck").exists(),
        passes,
    ) == (False, True, [mode])


@pytest.mark.parametrize("mode", ["move", "remove"])
def test_bloat_plex_deleted_mid_run_is_not_left_in_place(tmp_path, monkeypatch, mode):
    m, _passes = _module(tmp_path, monkeypatch, mode)
    bundle = tmp_path / "plex" / "Metadata" / "Movies" / "a"
    bundle.mkdir(parents=True)
    (bundle / "done").write_bytes(b"x")
    _bloat(m, monkeypatch, {"live"}, [bundle / "done", bundle / "deleted_by_plex"])

    m.run()

    assert not (bundle / "done").exists()


def test_a_plex_with_no_artwork_and_no_bloat_runs_clean(tmp_path, monkeypatch):
    m, passes = _module(tmp_path, monkeypatch, "move")
    _bloat(m, monkeypatch, set(), [])

    m.run()

    assert passes == ["move"]


def test_an_unexpected_error_fails_the_run(tmp_path, monkeypatch):
    m, _passes = _module(tmp_path, monkeypatch, "clear")

    def clear(_restore_dir):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(m, "_execute_clear", clear)

    with pytest.raises(PermissionError):
        m.run()

    assert [e for e in m.logger.messages["error"] if "An error occurred" in e]


def test_a_restore_that_cannot_put_a_file_back_keeps_the_dir_and_fails(
    tmp_path, monkeypatch
):
    m, passes = _module(tmp_path, monkeypatch, "restore")
    plex = tmp_path / "plex"
    restore = plex / RESTORE_DIR_NAME
    for rel in ("Movies/a/back.jpg", "Shows/b/blocked.jpg"):
        (restore / rel).parent.mkdir(parents=True, exist_ok=True)
        (restore / rel).write_bytes(b"x")
    (plex / "Metadata" / "Shows").write_bytes(b"a file where a folder goes")

    with pytest.raises(FilesLeft):
        m.run()

    assert (
        (plex / "Metadata" / "Movies" / "a" / "back").exists(),
        (restore / "Shows" / "b" / "blocked.jpg").exists(),
        passes,
    ) == (True, True, ["restore"])


def test_a_restore_with_no_images_left_removes_the_dir(tmp_path, monkeypatch):
    m, _passes = _module(tmp_path, monkeypatch, "restore")
    restore = tmp_path / "plex" / RESTORE_DIR_NAME
    (restore / "Movies" / "a").mkdir(parents=True)

    m.run()

    assert not restore.exists()


@pytest.mark.skipif(os.getuid() == 0, reason="root removes from a 0o555 folder")
@pytest.mark.parametrize("mode", ["restore", "clear"])
def test_a_restore_dir_that_cannot_be_removed_fails_the_run(
    tmp_path, monkeypatch, mode
):
    m, passes = _module(tmp_path, monkeypatch, mode)
    restore = tmp_path / "plex" / RESTORE_DIR_NAME
    (restore / "Movies").mkdir(parents=True)
    (restore / "Movies" / "back.jpg").write_bytes(b"x")
    locked = restore / "locked"
    locked.mkdir()
    (locked / "notes.txt").write_bytes(b"x")
    locked.chmod(0o555)
    try:
        with pytest.raises(FilesLeft):
            m.run()
        assert ((locked / "notes.txt").exists(), passes) == (True, [mode])
    finally:
        locked.chmod(0o755)
