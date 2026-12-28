"""Art reaches the Plex item it was made for, found in the snapshot or by a live search."""

import json
from copy import copy
from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.util.config import InstanceDetail
from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from backend.util.upload_posters import HIDDEN, PosterUploader
from tests.conftest import StubLogger, plex_config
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

    def edit(self, **fields):
        self.uploads.append("lock")

    def uploadPoster(self, filepath):
        self.uploads.append("poster")

    def uploadLogo(self, filepath):
        self.uploads.append("logo")

    def posters(self):
        return []

    def seasons(self):
        if self.season_items is None:
            raise TimeoutError("Plex timed out")
        return self.season_items


class _Refusing(_Item):
    """An item Plex can't save art for."""

    def uploadPoster(self, filepath):
        raise OSError("disk full")

    uploadLogo = uploadPoster


class _Section:
    def __init__(self, title, type_, items):
        self.title, self.type, self.items = title, type_, items

    def search(self, title=None, libtype=None, **filters):
        """Plex's search: any title holding the words, of the section's own type."""
        year = filters.get("year", ())
        years = year if isinstance(year, (list, tuple)) else [year]
        if None in [*filters.values(), *years]:
            raise TypeError("plexapi: int() argument must not be 'NoneType'")
        if years and self.type == "artist":
            raise NotFound("Unknown filter field \"year\"")
        return [
            self._hit(i)
            for i in self.items
            if (title or "").lower() in i.title.lower()
            and i.TYPE == (libtype or self.type)
            and (not years or i.year in years)
            and filters.get("guid") in (None, i.guid)
        ]

    @staticmethod
    def _hit(item):
        """Plex leaves the folder out of a show or artist it finds; a film has its files."""
        hit = copy(item)
        if item.TYPE in ("show", "artist"):
            hit.locations = []
        return hit


class _Down(_Section):
    """A library whose searches fail, or its first ``failures``."""

    def __init__(self, title, type_, items, failures=99):
        super().__init__(title, type_, items)
        self.failures = failures

    def search(self, **filters):
        self.failures -= 1
        if self.failures >= 0:
            raise TimeoutError("Plex timed out")
        return super().search(**filters)


def _client(*sections):
    """The real PlexClient over a fake Plex server."""
    client = object.__new__(PlexClient)
    client.url, client.logger = "http://plex", StubLogger()
    items = {i.ratingKey: i for s in sections for i in s.items}
    by_title = {s.title.lower(): s for s in sections}

    client.fetched = []

    def fetch(key):
        client.fetched.append(key)
        if key not in items:
            raise NotFound("gone")
        return items[key]

    client.plex = SimpleNamespace(
        fetchItem=fetch,
        library=SimpleNamespace(
            section=lambda name: by_title[name.lower()],
            sections=lambda: list(sections),
        ),
    )
    return client


def _upload_poster(client, tmp_path, snapshot=(), opted=None, webhook=False, **row):
    """One poster through the uploader; returns the result and what it recorded."""
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"poster")
    uploader = object.__new__(PosterUploader)
    uploader._server = "plex1"
    uploader.force, uploader.verify_skips = not webhook, webhook
    uploader.full_config = plex_config(plex1=InstanceDetail(enabled_libraries=opted))
    uploader.config = SimpleNamespace(upload_delay_ms=0, music_lock_artist_art=True)
    uploader.logger, uploader._live_lib_types = StubLogger(), {}
    uploader.records = []
    uploader.db = SimpleNamespace(
        media=SimpleNamespace(update=lambda **kw: uploader.records.append(kw))
    )
    asset = {"instance_name": "arr", "renamed_file": str(poster), "year": None, **row}
    index = PlexMediaIndex(list(snapshot))
    result = uploader._sync_single_asset(asset, client, index, False)
    return result, uploader.records


