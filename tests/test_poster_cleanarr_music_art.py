"""The orphan check keeps the music art that CHUB places for a Lidarr, and flags a gone artist's."""

import os
from types import SimpleNamespace

import pytest

from backend.modules.asset_passes import (
    AssetPasses,
    delete_orphan_asset,
    invalidate_kometa_assets_cache,
    run_orphan_assets_pass,
    scan_kometa_assets,
)
from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.arr import normalize_arr_media
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector, SyncResult
from backend.util.database import ChubDB
from backend.util.lidarr_cache_scope import drop_uncached_lidarr
from tests.conftest import StubLogger

BEATLES = "b10bbbfc-cf9e-42e0-be17-e2c3e1d2600d"
HELP = "0b7a1d4c-36a8-4c0b-9d54-6d2f4e0a7c11"
# As Lidarr's API answers: a folder unlike the name, names with no letter or digit, an illegal character.
ARTISTS = [
    {"id": 1, "artistName": "The Beatles", "path": "/music/Beatles, The", "foreignArtistId": BEATLES},
    {"id": 2, "artistName": "!!!", "path": "/music/!!!", "foreignArtistId": "a2"},
    {"id": 3, "artistName": "XXXTENTACION", "path": "/music/XXXTENTACION", "foreignArtistId": "a3"},
]
ALBUMS = {
    1: [
        {"id": 11, "title": "Help!", "foreignAlbumId": HELP},
        {"id": 12, "title": "Live: Season 1 (1964)", "foreignAlbumId": "r12"},
    ],
    2: [{"id": 21, "title": "Louden Up Now", "foreignAlbumId": "r21"}],
    3: [{"id": 31, "title": "?", "foreignAlbumId": "r31"}],
}


def _sync_lidarr(db, name="Music"):
    """The rows a Lidarr sync stores, through the code that builds and stores them."""
    raw = [
        normalize_arr_media(a, [], "lidarr", include_episode=True, episode_lookup=ALBUMS.get)
        for a in ARTISTS
    ]
    rows = Connector._process_arr_media(object.__new__(Connector), raw, "artist")
    for kind in ("artist", "album"):
        # An artist's row carries no asset_type; the sync files it under the group's
        group = [r for r in rows if r.get("asset_type", "artist") == kind]
        db.media.sync_for_instance(name, "lidarr", kind, group, StubLogger())


@pytest.fixture
def env(monkeypatch, tmp_path):
    """A real cache and asset dir; Radarr is picked, Poster Renamerr places Lidarr 'Music' art."""
    invalidate_kometa_assets_cache()
    assets = tmp_path / "assets"
    assets.mkdir()
    cfg = ChubConfig()
    cfg.instances.radarr["Films"] = InstanceDetail(url="http://radarr.test", api="key")
    cfg.instances.lidarr["Music"] = InstanceDetail(url="http://lidarr.test", api="key")
    cfg.poster_renamerr.source_dirs = [str(tmp_path)]
    cfg.poster_renamerr.destination_dir = str(assets)
    cfg.poster_renamerr.instances = ["Films", "Music"]
    cfg.asset_renamerr.destination_dir = str(assets)
    cfg.poster_cleanarr.asset_dirs = [str(assets)]
    cfg.poster_cleanarr.orphan_instances = ["Films"]
    cfg.poster_cleanarr.include_collections = False
    cfg.poster_cleanarr.orphan_assets_enabled = True
    cfg.poster_cleanarr.orphan_assets_mode = "remove"
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    state = SimpleNamespace(cfg=cfg, assets=assets, synced=[], down=set())

    class _Connector:
        def __init__(self, db, logger, instance_map):
            self.db, self.arrs = db, instance_map["arrs"]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def update_arr_database(self):
            state.synced += self.arrs
            if "Music" in self.arrs and "Music" not in state.down:
                _sync_lidarr(self.db)
                self.db.sync_state.mark_synced("lidarr", "Music")
            return [SyncResult(n, "arr", success=n not in state.down) for n in self.arrs]

    monkeypatch.setattr("backend.util.connector.Connector", _Connector)

    class _SameDB:
        """run() opens its own ChubDB: hand it the test's."""

        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return state.db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("backend.modules.asset_passes.ChubDB", _SameDB)
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        db.media.execute_query(
            "INSERT INTO media_cache (identity_key, instance_name, title, normalized_title, "
            "folder, asset_type) VALUES ('f1', 'Films', 'Keeper', 'keeper', 'Keeper (2020)', 'movie')"
        )
        state.db = db
        yield state
    invalidate_kometa_assets_cache()


