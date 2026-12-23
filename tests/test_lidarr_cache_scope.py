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
    "unmatched_assets": lambda cfg: cfg.unmatched_assets.instances.append("Music"),
    "poster_cleanarr": lambda cfg: cfg.poster_cleanarr.orphan_instances.append("Music"),
    "labelarr": lambda cfg: cfg.labelarr.mappings.append(
        LabelarrMapping(app_instance="Music")
    ),
    "nestarr": lambda cfg: _map_in_nestarr(cfg, "Music"),
}
LISTS = ("poster_renamerr", "asset_renamerr", "unmatched_assets", "poster_cleanarr")
MAPPINGS = ("labelarr", "nestarr")
NOT_READ = (
    "No module reads its music from the media cache, which Media > Search and Media > Statistics "
    "show, so CHUB does not sync it. To sync it, select it under Instances in Poster Renamerr "
    "or Unmatched Assets, or in an enabled Labelarr mapping or a Nestarr mapping."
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
    config.unmatched_assets.instances.append("music")

    assert uncached_lidarr(config) == {}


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
