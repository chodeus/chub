"""Unmatched collections link to their TMDB collection: lookup, cache, prune, page."""

import types

import pytest
import requests

from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util import tmdb
from backend.util.config import TMDBConfig
from backend.util.database import ChubDB
from backend.util.plex import PlexClient
from tests.conftest import StubLogger

KEY = TMDBConfig(apikey="k")


class _Resp:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.headers = {}

    def json(self):
        return self._payload


@pytest.fixture
def http(monkeypatch):
    """TMDB as tables of search query and collection id -> answer; logs each ask."""
    table = {}
    parts = {}
    queries = []

    def get(_session, url, params=None, timeout=None):
        if url.endswith("/search/collection"):
            queries.append(params["query"])
            answer = table[params["query"]]
        else:
            base, _, collection_id = url.rpartition("/")
            assert base.endswith("/collection"), url
            queries.append(int(collection_id))
            answer = parts[int(collection_id)]
        answer = answer.pop(0) if isinstance(answer, list) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(tmdb.requests.Session, "get", get)
    monkeypatch.setattr(tmdb.TMDBClient, "BACKOFF_SECONDS", (0, 0))
    return types.SimpleNamespace(table=table, parts=parts, queries=queries)


def _found(*names_ids):
    return _Resp(200, {"results": [{"id": i, "name": n} for n, i in names_ids]})


def _holding(*movie_ids):
    """GET /collection/{id}: a collection whose parts are these movies."""
    return _Resp(200, {"id": 1, "parts": [{"id": m, "title": "x"} for m in movie_ids]})


def _movies(db, instance, *tmdb_ids):
    """Cache one instance's movies through the real media_cache writer."""
    for tmdb_id in tmdb_ids:
        item = {"title": f"Movie {tmdb_id}", "year": 2001, "tmdb_id": tmdb_id}
        db.media.upsert(item, "movie", "radarr", instance)


@pytest.fixture
def db(tmp_path):
    d = ChubDB(logger=StubLogger(), db_path=str(tmp_path / "c.db"), quiet=True)
    d.__enter__()
    d._ensure_schema_initialized()
    yield d
    d.__exit__(None, None, None)


def _sync(db, library, kind, *titles):
    """Cache a Plex library's collections: the real reader, then the real sync."""
    client = object.__new__(PlexClient)
    client.logger = StubLogger()
    found = [
        types.SimpleNamespace(
            title=t, smart=False, minYear=None, ratingKey=i, guid=f"c://{i}"
        )
        for i, t in enumerate(titles, 1)
    ]
    section = types.SimpleNamespace(
        title=library, type=kind, language="en-US", search=lambda libtype: found
    )
    rows = client.section_collections(section, library, include_smart=True)
    db.collection.sync_collections_cache("plex", library, rows, StubLogger())
    cached = db.collection.execute_query(
        "SELECT id, title FROM collections_cache WHERE library_name=?",
        (library,),
        fetch_all=True,
    )
    return {r["title"]: r["id"] for r in cached}


def _matched(db, row_id):
    db.collection.execute_query(
        "UPDATE collections_cache SET matched=1 WHERE id=?", (row_id,)
    )


def _cached(db):
    rows = db.tmdb_id_cache.execute_query(
        "SELECT external_id, tmdb_id FROM tmdb_id_cache WHERE source=?",
        (tmdb.COLLECTION_SOURCE,),
        fetch_all=True,
    )
    return {r["external_id"]: r["tmdb_id"] for r in rows}


def _client(db):
    return tmdb.TMDBClient(KEY, db, StubLogger())


@pytest.mark.parametrize(
    "title, results, expected",
    [
        ("Alien Collection", [("alien collection", 8091)], 8091),
        ("Alien", [("Alien Collection", 8091), ("Aliens vs Predator", 115762)], 8091),
        ("Alien", [("Alien Anthology", 1)], None),
        ("Alien", [], None),
    ],
    ids=["exact-any-case", "plus-collection", "no-name-fits", "no-results"],
)
def test_pick_is_the_one_exact_name(db, http, title, results, expected):
    http.table[title] = _found(*results)
    assert _client(db).find_collection_id(title) == expected
    assert _cached(db) == {tmdb.collection_key(title): expected}
    assert _client(db).find_collection_id(title) == expected
    assert http.queries == [title]  # the second client read the cache


