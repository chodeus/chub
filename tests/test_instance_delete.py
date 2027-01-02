"""Deleting an instance drops its cached library, but not the orphan check's guard."""

import contextlib
import threading
from functools import partial
from types import SimpleNamespace

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.api import instances as inst  # noqa: E402
from backend.modules import asset_passes  # noqa: E402
from backend.util.config import ChubConfig, InstanceDetail, load_config  # noqa: E402
from backend.util.connector import Connector  # noqa: E402
from backend.util.database import ChubDB  # noqa: E402
from backend.util.dovi import DolbyVision  # noqa: E402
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
SAGA = {
    "title": "Saga",
    "normalized_title": "saga",
    "library_name": "Films",
    "library_type": "movie",
    "library_language": "en-US",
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
    cfg.instances.plex["Main"] = InstanceDetail(
        url="http://p:32400", api="k", enabled_libraries=["Films"]
    )
    monkeypatch.setattr(inst, "load_config", lambda: cfg)
    monkeypatch.setattr(inst, "save_config", lambda c: None)
    monkeypatch.setattr("backend.util.config.load_config", lambda *_a: cfg)
    monkeypatch.setattr("backend.util.connector.load_config", lambda: cfg)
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
    """A film of Films, locked, and one of another Radarr."""
    db.media.upsert(FILM, "movie", "radarr", "Films")
    db.media.set_user_confirmed(1, True)
    db.media.upsert(FILM, "movie", "radarr", "Other")
    db.plex.execute_query(
        "INSERT INTO plex_media_cache (plex_id, instance_name, title) VALUES ('1','Main','Dune')"
    )
    db.collection.upsert(SAGA, "Main")
    db.sync_state.mark_synced("radarr", "Films")


def test_deleting_a_radarr_drops_its_media_only(db, client):
    _seed(db)

    resp = client.delete("/api/instances/Films?service=radarr")

    assert resp.json()["data"] == {"name": "Films", "cache_cleared": True}
    assert _cached(db) == [
        ("collections_cache", "Main"),
        ("media_cache", "Other"),
        ("plex_media_cache", "Main"),
    ]


def test_deleting_a_radarr_drops_what_the_modules_recorded_for_it_only(db, client):
    """A new Radarr of the name reuses the ids: CHUB would move, untag or skip the wrong movies."""
    names = ["Films", "Other"]
    for name in names:
        db.tagarr_files.record("radarr", name, 42, 7, 100, DolbyVision("7", "fel"))
        db.tagarr_tags.own("radarr", name, "atmos", [42])
        db.tagarr_profiles.record("radarr", name, {42: (1, 1)}, 2)
        db.tagarr_upgrades.record("radarr", name, 2, [42])
        db.nohl_profiles.replace("radarr", name, {"Main": 1})
        db.upgradinatorr_progress.record_processed_child(name, 42, "1")
        db.upgradinatorr_grabs.record(name, [{"download_id": name}])
        db.upgradinatorr_inflight.stage(name, 42, None, 9, "Dune")

    client.delete("/api/instances/Films?service=radarr")

    for table in (db.tagarr_files, db.tagarr_tags, db.tagarr_profiles, db.tagarr_upgrades, db.nohl_profiles):
        assert [n for n in names if table.for_instance("radarr", n)] == ["Other"]
    assert [n for n in names if db.upgradinatorr_progress.get_processed_children(n, 42)] == ["Other"]
    assert [n for n in names if db.upgradinatorr_grabs.pending(n)] == ["Other"]
    assert [n for n in names if db.upgradinatorr_inflight.get(n)] == ["Other"]


def test_deleting_a_plex_drops_its_items_and_collections_only(db, client):
    _seed(db)

    resp = client.delete("/api/instances/Main?service=plex")

    assert resp.json()["data"]["cache_cleared"] is True
    assert _cached(db) == [("media_cache", "Films"), ("media_cache", "Other")]


@pytest.mark.parametrize("other", ["Films", "films"])
def test_media_stays_while_another_instance_has_the_name(db, client, config, other):
    """The orphan check goes by name: it would take the deleted Radarr's posters for unused."""
    config.instances.sonarr[other] = InstanceDetail(url="http://s:8989", api="k")
    _seed(db)

    body = client.delete("/api/instances/Films?service=radarr").json()

    assert "Films" not in config.instances.radarr
    assert body["data"] == {"name": "Films", "cache_cleared": False}
    assert "still lists its media: another instance has the same name" in body["message"]
    assert ("media_cache", "Films") in _cached(db)


@pytest.mark.parametrize("synced", [True, False], ids=["synced", "never-stamped"])
@pytest.mark.parametrize("added_again", [False, True], ids=["deleted", "added-and-deleted"])
def test_the_orphan_check_still_refuses_the_deleted_instance(
    db, client, config, synced, added_again
):
    """Its posters are in use until the user takes it off Poster Cleanarr's list."""
    config.instances.radarr["Other"] = InstanceDetail(url="http://o:7878", api="k")
    scope = {"instances": ["Films", "Other"], "asset_dirs": [], "include_collections": False}
    _seed(db)
    if not synced:
        db.media.execute_query("DELETE FROM sync_state")
    client.delete("/api/instances/Films?service=radarr")
    if added_again:
        added = client.post("/api/instances", json=RADARR)
        assert added.status_code == 200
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


def test_an_instance_renamed_to_a_deleted_ones_name_has_never_been_synced(db, client, config):
    config.instances.radarr["New"] = InstanceDetail(url="http://n:7878", api="k")
    _seed(db)
    client.delete("/api/instances/Films?service=radarr")

    resp = client.put("/api/instances/New", json=RADARR)

    assert resp.status_code == 200, resp.text
    assert db.sync_state.age_seconds("radarr", "Films") is None


class _ChangedWhileRead:
    """A server with one film and one collection; ``while_read`` runs during a read."""

    def __init__(self, kind, while_read):
        self.instance_type, self._while_read = kind, while_read

    def is_connected(self):
        return True

    def get_all_media(self, include_episode=False):
        self._while_read()
        return [dict(FILM, seasons=[])]

    def add_profile_names(self, items):
        pass

    def get_libraries(self):
        return ["Films"]

    def get_collections(self, library_name, include_smart):
        self._while_read()
        return [{**SAGA, "library_name": library_name}]


@pytest.mark.parametrize(
    "name, kind, arrs, plex, sync",
    [
        ("Films", "radarr", ["Films"], {}, "update_arr_database"),
        ("Main", "plex", [], {"Main": ["Films"]}, "update_collections_database"),
    ],
    ids=["arr", "collections"],
)
def test_an_instance_deleted_while_it_syncs_stays_out_of_the_cache(
    db, client, monkeypatch, name, kind, arrs, plex, sync
):
    """The sync writes the library after the delete dropped it."""
    answers = []
    server = _ChangedWhileRead(
        kind.capitalize(),
        lambda: answers.append(client.delete(f"/api/instances/{name}?service={kind}").json()),
    )
    connector = Connector(
        db=db, logger=StubLogger(), instance_map={"arrs": arrs, "plex": plex}
    )
    for getter in ("get_arr_client", "get_plex_client"):
        monkeypatch.setattr(
            connector.connection_manager, getter, lambda _i: contextlib.nullcontext(server)
        )

    [result] = getattr(connector, sync)()

    assert result.success and result.items_processed == 1
    assert answers[0]["data"]["cache_cleared"] is True
    assert _cached(db) == []


def _refuse():
    raise ConnectionError("no route to host")


@pytest.mark.parametrize(
    "name, kind, sync",
    [
        ("Films", "radarr", "update_arr_database"),
        ("Main", "plex", "update_collections_database"),
    ],
    ids=["arr", "collections"],
)
def test_posters_of_an_instance_added_again_stay_until_its_library_is_read(
    db, client, config, monkeypatch, tmp_path, name, kind, sync
):
    """The delete took the rows: until a read, nothing tells its posters from unused."""
    entry = {"name": name, "service": kind, "url": "http://new:1", "api": "k"}
    config.instances.radarr["Other"] = InstanceDetail(url="http://o:7878", api="k")
    _seed(db)
    db.drop_instance("Other", "radarr")
    heat = {**FILM, "title": "Heat", "normalized_title": "heat", "tmdb_id": 949}
    db.media.sync_for_instance("Other", "radarr", "movie", [heat])
    db.sync_state.mark_synced("radarr", "Other")
    client.delete(f"/api/instances/{name}?service={kind}")
    added = client.post("/api/instances", json=entry)
    assets = tmp_path / "assets"
    assets.mkdir()
    for title in ("Dune (2021)", "Saga", "Unused (1999)"):
        (assets / f"{title}.jpg").write_bytes(b"poster")
    config.poster_renamerr.destination_dir = str(assets)

    def left_after_a_run(while_read):
        connector = Connector(
            db=db,
            logger=StubLogger(),
            instance_map={"arrs": ["Films"], "plex": {"Main": ["Films"]}},
        )
        server = _ChangedWhileRead("Radarr", while_read)
        for getter in ("get_arr_client", "get_plex_client"):
            monkeypatch.setattr(
                connector.connection_manager,
                getter,
                lambda _i: contextlib.nullcontext(server),
            )
        getattr(connector, sync)()
        asset_passes.run_orphan_assets_pass(
            db, ["Films", "Other", "Main"], [str(assets)], "remove", StubLogger()
        )
        return sorted(p.stem for p in assets.glob("*.jpg"))

    no_library = left_after_a_run(lambda: None) if kind == "plex" else None
    config.instances.plex["Main"].enabled_libraries = ["Films"]
    unread, read = left_after_a_run(_refuse), left_after_a_run(lambda: None)

    assert added.status_code == 200, added.text
    assert no_library in (None, ["Dune (2021)", "Saga", "Unused (1999)"])
    assert unread == ["Dune (2021)", "Saga", "Unused (1999)"]
    assert read == ["Dune (2021)", "Saga"]


def _collections_sync(db, monkeypatch, answers, selected=()):
    """Sync Main's collections; ``answers``: each library's list, None when gone."""
    plex = {"Main": list(selected)}
    connector = Connector(
        db=db, logger=StubLogger(), instance_map={"arrs": [], "plex": plex}
    )
    server = SimpleNamespace(
        get_libraries=lambda: list(answers),
        get_collections=lambda library_name, include_smart: answers[library_name],
    )
    monkeypatch.setattr(
        connector.connection_manager,
        "get_plex_client",
        lambda _i: contextlib.nullcontext(server),
    )
    connector.update_collections_database()


@pytest.mark.parametrize(
    "series, selected, refused",
    [(None, [], True), ([], ["Films"], True), ([], [], False)],
    ids=["gone", "not-selected", "read"],
)
def test_collections_count_as_read_once_each_library_is(
    db, client, config, monkeypatch, series, selected, refused
):
    _seed(db)
    client.delete("/api/instances/Main?service=plex")
    config.instances.plex["Main"] = InstanceDetail(
        url="http://p:32400", api="k", enabled_libraries=["Films", "Series"]
    )

    answers = {"Films": [SAGA], "Series": series}
    _collections_sync(db, monkeypatch, answers, selected)
    refusal = asset_passes._unread_refusal(db, ["Main"], with_collections=True)
    stopped = refusal is not None

    assert stopped is refused


@pytest.mark.parametrize("removed", [False, True], ids=["never-read", "removed"])
def test_a_plex_with_no_library_on_stops_the_orphan_check_only_once_removed(
    db, config, removed
):
    config.instances.plex["Main"].enabled_libraries = []
    if removed:
        db.drop_instance("Main", "plex")

    why = asset_passes._unread_refusal(db, ["Main"], with_collections=True)
    live = asset_passes._unread_refusal(db, ["Main"], with_collections=False)

    assert ("library of Main" in (why or "")) is removed
    assert live is None


@pytest.mark.parametrize("file_gone", [False, True], ids=["configured", "no-config-file"])
def test_a_sync_keeps_what_it_read_for_an_instance_nobody_deleted(
    db, config, monkeypatch, tmp_path, file_gone
):
    """Without its file, load_config() lists no instance."""
    without_file = partial(load_config, str(tmp_path / "config.yml"))

    def while_read():
        if file_gone:
            monkeypatch.setattr("backend.util.connector.load_config", without_file)

    connector = Connector(
        db=db, logger=StubLogger(), instance_map={"arrs": ["Films"], "plex": {}}
    )
    server = _ChangedWhileRead("Radarr", while_read)
    monkeypatch.setattr(
        connector.connection_manager,
        "get_arr_client",
        lambda _i: contextlib.nullcontext(server),
    )

    [result] = connector.update_arr_database()

    assert result.success and result.items_processed == 1
    assert _cached(db) == [("media_cache", "Films")]


def test_a_sync_that_ends_during_a_rename_keeps_the_locked_match(
    db, client, monkeypatch
):
    """The rename saves the config first, then moves the rows to the new name."""
    _seed(db)
    config_saved, sync_ended = threading.Event(), threading.Event()
    move_rows = ChubDB.rename_instance

    def move_rows_late(*args, **kwargs):
        config_saved.set()
        sync_ended.wait(0.5)
        return move_rows(*args, **kwargs)

    monkeypatch.setattr(ChubDB, "rename_instance", move_rows_late)
    renamed = dict(RADARR, name="Cinema")
    rename = threading.Thread(
        target=client.put, args=("/api/instances/Films",), kwargs={"json": renamed}
    )

    def while_read():
        rename.start()
        saved = config_saved.wait(5)
        assert saved

    connector = Connector(
        db=db, logger=StubLogger(), instance_map={"arrs": ["Films"], "plex": {}}
    )
    server = _ChangedWhileRead("Radarr", while_read)
    monkeypatch.setattr(
        connector.connection_manager,
        "get_arr_client",
        lambda _i: contextlib.nullcontext(server),
    )

    connector.update_arr_database()
    sync_ended.set()
    rename.join(5)

    rows = db.media.execute_query(
        "SELECT instance_name, user_confirmed FROM media_cache WHERE title='Dune'",
        fetch_all=True,
    )
    assert {(r["instance_name"], r["user_confirmed"]) for r in rows} >= {("Cinema", 1)}
    assert "Films" not in {r["instance_name"] for r in rows}


def test_a_cache_that_cannot_be_cleared_is_said(db, client, config, monkeypatch):
    def boom(*_a):
        raise PermissionError(13, "chub.db")

    monkeypatch.setattr(ChubDB, "drop_instance", boom)

    body = client.delete("/api/instances/Films?service=radarr").json()

    assert "Films" not in config.instances.radarr
    assert body["data"]["cache_cleared"] is False
    assert "still lists its media: permission denied" in body["message"]
