"""A webhook gives its title the logo, background and square art too, not only the poster."""

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.modules.asset_moves import AssetMoves
from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.poster_renamerr import _POSTER_CACHE_REBUILD_LOCK, PosterRenamerr
from backend.util.database import ChubDB
from backend.util.poster_jobs import _process_poster_rename_job
from tests.conftest import StubLogger
from tests.test_poster_renamerr import _poster_run_with_chained_assets

DUNE_LOGO, ARRIVAL_LOGO = "Dune (2021)_logo.png", "Arrival (2016)_logo.png"


@pytest.fixture
def hook(tmp_path, monkeypatch):
    """The job a webhook queues for Dune, over the real modules; Arrival is cached beside it."""
    m, _, posters, logos = _poster_run_with_chained_assets(tmp_path, monkeypatch)
    (tmp_path / "src" / "Arrival (2016) {tmdb-329865} - Logo.png").write_bytes(b"logo")

    def open_db(*_a, **_k):
        return ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"))

    with open_db() as db:
        arrival = {"title": "Arrival", "normalized_title": "arrival", "alternate_titles": "[]",
                   "year": 2016, "tmdb_id": 329865, "folder": "Arrival (2016)",
                   "status": "released", "has_content": 1}
        db.media.upsert(arrival, "movie", "radarr", "radarr1")
        titles = {row["title"]: dict(row) for row in (db.media.get_by_id(1), db.media.get_by_id(2))}
    assert list(titles) == ["Dune", "Arrival"]

    sent, notes = [], {}

    def manager(_cfg, _log, module_name):
        def send(output):
            sent.append(module_name)
            notes[module_name] = output

        return SimpleNamespace(send_notification=send)

    monkeypatch.setattr("backend.util.poster_jobs.ChubDB", open_db)
    for place in ("util.notification", "modules.poster_renamerr", "modules.asset_renamerr"):
        monkeypatch.setattr(f"backend.{place}.NotificationManager", manager)

    def run(title="Dune"):
        sent.clear()
        return _process_poster_rename_job({"media_items": [titles[title]]}, StubLogger(), 1)

    return SimpleNamespace(
        run=run, sent=sent, notes=notes, whole_run=m.run, posters=posters, logos=logos, db=open_db,
        cfg=m.full_config, src=tmp_path / "src",
    )


def test_a_webhook_places_the_posters_and_artwork_of_its_own_title_only(hook):
    result = hook.run()

    assert os.listdir(hook.posters) == ["Dune (2021).jpg"]
    assert os.listdir(hook.logos) == [DUNE_LOGO]
    assert (result["success"], result["message"]) == (True, "Successfully processed 1/1 items")
    assert hook.sent == ["poster_renamerr", "asset_renamerr"]
    with hook.db() as db:
        assert [r["target_id"] for r in db.media_asset_matches.get_all()] == [1]


def test_a_second_webhook_places_and_notifies_no_artwork_again(hook):
    hook.run()
    (hook.logos / DUNE_LOGO).write_bytes(b"as placed")

    hook.run()

    assert (hook.logos / DUNE_LOGO).read_bytes() == b"as placed"
    assert "asset_renamerr" not in hook.sent


def test_a_webhook_during_a_scheduled_run_keeps_its_logo_on_record(hook, monkeypatch):
    """File Action = move: the run read the rows, then the webhook took Dune's logo from the source folder."""
    hook.cfg.asset_renamerr.action_type = "move"
    load, fired = AssetMoves.load.__func__, []

    def webhook_after_load(cls, *args):
        loaded = load(cls, *args)
        monkeypatch.setattr(AssetMoves, "load", classmethod(load))
        fired.append(hook.run())
        return loaded

    monkeypatch.setattr(AssetMoves, "load", classmethod(webhook_after_load))
    with hook.db() as db:
        AssetRenamerr(logger=StubLogger()).match_and_apply_assets(db)

        row = db.media_asset_matches.get_one("media", 1, "logo")
    assert fired[0]["success"] is True
    assert (row["match_status"], row["applied_path"]) == ("applied", str(hook.logos / DUNE_LOGO))


