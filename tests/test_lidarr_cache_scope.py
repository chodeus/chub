"""Lidarr joins the media cache only for a module that reads its music."""

import json

import pytest

import backend.api.instances as instances_api
import backend.util.job_processor as jp
from backend.util.config import (
    ChubConfig,
    InstanceDetail,
    LabelarrMapping,
    NestarrMapping,
    NestarrPlexInstance,
    UpgradinatorrInstance,
)
from backend.util.connector import build_sync_instance_map
from backend.util.database import ChubDB
from backend.util.lidarr_cache_scope import uncached_lidarr
from tests.conftest import StubLogger


def _map_in_nestarr(config, name):
    config.nestarr.library_mappings.append(
        NestarrMapping(
            arr_instance=name,
            plex_instances=[NestarrPlexInstance(instance="Plex", library_names=["Music"])],
        )
    )


READERS = {
    "poster_renamerr": lambda cfg: cfg.poster_renamerr.instances.append("Music"),
    "asset_renamerr": lambda cfg: cfg.asset_renamerr.instances.append("Music"),
    "poster_cleanarr": lambda cfg: cfg.poster_cleanarr.orphan_instances.append("Music"),
    "labelarr": lambda cfg: cfg.labelarr.mappings.append(
        LabelarrMapping(app_instance="Music")
    ),
    "nestarr": lambda cfg: _map_in_nestarr(cfg, "Music"),
}
LISTS = ("poster_renamerr", "asset_renamerr", "poster_cleanarr")
MAPPINGS = ("labelarr", "nestarr")
NOT_READ = (
    "No module reads its music from the media cache, which Media > Search and Media > Statistics "
    "show, so CHUB does not sync it. To sync it, select it under Instances in Poster Renamerr or "
    "Asset Renamerr, under Library Instances in Poster Cleanarr, or in an enabled Labelarr mapping or a Nestarr "
    "mapping."
)


@pytest.fixture
def db(tmp_path):
    """A ChubDB backed by a real (temporary) sqlite file."""
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


@pytest.fixture
def config(monkeypatch):
    """The config every load returns: a Lidarr, 'Music', that no module reads, and a Radarr switched off."""
    cfg = ChubConfig()
    # Off, so a sync through the real Connector dials nothing.
    cfg.instances.radarr["Films"] = InstanceDetail(
        url="http://radarr.test", api="key", enabled=False
    )
    cfg.instances.lidarr["Music"] = InstanceDetail(url="http://lidarr.test", api="key")
    for module in ("backend.util.config", "backend.util.connector", "backend.api.instances"):
        monkeypatch.setattr(f"{module}.load_config", lambda *a, **k: cfg)
    return cfg


@pytest.fixture
def default_db(db, monkeypatch):
    """The cache refresh job opens ``db`` in place of the default database file."""

    class _Open:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(jp, "ChubDB", _Open)
    return db


@pytest.fixture
def sync_maps(monkeypatch):
    """Each instance_map a job hands the Connector, whose sync is stubbed: nothing is dialled."""
    maps = []

    class _Conn:
        def __init__(self, **kwargs):
            maps.append(kwargs["instance_map"])

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def sync_all_databases(self):
            return {"arr": [], "plex": [], "collections": [], "mappings": {}}

    monkeypatch.setattr("backend.util.connector.Connector", _Conn)
    return maps


def _body(response):
    return response.status_code, json.loads(response.body)


def test_a_lidarr_that_only_live_modules_name_is_left_out(config):
    """Renameinatorr and Upgradinatorr talk to Lidarr itself: they read no cached music."""
    config.renameinatorr.instances.append("Music")
    config.upgradinatorr.instances_list.append(UpgradinatorrInstance(instance="Music"))

    assert uncached_lidarr(config) == {"Music": NOT_READ}


@pytest.mark.parametrize("reader", READERS)
def test_a_lidarr_that_a_cache_reading_module_names_is_cached(config, reader):
    READERS[reader](config)

    assert uncached_lidarr(config) == {}


def test_a_module_may_name_the_lidarr_in_another_case(config):
    """resolve_instance_names matches a listed name without its case, so the scope does too."""
    config.poster_renamerr.instances.append("music")

    assert uncached_lidarr(config) == {}


def test_unmatched_assets_alone_keeps_no_lidarr_cached(config):
    """It counts the music that Poster Renamerr matches, so it reads no other Lidarr's rows."""
    config.unmatched_assets.instances.append("Music")

    assert uncached_lidarr(config) == {"Music": NOT_READ}


def test_a_lidarr_that_shares_its_name_with_a_radarr_is_left_alone(config):
    config.instances.radarr["Music"] = InstanceDetail(url="http://radarr2.test", api="key")

    assert uncached_lidarr(config) == {}


@pytest.mark.parametrize("reader", LISTS)
def test_a_module_that_lists_one_lidarr_caches_that_one_only(config, reader):
    config.instances.lidarr["Vinyl"] = InstanceDetail(url="http://vinyl.test", api="key")
    READERS[reader](config)

    assert uncached_lidarr(config) == {"Vinyl": NOT_READ}


