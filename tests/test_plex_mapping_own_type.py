"""update_media_plex_mappings: a cached row maps only to a Plex row of its own asset_type."""

import pytest

from backend.util.connector import Connector
from backend.util.database import ChubDB
from tests.conftest import StubLogger


@pytest.fixture
def db(tmp_path):
    """A ChubDB backed by a real (temporary) sqlite file."""
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _plex(db, title, asset_type, library, year="2021", paths=(), **guids):
    """Add one Plex row and return its integer id."""
    row = {
        "plex_id": f"{library}-{title}",
        "instance_name": "plex",
        "asset_type": asset_type,
        "library_name": library,
        "title": title,
        "normalized_title": title.lower(),
        "year": year,
        "guids": guids,
        "labels": [],
        "season_number": None,
        "file_paths": list(paths),
    }
    db.plex.upsert(row)
    return next(r["id"] for r in db.plex.get_all() if r["plex_id"] == row["plex_id"])


def _media(db, title, asset_type, source, mapped=None, **fields):
    """Add one media row, mapped to Plex row ``mapped``, and return its integer id."""
    item = {"title": title, "normalized_title": title.lower(), "year": 2021, **fields}
    db.media.upsert(item, asset_type, source, source)
    row = db.media.execute_query(
        "SELECT id FROM media_cache WHERE title=? AND asset_type=?",
        (title, asset_type),
        fetch_one=True,
    )
    db.media.execute_query(
        "UPDATE media_cache SET plex_mapping_id=? WHERE id=?", (mapped, row["id"])
    )
    return row["id"]


def _remap(db):
    """Run the real mapping step; return its counts and each media row's stored mapping."""
    stats = Connector(db=db, logger=None, instance_map={}).update_media_plex_mappings()
    return stats, {r["id"]: r["plex_mapping_id"] for r in db.media.get_all()}


def test_a_movie_skips_the_show_that_shares_its_tmdb_number(db):
    """TMDB numbers films and shows apart: film 100 is not show 100."""
    _plex(db, "Other Show", "show", "TV", tmdb="100", tvdb="5")
    film = _plex(db, "Dune", "movie", "Films", tmdb="100", imdb="tt1")
    movie = _media(db, "Dune", "movie", "radarr", tmdb_id=100)

    stats, mapped = _remap(db)

    assert (mapped[movie], stats) == (film, {"updated": 1, "no_match": 0, "cleared": 0})


def test_a_mapping_to_another_type_moves_to_the_row_of_its_own_type(db):
    """An album mapped to a film of the same name is re-checked and lands on the album."""
    film = _plex(db, "Purple Rain", "movie", "Films", year="1984")
    record = _plex(db, "Purple Rain", "album", "Music", year="1984")
    album = _media(db, "Purple Rain", "album", "lidarr", mapped=film, year=None)

    _stats, mapped = _remap(db)

    assert mapped[album] == record


def test_a_mapping_to_another_type_is_cleared_when_its_own_type_has_no_match(db):
    """A show mapped to an album, with no show at all in Plex, loses the mapping."""
    record = _plex(db, "Euphoria", "album", "Music")
    show = _media(db, "Euphoria", "show", "sonarr", mapped=record)

    stats, mapped = _remap(db)

    assert (mapped[show], stats) == (None, {"updated": 0, "no_match": 1, "cleared": 1})


def test_a_mapping_to_a_plex_row_that_is_gone_is_cleared(db):
    """A row whose Plex row left the cache, and that matches nothing now, loses the mapping."""
    _plex(db, "Kept", "movie", "Films")
    movie = _media(db, "Gone", "movie", "radarr", mapped=9999)

    stats, mapped = _remap(db)

    assert (mapped[movie], stats["cleared"]) == (None, 1)


def test_mappings_within_a_type_are_never_cleared(db):
    """A mapping of the row's own type stays: one not re-checked, and a GUID sibling with no match."""
    renamed = _plex(db, "New Name", "movie", "Films")
    first = _plex(db, "Twin", "movie", "Films", year="1990", tmdb="7")
    _plex(db, "Twin", "movie", "Films 4K", year="1990", tmdb="7")
    steady = _media(db, "Old Name", "movie", "radarr", mapped=renamed)
    sibling = _media(db, "Unrelated", "movie", "radarr", mapped=first)

    stats, mapped = _remap(db)

    assert (mapped[steady], mapped[sibling], stats["cleared"]) == (renamed, first, 0)


def test_a_mapping_to_a_guid_sibling_moves_to_the_copy_its_folder_names(db):
    """Two Plex copies share their GUIDs: the row's root folder and folder pick between them."""
    first = _plex(db, "Twin", "movie", "Films", paths=["/films/Twin (2021)/Twin.mkv"], tmdb="7")
    other = _plex(db, "Twin", "movie", "Films 4K", paths=["/films4k/Twin (2021)/Twin.mkv"], tmdb="7")
    movie = _media(
        db, "Twin", "movie", "radarr", mapped=first,
        tmdb_id=7, folder="Twin (2021)", root_folder="/data/media/films4k",
    )

    _stats, mapped = _remap(db)

    assert mapped[movie] == other


def test_an_empty_plex_cache_clears_nothing(db):
    """No Plex rows may be a failed read, so a stored mapping stays."""
    movie = _media(db, "Dune", "movie", "radarr", mapped=5)

    stats, mapped = _remap(db)

    assert (mapped[movie], stats) == (5, {"updated": 0, "no_match": 0, "cleared": 0})
