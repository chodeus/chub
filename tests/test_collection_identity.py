"""A re-created Plex collection (new ratingKey and guid) gets its art again."""

import json
from types import SimpleNamespace

import pytest

from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.database import ChubDB
from backend.util.plex import PlexClient
from backend.util.upload_posters import PosterUploader
from tests.conftest import StubLogger
from tests.test_asset_renamerr import _logger, make_module
from tests.test_poster_plex_identity import (
    _Plex,
    _plex_row,
    _refresh,
    _renamerr,
    _run,
    _staged_ids,
    _uploader,
)


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


@pytest.fixture
def no_plex_refresh(monkeypatch):
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *a, **k: None
    )


def _sync(db, *held, library="Movies", kind="movie"):
    """Sync plex1's ``library``: one (title, ratingKey, guid[, minYear]) each."""
    plex = PlexClient.__new__(PlexClient)
    plex.logger = StubLogger()
    found = [
        SimpleNamespace(
            title=t, smart=False, minYear=next(iter(y), None), ratingKey=k, guid=g
        )
        for t, k, g, *y in held
    ]
    section = SimpleNamespace(search=lambda libtype: found, type=kind)
    rows = plex.section_collections(section, library)
    db.collection.sync_collections_cache("plex1", library, rows)


def _sync_collection(db, rating_key, guid="collection://a", **where):
    _sync(db, ("Dune Collection", rating_key, guid), **where)


def _matched(
    db, tmp_path, title="Dune Collection", year=None, library="Movies", **record
):
    """Match a synced collection of ``library`` to a poster; returns its row id."""
    poster = tmp_path / f"{title}.jpg"
    poster.write_bytes(b"collection")
    db.collection.update(
        title=title,
        year=year,
        library_name=library,
        instance_name="plex1",
        matched_value=1,
        renamed_file=str(poster),
        original_file=str(poster),
        **record,
    )
    rows = db.collection.get_by_instance_and_library("plex1", library)
    return next(row["id"] for row in rows if row["title"] == title)


def _uploaded(db, coll_id):
    return json.loads(db.collection.get_by_id(coll_id)["uploaded_items"])


def test_a_synced_collection_keeps_its_plex_item_and_a_re_created_one_updates_it(db):
    _sync_collection(db, 50)
    first = db.collection.get_by_instance("plex1")
    _sync_collection(db, 51, "collection://b")
    second = db.collection.get_by_instance("plex1")

    assert [(r["id"], r["plex_id"], r["plex_guid"]) for r in first + second] == [
        (first[0]["id"], "50", "collection://a"),
        (first[0]["id"], "51", "collection://b"),
    ]


def test_a_re_created_collection_gets_its_poster_again(db, tmp_path):
    _refresh(db, "Movies", _plex_row())
    _sync_collection(db, 50)
    coll_id, plexes, infos = _matched(db, tmp_path), {"plex1": _Plex()}, []
    _run(db, plexes, {"collections_cache": [coll_id]})
    _run(db, plexes, {"collections_cache": [coll_id]})
    _sync_collection(db, 51, "collection://b")

    _run(db, plexes, {"collections_cache": [coll_id]}, infos=infos)

    assert plexes["plex1"].calls == [("Movies", "50"), ("Movies", "51")]
    assert _uploaded(db, coll_id) == {"plex1/Movies": "51:collection://b"}
    assert [line for line in infos if "re-matched" in line] == [
        "'Dune Collection' was re-matched or re-added in Plex (plex1/Movies): "
        "uploading its poster again"
    ]


def test_a_same_named_collection_in_a_music_library_gets_no_poster(db, tmp_path):
    _refresh(db, "Movies", _plex_row())
    _sync_collection(db, 50)
    _sync_collection(db, 60, "collection://m", library="Music", kind="artist")
    coll_id, plexes = _matched(db, tmp_path), {"plex1": _Plex()}

    _run(db, plexes, {"collections_cache": [coll_id]})

    assert plexes["plex1"].calls == [("Movies", "50")]