@pytest.mark.parametrize("reader", MAPPINGS)
def test_a_mapping_that_names_one_lidarr_keeps_the_others_cached(config, reader):
    """Labelarr and Nestarr read the rows of every instance, not only of the one they name."""
    config.instances.lidarr["Vinyl"] = InstanceDetail(url="http://vinyl.test", api="key")
    READERS[reader](config)

    assert uncached_lidarr(config) == {}


def test_a_labelarr_mapping_that_is_off_caches_no_lidarr(config):
    """Labelarr skips a mapping that is off, so nothing reads the Lidarr it names."""
    config.labelarr.mappings.append(LabelarrMapping(app_instance="Music", enabled=False))

    assert uncached_lidarr(config) == {"Music": NOT_READ}


def test_a_radarr_that_nestarr_maps_caches_no_lidarr(config):
    _map_in_nestarr(config, "Films")

    assert uncached_lidarr(config) == {"Music": NOT_READ}


def test_the_sync_map_takes_a_lidarr_only_when_a_module_reads_it(config):
    config.instances.radarr["Films"].enabled = True

    assert build_sync_instance_map(config)["arrs"] == ["Films"]

    config.poster_renamerr.instances.append("Music")

    assert build_sync_instance_map(config)["arrs"] == ["Films", "Music"]


def test_a_full_cache_refresh_with_no_instance_to_sync_succeeds_and_says_why(
    config, default_db
):
    result = jp._process_cache_refresh_job({}, StubLogger(), 1)

    assert (result["success"], result["message"]) == (
        True,
        f"Cache refresh: no instance to sync. Music: {NOT_READ}",
    )


def test_a_cache_refresh_of_only_that_lidarr_is_refused_and_syncs_nothing(
    config, monkeypatch
):
    def _no_database(*a, **k):
        raise AssertionError("a refused refresh opens no database")

    monkeypatch.setattr(jp, "ChubDB", _no_database)

    result = jp._process_cache_refresh_job(
        {"arr_instances": ["Music"]}, StubLogger(), 1
    )

    assert (result["status"], result["success"], result["message"]) == (
        409,
        False,
        f"Music: {NOT_READ}",
    )
    assert result["retryable"] is False


def test_a_cache_refresh_that_names_it_with_others_syncs_the_others(
    config, default_db, sync_maps
):
    logger = StubLogger()

    jp._process_cache_refresh_job({"arr_instances": ["Films", "Music"]}, logger, 1)

    assert sync_maps == [{"arrs": ["Films"]}]
    assert logger.messages["warning"] == [f"[JOB:1] Music: {NOT_READ}"]


def test_a_full_cache_refresh_gives_each_plex_instance_the_libraries_asked_for(
    config, default_db, sync_maps
):
    """No instance named: the Plex servers the caches hold, each with the payload's libraries."""
    config.instances.plex["Plex"] = InstanceDetail(url="http://plex.test", api="token")

    jp._process_cache_refresh_job({"libraries": ["Films"]}, StubLogger(), 1)

    assert sync_maps == [{"plex": {"Plex": ["Films"]}}]


@pytest.mark.parametrize("route", ["refresh_instance", "sync_instance"])
def test_the_instance_buttons_say_why_that_lidarr_is_not_synced(config, db, route):
    status, body = _body(getattr(instances_api, route)("Music", StubLogger(), db))

    assert (status, body["message"]) == (409, NOT_READ)
    assert db.worker.get_pending_jobs("jobs") == []


@pytest.mark.parametrize("route", ["refresh_instance", "sync_instance"])
def test_the_instance_buttons_sync_a_lidarr_a_module_reads(config, db, route):
    config.poster_renamerr.instances.append("Music")

    status, _unused = _body(getattr(instances_api, route)("Music", StubLogger(), db))

    assert status == 200
    assert len(db.worker.get_pending_jobs("jobs")) == 1


def _row(db, title, asset_type, source, instance):
    """Add one media row; ``source`` is stored as given, in its case."""
    item = {"title": title, "normalized_title": title.lower(), "year": 2021}
    db.media.upsert(item, asset_type, source, instance)
    db.media.execute_query(
        "UPDATE media_cache SET source=? WHERE title=?", (source, title)
    )


def _titles(db):
    return sorted(row["title"] for row in db.media.get_all())


def _seed_library(db):
    """Three music rows of the Lidarr 'Music' (one in the old title case), and three rows that are not its music."""
    _row(db, "Dune", "movie", "radarr", "Films")
    # Left under the name by a Radarr that the Lidarr replaced.
    _row(db, "Old Film", "movie", "radarr", "Music")
    _row(db, "Prince", "artist", "lidarr", "Music")
    _row(db, "Purple Rain", "album", "lidarr", "Music")
    _row(db, "1999", "album", "Lidarr", "Music")
    _row(db, "Deleted Instance Album", "album", "lidarr", "Old Lidarr")


