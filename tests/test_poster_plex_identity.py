"""A Plex upload of a poster follows the Plex item it reached: a re-match or re-add gets it again."""

import json
import os
from types import SimpleNamespace

import pytest

from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import PlexScope, PosterRenamerrConfig
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from backend.util.plex_index import PlexMediaIndex
from backend.util.upload_posters import PosterUploader, file_sha256, library_holders
from tests.conftest import StubLogger, plex_config


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _plex_row(plex_id="7", guid="plex://movie/a", library="Movies", **kw):
    """Dune's Plex item, as a library refresh writes it to plex_media_cache."""
    return {
        "plex_id": plex_id,
        "instance_name": "plex1",
        "asset_type": "movie",
        "library_name": library,
        "title": "Dune",
        "normalized_title": "dune",
        "season_number": None,
        "year": "2021",
        "guids": {"tmdb": "438631"},
        "plex_guid": guid,
        "labels": [],
        **kw,
    }


def _refresh(db, library, *rows, server="plex1"):
    db.plex.sync_for_library(server, library, list(rows))


def _dune(db, tmp_path, **record):
    """Radarr's Dune with a staged poster; returns its media_cache id."""
    poster = tmp_path / "Dune (2021).jpg"
    poster.write_bytes(b"poster-bytes")
    movie = {
        "title": "Dune",
        "normalized_title": normalize_titles("Dune"),
        "year": "2021",
        "tmdb_id": 438631,
        "alternate_titles": [],
        "normalized_alternate_titles": [],
    }
    db.media.upsert(movie, "movie", "radarr", "radarr_main")
    row_id = db.media.execute_query(
        "SELECT id FROM media_cache WHERE tmdb_id=438631", fetch_one=True
    )["id"]
    db.media.update(
        asset_type="movie",
        title="Dune",
        year="2021",
        instance_name="radarr_main",
        id=row_id,
        matched_value=1,
        renamed_file=str(poster),
        **record,
    )
    return row_id


class _Plex:
    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    def is_connected(self):
        return True

    def get_libraries(self):
        return ["Movies"]

    def section_type(self, name):
        return "movie"

    def find_live(self, libraries, row):
        return [{"library_name": lib, "title": row["title"]} for lib in libraries], []

    def upload_poster(self, *, library_name, plex_id=None, **kw):
        self.calls.append((library_name, plex_id))
        return library_name not in self.fail and plex_id not in self.fail

    def remove_label(self, *a, **k):
        pass


def _uploader(db, infos):
    noop = lambda *a, **k: None  # noqa: E731
    up = object.__new__(PosterUploader)
    up.db = db
    up.force = False
    up.verify_skips = False
    up.config = SimpleNamespace(upload_delay_ms=0)
    up.logger = SimpleNamespace(info=infos.append, debug=noop, warning=noop, error=noop)
    up._live_lib_types, up.full_config = {}, plex_config()
    up._year_discrepancies = []
    up._server = "plex1"
    up._holders = library_holders(db, ["plex1"])
    return up


def _sync(db, row_id, plex, infos, dry_run=False):
    return _uploader(db, infos)._sync_single_asset(
        asset=db.media.get_by_id(row_id),
        plex_client=plex,
        index=PlexMediaIndex(db.plex.get_by_instance("plex1")),
        dry_run=dry_run,
    )


def _items(db, row_id):
    value = db.media.get_by_id(row_id)["uploaded_items"]
    return json.loads(value) if value else None


def _libraries(db, row_id):
    return json.loads(db.media.get_by_id(row_id)["uploaded_libraries"])


def _rematch_lines(infos):
    return [line for line in infos if "re-matched" in line]


