"""Golden end-to-end matching tests.

Each case drops a real poster filename on disk, runs the ACTUAL parsing
(_get_assets_files -> poster_cache) and the ACTUAL matcher (match_item) against
a constructed *arr media row, and asserts match / no-match. This exercises the
whole chain — parse, normalize, classify, candidate lookup, is_match — as one
unit, which is where the season-regex and article-prefix bugs slipped through
unit tests.

To add a regression: append a (files, media, expect_match) row to CASES.
"""

import os

import pytest

from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from tests.conftest import StubLogger


def _make_module():
    m = object.__new__(PosterRenamerr)
    m.logger = StubLogger()
    m._cancel_event = None
    return m


def _open_db(tmp_path):
    db = ChubDB(logger=StubLogger(), db_path=str(tmp_path / "golden.db"), quiet=True)
    db.__enter__()
    db._ensure_schema_initialized()
    return db


def _drop(root, files):
    for name in files:
        full = os.path.join(root, name)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(b"x")


_fake_id = [100000]


def media(
    asset_type,
    title,
    year=None,
    season=None,
    tmdb=None,
    tvdb=None,
    imdb=None,
    akas=None,
):
    """Build an *arr media row the way connector/normalization would."""
    _fake_id[0] += 1
    import json

    return {
        "id": _fake_id[0],
        "asset_type": asset_type,
        "title": title,
        "normalized_title": normalize_titles(title),
        "year": year,
        "season_number": season,
        "tmdb_id": tmdb,
        "tvdb_id": tvdb,
        "imdb_id": imdb,
        "instance_name": "radarr" if asset_type == "movie" else "sonarr",
        "library_name": "Library",
        "alternate_titles": json.dumps(akas or []),
        "normalized_alternate_titles": json.dumps(
            [normalize_titles(a) for a in (akas or [])]
        ),
    }


_BATMAN_SERIES = "Batman (1966) {tmdb-2287} {tvdb-77871} {imdb-tt0059968}"
BATMAN_1966_DRIVE = [
    "Batman (1966) {tmdb-2661} {imdb-tt0060153}.jpg",
    f"{_BATMAN_SERIES}.jpg",
    f"{_BATMAN_SERIES} - Season 1.jpg",
]

# (poster filenames, media row, expected_match: a bool, or the basename it must pick)
CASES = [
    # --- a film and its namesake series in one drive: each finds its own ---
    (
        BATMAN_1966_DRIVE,
        media("movie", "Batman", 1966, tmdb=2661, imdb="tt0060153"),
        BATMAN_1966_DRIVE[0],
    ),
    (
        BATMAN_1966_DRIVE,
        media("show", "Batman", 1966, tvdb=77871, tmdb=2287, imdb="tt0059968"),
        BATMAN_1966_DRIVE[1],
    ),
    # --- a series' main poster tagged with an id its season posters lack ---
    (
        ["Severance (2022) {tmdb-95396}.jpg", "Severance (2022) - Season 1.jpg"],
        media("show", "Severance", 2022, tvdb=371980, tmdb=95396, imdb="tt11280740"),
        "Severance (2022) {tmdb-95396}.jpg",
    ),
    # --- id matches ---
    (
        ["Open Season 2 (2008) {tmdb-13690} {imdb-tt1107365}.jpg"],
        media("movie", "Open Season 2", 2008, tmdb=13690, imdb="tt1107365"),
        True,
    ),
    (
        ["Open Season 3 (2010) {tmdb-51170}.jpg"],
        media("movie", "Open Season 3", 2010, tmdb=51170),
        True,
    ),
    # --- no-id, article-prefixed show season (the The Lovers bug) ---
    (
        ["The Lovers (2023) - Season 1.jpg"],
        media("show", "The Lovers", 2023, season=1, tvdb=421837),
        True,
    ),
    # --- no-id season, year present, no article ---
    (
        ["Amazing Stories (1985) - Season 1.jpg"],
        media("show", "Amazing Stories", 1985, season=1, tvdb=1),
        True,
    ),
    # --- Specials -> season 0 ---
    (
        ["An Idiot Abroad (2010) - Specials.jpg"],
        media("show", "An Idiot Abroad", 2010, season=0, tvdb=2),
        True,
    ),
    # --- article-prefixed movie, by id ---
    (
        ["A Few Good Men (1992) {tmdb-881}.jpg"],
        media("movie", "A Few Good Men", 1992, tmdb=881),
        True,
    ),
    # --- singular "Special" in a movie title is NOT a season ---
    (
        ["X-Men First Class 35mm Special (2012) {tmdb-691677}.jpg"],
        media("movie", "X-Men First Class 35mm Special", 2012, tmdb=691677),
        True,
    ),
    # --- collection (no year on either side) ---
    (
        ["Marvel Cinematic Universe Collection.jpg"],
        media("collection", "Marvel Cinematic Universe Collection"),
        True,
    ),
    # --- AKA / alternate title match ---
    (
        ["Origen (2010).jpg"],
        media("movie", "Inception", 2010, akas=["Origen"]),
        True,
    ),
    # --- yearless season poster still matches a yeared *arr row ---
    (
        ["Breaking Bad - Season 1.jpg"],
        media("show", "Breaking Bad", 2008, season=1, tvdb=3),
        True,
    ),
    # --- wrong year must NOT match ---
    (
        ["The Lovers (2017).jpg"],
        media("movie", "The Lovers", 2023, tmdb=999),
        False,
    ),
    # --- different title must NOT match ---
    (
        ["Completely Different (2020).jpg"],
        media("movie", "The Lovers", 2020),
        False,
    ),
]


@pytest.mark.parametrize("files,media_row,expect", CASES)
def test_match_golden(tmp_path, files, media_row, expect):
    m = _make_module()
    db = _open_db(tmp_path)
    try:
        src = str(tmp_path / "posters")
        _drop(src, files)
        for rec in m._get_assets_files(src):
            db.poster.upsert(rec)
        result = m.match_item(
            dict(media_row), db, is_collection=media_row["asset_type"] == "collection"
        )
        assert result["matched"] is bool(expect), (
            f"{files[0]!r} vs {media_row['title']!r} "
            f"({media_row.get('year')}, season={media_row.get('season_number')}) "
            f"expected matched={expect}, got {result['matched']}; reasons={result.get('reasons')}"
        )
        if isinstance(expect, str):
            assert os.path.basename(result["match"]["file"]) == expect
    finally:
        db.__exit__(None, None, None)