def test_a_run_finds_its_logos_while_a_webhook_rebuilds_the_poster_cache(hook, monkeypatch):
    """The rebuild empties the cache and takes a moment to fill it again."""
    hook.run()
    (hook.logos / DUNE_LOGO).unlink()
    load, emptied, threads = AssetMoves.load.__func__, threading.Event(), []

    def rebuild():
        with _POSTER_CACHE_REBUILD_LOCK, hook.db() as db:
            rows = [dict(r) for r in db.poster.get_all()]
            db.poster.clear()
            emptied.set()
            time.sleep(0.2)
            db.poster.bulk_upsert(rows)

    def rebuild_after_load(cls, *args):
        loaded = load(cls, *args)
        threads.append(threading.Thread(target=rebuild))
        threads[0].start()
        rebuilding = emptied.wait(5)
        assert rebuilding
        return loaded

    monkeypatch.setattr(AssetMoves, "load", classmethod(rebuild_after_load))
    with hook.db() as db:
        AssetRenamerr(logger=StubLogger()).match_and_apply_assets(db)
    threads[0].join()

    assert sorted(os.listdir(hook.logos)) == [ARRIVAL_LOGO, DUNE_LOGO]


REBUILDS = {
    "webhook": lambda hook: hook.run(),
    "poster-run": lambda hook: PosterRenamerr(logger=StubLogger()).run(),
}


@pytest.mark.parametrize("rebuild", REBUILDS.values(), ids=REBUILDS)
def test_a_run_of_its_own_finds_its_logos_after_a_poster_rebuild(hook, rebuild):
    """Asset Renamerr on its own schedule: the rebuild comes between its scan and its match."""
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.cfg.asset_renamerr.source_dirs = [str(hook.src)]
    with hook.db() as db:
        module = AssetRenamerr(logger=StubLogger())
        module.scan_local_sources(db)

        rebuild(hook)

        module.match_and_apply_assets(db)
    assert sorted(os.listdir(hook.logos)) == [ARRIVAL_LOGO, DUNE_LOGO]


@pytest.mark.parametrize("rebuild", REBUILDS.values(), ids=REBUILDS)
def test_a_poster_rebuild_lists_the_artwork_of_a_music_folder(hook, rebuild):
    logo = hook.src.parent / "music" / "Queen" / "logo.png"
    logo.parent.mkdir(parents=True)
    logo.write_bytes(b"logo")
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.cfg.asset_renamerr.music_source_dirs = [str(logo.parent.parent)]

    rebuild(hook)

    with hook.db() as db:
        rows = [r["title"] for r in db.poster.get_all() if r["image_type"] == "logo"]
    assert rows == ["Queen"]


@pytest.mark.parametrize("rebuild", REBUILDS.values(), ids=REBUILDS)
def test_a_poster_rebuild_drops_the_artwork_of_a_file_that_is_gone(hook, rebuild):
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.cfg.asset_renamerr.source_dirs = [str(hook.src)]
    rebuild(hook)
    (hook.src / "Arrival (2016) {tmdb-329865} - Logo.png").unlink()

    rebuild(hook)

    with hook.db() as db:
        logos = [r["title"] for r in db.poster.get_all() if r["image_type"] == "logo"]
    assert logos == ["Dune"]


@pytest.mark.parametrize("rebuild", REBUILDS.values(), ids=REBUILDS)
def test_a_poster_rebuild_reads_no_artwork_for_an_asset_renamerr_disabled_since_it_began(hook, rebuild, monkeypatch):
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.cfg.asset_renamerr.source_dirs = [str(hook.src)]
    at_the_start = hook.cfg.model_copy(deep=True)
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: at_the_start)
    monkeypatch.setattr("backend.util.config.load_config", lambda: hook.cfg)
    hook.cfg.general.disabled_modules = ["asset_renamerr"]

    rebuild(hook)

    with hook.db() as db:
        assert {r["image_type"] for r in db.poster.get_all()} == {"poster"}


def test_a_cancelled_poster_rebuild_leaves_the_drive_to_the_next_sync(hook):
    """A sync that finds any row of a drive takes its posters as listed too."""
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.cfg.asset_renamerr.source_dirs = [str(hook.src)]
    module = PosterRenamerr(logger=StubLogger())
    module._cancel_event = threading.Event()
    module._cancel_event.set()

    module.run()

    with hook.db() as db:
        assert not db.poster.has_rows_under_prefix(str(hook.src))