def test_a_plex_fix_match_gets_the_poster_again(db, tmp_path):
    row_id, plex, infos = _dune(db, tmp_path), _Plex(), []
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, plex, infos)
    _sync(db, row_id, plex, infos)
    _refresh(db, "Movies", _plex_row(guid="plex://movie/b"))  # same ratingKey, new guid

    second = _sync(db, row_id, plex, infos)
    third = _sync(db, row_id, plex, infos)

    assert plex.calls == [("Movies", "7"), ("Movies", "7")]
    assert (second.action, third.action) == ("updated", "skipped")
    assert _items(db, row_id) == {"plex1/Movies": "7:plex://movie/b"}
    assert _rematch_lines(infos) == [
        "'Dune' was re-matched or re-added in Plex (plex1/Movies): "
        "uploading its poster again"
    ]


def test_a_plex_item_re_added_under_a_new_rating_key_gets_the_poster_again(
    db, tmp_path
):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, plex, [])
    _refresh(db, "Movies", _plex_row(plex_id="9"))

    _sync(db, row_id, plex, [])

    assert plex.calls == [("Movies", "7"), ("Movies", "9")]
    assert _items(db, row_id) == {"plex1/Movies": "9:plex://movie/a"}


def test_a_poster_uploaded_before_the_upgrade_is_recorded_then_followed(
    db, tmp_path
):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _before_the_upgrade(db, row_id)
    _refresh(db, "Movies", _plex_row())

    first = _sync(db, row_id, plex, [])
    recorded = _items(db, row_id)
    _refresh(db, "Movies", _plex_row(guid="plex://movie/b"))
    _sync(db, row_id, plex, [])

    assert first.action == "skipped"
    assert recorded == {"plex1/Movies": "7:plex://movie/a"}
    assert plex.calls == [("Movies", "7")]


def _before_the_upgrade(db, row_id, file_hash="h", mtime=None, libraries='["Movies"]'):
    """The upload record a poster had before uploaded_items existed."""
    poster = db.media.get_by_id(row_id)["renamed_file"]
    db.media.update(
        asset_type="movie",
        title="Dune",
        year="2021",
        instance_name="radarr_main",
        id=row_id,
        file_hash=file_hash,
        file_mtime=os.stat(poster).st_mtime if mtime is None else mtime,
        uploaded_libraries=libraries,
    )


