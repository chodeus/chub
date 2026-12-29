"""Unmatched Assets counts episode cards, and leaves out the types a user hides."""

import os
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import config as config_api
from backend.api import webhooks
from backend.api.posters import matching
from backend.modules.unmatched_assets import TYPE_KEYS, UnmatchedAssets
from backend.util.arr import normalize_arr_media
from backend.util.config import InstanceDetail
from backend.util.connector import Connector
from tests.conftest import StubLogger
from tests.test_card_placer import (  # noqa: F401
    FOLDER,
    SERIES,
    SHOW,
    _episode,
    rig,
)

IDS = {"tmdbId": 219971, "tvdbId": 430769, "imdbId": "tt26656917"}


def _series(series, title, folder, files, **more):
    """A series as Sonarr's API answers, with ``files`` episode files per season."""
    return {
        "id": series,
        "title": title,
        "year": 2024,
        "path": f"/tv/{folder}",
        "status": "continuing",
        "monitored": True,
        "statistics": {"episodeFileCount": sum(files.values())},
        "seasons": [
            {
                "seasonNumber": number,
                "monitored": True,
                "statistics": {"episodeFileCount": count, "totalEpisodeCount": 10},
            }
            for number, count in files.items()
        ],
        **more,
    }


def _sync(chub, *series, instance="sonarr1"):
    """The rows a Sonarr sync stores, through the code that builds and stores them."""
    raw = [normalize_arr_media(item, [], "sonarr") for item in series]
    rows = Connector._process_arr_media(object.__new__(Connector), raw, "show")
    with chub.db() as db:
        db.media.sync_for_instance(instance, "sonarr", "show", rows, StubLogger())


def _agency(**files):
    seasons = {int(season[1:]): count for season, count in files.items()}
    return _series(SERIES, "The Agency", FOLDER, seasons, **IDS)


def _stats(chub):
    with chub.db() as db:
        return UnmatchedAssets(logger=StubLogger()).get_stats(db)


def _counts(stats):
    rows = {k: v for k, v in stats["summary"].items() if isinstance(v, dict)}
    return {k: (v["total"], v["unmatched"]) for k, v in rows.items()}


@pytest.fixture
def library(rig):  # noqa: F811
    """The Agency with S01 (3 files, 2 cards placed by a real run) and S02 (2 files)."""
    _sync(rig, _agency(s1=3, s2=2))
    rig.sonarr.episodes[SERIES] = [
        *(_episode(1, number) for number in (1, 2, 3)),
        *(_episode(2, number) for number in (1, 2)),
    ]
    rig.run()
    return rig


def test_a_show_with_cards_lists_the_episodes_without_one(library):
    stats = _stats(library)

    assert stats["unmatched"]["episode_cards"] == [
        {
            "title": "The Agency",
            "year": "2024",
            "instance_name": "sonarr1",
            "tmdb_id": 219971,
            "tvdb_id": 430769,
            "imdb_id": "tt26656917",
            "asset_type": "episode_cards",
            "placed": 2,
            "total": 5,
            "missing_cards": [
                {"season_number": 1, "missing": 1, "total": 3},
                {"season_number": 2, "missing": 2, "total": 2},
            ],
        }
    ]
    counts = _counts(stats)
    others = [
        counts[key] for key in counts if key not in ("episode_cards", "grand_total")
    ]
    assert counts["episode_cards"] == (5, 3)
    assert counts["grand_total"] == tuple(map(sum, zip((5, 3), *others)))
    assert stats["types"] == ["series", "seasons", "episode_cards"]


def test_a_show_with_every_card_is_counted_not_listed(library):
    (library.root / "CL2K" / f"{SHOW} - S01E03.jpg").write_bytes(b"three")
    _sync(library, _agency(s1=3, s2=0))
    library.run()

    stats = _stats(library)

    assert stats["unmatched"]["episode_cards"] == []
    assert _counts(stats)["episode_cards"] == (3, 0)


