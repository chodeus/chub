"""A poster's upload record: what a skip or an upload writes, and what a pass reads."""

import os

import pytest

from backend.util.database import ChubDB
from tests.conftest import StubLogger
from tests.test_poster_plex_identity import (
    _Plex,
    _dune,
    _items,
    _plex_row,
    _refresh,
    _renamerr,
    _staged_ids,
    _sync,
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


def _source(tmp_path):
    src = tmp_path / "source.jpg"
    src.write_bytes(b"source")
    return str(src)


def _touch(db, row_id):
    os.utime(db.media.get_by_id(row_id)["renamed_file"], (1, 1))


def test_same_bytes_after_a_touch_go_only_to_the_library_that_lacks_them(
    db, tmp_path
):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, plex, [])
    _refresh(db, "Movies 4K", _plex_row(plex_id="8", library="Movies 4K"))
    _touch(db, row_id)

    backfill = _sync(db, row_id, plex, [])
    items = _items(db, row_id)
    after = _sync(db, row_id, plex, [])

    assert backfill.action == "updated"
    assert plex.calls == [("Movies", "7"), ("Movies 4K", "8")]
    assert items == {
        "plex1/Movies": "7:plex://movie/a",
        "plex1/Movies 4K": "8:plex://movie/a",
    }
    assert after.reason == "File unchanged (mtime)"


def test_a_poster_gone_from_disk_fails_and_keeps_its_record(db, tmp_path):
    row_id, plex = _dune(db, tmp_path), _Plex()
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, plex, [])
    before = db.media.get_by_id(row_id)
    os.remove(before["renamed_file"])

    result = _sync(db, row_id, plex, [])
    after = db.media.get_by_id(row_id)

    assert (result.action, result.reason) == ("failed", "Could not read poster file")
    assert plex.calls == [("Movies", "7")]
    assert after == before


def test_an_upload_records_its_source_so_the_next_renamerr_pass_stages_nothing(
    db, tmp_path, no_plex_refresh
):
    row_id = _dune(db, tmp_path, original_file=_source(tmp_path))
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, _Plex(), [])

    staged = _staged_ids(_renamerr(), db)

    assert staged == []


def test_a_same_bytes_skip_records_its_source_so_renamerr_stages_nothing(
    db, tmp_path, no_plex_refresh
):
    row_id = _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, _Plex(), [])
    db.media.update(
        asset_type="movie",
        title="Dune",
        year="2021",
        instance_name="radarr_main",
        id=row_id,
        original_file=_source(tmp_path),
    )
    _touch(db, row_id)

    skip = _sync(db, row_id, _Plex(), [])
    staged = _staged_ids(_renamerr(), db)

    assert skip.reason == "File unchanged"
    assert staged == []