def test_a_dry_run_skip_records_no_plex_item(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _before_the_upgrade(db, row_id)
    _refresh(db, "Movies", _plex_row())

    result = _sync(db, row_id, _Plex(), [], dry_run=True)

    assert result.action == "skipped" and _items(db, row_id) is None


def test_a_skip_on_the_same_bytes_after_a_touch_records_the_plex_item(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _before_the_upgrade(
        db, row_id, PosterUploader._compute_file_hash(
            db.media.get_by_id(row_id)["renamed_file"]
        ), mtime=1.0,
    )
    _refresh(db, "Movies", _plex_row())

    result = _sync(db, row_id, _Plex(), [])

    assert result.reason == "File unchanged"
    assert _items(db, row_id) == {"plex1/Movies": "7:plex://movie/a"}


def test_only_the_library_whose_item_was_re_matched_gets_it_again(db, tmp_path):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _refresh(db, "Movies", _plex_row())
    _refresh(db, "Movies 4K", _plex_row(plex_id="8", library="Movies 4K"))
    _sync(db, row_id, plex, [])
    _refresh(db, "Movies 4K", _plex_row("8", "plex://movie/b", "Movies 4K"))

    _sync(db, row_id, plex, [])

    assert plex.calls == [("Movies", "7"), ("Movies 4K", "8"), ("Movies 4K", "8")]
    assert _libraries(db, row_id) == []
    assert _items(db, row_id) == {
        "plex1/Movies": "7:plex://movie/a",
        "plex1/Movies 4K": "8:plex://movie/b",
    }


def test_a_fix_match_on_either_copy_in_one_library_gets_the_poster_again(
    db, tmp_path
):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _refresh(db, "Movies", _plex_row(), _plex_row(plex_id="8", guid="plex://movie/c"))
    _sync(db, row_id, plex, [])
    _refresh(
        db, "Movies", _plex_row(guid="plex://movie/b"), _plex_row("8", "plex://movie/c")
    )

    _sync(db, row_id, plex, [])

    assert plex.calls == [("Movies", "7"), ("Movies", "8")] * 2
    assert _items(db, row_id) == {
        "plex1/Movies": "7:plex://movie/b,8:plex://movie/c"
    }


def test_an_item_gone_from_the_snapshot_keeps_its_record_until_it_is_re_added(
    db, tmp_path
):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _refresh(db, "Movies", _plex_row())
    _refresh(db, "Movies 4K", _plex_row(plex_id="8", library="Movies 4K"))
    _sync(db, row_id, plex, [])
    _refresh(db, "Movies 4K")  # deleted from the 4K library
    _refresh(db, "Movies", _plex_row(guid=None))  # not refreshed with a guid yet

    gone = _sync(db, row_id, plex, [])
    recorded = _items(db, row_id)
    _refresh(db, "Movies 4K", _plex_row(plex_id="9", library="Movies 4K"))
    _sync(db, row_id, plex, [])

    assert gone.action == "skipped"
    assert recorded == {
        "plex1/Movies": "7:plex://movie/a",
        "plex1/Movies 4K": "8:plex://movie/a",
    }
    assert plex.calls[2:] == [("Movies 4K", "9")]


def test_an_unchanged_skip_writes_nothing(db, tmp_path, monkeypatch):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, plex, [])
    writes = []
    monkeypatch.setattr(db.media, "update", lambda **kw: writes.append(kw))

    result = _sync(db, row_id, plex, [])

    assert result.action == "skipped" and writes == []


def test_a_dry_run_says_it_would_upload_a_re_matched_poster(db, tmp_path):
    row_id, plex, infos = _dune(db, tmp_path), _Plex(), []
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, plex, infos)
    _refresh(db, "Movies", _plex_row(guid="plex://movie/b"))

    _sync(db, row_id, plex, infos, dry_run=True)

    assert _rematch_lines(infos) == [
        "[DRY RUN] 'Dune' was re-matched or re-added in Plex (plex1/Movies): "
        "would upload its poster again"
    ]
    assert _items(db, row_id) == {"plex1/Movies": "7:plex://movie/a"}


def test_a_failed_upload_to_a_re_matched_library_is_tried_again(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, _Plex(), [])
    _refresh(db, "Movies", _plex_row(guid="plex://movie/b"))
    _refresh(db, "Movies 4K", _plex_row(plex_id="8", library="Movies 4K"))
    plex = _Plex(fail={"Movies"})

    _sync(db, row_id, plex, [])
    plex.fail.clear()
    _sync(db, row_id, plex, [])

    assert plex.calls == [("Movies", "7"), ("Movies 4K", "8"), ("Movies", "7")]
    assert _items(db, row_id) == {
        "plex1/Movies": "7:plex://movie/b",
        "plex1/Movies 4K": "8:plex://movie/a",
    }


def test_a_copy_that_refused_a_new_library_upload_is_tried_again(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row(), _plex_row(plex_id="8", guid="plex://movie/c"))
    plex = _Plex(fail={"8"})

    _sync(db, row_id, plex, [])
    plex.fail.clear()
    _sync(db, row_id, plex, [])
    _sync(db, row_id, plex, [])

    assert plex.calls == [("Movies", "7"), ("Movies", "8"), ("Movies", "7"), ("Movies", "8")]
    assert _items(db, row_id) == {"plex1/Movies": "7:plex://movie/a,8:plex://movie/c"}


def _another_server_on_record(db, row_id):
    """Plex server plex2's Films copy, as its own pass of the uploader records it."""
    db.media.update(
        asset_type="movie",
        title="Dune",
        year="2021",
        instance_name="radarr_main",
        id=row_id,
        uploaded_items=json.dumps(
            {**_items(db, row_id), "plex2/Films": "3:plex://movie/a"}
        ),
    )