def _music_rows(db):
    return [r for r in db.media.get_all() if r["instance_name"] == "Music"]


def _place(paths):
    """An image at each path, as an apply leaves it."""
    for path in paths:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"x")
    return sorted(set(paths))


def _place_posters(env, asset_folders):
    """Each music row's poster, where Poster Renamerr puts it."""
    renamerr = object.__new__(PosterRenamerr)
    renamerr.config = env.cfg.poster_renamerr
    renamerr.config.asset_folders = asset_folders
    renamerr._staging_dir = None
    rows = _music_rows(env.db)
    assert {r["asset_type"] for r in rows} == {"artist", "album"}
    return _place([renamerr._staged_dest({**r, "file": "/src/art.jpg"}) for r in rows])


def _place_backgrounds(env, asset_folders):
    """Each music row's background, where Asset Renamerr puts it."""
    renamerr = object.__new__(AssetRenamerr)
    renamerr.config = env.cfg.asset_renamerr
    renamerr.config.asset_folders = asset_folders
    placed = [renamerr._kometa_path(r, "background", "/src/art.jpg") for r in _music_rows(env.db)]
    # "?" leaves no name for a background file, so none is placed for it
    assert [why for path, why in placed if not path] == ["album has no title to name its asset after"]
    return _place([path for path, _why in placed if path])


def _gone(env, asset_folders):
    """The poster of an artist Lidarr no longer has."""
    name = "Gone Band/poster.jpg" if asset_folders else "Gone Band.jpg"
    return _place([str(env.assets / name)])[0]


def _files(env):
    return sorted(str(p) for p in env.assets.rglob("*.jpg"))


def _run(env):
    """Poster Cleanarr's own run of the asset passes."""
    return AssetPasses(StubLogger()).run(env.cfg.poster_cleanarr, "report")[0]


@pytest.mark.parametrize("place", [_place_posters, _place_backgrounds])
@pytest.mark.parametrize("asset_folders", [True, False])
@pytest.mark.parametrize("picked", [True, False])
def test_a_run_removes_only_the_gone_artists_art(env, place, asset_folders, picked):
    """Picked under Library Instances or not: Poster Renamerr places this Lidarr's art."""
    if picked:
        env.cfg.poster_cleanarr.orphan_instances.append("Music")
    _sync_lidarr(env.db)
    kept = place(env, asset_folders)
    _gone(env, asset_folders)

    stats = _run(env)

    assert _files(env) == kept
    assert stats["count"] == 1


@pytest.mark.parametrize("asset_folders", [True, False])
def test_the_pass_after_a_rename_keeps_the_art_it_placed(env, asset_folders):
    _sync_lidarr(env.db)
    kept = _place_posters(env, asset_folders)
    _gone(env, asset_folders)

    run_orphan_assets_pass(
        env.db,
        env.cfg.poster_renamerr.instances,
        [str(env.assets)],
        "remove",
        StubLogger(),
        include_collections=False,
    )

    assert _files(env) == kept


def test_the_page_lists_and_deletes_only_the_gone_artists_art(env):
    _sync_lidarr(env.db)
    kept = _place_posters(env, False)
    gone = _gone(env, False)

    listed = scan_kometa_assets(env.db, StubLogger(), force=True)["orphans"]
    refused, _ = delete_orphan_asset(env.db, kept[0], env.cfg, StubLogger())
    deleted, _ = delete_orphan_asset(env.db, gone, env.cfg, StubLogger())

    assert [o["path"] for o in listed] == [gone]
    assert (refused, deleted) == ("not_orphan", "deleted")
    assert _files(env) == kept
    # A Lidarr takes minutes to sync, and the page gives up on a delete after two
    assert env.synced == ["Films", "Music", "Films", "Films"]


