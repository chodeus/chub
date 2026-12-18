"""A staged poster gives way to a better one once its file is gone; updates follow."""

import json
import os
import time
from types import SimpleNamespace

import pytest

from backend.modules.poster_renamerr import PosterRenamerr
from backend.modules.poster_staging import staged_from_elsewhere
from backend.util.database import ChubDB
from tests.conftest import StubLogger
from tests.test_episode_cards import FOLDER, SHOW, _show_run
from tests.test_poster_renamerr import _centre, _solid_jpeg


def _renames(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        row = db.media.execute_query(
            "SELECT rename_history FROM media_cache", fetch_one=True
        )
    return len(json.loads(row["rename_history"]))


def _rewrite(path, data, shift):
    """Write ``data`` to ``path`` dated ``shift`` seconds from now, as a sync would."""
    path.write_bytes(data)
    when = time.time() + shift
    os.utime(path, (when, when))


@pytest.mark.parametrize("action", ["copy", "move"])
def test_a_better_poster_replaces_one_whose_file_is_gone(tmp_path, monkeypatch, action):
    m, staged, cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"first"}, "MM2K": {}}
    )
    cfg.poster_renamerr.action_type = action
    m.run()
    (tmp_path / "CL2K" / f"{SHOW}.jpg").unlink(missing_ok=True)  # a move took it
    (tmp_path / "MM2K" / f"{SHOW}.jpg").write_bytes(b"better")

    m.run()

    assert staged.read_bytes() == b"better"


def test_a_lesser_poster_never_replaces_one_whose_file_is_gone(tmp_path, monkeypatch):
    m, staged, _cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"lesser"}, "MM2K": {f"{SHOW}.jpg": b"best"}},
    )
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink()

    m.run()

    assert staged.read_bytes() == b"best"


def _add_season(tmp_path, number):
    """Season ``number`` of the show _show_run keeps; returns its staged path."""
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        show = db.media.execute_query("SELECT * FROM media_cache", fetch_one=True)
        record = {k: show[k] for k in ("title", "normalized_title", "year", "folder")}
        ids = {k: show[k] for k in ("tmdb_id", "tvdb_id", "imdb_id")}
        record.update(ids, alternate_titles="[]", season_number=number, has_content=1)
        db.media.upsert(record, "show", "sonarr", "sonarr1")
    return tmp_path / "assets" / show["folder"] / f"Season{number:02d}.jpg"


def test_an_id_poster_gone_outranks_a_yearless_one_on_a_higher_drive(
    tmp_path, monkeypatch
):
    m, _staged, _cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW} - Season 1.jpg": b"by id"}, "MM2K": {}},
    )
    season = _add_season(tmp_path, 1)
    m.run()
    (tmp_path / "CL2K" / f"{SHOW} - Season 1.jpg").unlink()
    (tmp_path / "MM2K" / "The Agency - Season 1.jpg").write_bytes(b"yearless")

    m.run()

    assert season.read_bytes() == b"by id"


def test_a_renamed_poster_in_the_same_drive_is_staged_again(tmp_path, monkeypatch):
    m, staged, _cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"old name"}}
    )
    m.run()
    (tmp_path / "CL2K" / f"{SHOW}.jpg").unlink()
    (tmp_path / "CL2K" / "The Agency (2024) {tvdb-430769}.jpg").write_bytes(b"new")

    m.run()

    assert staged.read_bytes() == b"new"


def test_a_poster_from_a_drive_no_longer_scanned_gives_way(tmp_path, monkeypatch):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"lower"}, "MM2K": {f"{SHOW}.jpg": b"top"}},
    )
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink()
    cfg.poster_renamerr.source_dirs = [str(tmp_path / "CL2K")]

    m.run()

    assert staged.read_bytes() == b"lower"


def test_a_gone_poster_of_other_ids_gives_way(tmp_path, monkeypatch):
    m, staged, _cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {}, "MM2K": {f"{SHOW}.jpg": b"wrong show"}}
    )
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink()
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query(  # as an arr sync writes corrected ids
            "UPDATE media_cache SET tmdb_id=1, tvdb_id=2, imdb_id='tt3'"
        )
    (tmp_path / "CL2K" / "The Agency (2024) {tvdb-2}.jpg").write_bytes(b"right")

    m.run()

    assert staged.read_bytes() == b"right"


def test_a_poster_kept_when_the_match_is_outside_every_drive(tmp_path):
    drive = tmp_path / "MM2K"
    drive.mkdir()
    row = {
        "title": "The Agency",
        "normalized_title": "theagency",
        "year": 2024,
        "tmdb_id": 219971,
        "season_number": None,
        "staged_source": str(drive / f"{SHOW}.jpg"),
        "original_file": str(tmp_path / "picked" / "The Agency.jpg"),
    }

    restage = staged_from_elsewhere(row, "copy", lambda: [(str(drive), False)])

    assert restage is False