def test_a_backfill_keeps_another_servers_record(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, _Plex(), [])
    _another_server_on_record(db, row_id)
    _refresh(db, "Movies 4K", _plex_row(plex_id="8", library="Movies 4K"))

    _sync(db, row_id, _Plex(), [])

    assert _libraries(db, row_id) == []
    assert _items(db, row_id) == {
        "plex1/Movies": "7:plex://movie/a",
        "plex1/Movies 4K": "8:plex://movie/a",
        "plex2/Films": "3:plex://movie/a",
    }


def test_a_re_matched_copy_that_refused_the_poster_is_tried_again(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row(), _plex_row(plex_id="8", guid="plex://movie/c"))
    _sync(db, row_id, _Plex(), [])
    _refresh(db, "Movies", _plex_row(), _plex_row("8", "plex://movie/d"))
    plex = _Plex(fail={"8"})

    _sync(db, row_id, plex, [])
    plex.fail.clear()
    _sync(db, row_id, plex, [])

    assert plex.calls == [("Movies", "7"), ("Movies", "8")] * 2
    assert _items(db, row_id) == {
        "plex1/Movies": "7:plex://movie/a,8:plex://movie/d"
    }


def test_a_copy_removed_from_a_library_is_not_called_re_matched(db, tmp_path):
    row_id, infos = _dune(db, tmp_path), []
    _refresh(db, "Movies", _plex_row(), _plex_row(plex_id="8", guid="plex://movie/c"))
    _sync(db, row_id, _Plex(), [])
    _refresh(db, "Movies", _plex_row())
    plex = _Plex()

    result = _sync(db, row_id, plex, infos)

    assert (result.action, plex.calls, _rematch_lines(infos)) == ("skipped", [], [])
    assert _items(db, row_id) == {"plex1/Movies": "7:plex://movie/a"}


def test_new_poster_bytes_record_only_the_libraries_they_reached(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row())
    _refresh(db, "Movies 4K", _plex_row(plex_id="8", library="Movies 4K"))
    _sync(db, row_id, _Plex(), [])
    _another_server_on_record(db, row_id)
    poster = db.media.get_by_id(row_id)["renamed_file"]
    with open(poster, "wb") as f:
        f.write(b"new-poster-bytes")
    os.utime(poster, (1, 1))

    _sync(db, row_id, _Plex(fail={"Movies 4K"}), [])

    assert _libraries(db, row_id) == []
    assert _items(db, row_id) == {"plex1/Movies": "7:plex://movie/a"}


def test_a_season_found_through_its_show_is_not_called_re_matched_later(
    db, tmp_path
):
    poster = tmp_path / "Season02.jpg"
    poster.write_bytes(b"season-2")
    show = {
        "plex_id": "10", "instance_name": "plex1", "asset_type": "show",
        "library_name": "TV", "title": "Daredevil", "normalized_title": "daredevil",
        "season_number": None, "year": "2015", "guids": {"tvdb": "281662"},
        "plex_guid": "plex://show/d", "labels": [],
    }
    _refresh(db, "TV", show)
    season = {
        "id": 5, "title": "Daredevil", "asset_type": "show", "season_number": 2,
        "year": "2015", "instance_name": "sonarr_main", "tvdb_id": 281662, "matched": 1,
        "renamed_file": str(poster),
    }
    plex, infos, writes = _Plex(), [], []
    up = _uploader(db, infos)
    media = SimpleNamespace(update=lambda **kw: writes.append(kw))
    up.db = SimpleNamespace(media=media)

    def sync(asset):
        index = PlexMediaIndex(db.plex.get_by_instance("plex1"))
        return up._sync_all_assets([asset], plex, index, False)[0]

    sync(season)
    _refresh(db, "TV", show, {**show, "plex_id": "12", "season_number": 2})
    recorded = writes[-1]
    record = ("file_hash", "file_mtime", "uploaded_libraries", "uploaded_items")
    sync({**season, **{k: recorded.get(k) for k in record}})

    assert json.loads(recorded["uploaded_items"]) == {"plex1/TV": ""}
    assert plex.calls == [("TV", "10")]
    assert _rematch_lines(infos) == []


