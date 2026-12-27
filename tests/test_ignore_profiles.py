"""Unmatched Assets leaves out what is in an ignored quality profile, as the last sync read it."""

import contextlib
from types import SimpleNamespace

import pytest

import backend.util.poster_jobs as pj
from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util.arr import LidarrClient, RadarrClient, SonarrClient
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector
from backend.util.database import ChubDB
from tests.conftest import StubLogger
from tests.test_arr_library_read import library_client

ON_DISK = {"monitored": True, "statistics": {"trackFileCount": 9, "episodeFileCount": 9}}
PROFILES = [{"id": 1, "name": "Main"}, {"id": 2, "name": "Kids"}]


def _item(i, title, profile, **more):
    return {"id": i, "title": title, "path": f"/m/{title}", "tags": [], "qualityProfileId": profile, **more}


def _movie(i, title, profile):
    return _item(i, title, profile, tmdbId=i, year=2020, status="released", hasFile=True, monitored=True)


def _show(i, title, profile):
    seasons = [{"seasonNumber": 1, **ON_DISK}]
    return _item(i, title, profile, tvdbId=i, year=2020, status="ended", seasons=seasons, **ON_DISK)


def _artist(i, title, profile):
    return _item(i, title, profile, artistName=title, foreignArtistId=f"a{i}", **ON_DISK)


ALBUMS = [{"id": 9, "title": "Debut", "foreignAlbumId": "x9", **ON_DISK}]


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"), quiet=True) as database:
        yield database


def _config(monkeypatch, kind):
    config = ChubConfig()
    getattr(config.instances, kind)["Main"] = InstanceDetail(url="http://arr.test", api="k")
    config.poster_renamerr.instances = ["Main"]
    config.unmatched_assets.instances = ["Main"]
    for module in ("base_module", "connector", "config"):
        monkeypatch.setattr(f"backend.util.{module}.load_config", lambda *_a: config)
    return config


@pytest.mark.parametrize(
    "cls, kind, resource, item, groups",
    [
        (RadarrClient, "radarr", "movie", _movie, ("movies",)),
        (SonarrClient, "sonarr", "series", _show, ("series",)),
        (LidarrClient, "lidarr", "artist", _artist, ("artists", "albums")),
    ],
    ids=["radarr", "sonarr", "lidarr"],
)
def test_an_ignored_profile_hides_its_items_after_a_sync(
    monkeypatch, db, cls, kind, resource, item, groups
):
    config = _config(monkeypatch, kind)
    answers = {
        resource: (200, [item(1, "Kept", 1), item(2, "Hidden", 2)]),
        "tag": (200, []),
        "album": (200, ALBUMS),
        "qualityprofile": (200, PROFILES),
    }

    def sync():
        client = library_client(monkeypatch, cls, answers)
        client.instance_type = kind.capitalize()
        connector = Connector(db=db, logger=StubLogger(), instance_map={"arrs": ["Main"], "plex": {}})
        monkeypatch.setattr(
            connector.connection_manager, "get_arr_client", lambda _i: contextlib.nullcontext(client)
        )
        [result] = connector.update_arr_database()
        assert result.success, result.error_message

    def listed():
        unmatched = UnmatchedAssets(logger=StubLogger()).get_stats(db)["unmatched"]
        return {group: {r.get("parent_title") or r["title"] for r in unmatched[group]} for group in groups}

    everything = {group: {"Kept", "Hidden"} for group in groups}
    without_kids = {group: {"Kept"} for group in groups}

    sync()
    assert listed() == everything
    config.unmatched_assets.ignore_profiles = ["Kids"]
    assert listed() == without_kids

    # A sync that can't read the profiles keeps the ones it knew
    answers["qualityprofile"] = (500, {"message": "database is locked"})
    sync()
    assert listed() == without_kids

    # An item moved to another profile follows it
    answers["qualityprofile"] = (200, PROFILES)
    answers[resource] = (200, [item(1, "Kept", 1), item(2, "Hidden", 1)])
    sync()
    assert listed() == everything


@pytest.mark.parametrize(
    "cls, kind, resource, item, group",
    [
        (RadarrClient, "radarr", "movie", _movie, "movies"),
        (SonarrClient, "sonarr", "series", _show, "series"),
    ],
    ids=["radarr", "sonarr"],
)
def test_an_item_a_webhook_adds_is_hidden_before_the_next_sync(
    monkeypatch, db, cls, kind, resource, item, group
):
    config = _config(monkeypatch, kind)
    config.unmatched_assets.ignore_profiles = ["Kids"]
    answers = {
        f"{resource}/2": (200, item(2, "Hidden", 2)),
        "tag": (200, []),
        "qualityprofile": (200, PROFILES),
    }
    client = library_client(monkeypatch, cls, answers)
    client.is_connected = lambda: True
    info = {"type": kind, "name": "Main", "url": "http://arr.test", "api": "k"}
    processor = SimpleNamespace(
        config=config,
        _validate_webhook=lambda *_a: {"success": True, "instance_info": info, "media_id": 2},
        wait_for_plex_availability=lambda *_a, **_k: True,
    )
    monkeypatch.setattr("backend.util.webhook_processor.WebhookProcessor", lambda _logger: processor)
    monkeypatch.setattr("backend.util.arr.create_arr_client", lambda *_a: client)
    monkeypatch.setattr("backend.modules.poster_renamerr.PosterRenamerr", lambda **_k: SimpleNamespace(config=config.poster_renamerr))
    monkeypatch.setattr(pj, "_adhoc_rename_and_post", lambda *_a, **_k: {"success": True})

    result = pj._process_webhook_job({"webhook_data": {"eventType": "Download"}}, StubLogger(), 1, db)

    assert result["success"] is True, result
    assert {r["title"] for r in db.media.get_all()} == {"Hidden"}
    assert UnmatchedAssets(logger=StubLogger()).get_stats(db)["unmatched"][group] == []