@pytest.mark.parametrize("folders", [True, False], ids=["folders", "flat"])
def test_a_card_of_the_users_own_counts(library, folders):
    library.options.asset_folders = folders
    library.run()
    prefix = f"{FOLDER}/" if folders else f"{FOLDER}_"
    for name in ("S01E03.PNG", "S02E01.txt", "s02e02.jpg", "S02_poster.jpg", "S01E01.webp"):
        (library.assets / f"{prefix}{name}").write_bytes(b"mine")
    (library.assets / "Andor (2022)_S02E02.jpg").write_bytes(b"another show's")

    [show] = _stats(library)["unmatched"]["episode_cards"]

    assert (show["placed"], show["total"]) == (3, 5)
    assert show["missing_cards"] == [{"season_number": 2, "missing": 2, "total": 2}]


def test_a_card_of_the_users_own_counts_only_for_a_downloaded_episode(library):
    library.sonarr.episodes[SERIES].append(_episode(2, 3, has_file=False))
    for name in ("S02E02.jpg", "S02E03.jpg"):
        (library.assets / FOLDER / name).write_bytes(b"mine")
    library.run()

    [show] = _stats(library)["unmatched"]["episode_cards"]

    assert (show["placed"], show["total"]) == (3, 5)
    seasons = {gap["season_number"]: gap["missing"] for gap in show["missing_cards"]}
    assert seasons == {1: 1, 2: 1}


def test_the_flat_folder_is_read_once_for_all_shows(library, monkeypatch):
    library.options.asset_folders = False
    andor = _series(8, "Andor", "Andor (2022)", {1: 2}, year=2022, tvdbId=393189)
    (library.root / "CL2K" / "Andor (2022) - S01E01.jpg").write_bytes(b"andor")
    library.sonarr.episodes[8] = [_episode(1, 1), _episode(1, 2)]
    _sync(library, _agency(s1=3, s2=2), andor)
    library.run()
    read, listdir = [], os.listdir
    monkeypatch.setattr(os, "listdir", lambda path: read.append(path) or listdir(path))

    shows = _stats(library)["unmatched"]["episode_cards"]

    placed = {show["title"]: (show["placed"], show["total"]) for show in shows}
    assert placed == {"Andor": (1, 2), "The Agency": (2, 5)}
    assert read.count(str(library.assets)) == 1


def test_placed_cards_count_while_their_folder_cannot_be_read(library):
    (library.assets / FOLDER).rename(library.assets / "elsewhere")

    [show] = _stats(library)["unmatched"]["episode_cards"]

    assert (show["placed"], show["total"]) == (2, 5)


def test_a_sonarr_poster_renamerr_no_longer_covers_has_no_cards_to_count(library):
    library.options.instances = []
    library.cfg.unmatched_assets.instances = ["sonarr1"]

    stats = _stats(library)

    assert _counts(stats)["episode_cards"] == (0, 0)
    assert "episode_cards" not in stats["types"]
    assert _counts(stats)["series"] == (1, 0)


def test_a_show_without_any_card_is_not_counted(library):
    other = _series(8, "Andor", "Andor (2022)", {1: 12}, tvdbId=393189)
    _sync(library, _agency(s1=2), other)

    stats = _stats(library)

    assert _counts(stats)["episode_cards"] == (2, 0)


def test_a_card_whose_file_went_since_the_run_does_not_cover_another_season(library):
    _sync(library, _agency(s1=1, s2=2))
    stats = _stats(library)
    assert _counts(stats)["episode_cards"] == (3, 2)


def test_the_same_show_in_two_sonarrs_is_counted_in_each(library):
    """Only sonarr1 is one of Poster Renamerr's, so only its cards are placed."""
    library.cfg.instances.sonarr["sonarr2"] = InstanceDetail(url="http://two", api="k")
    _sync(library, _agency(s1=1), instance="sonarr2")
    counts = _counts(_stats(library))
    assert counts["episode_cards"] == (5, 3)

    library.options.instances = ["sonarr1", "sonarr2"]
    library.run()

    stats = _stats(library)
    assert _counts(stats)["episode_cards"] == (6, 3)
    listed = [show["instance_name"] for show in stats["unmatched"]["episode_cards"]]
    assert listed == ["sonarr1"]


@pytest.mark.parametrize("change", ["option off", "plex method"])
def test_cards_are_not_counted_when_none_are_placed(library, change):
    if change == "option off":
        library.options.episode_cards = False
    else:
        library.options.apply_method = "plex"

    stats = _stats(library)

    assert stats["unmatched"]["episode_cards"] == []
    assert _counts(stats)["episode_cards"] == (0, 0)
    assert "episode_cards" not in stats["types"]


