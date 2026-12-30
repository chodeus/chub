"""Restaging: a gone poster gives way, an update follows, a pick frees its folder."""

import json
import os
import time
from types import SimpleNamespace

import pytest

from backend.modules import poster_renamerr
from backend.modules.poster_renamerr import PosterRenamerr
from backend.modules.poster_staging import note_source_mtime, staged_from_elsewhere
from backend.util.database import ChubDB
from backend.util.poster_jobs import _adhoc_rename_and_post
from tests.conftest import StubLogger, discord_text
from tests.test_episode_cards import FOLDER, SHOW, _show_run
from tests.test_poster_renamerr import _centre, _solid_jpeg


def _renames(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        row = db.media.execute_query(
            "SELECT rename_history FROM media_cache", fetch_one=True
        )
    return len(json.loads(row["rename_history"]))


PICK = "The Agency (2024) {tvdb-430769}.jpg"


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
    (tmp_path / "CL2K" / f"{SHOW}.jpg").unlink(missing_ok=True)  # moved, or deleted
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


@pytest.mark.parametrize("action, shown", [("copy", b"lower"), ("move", b"top")])
def test_a_gone_poster_of_a_drive_no_longer_scanned_stays_only_under_move(
    tmp_path, monkeypatch, action, shown
):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"lower"}, "MM2K": {f"{SHOW}.jpg": b"top"}},
    )
    cfg.poster_renamerr.action_type = action
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink(missing_ok=True)
    cfg.poster_renamerr.source_dirs = [str(tmp_path / "CL2K")]

    m.run()

    assert staged.read_bytes() == shown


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


def test_a_gone_poster_stays_while_nothing_else_matches(tmp_path):
    drive = tmp_path / "MM2K"
    drive.mkdir()
    row = {
        "asset_type": "show",
        "title": "The Agency",
        "normalized_title": "theagency",
        "year": 2024,
        "tmdb_id": 219971,
        "season_number": None,
        "staged_source": str(drive / f"{SHOW}.jpg"),
        "original_file": str(drive / "The Agency (2024).jpg"),
    }

    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        restage = staged_from_elsewhere(row, "copy", lambda: [(str(drive), False)], db)

    assert restage is False


def test_a_gone_yearless_poster_gives_way_once_an_id_poster_appears(
    tmp_path, monkeypatch
):
    m, _staged, _cfg = _show_run(
        tmp_path,
        monkeypatch,
        {
            "ID": {},
            "YEARED": {"The Agency (2024) - Season 1.jpg": b"yeared"},
            "TOP": {"The Agency - Season 1.jpg": b"yearless"},
        },
    )
    season = _add_season(tmp_path, 1)
    m.run()
    first = season.read_bytes()
    (tmp_path / "TOP" / "The Agency - Season 1.jpg").unlink()
    (tmp_path / "ID" / f"{SHOW} - Season 1.jpg").write_bytes(b"by id")

    m.run()

    assert (first, season.read_bytes()) == (b"yearless", b"yeared")


def test_a_gone_id_poster_outranks_a_title_one_beside_it(tmp_path, monkeypatch):
    m, _staged, _cfg = _show_run(
        tmp_path,
        monkeypatch,
        {
            "CL2K": {
                f"{SHOW} - Season 1.jpg": b"by id",
                "The Agency (2024) - Season 1.jpg": b"by title",
            }
        },
    )
    season = _add_season(tmp_path, 1)
    m.run()
    (tmp_path / "CL2K" / f"{SHOW} - Season 1.jpg").unlink()

    m.run()

    assert season.read_bytes() == b"by id"


def test_a_pick_made_in_a_dry_run_lands_once_it_ends(tmp_path, monkeypatch):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {PICK: b"pick"}, "MM2K": {f"{SHOW}.jpg": b"auto"}},
    )
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink()  # outranks the pick, gone or not
    cfg.poster_renamerr.dry_run = True
    _pick(tmp_path)
    cfg.poster_renamerr.dry_run = False

    m.run()

    assert staged.read_bytes() == b"pick"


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