def test_live_search_libraries_are_read_per_plex_server():
    def client(url, *libraries):
        sections = {name: SimpleNamespace(title=name, type="movie") for name in libraries}
        return SimpleNamespace(
            url=url,
            get_libraries=lambda: list(sections),
            section_type=lambda name: sections[name].type,
            find_live=lambda names, row: ([{"library_name": n} for n in names], []),
        )

    up = object.__new__(PosterUploader)
    up._live_lib_types, up.full_config, up._server = {}, plex_config(), "plex1"
    asset = {"asset_type": "movie", "title": "Dune", "instance_name": "radarr_main"}

    first, *_ = up._live_fallback_targets(client("http://a", "Films"), asset)
    second, *_ = up._live_fallback_targets(client("http://b", "Movies"), asset)

    assert [t["library_name"] for t in first] == ["Films"]
    assert [t["library_name"] for t in second] == ["Movies"]


def _renamerr(dry_run=False):
    m = object.__new__(PosterRenamerr)
    noop = lambda *a, **k: None  # noqa: E731
    m.logger = SimpleNamespace(debug=noop, info=noop, warning=noop, error=noop)
    m._cancel_event = None
    m.full_config = SimpleNamespace()
    m.config = PosterRenamerrConfig(
        instances=["radarr_main"],
        apply_method="plex",
        dry_run=dry_run,
        plex_scope=[
            {"instance": "plex1", "library_names": ["Movies"], "add_posters": True}
        ],
    )
    return m


def _applied_dune(db, tmp_path, **record):
    src = tmp_path / "source.jpg"
    src.write_bytes(b"source")
    return _dune(
        db,
        tmp_path,
        original_file=str(src),
        source_file_hash=file_sha256(str(src)),
        uploaded_libraries='["Movies"]',
        **record,
    )


def _staged_ids(m, db):
    return [row["id"] for row in m.get_matched_assets(db)]


@pytest.fixture
def no_plex_refresh(monkeypatch):
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *a, **k: None
    )


def test_a_skipped_poster_records_its_plex_item_then_is_staged_once_re_matched(
    db, tmp_path, no_plex_refresh
):
    row_id, m = _applied_dune(db, tmp_path), _renamerr()
    _refresh(db, "Movies", _plex_row())

    first = _staged_ids(m, db) + _staged_ids(m, db)
    recorded = _items(db, row_id)
    _refresh(db, "Movies", _plex_row(guid="plex://movie/b"))
    staged = _staged_ids(m, db)

    assert first == [] and recorded == {"plex1/Movies": "7:plex://movie/a"}
    assert staged == [row_id]


def test_a_plex_server_with_no_snapshot_yet_leaves_the_skip_to_the_others(
    db, tmp_path, no_plex_refresh
):
    m = _renamerr()
    _applied_dune(db, tmp_path)
    m.config.plex_scope.append(PlexScope(instance="plex2", add_posters=True))
    _refresh(db, "Movies", _plex_row())

    staged = _staged_ids(m, db)
    assert staged == []


def test_a_dry_run_skip_records_nothing(db, tmp_path, no_plex_refresh):
    row_id = _applied_dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row())

    staged = _staged_ids(_renamerr(dry_run=True), db)

    assert staged == [] and _items(db, row_id) is None


def test_a_skip_on_the_kometa_path_records_no_plex_item(
    db, tmp_path, no_plex_refresh
):
    row_id, m = _applied_dune(db, tmp_path), _renamerr()
    m.config.apply_method = "kometa"
    _refresh(db, "Movies", _plex_row())

    m.get_matched_assets(db)

    assert _items(db, row_id) is None