@pytest.mark.parametrize(
    "answer",
    [
        _Resp(503),
        None,
        _Resp(200, ["not", "a", "dict"]),
        _Resp(200, {"page": 1}),
        "not-json",
    ],
    ids=["server-error", "unreachable", "bad-shape", "no-results-key", "not-json"],
)
def test_transient_failure_is_not_cached(db, http, monkeypatch, answer):
    if answer is None:

        def down(*_a, **_k):
            raise tmdb.requests.ConnectionError("down")

        monkeypatch.setattr(tmdb.requests.Session, "get", down)
    elif answer == "not-json":  # a proxy's HTML page, as a real Response
        page = requests.Response()
        page.status_code, page._content = 200, b"<html>gateway</html>"
        http.table["Alien"] = page
    else:
        http.table["Alien"] = answer
    assert _client(db).find_collection_id("Alien") is None
    assert _cached(db) == {}


def test_run_looks_up_unmatched_movie_collections_only(db, http):
    films = _sync(db, "Films", "movie", "Alien", "Matched One", "Hidden One")
    _sync(db, "TV", "show", "Star Trek")
    _matched(db, films["Matched One"])
    db.collection.set_ignored(films["Hidden One"], True)
    http.table["Alien"] = _found(("Alien Collection", 8091))
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert http.queries == ["Alien"]
    assert _cached(db) == {"alien": 8091}
    assert log.messages["info"] == [
        "TMDB collection found for 1 of 1 unmatched collection(s)"
    ]
    assert tmdb.collection_links(db, KEY) == {films["Alien"]: 8091}


def test_rows_cached_before_the_library_type_get_it_at_the_next_sync(db, http):
    db.collection.upsert({"title": "Alien", "library_name": "Films"}, "plex")
    assert db.collection.unmatched_in_movie_libraries() == []

    alien = _sync(db, "Films", "movie", "Alien")["Alien"]

    assert db.collection.unmatched_in_movie_libraries() == [
        {"id": alien, "title": "Alien", "library_language": "en-US"}
    ]


def test_one_title_in_two_libraries_is_one_lookup_and_two_links(db, http):
    films = _sync(db, "Films", "movie", "Alien")
    uhd = _sync(db, "4K Films", "movie", "ALIEN")
    http.table["Alien"] = _found(("Alien Collection", 8091))
    http.table["ALIEN"] = _found(("Alien Collection", 8091))
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert len(http.queries) == 1
    assert log.messages["info"] == [
        "TMDB collection found for 2 of 2 unmatched collection(s)"
    ]
    assert tmdb.collection_links(db, KEY) == {
        films["Alien"]: 8091,
        uhd["ALIEN"]: 8091,
    }


def test_a_name_in_another_unicode_form_still_fits(db, http):
    nfd = "Ame\u0301lie"
    http.table[nfd] = _found(("Am\u00e9lie Collection", 777))
    assert _client(db).find_collection_id(nfd) == 777


def test_run_without_unmatched_collections_stays_quiet(db, http):
    _matched(db, _sync(db, "Films", "movie", "Alien")["Alien"])
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert http.queries == []
    assert log.messages["info"] == []


def test_tmdb_outage_stops_the_lookups_and_caches_nothing(db, monkeypatch):
    def down(*_a, **_k):
        raise tmdb.requests.ConnectionError("down")

    monkeypatch.setattr(tmdb.requests.Session, "get", down)
    monkeypatch.setattr(tmdb.TMDBClient, "BACKOFF_SECONDS", (0, 0))
    _sync(
        db,
        "Films",
        "movie",
        *(f"Saga {n}" for n in range(tmdb.TMDBClient.BREAKER_THRESHOLD)),
    )
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert _cached(db) == {}
    assert log.messages["warning"][-1].startswith(
        "TMDB collection links stopped early (couldn't reach TMDB"
    )
    assert log.messages["warning"][-1].endswith("the rest retry on the next run.")


