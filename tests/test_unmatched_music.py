"""Unmatched Assets lists the artists and albums of a Lidarr it is set to check."""

import json

import pytest

from backend.api.posters.matching import get_match_candidates
from backend.modules.poster_renamerr import build_asset_record
from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util.arr import normalize_arr_media
from backend.util.config import ChubConfig, InstanceDetail, NestarrMapping
from backend.util.connector import Connector
from backend.util.database import ChubDB
from tests.conftest import StubLogger

ON_DISK = {"monitored": True, "statistics": {"trackFileCount": 10}}
# As Lidarr's API answers; Queen II has no files.
ARTISTS = [
    {"id": 1, "artistName": "Queen", "path": "/m/Queen", "foreignArtistId": "q", **ON_DISK},
    {"id": 2, "artistName": "Björk", "path": "/m/Björk", "foreignArtistId": "b", **ON_DISK},
]
ALBUMS = {
    1: [
        {"id": 11, "title": "Greatest Hits", "foreignAlbumId": "q1", **ON_DISK},
        {"id": 12, "title": "Queen II", "foreignAlbumId": "q2", "monitored": True},
        {"id": 13, "title": "Jazz", "foreignAlbumId": "q3", **ON_DISK},
    ],
    2: [{"id": 21, "title": "Greatest Hits", "foreignAlbumId": "b1", **ON_DISK}],
}


def _sync_lidarr(db):
    """The rows a Lidarr sync stores, through the code that builds and stores them."""
    raw = [
        normalize_arr_media(a, [], "lidarr", include_episode=True, episode_lookup=ALBUMS.get)
        for a in ARTISTS
    ]
    rows = Connector._process_arr_media(object.__new__(Connector), raw, "artist")
    for kind in ("artist", "album"):
        group = [r for r in rows if r.get("asset_type", "artist") == kind]
        db.media.sync_for_instance("Music", "lidarr", kind, group, StubLogger())


@pytest.fixture
def cfg(monkeypatch):
    config = ChubConfig()
    config.instances.radarr["Films"] = InstanceDetail(url="http://radarr.test", api="key")
    config.instances.lidarr["Music"] = InstanceDetail(url="http://lidarr.test", api="key")
    config.poster_renamerr.instances = ["Films", "Music"]
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: config)
    return config


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"), quiet=True) as database:
        _sync_lidarr(database)
        database.media.execute_query(
            "INSERT INTO media_cache (identity_key, instance_name, title, normalized_title, "
            "asset_type, matched) VALUES ('f1', 'Films', 'Keeper', 'keeper', 'movie', 0)"
        )
        yield database


def _update(db, sets, musicbrainz_id):
    db.media.execute_query(
        f"UPDATE media_cache SET {sets} WHERE musicbrainz_id=?", (musicbrainz_id,)
    )


def _named(rows):
    return sorted((r["parent_title"] or "", r["title"]) for r in rows)


def test_a_picked_lidarr_lists_its_artists_and_the_albums_on_disk(db, cfg):
    cfg.unmatched_assets.instances = ["Music"]
    _update(db, "matched=1", "b1")
    _update(db, "matched=1", "b")

    stats = UnmatchedAssets(logger=StubLogger()).get_stats(db)

    assert _named(stats["unmatched"]["artists"]) == [("", "Queen")]
    assert _named(stats["unmatched"]["albums"]) == [("Queen", "Greatest Hits"), ("Queen", "Jazz")]
    assert stats["unmatched"]["movies"] == []
    counts = {k: (v["total"], v["unmatched"]) for k, v in stats["summary"].items() if isinstance(v, dict)}
    assert counts["artists"] == (2, 1)
    assert counts["albums"] == (3, 2)
    assert counts["grand_total"] == (5, 3)
    assert stats["summary"]["artists"]["percent_complete"] == 50


def test_a_music_row_carries_what_its_page_row_needs(db, cfg):
    cfg.unmatched_assets.instances = ["Music"]
    _update(db, "match_reason='No poster'", "q3")

    albums = UnmatchedAssets(logger=StubLogger()).get_stats(db)["unmatched"]["albums"]

    row = next(r for r in albums if r["title"] == "Jazz")
    stored = next(r for r in db.media.get_all() if r["musicbrainz_id"] == "q3")
    assert row == {
        "id": stored["id"],
        "title": "Jazz",
        "parent_title": "Queen",
        "year": None,
        "asset_type": "album",
        "instance_name": "Music",
        "musicbrainz_id": "q3",
        "match_reason": "No poster",
    }