def _apply_logo(
    client, _tmp_path, snapshot=(), libraries=("Lib", "Lib 4K"), opted=None, **row
):
    """One logo through Asset Renamerr's direct apply; returns its outcome and what is owed."""
    module = make_module(
        apply_method="plex",
        plex_scope=[
            SimpleNamespace(
                instance="plex1", library_names=list(libraries), add_posters=True
            )
        ],
    )
    module._plex_clients = {"plex1": client}
    module.full_config.instances.plex["plex1"] = InstanceDetail(enabled_libraries=opted)
    module._plex_index_cache = {"plex1": PlexMediaIndex(list(snapshot))}
    media = {"id": 1, "instance_name": "arr", "year": None, **row}
    return module._apply_direct(
        _empty_index_db(), media, "logo", "/x/l.png", None, False
    ), module._direct_targets(_empty_index_db(), media, False)


_SENT = {_upload_poster: "poster", _apply_logo: "logo"}
BOTH = pytest.mark.parametrize("send", _SENT)


@BOTH
def test_a_live_search_leaves_items_whose_title_only_holds_the_words(send, tmp_path):
    boo, seeka = _Item(1, "Boo Seeka", "artist"), _Item(2, "Seeka", "artist")
    client = _client(
        _Section("Lib", "artist", [boo, seeka]), _Section("Lib 4K", "artist", [])
    )

    send(client, tmp_path, asset_type="artist", title="Seeka")

    assert (boo.uploads, seeka.uploads[:1]) == ([], [_SENT[send]])
    assert boo.ratingKey not in client.fetched  # a short title finds hundreds of these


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
    only_album = [list(i.uploads) for i in (artist, album, other)]
    send(client, tmp_path, asset_type="artist", title="Weezer")

    assert only_album == [[], [_SENT[send]], []]
    assert artist.uploads[:1] == album.uploads == [_SENT[send]]
    assert other.uploads == []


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


@BOTH
@pytest.mark.parametrize(
    "kind, path, theirs, mine",
    [
        ("movie", "/lib/Dune (2021)/Dune.mkv", {"tmdb": "1"}, {"tmdb_id": 2}),
        ("show", "/lib/Dune (2021)", {"tvdb": "1"}, {"tvdb_id": 2}),
        ("artist", "/lib/Dune (2021)", {"mbid": "a"}, {"musicbrainz_id": "b"}),
    ],
)
def test_a_new_item_plex_matched_wrongly_is_known_by_its_folder(
    send, kind, path, theirs, mine, tmp_path
):
    item = _Item(1, "Dune", kind, year=2021, path=path, **theirs)
    client = _client(_Section("Lib", kind, [item]), _Section("Lib 4K", kind, []))
    row = {"asset_type": kind, "title": "Dune", "year": 2021, **mine}

    send(client, tmp_path, folder="Dune", **row)
    elsewhere = list(item.uploads)
    send(client, tmp_path, folder="Dune (2021)", **row)

    assert (elsewhere, item.uploads[:1]) == ([], [_SENT[send]])


@BOTH
@pytest.mark.parametrize("kind, source", [("movie", "tmdb"), ("show", "tvdb")])
def test_new_items_in_another_language_are_found_by_their_ids(send, kind, source, tmp_path):
    chihiro = _Item(1, "Chihiros Reise ins Zauberland", kind, year=2002, **{source: "129"})
    freunde = _Item(2, "Ziemlich beste Freunde", kind, year=2011, **{source: "77338"})
    other = _Item(3, "Shrek", kind, year=2001, **{source: "808"})
    client = _client(_Section("Lib", kind, [chihiro, freunde, other]), _Section("Lib 4K", kind, []))

    send(client, tmp_path, asset_type=kind, title="Spirited Away", year=2001, **{f"{source}_id": 129})
    send(client, tmp_path, asset_type=kind, title="The Intouchables", year=2011, **{f"{source}_id": 77338})

    assert [i.uploads for i in (chihiro, freunde, other)] == [[_SENT[send]], [_SENT[send]], []]


@pytest.mark.parametrize("kind", ["artist", "album"])
def test_music_plex_does_not_have_is_reported_as_not_found(kind, tmp_path):
    client = _client(_Section("Lib", "artist", []))

    result, _records = _upload_poster(
        client, tmp_path, asset_type=kind, title="Weezer", parent_title="Weezer", year=1994
    )

    assert result.reason == "No matching Plex entry found"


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

    assert result.reason == "Could not search Plex library Lib"