def test_the_media_sync_drops_the_rows_of_the_lidarr_no_module_reads(config, db):
    """Only its music: a film under its name, and the rows of an instance gone from the config, stay."""
    _seed_library(db)
    logger = StubLogger()

    result = jp._process_media_sync_job({}, logger, 1, db=db)

    assert result["success"] is True
    assert _titles(db) == ["Deleted Instance Album", "Dune", "Old Film"]
    assert (
        "Removed 3 cached music rows of Music: no module reads them."
        in logger.messages["info"]
    )


def test_a_media_sync_with_no_row_to_drop_logs_no_removal(config, db):
    logger = StubLogger()

    jp._process_media_sync_job({}, logger, 1, db=db)

    assert [line for line in logger.messages["info"] if "Removed" in line] == []


def test_the_media_sync_drops_nothing_once_a_module_reads_the_lidarr(config, db):
    # Off, so a sync through the real Connector dials nothing.
    config.instances.lidarr["Music"].enabled = False
    config.poster_renamerr.instances.append("Music")
    _seed_library(db)

    jp._process_media_sync_job({}, StubLogger(), 1, db=db)

    assert {"1999", "Prince", "Purple Rain"} <= set(_titles(db))


def test_the_drop_takes_only_the_lidarr_that_no_module_lists(config, db):
    """Poster Renamerr lists 'Music' alone: the rows of 'Vinyl' beside it go, and Music's stay."""
    # Off, so a sync through the real Connector dials nothing.
    config.instances.lidarr["Music"].enabled = False
    config.instances.lidarr["Vinyl"] = InstanceDetail(url="http://vinyl.test", api="key")
    config.poster_renamerr.instances.append("Music")
    _seed_library(db)
    _row(db, "Autobahn", "album", "lidarr", "Vinyl")

    jp._process_media_sync_job({}, StubLogger(), 1, db=db)

    assert _titles(db) == [
        "1999",
        "Deleted Instance Album",
        "Dune",
        "Old Film",
        "Prince",
        "Purple Rain",
    ]


def test_the_drop_keeps_the_rows_the_user_ignored_or_locked(config, db):
    _seed_library(db)
    ids = {row["title"]: row["id"] for row in db.media.get_all()}
    db.media.set_ignored(ids["Prince"], True)
    db.media.set_user_confirmed(ids["Purple Rain"], True)

    jp._process_media_sync_job({}, StubLogger(), 1, db=db)

    assert "1999" not in _titles(db)
    assert {"Prince", "Purple Rain"} <= set(_titles(db))


def test_a_media_sync_goes_on_when_the_rows_cannot_be_dropped(config, db, monkeypatch):
    """The failed delete is a warning in the log."""

    def _locked(kind, name):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db.media, "delete_uncurated", _locked)
    _seed_library(db)
    logger = StubLogger()

    result = jp._process_media_sync_job({}, logger, 1, db=db)

    assert result["success"] is True
    assert (
        "Could not remove the cached music rows of Music: database is locked"
        in logger.messages["warning"]
    )
    assert "Purple Rain" in _titles(db)


def test_a_lidarr_whose_rows_cannot_be_dropped_does_not_stop_the_next(
    config, db, monkeypatch
):
    config.instances.lidarr["Vinyl"] = InstanceDetail(url="http://vinyl.test", api="key")
    _seed_library(db)
    _row(db, "Autobahn", "album", "lidarr", "Vinyl")
    delete = db.media.delete_uncurated

    def _music_locked(kind, name):
        if name == "Music":
            raise RuntimeError("database is locked")
        return delete(kind, name)

    monkeypatch.setattr(db.media, "delete_uncurated", _music_locked)

    jp._process_media_sync_job({}, StubLogger(), 1, db=db)

    assert "Autobahn" not in _titles(db)
    assert "Purple Rain" in _titles(db)


def test_a_full_cache_refresh_drops_them_too(config, default_db):
    _seed_library(default_db)

    jp._process_cache_refresh_job({}, StubLogger(), 1)

    assert _titles(default_db) == ["Deleted Instance Album", "Dune", "Old Film"]


def test_a_cache_refresh_of_named_instances_drops_nothing(
    config, default_db, sync_maps
):
    _seed_library(default_db)

    jp._process_cache_refresh_job({"arr_instances": ["Films"]}, StubLogger(), 1)

    assert sync_maps == [{"arrs": ["Films"]}]
    assert "Purple Rain" in _titles(default_db)


def test_the_stats_of_that_lidarr_say_why_it_is_not_synced(config, db):
    """Its last sync is not shown as a snapshot age: the cache no longer takes it."""
    db.sync_state.mark_synced("lidarr", "Music")

    _status, body = _body(
        instances_api.get_instance_stats("Music", "lidarr", StubLogger(), db)
    )

    assert body["data"]["not_cached"] == NOT_READ
    assert body["data"]["snapshot_age_seconds"] is None


def test_the_stats_of_a_lidarr_a_module_reads_keep_their_snapshot_age(config, db):
    config.poster_renamerr.instances.append("Music")
    db.sync_state.mark_synced("lidarr", "Music")

    _status, body = _body(
        instances_api.get_instance_stats("Music", "lidarr", StubLogger(), db)
    )

    assert body["data"]["not_cached"] is None
    assert body["data"]["snapshot_age_seconds"] is not None
