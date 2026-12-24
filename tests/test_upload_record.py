"""A poster's upload record: what a skip or an upload writes, and what a pass reads."""

import hashlib
import os
from pathlib import Path

import pytest

from backend.util.config import InstanceDetail, PlexScope
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from backend.util.plex_index import PlexMediaIndex
from tests.conftest import StubLogger
from tests.test_episode_cards import SHOW, _show_run
from tests.test_poster_plex_identity import (
    _Plex,
    _another_server_on_record,
    _dune,
    _items,
    _plex_row,
    _refresh,
    _renamerr,
    _staged_ids,
    _sync,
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


def _source(tmp_path):
    src = tmp_path / "source.jpg"
    src.write_bytes(b"source")
    return str(src)


def _touch(db, row_id):
    os.utime(db.media.get_by_id(row_id)["renamed_file"], (1, 1))


def test_same_bytes_after_a_touch_go_only_to_the_library_that_lacks_them(db, tmp_path):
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


def _reads(monkeypatch):
    """Every path the uploader opens from now on."""
    opened = []

    def spy(path, *args, **kwargs):
        opened.append(path)
        return open(path, *args, **kwargs)

    monkeypatch.setattr("backend.util.upload_posters.open", spy, raising=False)
    return opened


def test_an_mtime_skip_reads_neither_the_poster_nor_its_source(
    db, tmp_path, monkeypatch
):
    source, opened = _source(tmp_path), _reads(monkeypatch)
    row_id, plex = _dune(db, tmp_path, original_file=source), _Plex()
    poster = db.media.get_by_id(row_id)["renamed_file"]
    _refresh(db, "Movies", _plex_row())

    _sync(db, row_id, plex, [])
    first = set(opened)
    opened.clear()
    result = _sync(db, row_id, plex, [])

    assert first == {poster, source}
    assert result.reason == "File unchanged (mtime)"
    assert opened == []


def test_a_dry_run_reads_no_poster_file(db, tmp_path, monkeypatch):
    opened = _reads(monkeypatch)
    row_id = _dune(db, tmp_path, original_file=_source(tmp_path))
    _refresh(db, "Movies", _plex_row())

    result = _sync(db, row_id, _Plex(), [], dry_run=True)

    assert result.action == "updated"
    assert opened == []


def test_a_forced_run_reads_new_bytes_behind_an_unchanged_mtime(db, tmp_path):
    row_id = _dune(db, tmp_path)
    poster = db.media.get_by_id(row_id)["renamed_file"]
    os.utime(poster, (5, 5))
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, _Plex(), [])
    _another_server_on_record(db, row_id)
    with open(poster, "wb") as f:
        f.write(b"new-poster-bytes")
    os.utime(poster, (5, 5))
    new_hash, up = hashlib.sha256(b"new-poster-bytes").hexdigest(), _uploader(db, [])
    up.force = True
    index = PlexMediaIndex(db.plex.get_by_instance("plex1"))

    up._sync_single_asset(db.media.get_by_id(row_id), _Plex(), index, False)
    recorded = db.media.get_by_id(row_id)["file_hash"]

    assert recorded == new_hash
    assert _items(db, row_id) == {"plex1/Movies": "7:plex://movie/a"}


class _SourceReplacedDuringUpload(_Plex):
    """A source poster replaced (a sync, the user) while Plex takes the upload."""

    def __init__(self, source):
        super().__init__()
        self.source = source

    def upload_poster(self, **kwargs):
        taken = super().upload_poster(**kwargs)
        Path(self.source).write_bytes(b"source-v2")
        return taken


def test_a_source_replaced_while_plex_uploads_is_staged_again(
    db, tmp_path, no_plex_refresh
):
    source = _source(tmp_path)
    row_id = _dune(db, tmp_path, original_file=source)
    _refresh(db, "Movies", _plex_row())

    _sync(db, row_id, _SourceReplacedDuringUpload(source), [])
    recorded = db.media.get_by_id(row_id)["source_file_hash"]
    staged = _staged_ids(_renamerr(), db)

    assert recorded == hashlib.sha256(b"source").hexdigest()
    assert staged == [row_id]


def _staged_from(db, row_id, source):
    """Record that the staged poster was made from ``source`` as it is now."""
    db.media.update(
        asset_type="movie",
        title="Dune",
        year="2021",
        instance_name="radarr_main",
        id=row_id,
        staged_source=source,
        staged_source_mtime=os.path.getmtime(source),
    )


def _replace(source, content):
    Path(source).write_bytes(content)
    os.utime(source, (9, 9))


def test_a_source_replaced_between_staging_and_upload_is_staged_again(
    db, tmp_path, no_plex_refresh
):
    source, plex = _source(tmp_path), _Plex()
    row_id = _dune(db, tmp_path, original_file=source)
    _staged_from(db, row_id, source)
    _refresh(db, "Movies", _plex_row())
    _replace(source, b"source-v2")

    uploaded = _sync(db, row_id, plex, [])
    staged = _staged_ids(_renamerr(), db)

    assert (uploaded.action, plex.calls) == ("updated", [("Movies", "7")])
    assert staged == [row_id]


