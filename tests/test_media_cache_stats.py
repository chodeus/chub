"""Library-statistics semantics: 'missing' is monitored + no-file + RELEASED;
unreleased monitored items are 'upcoming', not missing; Lidarr album release
dates gate this; artist container rows are excluded from in_library / missing /
upcoming (their albums carry the signal) so the count matches Lidarr's
album-level wanted/missing.
"""

import os
import tempfile

import pytest

from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from tests.conftest import StubLogger


@pytest.fixture
def db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    d = ChubDB(logger=StubLogger(), db_path=path, quiet=True)
    d.__enter__()
    d._ensure_schema_initialized()
    try:
        yield d
    finally:
        d.__exit__(None, None, None)
        try:
            os.unlink(path)
        except OSError:
            pass


def _item(title, **over):
    base = dict(
        title=title,
        normalized_title=normalize_titles(title),
        year=2026,
        alternate_titles=[],
        normalized_alternate_titles=[],
        monitored=True,
        has_content=False,
    )
    base.update(over)
    return base


def _seed(db):
    # Albums (Lidarr) — release_date gates missing vs upcoming
    db.media.upsert(
        _item("Rel Missing", release_date="2020-01-01"), "album", "lidarr", "Lidarr"
    )
    db.media.upsert(
        _item("Rel InLib", release_date="2020-01-01", has_content=True),
        "album",
        "lidarr",
        "Lidarr",
    )
    db.media.upsert(
        _item("Future Album", release_date="2099-01-01"), "album", "lidarr", "Lidarr"
    )
    db.media.upsert(
        _item("No Date"), "album", "lidarr", "Lidarr"
    )  # NULL date -> released
    # Artist container rows — must be excluded from in_library/missing/upcoming
    db.media.upsert(_item("Artist NoMusic"), "artist", "lidarr", "Lidarr")
    db.media.upsert(
        _item("Artist WithMusic", has_content=True), "artist", "lidarr", "Lidarr"
    )
    # Movies (Radarr) — status gates release for non-albums
    db.media.upsert(
        _item("Movie Released", status="released"), "movie", "radarr", "radarr"
    )
    db.media.upsert(
        _item("Movie Announced", status="announced"), "movie", "radarr", "radarr"
    )


def test_missing_is_released_only_upcoming_split_artists_excluded(db):
    _seed(db)
    s = db.media.get_stats()

    # missing = Rel Missing + No Date (albums) + Movie Released
    assert s["missing"] == 3
    # upcoming = Future Album + Movie Announced
    assert s["upcoming"] == 2
    # in_library = Rel InLib only (artist-with-music excluded)
    assert s["in_library"] == 1


def test_by_type_breakdown(db):
    _seed(db)
    by_type = {r["asset_type"]: r for r in db.media.get_stats()["by_type"]}

    assert by_type["album"]["missing"] == 2  # Rel Missing + No Date
    assert by_type["album"]["upcoming"] == 1  # Future Album
    assert by_type["album"]["in_library"] == 1  # Rel InLib

    assert by_type["movie"]["missing"] == 1  # Movie Released
    assert by_type["movie"]["upcoming"] == 1  # Movie Announced

    # Artist rows count toward total/monitored but never content metrics.
    assert by_type["artist"]["total"] == 2
    assert by_type["artist"]["in_library"] == 0
    assert by_type["artist"]["missing"] == 0
    assert by_type["artist"]["upcoming"] == 0


def test_by_instance_lidarr_excludes_artists(db):
    _seed(db)
    detailed = db.media.get_detailed_stats()
    lidarr = next(r for r in detailed["by_instance"] if r["instance_name"] == "Lidarr")
    # Album-level only: Rel Missing + No Date missing; Future upcoming; Rel InLib in library.
    assert lidarr["missing"] == 2
    assert lidarr["upcoming"] == 1
    assert lidarr["in_library"] == 1
    # Container count surfaced per-instance for the row's "N artists" stat.
    assert lidarr["artist_count"] == 2


# --- Sonarr: episode-level units (seasons expand to episodes) ---


def _season(title, season_number, files, aired, total, monitored=True):
    return _item(
        title,
        season_number=season_number,
        episode_files=files,
        aired_episodes=aired,
        total_episodes=total,
        monitored=monitored,
        has_content=(files > 0),
    )


def _seed_show(db):
    # One show: container row + 3 season rows with episode counts.
    db.media.upsert(_item("Test Show", season_number=None), "show", "sonarr", "sonarr")
    db.media.upsert(
        _season("Test Show", 1, 8, 10, 10), "show", "sonarr", "sonarr"
    )  # 2 missing
    db.media.upsert(
        _season("Test Show", 2, 4, 4, 10), "show", "sonarr", "sonarr"
    )  # 6 upcoming
    db.media.upsert(
        _season("Test Show", 0, 2, 5, 5, monitored=False), "show", "sonarr", "sonarr"
    )  # unmonitored


def test_show_stats_are_episode_level(db):
    _seed_show(db)
    by_type = {r["asset_type"]: r for r in db.media.get_stats()["by_type"]}
    show = by_type["show"]
    assert show["units"] == 25  # total episodes 10+10+5 (container row = 0)
    assert show["in_library"] == 14  # episode_files 8+4+2
    assert show["missing"] == 2  # S1 aired-files; S2 complete; S0 unmonitored
    assert show["upcoming"] == 6  # S2 not-yet-aired; S0 unmonitored
    assert show["total"] == 4  # rows: 1 container + 3 seasons
    assert show["show_count"] == 1
    assert show["monitored_shows"] == 1  # the container row is monitored
    assert show["season_count"] == 3