def test_ignoring_the_show_poster_takes_the_cards_along(library):
    library.sql("UPDATE media_cache SET ignored=1 WHERE season_number IS NULL")

    counts = _counts(_stats(library))

    assert (counts["seasons"], counts["episode_cards"]) == ((2, 2), (0, 0))


def test_a_type_with_every_item_ignored_can_still_be_hidden(library):
    library.sql("UPDATE media_cache SET ignored=1")
    listed = _stats(library)
    library.cfg.unmatched_assets.hidden_types = ["series", "seasons"]
    hidden = _stats(library)

    assert listed["ignored"] and listed["types"] == ["series", "seasons"]
    assert (hidden["ignored"], hidden["types"]) == ([], ["series", "seasons"])


def test_an_ignored_show_or_season_has_no_cards_to_count(library):
    library.sql("UPDATE media_cache SET ignored=1 WHERE season_number=2")
    without_season = _counts(_stats(library))["episode_cards"]
    library.sql("UPDATE media_cache SET ignored=1 WHERE season_number=1")
    without_seasons = _stats(library)
    assert "episode_cards" not in without_seasons["types"]
    assert _counts(without_seasons)["episode_cards"] == (0, 0)
    library.cfg.unmatched_assets.ignore_titles = ["The Agency"]
    without_show = _counts(_stats(library))["episode_cards"]
    assert (without_season, without_show) == ((3, 1), (0, 0))


# One unmatched row of each kind, and how a user would find it on the page.
FILM = "('film', 'radarr1', 'Keeper', 'keeper', 'movie', NULL)"
MUSIC = (
    "('artist', 'lidarr1', 'Queen', 'queen', 'artist', NULL),"
    " ('album', 'lidarr1', 'Jazz', 'jazz', 'album', NULL)"
)


@pytest.fixture
def every_type(library):
    library.sql(
        "INSERT INTO media_cache (identity_key, instance_name, title, normalized_title,"
        f" asset_type, season_number) VALUES {FILM}, {MUSIC}"
    )
    library.sql("UPDATE media_cache SET matched=0")
    with library.db() as db:
        db.collection.upsert({"title": "Alien", "library_name": "Films"}, "plex1")
    lidarr = InstanceDetail(url="http://lidarr", api="k")
    library.cfg.instances.lidarr["lidarr1"] = lidarr
    library.options.instances = ["sonarr1", "lidarr1"]
    return library


def _kinds(rows):
    """The type of each row of a tab, in TYPE_KEYS' words."""
    kinds = set()
    for row in rows:
        kind = row["asset_type"]
        if kind == "show":
            seasons = row.get("missing_seasons") or [row["season_number"]]
            kinds |= {"series" if season is None else "seasons" for season in seasons}
            kinds |= {"series"} if row.get("missing_main_poster") else set()
        else:
            kinds.add({"movie": "movies"}.get(kind, f"{kind}s"))
    return kinds


def test_every_type_there_is_can_be_hidden(every_type):
    stats = _stats(every_type)
    assert (stats["types"], stats["hidden_types"]) == (list(TYPE_KEYS), [])
    assert set(_counts(stats)) == {*TYPE_KEYS, "grand_total"}


@pytest.mark.parametrize("hidden", TYPE_KEYS)
def test_a_hidden_type_is_neither_listed_nor_counted(every_type, hidden):
    before = _counts(_stats(every_type))
    every_type.cfg.unmatched_assets.hidden_types = [hidden]

    stats = _stats(every_type)

    after = _counts(stats)
    left = [n - gone for n, gone in zip(before["grand_total"], before[hidden])]
    assert after == {
        **{key: before[key] for key in TYPE_KEYS if key != hidden},
        "grand_total": tuple(left),
    }
    series = stats["unmatched"]["series"]
    listed = {key for key, rows in stats["unmatched"].items() if rows} - {"series"}
    listed |= {"series"} if any(s["missing_main_poster"] for s in series) else set()
    listed |= {"seasons"} if any(s["missing_seasons"] for s in series) else set()
    assert listed == {key for key in TYPE_KEYS if key != hidden}
    # Still offered, so it can come back.
    assert (stats["types"], stats["hidden_types"]) == (list(TYPE_KEYS), [hidden])


