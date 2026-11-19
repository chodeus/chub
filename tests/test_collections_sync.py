"""Plex collections sync: a library's cached rows follow what Plex lists now."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector, InstanceConfig
from backend.util.database import ChubDB
from backend.util.helper import generate_title_variants
from backend.util.plex import PlexClient


class _Log:
    def __getattr__(self, name):
        return lambda *a, **k: None

    def get_adapter(self, *_a, **_kw):
        return self


@pytest.fixture
def db(tmp_path):
    with ChubDB(_Log(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _sync(db, titles):
    """Sync plex1's Movies through the real connector and PlexClient; None = library gone."""

    def section(name):
        if titles is None:
            raise NotFound(name)
        found = [SimpleNamespace(title=t, smart=False, minYear=None) for t in titles]
        return SimpleNamespace(search=lambda libtype: found, type="movie")

    client = PlexClient.__new__(PlexClient)
    client.logger = _Log()
    client.plex = SimpleNamespace(
        library=SimpleNamespace(
            sections=lambda: [SimpleNamespace(title="Movies")], section=section
        )
    )

    @contextmanager
    def plex_client(_config):
        yield client

    cfg = ChubConfig()
    cfg.instances.plex["plex1"] = InstanceDetail(
        url="http://plex:32400", api="token", enabled_libraries=["Movies"]
    )
    connector = object.__new__(Connector)
    connector.db, connector.config = db, cfg
    connector.connection_manager = SimpleNamespace(get_plex_client=plex_client)
    instance = InstanceConfig(name="plex1", type="plex", url="http://p", api_key="k")
    result = connector._sync_single_plex_collections(instance, _Log())
    rows = db.collection.get_by_instance_and_library("plex1", "Movies") or []
    return result.success, sorted(r["title"] for r in rows)


def test_a_librarys_last_deleted_collection_leaves_the_cache(db):
    _sync(db, ["Marvel", "Pixar"])
    assert _sync(db, []) == (True, [])


def test_a_library_plex_no_longer_finds_keeps_its_cached_collections(db):
    _sync(db, ["Marvel", "Pixar"])
    assert _sync(db, None) == (True, ["Marvel", "Pixar"])


def test_a_plural_collections_title_matches_without_its_suffix():
    variants = generate_title_variants("Star Wars Collections")["alternate_titles"]
    assert variants == ["Star Wars Collections", "Star Wars"]