def test_a_delete_reads_a_lidarr_again_once_its_rows_were_dropped(env):
    """Taken out and put back since its last sync: only its locked rows are left."""
    _sync_lidarr(env.db)
    env.db.sync_state.mark_synced("lidarr", "Music")
    kept = _place_posters(env, False)
    env.cfg.poster_renamerr.instances = ["Films"]
    env.db.media.set_user_confirmed(_music_rows(env.db)[0]["id"], True)
    drop_uncached_lidarr(env.db, env.cfg, StubLogger())
    assert len(_music_rows(env.db)) == 1
    env.cfg.poster_renamerr.instances = ["Films", "Music"]

    outcomes = {delete_orphan_asset(env.db, path, env.cfg, StubLogger())[0] for path in kept}

    assert outcomes == {"not_orphan"}
    assert _files(env) == kept


def test_a_lidarr_that_only_asset_renamerr_lists_keeps_its_art(env):
    env.cfg.poster_renamerr.instances = ["Films"]
    env.cfg.asset_renamerr.instances = ["Music"]
    _sync_lidarr(env.db)
    kept = _place_backgrounds(env, False)

    _run(env)

    assert _files(env) == kept


def test_art_of_a_lidarr_that_nothing_places_or_picks_is_an_orphan(env):
    env.cfg.poster_renamerr.instances = ["Films"]
    _sync_lidarr(env.db)
    _place_posters(env, False)

    _run(env)

    assert _files(env) == []


def test_a_lidarr_is_read_again_when_only_some_of_its_rows_are_cached(env):
    """A Lidarr taken out and put back keeps only its locked rows until its next sync."""
    _sync_lidarr(env.db)
    kept = _place_posters(env, False)
    env.db.media.execute_query(
        "DELETE FROM media_cache WHERE instance_name='Music' AND title != 'The Beatles'"
    )

    _run(env)

    assert env.synced == ["Films", "Music"]
    assert _files(env) == kept


@pytest.mark.parametrize("picked", [True, False])
def test_nothing_is_an_orphan_while_the_lidarr_cannot_be_read(env, picked):
    if picked:
        env.cfg.poster_cleanarr.orphan_instances.append("Music")
    _sync_lidarr(env.db)
    env.down.add("Music")
    kept = _place([*_place_posters(env, False), _gone(env, False)])

    log = StubLogger()
    stats = AssetPasses(log).run(env.cfg.poster_cleanarr, "report")[0]
    page = scan_kometa_assets(env.db, StubLogger(), force=True)
    outcome, _ = delete_orphan_asset(env.db, _gone(env, False), env.cfg, StubLogger())

    why = (
        "Could not refresh Music for {}; check that each is enabled, reachable and "
        "has artists. The orphan check needs each Lidarr that is selected in Poster Cleanarr, "
        "Poster Renamerr or Asset Renamerr."
    )
    assert stats["incomplete"] is True
    assert why.format("the asset check") in log.messages["error"]
    assert page["orphans"] is None
    assert page["orphan_error"] == why.format("the Kometa scan")
    assert outcome == "unavailable"
    assert _files(env) == kept


def test_the_stale_pass_never_waits_for_a_lidarr(env):
    """Music carries no tmdb or tvdb id, so a picked Lidarr that is down stops only the orphan pass."""
    env.cfg.poster_cleanarr.orphan_instances.append("Music")
    env.cfg.poster_cleanarr.stale_duplicates_enabled = True
    env.cfg.poster_cleanarr.stale_duplicates_mode = "remove"
    env.db.media.execute_query("UPDATE media_cache SET tmdb_id=7, folder='Keeper (2020) {tmdb-7}'")
    env.down.add("Music")
    kept = _place([str(env.assets / "Keeper (2020) {tmdb-7}" / "poster.jpg")])
    _place([str(env.assets / "Old Name (2020) {tmdb-7}" / "poster.jpg")])

    orphans, stale = AssetPasses(StubLogger()).run(env.cfg.poster_cleanarr, "report")

    assert orphans["incomplete"] is True
    assert stale["count"] == 1
    assert _files(env) == kept


