"""update_media_plex_mappings: which Plex row, if any, each cached row maps to."""

import pytest
from unidecode import unidecode

from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from tests.conftest import StubLogger


@pytest.fixture
def db(tmp_path):
    """A ChubDB backed by a real (temporary) sqlite file."""
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _plex(
    db, title, asset_type, library,
    year="2021", paths=(), artist=None, season=None, **guids,
):
    """Add one Plex row and return its integer id."""
    row = {
        "plex_id": f"{library}-{artist}-{title}-{season}-{guids}",
        "parent_title": artist,
        "parent_normalized_title": artist and normalize_titles(artist),
        "instance_name": "plex",
        "asset_type": asset_type,
        "library_name": library,
        "title": title,
        "normalized_title": title.lower(),
        "year": year,
        "guids": guids,
        "labels": [],
        "season_number": season,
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
    """The id decides, also against a film of that name that Plex listed first."""
    _plex(db, "The Guilty", "movie", "Films", year="2021", **namesake)
    own = _plex(db, "The Guilty", "movie", "Films", year="2022", tmdb="2")
    film = _media(db, "The Guilty", "movie", "radarr", tmdb_id=2, year=2022)

    _stats, mapped = _remap(db)

    assert mapped[film] == own


@pytest.mark.parametrize("stored", [False, True])
def test_a_film_plex_does_not_have_is_not_mapped_to_its_namesake(db, stored):
    """Plex holds only the other film: no mapping, and a stored one is cleared."""
    other = _plex(db, "The Guilty", "movie", "Films", year="2021", tmdb="1")
    film = _media(
        db, "The Guilty", "movie", "radarr", mapped=other if stored else None,
        tmdb_id=2, year=2022,
    )

    stats, mapped = _remap(db)

    assert mapped[film] is None
    assert stats == {"updated": 0, "no_match": 1, "cleared": int(stored)}


@pytest.mark.parametrize("mount", ["/films", "/data/cinema"])
@pytest.mark.parametrize("year, ids", [("2021", {"tmdb": "1"}), ("1984", {"tmdb": "1"}), ("1984", {})])
@pytest.mark.parametrize("stored", [False, True])
def test_a_film_plex_took_for_its_namesake_keeps_its_own_folder(
    db, mount, year, ids, stored
):
    """Plex read the film's own file as another film: the folder still maps it."""
    path = f"{mount}/The Guilty (2022)/The Guilty.mkv"
    misread = _plex(db, "The Guilty", "movie", "Films", year=year, paths=[path], **ids)
    film = _media(
        db, "The Guilty", "movie", "radarr", mapped=misread if stored else None,
        tmdb_id=2, year=2022, folder="The Guilty (2022)", root_folder="/data/films",
    )

    _stats, mapped = _remap(db)

    assert mapped[film] == misread


@pytest.mark.parametrize("folder, stays", [("Dune (2021)", True), ("Other (2021)", False)])
def test_a_mapping_to_a_film_plex_read_as_another_title_stays_by_its_folder(
    db, folder, stays
):
    """Neither the title nor an id agrees; only the folder says whose file it is."""
    path = f"/cinema/{folder}/film.mkv"
    misread = _plex(db, "Dune Drifter", "movie", "Films", paths=[path], tmdb="1")
    film = _media(
        db, "Dune", "movie", "radarr", mapped=misread,
        tmdb_id=2, folder="Dune (2021)", root_folder="/data/films",
    )

    _stats, mapped = _remap(db)

    assert mapped[film] == (misread if stays else None)


def test_a_namesake_of_another_year_elsewhere_is_no_match(db):
    """Only the folder can overrule the year, and this one is not the film's."""
    path = "/films/The Guilty (1984)/The Guilty.mkv"
    _plex(db, "The Guilty", "movie", "Films", year="1984", paths=[path])
    film = _media(
        db, "The Guilty", "movie", "radarr",
        tmdb_id=2, year=2022, folder="The Guilty (2022)", root_folder="/data/films",
    )

    _stats, mapped = _remap(db)

    assert mapped[film] is None


@pytest.mark.parametrize("plex_id", ["1", "2"])
def test_a_film_in_its_own_folder_wins_over_a_row_with_its_id_elsewhere(db, plex_id):
    """Plex mounts the root under another name; "2" is a namesake's id."""
    _plex(db, "The Guilty", "movie", "Old", paths=["/old/Guilty/a.mkv"], tmdb="1")
    path = "/cinema/The Guilty (2021)/film.mkv"
    own = _plex(db, "The Guilty", "movie", "Films", paths=[path], tmdb=plex_id)
    film = _media(
        db, "The Guilty", "movie", "radarr", mapped=own, tmdb_id=1,
        folder="The Guilty (2021)", root_folder="/data/films",
    )

    _stats, mapped = _remap(db)

    assert mapped[film] == own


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
    uhd = _plex(db, "Severance", "show", "4K", paths=[f"/tv4k/{folder}"], tvdb="371980")
    ids = {"tvdb_id": 371980, "folder": folder}
    first = _media(db, "Severance", "show", "sonarr", root_folder="/data/tv", **ids)
    second = _media(db, "Severance", "show", "sonarr4k", root_folder="/tv4k", **ids)

    _stats, mapped = _remap(db)

    assert (mapped[first], mapped[second]) == (hd, uhd)


@pytest.mark.parametrize("folder, kept", [("Nirvana", True), ("Nirvana (UK)", False)])
def test_an_artist_with_another_id_maps_only_by_its_folder(db, folder, kept):
    """Plex has one Nirvana, under the other one's id: its folder says whose it is."""
    row = _plex(db, "Nirvana", "artist", "Music", paths=["/music/Nirvana"], mbid="us")
    artist = _media(
        db, "Nirvana", "artist", "lidarr", mapped=row, year=None,
        musicbrainz_id="uk", folder=folder, root_folder="/data/music",
    )

    _stats, mapped = _remap(db)

    assert mapped[artist] == (row if kept else None)


def _album(db, artist, group, mapped=None, title="Greatest Hits", **fields):
    """The media row of ``artist``'s "Greatest Hits", as a Lidarr sync writes it."""
    return _media(
        db, title, "album", "lidarr", mapped=mapped, year=None, folder=artist,
        parent_title=unidecode(artist), musicbrainz_id=group, root_folder="/data/music",
        **fields,
    )


def test_albums_that_share_a_title_map_to_their_own_artists_album(db):
    """Plex's album id is a release's, Lidarr's a release group's: they never agree."""
    queen = _plex(db, "Greatest Hits", "album", "Music", artist="Queen", mbid="r-1")
    abba = _plex(db, "Greatest Hits", "album", "Music", artist="ABBA", mbid="release-2")
    queens = _album(db, "Queen", "group-1")
    # Stored by an older version: ABBA's album mapped to Queen's.
    abbas = _album(db, "ABBA", "group-2", mapped=queen)

    _stats, mapped = _remap(db)

    assert (mapped[queens], mapped[abbas]) == (queen, abba)


def test_an_album_is_not_left_on_another_artists_album(db):
    """Plex has only Queen's "Greatest Hits": ABBA's loses its stored mapping."""
    queen = _plex(db, "Greatest Hits", "album", "Music", artist="Queen", mbid="r-1")
    abbas = _album(db, "ABBA", "group-2", mapped=queen)

    _stats, mapped = _remap(db)

    assert mapped[abbas] is None


@pytest.mark.parametrize("titles", [("Weezer", "Weezer"), ("÷", "=")])
def test_two_albums_with_one_title_key_map_by_year(db, titles):
    """A title of symbols has an empty key; an album row has a date, not a year."""
    plex, rows = [], []
    for title, year in zip(titles, ("1994", "2001"), strict=True):
        ids = {"artist": "W", "mbid": year}
        plex.append(_plex(db, title, "album", "Music", year=year, **ids))
    for title, year in zip(titles[::-1], ("2001", "1994"), strict=True):
        rows.append(
            _media(
                db, title, "album", "lidarr", year=None, parent_title="W",
                musicbrainz_id=f"g-{year}", release_date=f"{year}-05-10T00:00:00Z",
            )
        )

    _stats, mapped = _remap(db)

    assert [mapped[row] for row in rows] == plex[::-1]


@pytest.mark.parametrize(
    "released, years, stored, best",
    [
        ("2001", ("1994", ""), 0, 1),
        ("2001", ("2003", ""), 0, 1),
        ("2001", ("", "2001"), 0, 1),
        ("2001", ("2002", "2001"), 0, 1),
        ("0001", ("1994", ""), 0, 0),
        ("0001", ("1994", ""), 1, 1),
    ],
    ids=["none-over-wrong", "none-over-near", "right", "exact", "undated", "undated-2"],
)
def test_an_album_takes_the_nearest_year(db, released, years, stored, best):
    """Lidarr dates an undated album 0001: only its stored mapping can decide."""
    rows = [
        _plex(db, "Weezer", "album", "Music", year=year, artist="W", mbid=f"r-{year}")
        for year in years
    ]
    album = _media(
        db, "Weezer", "album", "lidarr", mapped=rows[stored], year=None,
        parent_title="W", musicbrainz_id="g-1",
        release_date=f"{released}-01-01T00:00:00Z",
    )

    _stats, mapped = _remap(db)

    assert mapped[album] == rows[best]


def test_an_album_goes_to_the_artist_with_its_id_not_to_a_namesake(db):
    """Plex names the artist "Nirvana (UK)", and has another "Nirvana"."""
    _plex(db, "Nirvana", "artist", "Music", mbid="us")
    _plex(db, "Nirvana (UK)", "artist", "Music", mbid="uk")
    _plex(db, "Greatest Hits", "album", "Music", artist="Nirvana", mbid="r-1")
    uk = "Nirvana (UK)"
    own = _plex(db, "Greatest Hits", "album", "Music", artist=uk, mbid="r-2")
    album = _album(db, "Nirvana", "group-1", parent_musicbrainz_id="uk")

    _stats, mapped = _remap(db)

    assert mapped[album] == own


def test_an_album_nothing_tells_from_a_namesakes_keeps_its_stored_mapping(db):
    """Two Plex artists of one name, each with an album of this title and year."""
    for mbid in ("us", "uk"):
        _plex(db, "Nirvana", "artist", "Music", mbid=mbid)
        last = _plex(db, "Hits", "album", "Music", artist="Nirvana", mbid=f"r-{mbid}")
    album = _album(
        db, "Nirvana", "group-1", mapped=last, title="Hits", parent_musicbrainz_id="uk"
    )

    stats, mapped = _remap(db)

    assert (mapped[album], stats["updated"]) == (last, 0)


@pytest.mark.parametrize("ids", [("uk", "us"), ("us", "uk")])
def test_an_album_maps_when_plex_has_two_artists_of_one_name(db, ids):
    for mbid in ids:
        _plex(db, "Nirvana", "artist", "Music", mbid=mbid)
    own = _plex(db, "Rainbow Chaser", "album", "Music", artist="Nirvana", mbid="r-1")
    album = _album(
        db, "Nirvana UK", "group-1", title="Rainbow Chaser", parent_musicbrainz_id="uk"
    )

    _stats, mapped = _remap(db)

    assert mapped[album] == own


def test_a_specials_row_maps_to_plexs_specials(db):
    """Without Specials in Plex it takes the show's own row."""
    own = {"tvdb_id": 9, "folder": "Bluey", "root_folder": "/data/tv"}
    show = _plex(db, "Bluey", "show", "TV", paths=["/tv/Bluey"], tvdb="9")
    specials = _media(db, "Bluey", "show", "sonarr", season_number=0, **own)
    _stats, before = _remap(db)

    row = _plex(db, "Bluey", "show", "TV", paths=["/tv/Bluey"], season=0, tvdb="9")
    _stats, after = _remap(db)

    assert (before[specials], after[specials]) == (show, row)


def test_an_album_maps_when_plex_spells_its_artist_otherwise(db):
    """The two artist rows share a MusicBrainz id, in Plex written in capitals."""
    _plex(db, "Sheena Ringo", "artist", "Music", mbid="ARTIST-1")
    _plex(db, "Queen", "artist", "Music", mbid="ARTIST-2")
    _plex(db, "Greatest Hits", "album", "Music", artist="Queen", mbid="release-2")
    name = "Sheena Ringo"
    own = _plex(db, "Greatest Hits", "album", "Music", artist=name, mbid="r-1")
    album = _album(db, "椎名林檎", "group-1", parent_musicbrainz_id="artist-1")

    _stats, mapped = _remap(db)

    assert mapped[album] == own


@pytest.mark.parametrize("artist", ["スピッツ", "Алёна Швец", "Sigur Rós"])
def test_an_album_maps_whatever_letters_its_artist_is_written_in(db, artist):
    """A Lidarr sync stores the artist's name in ASCII; Plex keeps the letters."""
    own = _plex(db, "Greatest Hits", "album", "Music", artist=artist, mbid="release-1")
    album = _album(db, artist, "group-1", mapped=own)

    _stats, mapped = _remap(db)

    assert mapped[album] == own


def test_a_film_with_no_shared_id_maps_whatever_letters_its_title_is_in(db):
    """A Radarr sync stores the title in ASCII too."""
    own = _plex(db, "ガールズ", "movie", "Films")
    film = _media(db, unidecode("ガールズ"), "movie", "radarr", tmdb_id=1)

    _stats, mapped = _remap(db)

    assert mapped[film] == own


def test_a_mapping_that_is_already_right_is_not_counted_as_updated(db):
    """The second run changes nothing and says so."""
    _plex(db, "Dune", "movie", "Films", tmdb="438631")
    _media(db, "Dune", "movie", "radarr", tmdb_id=438631)

    first, _ = _remap(db)
    second, _ = _remap(db)

    assert (first["updated"], second["updated"]) == (1, 0)