def test_a_source_replaced_before_a_same_bytes_skip_is_staged_again(
    db, tmp_path, no_plex_refresh
):
    source = _source(tmp_path)
    row_id = _dune(db, tmp_path, original_file=source)
    _staged_from(db, row_id, source)
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, _Plex(), [])
    _touch(db, row_id)
    _replace(source, b"source-v2")

    skip = _sync(db, row_id, _Plex(), [])
    staged = _staged_ids(_renamerr(), db)

    assert skip.reason == "File unchanged"
    assert staged == [row_id]


@pytest.mark.parametrize(
    "picked, newer_gone", [(True, False), (True, True), (False, False)]
)
def test_the_earlier_poster_matched_again_during_an_upload_is_staged(
    db, tmp_path, no_plex_refresh, picked, newer_gone
):
    earlier, newer = _source(tmp_path), tmp_path / "newer.jpg"
    row_id = _dune(db, tmp_path, original_file=earlier)
    _staged_from(db, row_id, earlier)
    _refresh(db, "Movies", _plex_row())
    _sync(db, row_id, _Plex(), [])
    newer.write_bytes(b"newer")
    os.utime(newer, (9, 9))
    os.utime(earlier, (9, 9))
    # The run staged the newer poster, then a pick or a match took the earlier one.
    _staged_from(db, row_id, str(newer))
    db.media.set_user_confirmed(row_id, picked)
    Path(db.media.get_by_id(row_id)["renamed_file"]).write_bytes(b"newer")
    if newer_gone:
        newer.unlink()

    uploaded = _sync(db, row_id, _Plex(), [])
    staged = _staged_ids(_renamerr(), db)

    assert uploaded.action == "updated"
    assert staged == [row_id]


def test_an_unchanged_source_stages_nothing_after_its_upload(
    db, tmp_path, no_plex_refresh
):
    source = _source(tmp_path)
    row_id = _dune(db, tmp_path, original_file=source)
    _staged_from(db, row_id, source)
    _refresh(db, "Movies", _plex_row())

    _sync(db, row_id, _Plex(), [])
    staged = _staged_ids(_renamerr(), db)

    assert staged == []


class _TvPlex(_Plex):
    """A Plex server with one TV library; keeps the bytes of each upload."""

    sent = []

    def get_libraries(self):
        return ["TV"]

    def section_type(self, name):
        return "show"

    def upload_poster(self, *, poster_path, **kwargs):
        self.sent.append(Path(poster_path).read_bytes())
        return True


def _to_plex_mode(tmp_path, monkeypatch, cfg):
    """The user changes the apply method from Kometa to Plex."""
    cfg.poster_renamerr.apply_method = "plex"
    cfg.poster_renamerr.run_asset_renamerr = False
    cfg.poster_renamerr.plex_scope = [
        PlexScope(instance="plex1", library_names=["TV"], add_posters=True)
    ]
    cfg.instances.plex = {"plex1": InstanceDetail(url="http://plex1", api="k")}
    monkeypatch.setattr(_TvPlex, "sent", [])
    monkeypatch.setattr("backend.util.upload_posters.load_config", lambda: cfg)
    monkeypatch.setattr(
        "backend.util.upload_posters.PlexClient", lambda *a, **k: _TvPlex()
    )
    show = {
        "plex_id": "7",
        "plex_guid": "plex://show/a",
        "instance_name": "plex1",
        "library_name": "TV",
        "asset_type": "show",
        "title": "The Agency",
        "normalized_title": "theagency",
        "season_number": None,
        "year": "2024",
        "guids": {"tvdb": "430769"},
        "labels": [],
    }
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.plex.sync_for_library("plex1", "TV", [show])


@pytest.mark.parametrize("action", ["copy", "move"])
def test_a_better_poster_kept_after_its_file_went_stays_in_plex(
    tmp_path, monkeypatch, no_plex_refresh, action
):
    drives = {"CL2K": {f"{SHOW}.jpg": b"lesser"}, "MM2K": {f"{SHOW}.jpg": b"best"}}
    m, staged, cfg = _show_run(tmp_path, monkeypatch, drives)
    cfg.poster_renamerr.action_type = action
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink(missing_ok=True)
    m.run()
    kept = staged.read_bytes()
    _to_plex_mode(tmp_path, monkeypatch, cfg)

    for _ in range(3):
        m.run()

    assert kept == b"best"
    assert _TvPlex.sent == [b"best"]


def test_two_albums_of_one_title_each_keep_their_own_record(db):
    name = normalize_titles("Greatest Hits")
    album = {"title": "Greatest Hits", "normalized_title": name, "year": None}
    rows = [
        {**album, "musicbrainz_id": f"mb-{a}", "parent_title": a}
        for a in ("Queen", "ABBA")
    ]
    db.media.sync_for_instance("Music", "lidarr", "album", rows)
    ids = [row["id"] for row in db.media.get_by_instance("Music")]

    for row_id in ids:
        up, asset = _uploader(db, []), db.media.get_by_id(row_id)
        up._update_asset_database(asset, f"hash-{row_id}", uploaded_items="{}")

    recorded = [db.media.get_by_id(i)["file_hash"] for i in ids]
    assert len(ids) == 2
    assert recorded == [f"hash-{i}" for i in ids]