@pytest.mark.parametrize(
    "tab, state",
    [
        ("needs_review", "match_status='needs_review'"),
        ("ignored", "ignored=1"),
        ("locked", "user_confirmed=1"),
    ],
)
def test_a_hidden_type_is_in_no_other_tab_either(every_type, tab, state):
    for table in ("media_cache", "collections_cache"):
        every_type.sql(f"UPDATE {table} SET {state}")
    with_posters = set(TYPE_KEYS) - {"episode_cards"}
    everything = _kinds(_stats(every_type)[tab])
    assert everything == with_posters
    for hidden in sorted(with_posters):
        every_type.cfg.unmatched_assets.hidden_types = [hidden]
        stats = _stats(every_type)
        assert _kinds(stats[tab]) == with_posters - {hidden}
        assert stats["summary"][tab] == len(stats[tab])


def _told(chub):
    """The log of one Unmatched Assets run: the listed items, and the table after them."""
    logger = StubLogger()
    with chub.db() as db:
        UnmatchedAssets(logger=logger).print_stats(db)
    return "\n".join(map(str, logger.messages["info"])).split("Statistics")


def test_the_log_tells_what_each_item_lacks(every_type):
    items, table = _told(every_type)
    for line in (
        "Keeper",
        "The Agency (2024) — missing: main + S1, S2",
        "The Agency (2024) — 2 of 5 episodes have a card",
        "Queen",
        "Jazz",
        "Alien",
    ):
        assert line in items.splitlines()
    assert "Unmatched Episode Cards" in items and "Episode Cards" in table


def test_the_log_leaves_a_hidden_type_out(library):
    library.cfg.unmatched_assets.hidden_types = ["series", "episode_cards"]
    items, table = _told(library)
    assert "The Agency (2024) — missing: S1, S2" in items.splitlines()
    assert "have a card" not in items
    assert "Seasons" in table and "Series" not in table and "Cards" not in table


def test_the_page_saves_a_hidden_type_and_reads_it_back(library, monkeypatch, tmp_path):
    from backend.util import config as config_util

    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    (tmp_path / "config").mkdir()
    config_util.clear_config_cache()
    library.cfg.unmatched_assets.ignore_titles = ["Keep me"]
    config_util.save_config(library.cfg)
    monkeypatch.setattr("backend.util.base_module.load_config", config_util.load_config)
    db = library.db()
    monkeypatch.setattr("backend.modules.unmatched_assets.ChubDB", lambda *a, **k: db)
    app = FastAPI()
    app.state.logger = StubLogger()
    app.include_router(config_api.router)
    app.include_router(matching.router)
    client = TestClient(app)
    try:
        body = {"unmatched_assets": {"hidden_types": ["seasons"]}}
        saved = client.post("/api/config", json=body)
        data = client.get("/api/posters/unmatched/details").json()["data"]
        stored = config_util.load_config().unmatched_assets
    finally:
        config_util.clear_config_cache()

    assert saved.status_code == 200, json.dumps(saved.json())
    assert data["types"] == ["series", "seasons", "episode_cards"]
    assert data["hidden_types"] == ["seasons"]
    assert "seasons" not in data["summary"]
    assert (stored.hidden_types, stored.ignore_titles) == (["seasons"], ["Keep me"])


@pytest.mark.parametrize(
    "report",
    [
        "/api/posters/unmatched/stats",
        "/api/posters/unmatched/details",
        "/api/webhooks/unmatched/status",
    ],
)
def test_a_report_that_cannot_be_read_is_an_error_not_an_empty_one(
    library, monkeypatch, report
):
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: library.cfg)
    monkeypatch.setattr(
        "backend.modules.unmatched_assets.ChubDB", lambda *a, **k: library.db()
    )
    for file in library.root.glob("chub.db*"):
        file.write_bytes(b"no database" * 500)
    app = FastAPI()
    app.state.logger = StubLogger()
    app.include_router(matching.router)
    app.include_router(webhooks.router)
    answer = TestClient(app).get(report)
    assert (answer.status_code, answer.json()["success"]) == (500, False)
