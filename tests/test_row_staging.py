"""Where posters stage: a folder per row on the Plex path, and picks kept in Plex."""

import io
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.modules import poster_renamerr
from backend.util.config import InstanceDetail, PlexScope
from backend.util.database import ChubDB
from backend.util.job_processor import _adhoc_rename_and_post
from backend.util.normalization import normalize_titles
from tests.conftest import StubLogger
from tests.test_episode_cards import SHOW, _show_run
from tests.test_poster_renamerr import _run_summary, _solid_jpeg
from tests.test_poster_staging import PICK, _pick

GUIDS = {"tvdb": "430769", "tmdb": "219971", "imdb": "tt26656917"}
AGENCY_IN_TV = [
    {"plex_id": "101", "library_name": "TV", "asset_type": "show", "guids": GUIDS},
    {"plex_id": "201", "library_name": "TV 4K", "asset_type": "show", "guids": GUIDS},
]
CARLOS = {"title": "Carlos", "normalized_title": "carlos", "year": 2010}


def _db(tmp_path):
    return ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"))


def _plex_only(tmp_path, monkeypatch, cfg, items, collections=False):
    """Plex-only: no Kometa folder, uploads on, Plex stubbed at its client."""
    plex = SimpleNamespace(uploads=[], down=False)

    class FakePlex:
        def __init__(self, *a, **k):
            pass

        def is_connected(self):
            return True

        def section_type(self, library_name):
            kinds = {i["library_name"]: i["asset_type"] for i in items}
            return kinds[library_name]

        def upload_poster(self, **kw):
            if plex.down:
                return False
            item = (kw["library_name"], kw["plex_id"])
            plex.uploads.append((item, Path(kw["poster_path"]).read_bytes()))
            return True

        def remove_label(self, *a, **k):
            return True

    libraries = list(dict.fromkeys(i["library_name"] for i in items))
    cfg.instances.plex["plex1"] = InstanceDetail(url="http://plex:32400", api="x")
    cfg.poster_renamerr.apply_method = "plex"
    cfg.poster_renamerr.destination_dir = ""
    cfg.poster_renamerr.asset_folders = False
    cfg.poster_renamerr.run_asset_renamerr = False
    cfg.poster_renamerr.plex_scope = [
        PlexScope(
            instance="plex1",
            library_names=libraries,
            add_posters=True,
            match_collections=collections,
        )
    ]
    monkeypatch.setattr("backend.util.upload_posters.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.upload_posters.PlexClient", FakePlex)
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *a, **k: None
    )
    with _db(tmp_path) as db:
        for item in items:
            if item["asset_type"] != "collection":
                db.plex.upsert(
                    {"instance_name": "plex1", "season_number": None, "labels": [],
                     "title": "The Agency", "normalized_title": "theagency",
                     "year": 2024, **item}
                )
    return plex


def _shown(plex):
    """What each Plex item shows: its last upload."""
    return dict(plex.uploads)