@pytest.mark.parametrize(
    "library, kind", [("Music", "artist"), ("Photos", "photo")], ids=["music", "photo"]
)
def test_a_collection_poster_goes_only_to_its_own_kind_of_library(
    db, tmp_path, library, kind
):
    _refresh(db, "Movies", _plex_row())
    _sync_collection(db, 50)
    _sync_collection(db, 60, "collection://m", library=library, kind=kind)
    coll_id, plexes = _matched(db, tmp_path, library=library), {"plex1": _Plex()}

    _run(db, plexes, {"collections_cache": [coll_id]})

    assert plexes["plex1"].calls == [(library, "60")]


def test_the_unchanged_upload_check_targets_a_music_collection_s_own_library(
    db, no_plex_refresh
):
    _refresh(db, "Movies", _plex_row())
    _sync_collection(db, 50)
    _sync_collection(db, 60, "collection://m", library="Music", kind="artist")
    row = db.collection.get_by_instance_and_library("plex1", "Music")[0]

    indexes = _renamerr()._build_upload_lib_indexes(db)
    targets = PosterRenamerr._current_targets(row, indexes)

    assert [(t["library_name"], t["plex_id"]) for t in targets] == [("Music", "60")]


class _Libraries(_Plex):
    """A Plex server with a movie, a TV and a music library."""

    def get_libraries(self):
        return ["Movies", "TV Shows", "Music"]

    def section_type(self, name):
        return {"Movies": "movie", "TV Shows": "show", "Music": "artist"}[name]


@pytest.mark.parametrize(
    "library_type, searched",
    [("artist", ["Music"]), ("movie", ["Movies", "TV Shows"])],
    ids=["music", "video"],
)
def test_a_live_search_for_a_collection_stays_in_its_kind_of_library(
    db, library_type, searched
):
    collection = {"asset_type": "collection", "library_type": library_type}

    targets = _uploader(db, [])._live_fallback_targets(
        _Libraries(), collection, "collection", "Dune Collection"
    )

    assert [t["library_name"] for t in targets] == searched


def _fast_and_furious_twins(db):
    _refresh(db, "Movies", _plex_row())
    _sync(
        db,
        ("Fast & Furious", 50, "collection://a"),
        ("Fast and Furious", 51, "collection://b"),
    )


def test_a_poster_goes_only_to_the_collection_with_its_exact_title(db, tmp_path):
    _fast_and_furious_twins(db)
    coll_id, plexes = _matched(db, tmp_path, "Fast & Furious"), {"plex1": _Plex()}

    _run(db, plexes, {"collections_cache": [coll_id]})

    assert plexes["plex1"].calls == [("Movies", "50")]


def test_a_library_holding_two_alike_titled_collections_gets_no_poster(db, tmp_path):
    _fast_and_furious_twins(db)
    _sync(
        db,
        ("FAST & FURIOUS", 60, "collection://c"),
        ("Fast and Furious", 61, "collection://d"),
        library="Movies 4K",
    )
    coll_id, plexes = _matched(db, tmp_path, "Fast & Furious"), {"plex1": _Plex()}

    _run(db, plexes, {"collections_cache": [coll_id]})

    assert plexes["plex1"].calls == [("Movies", "50")]


def test_a_collection_poster_reaches_each_librarys_copy_whatever_its_years(
    db, tmp_path
):
    _refresh(db, "Movies", _plex_row())
    _sync(db, ("Fast & Furious", 50, "collection://a", 2001))
    _sync(db, ("Fast and Furious", 60, "collection://c", 2009), library="Movies 4K")
    coll_id, plexes = _matched(db, tmp_path, "Fast & Furious", 2001), {"plex1": _Plex()}

    _run(db, plexes, {"collections_cache": [coll_id]})

    assert plexes["plex1"].calls == [("Movies", "50"), ("Movies 4K", "60")]


