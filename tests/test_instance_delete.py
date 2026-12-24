"""Deleting an instance drops its cached library, but not the orphan check's guard."""

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.api import instances as inst  # noqa: E402
from backend.modules import asset_passes  # noqa: E402
from backend.util.config import ChubConfig, InstanceDetail  # noqa: E402
from backend.util.database import ChubDB  # noqa: E402
from tests.conftest import StubLogger  # noqa: E402

FILM = {
    "title": "Dune",
    "normalized_title": "dune",
    "alternate_titles": [],
    "normalized_alternate_titles": [],
    "year": 2021,
    "tmdb_id": 438631,
    "folder": "Dune (2021)",
    "status": "released",
}
RADARR = {"name": "Films", "service": "radarr", "url": "http://r:7878", "api": "k"}


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


@pytest.fixture
def config(monkeypatch):
    """Radarr 'Films' and Plex 'Main', as every load returns them; saves are kept in memory."""
    cfg = ChubConfig()
    cfg.instances.radarr["Films"] = InstanceDetail(url="http://r:7878", api="k")
    cfg.instances.plex["Main"] = InstanceDetail(url="http://p:32400", api="k")
    monkeypatch.setattr(inst, "load_config", lambda: cfg)
    monkeypatch.setattr(inst, "save_config", lambda c: None)
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    return cfg


@pytest.fixture
def client(db, config):
    app = FastAPI()
    app.state.logger = StubLogger()
    app.state.db = db
    app.include_router(inst.router)
    return TestClient(app)


def _cached(db):
    """(table, instance) of every cached library row."""
    return sorted(
        (table, row["instance_name"])
        for table in ("media_cache", "plex_media_cache", "collections_cache")
        for row in db.media.execute_query(
            f"SELECT instance_name FROM {table}", fetch_all=True
        )
        or []
    )


def _seed(db):
    """A film of Films, locked, and one of a Sonarr that an old config gave the same name."""
    db.media.upsert(FILM, "movie", "radarr", "Films")
    db.media.set_user_confirmed(1, True)
    db.media.upsert({**FILM, "title": "Show"}, "show", "sonarr", "Films")
    db.plex.execute_query(
        "INSERT INTO plex_media_cache (plex_id, instance_name, title) VALUES ('1','Main','Dune')"
    )
    db.collection.upsert({"title": "Saga", "library_name": "Films"}, "Main")
    db.sync_state.mark_synced("radarr", "Films")


def test_deleting_a_radarr_drops_its_media_only(db, client):
    _seed(db)

    resp = client.delete("/api/instances/Films?service=radarr")

    assert resp.json()["data"] == {"name": "Films", "cache_cleared": True}
    assert _cached(db) == [
        ("collections_cache", "Main"),
        ("media_cache", "Films"),
        ("plex_media_cache", "Main"),
    ]
    assert db.media.get_by_instance("Films")[0]["source"] == "sonarr"


def test_deleting_a_plex_drops_its_items_and_collections_only(db, client):
    _seed(db)

    resp = client.delete("/api/instances/Main?service=plex")

    assert resp.json()["data"]["cache_cleared"] is True
    assert _cached(db) == [("media_cache", "Films"), ("media_cache", "Films")]


def test_media_cached_with_a_capital_source_goes_too(db, client):
    _seed(db)
    db.media.execute_query("UPDATE media_cache SET source='Radarr' WHERE source='radarr'")

    client.delete("/api/instances/Films?service=radarr")

    assert [r["source"] for r in db.media.get_by_instance("Films")] == ["sonarr"]


def test_the_orphan_check_still_refuses_the_deleted_instance(db, client, config):
    """Its posters are in use until the user takes it off Poster Cleanarr's list."""
    config.instances.radarr["Other"] = InstanceDetail(url="http://o:7878", api="k")
    scope = {"instances": ["Films", "Other"], "asset_dirs": [], "include_collections": False}
    _seed(db)
    client.delete("/api/instances/Films?service=radarr")

    refreshed, why = asset_passes._refresh_libraries(db, StubLogger(), scope, "the asset check")

    assert refreshed is None
    assert "Films in the instance list for the asset check is not a configured" in why


def test_an_instance_added_again_has_never_been_synced(db, client):
    """Else a re-check of one file would trust a Lidarr whose rows are gone."""
    _seed(db)
    client.delete("/api/instances/Films?service=radarr")

    resp = client.post("/api/instances", json=RADARR)

    assert resp.status_code == 200, resp.text
    assert db.sync_state.age_seconds("radarr", "Films") is None


def test_a_cache_that_cannot_be_cleared_is_said(db, client, config, monkeypatch):
    def boom(*_a):
        raise PermissionError(13, "chub.db")

    monkeypatch.setattr(ChubDB, "drop_instance", boom)

    body = client.delete("/api/instances/Films?service=radarr").json()

    assert "Films" not in config.instances.radarr
    assert body["data"]["cache_cleared"] is False
    assert "still lists its media: permission denied" in body["message"]