def _colour(data):
    with Image.open(io.BytesIO(data)) as img:
        pixel = img.convert("RGB").getpixel((img.width // 2, img.height // 2))
    return ("red", "green", "blue")[pixel.index(max(pixel))]


def _twins(tmp_path, monkeypatch, drives):
    """The Agency in sonarr1 and sonarr2, in Plex's TV and TV 4K libraries."""
    m, _, cfg = _show_run(tmp_path, monkeypatch, drives)
    with _db(tmp_path) as db:
        show = dict(db.media.execute_query("SELECT * FROM media_cache", fetch_one=True))
        del show["id"]
        db.media.upsert(show, "show", "sonarr", "sonarr2")
    cfg.poster_renamerr.instances = ["sonarr1", "sonarr2"]
    return m, cfg, _plex_only(tmp_path, monkeypatch, cfg, AGENCY_IN_TV)


@pytest.mark.parametrize("borders", [False, True], ids=["borders-off", "borders-on"])
def test_a_movie_and_a_show_in_same_named_folders_each_get_their_own_poster(
    tmp_path, monkeypatch, borders
):
    m, _, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {
            "CL2K": {"Carlos (2010) {tvdb-2002}.jpg": _solid_jpeg((0, 0, 255))},
            "MOV": {"Carlos (2010) {tmdb-1001}.jpg": _solid_jpeg((255, 0, 0))},
        },
    )
    cfg.poster_renamerr.run_border_replacerr = borders
    cfg.border_replacerr.border_workers = 1
    with _db(tmp_path) as db:
        db.media.execute_query("DELETE FROM media_cache")
        db.media.upsert(
            {**CARLOS, "tmdb_id": 1001, "imdb_id": "tt0001001",
             "folder": "Carlos (2010)"},
            "movie", "radarr", "radarr1",
        )
        db.media.upsert(
            {**CARLOS, "tmdb_id": 3003, "tvdb_id": 2002, "imdb_id": "tt0002002",
             "folder": "Carlos (2010)"},
            "show", "sonarr", "sonarr1",
        )
    cfg.poster_renamerr.instances = ["radarr1", "sonarr1"]
    plex = _plex_only(
        tmp_path,
        monkeypatch,
        cfg,
        [
            {"plex_id": "501", "library_name": "Movies", "asset_type": "movie",
             **CARLOS, "guids": {"tmdb": "1001", "imdb": "tt0001001"}},
            {"plex_id": "601", "library_name": "TV", "asset_type": "show",
             **CARLOS, "guids": {"tvdb": "2002", "tmdb": "3003", "imdb": "tt0002002"}},
        ],
    )

    m.run()
    shown = {item: _colour(data) for item, data in _shown(plex).items()}
    plex.uploads.clear()
    m.run()

    assert shown == {("Movies", "501"): "red", ("TV", "601"): "blue"}
    assert plex.uploads == []


def test_a_pick_stays_when_the_other_instances_poster_changes(tmp_path, monkeypatch):
    m, cfg, plex = _twins(
        tmp_path,
        monkeypatch,
        {"CL2K": {PICK: b"pick"}, "MM2K": {f"{SHOW}.jpg": b"auto"}, "TOP": {}},
    )
    m.run()
    _pick(tmp_path, "sonarr1")
    picked = _shown(plex)
    (tmp_path / "TOP" / f"{SHOW}.jpg").write_bytes(b"better")

    m.run()

    assert picked == {("TV", "101"): b"pick", ("TV 4K", "201"): b"pick"}
    assert _shown(plex) == picked


def test_a_pick_saved_while_plex_was_down_is_what_both_libraries_show(
    tmp_path, monkeypatch
):
    m, cfg, plex = _twins(
        tmp_path,
        monkeypatch,
        {"CL2K": {PICK: b"pick"}, "MM2K": {f"{SHOW}.jpg": b"auto"}},
    )
    plex.down = True
    m.run()
    _pick(tmp_path, "sonarr1")  # its upload fails: saved for the next run
    plex.down = False

    m.run()

    assert plex.uploads == [(("TV", "101"), b"pick"), (("TV 4K", "201"), b"pick")]


def test_a_new_import_in_the_other_instance_leaves_the_pick(tmp_path, monkeypatch):
    m, _, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {PICK: b"pick"}, "MM2K": {f"{SHOW}.jpg": b"auto"}},
    )
    plex = _plex_only(tmp_path, monkeypatch, cfg, AGENCY_IN_TV)
    # The webhook's uploader opens the run's database too.
    monkeypatch.setattr("backend.util.job_processor.ChubDB", poster_renamerr.ChubDB)
    m.run()
    _pick(tmp_path, "sonarr1")
    picked = _shown(plex)
    with _db(tmp_path) as db:  # the webhook's own sync stores the import
        show = dict(db.media.execute_query("SELECT * FROM media_cache", fetch_one=True))
        del show["id"]
        db.media.upsert({**show, "user_confirmed": 0}, "show", "sonarr", "sonarr2")
        stored = db.media.execute_query(
            "SELECT * FROM media_cache WHERE instance_name='sonarr2'", fetch_one=True
        )

    result = _adhoc_rename_and_post(m, [dict(stored)], StubLogger(), job_id=1)

    assert result["success"] is True
    assert picked == {("TV", "101"): b"pick", ("TV 4K", "201"): b"pick"}
    assert _shown(plex) == picked


