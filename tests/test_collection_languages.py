"""A Plex library in another language: its collections find their English poster and TMDB link."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import requests

from backend.modules.poster_renamerr import PosterRenamerr
from backend.util import tmdb
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from tests.conftest import StubLogger

HARRY = ("Harry Potter Filmreihe", "Harry Potter Collection", 1241)
FUTURE = ("Zurück in die Zukunft Filmreihe", "Back to the Future Collection", 264)


class _Answer:
    ok, status_code, headers = True, 200, {}

    def __init__(self, body):
        self.json = lambda: body


@pytest.fixture
def server(tmp_path, monkeypatch):
    """Plex and TMDB stubbed at their clients: ``sync()`` runs the real collections sync."""
    s = SimpleNamespace(titles=[], language="de-DE", kind="movie", asked=[], down=False)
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
            found = [c for c in (HARRY, FUTURE) if params["query"] in c]
            return _Answer({"results": [{"id": c[2], "name": c[shown]} for c in found]})
        [found] = [c for c in (HARRY, FUTURE) if url.endswith(f"/collection/{c[2]}")]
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
        library=SimpleNamespace(sections=lambda: [SimpleNamespace(title="Filme")], section=section)
    )

    @contextmanager
    def plex_client(_config):
        yield client

    monkeypatch.setattr(tmdb.requests.Session, "get", get)
    monkeypatch.setattr(tmdb.TMDBClient, "BACKOFF_SECONDS", (0, 0))
    monkeypatch.setattr("backend.util.connector.load_config", lambda: cfg)

    def sync(*titles):
        s.titles, s.asked = titles, []
        s.log = StubLogger()
        connector = Connector(db=s.db, logger=s.log, instance_map={"plex": {"plex1": []}})
        connector.connection_manager = SimpleNamespace(get_plex_client=plex_client)
        [result] = connector.update_collections_database()
        assert (result.success, result.complete) == (True, True)
        return s.asked

    s.cfg, s.sync = cfg, sync
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as s.db:
        yield s


def _poster_for(db, title, *posters):
    """The poster file the real matcher gives a cached collection."""
    for name in posters:
        db.poster.execute_query(
            "INSERT INTO poster_cache (asset_type, title, normalized_title, file, priority)"
            " VALUES ('collection', ?, ?, ?, 0)",
            (name, normalize_titles(name), f"{name}.jpg"),
        )
    [row] = [r for r in db.collection.get_all() if r["title"] == title]
    found = PosterRenamerr.find_asset_candidate(dict(row), db, is_collection=True)
    return (found["candidate"] or {}).get("file")


@pytest.mark.parametrize(
    "stored, collection",
    [("Harry Potter Filmreihe", HARRY), ("Zuruck in die Zukunft Filmreihe", FUTURE)],
    ids=["plain", "umlaut"],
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


def test_the_german_poster_still_fits(server):
    server.sync(HARRY[0])

    assert _poster_for(server.db, HARRY[0], HARRY[0]) == f"{HARRY[0]}.jpg"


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


def test_a_broken_name_cache_warns_and_the_collections_are_still_stored(server):
    server.db.collection.execute_query("DROP TABLE tmdb_id_cache")

    server.sync(HARRY[0])

    assert [r["title"] for r in server.db.collection.get_all()] == [HARRY[0]]
    assert server.log.messages["warning"] == [
        "English names of Plex collections skipped: no such table: tmdb_id_cache"
    ]
