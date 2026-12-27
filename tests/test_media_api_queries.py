"""Tests for the media_api query methods that moved into the DB interfaces.

Two layers: the new MediaCache / CollectionCache / PosterCache methods against a
real temp database, then the handlers whose contract nothing else pinned.
"""

import os
import sqlite3
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.util.config import ChubConfig, ConfigError  # noqa: E402
from backend.util.database import ChubDB  # noqa: E402


class _StubLog:
    """Swallows every log call; get_adapter returns itself."""

    def __getattr__(self, _):
        """Any log method is a no-op."""
        return lambda *a, **k: None

    def get_adapter(self, *_a, **_kw):
        """Adapters are the same sink."""
        return self


@pytest.fixture
def db(tmp_path):
    """A ChubDB backed by a real (temporary) sqlite file."""
    with ChubDB(_StubLog(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _client(db):
    """Mount the media router on a bare app carrying main.py's ConfigError handler."""
    import backend.api.main as apimain
    import backend.api.media_api as media_api

    app = FastAPI()
    app.state.logger = _StubLog()
    app.state.db = db
    app.add_exception_handler(ConfigError, apimain.handle_config_error)
    app.include_router(media_api.router)
    return TestClient(app, raise_server_exceptions=False)


def _seed(
    db, title, asset_type="movie", instance_name="radarr", source="radarr", **fields
):
    """Upsert one media row and return its integer id."""
    item = {"title": title, "normalized_title": title.lower(), "year": 2021, **fields}
    db.media.upsert(item, asset_type, source, instance_name)
    row = db.media.execute_query(
        "SELECT id FROM media_cache WHERE title=? AND instance_name=?",
        (title, instance_name),
        fetch_one=True,
    )
    return row["id"]


# --- MediaCache.find_low_rated ---------------------------------------------


def test_find_low_rated_orders_and_excludes_blank_ratings(db):
    """Only numerically-rated rows below the threshold, worst first."""
    _seed(db, "Bad", rating="2.5")
    _seed(db, "Worse", rating="1.0")
    _seed(db, "Good", rating="9.0")
    _seed(db, "Unrated")  # rating NULL
    _seed(db, "Blank", rating="")  # `or None` in upsert stores NULL

    rows = db.media.find_low_rated(5.0)
    assert [r["title"] for r in rows] == ["Worse", "Bad"]


def test_find_low_rated_filters_by_asset_type_and_paginates(db):
    """asset_type narrows the set; limit/offset walk it in rating order."""
    _seed(db, "Cheap Movie", rating="1.0")
    _seed(db, "Cheap Show", asset_type="show", rating="2.0")

    assert [r["title"] for r in db.media.find_low_rated(5.0, asset_type="show")] == [
        "Cheap Show"
    ]
    page = db.media.find_low_rated(5.0, limit=1, offset=1)
    assert [r["title"] for r in page] == ["Cheap Show"]


# --- MediaCache.find_incomplete_metadata -----------------------------------


def test_find_incomplete_metadata_skips_never_populated_fields(db):
    """A movie can't have a tvdb_id, so its absence must not flag the row."""
    _seed(db, "Movie", tvdb_id=None)
    _seed(db, "Show", asset_type="show", tvdb_id=None)

    titles = {r["title"] for r in db.media.find_incomplete_metadata(["tvdb_id"])}
    assert titles == {"Show"}


def test_find_incomplete_metadata_rejects_fields_off_the_allow_list(db):
    """Field names reach SQL by interpolation — anything unknown is dropped."""
    _seed(db, "Movie")

    assert db.media.find_incomplete_metadata(["bogus_column"]) == []
    assert db.media.find_incomplete_metadata(["rating; DROP TABLE media_cache--"]) == []
    # The table is still there, and a valid request still works.
    assert [r["title"] for r in db.media.find_incomplete_metadata(["studio"])] == [
        "Movie"
    ]


def test_find_incomplete_metadata_orders_by_title_and_paginates(db):
    """Rows come back title-ascending so limit/offset paginate deterministically."""
    for title in ("Charlie", "Alpha", "Bravo"):
        _seed(db, title)

    page1 = db.media.find_incomplete_metadata(["studio"], limit=2)
    page2 = db.media.find_incomplete_metadata(["studio"], offset=2)
    assert [r["title"] for r in page1] == ["Alpha", "Bravo"]
    assert [r["title"] for r in page2] == ["Charlie"]


# --- MediaCache.get_arr_linked ---------------------------------------------


def test_get_arr_linked_needs_both_arr_id_and_instance(db):
    """Rows without an arr_id can't be checked against a live *arr."""
    _seed(db, "Linked", arr_id=7)
    _seed(db, "Unlinked")

    rows = db.media.get_arr_linked()
    assert [r["title"] for r in rows] == ["Linked"]
    assert set(rows[0]) == {
        "id",
        "title",
        "asset_type",
        "instance_name",
        "arr_id",
        "folder",
        "root_folder",
        "parent_musicbrainz_id",
    }


# --- MediaCache.find_by_tag ------------------------------------------------


def test_find_by_tag_escapes_like_metacharacters(db):
    """`_` in a tag must be literal, not a single-character wildcard."""
    _seed(db, "Dune", tags=["4K_UHD"])
    _seed(db, "Sicario", tags=["4KxUHD"])

    rows = db.media.find_by_tag("4K_UHD")
    assert [r["title"] for r in rows] == ["Dune"]
    assert set(rows[0]) == {
        "id",
        "tmdb_id",
        "tvdb_id",
        "imdb_id",
        "season_number",
        "title",
        "year",
    }


def test_find_by_tag_ignores_tags_the_request_is_a_prefix_of(db):
    """A tag that prefixes another one matches only its own row."""
    _seed(db, "Dune", tags=["4K_UHD"])
    _seed(db, "Sicario", tags=["4K"])

    assert [r["title"] for r in db.media.find_by_tag("4K")] == ["Sicario"]


# --- MediaCache.delete_by_ids ----------------------------------------------


def test_delete_by_ids_removes_only_the_listed_rows(db):
    """The unlisted row survives."""
    doomed = _seed(db, "Doomed")
    keeper = _seed(db, "Keeper")

    assert db.media.delete_by_ids([doomed]) == 1
    assert db.media.get_by_id(doomed) is None
    assert db.media.get_by_id(keeper) is not None


def test_delete_by_ids_no_ops_on_an_empty_list(db):
    """An empty list must not degrade into a whole-table DELETE."""
    keeper = _seed(db, "Keeper")

    assert db.media.delete_by_ids([]) == 0
    assert db.media.get_by_id(keeper) is not None


def test_delete_by_ids_chunks_past_the_sqlite_variable_limit(db):
    """Exceed this build's variable limit, so an unchunked single statement would raise."""
    with db.media.get_connection() as conn:
        limit = conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    real = [_seed(db, t) for t in ("One", "Two", "Three")]
    absent = list(range(100_000, 100_000 + limit))

    assert db.media.delete_by_ids(real + absent) == 3


# --- MediaCache.record_edit / get_edit_history ------------------------------


def test_edit_history_round_trips_newest_first(db):
    """History reads back newest-first and honours the limit."""
    mid = _seed(db, "Dune")
    db.media.record_edit(mid, "2026-01-01T00:00:00", "dean", "rating", "5", "6")
    db.media.record_edit(mid, "2026-02-01T00:00:00", "dean", "studio", None, "A24")

    rows = db.media.get_edit_history(mid)
    assert [r["field"] for r in rows] == ["studio", "rating"]
    assert rows[0]["old_value"] is None
    assert rows[0]["new_value"] == "A24"
    assert len(db.media.get_edit_history(mid, limit=1)) == 1


def test_record_edit_stringifies_values_but_keeps_none(db):
    """Non-text values are stored as TEXT; None stays a genuine NULL."""
    mid = _seed(db, "Dune")
    db.media.record_edit(mid, "2026-01-01T00:00:00", "dean", "runtime", 90, None)

    row = db.media.get_edit_history(mid)[0]
    assert row["old_value"] == "90"
    assert row["new_value"] is None


def test_edit_history_is_scoped_to_one_media_id(db):
    """Another item's edits never leak into this item's trail."""
    a = _seed(db, "Dune")
    b = _seed(db, "Sicario")
    db.media.record_edit(a, "2026-01-01T00:00:00", "dean", "rating", "5", "6")
    db.media.record_edit(b, "2026-01-01T00:00:00", "dean", "rating", "1", "2")

    assert len(db.media.get_edit_history(a)) == 1


# --- CollectionCache.get_by_title_and_instance ------------------------------


def test_get_collection_by_title_and_instance_is_instance_scoped(db):
    """The same collection title in another instance is a different row."""
    for instance in ("plex1", "plex2"):
        db.collection.upsert({"title": "Marvel", "library_name": "Movies"}, instance)

    row = db.collection.get_by_title_and_instance("Marvel", "plex2", "Movies")
    assert row["instance_name"] == "plex2"
    assert db.collection.get_by_title_and_instance("Marvel", "plex3", "Movies") is None


def test_collection_lookup_distinguishes_libraries(db):
    """library_name completes the unique key, so the lookup must carry it."""
    for library in ("Movies", "4K Movies", None):
        db.collection.upsert({"title": "Marvel", "library_name": library}, "plex1")

    lookup = db.collection.get_by_title_and_instance
    assert lookup("Marvel", "plex1", "4K Movies")["library_name"] == "4K Movies"
    assert lookup("Marvel", "plex1", "Movies")["library_name"] == "Movies"
    # No library requested still resolves the NULL-library row.
    assert lookup("Marvel", "plex1")["library_name"] is None


# --- PosterCache poster_collections ----------------------------------------


def test_poster_collection_create_and_resolve_id(db):
    """create_collection returns each new row's id; an unknown name resolves to None."""
    first = db.poster.create_collection("Halloween", "spooky", "2026-01-01T00:00:00")
    second = db.poster.create_collection("Xmas", "merry", "2026-01-02T00:00:00")

    assert first == db.poster.get_collection_id_by_name("Halloween")
    assert second == db.poster.get_collection_id_by_name("Xmas")
    assert second != first
    assert db.poster.get_collection_id_by_name("Nope") is None


def test_poster_collection_id_lookup_prefers_the_newest_duplicate(db):
    """Names aren't unique — the lookup must return the most recent row."""
    db.poster.create_collection("Halloween", "first", "2026-01-01T00:00:00")
    first = db.poster.get_collection_id_by_name("Halloween")
    db.poster.create_collection("Halloween", "second", "2026-02-01T00:00:00")

    assert db.poster.get_collection_id_by_name("Halloween") > first


def test_add_collection_item_ignores_a_duplicate_pair(db):
    """The UNIQUE(collection_id, poster_id) pair is inserted once, not raised on."""
    db.poster.create_collection("Halloween", None, "2026-01-01T00:00:00")
    coll_id = db.poster.get_collection_id_by_name("Halloween")

    db.poster.add_collection_item(coll_id, 42)
    db.poster.add_collection_item(coll_id, 42)

    rows = db.poster.execute_query(
        "SELECT poster_id FROM poster_collection_items WHERE collection_id=?",
        (coll_id,),
        fetch_all=True,
    )
    assert [r["poster_id"] for r in rows] == [42]


# --- Route contracts not covered elsewhere ---------------------------------


def test_low_rated_route_returns_sorted_items(db):
    """GET /low-rated echoes the clamped paging and sorts worst-first."""
    _seed(db, "Bad", rating="2.5")
    _seed(db, "Worse", rating="1.0")

    body = _client(db).get("/api/media/low-rated?max_rating=5").json()
    assert [i["title"] for i in body["data"]["items"]] == ["Worse", "Bad"]
    assert body["data"]["limit"] == 100 and body["data"]["offset"] == 0


def test_low_rated_route_forwards_its_filters(db):
    """asset_type and limit reach the query, not just the echoed response."""
    _seed(db, "Cheap Movie", rating="1.0")
    _seed(db, "Cheap Show", asset_type="show", rating="2.0")
    client = _client(db)

    filtered = client.get("/api/media/low-rated?max_rating=5&asset_type=show").json()
    assert [i["title"] for i in filtered["data"]["items"]] == ["Cheap Show"]
    paged = client.get("/api/media/low-rated?max_rating=5&limit=1").json()
    assert [i["title"] for i in paged["data"]["items"]] == ["Cheap Movie"]


def test_incomplete_metadata_route_rejects_unknown_fields(db):
    """A fields list with nothing valid in it is a 400, not an empty 200."""
    resp = _client(db).get("/api/media/incomplete-metadata?fields=nope")
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "INVALID_FIELDS"


def test_incomplete_metadata_route_annotates_missing_per_row(db):
    """`missing` lists only the fields that row's asset_type should populate."""
    _seed(db, "Movie", studio="A24")

    body = (
        _client(db)
        .get("/api/media/incomplete-metadata?fields=studio,tvdb_id,language")
        .json()
    )
    item = body["data"]["items"][0]
    assert item["missing"] == ["language"]  # studio set, tvdb_id never populated
    assert body["data"]["fields_checked"] == ["studio", "tvdb_id", "language"]


def test_incomplete_metadata_route_lists_no_music(db):
    """The card's default fields list the film missing its ids, no album and no artist."""
    _seed(db, "Film")
    for title, asset_type in (("Record", "album"), ("Band", "artist")):
        _seed(db, title, asset_type, "lidarr", source="lidarr", year=None)

    body = (
        _client(db)
        .get("/api/media/incomplete-metadata?fields=tmdb_id,tvdb_id,imdb_id,year")
        .json()
    )
    assert [(i["title"], i["missing"]) for i in body["data"]["items"]] == [
        ("Film", ["tmdb_id", "imdb_id"])
    ]


def test_orphaned_route_reports_rows_missing_from_their_arr(db, monkeypatch):
    """A cached arr_id the live instance no longer lists is orphaned."""
    import backend.api.media_api as media_api

    _seed(db, "Gone", arr_id=9)
    _seed(db, "Present", arr_id=5)
    monkeypatch.setattr(media_api, "load_config", ChubConfig)
    live = {"radarr": media_api._LiveLibrary({5}, set())}
    monkeypatch.setattr(media_api, "_live_arr_ids_by_instance", lambda *_a: live)

    body = _client(db).get("/api/media/orphaned").json()
    assert [i["title"] for i in body["data"]["items"]] == ["Gone"]


def test_an_instance_the_check_could_not_read_orphans_none_of_its_rows(db, monkeypatch):
    """A failed or refused library read orphans none of its rows; the card names it."""
    import backend.api.media_api as media_api
    from backend.util.arr import RadarrClient
    from backend.util.config import InstanceDetail, InstancesConfig
    from tests.test_arr_library_read import library_client

    _seed(db, "Gone", arr_id=9)
    _seed(db, "Kept", instance_name="radarr_4k", arr_id=4)
    _seed(db, "Away", instance_name="radarr_down", arr_id=8)
    _seed(db, "Held", instance_name="radarr_hd", arr_id=6)
    answers = {
        "http://radarr": {
            "movie": (200, [{"id": 5, "title": "P", "path": "/m/P"}]),
            "tag": (200, []),
        },
        "http://radarr-4k": {"movie": (500, {"message": "database is locked"})},
        "http://radarr-hd": {"movie": (404, {"message": "NotFound"})},
        "http://radarr-key": {"movie": (401, {"message": "Unauthorized"})},
    }

    def connect(url, _api, _logger):
        if url not in answers:
            return None
        client = library_client(monkeypatch, RadarrClient, answers[url])
        client.connect_status = True
        return client

    radarr = {
        name: InstanceDetail(url=f"http://{name.replace('_', '-')}", api="k")
        for name in ("radarr", "radarr_4k", "radarr_down", "radarr_hd", "radarr_key")
    }
    config = ChubConfig(instances=InstancesConfig(radarr=radarr))
    monkeypatch.setattr(media_api, "load_config", lambda: config)
    monkeypatch.setattr(media_api, "create_arr_client", connect)

    data = _client(db).get("/api/media/orphaned").json()["data"]

    assert (
        [i["title"] for i in data["items"]],
        data["instances_checked"],
        data["instances_unread"],
    ) == (
        ["Gone"],
        ["radarr"],
        ["radarr_4k", "radarr_down", "radarr_hd", "radarr_key"],
    )


def test_an_album_is_orphaned_with_its_artist_not_by_its_own_id(db, monkeypatch):
    """Lidarr lists artists: an album is listed when the artist it names is not one of them."""
    import backend.api.media_api as media_api
    from backend.util.arr import LidarrClient
    from backend.util.config import InstanceDetail, InstancesConfig
    from tests.test_arr_library_read import library_client

    def seed(title, asset_type, arr_id, mbid, artist=None):
        ids = {"musicbrainz_id": mbid, "parent_musicbrainz_id": artist}
        _seed(db, title, asset_type, "lidarr", source="lidarr", arr_id=arr_id, **ids)

    seed("Kept", "artist", 3, "mb-kept")
    seed("Kept Album", "album", 9000, "rg-kept", artist="mb-kept")
    seed("Gone", "artist", 7, "mb-gone")
    seed("Gone Album", "album", 3, "rg-gone", artist="mb-gone")  # 3 = the live artist's id
    seed("Left Album", "album", 9001, "rg-left", artist="mb-purged")  # artist row purged
    seed("Nameless Album", "album", 9002, "rg-nameless")  # names no artist: not judged
    artist = {"id": 3, "artistName": "Kept", "foreignArtistId": "mb-kept", "path": "/m/Kept"}
    client = library_client(
        monkeypatch, LidarrClient, {"artist": (200, [artist]), "tag": (200, [])}
    )
    client.connect_status = True
    lidarr = {"lidarr": InstanceDetail(url="http://lidarr", api="k")}
    config = ChubConfig(instances=InstancesConfig(lidarr=lidarr))
    monkeypatch.setattr(media_api, "load_config", lambda: config)
    monkeypatch.setattr(media_api, "create_arr_client", lambda *_a: client)

    items = _client(db).get("/api/media/orphaned").json()["data"]["items"]

    assert sorted(i["title"] for i in items) == ["Gone", "Gone Album", "Left Album"]


def test_orphaned_purge_route_deletes_and_guards_empty_ids(db):
    """POST /orphaned/purge deletes the listed rows; an empty list is a 400."""
    client = _client(db)
    doomed = _seed(db, "Doomed")
    keeper = _seed(db, "Keeper")

    empty = client.post("/api/media/orphaned/purge", json={"ids": []})
    assert empty.status_code == 400
    resp = client.post("/api/media/orphaned/purge", json={"ids": [doomed, 999999]})
    assert resp.status_code == 200
    # The absent id must not inflate the count — `purged` is what was deleted.
    assert resp.json()["data"]["purged"] == 1
    assert db.media.get_by_id(doomed) is None
    assert db.media.get_by_id(keeper) is not None


def test_metadata_update_writes_one_audit_row_per_changed_field(db):
    """Only fields whose value actually changed reach the audit trail."""
    client = _client(db)
    mid = _seed(db, "Dune", rating="5.0")

    resp = client.put(
        f"/api/media/{mid}/metadata",
        json={"rating": "5.0", "studio": "A24", "language": "en"},
    )
    assert resp.status_code == 200

    history = client.get(f"/api/media/{mid}/history").json()["data"]["history"]
    assert {h["field"] for h in history} == {"studio", "language"}
    assert {h["media_id"] for h in history} == {mid}


def test_collection_from_tag_route_fills_the_poster_collection(db):
    """A tagged media row whose id matches a poster lands in the new collection."""
    _seed(db, "Dune", tags=["4K"], tmdb_id=438631)
    db.poster.upsert(
        {
            "title": "Dune",
            "normalized_title": "dune",
            "year": 2021,
            "tmdb_id": 438631,
            "tvdb_id": None,
            "imdb_id": None,
            "season_number": None,
            "folder": "Owner",
            "file": "/src/Dune.png",
            "asset_type": "movie",
        }
    )

    body = _client(db).post("/api/media/collections/from-tag", json={"tag": "4K"})
    assert body.status_code == 200
    data = body.json()["data"]
    assert data["poster_count"] == 1
    assert data["collection_id"] == db.poster.get_collection_id_by_name("4K")
    items = db.poster.execute_query(
        "SELECT poster_id FROM poster_collection_items WHERE collection_id=?",
        (data["collection_id"],),
        fetch_all=True,
    )
    assert len(items) == 1


def test_create_collection_route_reads_back_the_created_row(db):
    """POST /collections returns the row it just upserted."""
    resp = _client(db).post(
        "/api/media/collections",
        json={"title": "Marvel", "instance_name": "plex1", "library_name": "Movies", "year": 2012},
    )
    assert resp.status_code == 200
    collection = resp.json()["data"]["collection"]
    assert collection["title"] == "Marvel"
    assert collection["instance_name"] == "plex1"


def _collection_rows(db):
    rows = db.collection.execute_query(
        "SELECT title, normalized_title, alternate_titles, normalized_alternate_titles FROM collections_cache ORDER BY id",
        fetch_all=True,
    )
    return [(r["title"], r["normalized_title"], r["alternate_titles"], r["normalized_alternate_titles"]) for r in rows]


def _plex_sync(db, titles, library="Movies", instance="plex1"):
    """The real PlexClient.get_collections + sync_collections_cache over fake plexapi collections."""
    from types import SimpleNamespace

    from backend.util.plex import PlexClient

    found = [
        SimpleNamespace(
            title=t, smart=False, minYear=None, ratingKey=i, guid=f"c://{i}"
        )
        for i, t in enumerate(titles, 1)
    ]
    section = SimpleNamespace(search=lambda libtype: found, type="movie", language="en-US")
    client = PlexClient.__new__(PlexClient)
    client.logger = _StubLog()
    client.plex = SimpleNamespace(library=SimpleNamespace(section=lambda name: section))
    db.collection.sync_collections_cache(instance, library, client.get_collections(library, include_smart=True))


def _post_collection(client, **fields):
    body = {"title": "Marvel", "instance_name": "plex1", "library_name": "Movies", **fields}
    return client.post("/api/media/collections", json=body)


@pytest.mark.parametrize("title", ["The Matrix Collection", "Amélie Collection", "Fast &amp; Furious Collection"])
def test_create_collection_stores_the_title_columns_a_sync_stores(tmp_path, title):
    with ChubDB(_StubLog(), db_path=str(tmp_path / "api.db")) as api_db, ChubDB(
        _StubLog(), db_path=str(tmp_path / "sync.db")
    ) as sync_db:
        resp = _post_collection(_client(api_db), title=f" {title} ")
        _plex_sync(sync_db, [title])
        assert (resp.status_code, _collection_rows(api_db)) == (200, _collection_rows(sync_db))


def test_create_collection_keeps_a_synced_collections_plex_item(db):
    _plex_sync(db, ["Marvel"])

    resp = _post_collection(_client(db), tmdb_id=1726)

    row = db.collection.get_by_title_and_instance("Marvel", "plex1", "Movies")
    assert (resp.status_code, row["plex_id"], row["plex_guid"]) == (200, "1", "c://1")


@pytest.mark.parametrize(
    "body, code",
    [
        ({"instance_name": "plex1", "library_name": "Movies"}, "MISSING_TITLE"),
        ({"title": "Marvel", "instance_name": "plex1"}, "MISSING_LIBRARY"),
        ({"title": "Marvel", "library_name": "Movies"}, "MISSING_INSTANCE"),
    ],
    ids=["no-title", "no-library", "no-instance"],
)
def test_create_collection_refuses_a_body_missing_a_key_field(db, body, code):
    resp = _client(db).post("/api/media/collections", json=body)
    assert (resp.status_code, resp.json()["error_code"], _collection_rows(db)) == (400, code, [])


@pytest.mark.parametrize(
    "body",
    [
        {"alternate_titles": "Matrix"},
        {"alternate_titles": ["Matrix", 7]},
        {"alternate_titles": [" "]},
        {"alternate_titles": ["Marvel", "&#32;"]},
        {"title": 7},
        {"title": "  "},
        {"title": "&#32;"},
        {"title": "\U0001F600"},
        {"library_name": ""},
        {"instance_name": {"name": "plex1"}},
        {"instance_name": " "},
        {"year": [2008]},
        {"year": True},
        {"tmdb_id": 2**63},
        {"imdb_id": 7},
    ],
    ids=[
        "string",
        "number-in-list",
        "blank",
        "entity-blank-alternate",
        "numeric-title",
        "blank-title",
        "entity-blank",
        "emoji-only",
        "blank-library",
        "object-instance",
        "blank-instance",
        "list-year",
        "bool-year",
        "huge-id",
        "numeric-imdb",
    ],
)
def test_create_collection_refuses_fields_of_the_wrong_shape(db, body):
    resp = _post_collection(_client(db), **body)
    assert (resp.status_code, resp.json()["error_code"], _collection_rows(db)) == (400, "INVALID_FIELDS", [])


@pytest.mark.parametrize(
    "body, row",
    [
        (
            {"title": "Star Wars Collection"},
            (
                "Star Wars Collection",
                "starwarscollection",
                '["Star Wars Collection", "Star Wars"]',
                '["starwarscollection", "starwars"]',
            ),
        ),
        (
            {"title": "Star Wars Collection", "alternate_titles": [" Star Wars "]},
            ("Star Wars Collection", "starwarscollection", '["Star Wars"]', '["starwars"]'),
        ),
    ],
    ids=["variants-regenerated", "variants-given"],
)
def test_update_collection_renames_in_place_and_rederives_its_titles(db, body, row):
    _plex_sync(db, ["The Matrix Collection"])
    cid = db.collection.get_by_title_and_instance("The Matrix Collection", "plex1", "Movies")["id"]
    resp = _client(db).put(f"/api/media/collections/{cid}", json=body)
    assert (resp.status_code, resp.json()["data"]["collection"]["id"], _collection_rows(db)) == (200, cid, [row])


def test_update_collection_clears_the_fields_it_is_sent_as_null(db):
    created = _post_collection(_client(db), year=2012, tmdb_id=86311, folder="Marvel")
    cid = created.json()["data"]["collection"]["id"]
    resp = _client(db).put(f"/api/media/collections/{cid}", json={"year": None, "tmdb_id": None, "folder": None})
    row = db.collection.get_by_id(cid)
    assert (resp.status_code, row["year"], row["tmdb_id"], row["folder"]) == (200, None, None, None)


class _ErrorLog(_StubLog):
    """Keeps error() lines; every other log call is a no-op."""

    def __init__(self):
        self.errors = []

    def error(self, msg, *_a, **_kw):
        self.errors.append(str(msg))


@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"title": ""}, 400, "INVALID_FIELDS"),
        ({"library_name": None}, 400, "INVALID_FIELDS"),
        ({"name": "Avengers"}, 400, "NO_FIELDS"),
        ({}, 400, "NO_FIELDS"),
        ({"title": "Marvel"}, 409, "COLLECTION_EXISTS"),
    ],
    ids=["blank-title", "null-library", "no-updatable-field", "empty-object", "taken-title"],
)
def test_update_collection_refuses_a_change_it_cannot_store(tmp_path, body, status, code):
    log = _ErrorLog()
    with ChubDB(log, db_path=str(tmp_path / "chub.db")) as db:
        _plex_sync(db, ["Marvel", "Matrix"])
        cid = db.collection.get_by_title_and_instance("Matrix", "plex1", "Movies")["id"]
        resp = _client(db).put(f"/api/media/collections/{cid}", json=body)
        titles = [title for title, *_ in _collection_rows(db)]
        assert (resp.status_code, resp.json()["error_code"], titles, log.errors) == (
            status,
            code,
            ["Marvel", "Matrix"],
            [],
        )