def _collection_run(tmp_path, monkeypatch, drives, collections, items=()):
    """Plex collections (plex_id, library, kind, title) on plex1, and no *arr rows."""
    m, _, cfg = _show_run(tmp_path, monkeypatch, drives)
    with _db(tmp_path) as db:
        db.media.execute_query("DELETE FROM media_cache")
        for plex_id, library, kind, title in collections:
            db.collection.upsert(
                {"title": title, "normalized_title": normalize_titles(title),
                 "library_name": library, "library_type": kind, "plex_id": plex_id},
                "plex1",
            )
    libraries = [
        {"library_name": c[1], "asset_type": "collection"} for c in collections
    ]
    # A server holds media too: without any, the uploader skips it.
    filler = {"plex_id": "7", "library_name": "Movies", "asset_type": "movie",
              "guids": {}}
    plex = _plex_only(
        tmp_path, monkeypatch, cfg, [filler, *items, *libraries], collections=True
    )
    return m, plex


def _pick_collection(tmp_path, library, title):
    from backend.api.posters.matching import apply_match

    with _db(tmp_path) as db:
        row = db.collection.execute_query(
            "SELECT id FROM collections_cache WHERE library_name=? AND title=?",
            (library, title),
            fetch_one=True,
        )
        pick = db.poster.execute_query(
            "SELECT id FROM poster_cache WHERE file LIKE '%CL2K%'", fetch_one=True
        )
        apply_match(row["id"], pick["id"], "collection", StubLogger(), db)


def test_a_collection_pick_stays_in_the_other_library(tmp_path, monkeypatch):
    m, plex = _collection_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {"Dune Collection.jpg": b"pick"},
         "MM2K": {"Dune Collection.jpg": b"auto"}, "TOP": {}},
        [("701", "Movies", "movie", "Dune Collection"),
         ("801", "Movies 4K", "movie", "Dune Collection")],
    )
    m.run()
    _pick_collection(tmp_path, "Movies", "Dune Collection")
    picked = _shown(plex)
    (tmp_path / "TOP" / "Dune Collection.jpg").write_bytes(b"better")

    m.run()

    assert picked == {("Movies", "701"): b"pick", ("Movies 4K", "801"): b"pick"}
    assert _shown(plex) == picked


def test_a_movie_collection_pick_leaves_a_music_collection_of_its_name_alone(
    tmp_path, monkeypatch
):
    m, plex = _collection_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {"Christmas.jpg": b"pick"}, "MM2K": {"Christmas.jpg": b"auto"},
         "TOP": {}},
        [("701", "Movies", "movie", "Christmas"),
         ("901", "Music", "artist", "Christmas")],
    )
    m.run()
    _pick_collection(tmp_path, "Movies", "Christmas")
    (tmp_path / "TOP" / "Christmas.jpg").write_bytes(b"better")

    m.run()

    assert _shown(plex) == {("Movies", "701"): b"pick", ("Music", "901"): b"better"}


def test_a_collection_pick_leaves_an_alike_titled_one_in_its_library_alone(
    tmp_path, monkeypatch
):
    m, plex = _collection_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {"Spider-Man.jpg": b"pick"},
         "MM2K": {"Spider-Man.jpg": b"auto", "Spiderman.jpg": b"auto"}, "TOP": {}},
        [("701", "Movies", "movie", "Spider-Man"),
         ("702", "Movies", "movie", "Spiderman")],
    )
    m.run()
    _pick_collection(tmp_path, "Movies", "Spider-Man")
    (tmp_path / "TOP" / "Spiderman.jpg").write_bytes(b"better")

    m.run()

    assert _shown(plex) == {("Movies", "701"): b"pick", ("Movies", "702"): b"better"}


