"""A webhook gives its title the logo, background and square art too, not only the poster."""

import os
from types import SimpleNamespace

import pytest

from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.poster_renamerr import _POSTER_CACHE_REBUILD_LOCK
from backend.util.config import InstanceDetail, PlexScope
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
        dune = dict(db.media.get_by_id(1))
    assert dune["title"] == "Dune"

    sent = []
    monkeypatch.setattr("backend.util.poster_jobs.ChubDB", open_db)
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager",
        lambda cfg, log, module_name: SimpleNamespace(
            send_notification=lambda out: sent.append(module_name)
        ),
    )

    def run():
        sent.clear()
        return _process_poster_rename_job({"media_items": [dune]}, StubLogger(), 1)

    return SimpleNamespace(
        run=run, sent=sent, posters=posters, logos=logos, db=open_db,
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


@pytest.mark.parametrize("cached, walks", [(True, 0), (False, 1)], ids=["cached", "empty-cache"])
def test_artwork_for_plex_walks_the_library_only_when_none_is_cached(
    hook, monkeypatch, cached, walks
):
    """Plex stubbed at its client. The lock keeps another webhook from emptying the poster cache."""
    walked, uploads = [], []

    class FakePlex:
        def __init__(self, *_a, **_k):
            pass

        def is_connected(self):
            return True

        def section_type(self, _library):
            return "movie"

        def find_live(self, libraries, _row):
            return [{"library_name": lib, "plex_id": "501"} for lib in libraries], []

        def upload_logo(self, library_name, _title, **_kw):
            uploads.append((library_name, _POSTER_CACHE_REBUILD_LOCK.locked()))
            return True

    hook.cfg.instances.plex["plex1"] = InstanceDetail(url="http://plex:32400", api="x")
    hook.cfg.asset_renamerr.apply_method = "plex"
    hook.cfg.asset_renamerr.plex_scope = [
        PlexScope(instance="plex1", library_names=["Movies"], add_posters=True)
    ]
    monkeypatch.setattr("backend.modules.asset_direct_apply.PlexClient", FakePlex)
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale",
        lambda *_a, **_k: walked.append(1),
    )
    if cached:
        with hook.db() as db:
            db.plex.upsert(
                {"instance_name": "plex1", "plex_id": "501", "library_name": "Movies",
                 "asset_type": "movie", "title": "Dune", "normalized_title": "dune", "year": 2021,
                 "season_number": None, "labels": [], "guids": {"tmdb": "438631"}}
            )

    result = hook.run()

    assert (len(walked), uploads) == (walks, [("Movies", True)])
    assert result["message"] == "Successfully processed 1/1 items"