def test_renamerr_stages_again_after_a_copy_refused_the_re_match_upload(
    db, tmp_path, no_plex_refresh
):
    row_id, m = _applied_dune(db, tmp_path), _renamerr()
    _refresh(db, "Movies", _plex_row(), _plex_row(plex_id="8", guid="plex://movie/c"))
    _staged_ids(m, db)
    _refresh(db, "Movies", _plex_row(), _plex_row("8", "plex://movie/d"))
    staged = _staged_ids(m, db)
    _sync(db, row_id, _Plex(fail={"8"}), [])
    again = _staged_ids(m, db)

    assert staged == again == [row_id]


def test_a_skipped_collection_writes_no_media_row(db, tmp_path, no_plex_refresh):
    row_id, m = _applied_dune(db, tmp_path), _renamerr()
    m.config.plex_scope[0].match_collections = True
    src = tmp_path / "Dune Collection.jpg"
    src.write_bytes(b"collection")
    db.collection.upsert(
        {
            "title": "Dune Collection",
            "normalized_title": normalize_titles("Dune Collection"),
            "library_name": "Movies",
            "library_type": "movie",
            "plex_id": "20",
            "plex_guid": "plex://collection/1",
        },
        "plex1",
    )
    db.collection.update(
        title="Dune Collection", year=None, library_name="Movies", instance_name="plex1",
        matched_value=1, original_file=str(src), uploaded_libraries='["Movies"]',
        source_file_hash=file_sha256(str(src)),
    )
    collection = db.collection.execute_query(
        "SELECT id FROM collections_cache", fetch_one=True
    )
    # The collection's id now names the Dune media row too, as ids in the two tables can.
    db.media.execute_query(
        "UPDATE media_cache SET id=? WHERE id=?", (collection["id"], row_id)
    )
    _refresh(db, "Movies", _plex_row())

    _staged_ids(m, db)

    noted = db.collection.get_by_id(collection["id"])["uploaded_items"]
    assert _items(db, collection["id"]) == {"plex1/Movies": "7:plex://movie/a"}
    assert json.loads(noted) == {"plex1/Movies": "20:plex://collection/1"}


def _run(db, plexes, manifest, force=False, infos=None, **config):
    """One uploader run over ``plexes`` ({server: client}, config order), as a schedule starts it."""
    up = _uploader(db, [] if infos is None else infos)
    up.force, up.refresh_plex, up.manifest = force, False, manifest
    up.config = SimpleNamespace(
        upload_delay_ms=0,
        dry_run=False,
        plex_scope=[PlexScope(instance=name, add_posters=True) for name in plexes],
        **config,
    )
    servers = {name: SimpleNamespace(url=name, api="key") for name in plexes}
    up.full_config = SimpleNamespace(instances=SimpleNamespace(plex=servers))
    up._plex_clients = dict(plexes)
    return up.run()


def _two_servers_with_movies(db):
    _refresh(db, "Movies", _plex_row())
    _refresh(db, "Movies", _plex_row("30", instance_name="plex2"), server="plex2")
    return {"plex1": _Plex(), "plex2": _Plex()}


def test_a_same_named_library_on_a_second_plex_server_gets_the_poster(db, tmp_path):
    row_id, plexes = _dune(db, tmp_path), _two_servers_with_movies(db)

    _run(db, plexes, {"media_cache": [row_id]})
    _run(db, plexes, {"media_cache": [row_id]})

    assert plexes["plex1"].calls == [("Movies", "7")]
    assert plexes["plex2"].calls == [("Movies", "30")]
    assert _items(db, row_id) == {
        "plex1/Movies": "7:plex://movie/a",
        "plex2/Movies": "30:plex://movie/a",
    }


