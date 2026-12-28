"""Episode title cards never stand in for a poster, and a changed match restages."""

import json
import os
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.modules.poster_renamerr import PosterRenamerr, build_asset_record
from backend.util import constants
from backend.util.connector import SyncResult
from backend.util.database import ChubDB
from backend.util.database.schema import SchemaManager
from tests.conftest import StubLogger
from tests.test_poster_renamerr import _centre, _solid_jpeg

IDS = "{tmdb-219971} {tvdb-430769} {imdb-tt26656917}"
SHOW = f"The Agency (2024) {IDS}"
FOLDER = "The Agency (2024) {tmdb-219971}"


@pytest.mark.parametrize(
    "folder, name, kind",
    [
        ("cards", f"{SHOW} - S02E10.jpg", "card"),
        ("Solen", f"{SHOW} - S02E10.jpg", "card"),
        ("Solen", f"{SHOW}_s1e2.jpg", "card"),
        ("Solen", f"{SHOW} S01E01.jpg", "card"),
        ("Solen", f"{SHOW}_S02E10_Pilot.jpg", "card"),
        ("Solen", f"{SHOW} - S02E10E11.jpg", "card"),
        ("Solen", f"{SHOW} - S02E10-E11.jpg", "card"),
        ("Solen", f"{SHOW} - S01E05 - Background Check.jpg", "card"),
        ("Solen", f"{SHOW}_S01E05_background.jpg", "card"),
        ("cards", f"{SHOW} - Season 1.jpg", "card"),
        ("logos", "Lionsgate Collection.png", "logo"),
        ("backgrounds", "Studio Ghibli Collection.jpg", "background"),
        ("backgrounds", f"{SHOW} - Logo.png", "logo"),
        ("Solen", f"{SHOW}.jpg", "poster"),
        ("Solen", f"{SHOW} - Season 1.jpg", "poster"),
        ("Solen", "Open Season 2 (2008).jpg", "poster"),
        (FOLDER, "S02E10.jpg", "card"),
        ("cards", "S02E10.jpg", "card"),
        ("Solen", "S02E10.jpg", "card"),
    ],
)
def test_each_file_takes_its_own_kind(folder, name, kind):
    record = build_asset_record(name, f"/drives/{folder}")
    assert record["image_type"] == kind


def _show_run(tmp_path, monkeypatch, drives):
    """Real PosterRenamerr.run() over `drives` (name -> {path: bytes}); last on top."""
    from backend.util.config import ChubConfig

    roots = []
    for drive, files in drives.items():
        (tmp_path / drive).mkdir()
        for rel, data in files.items():
            path = tmp_path / drive / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        roots.append(str(tmp_path / drive))
    posters, logos = tmp_path / "assets", tmp_path / "logos"
    posters.mkdir()
    logos.mkdir()
    db_path = str(tmp_path / "chub.db")
    with ChubDB(StubLogger(), db_path=db_path) as db:
        db.media.upsert(
            {
                "title": "The Agency",
                "normalized_title": "theagency",
                "alternate_titles": "[]",
                "year": 2024,
                "tmdb_id": 219971,
                "tvdb_id": 430769,
                "imdb_id": "tt26656917",
                "folder": FOLDER,
                "status": "continuing",
                "has_content": 1,
            },
            "show",
            "sonarr",
            "sonarr1",
        )
    cfg = ChubConfig()
    cfg.poster_renamerr.source_dirs = roots
    cfg.poster_renamerr.destination_dir = str(posters)
    cfg.poster_renamerr.asset_folders = True
    cfg.poster_renamerr.instances = ["sonarr1"]
    cfg.poster_renamerr.run_asset_renamerr = True
    cfg.asset_renamerr.sources = ["local"]
    cfg.asset_renamerr.asset_types = ["logo"]
    cfg.asset_renamerr.apply_method = "kometa"
    cfg.asset_renamerr.destination_dir = str(logos)
    cfg.asset_renamerr.instances = ["sonarr1"]
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: cfg)

    class _OpenDB:
        def __init__(self, *a, **k):
            self._ctx = ChubDB(StubLogger(), db_path=db_path)

        def __enter__(self):
            return self._ctx.__enter__()

        def __exit__(self, *a):
            return self._ctx.__exit__(*a)

    synced = [SyncResult(instance_name="sonarr1", instance_type="sonarr", success=True)]
    arr = SimpleNamespace(
        update_arr_database=lambda: synced, update_collections_database=lambda: None
    )
    for module in ("poster_renamerr", "sync_gdrive", "border_replacerr"):
        monkeypatch.setattr(f"backend.modules.{module}.ChubDB", _OpenDB)
    monkeypatch.setattr("backend.modules.poster_renamerr.Connector", lambda **k: arr)
    monkeypatch.setattr(
        "backend.modules.poster_renamerr.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=lambda out: None),
    )
    return PosterRenamerr(logger=StubLogger()), posters / FOLDER / "poster.jpg", cfg


