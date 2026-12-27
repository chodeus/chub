"""A Plex library in another language: its collections find their English poster and TMDB link."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import requests

from backend.modules.asset_passes import AssetPasses
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util import tmdb
from backend.util.config import ChubConfig, InstanceDetail, PlexScope
from backend.util.connector import Connector, plex_collections
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from tests.conftest import StubLogger

HARRY = ("Harry Potter Filmreihe", "Harry Potter Collection", 1241)
FUTURE = ("Zurück in die Zukunft Filmreihe", "Back to the Future Collection", 264)
PANEM = ("Die Tribute von Panem Filmreihe", "The Hunger Games Collection", 131635)
TOM = ("Tom & Jérôme Filmreihe", "Tom & Jerome Collection", 7)
KNOWN = (HARRY, FUTURE, PANEM, TOM)


class _Answer:
    headers = {}

    def __init__(self, body, status=200):
        self.ok, self.status_code, self.json = status == 200, status, lambda: body


@pytest.fixture
def server(tmp_path, monkeypatch):
    """Plex and TMDB stubbed at their clients: ``sync()`` runs the real collections sync."""
    s = SimpleNamespace(
        titles=[], language="de-DE", kind="movie", asked=[], down=False, known=KNOWN
    )
    s.status, s.garbled = 200, None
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
        if s.status != 200 or s.garbled == s.asked[-1][0]:
            return _Answer(None, s.status)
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
        library=SimpleNamespace(
            sections=lambda: [section("Filme"), section("Kinder")], section=section
        )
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

    def sync(*titles, servers=("plex1",)):
        s.titles, s.asked = titles, []
        s.log = StubLogger()
        connector = Connector(
            db=s.db, logger=s.log, instance_map={"plex": {name: [] for name in servers}}
        )
        results = connector.update_collections_database()
        assert [(r.success, r.complete) for r in results] == [(True, True)] * len(servers)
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
    asked = server.sync(german)
    log = StubLogger()
    tmdb.link_unmatched_collections(server.db, server.cfg.tmdb, log)

    poster = _poster_for(server.db, stored, "Alien Collection", english)
    assert poster == f"{english}.jpg"
    assert list(tmdb.collection_links(server.db, server.cfg.tmdb).values()) == [tmdb_id]
    assert log.messages["info"] == ["TMDB collection found for 1 of 1 unmatched collection(s)"]
    assert server.asked == asked == [(german, "de-DE"), (f"collection/{tmdb_id}", None)]


@pytest.mark.parametrize("posters", [HARRY[:1], HARRY[:2]], ids=["alone", "beside-the-english"])
def test_the_german_poster_wins_and_needs_no_review(server, posters):
    server.sync(HARRY[0])

    found = _match(server.db, HARRY[0], *posters)

    assert found["candidate"]["file"] == f"{HARRY[0]}.jpg"
    assert found["conflicting"] is False
    assert [p["title"] for p in found["matched_candidates"]] == [HARRY[0]]


def test_a_collection_plex_names_with_an_html_entity_is_looked_up_without_it(server):
    asked = server.sync("Tom &amp; Jérôme Filmreihe")

    assert asked[0] == (TOM[0], "de-DE")
    assert list(tmdb.collection_links(server.db, server.cfg.tmdb).values()) == [TOM[2]]


def test_the_next_sync_keeps_the_english_name_and_asks_nothing(server):
    server.sync(HARRY[0])

    asked = server.sync(HARRY[0])
    poster = _poster_for(server.db, HARRY[0], HARRY[1])

    assert (asked, poster) == ([], f"{HARRY[1]}.jpg")


def test_an_english_name_in_a_german_library_is_found_in_english(server):
    asked = server.sync(HARRY[1])

    assert asked[:2] == [(HARRY[1], "de-DE"), (HARRY[1], None)]
    assert list(tmdb.collection_links(server.db, server.cfg.tmdb).values()) == [HARRY[2]]


def test_a_collection_tmdb_does_not_know_is_not_asked_for_at_the_next_sync(server):
    first = server.sync("Meine Lieblingsfilme")
    second = server.sync("Meine Lieblingsfilme")

    assert first == [("Meine Lieblingsfilme", "de-DE"), ("Meine Lieblingsfilme", None)]
    assert second == []


@pytest.mark.parametrize(
    "language, kind, key",
    [("en-GB", "movie", "k"), ("xn", "movie", "k"), (None, "movie", "k"),
     ("de-DE", "show", "k"), ("de-DE", "movie", "")],
    ids=["english", "no-language", "unset", "shows", "no-key"],
)
def test_a_sync_asks_tmdb_only_for_films_in_another_language(server, language, kind, key):
    server.language, server.kind, server.cfg.tmdb.apikey = language, kind, key

    asked = server.sync(HARRY[0])

    assert asked == []
    assert [r["title"] for r in server.db.collection.get_all()] == [HARRY[0]]
    assert server.log.messages["warning"] == []
    assert not [line for line in server.log.messages["info"] if "TMDB" in line]


def test_a_tmdb_outage_stores_the_collections_and_the_next_sync_adds_the_name(server):
    server.down = True
    server.sync(HARRY[0])
    during = _poster_for(server.db, HARRY[0], HARRY[1])

    server.down = False
    server.sync(HARRY[0])
    after = _poster_for(server.db, HARRY[0])

    assert (during, after) == (None, f"{HARRY[1]}.jpg")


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

    asked = server.sync(HARRY[0])
    poster = _poster_for(server.db, HARRY[0], HARRY[1])

    assert (bool(asked), poster) == (True, f"{HARRY[1]}.jpg")
    line = "English TMDB name found for 0 of 1 collection(s) in 'Filme'"
    assert line in server.log.messages["info"]


@pytest.mark.parametrize(
    "tables",
    [("tmdb_id_cache", "tmdb_details_cache"), ("tmdb_details_cache",)],
    ids=["id-and-name", "name-only"],
)
def test_a_refused_key_keeps_the_names_of_every_server(server, tables):
    server.cfg.instances.plex["plex2"] = server.cfg.instances.plex["plex1"].model_copy(
        update={"enabled_libraries": ["Kinder"]}
    )
    server.sync(HARRY[0], servers=("plex1", "plex2"))
    _expire(server.db, *tables)
    server.status = 401

    server.sync(HARRY[0], servers=("plex1", "plex2"))

    held = {r["instance_name"]: HARRY[1] in r["alternate_titles"] for r in server.db.collection.get_all()}
    assert held == {"plex1": True, "plex2": True}
    assert not [line for line in server.log.messages["info"] if "TMDB name" in line]


def test_a_key_taken_out_keeps_the_name(server):
    server.sync(HARRY[0])
    server.cfg.tmdb.apikey = ""

    asked = server.sync(HARRY[0])
    poster = _poster_for(server.db, HARRY[0], HARRY[1])

    assert (asked, poster) == ([], f"{HARRY[1]}.jpg")


def test_an_answer_that_is_no_object_costs_only_its_own_collection(server):
    server.garbled = f"collection/{FUTURE[2]}"
    server.sync(HARRY[0], FUTURE[0])

    harry = _poster_for(server.db, HARRY[0], HARRY[1], FUTURE[1])
    future = _poster_for(server.db, "Zuruck in die Zukunft Filmreihe")

    assert (harry, future) == (f"{HARRY[1]}.jpg", None)
    assert server.log.messages["warning"] == []


def test_a_name_tmdb_no_longer_has_goes(server):
    server.sync(HARRY[0])
    _expire(server.db, "tmdb_id_cache")
    server.known = ()

    server.sync(HARRY[0])
    poster = _poster_for(server.db, HARRY[0], HARRY[1])

    assert poster is None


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


def test_poster_cleanarr_drops_the_english_poster_when_only_a_namesake_elsewhere_is_left(server, tmp_path):
    server.sync(HARRY[0])
    poster = tmp_path / "assets" / f"{HARRY[1]}.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"x")
    server.cfg.poster_renamerr.source_dirs = [str(poster.parent)]
    namesake = {"title": HARRY[0], "normalized_title": normalize_titles(HARRY[0]), "library_name": "Kinder"}
    server.db.collection.upsert(namesake, "plex1")
    live = [r for r in server.db.collection.get_all() if r["library_name"] == "Kinder"]
    log = StubLogger()

    found = AssetPasses(log)._run_orphan_pass(
        server.db, ["plex1"], [str(poster.parent)], "remove", True, log, collections=live
    )

    assert (len(live), found["count"], poster.exists()) == (1, 1, False)


def test_a_broken_name_cache_warns_and_the_stored_name_stays(server):
    server.sync(HARRY[0])
    server.db.collection.execute_query("DROP TABLE tmdb_id_cache")

    server.sync(HARRY[0])
    poster = _poster_for(server.db, HARRY[0], HARRY[1])

    assert poster == f"{HARRY[1]}.jpg"
    assert server.log.messages["warning"] == [
        "English TMDB names of the collections in 'Filme' not read: no such table: tmdb_id_cache"
    ]


@pytest.fixture
def staged(server, tmp_path, monkeypatch):
    """``run(action, own=..., drive=...)``: the real Poster Renamerr run; what the asset folder then shows."""
    folders = {name: tmp_path / name for name in ("own", "drive", "assets")}
    for folder in folders.values():
        folder.mkdir()
    server.titles = [HARRY[0]]
    cfg = server.cfg.poster_renamerr
    cfg.source_dirs = [str(folders["own"]), str(folders["drive"])]  # the last one wins
    cfg.destination_dir, cfg.asset_folders = str(folders["assets"]), True
    cfg.plex_scope = [PlexScope(instance="plex1", library_names=["Filme"], match_collections=True)]
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: server.cfg)
    monkeypatch.setattr(
        "backend.modules.poster_renamerr.ChubDB",
        lambda *a, **k: ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")),
    )

    def run(action, **new):
        for name, title in new.items():
            (folders[name] / f"{title}.jpg").write_text(title)
        cfg.action_type = action
        PosterRenamerr(logger=StubLogger()).run()
        return (folders["assets"] / HARRY[0] / "poster.jpg").read_text()

    run.own = folders["own"]
    return run


def test_a_moved_german_poster_stays_when_an_english_one_outranks_it(staged):
    first = staged("move", own=HARRY[0])
    left_in_source = list(staged.own.iterdir())
    second = staged("move", drive=HARRY[1])

    assert (first, left_in_source, second) == (HARRY[0], [], HARRY[0])


def test_a_german_poster_whose_source_is_gone_stays_beside_an_english_one(staged):
    staged("copy", own=HARRY[0])
    (staged.own / f"{HARRY[0]}.jpg").unlink()

    shown = staged("copy", drive=HARRY[1])

    assert shown == HARRY[0]


@pytest.mark.parametrize("action", ["copy", "move"])
def test_a_new_german_poster_replaces_the_staged_english_one(staged, action):
    shown = [staged(action, drive=HARRY[1]), staged(action, own=HARRY[0])]

    assert shown == [HARRY[1], HARRY[0]]
