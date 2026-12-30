"""A poster_cleanarr run that cannot do its mode fails its job."""

import logging
import os
import shutil
import sqlite3
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.modules.asset_passes import AssetPasses
from backend.modules.poster_cleanarr import (
    KOMETA_OVERLAY_EXIF_TAG,
    KOMETA_OVERLAY_EXIF_VALUE,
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
from backend.util.database.run_state import RunState
from backend.util.notification_embeds import RED
from backend.util.notification_formatting import message_parts
from tests.conftest import StubLogger, discord_text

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
    m.working_dir = str(tmp_path)
    m.full_config = ChubConfig()
    m.config = SimpleNamespace(
        instances=[],
        use_existing_db=False,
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


def _run_job_once(tmp_path, payload, logger=None):
    """One worker pass over a queued module job; returns the job's row."""
    logger = logger or StubLogger()
    with ChubDB(logger, db_path=str(tmp_path / "chub.db")) as db:
        job_id = db.worker.enqueue_job("jobs", payload, job_type="module_run")["data"][
            "job_id"
        ]

        def process(job, log):
            db.worker.running = False  # the loop ends after this one attempt
            return jp.process_job(job, log, db)

        db.worker.running = True
        db.worker.process_pending_jobs("jobs", process)
        return db.worker.get_job_by_id("jobs", job_id)


def test_a_failed_cleanup_job_is_not_run_again(tmp_path, monkeypatch):
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    (plex / RESTORE_DIR_NAME).mkdir()
    _config_for(monkeypatch, plex)
    payload = {"module_name": "poster_cleanarr", "overrides": {"mode": "move"}}

    row = _run_job_once(tmp_path, payload)

    assert (row["status"], row["attempts"]) == ("error", 1)


def test_a_failed_cleanup_job_sends_one_failure_alert(tmp_path, monkeypatch, caplog):
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    (plex / RESTORE_DIR_NAME).mkdir()
    _config_for(monkeypatch, plex)
    payload = {"module_name": "poster_cleanarr", "overrides": {"mode": "move"}}
    logger = StubLogger()
    caplog.set_level(logging.ERROR)

    row = _run_job_once(tmp_path, payload, logger)

    alerts = [r.getMessage() for r in caplog.records] + logger.messages["error"]
    assert row["status"] == "error"
    assert [a[:32] for a in alerts] == ["Cannot run in 'move' mode while "]
    assert [m for m in logger.messages["warning"] if "failed permanently" in m]


def test_a_module_error_nobody_logged_still_alerts(tmp_path, monkeypatch):
    class Refused(Exception):
        retryable = False  # straight to the permanent failure

    def refuse(*args, **kwargs):
        raise Refused("boom")

    monkeypatch.setattr(jp, "_run_module_once", refuse)
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    _config_for(monkeypatch, plex)
    payload = {"module_name": "poster_cleanarr", "overrides": {"mode": "report"}}
    logger = StubLogger()

    row = _run_job_once(tmp_path, payload, logger)

    assert row["status"] == "error"
    assert [m[:32] for m in logger.messages["error"]] == [
        "[JOB:1] Module poster_cleanarr f",
        "Job 1 failed permanently after 1",
    ]


def _run_state_locked(monkeypatch):
    """Saving how a run ended fails, as it does on a locked database."""

    def locked(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(RunState, "record_run_finish", locked)


def test_a_failed_run_keeps_its_result_when_how_it_ended_cannot_be_saved(
    tmp_path, monkeypatch
):
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    (plex / RESTORE_DIR_NAME).mkdir()
    _config_for(monkeypatch, plex)
    _run_state_locked(monkeypatch)
    payload = {"module_name": "poster_cleanarr", "overrides": {"mode": "move"}}
    logger = StubLogger()

    row = _run_job_once(tmp_path, payload, logger)

    assert (row["status"], row["attempts"], row["error"]) == (
        "error",
        1,
        "Job failed: Module poster_cleanarr failed: the restore directory holds "
        "moved images: run Restore or Clear first — see the server log",
    )
    assert (
        "Could not save how the poster_cleanarr run ended: database is locked"
        in (logger.messages["error"])
    )


@pytest.mark.parametrize("cancelled", [False, True], ids=["ended-well", "cancelled"])
def test_a_run_is_not_run_again_when_how_it_ended_cannot_be_saved(
    tmp_path, monkeypatch, cancelled
):
    plex = tmp_path / "plex"
    (plex / "Metadata").mkdir(parents=True)
    _config_for(monkeypatch, plex)
    _run_state_locked(monkeypatch)
    if cancelled:
        stop = threading.Event()
        stop.set()
        monkeypatch.setattr(jp, "register_cancel_event", lambda job_id: stop)
    payload = {"module_name": "poster_cleanarr", "overrides": {"mode": "clear"}}
    logger = StubLogger()

    row = _run_job_once(tmp_path, payload, logger)

    assert (row["status"], row["attempts"], row["error"]) == ("success", 1, None)
    assert (
        "Could not save how the poster_cleanarr run ended: database is locked"
        in (logger.messages["error"])
    )


def test_a_move_then_restore_puts_every_file_back(tmp_path, monkeypatch):
    """Move skips hidden folders, whose images Restore never puts back: none is lost."""
    m, _passes = _module(tmp_path, monkeypatch, "move")
    uploads = tmp_path / "plex" / "Metadata" / "Movies" / "a" / "x.bundle" / "Uploads"
    (uploads / ".saved").mkdir(parents=True)
    (uploads / ".saved" / "p").write_bytes(b"h")
    (uploads / "posters").mkdir()
    (uploads / "posters" / "q").write_bytes(b"b")
    monkeypatch.setattr(m, "_plex_db_path", lambda: "plex.db")
    monkeypatch.setattr(m, "_query_in_use_images", lambda db_path: {"x"})

    m.run()
    assert (uploads / ".saved" / "p").read_bytes() == b"h"
    assert not (uploads / "posters" / "q").exists()

    m.mode = "restore"
    m.run()
    assert (uploads / ".saved" / "p").read_bytes() == b"h"
    assert (uploads / "posters" / "q").read_bytes() == b"b"
    assert not (tmp_path / "plex" / RESTORE_DIR_NAME).exists()


@pytest.mark.parametrize(
    "held", [False, True], ids=["only-hidden", "with-a-held-image"]
)
def test_a_restore_keeps_what_an_earlier_move_left_in_a_hidden_folder(
    tmp_path, monkeypatch, held
):
    """Restore puts back nothing from a hidden folder: it keeps the folder and fails."""
    m, _passes = _module(tmp_path, monkeypatch, "restore")
    bundle = os.path.join("Movies", "a", "x.bundle", "Uploads")
    kept = tmp_path / "plex" / RESTORE_DIR_NAME / bundle / ".saved" / "p.jpg"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"h")
    if held:
        (kept.parent.parent / "posters").mkdir()
        (kept.parent.parent / "posters" / "q.jpg").write_bytes(b"b")

    with pytest.raises(FilesLeft):
        m.run()

    assert kept.read_bytes() == b"h"
    metadata = tmp_path / "plex" / "Metadata" / bundle
    assert not (metadata / ".saved").exists()
    assert (metadata / "posters" / "q").exists() == held
    assert m.logger.messages["error"] == [
        f"'{RESTORE_DIR_NAME}' holds 1 image(s) in hidden folders, which Restore does "
        f"not put back, such as {kept}. Keeping the directory: move out any you want, "
        "then run Clear."
    ]


def _held(tmp_path, *names):
    """Images an earlier Move left in the restore directory, one bundle's posters."""
    posters = tmp_path / "plex" / RESTORE_DIR_NAME / "Movies" / "a" / "x.bundle"
    posters = posters / "Uploads" / "posters"
    posters.mkdir(parents=True)
    for name in names:
        (posters / f"{name}.jpg").write_bytes(name.encode())
    return posters


def test_a_restore_that_cannot_list_its_folder_keeps_it(tmp_path, monkeypatch):
    """A listing that fails once is not an empty restore folder: nothing is deleted."""
    m, _passes = _module(tmp_path, monkeypatch, "restore")
    posters = _held(tmp_path, "q")
    restore = tmp_path / "plex" / RESTORE_DIR_NAME
    real_scandir = os.scandir
    failed = []

    def scandir_failing_once(path="."):
        if isinstance(path, str) and path == str(restore) and not failed:
            failed.append(path)
            raise PermissionError(13, "Permission denied", path)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir_failing_once)

    with pytest.raises(FilesLeft):
        m.run()

    assert (posters / "q.jpg").read_bytes() == b"q"
    assert m.logger.messages["error"] == [
        f"Could not list 1 folder(s) in '{RESTORE_DIR_NAME}', such as {restore} "
        "(Permission denied). Keeping the directory: run Restore again once it can "
        "be read."
    ]


def test_a_cancelled_restore_stops_and_keeps_the_rest_held(tmp_path, monkeypatch):
    m, _passes = _module(tmp_path, monkeypatch, "restore")
    posters = _held(tmp_path, "p", "q")
    m._cancel_event = threading.Event()
    restore_file = PosterCleanarr._restore_file

    def cancel_after_one(self, *args):
        restore_file(self, *args)
        self._cancel_event.set()

    monkeypatch.setattr(PosterCleanarr, "_restore_file", cancel_after_one)

    m.run()

    back = tmp_path / "plex" / "Metadata" / "Movies" / "a" / "x.bundle" / "Uploads"
    assert len(os.listdir(back / "posters")) == 1
    assert len(os.listdir(posters)) == 1
    assert m.logger.messages["error"] == []


class _LockedDB:
    """The media cache the asset passes open, locked by another writer."""

    def __init__(self, *_a, **_k):
        pass

    def __enter__(self):
        raise sqlite3.OperationalError("database is locked")

    def __exit__(self, *_a):
        return False


def test_a_run_that_crashes_after_moving_fails_once_and_names_why(
    tmp_path, monkeypatch
):
    plex = tmp_path / "plex"
    bundle = plex / "Metadata" / "Movies" / "a"
    bundle.mkdir(parents=True)
    (bundle / "bloat").write_bytes(b"x")
    _config_for(monkeypatch, plex)
    monkeypatch.setattr(PosterCleanarr, "_plex_db_path", lambda self: "p.db")
    monkeypatch.setattr(PosterCleanarr, "_query_in_use_images", lambda self, d: {"x"})
    monkeypatch.setattr("backend.modules.asset_passes.ChubDB", _LockedDB)
    payload = {
        "module_name": "poster_cleanarr",
        "overrides": {"mode": "move", "orphan_assets_enabled": True},
    }

    row = _run_job_once(tmp_path, payload)

    assert (row["status"], row["attempts"], row["error"]) == (
        "error",
        1,
        "Job failed: Module poster_cleanarr failed: database busy or unavailable "
        "— see the server log",
    )
    moved = plex / RESTORE_DIR_NAME / "Movies" / "a" / "bloat.jpg"
    assert moved.read_bytes() == b"x"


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


def test_a_run_that_cannot_reach_plex_fails_after_the_asset_passes(
    tmp_path, monkeypatch
):
    m, passes = _module(tmp_path, monkeypatch, "remove")
    monkeypatch.setattr(m, "_get_plex_server", lambda: None)
    fetched = []
    monkeypatch.setattr(m, "_download_db", lambda *a: fetched.append(a))

    with pytest.raises(PlexUnreadable):
        m.run()

    assert (fetched, passes, m.logger.messages["error"]) == ([], ["remove"], [])


def test_a_run_whose_plex_database_cannot_be_read_fails_after_the_asset_passes(
    tmp_path, monkeypatch
):
    m, passes = _module(tmp_path, monkeypatch, "move")
    monkeypatch.setattr(m, "_get_plex_server", lambda: SimpleNamespace(activities=[]))
    monkeypatch.setattr(m, "_download_db", lambda *a: None)
    executed = []
    monkeypatch.setattr(m, "_execute_mode", lambda *a: executed.append(a))

    with pytest.raises(PlexUnreadable):
        m.run()

    assert (executed, passes) == ([], ["move"])


def _bloat(m, monkeypatch, in_use, paths):
    """Plex reads as ``in_use`` and flags ``paths`` as bloat."""
    monkeypatch.setattr(m, "_plex_db_path", lambda: "plex.db")
    monkeypatch.setattr(m, "_query_in_use_images", lambda db_path: in_use)
    bloat = [{"path": str(p), "size": 1} for p in paths]
    monkeypatch.setattr(m, "_scan_bloat_images", lambda metadata_dir, used: (bloat, 0))


@pytest.mark.skipif(os.getuid() == 0, reason="root ignores folder permissions")
@pytest.mark.parametrize(
    "folder_mode", [0o555, 0o644], ids=["read-only", "unsearchable"]
)
@pytest.mark.parametrize("mode", ["move", "remove"])
def test_a_run_that_leaves_bloat_in_place_fails_after_the_report(
    tmp_path, monkeypatch, mode, folder_mode
):
    m, passes = _module(tmp_path, monkeypatch, mode)
    movies = tmp_path / "plex" / "Metadata" / "Movies"
    (movies / "a").mkdir(parents=True)
    (movies / "a" / "done").write_bytes(b"x")
    (movies / "b").mkdir()
    stuck = [movies / "b" / "stuck", movies / "b" / "stuck_too"]
    for path in stuck:
        path.write_bytes(b"x")
    _bloat(m, monkeypatch, {"live"}, [movies / "a" / "done", *stuck])
    (movies / "b").chmod(folder_mode)
    try:
        with pytest.raises(FilesLeft):
            m.run()
    finally:
        (movies / "b").chmod(0o755)

    assert (
        (movies / "a" / "done").exists(),
        [path.read_bytes() for path in stuck],
        passes,
        m.logger.messages["error"],
    ) == (
        False,
        [b"x", b"x"],
        [mode],
        [f"Could not {mode} 2 bloat image(s); per-file detail at debug level."],
    )


@pytest.mark.parametrize("mode", ["move", "remove"])
def test_bloat_plex_deleted_mid_run_is_not_left_in_place(tmp_path, monkeypatch, mode):
    m, _passes = _module(tmp_path, monkeypatch, mode)
    bundle = tmp_path / "plex" / "Metadata" / "Movies" / "a"
    bundle.mkdir(parents=True)
    (bundle / "done").write_bytes(b"x")
    _bloat(m, monkeypatch, {"live"}, [bundle / "done", bundle / "deleted_by_plex"])

    m.run()

    assert not (bundle / "done").exists()


def test_a_move_whose_destination_went_missing_leaves_the_file_and_fails(
    tmp_path, monkeypatch
):
    m, _passes = _module(tmp_path, monkeypatch, "move")
    bundle = tmp_path / "plex" / "Metadata" / "Movies" / "a"
    bundle.mkdir(parents=True)
    (bundle / "bloat").write_bytes(b"x")
    _bloat(m, monkeypatch, {"live"}, [bundle / "bloat"])

    def move(src, dest):
        raise FileNotFoundError(2, "No such file or directory", dest)

    monkeypatch.setattr("backend.modules.poster_cleanarr.shutil.move", move)

    with pytest.raises(FilesLeft):
        m.run()

    assert (bundle / "bloat").read_bytes() == b"x"


def test_a_plex_with_no_artwork_and_no_bloat_runs_clean(tmp_path, monkeypatch):
    m, passes = _module(tmp_path, monkeypatch, "move")
    _bloat(m, monkeypatch, set(), [])

    m.run()

    assert passes == ["move"]


def test_a_failed_in_use_read_fails_the_run_whatever_is_selected(tmp_path, monkeypatch):
    m, passes = _module(tmp_path, monkeypatch, "move")
    bundle = tmp_path / "plex" / "Metadata" / "Movies" / "a"
    bundle.mkdir(parents=True)
    (bundle / "live_thumb").write_bytes(b"x")
    _bloat(m, monkeypatch, set(), [bundle / "live_thumb"])
    m.config.target_paths = [str(bundle / "gone_since_the_page_scan")]

    with pytest.raises(PlexUnreadable):
        m.run()

    assert ((bundle / "live_thumb").read_bytes(), passes) == (b"x", ["move"])


def test_an_unexpected_error_fails_the_run(tmp_path, monkeypatch):
    m, _passes = _module(tmp_path, monkeypatch, "clear")

    def clear(_restore_dir):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(m, "_execute_clear", clear)

    with pytest.raises(CleanupFailed) as raised:
        m.run()

    assert (type(raised.value), type(raised.value.__cause__)) == (
        CleanupFailed,
        PermissionError,
    )
    assert [e for e in m.logger.messages["error"] if "An error occurred" in e]


@pytest.mark.parametrize("hidden", [False, True], ids=["alone", "and-a-hidden-image"])
def test_a_restore_that_cannot_put_a_file_back_keeps_the_dir_and_fails(
    tmp_path, monkeypatch, hidden
):
    m, passes = _module(tmp_path, monkeypatch, "restore")
    plex = tmp_path / "plex"
    restore = plex / RESTORE_DIR_NAME
    for rel in ("Movies/a/back.jpg", "Shows/b/blocked.jpg", "Shows/c/blocked.jpg"):
        (restore / rel).parent.mkdir(parents=True, exist_ok=True)
        (restore / rel).write_bytes(b"x")
    (plex / "Metadata" / "Shows").write_bytes(b"a file where a folder goes")
    saved = restore / "Movies" / "a" / ".saved" / "h.jpg"
    if hidden:
        saved.parent.mkdir()
        saved.write_bytes(b"h")

    with pytest.raises(FilesLeft):
        m.run()

    assert (
        (plex / "Metadata" / "Movies" / "a" / "back").exists(),
        (restore / "Shows" / "b" / "blocked.jpg").exists(),
        (restore / "Shows" / "c" / "blocked.jpg").exists(),
        passes,
        m.logger.messages["error"],
    ) == (
        True,
        True,
        True,
        ["restore"],
        [
            "2 file(s) failed to restore; per-file detail at debug level. "
            "Keeping 'Poster Cleanarr Restore' directory for retry."
        ]
        + (
            [
                f"'{RESTORE_DIR_NAME}' holds 1 image(s) in hidden folders, which "
                f"Restore does not put back, such as {saved}. Keeping the directory: "
                "move out any you want, then run Clear."
            ]
            if hidden
            else []
        ),
    )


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


@pytest.mark.skipif(os.getuid() == 0, reason="root removes from a 0o555 folder")
def test_a_clear_stopped_by_a_locked_folder_claims_nothing_cleared(
    tmp_path, monkeypatch
):
    m, _passes = _module(tmp_path, monkeypatch, "clear")
    locked = tmp_path / "plex" / RESTORE_DIR_NAME / "Movies" / "locked"
    locked.mkdir(parents=True)
    (locked / "p.jpg").write_bytes(b"x")
    sent = []
    monkeypatch.setattr(
        "backend.modules.poster_cleanarr.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )
    locked.chmod(0o555)
    try:
        with pytest.raises(FilesLeft):
            m.run()
    finally:
        locked.chmod(0o755)

    cleared = [i for i in m.logger.messages["info"] if i.startswith("Cleared")]
    assert ((locked / "p.jpg").read_bytes(), sent, cleared) == (b"x", [], [])


def test_a_run_returns_the_counts_it_reports(tmp_path, monkeypatch):
    """Overlays only: the tagged file goes, the untagged one is counted as skipped."""
    m, _ = _module(tmp_path, monkeypatch, "remove")
    m.config.overlays_only = True
    movies = tmp_path / "plex" / "Metadata" / "Movies"
    movies.mkdir()
    for name, tagged in (("overlay", True), ("upload", False)):
        img = Image.new("RGB", (4, 4))
        exif = img.getexif()
        if tagged:
            exif[KOMETA_OVERLAY_EXIF_TAG] = KOMETA_OVERLAY_EXIF_VALUE
        img.save(movies / name, format="JPEG", exif=exif.tobytes())
    _bloat(m, monkeypatch, {"live"}, [movies / "overlay", movies / "upload"])

    output = m.run()

    assert (output["mode"], output["bloat"]["count"]) == ("remove", 1)
    assert output["bloat"]["ignored_non_overlay"] == 1
    assert not (movies / "overlay").exists()
    assert (movies / "upload").exists()


def test_a_run_says_which_asked_for_check_it_skipped(tmp_path, monkeypatch):
    """Both checks are on but the asset dirs are empty, so neither can run."""
    m, _ = _module(tmp_path, monkeypatch, "remove")
    _bloat(m, monkeypatch, set(), [])
    log = StubLogger()
    monkeypatch.setattr(
        m,
        "_run_asset_passes",
        lambda: (
            AssetPasses._orphan_pass_skip("remove", [], log),
            AssetPasses(log)._run_stale_pass(None, ["sonarr"], [], "remove", log),
        ),
    )

    output = m.run()

    assert (output["orphan"]["skipped"], output["stale"]["skipped"]) == (True, True)
    assert output["bloat"]["count"] == 0
    [table] = [i for i in m.logger.messages["info"] if "Space Recovered" in i]
    assert "Orphan Assets (Skipped)" in table
    assert "Stale Duplicates (Skipped)" in table


def test_a_run_reports_each_check_that_ran_by_its_mode(tmp_path, monkeypatch):
    m, _ = _module(tmp_path, monkeypatch, "remove")
    _bloat(m, monkeypatch, set(), [])
    monkeypatch.setattr(
        m,
        "_run_asset_passes",
        lambda: (
            {"count": 2, "total_size": 2048, "mode": "remove"},
            {"count": 0, "total_size": 0, "mode": "report"},
        ),
    )

    m.run()

    [table] = [i for i in m.logger.messages["info"] if "Space Recovered" in i]
    assert "Orphan Assets (Removed)" in table
    assert "Stale Duplicates (Reported)" in table
    assert "Skipped" not in table


def test_a_run_with_the_checks_off_skipped_none(tmp_path, monkeypatch):
    m, _ = _module(tmp_path, monkeypatch, "remove")
    _bloat(m, monkeypatch, set(), [])

    output = m.run()

    assert (output["orphan"]["skipped"], output["stale"]["skipped"]) == (False, False)
    [table] = [i for i in m.logger.messages["info"] if "Space Recovered" in i]
    assert ("Orphan Assets" in table, "Stale Duplicates" in table) == (False, False)


def test_a_run_warns_of_folders_it_could_not_list_and_still_succeeds(
    tmp_path, monkeypatch
):
    from tests.test_plex_metadata import _skipped, _touch, _unlistable

    m, _ = _module(tmp_path, monkeypatch, "report")
    movies = tmp_path / "plex" / "Metadata" / "Movies"
    _touch(movies / "a" / "x.bundle" / "Uploads" / "posters" / "old")
    _touch(movies / "b" / "y.bundle" / "Uploads" / "posters" / "unseen")
    _unlistable(monkeypatch, movies / "b")
    monkeypatch.setattr(m, "_plex_db_path", lambda: "plex.db")
    monkeypatch.setattr(m, "_query_in_use_images", lambda db_path: {"live"})

    output = m.run()

    rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for message in m.logger.messages["info"]
        for line in message.splitlines()
        if "Skipped" in line
    ]
    assert (output["bloat"]["count"], output["bloat"]["unlisted"]) == (1, 1)
    assert m.logger.messages["warning"] == [_skipped(movies / "b")]
    assert rows == [["Skipped (unlisted folders)", "1", "—"]]


def _notified(m, monkeypatch):
    """Runs ``m``; its notification's lines, the run time left out."""
    sent = []
    monkeypatch.setattr(
        "backend.modules.poster_cleanarr.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )
    m.run()
    return [
        line
        for output in sent
        for line in discord_text("poster_cleanarr", output)[""].splitlines()
        if not line.startswith("Finished in")
    ]


def test_a_run_that_could_not_list_folders_notifies_even_with_nothing_found(
    tmp_path, monkeypatch
):
    from tests.test_plex_metadata import _touch, _unlistable

    m, _ = _module(tmp_path, monkeypatch, "report")
    movies = tmp_path / "plex" / "Metadata" / "Movies"
    _touch(movies / "b" / "y.bundle" / "Uploads" / "posters" / "unseen")
    _unlistable(monkeypatch, movies / "b")
    monkeypatch.setattr(m, "_plex_db_path", lambda: "plex.db")
    monkeypatch.setattr(m, "_query_in_use_images", lambda db_path: {"live"})

    told = _notified(m, monkeypatch)
    assert told == ["1 folder could not be read: see the server log"]


def test_a_run_that_could_not_move_every_file_says_so_in_red(tmp_path, monkeypatch):
    m, _ = _module(tmp_path, monkeypatch, "move")
    folder = tmp_path / "plex" / "Metadata" / "Movies" / "a"
    folder.mkdir(parents=True)
    for name in ("done", "stuck"):
        (folder / name).write_bytes(b"x")
    _bloat(m, monkeypatch, {"live"}, [folder / "done", folder / "stuck"])
    move, sent = shutil.move, []

    def refuse_stuck(src, dest):
        if src.endswith("stuck"):
            raise PermissionError(13, "Permission denied", src)
        return move(src, dest)

    monkeypatch.setattr("backend.modules.poster_cleanarr.shutil.move", refuse_stuck)
    monkeypatch.setattr(
        "backend.modules.poster_cleanarr.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )

    with pytest.raises(FilesLeft):
        m.run()

    [part] = message_parts("poster_cleanarr", sent[0])
    assert part["description"].splitlines()[:-1] == [
        "Bloat images: 1 file moved (1.0 B)",
        "Some files could not be moved, restored or removed: see the server log",
    ]
    assert part["color"] == RED


def test_a_run_notifies_the_orphan_and_stale_files_it_found(tmp_path, monkeypatch):
    m, _ = _module(tmp_path, monkeypatch, "report")
    _bloat(m, monkeypatch, {"live"}, [])
    orphan = {"count": 2, "total_size": 2048, "mode": "report"}
    stale = {"count": 1, "total_size": 1, "mode": "report"}
    monkeypatch.setattr(m, "_run_asset_passes", lambda: (orphan, stale))

    told = _notified(m, monkeypatch)
    assert told == [
        "Orphan assets: 2 files found (2.0 KB)",
        "Stale duplicates: 1 file found (1.0 B)",
    ]