def test_a_poster_staged_before_mtimes_were_kept_compares_exactly_after_a_run(
    tmp_path, monkeypatch
):
    m, staged, _cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"v1"}}
    )
    m.run()
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query("UPDATE media_cache SET staged_source_mtime = NULL")
    m.run()
    _rewrite(tmp_path / "CL2K" / f"{SHOW}.jpg", b"v2", -3600)  # synced, dated earlier

    m.run()

    assert staged.read_bytes() == b"v2"


def test_a_poster_updated_while_its_row_was_unmatched_is_staged_again(
    tmp_path, monkeypatch
):
    m, staged, _cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"v1"}}
    )
    m.run()
    ids = "tmdb_id=219971, tvdb_id=430769, imdb_id='tt26656917'"
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query("UPDATE media_cache SET staged_source_mtime = NULL")
        db.media.execute_query(
            "UPDATE media_cache SET tmdb_id=1, tvdb_id=2, imdb_id='tt3'"
        )
    _rewrite(tmp_path / "CL2K" / f"{SHOW}.jpg", b"v2", 60)
    m.run()  # unmatched: nobody judged its staged file current
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query(f"UPDATE media_cache SET {ids}")

    m.run()

    assert staged.read_bytes() == b"v2"


def test_a_collection_records_its_source_mtime_on_its_own_row(tmp_path):
    poster = tmp_path / "Alien Collection.jpg"
    poster.write_bytes(b"x")
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.collection.upsert({"title": "Alien", "library_name": "Films"}, "plex")
        collection = dict(db.collection.get_unmatched()[0], asset_type="collection")
        db.media.upsert({"title": "Dune", "year": 2021}, "movie", "radarr", "radarr1")
        movie = db.media.get_unmatched()[0]
        source = {"matched": 1, "staged_source": str(poster)}
        note_source_mtime(dict(collection, **source), db)
        recorded = (
            db.collection.get_by_id(collection["id"])["staged_source_mtime"],
            db.media.get_by_id(movie["id"])["staged_source_mtime"],
        )

    assert movie["id"] == collection["id"]  # the ids a wrong table would cross
    assert recorded == (os.path.getmtime(poster), None)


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
    assert sent[0]["redone"] == 1
    assert discord_text("poster_renamerr", sent[0]) == {
        "": "No new posters this run; Border Replacerr updated 1."
    }
    assert shown == "blue"


def test_with_borders_a_webhook_tells_a_poster_once(tmp_path, monkeypatch):
    m, staged, cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": _solid_jpeg((255, 0, 0))}}
    )
    cfg.poster_renamerr.run_border_replacerr = True
    cfg.poster_renamerr.run_asset_renamerr = False
    cfg.border_replacerr.border_workers = 1
    cfg.border_replacerr.border_colors = ["#00FF00"]
    sent = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        show = dict(db.media.get_by_id(1))

    results = [_adhoc_rename_and_post(m, [show], StubLogger(), job_id=n) for n in (1, 2)]

    assert [r["success"] for r in results] == [True, True]
    assert staged.read_bytes() != (tmp_path / "CL2K" / f"{SHOW}.jpg").read_bytes()  # bordered
    assert [discord_text("poster_renamerr", out) for out in sent] == [
        {"Shows: 1 got a new poster": "• The Agency (2024)"}
    ]


