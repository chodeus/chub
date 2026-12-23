"""update_media_plex_mappings: a cached row maps only to its own item's Plex row, of its own asset_type."""

import pytest

from backend.util.connector import Connector
from backend.util.database import ChubDB
from tests.conftest import StubLogger


@pytest.fixture
def db(tmp_path):
    """A ChubDB backed by a real (temporary) sqlite file."""
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _plex(db, title, asset_type, library, year="2021", paths=(), artist=None, **guids):
    """Add one Plex row and return its integer id."""
    row = {
        "plex_id": f"{library}-{artist}-{title}-{guids}",
        "parent_title": artist,
        "parent_normalized_title": artist and artist.lower(),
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
        "SELECT id FROM media_cache WHERE title=? AND asset_type=? ORDER BY id DESC",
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


def test_a_mapping_no_id_or_artist_contradicts_stays(db):
    """With no match now, a mapping to a row of the same type and no other id stays."""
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


@pytest.mark.parametrize("namesake", [{"tmdb": "1"}, {}])
def test_a_film_maps_to_the_plex_row_with_its_id_not_to_a_namesake(db, namesake):
    """The id decides, also against a film of that name Plex listed first or left unmatched."""
    _plex(db, "The Guilty", "movie", "Films", year="2021", **namesake)
    own = _plex(db, "The Guilty", "movie", "Films", year="2022", tmdb="2")
    film = _media(db, "The Guilty", "movie", "radarr", tmdb_id=2, year=2022)

    _stats, mapped = _remap(db)

    assert mapped[film] == own


@pytest.mark.parametrize("stored", [False, True])
def test_a_film_plex_does_not_have_is_not_mapped_to_its_namesake(db, stored):
    """Plex holds only the other film of that name: no mapping, and a stored one is cleared."""
    other = _plex(db, "The Guilty", "movie", "Films", year="2021", tmdb="1")
    film = _media(
        db, "The Guilty", "movie", "radarr", mapped=other if stored else None,
        tmdb_id=2, year=2022,
    )

    stats, mapped = _remap(db)

    assert mapped[film] is None
    assert stats == {"updated": 0, "no_match": 1, "cleared": int(stored)}


def test_a_film_plex_took_for_its_namesake_keeps_its_own_folder(db):
    """Plex gave the film's own file another film's id: the folder still maps it."""
    path = "/films/The Guilty (2022)/The Guilty.mkv"
    misread = _plex(db, "The Guilty", "movie", "Films", year="2021", paths=[path], tmdb="1")
    film = _media(
        db, "The Guilty", "movie", "radarr",
        tmdb_id=2, year=2022, folder="The Guilty (2022)", root_folder="/data/films",
    )

    _stats, mapped = _remap(db)

    assert mapped[film] == misread


def test_an_id_the_arr_does_not_know_does_not_block_the_title(db):
    """Sonarr sends tmdbId 0 for a show it has no TMDB number for."""
    row = _plex(db, "Bluey", "show", "TV", tmdb="82728")
    show = _media(db, "Bluey", "show", "sonarr", tmdb_id=0, tvdb_id=353546)

    _stats, mapped = _remap(db)

    assert mapped[show] == row


def test_each_copy_of_a_show_maps_to_the_library_that_holds_its_folder(db):
    """Plex lists a show's folder with no trailing slash."""
    folder = "Severance (2022)"
    hd = _plex(db, "Severance", "show", "TV", paths=[f"/tv/{folder}"], tvdb="371980")
    uhd = _plex(db, "Severance", "show", "TV 4K", paths=[f"/tv4k/{folder}"], tvdb="371980")
    ids = {"tvdb_id": 371980, "folder": folder}
    first = _media(db, "Severance", "show", "sonarr", root_folder="/data/tv", **ids)
    second = _media(db, "Severance", "show", "sonarr4k", root_folder="/data/tv4k", **ids)

    _stats, mapped = _remap(db)

    assert (mapped[first], mapped[second]) == (hd, uhd)


def _album(db, artist, group, mapped=None):
    """The media row of ``artist``'s "Greatest Hits", as a Lidarr sync writes it."""
    return _media(
        db, "Greatest Hits", "album", "lidarr", mapped=mapped, year=None,
        parent_title=artist, musicbrainz_id=group, folder=artist, root_folder="/data/music",
    )


def test_albums_that_share_a_title_map_to_their_own_artists_album(db):
    """Plex's album id is a release's and Lidarr's a release group's, so they never agree."""
    queen = _plex(db, "Greatest Hits", "album", "Music", artist="Queen", mbid="release-1")
    abba = _plex(db, "Greatest Hits", "album", "Music", artist="ABBA", mbid="release-2")
    queens = _album(db, "Queen", "group-1")
    # Stored by an older version: ABBA's album mapped to Queen's.
    abbas = _album(db, "ABBA", "group-2", mapped=queen)

    _stats, mapped = _remap(db)

    assert (mapped[queens], mapped[abbas]) == (queen, abba)


def test_an_album_is_not_left_on_another_artists_album(db):
    """Plex has only Queen's "Greatest Hits": ABBA's loses its stored mapping."""
    queen = _plex(db, "Greatest Hits", "album", "Music", artist="Queen", mbid="release-1")
    abbas = _album(db, "ABBA", "group-2", mapped=queen)

    _stats, mapped = _remap(db)

    assert mapped[abbas] is None


def test_a_mapping_that_is_already_right_is_not_counted_as_updated(db):
    """The second run changes nothing and says so."""
    _plex(db, "Dune", "movie", "Films", tmdb="438631")
    _media(db, "Dune", "movie", "radarr", tmdb_id=438631)

    first, _ = _remap(db)
    second, _ = _remap(db)

    assert (first["updated"], second["updated"]) == (1, 0)