def _cached_kinds(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        rows = db.poster.execute_query(
            "SELECT image_type FROM poster_cache", fetch_all=True
        )
    return sorted(r["image_type"] for r in rows)


def _apply_through(tmp_path, monkeypatch, cfg, poster_apply, asset_apply):
    """Each module's apply method as given; Plex stubbed at its client. Returns uploads."""
    from backend.util.config import InstanceDetail, PlexScope

    uploads = []

    class FakePlex:
        def __init__(self, *a, **k):
            pass

        def is_connected(self):
            return True

        def section_type(self, library_name):
            return "show"

        def upload_poster(self, **kw):
            uploads.append(("poster", Path(kw["poster_path"]).read_bytes()))
            return True

        def upload_logo(self, library_name, item_title, *, filepath=None, **kw):
            uploads.append(("logo", Path(filepath).read_bytes()))
            return True

        def remove_label(self, *a, **k):
            return True

    cfg.instances.plex["plex1"] = InstanceDetail(url="http://plex:32400", api="x")
    scope = [PlexScope(instance="plex1", library_names=["TV"], add_posters=True)]
    cfg.poster_renamerr.apply_method = poster_apply
    cfg.poster_renamerr.plex_scope = scope
    cfg.asset_renamerr.apply_method = asset_apply
    cfg.asset_renamerr.plex_scope = scope
    monkeypatch.setattr("backend.util.upload_posters.load_config", lambda: cfg)
    for module in ("backend.util.upload_posters", "backend.modules.asset_direct_apply"):
        monkeypatch.setattr(f"{module}.PlexClient", FakePlex)
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *a, **k: None
    )
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.plex.upsert(
            {
                "plex_id": "101",
                "instance_name": "plex1",
                "library_name": "TV",
                "asset_type": "show",
                "title": "The Agency",
                "normalized_title": "theagency",
                "year": 2024,
                "season_number": None,
                "guids": {"tvdb": "430769", "tmdb": "219971", "imdb": "tt26656917"},
                "labels": [],
            }
        )
    return uploads


@pytest.mark.parametrize("asset_apply", ["kometa", "plex"])
@pytest.mark.parametrize("poster_apply", ["kometa", "plex"])
def test_each_apply_path_gets_the_poster_and_the_logo_never_a_card(
    tmp_path, monkeypatch, poster_apply, asset_apply
):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {
            "CL2K": {f"{SHOW}.jpg": b"poster"},
            "Artwork": {
                f"cards/{SHOW} - S02E10.jpg": b"card",
                f"{SHOW} - S01E01.jpg": b"card",
                f"logos/{SHOW}.png": b"logo",
            },
        },
    )
    applied = _apply_through(tmp_path, monkeypatch, cfg, poster_apply, asset_apply)

    m.run()

    if poster_apply == "kometa":
        applied.append(("poster", staged.read_bytes()))
    if asset_apply == "kometa":
        logos = (tmp_path / "logos").rglob("*")
        applied += [("logo", p.read_bytes()) for p in logos if p.is_file()]
    assert sorted(applied) == [("logo", b"logo"), ("poster", b"poster")]


def test_a_drive_on_top_with_only_cards_leaves_the_real_poster(tmp_path, monkeypatch):
    m, staged, _cfg = _show_run(
        tmp_path,
        monkeypatch,
        {
            "CL2K": {f"{SHOW}.jpg": b"poster"},
            "Artwork": {
                f"cards/{SHOW} - S02E10.jpg": b"card",
                f"logos/{SHOW} - logo.png": b"logo",
            },
        },
    )

    m.run()

    kinds = _cached_kinds(tmp_path)
    assert staged.read_bytes() == b"poster"
    assert kinds == ["logo", "poster"]