def _told_by_a_run(m, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "backend.modules.poster_renamerr.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )
    m.run()
    return discord_text("poster_renamerr", sent[0])


def _told_by_a_webhook(m, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "backend.util.notification.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )
    m.full_config.poster_renamerr.run_asset_renamerr = False
    with poster_renamerr.ChubDB(StubLogger()) as db:
        show = dict(db.media.get_by_id(1))
    _adhoc_rename_and_post(m, [show], StubLogger(), job_id=1)
    return discord_text("poster_renamerr", sent[0])


def test_a_poster_that_kept_its_name_is_told_with_only_renames_logged(tmp_path, monkeypatch):
    m, _, cfg = _show_run(tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"poster"}})
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query("UPDATE media_cache SET folder = ?", (SHOW,))
    cfg.poster_renamerr.asset_folders = False
    cfg.poster_renamerr.print_only_renames = True

    told = _told_by_a_run(m, monkeypatch)

    assert os.listdir(tmp_path / "assets") == [f"{SHOW}.jpg"]
    assert told == {"Shows: 1 got a new poster": "• The Agency (2024)"}
    logged = "\n".join(m.logger.messages["info"])
    assert "No shows to rename" in logged and "-not-renamed->" not in logged


@pytest.mark.parametrize("webhook", [False, True])
def test_a_poster_the_border_pass_could_not_write_is_told(tmp_path, monkeypatch, webhook):
    m, staged, cfg = _show_run(tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"no image"}})
    cfg.poster_renamerr.run_border_replacerr = True
    cfg.border_replacerr.border_workers = 1
    cfg.border_replacerr.border_colors = ["#00FF00"]

    told = (_told_by_a_webhook if webhook else _told_by_a_run)(m, monkeypatch)

    assert not staged.exists()
    assert told == {
        "": "No new posters this run.\n1 poster could not be placed: see the server log"
    }


def test_a_poster_that_could_not_be_written_is_told(tmp_path, monkeypatch):
    m, staged, _ = _show_run(tmp_path, monkeypatch, {"CL2K": {f"{SHOW}.jpg": b"poster"}})
    staged.parent.write_bytes(b"a file where the title's folder goes")

    told = _told_by_a_run(m, monkeypatch)

    assert told == {
        "": "No new posters this run.\n1 poster could not be placed: see the server log"
    }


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
    unchanged = m._needs_staging(row, db)
    _rewrite(poster, b"v2", -3600)
    updated = m._needs_staging(row, db)

    assert (unchanged, updated) == (False, True)


def _history(tmp_path, instance):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        row = db.media.execute_query(
            "SELECT rename_history FROM media_cache WHERE instance_name=?",
            (instance,),
            fetch_one=True,
        )
    return len(json.loads(row["rename_history"] or "[]"))


def _two_instances(tmp_path, monkeypatch, action="copy"):
    """Two instances' rows of the show staged to one folder; a pick waits on CL2K."""
    m, shared, cfg = _show_run(
        tmp_path, monkeypatch, {"CL2K": {PICK: b"pick"}, "MM2K": {}}
    )
    cfg.poster_renamerr.action_type = action
    (tmp_path / "MM2K" / f"{SHOW}.jpg").write_bytes(b"auto")
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        show = dict(db.media.execute_query("SELECT * FROM media_cache", fetch_one=True))
        del show["id"]
        db.media.upsert(show, "show", "sonarr", "sonarr2")
    cfg.poster_renamerr.instances = ["sonarr1", "sonarr2"]
    m.run()
    return m, shared


def _pick(tmp_path, instance="sonarr1"):
    """``instance``'s row picks the CL2K poster, through the picker's own endpoint."""
    from backend.api.posters.matching import apply_match

    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        row = db.media.execute_query(
            "SELECT id FROM media_cache WHERE instance_name=?",
            (instance,),
            fetch_one=True,
        )
        pick = db.poster.execute_query(
            "SELECT id FROM poster_cache WHERE file LIKE '%CL2K%'", fetch_one=True
        )
        apply_match(row["id"], pick["id"], "media", StubLogger(), db)


def _rename_folder(tmp_path, instance):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query(
            "UPDATE media_cache SET folder='The Agency' WHERE instance_name=?",
            (instance,),
        )