def test_a_library_plex_cannot_search_leaves_the_others_their_poster(tmp_path):
    film = _Item(7, "Dune", year=2021, tmdb="1")
    client = _client(_Down("Lib", "movie", []), _Section("Lib 4K", "movie", [film]))

    result, records = _upload_poster(
        client, tmp_path, asset_type="movie", title="Dune", year=2021, tmdb_id=1
    )

    assert (result.action, film.uploads) == ("updated", ["poster"])
    recorded = [list(json.loads(r["uploaded_items"])) for r in records]
    assert recorded == [["plex1/Lib 4K"]]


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


def test_a_logo_whose_search_failed_leaves_the_namesake_plex_then_finds(tmp_path):
    namesake = _Item(1, "The Guilty", year=2021, tmdb="1")
    client = _client(_Down("Lib", "movie", [namesake], failures=1))
    row = {"asset_type": "movie", "title": "The Guilty", "year": 2022, "tmdb_id": 2}

    (applied, detail, _libraries), _ = _apply_logo(
        client, tmp_path, libraries=["Lib"], **row
    )

    assert (applied, namesake.uploads) == (False, [])
    assert detail == "could not search plex1/Lib"


_KNOWN = {**_entry("Dune", tmdb="1"), "plex_id": 7}
_DUNE = {"asset_type": "movie", "title": "Dune", "year": 2021, "tmdb_id": 1}


@pytest.mark.parametrize(
    "client, reason",
    [
        (None, "could not connect to Plex for plex1/Lib"),
        (
            _client(_Section("Lib", "movie", [_Refusing(7, "Dune", year=2021)])),
            "the upload failed for plex1/Lib",
        ),
        (_client(_Section("Lib", "movie", [])), "not found in plex1/Lib"),
    ],
    ids=["down", "refused", "removed"],
)
def test_a_logo_that_did_not_land_says_why(client, reason, tmp_path):
    (applied, detail, _libraries), _ = _apply_logo(
        client, tmp_path, snapshot=[_KNOWN], libraries=["Lib"], **_DUNE
    )

    assert (applied, detail) == (False, reason)


@pytest.mark.parametrize(
    "items, action, reason",
    [
        ([_Refusing(7, "Dune", year=2021)], "failed", "Upload to Plex failed"),
        ([], "absent", "No matching Plex entry found"),
    ],
    ids=["refused", "removed"],
)
def test_a_poster_that_did_not_land_says_why(items, action, reason, tmp_path):
    client = _client(_Section("Lib", "movie", items))

    result, _records = _upload_poster(client, tmp_path, snapshot=[_KNOWN], **_DUNE)

    assert (result.action, result.reason) == (action, reason)


def test_a_season_plex_refused_is_not_reported_as_missing(tmp_path):
    show, season = _Item(7, "Dune", "show", year=2021), _Refusing(8, "Season 1", "season")
    season.index, show.season_items = 1, [season]
    known = {**_entry("Dune", "show"), "plex_id": 7}

    result, _records = _upload_poster(
        _client(_Section("Lib", "show", [show])), tmp_path, snapshot=[known],
        asset_type="show", title="Dune", year=2021, season_number=1,
    )

    assert result.reason == "Upload to Plex failed"


@BOTH
@pytest.mark.parametrize("in_snapshot", [True, False])
def test_a_season_plex_cannot_list_is_not_reported_as_missing(send, in_snapshot, tmp_path):
    show = _Item(7, "Dune", "show", year=2021, tvdb="1")
    show.season_items = None
    known = {**_entry("Dune", "show", tvdb="1"), "plex_id": 7 if in_snapshot else None}
    row = {"asset_type": "show", "title": "Dune", "year": 2021, "tvdb_id": 1}

    outcome, _ = send(
        _client(_Section("Lib", "show", [show])), tmp_path, snapshot=[known], season_number=1, **row
    )

    why = outcome.reason if send is _upload_poster else outcome[1]
    assert why in ("Upload to Plex failed", "the upload failed for plex1/Lib")


def test_a_poster_says_when_plex_cannot_list_its_libraries(tmp_path):
    client = _client()
    client.plex.library.sections = _Down("Lib", "movie", []).search

    result, _records = _upload_poster(client, tmp_path, **_DUNE)

    assert result.reason == "Could not read the list of Plex libraries"