@pytest.mark.parametrize("picked", [[], ["Films", "Music"]])
@pytest.mark.parametrize(
    "poster, asset, listed",
    [
        (["Films"], [], False),
        # Asset Renamerr matches no posters, so its music would never leave the list
        (["Films"], ["Music"], False),
        (["Films", "music"], [], True),
    ],
)
def test_music_is_listed_only_for_a_lidarr_in_poster_renamerr(
    db, cfg, poster, asset, listed, picked
):
    cfg.unmatched_assets.instances = picked
    cfg.nestarr.library_mappings = [NestarrMapping(arr_instance="Music")]
    cfg.poster_renamerr.instances = poster
    cfg.asset_renamerr.instances = asset
    _update(db, "ignored=1", "q3")

    stats = UnmatchedAssets(logger=StubLogger()).get_stats(db)

    artists = sorted(r["title"] for r in stats["unmatched"]["artists"])
    assert artists == (["Bjork", "Queen"] if listed else [])
    assert [r["title"] for r in stats["unmatched"]["movies"]] == ["Keeper"]
    assert [r["title"] for r in stats["ignored"]] == (["Jazz"] if listed else [])


@pytest.mark.parametrize("now", ["deleted", "a Radarr has its name"])
def test_music_rows_left_behind_are_not_listed_when_no_instance_is_picked(db, cfg, now):
    detail = cfg.instances.lidarr.pop("Music")
    if now != "deleted":
        cfg.instances.radarr["Music"] = detail

    stats = UnmatchedAssets(logger=StubLogger()).get_stats(db)

    assert stats["unmatched"]["artists"] + stats["unmatched"]["albums"] == []
    assert stats["summary"]["grand_total"]["total"] == 1


def test_ignore_unmonitored_skips_the_albums_of_an_unmonitored_artist(db, cfg, monkeypatch):
    cfg.unmatched_assets.instances = ["Music"]
    monkeypatch.setitem(ARTISTS[0], "monitored", False)
    _sync_lidarr(db)

    everything = UnmatchedAssets(logger=StubLogger()).get_stats(db)["unmatched"]
    cfg.unmatched_assets.ignore_unmonitored = True
    monitored = UnmatchedAssets(logger=StubLogger()).get_stats(db)["unmatched"]

    assert len(everything["artists"] + everything["albums"]) == 5
    assert _named(monitored["artists"] + monitored["albums"]) == [
        ("", "Bjork"),
        ("Bjork", "Greatest Hits"),
    ]


@pytest.mark.parametrize("title, kept", [("Queen", "Bjork"), ("Björk", "Queen")])
def test_an_ignored_artist_title_takes_its_albums_along(db, cfg, title, kept):
    cfg.unmatched_assets.instances = ["Music"]
    cfg.unmatched_assets.ignore_titles = [title]

    unmatched = UnmatchedAssets(logger=StubLogger()).get_stats(db)["unmatched"]

    assert [r["title"] for r in unmatched["artists"]] == [kept]
    assert {r["parent_title"] for r in unmatched["albums"]} == {kept}


@pytest.mark.parametrize(
    "tab, sets",
    [
        ("needs_review", "match_status='needs_review'"),
        ("ignored", "ignored=1"),
        ("locked", "user_confirmed=1"),
    ],
)
def test_the_review_tabs_name_an_albums_artist(db, cfg, tab, sets):
    cfg.unmatched_assets.instances = ["Music"]
    _update(db, sets, "b1")

    rows = UnmatchedAssets(logger=StubLogger()).get_stats(db)[tab]

    assert [(r["parent_title"], r["title"], r["type"], r["musicbrainz_id"]) for r in rows] == [
        ("Bjork", "Greatest Hits", "album", "b1")
    ]


@pytest.mark.parametrize("instances, music", [(["Films", "Music"], True), (["Films"], False)])
def test_the_log_and_the_notification_report_music_when_there_is_some(db, cfg, instances, music):
    cfg.unmatched_assets.instances = instances
    log = StubLogger()
    module = UnmatchedAssets(logger=log)

    module.print_stats(db)
    table = module.build_output(db)["summary"]

    assert log.messages["error"] == []
    text = "\n".join(log.messages["info"])
    assert ("Queen - Jazz" in text) is music
    assert ("Artists" in text) is music
    names = ["Movies", "Series", "Seasons"] + ["Artists", "Albums"] * music
    assert [row[0] for row in table[1:]] == names + ["Collections", "Grand Total"]
    assert table[1] == ["Movies", 1, 1, "0.00%"]


def test_the_poster_picker_names_the_artist_of_each_album_cover(db, tmp_path):
    records = [
        build_asset_record("cover.jpg", f"{tmp_path}/{artist}/Greatest Hits", music_root=str(tmp_path))
        for artist in ("Queen", "Björk")
    ]
    db.poster.bulk_upsert([{**r, "asset_type": r["music_kind"]} for r in records])
    row = next(r for r in db.media.get_all() if r["musicbrainz_id"] == "b1")

    body = json.loads(get_match_candidates(row["id"], "media", 24, StubLogger(), db).body)

    found = [(c["parent_title"], c["would_match"]) for c in body["data"]["candidates"]]
    assert sorted(found) == [("Björk", True), ("Queen", False)]