@pytest.mark.parametrize(
    "borders, action, apply",
    [
        (False, "copy", "kometa"),
        (True, "copy", "kometa"),
        (False, "move", "kometa"),
        (False, "copy", "plex"),
    ],
    ids=["borders-off", "borders-on", "move", "plex"],
)
def test_a_card_the_old_parser_placed_gives_way_to_the_real_poster(
    tmp_path, monkeypatch, borders, action, apply
):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {
            "CL2K": {f"{SHOW}.jpg": _solid_jpeg((255, 0, 0))},
            "Artwork": {f"cards/{SHOW} - S02E10.jpg": _solid_jpeg((0, 255, 0))},
        },
    )
    cfg.poster_renamerr.run_border_replacerr = borders
    cfg.poster_renamerr.action_type = action
    cfg.border_replacerr.border_workers = 1
    uploads = _apply_through(tmp_path, monkeypatch, cfg, apply, "kometa")
    shown = staged if apply == "kometa" else tmp_path / "uploaded.jpg"

    def _show():
        if uploads:
            shown.write_bytes(uploads[-1][1])
        return _centre(shown)

    with monkeypatch.context() as old_parser:
        old_parser.setattr(constants, "episode_card_regex", re.compile("(?!)"))
        old_parser.setattr(constants, "KIND_FOLDERS", {})
        m.run()
    first = _show()
    assert first == "green"

    m.run()

    shown_now = _show()
    assert shown_now == "red"


def _renames(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        row = db.media.execute_query(
            "SELECT rename_history FROM media_cache", fetch_one=True
        )
    return len(json.loads(row["rename_history"]))


def test_a_better_poster_added_later_replaces_the_staged_one(tmp_path, monkeypatch):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"old"}, "MM2K": {}},
    )
    m.run()
    m.run()  # nothing new: no second rename
    renames = _renames(tmp_path)
    assert (staged.read_bytes(), renames) == (b"old", 1)
    (tmp_path / "MM2K" / f"{SHOW}.jpg").write_bytes(b"new")

    m.run()

    renames = _renames(tmp_path)
    assert (staged.read_bytes(), renames) == (b"new", 2)


def _forget_staged_source(tmp_path):
    """As an upgrade leaves a row it cannot tell the source of."""
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query("UPDATE media_cache SET staged_source = NULL")


def test_a_poster_staged_before_the_upgrade_is_compared_once(tmp_path, monkeypatch):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"old"}, "MM2K": {}},
    )
    m.run()
    _forget_staged_source(tmp_path)
    (tmp_path / "MM2K" / f"{SHOW}.jpg").write_bytes(b"new")

    m.run()

    assert staged.read_bytes() == b"new"


def test_with_borders_an_upgraded_poster_is_not_listed_again(tmp_path, monkeypatch):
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
    assert any(sent[0].values())
    _forget_staged_source(tmp_path)
    sent.clear()
    before = (staged.read_bytes(), staged.stat().st_mtime_ns)

    m.run()

    assert not any(sent[0].values())  # no poster listed as renamed again
    after = (staged.read_bytes(), staged.stat().st_mtime_ns)
    assert after == before  # nothing new for Kometa to upload


@pytest.mark.parametrize("upgraded", [False, True], ids=["recorded", "upgraded"])
def test_a_moved_poster_stays_when_a_lesser_one_matches_next(
    tmp_path, monkeypatch, upgraded
):
    m, staged, cfg = _show_run(
        tmp_path,
        monkeypatch,
        {"CL2K": {f"{SHOW}.jpg": b"lesser"}, "MM2K": {f"{SHOW}.jpg": b"best"}},
    )
    cfg.poster_renamerr.action_type = "move"
    m.run()
    assert staged.read_bytes() == b"best"
    if upgraded:
        _forget_staged_source(tmp_path)

    m.run()

    assert staged.read_bytes() == b"best"
    assert (tmp_path / "CL2K" / f"{SHOW}.jpg").read_bytes() == b"lesser"


