"""resync_media: re-sync exactly the named instances, and refuse anything it cannot re-sync."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.util.config import ChubConfig, ConfigError, InstanceDetail
from backend.util.connector import ConnectionManager, SyncResult, resync_media
from backend.util.database import ChubDB
from backend.util.plex import PlexClient


def _logger():
    return SimpleNamespace(
        debug=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        get_adapter=lambda *a, **k: _logger(),
    )


@pytest.fixture
def apps(monkeypatch):
    """Live config with radarr_main + plex_main; `apps.maps` records each sync, `apps.ok` its result."""
    cfg = ChubConfig()
    cfg.instances.radarr["radarr_main"] = InstanceDetail(url="http://radarr:7878", api="key")
    cfg.instances.plex["plex_main"] = InstanceDetail(url="http://plex:32400", api="token")
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    state = SimpleNamespace(cfg=cfg, maps=[], ok=True, broken=False)

    class _Connector:
        def __init__(self, db, logger, instance_map):
            if state.broken:
                raise RuntimeError("missing URL or API key")
            self.instance_map = instance_map
            state.maps.append(instance_map)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def update_arr_database(self):
            return [
                SyncResult(name, "radarr", success=state.ok)
                for name in self.instance_map["arrs"]
            ]

        def update_collections_database(self):
            return [
                SyncResult(name, "plex_collections", success=True)
                for name in self.instance_map["plex"]
            ]

    monkeypatch.setattr("backend.util.connector.Connector", _Connector)
    return state


def test_resyncs_arr_instances_and_plex_only_for_collections(apps):
    with_collections = resync_media(
        None, _logger(), ["radarr_main"], collections_of=["plex_main"]
    )
    without = resync_media(None, _logger(), ["radarr_main", "plex_main"])

    assert (with_collections, without) == (True, True)
    assert apps.maps == [
        {"arrs": ["radarr_main"], "plex": {"plex_main": []}},
        {"arrs": ["radarr_main"], "plex": {}},
    ]


def test_nothing_to_resync_is_not_a_failure(apps):
    resynced = resync_media(None, _logger(), [])

    assert resynced is True
    assert apps.maps == []


@pytest.mark.parametrize(
    "names, plex, disable",
    [
        (["radarr_main", "renamed_radarr"], [], None),
        (["not_configured"], [], None),
        (["radarr_main"], [], ("radarr", "radarr_main")),
        (["radarr_main"], ["plex_main"], ("plex", "plex_main")),
    ],
)
def test_refuses_a_name_it_cannot_resync(apps, names, plex, disable):
    if disable:
        getattr(apps.cfg.instances, disable[0])[disable[1]].enabled = False

    resynced = resync_media(None, _logger(), names, collections_of=plex)

    assert resynced is False
    assert apps.maps == []


def test_refuses_when_a_sync_fails_or_the_connector_cannot_start(apps):
    apps.ok = False
    failed_sync = resync_media(None, _logger(), ["radarr_main"])
    apps.ok, apps.broken = True, True
    broken = resync_media(None, _logger(), ["radarr_main"])

    assert (failed_sync, broken) == (False, False)


def test_refuses_when_the_config_cannot_load(apps, monkeypatch):
    def unreadable():
        raise ConfigError("unreadable config")

    monkeypatch.setattr("backend.util.config.load_config", unreadable)

    resynced = resync_media(None, _logger(), ["radarr_main"])

    assert resynced is False
    assert apps.maps == []


def _plex_server(sections):
    """A plexapi server; `sections` maps each library to its collections or an error."""

    def section(name):
        held = sections[name]
        if isinstance(held, Exception):
            raise held
        found = [SimpleNamespace(title=t, smart=False, minYear=None) for t in held]
        return SimpleNamespace(search=lambda libtype: found)

    listing = [SimpleNamespace(title=name) for name in sections]
    return SimpleNamespace(
        library=SimpleNamespace(sections=lambda: listing, section=section)
    )


@pytest.fixture
def plex(monkeypatch, tmp_path):
    """The real Connector and cache over plex_main; `plex.sections` is its server."""
    cfg = ChubConfig()
    cfg.instances.plex["plex_main"] = InstanceDetail(
        url="http://plex:32400", api="token", enabled_libraries=["Movies", "TV Shows"]
    )
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.connector.load_config", lambda: cfg)
    state = SimpleNamespace(sections={})

    @contextmanager
    def connect(self, instance_config):
        client = object.__new__(PlexClient)
        client.logger = _logger()
        client.plex = _plex_server(state.sections)
        yield client

    monkeypatch.setattr(ConnectionManager, "get_plex_client", connect)
    with ChubDB(_logger(), db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        state.db = db
        yield state


def _cached_titles(db):
    return sorted(row["title"] for row in db.collection.get_all())


def test_a_plex_library_whose_collections_fail_fails_the_refresh(plex):
    plex.sections = {"Movies": ["Star Wars"], "TV Shows": RuntimeError("timed out")}

    resynced = resync_media(plex.db, _logger(), [], collections_of=["plex_main"])

    assert resynced is False
    assert _cached_titles(plex.db) == ["Star Wars"]


# NotFound: the library went between the server's listing and its fetch
@pytest.mark.parametrize(
    "error", [RuntimeError("timed out"), NotFound("gone")], ids=["timeout", "not-found"]
)
def test_a_plex_library_that_fails_keeps_its_cached_collections(plex, error):
    plex.sections = {"Movies": ["Star Wars"], "TV Shows": ["Arrowverse"]}
    resync_media(plex.db, _logger(), [], collections_of=["plex_main"])
    plex.sections = {"Movies": ["Star Wars"], "TV Shows": error}

    resynced = resync_media(plex.db, _logger(), [], collections_of=["plex_main"])

    assert (resynced, _cached_titles(plex.db)) == (False, ["Arrowverse", "Star Wars"])


def test_a_library_with_no_collections_left_drops_its_cached_ones(plex):
    plex.sections = {"Movies": ["Star Wars"], "TV Shows": []}
    resync_media(plex.db, _logger(), [], collections_of=["plex_main"])
    plex.sections = {"Movies": [], "TV Shows": []}

    resynced = resync_media(plex.db, _logger(), [], collections_of=["plex_main"])

    assert (resynced, _cached_titles(plex.db)) == (True, [])