@pytest.mark.parametrize(
    "run",
    [*REBUILDS.values(), lambda hook: AssetRenamerr(logger=StubLogger()).run()],
    ids=[*REBUILDS, "own-run"],
)
def test_no_lookup_sees_the_artwork_half_read(hook, monkeypatch, run):
    """Every lookup and every other rebuild waits for the lock."""
    module, scan, locked = "backend.modules.asset_renamerr", AssetRenamerr.scan_local_sources, []
    monkeypatch.setattr(f"{module}.ChubDB", hook.db)
    monkeypatch.setattr(f"{module}.Connector", lambda **_: MagicMock())
    monkeypatch.setattr(f"{module}.NotificationManager", MagicMock())
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.cfg.asset_renamerr.source_dirs = [str(hook.src)]

    def spy(self, *args):
        locked.append(_POSTER_CACHE_REBUILD_LOCK.locked())
        scan(self, *args)

    monkeypatch.setattr(AssetRenamerr, "scan_local_sources", spy)
    run(hook)

    assert locked == [True]
    assert not _POSTER_CACHE_REBUILD_LOCK.locked()


@pytest.mark.parametrize("rebuild", REBUILDS.values(), ids=REBUILDS)
def test_a_poster_rebuild_drops_the_artwork_of_a_folder_taken_out(hook, rebuild):
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.cfg.asset_renamerr.source_dirs = [str(hook.src)]
    with hook.db() as db:
        AssetRenamerr(logger=StubLogger()).scan_local_sources(db)
        hook.cfg.asset_renamerr.source_dirs = []

        rebuild(hook)

        assert {r["image_type"] for r in db.poster.get_all()} == {"poster"}


@pytest.mark.parametrize("rebuild", REBUILDS.values(), ids=REBUILDS)
def test_a_chained_asset_renamerr_uses_the_folders_of_the_poster_run(hook, rebuild):
    own = hook.src.parent / "own"
    own.mkdir()
    (own / "Dune (2021) {tmdb-438631} - Logo.png").write_bytes(b"own logo")
    hook.cfg.asset_renamerr.source_dirs = [str(own), str(hook.src)]

    rebuild(hook)

    with hook.db() as db:
        logos = [r["file"] for r in db.poster.get_all() if r["image_type"] == "logo"]
    assert sorted(map(os.path.dirname, logos)) == [str(hook.src)] * 2
    assert (hook.logos / DUNE_LOGO).read_bytes() == b"logo"


def test_a_title_without_a_poster_still_gets_its_artwork(hook):
    (hook.src / "Dune (2021) {tmdb-438631}.jpg").unlink()

    result = hook.run()

    assert (os.listdir(hook.posters), os.listdir(hook.logos)) == ([], [DUNE_LOGO])
    assert result["message"] == "Successfully processed 0/1 items"
    assert hook.sent == ["asset_renamerr"]


def test_asset_renamerr_stays_out_when_poster_renamerr_does_not_chain_it(hook, monkeypatch):
    """Its fanart.tv source needs no local file, so an empty logo folder alone proves nothing."""
    calls = []
    monkeypatch.setattr(
        AssetRenamerr, "match_and_apply_assets", lambda *_a, **_k: calls.append(1) or {}
    )
    hook.run()
    hook.cfg.poster_renamerr.run_asset_renamerr = False
    hook.run()

    assert (calls, os.listdir(hook.posters)) == ([1], ["Dune (2021).jpg"])


def test_an_artwork_dry_run_writes_and_notifies_nothing(hook):
    hook.cfg.asset_renamerr.dry_run = True

    result = hook.run()

    assert (os.listdir(hook.logos), hook.sent) == ([], ["poster_renamerr"])
    assert result["message"] == "Successfully processed 1/1 items"


@pytest.mark.skipif(os.getuid() == 0, reason="root writes to a 0o555 folder")
def test_artwork_that_cannot_be_written_is_named_and_the_poster_stays(hook):
    hook.logos.chmod(0o555)
    try:
        result = hook.run()
    finally:
        hook.logos.chmod(0o755)

    assert result["success"] is True
    assert "Artwork failed: " in result["message"]
    assert os.listdir(hook.posters) == ["Dune (2021).jpg"]
    assert hook.sent == ["poster_renamerr"]
