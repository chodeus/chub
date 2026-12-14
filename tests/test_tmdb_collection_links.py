"""Unmatched collections link to their TMDB collection: lookup, cache, prune, page."""

import types

import pytest

from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util import tmdb
from backend.util.config import TMDBConfig
from backend.util.database import ChubDB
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
    """TMDB as a table of search query -> response; records every query sent."""
    table = {}
    queries = []

    def get(_session, url, params=None, timeout=None):
        assert url.endswith("/search/collection"), url
        queries.append(params["query"])
        answer = table[params["query"]]
        return answer.pop(0) if isinstance(answer, list) else answer

    monkeypatch.setattr(tmdb.requests.Session, "get", get)
    monkeypatch.setattr(tmdb.TMDBClient, "BACKOFF_SECONDS", (0, 0))
    return types.SimpleNamespace(table=table, queries=queries)


def _found(*names_ids):
    return _Resp(200, {"results": [{"id": i, "name": n} for n, i in names_ids]})


@pytest.fixture
def db(tmp_path):
    d = ChubDB(logger=StubLogger(), db_path=str(tmp_path / "c.db"), quiet=True)
    d.__enter__()
    d._ensure_schema_initialized()
    yield d
    d.__exit__(None, None, None)


def _library(db, library, asset_type):
    db.plex.upsert(
        {
            "plex_id": f"{library}-1",
            "instance_name": "plex",
            "asset_type": asset_type,
            "library_name": library,
            "title": "Some item",
            "normalized_title": "someitem",
            "year": 2020,
            "guids": "{}",
            "labels": "[]",
            "season_number": None,
        }
    )


def _collection(db, title, library="Films", matched=0, ignored=0):
    db.collection.upsert({"title": title, "library_name": library}, "plex")
    where = "WHERE title=? AND library_name=?"
    db.collection.execute_query(
        f"UPDATE collections_cache SET matched=?, ignored=? {where}",
        (matched, ignored, title, library),
    )
    return db.collection.execute_query(
        f"SELECT id FROM collections_cache {where}", (title, library), fetch_one=True
    )["id"]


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
        ("Alien", [("Alien", 1), ("Alien Collection", 2)], None),
        ("Alien", [], None),
    ],
    ids=["exact-any-case", "plus-collection", "no-name-fits", "two-fit", "no-results"],
)
def test_pick_is_the_one_exact_name(db, http, title, results, expected):
    http.table[title] = _found(*results)
    assert _client(db).find_collection_id(title) == expected
    assert _cached(db) == {title.casefold(): expected}
    assert _client(db).find_collection_id(title) == expected
    assert http.queries == [title]  # the second client read the cache


@pytest.mark.parametrize(
    "answer",
    [_Resp(503), None, _Resp(200, ["not", "a", "dict"])],
    ids=["server-error", "unreachable", "bad-shape"],
)
def test_transient_failure_is_not_cached(db, http, monkeypatch, answer):
    if answer is None:

        def down(*_a, **_k):
            raise tmdb.requests.ConnectionError("down")

        monkeypatch.setattr(tmdb.requests.Session, "get", down)
    else:
        http.table["Alien"] = answer
    assert _client(db).find_collection_id("Alien") is None
    assert _cached(db) == {}


def test_run_looks_up_unmatched_movie_collections_only(db, http):
    _library(db, "Films", "movie")
    _library(db, "TV", "show")
    alien = _collection(db, "Alien")
    _collection(db, "Star Trek", library="TV")
    _collection(db, "Matched One", matched=1)
    _collection(db, "Hidden One", ignored=1)
    http.table["Alien"] = _found(("Alien Collection", 8091))
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert http.queries == ["Alien"]
    assert _cached(db) == {"alien": 8091}
    assert log.messages["info"] == [
        "TMDB collection found for 1 of 1 unmatched collection(s)"
    ]
    assert tmdb.collection_links(db, KEY) == {alien: 8091}


def test_run_without_unmatched_collections_stays_quiet(db, http):
    _library(db, "Films", "movie")
    _collection(db, "Alien", matched=1)
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert http.queries == []
    assert log.messages["info"] == []


def test_tmdb_outage_stops_the_lookups_and_caches_nothing(db, monkeypatch):
    def down(*_a, **_k):
        raise tmdb.requests.ConnectionError("down")

    monkeypatch.setattr(tmdb.requests.Session, "get", down)
    monkeypatch.setattr(tmdb.TMDBClient, "BACKOFF_SECONDS", (0, 0))
    _library(db, "Films", "movie")
    for n in range(tmdb.TMDBClient.BREAKER_THRESHOLD):
        _collection(db, f"Saga {n}")
    log = StubLogger()

    tmdb.link_unmatched_collections(db, KEY, log)

    assert _cached(db) == {}
    assert log.messages["warning"][-1].startswith(
        "TMDB collection links stopped early (couldn't reach TMDB"
    )
    assert log.messages["warning"][-1].endswith("the rest retry on the next run.")


def test_run_drops_names_no_longer_unmatched_and_keeps_other_lookups(db, http):
    _library(db, "Films", "movie")
    _collection(db, "Alien")
    db.tmdb_id_cache.put("renamed away", tmdb.COLLECTION_SOURCE, "collection", 5)
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 8091)
    db.tmdb_id_cache.put("tt0078748", "imdb_id", "movie", 348)

    tmdb.link_unmatched_collections(db, KEY, StubLogger())

    assert _cached(db) == {"alien": 8091}
    assert http.queries == []  # fresh row: no lookup
    assert db.tmdb_id_cache.get("tt0078748", "imdb_id", "movie", 60) == (True, 348)


def test_matched_collection_leaves_the_cache_without_a_key(db, http):
    _library(db, "Films", "movie")
    _collection(db, "Alien", matched=1)
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 8091)

    tmdb.link_unmatched_collections(db, TMDBConfig(), StubLogger())

    assert _cached(db) == {}
    assert http.queries == []


def test_expired_link_is_looked_up_again_and_hidden_until_then(db, http):
    _library(db, "Films", "movie")
    alien = _collection(db, "Alien")
    db.tmdb_id_cache.put("alien", tmdb.COLLECTION_SOURCE, "collection", 1)
    db.tmdb_id_cache.execute_query(
        "UPDATE tmdb_id_cache SET cached_at='2020-01-01 00:00:00'"
    )
    assert tmdb.collection_links(db, KEY) == {}

    http.table["Alien"] = _found(("Alien Collection", 8091))
    tmdb.link_unmatched_collections(db, KEY, StubLogger())

    assert tmdb.collection_links(db, KEY) == {alien: 8091}


def test_page_rows_carry_the_link_apart_from_tmdb_id(db):
    _library(db, "Films", "movie")
    _library(db, "TV", "show")
    alien = _collection(db, "Alien")
    trek = _collection(db, "Alien", library="TV")  # same name, TV library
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
    _library(db, "Films", "movie")
    _collection(db, "Alien")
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