def test_a_show_and_a_collection_of_one_name_and_id_each_get_their_own_poster(
    tmp_path, monkeypatch
):
    who = {"title": "Doctor Who", "normalized_title": "doctorwho"}
    m, plex = _collection_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {"Doctor Who {tvdb-76107}.jpg": b"show",
                  "Doctor Who.jpg": b"collection"}},
        [("701", "Movies", "movie", "Doctor Who")],
        [{"plex_id": "601", "library_name": "TV", "asset_type": "show",
          **who, "year": None, "guids": {"tvdb": "76107"}}],
    )
    with _db(tmp_path) as db:
        db.media.upsert(
            {**who, "tvdb_id": 76107, "folder": "Doctor Who"},
            "show", "sonarr", "sonarr1",
        )
        show = db.media.execute_query("SELECT id FROM media_cache", fetch_one=True)
        # Ids in the two tables overlap: one row of each can share one.
        db.collection.execute_query("UPDATE collections_cache SET id=?", (show["id"],))

    m.run()

    assert _shown(plex) == {("TV", "601"): b"show", ("Movies", "701"): b"collection"}


def test_on_kometa_a_pick_leaves_the_other_folder_its_own_poster(
    tmp_path, monkeypatch
):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {PICK: b"pick"}, "MM2K": {f"{SHOW}.jpg": b"auto"}, "TOP": {}},
    )
    with _db(tmp_path) as db:
        show = dict(db.media.execute_query("SELECT * FROM media_cache", fetch_one=True))
        del show["id"]
        twin = {**show, "folder": "The Agency (2024)"}
        db.media.upsert(twin, "show", "sonarr", "sonarr2")
    cfg.poster_renamerr.instances = ["sonarr1", "sonarr2"]
    m.run()
    _pick(tmp_path, "sonarr1")
    (tmp_path / "TOP" / f"{SHOW}.jpg").write_bytes(b"better")

    m.run()

    other = tmp_path / "assets" / "The Agency (2024)" / "poster.jpg"
    assert (staged.read_bytes(), other.read_bytes()) == (b"pick", b"better")


def test_a_kometa_dry_run_makes_no_asset_folder(tmp_path, monkeypatch):
    m, _, cfg = _show_run(tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"poster"}})
    cfg.poster_renamerr.dry_run = True

    m.run()

    assert os.listdir(tmp_path / "assets") == []


def test_with_borders_an_unreadable_poster_leaves_no_empty_asset_folder(
    tmp_path, monkeypatch
):
    drives = {"CL2K": {f"{SHOW}.jpg": b"not a jpeg"}}
    m, _, cfg = _show_run(tmp_path, monkeypatch, drives)
    cfg.poster_renamerr.run_border_replacerr = True
    cfg.border_replacerr.border_workers = 1

    m.run()

    assert os.listdir(tmp_path / "assets") == []


def test_a_row_folder_plex_staging_cannot_make_is_one_failed_poster(
    tmp_path, monkeypatch
):
    m, _, cfg = _show_run(tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"poster"}})
    plex = _plex_only(tmp_path, monkeypatch, cfg, AGENCY_IN_TV)
    makedirs = os.makedirs

    def refusing(path, *a, **k):
        if os.path.basename(path).startswith("media-"):
            raise PermissionError(13, "Permission denied", path)
        return makedirs(path, *a, **k)

    monkeypatch.setattr(os, "makedirs", refusing)

    m.run()

    summary = _run_summary(m)
    renamed = next(line for line in summary if line.startswith("Posters renamed"))
    assert renamed.endswith(", 1 failed")
    assert plex.uploads == []
