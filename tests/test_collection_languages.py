"""A Plex library in another language: its collections find their English poster and TMDB link."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import requests

from backend.modules.asset_passes import AssetPasses
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util import tmdb
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector, plex_collections
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from tests.conftest import StubLogger

HARRY = ("Harry Potter Filmreihe", "Harry Potter Collection", 1241)
FUTURE = ("Zurück in die Zukunft Filmreihe", "Back to the Future Collection", 264)
PANEM = ("Die Tribute von Panem Filmreihe", "The Hunger Games Collection", 131635)
KNOWN = (HARRY, FUTURE, PANEM)


class _Answer:
    ok, status_code, headers = True, 200, {}

    def __init__(self, body):
        self.json = lambda: body


@pytest.fixture
def server(tmp_path, monkeypatch):
    """Plex and TMDB stubbed at their clients: ``sync()`` runs the real collections sync."""
    s = SimpleNamespace(
        titles=[], language="de-DE", kind="movie", asked=[], down=False, known=KNOWN
    )
    cfg = ChubConfig()
    cfg.tmdb.apikey = "k"
    cfg.instances.plex["plex1"] = InstanceDetail(
        url="http://plex:32400", api="t", enabled_libraries=["Filme"]
    )

    def get(_session, url, params=None, timeout=None):
        """TMDB finds a collection by either name, and gives its name in the language asked for."""
        s.asked.append((params.get("query") or url.partition("/3/")[2], params.get("language")))
        if s.down:
            raise requests.ConnectionError("no route")
        shown = 0 if params.get("language") == "de-DE" else 1
        if "query" in params:
            found = [c for c in s.known if params["query"] in c]
            return _Answer({"results": [{"id": c[2], "name": c[shown]} for c in found]})
        [found] = [c for c in KNOWN if url.endswith(f"/collection/{c[2]}")]
        return _Answer({"id": found[2], "name": found[shown]})

    def section(name):
        found = [
            SimpleNamespace(title=t, smart=False, minYear=None, ratingKey=i, guid=f"c://{i}")
            for i, t in enumerate(s.titles, 1)
        ]
        return SimpleNamespace(
            title=name, type=s.kind, language=s.language, search=lambda libtype: found
        )

    client = PlexClient.__new__(PlexClient)
    client.logger = StubLogger()
    client.plex = SimpleNamespace(
        library=SimpleNamespace(sections=lambda: [section("Filme")], section=section)
    )

    @contextmanager
    def plex_client(_manager, _config):
        yield client

    monkeypatch.setattr(tmdb.requests.Session, "get", get)
    monkeypatch.setattr(tmdb.TMDBClient, "BACKOFF_SECONDS", (0, 0))
    monkeypatch.setattr("backend.util.connector.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    monkeypatch.setattr(
        "backend.util.connector.ConnectionManager.get_plex_client", plex_client
    )

    def sync(*titles):
        s.titles, s.asked = titles, []
        s.log = StubLogger()
        connector = Connector(db=s.db, logger=s.log, instance_map={"plex": {"plex1": []}})
        [result] = connector.update_collections_database()
        assert (result.success, result.complete) == (True, True)
        return s.asked

    s.cfg, s.sync = cfg, sync
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as s.db:
        yield s


def _match(db, title, *posters):
    """What the real matcher finds for a cached collection; each poster outranks the ones before it."""
    for priority, name in enumerate(posters):
        db.poster.execute_query(
            "INSERT INTO poster_cache (asset_type, title, normalized_title, file, priority)"
            " VALUES ('collection', ?, ?, ?, ?)",
            (name, normalize_titles(name), f"{name}.jpg", priority),
        )
    [row] = [r for r in db.collection.get_all() if r["title"] == title]
    return PosterRenamerr.find_asset_candidate(dict(row), db, is_collection=True)


def _poster_for(db, title, *posters):
    return (_match(db, title, *posters)["candidate"] or {}).get("file")


@pytest.mark.parametrize(
    "stored, collection",
    [(HARRY[0], HARRY), ("Zuruck in die Zukunft Filmreihe", FUTURE), (PANEM[0], PANEM)],
    ids=["plain", "umlaut", "article"],
)
def test_a_german_collection_finds_its_english_poster_and_its_tmdb_link(server, stored, collection):
    german, english, tmdb_id = collection
    assert server.sync(german) == [(german, "de-DE"), (f"collection/{tmdb_id}", None)]

    log = StubLogger()
    tmdb.link_unmatched_collections(server.db, server.cfg.tmdb, log)

    assert _poster_for(server.db, stored, "Alien Collection", english) == f"{english}.jpg"
    assert list(tmdb.collection_links(server.db, server.cfg.tmdb).values()) == [tmdb_id]
    assert log.messages["info"] == ["TMDB collection found for 1 of 1 unmatched collection(s)"]
    assert len(server.asked) == 2  # the link step asked nothing more


@pytest.mark.parametrize("posters", [HARRY[:1], HARRY[:2]], ids=["alone", "beside-the-english"])
def test_the_german_poster_wins_and_needs_no_review(server, posters):
    server.sync(HARRY[0])

    found = _match(server.db, HARRY[0], *posters)

    assert found["candidate"]["file"] == f"{HARRY[0]}.jpg"
    assert found["conflicting"] is False
    assert [p["title"] for p in found["matched_candidates"]] == [HARRY[0]]


def test_the_next_sync_keeps_the_english_name_and_asks_nothing(server):
    server.sync(HARRY[0])

    assert server.sync(HARRY[0]) == []
    assert _poster_for(server.db, HARRY[0], HARRY[1]) == f"{HARRY[1]}.jpg"


def test_an_english_name_in_a_german_library_is_found_in_english(server):
    assert server.sync(HARRY[1])[:2] == [(HARRY[1], "de-DE"), (HARRY[1], None)]
    assert list(tmdb.collection_links(server.db, server.cfg.tmdb).values()) == [HARRY[2]]


def test_a_collection_tmdb_does_not_know_is_asked_for_once(server):
    assert server.sync("Meine Lieblingsfilme") == [
        ("Meine Lieblingsfilme", "de-DE"),
        ("Meine Lieblingsfilme", None),
    ]
    assert server.sync("Meine Lieblingsfilme") == []


@pytest.mark.parametrize(
    "language, kind, key",
    [("en-GB", "movie", "k"), ("xn", "movie", "k"), (None, "movie", "k"),
     ("de-DE", "show", "k"), ("de-DE", "movie", "")],
    ids=["english", "no-language", "unset", "shows", "no-key"],
)
def test_a_sync_asks_tmdb_only_for_films_in_another_language(server, language, kind, key):
    server.language, server.kind, server.cfg.tmdb.apikey = language, kind, key

    assert server.sync(HARRY[0]) == []
    assert [r["title"] for r in server.db.collection.get_all()] == [HARRY[0]]
    assert server.log.messages["warning"] == []
    assert not [line for line in server.log.messages["info"] if "TMDB" in line]


def test_a_tmdb_outage_stores_the_collections_and_the_next_sync_adds_the_name(server):
    server.down = True
    server.sync(HARRY[0])
    assert _poster_for(server.db, HARRY[0], HARRY[1]) is None

    server.down = False
    server.sync(HARRY[0])

    assert _poster_for(server.db, HARRY[0]) == f"{HARRY[1]}.jpg"


def _expire(db, *tables):
    for table in tables:
        db.collection.execute_query(f"UPDATE {table} SET cached_at='2020-01-01 00:00:00'")


@pytest.mark.parametrize(
    "expired",
    [("tmdb_id_cache", "tmdb_details_cache"), ("tmdb_details_cache",)],
    ids=["id-and-name", "name-only"],
)
def test_a_tmdb_outage_keeps_the_name_an_earlier_sync_stored(server, expired):
    server.sync(HARRY[0])
    _expire(server.db, *expired)
    server.down = True

    assert server.sync(HARRY[0])  # it did ask
    assert _poster_for(server.db, HARRY[0], HARRY[1]) == f"{HARRY[1]}.jpg"
    assert (
        "TMDB has an English name for 0 of 1 collection(s) in 'Filme'; "
        "no answer for 1, a name found earlier stays"
    ) in server.log.messages["info"]


def test_a_name_tmdb_no_longer_has_goes(server):
    server.sync(HARRY[0])
    _expire(server.db, "tmdb_id_cache")
    server.known = ()

    server.sync(HARRY[0])

    assert _poster_for(server.db, HARRY[0], HARRY[1]) is None


def test_poster_cleanarr_keeps_the_english_poster_while_the_collection_exists(server, tmp_path):
    server.sync(HARRY[0], FUTURE[0])
    assets = tmp_path / "assets"
    assets.mkdir()
    server.cfg.poster_renamerr.source_dirs = [str(assets)]
    kept, gone = (assets / f"{english}.jpg" for _, english, _ in (HARRY, FUTURE))
    for poster in (kept, gone):
        poster.write_bytes(b"x")
    server.titles = [HARRY[0]]  # the other one was deleted in Plex since the sync
    log = StubLogger()

    live = plex_collections(server.db, log, ["plex1"], "the asset check")
    found = AssetPasses(log)._run_orphan_pass(
        server.db, ["plex1"], [str(assets)], "remove", True, log, collections=live
    )

    assert (found["count"], kept.exists(), gone.exists()) == (1, True, False)


def test_a_broken_name_cache_warns_and_the_collections_are_still_stored(server):
    server.db.collection.execute_query("DROP TABLE tmdb_id_cache")

    server.sync(HARRY[0])

    assert [r["title"] for r in server.db.collection.get_all()] == [HARRY[0]]
    assert server.log.messages["warning"] == [
        "English names of Plex collections skipped: no such table: tmdb_id_cache"
    ]
