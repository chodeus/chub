"""Media search finds an album by its artist too."""

import pytest

from backend.util.arr import normalize_arr_media
from backend.util.connector import Connector
from backend.util.database import ChubDB
from tests.conftest import StubLogger

LIBRARY = {
    "Queen": ["Jazz", "Greatest Hits"],
    "ABBA": ["Greatest Hits"],
    "Björk": ["Post"],
    "AC/DC": ["Back in Black"],
    "!!!": ["Louden Up Now"],
    "David Bowie": ["★"],
}


@pytest.fixture
def db(tmp_path):
    """A film, and the rows a Lidarr sync stores for LIBRARY."""
    names = list(LIBRARY)

    def albums(artist_id):
        return [
            {"id": 100 * artist_id + i, "title": t, "foreignAlbumId": f"{artist_id}-{i}"}
            for i, t in enumerate(LIBRARY[names[artist_id]])
        ]

    raw = [
        normalize_arr_media(
            {"id": i, "artistName": name, "path": f"/m/{i}", "foreignArtistId": f"a{i}"},
            [],
            "lidarr",
            include_episode=True,
            episode_lookup=albums,
        )
        for i, name in enumerate(names)
    ]
    rows = Connector._process_arr_media(object.__new__(Connector), raw, "artist")
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"), quiet=True) as d:
        for kind in ("artist", "album"):
            group = [r for r in rows if r.get("asset_type", "artist") == kind]
            d.media.sync_for_instance("Music", "lidarr", kind, group, StubLogger())
        d.media.execute_query(
            "INSERT INTO media_cache (identity_key, instance_name, asset_type, title, "
            "normalized_title) VALUES ('f', 'Films', 'movie', 'The Queen', 'thequeen')"
        )
        yield d


@pytest.mark.parametrize(
    "query, kind, found",
    [
        ("queen", "album", {("Jazz", "Queen"), ("Greatest Hits", "Queen")}),
        ("queen ", "album", {("Jazz", "Queen"), ("Greatest Hits", "Queen")}),
        ("Björk", "album", {("Post", "Bjork")}),
        ("acdc", "album", {("Back in Black", "AC/DC")}),
        ("greatest hits", "album", {("Greatest Hits", "Queen"), ("Greatest Hits", "ABBA")}),
        ("queen", "artist", {("Queen", None)}),
        ("queen", "movie", {("The Queen", None)}),
        ("jazz", None, {("Jazz", "Queen")}),
        ("!!!", None, {("!!!", None), ("Louden Up Now", "!!!")}),
        # Matched as typed: these have no letter or digit left once normalized
        ("★", None, {("★", "David Bowie")}),
        ("🎵", None, set()),
        ("%", None, set()),
    ],
)
def test_an_album_is_found_by_its_title_or_its_artist(db, query, kind, found):
    result = db.media.search(query=query, asset_type=kind)

    assert {(r["title"], r["parent_title"]) for r in result["items"]} == found
    assert result["total"] == len(found)


def test_the_media_using_a_poster_style_name_an_albums_artist(db):
    db.media.execute_query(
        "UPDATE media_cache SET matched=1, original_file='/p/CL2K/drive/' || title || '.jpg'"
    )

    page = db.stats.get_applied_media_by_style("CL2K", asset_type="album")

    assert ("Jazz", "Queen") in {(i["title"], i["parent_title"]) for i in page["items"]}
