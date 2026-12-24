"""Art reaches the Plex item it was made for, found in the snapshot or by a live search."""

from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from backend.util.upload_posters import PosterUploader
from tests.conftest import StubLogger
from tests.test_asset_renamerr import _empty_index_db, make_module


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

    def uploadLogo(self, filepath):
        self.uploads.append("logo")

    def seasons(self):
        return self.season_items


class _Section:
    def __init__(self, title, type_, items):
        self.title, self.type, self.items = title, type_, items

    def search(self, title=None, libtype=None, year=None):
        """Plex's search: any title holding the words, of the section's own type."""
        if isinstance(self, _Down):
            raise TimeoutError("Plex timed out")
        return [
            i
            for i in self.items
            if title.lower() in i.title.lower()
            and i.TYPE == (libtype or self.type)
            and year in (None, i.year)
        ]


class _Down(_Section):
    """A library whose searches fail."""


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


def _upload_poster(client, tmp_path, **row):
    """One poster through the uploader with no snapshot row; returns the result."""
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"poster")
    uploader = object.__new__(PosterUploader)
    uploader.force, uploader._server, uploader._holders = True, "plex1", {}
    uploader.config = SimpleNamespace(upload_delay_ms=0)
    uploader.logger, uploader._live_lib_types = StubLogger(), {}
    uploader.records = []
    uploader.db = SimpleNamespace(
        media=SimpleNamespace(update=lambda **kw: uploader.records.append(kw))
    )
    asset = {"instance_name": "arr", "renamed_file": str(poster), "year": None, **row}
    result = uploader._sync_single_asset(asset, client, PlexMediaIndex([]), False)
    return result, uploader.records


def _apply_logo(client, _tmp_path, **row):
    """One logo through Asset Renamerr's direct apply, with no snapshot."""
    module = make_module(
        apply_method="plex",
        plex_scope=[
            SimpleNamespace(
                instance="plex1", library_names=["Lib", "Lib 4K"], add_posters=True
            )
        ],
    )
    module._plex_clients = {"plex1": client}
    media = {"id": 1, "instance_name": "arr", "year": None, **row}
    return module._apply_direct(
        _empty_index_db(), media, "logo", "/x/l.png", None, False
    ), module._direct_targets(_empty_index_db(), media, False)


BOTH = pytest.mark.parametrize("send", [_upload_poster, _apply_logo])


@BOTH
def test_a_live_search_leaves_items_whose_title_only_holds_the_words(send, tmp_path):
    boo, seeka = _Item(1, "Boo Seeka", "artist"), _Item(2, "Seeka", "artist")
    client = _client(
        _Section("Lib", "artist", [boo, seeka]), _Section("Lib 4K", "artist", [])
    )

    send(client, tmp_path, asset_type="artist", title="Seeka")

    assert (len(boo.uploads), len(seeka.uploads)) == (0, 1)


@BOTH
def test_a_live_album_goes_to_the_album_not_to_the_artist_of_its_name(send, tmp_path):
    artist = _Item(1, "Weezer", "artist")
    album = _Item(2, "Weezer", "album", artist="Weezer")
    other = _Item(3, "Weezer", "album", artist="Weezer Tribute")
    client = _client(
        _Section("Lib", "artist", [artist, album, other]),
        _Section("Lib 4K", "artist", []),
    )

    send(client, tmp_path, asset_type="album", title="Weezer", parent_title="Weezer")
    only_album = [len(i.uploads) for i in (artist, album, other)]
    send(client, tmp_path, asset_type="artist", title="Weezer")

    assert only_album == [0, 1, 0]
    assert [len(i.uploads) for i in (artist, album, other)] == [1, 1, 0]


@BOTH
def test_a_new_film_leaves_its_namesake_of_the_year_before(send, tmp_path):
    """The remake is not in Plex yet: only its ids tell the two apart."""
    old = _Item(1, "The Guilty", year=2021, tmdb="1")
    client = _client(_Section("Lib", "movie", [old]), _Section("Lib 4K", "movie", []))
    row = {"asset_type": "movie", "title": "The Guilty", "year": 2022, "tmdb_id": 2}

    send(client, tmp_path, **row)
    missed = list(old.uploads)
    new = _Item(2, "The Guilty", year=2022, tmdb="2")
    client = _client(
        _Section("Lib", "movie", [old, new]), _Section("Lib 4K", "movie", [])
    )
    send(client, tmp_path, **row)

    assert (missed, old.uploads, len(new.uploads)) == ([], [], 1)