@BOTH
def test_a_live_search_skips_a_library_hidden_in_the_instance(send, tmp_path):
    shown, hidden = (_Item(key, "Dune", year=2021, tmdb="1") for key in (7, 8))
    client = _client(_Section("Lib", "movie", [shown]), _Section("Lib 4K", "movie", [hidden]))

    send(client, tmp_path, opted=["lib"], **_DUNE)

    assert (shown.uploads, hidden.uploads) == ([_SENT[send]], [])


@pytest.mark.parametrize(
    "shown_library, action, reason",
    [(_Section, "hidden", HIDDEN), (_Down, "failed", "Could not search Plex library Lib")],
)
def test_a_film_only_in_a_hidden_library_does_not_fail_the_run(
    shown_library, action, reason, tmp_path
):
    film = _Item(8, "Dune", year=2021, tmdb="1")
    client = _client(shown_library("Lib", "movie", []), _Section("Lib 4K", "movie", [film]))

    result, records = _upload_poster(client, tmp_path, opted=["Lib"], **_DUNE)

    assert (result.success, result.action) == (action == "hidden", action)
    assert (result.reason, film.uploads, records) == (reason, [], [])


def test_a_hidden_library_plex_cannot_search_is_not_named(tmp_path):
    client = _client(_Section("Lib", "movie", []), _Down("Lib 4K", "movie", []))

    result, _records = _upload_poster(client, tmp_path, opted=["Lib"], **_DUNE)

    assert result.reason == "No matching Plex entry found"


def test_a_logo_reaches_a_library_the_settings_name_in_another_case(tmp_path):
    film = _Item(7, "Dune", year=2021, tmdb="1")
    client = _client(_Section("Lib", "movie", [film]))
    row = {"asset_type": "movie", "title": "Dune", "year": 2021, "tmdb_id": 1}

    (applied, _detail, _libraries), _ = _apply_logo(
        client, tmp_path, libraries=["lib"], **row
    )

    assert (applied, film.uploads) == (True, ["logo"])


def test_a_logo_with_no_library_ticked_is_searched_for_in_every_one(tmp_path):
    film = _Item(7, "Dune", year=2021, tmdb="1")
    client = _client(_Section("Music", "artist", []), _Section("Lib", "movie", [film]))

    (applied, detail, _libraries), _ = _apply_logo(client, tmp_path, libraries=[], **_DUNE)

    assert (applied, detail, film.uploads) == (True, "plex1/Lib", ["logo"])


@pytest.mark.parametrize("why", ["could not connect to Plex for", "could not search"])
def test_a_logo_with_no_library_ticked_says_when_plex_does_not_answer(why, tmp_path):
    client = _client() if why == "could not search" else None
    if client:
        client.plex.library.sections = _Down("Lib", "movie", []).search

    (applied, detail, _libraries), _ = _apply_logo(client, tmp_path, libraries=[], **_DUNE)

    assert (applied, detail) == (False, f"{why} plex1/all libraries")


def test_a_logo_skips_a_library_the_settings_leave_out(tmp_path):
    film = _Item(7, "Dune", year=2021, tmdb="1")
    client = _client(_Section("Lib", "movie", [film]))
    row = {"asset_type": "movie", "title": "Dune", "year": 2021, "tmdb_id": 1}
    known = {**_entry("Dune", tmdb="1"), "plex_id": 7}

    (applied, _detail, _libraries), owed = _apply_logo(
        client, tmp_path, snapshot=[known], libraries=["Lib 4K"], **row
    )

    assert (applied, owed, film.uploads) == (False, {}, [])


def test_a_collection_made_again_since_the_snapshot_is_found_by_its_title(tmp_path):
    again = _Item(2, "Alien", "collection")
    client = _client(_Section("Lib", "movie", [again]))
    row = {"asset_type": "collection", "title": "Alien", "library_name": "Lib"}

    client.upload_poster("Lib", "Alien", "/x/p.jpg", is_collection=True, plex_id=1, row=row)

    assert again.uploads == ["poster"]