def test_show_by_instance_episode_level(db):
    _seed_show(db)
    detailed = db.media.get_detailed_stats()
    son = next(r for r in detailed["by_instance"] if r["instance_name"] == "sonarr")
    assert son["units"] == 25
    assert son["in_library"] == 14
    assert son["missing"] == 2
    assert son["upcoming"] == 6
    # Container counts surfaced per-instance for the row's series/seasons stats.
    assert son["show_count"] == 1
    assert son["season_count"] == 3


def test_missing_excludes_unmonitored_artist_albums(db):
    # Released, monitored albums with no file: one under a monitored artist
    # (counts), one under an unmonitored artist (excluded — Lidarr's behaviour).
    db.media.upsert(
        _item("Mon Artist Album", release_date="2020-01-01", artist_monitored=True),
        "album",
        "lidarr",
        "Lidarr",
    )
    db.media.upsert(
        _item("Unmon Artist Album", release_date="2020-01-01", artist_monitored=False),
        "album",
        "lidarr",
        "Lidarr",
    )
    assert db.media.get_stats()["missing"] == 1


def test_upsert_normalizes_source_to_lowercase(db):
    # Any caller (e.g. the webhook path) may pass a title-cased service type;
    # it must be stored lowercase so it matches sync_state.scope / the stats
    # type labels and the freshness lookup.
    db.media.upsert(_item("Show A", season_number=None), "show", "Sonarr", "sonarr")
    db.media.upsert(_item("Movie A"), "movie", "RADARR", "radarr")
    sources = {
        r["source"]
        for r in db.media.execute_query(
            "SELECT source FROM media_cache", fetch_all=True
        )
    }
    assert sources == {"sonarr", "radarr"}
    by_inst = db.media.get_detailed_stats()["by_instance"]
    assert all(r["source"] == r["source"].lower() for r in by_inst)


# --- Breakdowns: one count per film, show or artist ---

_BREAKDOWNS = {
    "by_status": [{"status": "ended", "count": 1}],
    "by_language": [{"language": "English", "count": 1}],
    "by_rating": [{"rating": "TV-MA", "count": 1}],
    "by_studio": [{"studio": "HBO", "count": 1}],
    "by_decade": [{"decade": "2020s", "count": 1}],
    "by_runtime": [{"bucket": "30-60m", "count": 1}],
    "by_genre": [{"genre": "Drama", "count": 1}],
    "by_root_folder": [{"root_folder": "/data/tv", "count": 1}],
    "by_tags": [{"tag": "kids", "count": 1}],
}
_SHOW = {
    "status": "ended", "language": "English", "rating": "TV-MA", "studio": "HBO",
    "runtime": 55, "genre": '["Drama"]', "root_folder": "/data/tv", "tags": ["kids"],
}


def test_each_breakdown_counts_a_show_once_whatever_its_seasons(db):
    """A sync copies the show's fields to each of its season rows."""
    db.media.upsert(_item("Test Show", **_SHOW), "show", "sonarr", "sonarr")
    for number in (0, 1, 2):
        season = _season("Test Show", number, 1, 1, 1, monitored=number > 0)
        db.media.upsert({**season, **_SHOW}, "show", "sonarr", "sonarr")

    detailed = db.media.get_detailed_stats()

    assert {key: detailed[key] for key in _BREAKDOWNS} == _BREAKDOWNS
    # Its unmonitored Specials do not make an unmonitored title.
    assert detailed["monitored"] == {"monitored": 1, "unmonitored": 0}


def _seed_artist(db):
    """One artist with two albums, which carry the artist's fields."""
    shared = {"status": "continuing", "root_folder": "/data/music", "tags": ["live"]}
    db.media.upsert(_item("Queen", **shared), "artist", "lidarr", "Lidarr")
    for title in ("Jazz", "Innuendo"):
        db.media.upsert(
            _item(title, parent_title="Queen", **shared), "album", "lidarr", "Lidarr"
        )


@pytest.mark.parametrize("asked, count", [(None, 1), ("artist", 1), ("album", 2)])
def test_the_breakdowns_count_an_artist_once_and_albums_when_asked(db, asked, count):
    _seed_artist(db)

    detailed = db.media.get_detailed_stats(asset_type=asked)

    assert detailed["by_status"] == [{"status": "continuing", "count": count}]
    assert detailed["by_tags"] == [{"tag": "live", "count": count}]
    assert detailed["monitored"] == {"monitored": count, "unmonitored": 0}


def test_a_new_show_is_listed_once_in_recently_added(db):
    _seed_show(db)
    _seed_artist(db)

    recent = db.media.get_recently_added()

    assert sorted(item["title"] for item in recent["items"]) == [
        "Innuendo", "Jazz", "Queen", "Test Show",
    ]
    assert (recent["last_7d"], recent["last_30d"]) == (4, 4)
    # The Media Statistics page keys its rows by id.
    assert len({item["id"] for item in recent["items"]}) == 4
    # The system digest's media_added counts the same rows.
    assert db.media.count_added_since("2020-01-01T00:00:00+00:00") == 4