@pytest.mark.parametrize("action", ["copy", "hardlink"])
def test_a_poster_updated_under_the_same_name_is_staged_again(
    tmp_path, monkeypatch, action
):
    m, staged, cfg = _show_run(tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"v1"}})
    cfg.poster_renamerr.action_type = action
    m.run()
    source = tmp_path / "CL2K" / f"{SHOW}.jpg"
    fresh = tmp_path / "CL2K" / "download.tmp"
    _rewrite(fresh, b"v2", -3600)  # uploaded before it was staged, synced since
    os.replace(fresh, source)

    m.run()

    assert staged.read_bytes() == b"v2"
    assert _renames(tmp_path) == 2


@pytest.mark.parametrize("rewritten", [False, True], ids=["unchanged", "rewritten"])
def test_a_poster_staged_before_mtimes_were_kept(tmp_path, monkeypatch, rewritten):
    m, staged, _cfg = _show_run(tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"v1"}})
    m.run()
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query("UPDATE media_cache SET staged_source_mtime = NULL")
    if rewritten:
        _rewrite(tmp_path / "CL2K" / f"{SHOW}.jpg", b"v2", 60)

    m.run()

    shown = staged.read_bytes()
    assert (shown, _renames(tmp_path)) == ((b"v2", 2) if rewritten else (b"v1", 1))


def test_with_borders_a_rewritten_source_is_bordered_not_listed(tmp_path, monkeypatch):
    m, staged, cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": _solid_jpeg((255, 0, 0))}}
    )
    cfg.poster_renamerr.run_border_replacerr = True
    cfg.border_replacerr.border_workers = 1
    sent = []
    monkeypatch.setattr(
        "backend.modules.poster_renamerr.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )
    m.run()
    _rewrite(tmp_path / "CL2K" / f"{SHOW}.jpg", _solid_jpeg((0, 0, 255)), 60)
    sent.clear()

    m.run()

    shown = _centre(staged)
    assert not any(sent[0].values())  # no poster listed as renamed
    assert shown == "blue"


def test_a_collection_poster_updated_under_the_same_name_is_staged_again(tmp_path):
    m = PosterRenamerr(logger=StubLogger())
    m.config = SimpleNamespace(
        destination_dir=str(tmp_path / "assets"),
        asset_folders=False,
        dry_run=False,
        run_border_replacerr=False,
        action_type="copy",
    )
    poster = tmp_path / "Alien Collection.jpg"
    poster.write_bytes(b"v1")
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.collection.upsert({"title": "Alien", "library_name": "Films"}, "plex")
        cid = db.collection.get_unmatched()[0]["id"]
        db.collection.execute_query(  # as the match step leaves it
            "UPDATE collections_cache SET original_file=? WHERE id=?",
            (str(poster), cid),
        )
        item = dict(db.collection.get_by_id(cid), asset_type="collection")
        staged = m._staged_dest(item)
        os.makedirs(os.path.dirname(staged), exist_ok=True)
        open(staged, "wb").close()
        m._record_staged(item, db, staged)
        row = dict(db.collection.get_by_id(cid), asset_type="collection")
    unchanged = m._needs_staging(row)
    _rewrite(poster, b"v2", -3600)

    assert (unchanged, m._needs_staging(row)) == (False, True)


def test_a_pick_leaving_a_shared_folder_frees_the_other_instance(tmp_path, monkeypatch):
    from backend.api.posters.matching import apply_match

    m, shared, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {"The Agency (2024) {tvdb-430769}.jpg": b"pick"}, "MM2K": {}},
    )
    (tmp_path / "MM2K" / f"{SHOW}.jpg").write_bytes(b"auto")
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        show = dict(db.media.execute_query("SELECT * FROM media_cache", fetch_one=True))
        del show["id"]
        db.media.upsert(show, "show", "sonarr", "sonarr2")
    cfg.poster_renamerr.instances = ["sonarr1", "sonarr2"]
    m.run()
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        row = db.media.execute_query(
            "SELECT id FROM media_cache WHERE instance_name='sonarr1'", fetch_one=True
        )
        pick = db.poster.execute_query(
            "SELECT id FROM poster_cache WHERE file LIKE '%CL2K%'", fetch_one=True
        )
        apply_match(row["id"], pick["id"], "media", StubLogger(), db)
        db.media.execute_query(  # sonarr1 renamed the show's folder
            "UPDATE media_cache SET folder='The Agency' WHERE id=?", (row["id"],)
        )

    m.run()
    m.run()

    moved = tmp_path / "assets" / "The Agency" / "poster.jpg"
    assert (shared.read_bytes(), moved.read_bytes()) == (b"auto", b"pick")
    assert shared.parent.name == FOLDER