def test_a_legacy_name_two_servers_share_gets_the_poster_once_on_each(db, tmp_path):
    row_id, plexes = _dune(db, tmp_path), _two_servers_with_movies(db)
    staged = db.media.get_by_id(row_id)["renamed_file"]
    _before_the_upgrade(db, row_id, PosterUploader._compute_file_hash(staged))

    _run(db, plexes, {"media_cache": [row_id]})
    _run(db, plexes, {"media_cache": [row_id]})

    assert plexes["plex1"].calls == [("Movies", "7")]
    assert plexes["plex2"].calls == [("Movies", "30")]
    assert _libraries(db, row_id) == []
    assert _items(db, row_id) == {
        "plex1/Movies": "7:plex://movie/a",
        "plex2/Movies": "30:plex://movie/a",
    }


def test_a_legacy_record_counts_for_the_server_that_holds_that_library(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _before_the_upgrade(db, row_id)
    _refresh(db, "Films", _plex_row(library="Films"))
    _refresh(db, "Movies", _plex_row("30", instance_name="plex2"), server="plex2")
    plexes = {"plex1": _Plex(), "plex2": _Plex()}

    _run(db, plexes, {"media_cache": [row_id]})

    assert (plexes["plex1"].calls, plexes["plex2"].calls) == ([("Films", "7")], [])


def test_a_legacy_record_on_two_servers_uploads_nothing_again(db, tmp_path):
    row_id = _dune(db, tmp_path)
    _before_the_upgrade(db, row_id, libraries='["Films", "Movies"]')
    _refresh(db, "Movies", _plex_row())
    films = _plex_row("30", library="Films", instance_name="plex2")
    _refresh(db, "Films", films, server="plex2")
    plexes = {"plex1": _Plex(), "plex2": _Plex()}

    _run(db, plexes, {"media_cache": [row_id]})
    _run(db, plexes, {"media_cache": [row_id]})

    assert (plexes["plex1"].calls, plexes["plex2"].calls) == ([], [])
    assert set(_items(db, row_id)) == {"plex1/Movies", "plex2/Films"}


def test_a_forced_run_on_unchanged_bytes_keeps_every_servers_record(db, tmp_path):
    row_id, plexes = _dune(db, tmp_path), _two_servers_with_movies(db)
    _run(db, plexes, {"media_cache": [row_id]})

    _run(db, plexes, {"media_cache": [row_id]}, force=True)
    _run(db, plexes, {"media_cache": [row_id]})

    assert plexes["plex1"].calls == [("Movies", "7")] * 2
    assert plexes["plex2"].calls == [("Movies", "30")] * 2
    assert set(_items(db, row_id)) == {"plex1/Movies", "plex2/Movies"}


def test_new_poster_bytes_reach_every_server_once(db, tmp_path):
    row_id, plexes = _dune(db, tmp_path), _two_servers_with_movies(db)
    _run(db, plexes, {"media_cache": [row_id]})
    poster = db.media.get_by_id(row_id)["renamed_file"]
    with open(poster, "wb") as f:
        f.write(b"new-poster-bytes")
    os.utime(poster, (1, 1))

    _run(db, plexes, {"media_cache": [row_id]})
    _run(db, plexes, {"media_cache": [row_id]})

    assert plexes["plex1"].calls == [("Movies", "7")] * 2
    assert plexes["plex2"].calls == [("Movies", "30")] * 2
    assert set(_items(db, row_id)) == {"plex1/Movies", "plex2/Movies"}


def test_a_touched_poster_skips_on_every_server(db, tmp_path):
    row_id, plexes = _dune(db, tmp_path), _two_servers_with_movies(db)
    _run(db, plexes, {"media_cache": [row_id]})
    os.utime(db.media.get_by_id(row_id)["renamed_file"], (1, 1))

    _run(db, plexes, {"media_cache": [row_id]})
    _run(db, plexes, {"media_cache": [row_id]})

    assert plexes["plex1"].calls == [("Movies", "7")]
    assert plexes["plex2"].calls == [("Movies", "30")]


def test_a_library_that_refused_new_bytes_of_a_legacy_poster_is_tried_again(
    db, tmp_path
):
    row_id = _dune(db, tmp_path)
    # The poster's bytes changed since (mtime and hash differ).
    _before_the_upgrade(db, row_id, mtime=1.0, libraries='["Movies", "Movies 4K"]')
    _refresh(db, "Movies", _plex_row())
    _refresh(db, "Movies 4K", _plex_row(plex_id="8", library="Movies 4K"))
    plex = _Plex(fail={"Movies 4K"})

    _run(db, {"plex1": plex}, {"media_cache": [row_id]})
    plex.fail.clear()
    _run(db, {"plex1": plex}, {"media_cache": [row_id]})

    assert plex.calls == [("Movies", "7"), ("Movies 4K", "8"), ("Movies 4K", "8")]


def _matched_collection(db, tmp_path, server):
    poster = tmp_path / "Dune Collection.jpg"
    poster.write_bytes(b"collection")
    db.collection.upsert(
        {
            "title": "Dune Collection",
            "normalized_title": normalize_titles("Dune Collection"),
            "library_name": "Movies",
        },
        server,
    )
    db.collection.update(
        title="Dune Collection",
        year=None,
        library_name="Movies",
        instance_name=server,
        matched_value=1,
        renamed_file=str(poster),
    )
    return db.collection.execute_query(
        "SELECT id FROM collections_cache", fetch_one=True
    )["id"]


def test_a_collection_poster_reaches_a_same_named_library_on_each_server(
    db, tmp_path
):
    plexes = _two_servers_with_movies(db)
    coll_id = _matched_collection(db, tmp_path, "plex2")

    first = _run(db, plexes, {"collections_cache": [coll_id]})
    second = _run(db, plexes, {"collections_cache": [coll_id]})

    assert plexes["plex1"].calls == plexes["plex2"].calls == [("Movies", None)]
    assert [first["payload"]["updated"], second["payload"]["skipped"]] == [2, 2]
    uploaded = db.collection.get_by_id(coll_id)["uploaded_items"]
    assert json.loads(uploaded) == {"plex1/Movies": "", "plex2/Movies": ""}


def test_a_collection_matched_on_a_server_without_uploads_reaches_one_with_them(
    db, tmp_path
):
    plexes = {"plex1": _Plex()}
    _refresh(db, "Movies", _plex_row())
    coll_id = _matched_collection(db, tmp_path, "plex3")

    result = _run(db, plexes, {"collections_cache": [coll_id]})

    assert (result["success"], plexes["plex1"].calls) == (True, [("Movies", None)])


def test_a_library_name_two_upload_servers_share_has_no_holder(db):
    _refresh(db, "Movies", _plex_row())
    _refresh(db, "Films", _plex_row("8", library="Films"))
    _refresh(db, "Movies", _plex_row("30", instance_name="plex2"), server="plex2")
    tv = _plex_row("31", library="TV", instance_name="plex2")
    _refresh(db, "TV", tv, server="plex2")

    holders = library_holders(db, ["plex1", "plex2"])

    assert holders == {"Films": "plex1", "TV": "plex2"}


def test_renamerr_stages_a_legacy_poster_once_for_a_library_two_servers_share(
    db, tmp_path, no_plex_refresh
):
    row_id, m = _applied_dune(db, tmp_path), _renamerr()
    m.config.plex_scope.append(
        PlexScope(instance="plex2", library_names=["Movies"], add_posters=True)
    )
    plexes = _two_servers_with_movies(db)

    staged = _staged_ids(m, db)
    _run(db, plexes, {"media_cache": staged})
    again = _staged_ids(m, db)

    assert (staged, again) == ([row_id], [])