def test_a_collection_uploaded_before_the_upgrade_records_its_plex_item_first(
    db, tmp_path
):
    _refresh(db, "Movies", _plex_row())
    _sync_collection(db, 50)
    poster = tmp_path / "Dune Collection.jpg"
    poster.write_bytes(b"collection")
    coll_id, plexes = (
        _matched(
            db,
            tmp_path,
            file_hash=PosterUploader._compute_file_hash(str(poster)),
            file_mtime=poster.stat().st_mtime,
            uploaded_items='{"plex1/Movies": ""}',
        ),
        {"plex1": _Plex()},
    )

    _run(db, plexes, {"collections_cache": [coll_id]})
    recorded = _uploaded(db, coll_id)
    _sync_collection(db, 51, "collection://b")
    _run(db, plexes, {"collections_cache": [coll_id]})

    assert recorded == {"plex1/Movies": "50:collection://a"}
    assert plexes["plex1"].calls == [("Movies", "51")]


def _applied_collection(db, tmp_path, items):
    src = tmp_path / "Dune Collection.jpg"
    src.write_bytes(b"collection")
    return _matched(
        db,
        tmp_path,
        source_file_hash=PosterRenamerr._source_hash(str(src)),
        uploaded_items=items,
    )


def test_renamerr_stages_a_re_created_collection_again(db, tmp_path, no_plex_refresh):
    m = _renamerr()
    m.config.plex_scope[0].match_collections = True
    _refresh(db, "Movies", _plex_row())
    _sync_collection(db, 50)
    coll_id = _applied_collection(db, tmp_path, '{"plex1/Movies": "50:collection://a"}')

    unchanged = _staged_ids(m, db)
    _sync_collection(db, 51, "collection://b")
    again = _staged_ids(m, db)

    assert (unchanged, again) == ([], [coll_id])


def test_renamerr_skips_an_unchanged_collection_beside_a_same_named_one(
    db, tmp_path, no_plex_refresh
):
    m = _renamerr()
    m.config.plex_scope[0].match_collections = True
    _fast_and_furious_twins(db)
    src = tmp_path / "Fast & Furious.jpg"
    src.write_bytes(b"collection")
    _matched(
        db,
        tmp_path,
        "Fast & Furious",
        source_file_hash=PosterRenamerr._source_hash(str(src)),
        uploaded_items='{"plex1/Movies": "50:collection://a"}',
    )

    staged = _staged_ids(m, db)

    assert staged == []


def test_renamerr_records_a_skipped_collections_plex_item_on_its_own_row(
    db, tmp_path, no_plex_refresh
):
    m = _renamerr()
    m.config.plex_scope[0].match_collections = True
    _refresh(db, "Movies", _plex_row())
    _sync_collection(db, 50)
    coll_id = _applied_collection(db, tmp_path, '{"plex1/Movies": ""}')

    staged = _staged_ids(m, db)

    assert staged == [] and _uploaded(db, coll_id) == {
        "plex1/Movies": "50:collection://a"
    }


def test_a_re_created_collection_gets_its_logo_again(db, monkeypatch):
    m = make_module(
        sources=["fanart"],
        apply_method="plex",
        asset_types=["logo"],
        plex_scope=[
            SimpleNamespace(
                instance="plex1", library_names=["Movies"], add_posters=True
            )
        ],
    )
    calls, m.infos = [], []
    m.logger = SimpleNamespace(**{**vars(_logger()), "info": m.infos.append})

    class FakeClient:
        def section_type(self, library_name):
            return "movie"

        def upload_logo(self, library_name, item_title, **kw):
            calls.append((library_name, kw.get("plex_id")))
            return True

    m._plex_clients = {"plex1": FakeClient()}
    monkeypatch.setattr(
        m, "_gather_media", lambda d: d.collection.get_by_instance("plex1")
    )
    monkeypatch.setattr(
        m, "_resolve_source", lambda *a, **k: ("fanart", None, "http://x/logo.png")
    )
    _sync_collection(db, 50)
    m.match_and_apply_assets(db)
    m.match_and_apply_assets(db)
    _sync_collection(db, 51, "collection://b")

    m.match_and_apply_assets(db)

    coll_id = db.collection.get_by_instance("plex1")[0]["id"]
    applied = db.media_asset_matches.get_one("collection", coll_id, "logo")
    assert calls == [("Movies", "50"), ("Movies", "51")]
    assert json.loads(applied["applied_items"]) == {"plex1/Movies": "51:collection://b"}