def test_a_collection_restages_when_its_match_moves_on(tmp_path):
    m = PosterRenamerr(logger=StubLogger())
    m.config = SimpleNamespace(
        destination_dir=str(tmp_path / "assets"),
        asset_folders=False,
        dry_run=False,
        run_border_replacerr=False,
        action_type="copy",
    )
    old, new = tmp_path / "Alien Collection.jpg", tmp_path / "Alien Saga.jpg"
    for poster in (old, new):
        poster.write_bytes(b"x")
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.collection.upsert({"title": "Alien", "library_name": "Films"}, "plex")
        cid = db.collection.get_unmatched()[0]["id"]
        db.collection.execute_query(  # as the match step leaves it
            "UPDATE collections_cache SET original_file=? WHERE id=?", (str(old), cid)
        )
        item = dict(db.collection.get_by_id(cid), asset_type="collection")
        staged = m._staged_dest(item)
        os.makedirs(os.path.dirname(staged), exist_ok=True)
        open(staged, "wb").close()
        m._record_staged(item, db, staged)
        row = dict(db.collection.get_by_id(item["id"]), asset_type="collection")

    assert (row["staged_source"], m._needs_staging(row, db)) == (str(old), False)
    assert m._needs_staging(dict(row, original_file=str(new)), db) is True


def _legacy_db(tmp_path, original, history, cached):
    """A database staged before staged_source existed, then upgraded."""
    conn = sqlite3.connect(str(tmp_path / "old.db"))
    conn.row_factory = sqlite3.Row
    SchemaManager.init_database(conn)
    conn.execute(
        "INSERT INTO media_cache (identity_key, title, normalized_title, year,"
        " tmdb_id, asset_type, instance_name, matched, original_file, renamed_file,"
        " rename_history) VALUES ('tvdb:430769', 'The Agency', 'theagency', 2024,"
        " 219971, 'show', 'sonarr1', 1, ?, '/assets/poster.jpg', ?)",
        (original, json.dumps([{"old": n, "new": "poster.jpg"} for n in history])),
    )
    for file, tmdb_id, key in cached:
        conn.execute(
            "INSERT INTO poster_cache (title, normalized_title, tmdb_id, file,"
            " priority, image_type) VALUES (?, ?, ?, ?, 0, 'poster')",
            (key, key, tmdb_id, file),
        )
    conn.execute("DELETE FROM schema_migrations")
    conn.commit()
    SchemaManager.init_database(conn)
    staged = conn.execute("SELECT staged_source FROM media_cache").fetchone()[0]
    conn.close()
    return staged


@pytest.mark.parametrize(
    "history, cached, expected",
    [
        (["x.jpg", "Agency.jpg"], [], "/CL2K/Agency.jpg"),
        (["Agency.jpg"], [("/CL2K/Agency.jpg", 219971, "x")], "/CL2K/Agency.jpg"),
        (["Agency.jpg"], [("/MM2K/Agency.jpg", 219971, "x")], None),
        (
            ["Old Agency.jpg"],
            [("/MM2K/Old Agency.jpg", 219971, "x")],
            "/MM2K/Old Agency.jpg",
        ),
        (
            ["Old Agency.jpg"],
            [("/MM2K/Old Agency.jpg", None, "theagency")],
            "/MM2K/Old Agency.jpg",
        ),
        (["Old Agency.jpg"], [("/MM2K/Old Agency.jpg", 5, "other")], None),
        (["Old Agency.jpg"], [("/MM2K/New Agency.jpg", 219971, "x")], None),
        (
            ["Old Agency.jpg"],
            [
                ("/MM2K/Old Agency.jpg", 219971, "x"),
                ("/BZ/Old Agency.jpg", 219971, "x"),
            ],
            None,
        ),
        (["Old Agency.jpg"], [], None),
        ([], [], None),
    ],
    ids=[
        "same-file",
        "same-file-cached",
        "same-name-elsewhere",
        "by-id",
        "by-title",
        "other-title",
        "other-name",
        "renamed-in-two-drives",
        "gone",
        "no-history",
    ],
)
def test_an_upgrade_records_the_known_staged_sources(
    tmp_path, history, cached, expected
):
    staged = _legacy_db(tmp_path, "/CL2K/Agency.jpg", history, cached)
    assert staged == expected