@BOTH
@pytest.mark.parametrize(
    "kind, ids, sent", [("artist", {}, 1), ("album", {}, 1), ("movie", {"tmdb_id": 2}, 0)]
)
def test_an_item_added_to_plex_again_since_the_snapshot_is_found_again(
    send, kind, ids, sent, tmp_path
):
    """Its ratingKey is gone; a namesake must not get the art instead."""
    guids = {"tmdb": "1"} if kind == "movie" else {}
    again = _Item(2, "Weezer", kind, artist="Weezer" if kind == "album" else None, **guids)
    artist = _Item(3, "Weezer", "artist")
    library = "movie" if kind == "movie" else "artist"
    items = [again] if kind == "artist" else [again, artist]
    client = _client(_Section("Lib", library, items), _Section("Lib 4K", library, []))
    gone = {**_entry("Weezer", kind, year=None, artist=again.parentTitle), "plex_id": 1}

    send(
        client, tmp_path, snapshot=[gone], asset_type=kind, title="Weezer",
        parent_title=again.parentTitle, **ids,
    )

    locked = ["lock"] if (kind, send) == ("artist", _upload_poster) else []
    assert again.uploads == [_SENT[send]] * sent + locked
    assert artist.uploads == []


@BOTH
@pytest.mark.parametrize(
    "before, now",
    [("AVPR", "AVPR"), ("千と千尋の神隠し", "Aliens vs Predator")],
    ids=["another-title", "retitled"],
)
def test_an_item_added_again_is_found_by_either_title(send, before, now, tmp_path):
    again = _Item(2, now, year=2007, tmdb="440")
    client = _client(_Section("Lib", "movie", [again]), _Section("Lib 4K", "movie", []))
    gone = {**_entry(before, year="2007", tmdb="440"), "plex_id": 1}

    send(
        client, tmp_path, snapshot=[gone], asset_type="movie",
        title="Aliens vs Predator", year=2007, tmdb_id=440,
    )

    assert again.uploads == [_SENT[send]]


@pytest.mark.parametrize("added_again", [False, True])
def test_a_webhook_leaves_the_namesake_of_a_film_that_was_removed(added_again, tmp_path):
    film, again = (_Item(key, "Pinocchio", year=2022, tmdb="2") for key in (1, 2))
    namesake = _Item(5, "Pinocchio", year=2022, tmdb="1")
    known = {**_entry("Pinocchio", year="2022", tmdb="2"), "plex_id": 1}
    row = {"asset_type": "movie", "title": "Pinocchio", "year": 2022, "tmdb_id": 2}
    before = _client(_Section("Lib", "movie", [film]))
    _, (record,) = _upload_poster(before, tmp_path, snapshot=[known], **row)

    now = _client(_Section("Lib", "movie", [namesake] + [again] * added_again))
    on_record = {k: record[k] for k in ("file_hash", "file_mtime", "uploaded_items")}
    result, _records = _upload_poster(
        now, tmp_path, snapshot=[known], webhook=True, **row, **on_record
    )

    assert result.action == ("updated" if added_again else "skipped")
    assert (namesake.uploads, again.uploads) == ([], ["poster"] * added_again)


def test_a_card_left_on_a_film_without_a_year_can_be_reset():
    """Card cleanup looks in each library by title when the snapshot lacks the film."""
    client = _client(_Section("Lib", "movie", [_Item(7, "Dune", year=2021)]))

    outcome = client.reset_upload("Lib", "Dune", lambda *_a: True, year=None)

    assert outcome == ["none"]


@pytest.mark.parametrize("libtype, uploads", [("movie", 1), ("artist", 0)])
def test_a_ratingkey_plex_no_longer_has_goes_to_the_exact_title(libtype, uploads):
    """In a music library it may be an album's, and a title search finds its artist."""
    again, longer = _Item(2, "Dune", libtype), _Item(3, "Dune Messiah", libtype)
    client = _client(_Section("Lib", libtype, [longer, again]))

    client.upload_poster("Lib", "Dune", "/x/p.jpg", plex_id=1)

    assert (len(again.uploads), len(longer.uploads)) == (uploads, 0)