def test_run_drops_names_no_longer_unmatched_and_keeps_other_lookups(db, http):
    _sync(db, "Films", "movie", "Alien")
    db.tmdb_id_cache.put("renamed away", tmdb.COLLECTION_SOURCE, "collection", 5)
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 8091)
    db.tmdb_id_cache.put("tt0078748", "imdb_id", "movie", 348)

    tmdb.link_unmatched_collections(db, KEY, StubLogger())

    assert _cached(db) == {"alien": 8091}
    assert http.queries == []  # fresh row: no lookup
    assert db.tmdb_id_cache.get("tt0078748", "imdb_id", "movie", 60) == (True, 348)


def test_without_a_key_an_unmatched_link_stays_and_nothing_is_asked(db, http):
    _sync(db, "Films", "movie", "Alien")
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 8091)
    log = StubLogger()

    tmdb.link_unmatched_collections(db, TMDBConfig(), log)

    assert (http.queries, log.messages["info"]) == ([], [])
    assert _cached(db) == {"alien": 8091}


def test_matched_collection_leaves_the_cache_without_a_key(db, http):
    _matched(db, _sync(db, "Films", "movie", "Alien")["Alien"])
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 8091)

    tmdb.link_unmatched_collections(db, TMDBConfig(), StubLogger())

    assert _cached(db) == {}
    assert http.queries == []


def test_expired_link_is_looked_up_again_and_hidden_until_then(db, http):
    alien = _sync(db, "Films", "movie", "Alien")["Alien"]
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 1)
    db.tmdb_id_cache.execute_query(
        "UPDATE tmdb_id_cache SET cached_at='2020-01-01 00:00:00'"
    )
    assert tmdb.collection_links(db, KEY) == {}

    http.table["Alien"] = _found(("Alien Collection", 8091))
    tmdb.link_unmatched_collections(db, KEY, StubLogger())

    assert tmdb.collection_links(db, KEY) == {alien: 8091}


def test_page_rows_carry_the_link_apart_from_tmdb_id(db):
    alien = _sync(db, "Films", "movie", "Alien")["Alien"]
    trek = _sync(db, "TV", "show", "Alien")["Alien"]  # same name, TV library
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 8091)
    page = UnmatchedAssets.__new__(UnmatchedAssets)
    page.full_config = types.SimpleNamespace(tmdb=KEY)

    page.fetch_data(db)
    unmatched, _, _ = page.group_assets()

    rows = {r["id"]: r for r in unmatched["collections"]}
    assert rows[alien]["tmdb_collection_id"] == 8091
    assert rows[trek]["tmdb_collection_id"] is None
    assert rows[alien]["tmdb_id"] is None


def _renamerr(monkeypatch, cfg):
    from backend.modules.poster_renamerr import PosterRenamerr

    monkeypatch.setattr(
        "backend.util.config.load_config", lambda: types.SimpleNamespace(tmdb=cfg)
    )
    run = PosterRenamerr.__new__(PosterRenamerr)
    run.logger = StubLogger()
    return run


def test_run_step_links_collections(db, http, monkeypatch):
    _sync(db, "Films", "movie", "Alien")
    http.table["Alien"] = _found(("Alien Collection", 8091))
    run = _renamerr(monkeypatch, KEY)

    run._link_tmdb_collections(db)

    assert _cached(db) == {"alien": 8091}
    assert run.logger.messages["warning"] == []


def test_run_step_failure_warns_and_never_aborts(db, http, monkeypatch):
    db.collection.execute_query("DROP TABLE collections_cache")
    run = _renamerr(monkeypatch, KEY)

    run._link_tmdb_collections(db)

    [warning] = run.logger.messages["warning"]
    assert warning.startswith("TMDB collection links skipped: no such table")