def test_a_new_film_plex_matched_wrongly_is_known_by_its_folder(tmp_path):
    film = _Item(1, "Dune", year=2021, path="/films/Dune (2021)/Dune.mkv", tmdb="1")
    client = _client(_Section("Lib", "movie", [film]))

    result, _records = _upload_poster(
        client, tmp_path, asset_type="movie", title="Dune", year=2021, tmdb_id=2,
        folder="Dune (2021)",
    )

    assert result.action == "updated"


def test_a_live_upload_records_only_the_libraries_that_hold_the_item(tmp_path):
    film = _Item(7, "Dune", year=2021, tmdb="1")
    client = _client(_Section("Lib", "movie", [film]), _Section("Lib 4K", "movie", []))

    result, records = _upload_poster(
        client, tmp_path, asset_type="movie", title="Dune", year=2021, tmdb_id=1
    )

    assert (result.action, result.match_type) == ("updated", "LIVE")
    assert [r["uploaded_items"] for r in records] == ['{"plex1/Lib": "7:plex://movie/7"}']


def test_a_live_season_reaches_the_season_of_its_show(tmp_path):
    show = _Item(1, "Severance", "show", tvdb="5")
    show.season_items = [_Item(11, "Season 1", "season"), _Item(12, "Season 2", "season")]
    for number, season in enumerate(show.season_items, start=1):
        season.index = number
    client = _client(_Section("Lib", "show", [show]))

    result, records = _upload_poster(
        client, tmp_path, asset_type="show", title="Severance", tvdb_id=5,
        season_number=2,
    )

    assert result.action == "updated"
    # Which season took it is unknown until a refresh: this is not the show's own poster.
    assert records[0]["uploaded_items"] == '{"plex1/Lib": ""}'
    assert [len(i.uploads) for i in (show, *show.season_items)] == [0, 0, 1]


def test_an_item_plex_does_not_have_is_reported_as_not_found(tmp_path):
    client = _client(_Section("Lib", "movie", []))

    result, _records = _upload_poster(
        client, tmp_path, asset_type="movie", title="Ghost Movie", year=2099
    )

    assert result.reason == "No matching Plex entry found"


def test_a_failed_live_search_is_not_reported_as_not_found(tmp_path):
    client = _client(_Down("Lib", "movie", []))

    result, _records = _upload_poster(
        client, tmp_path, asset_type="movie", title="Dune", year=2021
    )

    assert (result.action, "timed out" in result.reason) == ("failed", True)


@pytest.mark.parametrize(
    "unread", [[_Down("Lib", "movie", [])], []], ids=["search-fails", "cannot-open"]
)
def test_a_library_plex_cannot_read_stays_owed_the_logo(unread, tmp_path):
    film = _Item(7, "Dune", year=2021, tmdb="1")
    client = _client(*unread, _Section("Lib 4K", "movie", [film]))
    row = {"asset_type": "movie", "title": "Dune", "year": 2021, "tmdb_id": 1}

    (applied, _detail, libraries), owed = _apply_logo(client, tmp_path, **row)

    assert (applied, libraries, film.uploads) == (True, ["plex1/Lib 4K"], ["logo"])
    assert sorted(owed) == ["plex1/Lib", "plex1/Lib 4K"]


@pytest.mark.parametrize("libtype, uploads", [("movie", 1), ("artist", 0)])
def test_a_ratingkey_plex_no_longer_has_goes_to_the_exact_title(libtype, uploads):
    """In a music library it may be an album's, and a title search finds its artist."""
    again, longer = _Item(2, "Dune", libtype), _Item(3, "Dune Messiah", libtype)
    client = _client(_Section("Lib", libtype, [longer, again]))

    client.upload_poster("Lib", "Dune", "/x/p.jpg", plex_id=1)

    assert (len(again.uploads), len(longer.uploads)) == (uploads, 0)
