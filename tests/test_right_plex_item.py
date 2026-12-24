"""Art reaches the Plex item it was made for, not another of the same title."""

from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from tests.conftest import StubLogger


def _entry(title, asset_type="movie", year="2021", paths=(), artist=None, **guids):
    """A plex_media_cache row."""
    return {
        "plex_id": title, "asset_type": asset_type, "library_name": "Lib",
        "title": title, "normalized_title": normalize_titles(title),
        "parent_title": artist, "season_number": None,
        "parent_normalized_title": normalize_titles(artist) if artist else None,
        "year": year, "guids": guids, "file_paths": list(paths),
    }


@pytest.mark.parametrize(
    "asset_type, entry_id, row_id",
    [
        ("movie", {"tmdb": "1"}, {"tmdb_id": 2}),
        ("show", {"tvdb": "1"}, {"tvdb_id": 2}),
        ("artist", {"mbid": "A-1"}, {"musicbrainz_id": "a-2"}),
    ],
)
@pytest.mark.parametrize("folder, found", [("Dune (2022)", 0), ("Dune", 1)])
def test_a_title_hit_with_another_id_counts_only_in_its_own_folder(
    asset_type, entry_id, row_id, folder, found
):
    paths = ["/lib/Dune/a.mkv"] if asset_type == "movie" else ["/lib/Dune"]
    index = PlexMediaIndex([_entry("Dune", asset_type, paths=paths, **entry_id)])
    # The *arr's mount need not be Plex's.
    row = {"title": "Dune", "year": 2022, "folder": folder, "root_folder": "/tv"}
    row.update(row_id)

    entries, _key = index.resolve(row, media_type=asset_type)

    assert len(entries) == found


def test_an_album_is_found_by_title_though_its_ids_never_agree():
    """Plex has the release's MusicBrainz id, Lidarr the release group's."""
    index = PlexMediaIndex([_entry("Hits", "album", artist="REZZ", mbid="release")])
    row = {"title": "Hits", "parent_title": "REZZ", "musicbrainz_id": "group"}

    entries, _key = index.resolve(row, media_type="album")

    assert [e["title"] for e in entries] == ["Hits"]


@pytest.mark.parametrize(
    "in_plex, in_lidarr", [("スピッツ", "supitsutsu"), ("Алёна Швец", "Aliona Shvets")]
)
def test_a_name_in_another_script_finds_its_artist_and_album(in_plex, in_lidarr):
    index = PlexMediaIndex(
        [
            _entry(in_plex, "artist"),
            _entry(in_plex, "album", artist=in_plex),
        ]
    )
    row = {"title": in_lidarr, "parent_title": in_lidarr}

    found = [index.resolve(row, media_type=kind)[0] for kind in ("artist", "album")]

    assert [[e["title"] for e in entries] for entries in found] == [[in_plex]] * 2


class _Item:
    """A plexapi item that records what is uploaded to it."""

    def __init__(
        self, key, title, libtype="movie", year=None, artist=None, path=None, **guids
    ):
        self.ratingKey, self.title, self.TYPE = key, title, libtype
        self.year, self.parentTitle, self.guid = year, artist, f"plex://{libtype}/{key}"
        self.locations = [path] if path else []
        self.guids = [SimpleNamespace(id=f"{k}://{v}") for k, v in guids.items()]
        self.uploads = []

    def uploadPoster(self, filepath):
        self.uploads.append("poster")


class _Section:
    def __init__(self, title, type_, items):
        self.title, self.type, self.items = title, type_, items

    def search(self, title=None, libtype=None, year=None):
        """Plex's search: any title holding the words, of the section's own type."""
        return [
            i
            for i in self.items
            if title.lower() in i.title.lower()
            and i.TYPE == (libtype or self.type)
            and year in (None, i.year)
        ]


def _client(*sections):
    """The real PlexClient over a fake Plex server."""
    client = object.__new__(PlexClient)
    client.url, client.logger = "http://plex", StubLogger()
    items = {i.ratingKey: i for s in sections for i in s.items}
    by_title = {s.title: s for s in sections}

    def fetch(key):
        if key not in items:
            raise NotFound("gone")
        return items[key]

    client.plex = SimpleNamespace(
        fetchItem=fetch,
        library=SimpleNamespace(
            section=by_title.__getitem__, sections=lambda: list(sections)
        ),
    )
    return client


def test_a_ratingkey_plex_no_longer_has_goes_to_the_exact_title():
    again, longer = _Item(2, "Dune"), _Item(3, "Dune Messiah")
    client = _client(_Section("Lib", "movie", [longer, again]))

    client.upload_poster("Lib", "Dune", "/x/p.jpg", plex_id=1)

    assert (len(again.uploads), len(longer.uploads)) == (1, 0)