def test_same_named_collections_link_the_one_holding_your_movies(db, http):
    """Two TMDB collections share the name: the one with more cached movies wins."""
    films = _sync(db, "Films", "movie", "Night Watch")
    _movies(db, "radarr", 501, 502)
    _movies(db, "radarr4k", 601)
    http.table["Night Watch"] = _found(
        ("Night Watch Collection", 70), ("Night Watch Collection", 80)
    )
    http.parts[70] = _holding(601, 602)
    http.parts[80] = _holding(501, 502, 503)
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert tmdb.collection_links(db, KEY) == {films["Night Watch"]: 80}
    assert _cached(db) == {"night watch": 80}
    assert http.queries == ["Night Watch", 70, 80]
    assert log.messages["info"] == [
        "TMDB collection found for 1 of 1 unmatched collection(s)"
    ]


@pytest.mark.parametrize(
    "first, second",
    [((501,), (502,)), ((900,), (901,))],
    ids=["even", "none-held"],
)
def test_same_named_collections_with_no_clear_owner_stay_unlinked(
    db, http, first, second
):
    _sync(db, "Films", "movie", "Night Watch")
    _movies(db, "radarr", 501, 502)
    http.table["Night Watch"] = _found(
        ("Night Watch", 70), ("Night Watch Collection", 80)
    )
    http.parts[70] = _holding(*first)
    http.parts[80] = _holding(*second)

    first_run = _client(db).find_collection_id("Night Watch")

    assert first_run is None
    assert _cached(db) == {}  # a movie added later may settle it

    second_run = _client(db).find_collection_id("Night Watch")

    assert second_run is None
    assert http.queries == ["Night Watch", 70, 80] * 2


@pytest.mark.parametrize(
    "failure",
    [
        [_Resp(503)] * 3,
        [tmdb.requests.ConnectionError("down")] * 3,
        [_Resp(200, {"id": 70})],
    ],
    ids=["server-error", "unreachable", "no-parts-list"],
)
def test_a_failed_collection_read_is_asked_again_next_run(db, http, failure):
    films = _sync(db, "Films", "movie", "Night Watch")
    _movies(db, "radarr", 501)
    http.table["Night Watch"] = _found(
        ("Night Watch Collection", 70), ("Night Watch Collection", 80)
    )
    http.parts[70] = failure + [_holding(900)]
    http.parts[80] = _holding(501)

    tmdb.link_unmatched_collections(db, KEY, StubLogger())
    assert (_cached(db), tmdb.collection_links(db, KEY)) == ({}, {})

    tmdb.link_unmatched_collections(db, KEY, StubLogger())
    assert tmdb.collection_links(db, KEY) == {films["Night Watch"]: 80}


def test_a_collection_tmdb_no_longer_has_holds_nothing(db, http):
    _sync(db, "Films", "movie", "Night Watch")
    _movies(db, "radarr", 501)
    http.table["Night Watch"] = _found(
        ("Night Watch Collection", 70), ("Night Watch Collection", 80)
    )
    http.parts[70] = _Resp(404)
    http.parts[80] = _holding(501)

    found = _client(db).find_collection_id("Night Watch")

    assert found == 80


def test_the_upgrade_drops_collection_names_cached_as_misses(tmp_path):
    """The one-shot migration drops cached collection misses and nothing else."""
    import sqlite3

    from backend.util.database.schema import SchemaManager

    conn = sqlite3.connect(str(tmp_path / "old.db"))
    SchemaManager.init_database(conn)
    for external_id, source, media_type, tmdb_id in [
        ("night watch", tmdb.COLLECTION_SOURCE, tmdb.COLLECTION_TYPE, None),
        ("alien", tmdb.COLLECTION_SOURCE, tmdb.COLLECTION_TYPE, 8091),
        ("tt0000001", "imdb_id", "movie", None),
    ]:
        conn.execute(
            "INSERT INTO tmdb_id_cache (external_id, source, media_type, tmdb_id,"
            " cached_at) VALUES (?, ?, ?, ?, '2026-12-01 00:00:00')",
            (external_id, source, media_type, tmdb_id),
        )
    conn.execute(
        "DELETE FROM schema_migrations"
        " WHERE name = '20261217_retry_collection_name_misses'"
    )
    conn.commit()

    SchemaManager.init_database(conn)

    left = conn.execute(
        "SELECT external_id, tmdb_id FROM tmdb_id_cache ORDER BY external_id"
    ).fetchall()
    conn.close()
    assert left == [("alien", 8091), ("tt0000001", None)]