@pytest.mark.parametrize("action", ["copy", "hardlink", "move"])
def test_a_kept_poster_whose_file_is_gone_follows_a_folder_rename_and_stays(
    tmp_path, monkeypatch, action
):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"lesser"}, "MM2K": {f"{SHOW}.jpg": b"best"}},
    )
    cfg.poster_renamerr.action_type = action
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink(missing_ok=True)  # moved, or deleted
    _rename_folder(tmp_path, "sonarr1")

    m.run()

    moved = tmp_path / "assets" / "The Agency" / "poster.jpg"
    lesser = tmp_path / "CL2K" / f"{SHOW}.jpg"
    assert (moved.read_bytes(), staged.exists(), lesser.exists()) == (
        b"best",
        False,
        True,
    )
    _rewrite(lesser, b"lesser, updated", 60)

    m.run()

    assert moved.read_bytes() == b"best"


def test_under_symlink_a_gone_poster_gives_way(tmp_path, monkeypatch):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"lesser"}, "MM2K": {f"{SHOW}.jpg": b"best"}},
    )
    cfg.poster_renamerr.action_type = "symlink"
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink()

    m.run()

    assert staged.read_bytes() == b"lesser"


def test_with_borders_a_renamed_folder_gets_the_poster_still_on_disk(
    tmp_path, monkeypatch
):
    m, _staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {
            "CL2K": {f"{SHOW}.jpg": _solid_jpeg((255, 0, 0))},
            "MM2K": {f"{SHOW}.jpg": _solid_jpeg((0, 0, 255))},
        },
    )
    cfg.poster_renamerr.run_border_replacerr = True
    cfg.border_replacerr.border_workers = 1
    m.run()
    (tmp_path / "MM2K" / f"{SHOW}.jpg").unlink()
    _rename_folder(tmp_path, "sonarr1")

    m.run()

    assert _centre(tmp_path / "assets" / "The Agency" / "poster.jpg") == "red"


def test_a_pick_leaving_a_shared_folder_frees_the_other_instance(tmp_path, monkeypatch):
    m, shared = _two_instances(tmp_path, monkeypatch)
    _pick(tmp_path)
    _rename_folder(tmp_path, "sonarr1")

    m.run()
    m.run()

    moved = tmp_path / "assets" / "The Agency" / "poster.jpg"
    assert (shared.read_bytes(), moved.read_bytes()) == (b"auto", b"pick")
    assert shared.parent.name == FOLDER


def test_a_poster_leaving_a_shared_folder_leaves_the_other_row_as_it_was(
    tmp_path, monkeypatch
):
    m, shared = _two_instances(tmp_path, monkeypatch)
    _rename_folder(tmp_path, "sonarr1")

    m.run()

    assert (shared.read_bytes(), _history(tmp_path, "sonarr2")) == (b"auto", 1)


def test_a_pick_updated_in_place_leaves_the_rows_it_holds(tmp_path, monkeypatch):
    m, shared = _two_instances(tmp_path, monkeypatch)
    _pick(tmp_path)
    _rewrite(tmp_path / "CL2K" / PICK, b"pick v2", 60)

    m.run()
    m.run()

    assert (shared.read_bytes(), _history(tmp_path, "sonarr2")) == (b"pick v2", 1)


def test_a_dry_run_pick_of_a_new_row_on_a_shared_folder_lands_once_it_ends(
    tmp_path, monkeypatch
):
    m, shared, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {PICK: b"pick"}, "MM2K": {f"{SHOW}.jpg": b"auto"}},
    )
    m.run()
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        show = dict(db.media.execute_query("SELECT * FROM media_cache", fetch_one=True))
        for column in ("id", "renamed_file", "staged_source", "staged_source_mtime"):
            del show[column]
        db.media.upsert(show, "show", "sonarr", "sonarr2")  # a second instance, new
    cfg.poster_renamerr.instances = ["sonarr1", "sonarr2"]
    cfg.poster_renamerr.dry_run = True
    _pick(tmp_path, "sonarr2")
    cfg.poster_renamerr.dry_run = False

    m.run()

    assert shared.read_bytes() == b"pick"
