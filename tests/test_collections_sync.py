"""Plex collections sync: a library's cached rows follow what Plex lists now."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.instance_connections import InstanceConfig
from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from backend.util.tmdb import TMDBClient
from tests.conftest import StubLogger


@pytest.fixture
def db(tmp_path, stub_logger):
    with ChubDB(stub_logger, db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _sync(db, titles):
    """Sync plex1's Movies via a fake Plex (None: library gone): ok, error, titles, warns."""

    def section(name):
        if titles is None:
            raise NotFound(name)
        found = [
            SimpleNamespace(
                title=t, smart=False, minYear=None, ratingKey=i, guid=f"c://{i}"
            )
            for i, t in enumerate(titles, 1)
        ]
        return SimpleNamespace(search=lambda libtype: found, type="movie", language="en-US")

    client = PlexClient.__new__(PlexClient)
    client.logger = StubLogger()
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
    log = StubLogger()
    result = connector._sync_single_plex_collections(instance, log, TMDBClient(cfg.tmdb, db, log))
    rows = db.collection.get_by_instance_and_library("plex1", "Movies") or []
    titles = sorted(r["title"] for r in rows)
    return result.success, result.error_message, titles, log.messages["warning"]


def test_a_librarys_last_deleted_collection_leaves_the_cache(db):
    _sync(db, ["Marvel", "Pixar"])
    outcome = _sync(db, [])
    assert outcome == (True, None, [], [])


def test_a_library_plex_no_longer_finds_keeps_its_cached_collections(db):
    _sync(db, ["Marvel", "Pixar"])
    outcome = _sync(db, None)
    assert outcome == (True, "could not read all of Movies", ["Marvel", "Pixar"], [])


def test_a_library_whose_collections_cannot_be_read_keeps_them_and_is_named(db, monkeypatch):
    _sync(db, ["Marvel", "Pixar"])
    monkeypatch.setattr(PlexClient, "get_collections", lambda *_a, **_k: 1 / 0)
    *outcome, warnings = _sync(db, [])
    assert outcome == [True, "could not read all of Movies", ["Marvel", "Pixar"]]
    assert len(warnings) == 1


@pytest.mark.parametrize(
    "collection, poster",
    [
        ("Star Wars Collections", "Star Wars Collection"),
        ("Star Wars Collections", "Star Wars"),
        ("Star Wars collections", "Star Wars"),
        ("The Matrix Collections", "Matrix Collection"),
        ("The Matrix Collections", "Matrix Collections"),
    ],
)
def test_a_plural_collections_title_finds_its_poster(db, collection, poster):
    path = f"/posters/{poster}.jpg"
    db.poster.execute_query(
        "INSERT INTO poster_cache (asset_type, title, normalized_title, file, priority)"
        " VALUES ('collection', ?, ?, ?, 0)",
        (poster, normalize_titles(poster), path),
    )
    _sync(db, [collection])
    row = db.collection.get_by_instance_and_library("plex1", "Movies")[0]

    found = PosterRenamerr.find_asset_candidate(dict(row), db, is_collection=True)

    assert (found["candidate"] or {}).get("file") == path