def test_a_name_a_radarr_shares_with_a_lidarr_still_serves_the_stale_pass(env):
    env.cfg.instances.lidarr["Films"] = InstanceDetail(url="http://lidarr2.test", api="key")
    env.cfg.poster_cleanarr.orphan_assets_enabled = False
    env.cfg.poster_cleanarr.stale_duplicates_enabled = True
    env.db.media.execute_query("UPDATE media_cache SET tmdb_id=7, folder='Keeper (2020) {tmdb-7}'")
    _place([str(env.assets / "Old Name (2020) {tmdb-7}" / "poster.jpg")])

    _, stale = AssetPasses(StubLogger()).run(env.cfg.poster_cleanarr, "report")

    assert stale["count"] == 1


def test_an_albums_title_keeps_no_poster_of_a_gone_film(env):
    """The film Help! is gone; the album Help! stays, under its artist."""
    _sync_lidarr(env.db)
    kept = _place_posters(env, True)
    _place([str(env.assets / n) for n in ("Help! (1965).jpg", "Help! (1965)/poster.jpg")])

    _run(env)

    assert _files(env) == kept


def test_an_artist_named_in_symbols_keeps_no_poster_of_a_gone_show(env):
    """Neither the artist "!!!" nor the file "Season01" has a letter or digit left to match on."""
    _sync_lidarr(env.db)
    kept = _place_posters(env, True)
    _place([str(env.assets / "Gone Show (2010)" / "Season01.jpg")])

    _run(env)

    assert _files(env) == kept


@pytest.mark.parametrize("folder", ["---", "(1999)", "Specials", "Season 1"])
@pytest.mark.parametrize("asset_folders", [True, False])
def test_an_artist_folder_no_key_is_left_of_keeps_its_art_only(
    env, monkeypatch, asset_folders, folder
):
    """Dashes, a year and a season tag are all trimmed off a name."""
    monkeypatch.setitem(ARTISTS[1], "path", f"/music/{folder}")
    _sync_lidarr(env.db)
    kept = _place_posters(env, asset_folders)
    assert any(folder in path for path in kept)
    _place([str(env.assets / "Gone Show (2010)" / "Season01.jpg")])

    _run(env)

    assert _files(env) == kept


def test_a_musicbrainz_tag_decides_when_the_name_matches_nothing(env, monkeypatch):
    """A source folder's own names: an artist by id, an album by its folder's id, and an unknown id."""
    monkeypatch.setitem(ARTISTS[0], "foreignArtistId", BEATLES.swapcase())
    _sync_lidarr(env.db)
    kept = _place(
        [
            str(env.assets / f"Fab Four {{mbid-{BEATLES.upper()}}}.jpg"),
            str(env.assets / f"Hilfe [mbid-{HELP}]" / "cover.jpg"),
        ]
    )
    _place([str(env.assets / f"Nobody {{mbid-{HELP[:-1]}2}}.jpg")])

    _run(env)

    assert _files(env) == kept


def test_a_music_source_folders_own_names_are_kept(env):
    """They use the artist's name, where Lidarr's folder for this one is "Beatles, The"."""
    _sync_lidarr(env.db)
    names = ["The Beatles.jpg", "The Beatles - Help!.jpg", "The Beatles/Help!/cover.jpg"]
    kept = _place([str(env.assets / name) for name in names])

    _run(env)

    assert _files(env) == kept


def test_the_stale_pass_alone_never_reads_the_lidarr(env):
    env.cfg.poster_cleanarr.orphan_assets_enabled = False
    env.cfg.poster_cleanarr.stale_duplicates_enabled = True

    _run(env)

    assert env.synced == ["Films"]