def test_update_collection_refuses_a_taken_title_in_no_library(db):
    for title in ("Marvel", "Matrix"):
        db.collection.upsert({"title": title, "normalized_title": title.lower(), "library_name": None}, "plex1")
    cid = db.collection.get_by_title_and_instance("Matrix", "plex1", None)["id"]
    resp = _client(db).put(f"/api/media/collections/{cid}", json={"title": "Marvel"})
    titles = [title for title, *_ in _collection_rows(db)]
    assert (resp.status_code, resp.json()["error_code"], titles) == (409, "COLLECTION_EXISTS", ["Marvel", "Matrix"])


def test_update_collection_answers_404_when_a_sync_removed_the_row_first(db, monkeypatch):
    _plex_sync(db, ["Marvel"])
    cid = db.collection.get_by_title_and_instance("Marvel", "plex1", "Movies")["id"]
    write = db.collection.update_row

    def sync_lands_first(id, record):
        _plex_sync(db, ["Avengers"])
        return write(id, record)

    monkeypatch.setattr(db.collection, "update_row", sync_lands_first)
    resp = _client(db).put(f"/api/media/collections/{cid}", json={"year": 2012})
    titles = [title for title, *_ in _collection_rows(db)]
    assert (resp.status_code, resp.json()["error_code"], titles) == (404, "COLLECTION_NOT_FOUND", ["Avengers"])
