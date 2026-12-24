"""Every kind of poster through a whole uploader run reaches its own Plex item."""

from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.util import upload_posters
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from tests.conftest import StubLogger
from tests.test_collection_identity import _matched as _matched_collection
from tests.test_collection_identity import _sync_collection
from tests.test_poster_plex_identity import (
    _Plex,
    _dune,
    _plex_row,
    _refresh,
    _run,
    _sync,
    _uploader,
)


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _item(plex_id, library, asset_type, title, guids=None, **kw):
    """A Plex item as a library refresh writes it to plex_media_cache."""
    return {
        "plex_id": plex_id,
        "instance_name": "plex1",
        "asset_type": asset_type,
        "library_name": library,
        "title": title,
        "normalized_title": normalize_titles(title),
        "season_number": None,
        "year": None,
        "guids": guids or {},
        "plex_guid": f"plex://{asset_type}/{plex_id}",
        "labels": [],
        **kw,
    }


def _album(plex_id, title, artist, guids=None, **kw):
    return _item(
        plex_id,
        "Music",
        "album",
        title,
        guids,
        parent_title=artist,
        parent_normalized_title=normalize_titles(artist),
        **kw,
    )


def _matched(db, tmp_path, asset_type, title, source, **fields):
    """An *arr row matched to its own staged poster; returns its media_cache id."""
    season = fields.get("season_number")
    poster = tmp_path / f"{asset_type} {title} {season}.jpg"
    poster.write_bytes(f"{asset_type} {title}".encode())
    item = {"title": title, "normalized_title": normalize_titles(title), **fields}
    item.update(alternate_titles=[], normalized_alternate_titles=[])
    db.media.upsert(item, asset_type, source, f"{source}_main")
    row_id = db.media.execute_query(
        "SELECT id FROM media_cache WHERE asset_type=? AND title=? "
        "AND season_number IS ?",
        (asset_type, title, season),
        fetch_one=True,
    )["id"]
    db.media.update(
        asset_type=asset_type,
        title=title,
        year=fields.get("year"),
        instance_name=f"{source}_main",
        id=row_id,
        matched_value=1,
        renamed_file=str(poster),
    )
    return row_id


def _music(db, tmp_path, artist_paths=(), album_paths=()):
    """REZZ and her album Hits, in Plex and matched; returns their row ids."""
    _refresh(
        db,
        "Music",
        _item("4", "Music", "artist", "REZZ", {"mbid": "a-1"}, file_paths=artist_paths),
        _album("5", "Hits", "REZZ", {"mbid": "b-1"}, file_paths=album_paths),
    )
    artist = _matched(db, tmp_path, "artist", "REZZ", "lidarr", musicbrainz_id="a-1")
    album = _matched(
        db,
        tmp_path,
        "album",
        "Hits",
        "lidarr",
        musicbrainz_id="b-1",
        parent_title="REZZ",
    )
    return artist, album


class _Recording(_Plex):
    """Records what each upload asks Plex for, and each art lock."""

    def __init__(self):
        super().__init__()
        self.sent, self.locks = [], []

    def upload_poster(self, *, library_name, plex_id=None, **kw):
        asked = (kw["is_collection"], kw["season_number"])
        self.sent.append((library_name, plex_id, *asked))
        return super().upload_poster(library_name=library_name, plex_id=plex_id, **kw)

    def lock_field(self, *, library_name, fields, plex_id=None, **kw):
        self.locks.append((library_name, plex_id, tuple(fields)))


def test_one_run_uploads_every_kind_to_its_own_item_in_kind_order(db, tmp_path):
    _refresh(db, "Movies", _item("1", "Movies", "movie", "Dune", {"tmdb": "438631"}))
    show = _item("2", "TV", "show", "Daredevil", {"tvdb": "281662"})
    _refresh(db, "TV", show, {**show, "plex_id": "3", "season_number": 1})
    artist, album = _music(db, tmp_path)
    _sync_collection(db, 6)
    season = _matched(
        db, tmp_path, "show", "Daredevil", "sonarr", tvdb_id=281662, season_number=1
    )
    series = _matched(db, tmp_path, "show", "Daredevil", "sonarr", tvdb_id=281662)
    movie = _matched(db, tmp_path, "movie", "Dune", "radarr", tmdb_id=438631)
    manifest = {
        "media_cache": [album, artist, season, series, movie],
        "collections_cache": [_matched_collection(db, tmp_path)],
    }
    plex = _Recording()

    result = _run(db, {"plex1": plex}, manifest)

    assert plex.sent == [
        ("Movies", "1", False, None),
        ("TV", "2", False, None),
        ("TV", "3", False, 1),
        ("Movies", "6", True, None),
        ("Music", "4", False, None),
        ("Music", "5", False, None),
    ]
    assert [
        (r["title"], r["season_number"]) for r in result["payload"]["uploaded"]
    ] == [
        ("Dune", None),
        ("Daredevil", None),
        ("Daredevil", 1),
        ("Dune Collection", None),
        ("REZZ", None),
        ("Hits", None),
    ]


def test_an_unmatched_row_in_the_manifest_gets_no_upload(db, tmp_path):
    _refresh(db, "Movies", _item("1", "Movies", "movie", "Dune", {"tmdb": "438631"}))
    movie = _matched(db, tmp_path, "movie", "Dune", "radarr", tmdb_id=438631)
    db.media.update(
        asset_type="movie",
        title="Dune",
        year=None,
        instance_name="radarr_main",
        id=movie,
        matched_value=0,
    )
    plex = _Plex()

    result = _run(db, {"plex1": plex}, {"media_cache": [movie]})

    counts = (result["payload"]["updated"], result["payload"]["failed"])
    assert (plex.calls, counts) == ([], (0, 0))


def test_an_album_goes_only_to_its_own_artists_album_of_that_name(db, tmp_path):
    _refresh(db, "Music", _album("4", "Hits", "REZZ"), _album("5", "Hits", "Deadmau5"))
    album = _matched(db, tmp_path, "album", "Hits", "lidarr", parent_title="Deadmau5")
    plex = _Plex()

    _run(db, {"plex1": plex}, {"media_cache": [album]})

    assert plex.calls == [("Music", "5")]


def test_an_artist_plex_names_differently_is_found_by_its_musicbrainz_id(db, tmp_path):
    _refresh(
        db,
        "Music",
        _item("4", "Music", "artist", "Isabelle Rezazadeh", {"mbid": "a-1"}),
    )
    artist = _matched(db, tmp_path, "artist", "REZZ", "lidarr", musicbrainz_id="a-1")
    plex = _Plex()

    _run(db, {"plex1": plex}, {"media_cache": [artist]})

    assert plex.calls == [("Music", "4")]


class _Item:
    """A plexapi item: logs each poster and label it takes, refuses those named."""

    title = "Dune"

    def __init__(self, rating_key, log, refuses=(), index=None):
        self.ratingKey, self.log, self.refuses, self.index = (
            rating_key,
            log,
            refuses,
            index,
        )

    def _take(self, what):
        if what in self.refuses:
            raise RuntimeError(f"Plex refused {what}")
        self.log.append((self.ratingKey, what))

    def uploadPoster(self, filepath):
        self._take("poster")

    def removeLabel(self, label):
        self._take(label)


class _Show(_Item):
    TYPE = "show"

    def seasons(self):
        return [self.season]


class _Labels:
    """PlexClient's own upload and label path over a fake plexapi server."""

    upload_poster = PlexClient.upload_poster
    remove_label = PlexClient.remove_label
    _upload_artwork = PlexClient._upload_artwork
    _locate_targets = PlexClient._locate_targets
    _locate_targets_uncached = PlexClient._locate_targets_uncached
    _fetch_by_rating_key = PlexClient._fetch_by_rating_key

    def __init__(self, *items):
        noop = lambda *a, **k: None  # noqa: E731
        self.logger = SimpleNamespace(info=noop, debug=noop, warning=noop, error=noop)
        self.items = {item.ratingKey: item for item in items}

        def fetch(key):
            if str(key) not in self.items:
                raise NotFound(f"no item {key}")
            return self.items[str(key)]

        section = SimpleNamespace(
            title="Movies", search=lambda **kw: list(self.items.values())
        )
        self.plex = SimpleNamespace(
            fetchItem=fetch, library=SimpleNamespace(section=lambda name: section)
        )

    def is_connected(self):
        return True


def _two_dune_copies(db):
    second = _plex_row(plex_id="8", guid="plex://movie/c", labels=["Overlay"])
    _refresh(db, "Movies", _plex_row(labels=["Overlay"]), second)


def test_only_the_copy_that_took_the_poster_loses_its_overlay_label(db, tmp_path):
    log, row_id = [], _dune(db, tmp_path)
    _two_dune_copies(db)
    # A title search would list copy 8, which refuses the poster, first.
    plex = _Labels(_Item("8", log, refuses={"poster"}), _Item("7", log))

    _sync(db, row_id, plex, [])

    assert log == [("7", "poster"), ("7", "Overlay")]


def test_a_re_added_item_loses_its_overlay_label_where_the_poster_went(db, tmp_path):
    log, row_id = [], _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row(labels=["Overlay"]))

    _sync(db, row_id, _Labels(_Item("9", log)), [])

    assert log == [("9", "poster"), ("9", "Overlay")]


def test_a_copy_whose_label_removal_fails_leaves_the_others_unlabelled(db, tmp_path):
    log, row_id = [], _dune(db, tmp_path)
    _refresh(db, "Movies", _plex_row(labels=["Overlay"]))
    plex = _Labels(_Item("9", log, refuses={"Overlay"}), _Item("11", log))

    _sync(db, row_id, plex, [])

    assert log == [("9", "poster"), ("11", "poster"), ("11", "Overlay")]


def test_a_season_found_through_its_show_takes_the_poster_and_label_off_that_season(
    db, tmp_path
):
    show = _item(
        "10", "TV", "show", "Daredevil", {"tvdb": "281662"}, labels=["Overlay"]
    )
    _refresh(db, "TV", show)
    season_id = _matched(
        db, tmp_path, "show", "Daredevil", "sonarr", tvdb_id=281662, season_number=2
    )
    log = []
    show = _Show("10", log)
    show.season = _Item("12", log, index=2)

    _run(db, {"plex1": _Labels(show)}, {"media_cache": [season_id]})

    assert log == [("12", "poster"), ("12", "Overlay")]


@pytest.mark.parametrize("dry_run, waits", [(False, [0.05]), (True, [])])
def test_only_a_real_upload_plex_took_waits_the_configured_delay(
    db, tmp_path, monkeypatch, dry_run, waits
):
    slept, row_id = [], _dune(db, tmp_path)
    _two_dune_copies(db)
    monkeypatch.setattr(upload_posters.time, "sleep", slept.append)
    up = _uploader(db, [])
    up.config = SimpleNamespace(upload_delay_ms=50)
    index = PlexMediaIndex(db.plex.get_by_instance("plex1"))

    up._sync_single_asset(db.media.get_by_id(row_id), _Plex(fail={"8"}), index, dry_run)

    assert slept == waits


@pytest.mark.parametrize(
    "lock, locks", [(True, [("Music", "4", ("thumb", "art"))]), (False, [])]
)
def test_only_an_artist_poster_locks_its_art_and_only_when_asked(
    db, tmp_path, lock, locks
):
    plex = _Recording()

    _run(
        db,
        {"plex1": plex},
        {"media_cache": list(_music(db, tmp_path))},
        music_lock_artist_art=lock,
    )

    assert (plex.calls, plex.locks) == ([("Music", "4"), ("Music", "5")], locks)


@pytest.mark.parametrize("sidecars", [True, False])
def test_music_sidecars_land_in_each_items_own_folder_only_when_asked(
    db, tmp_path, sidecars
):
    artist_dir = tmp_path / "music" / "REZZ"
    album_dir = artist_dir / "Hits"
    album_dir.mkdir(parents=True)
    rows = _music(db, tmp_path, [str(artist_dir)], [str(album_dir)])

    _run(
        db,
        {"plex1": _Plex()},
        {"media_cache": list(rows)},
        music_lma_sidecars=sidecars,
    )

    files = [p for p in artist_dir.rglob("*") if p.is_file()]
    written = sorted(str(p.relative_to(artist_dir)) for p in files)
    if not sidecars:
        assert written == []
        return
    assert written == ["Hits/cover.jpg", "artist-poster.jpg"]
    assert (artist_dir / "artist-poster.jpg").read_bytes() == b"artist REZZ"
    assert (album_dir / "cover.jpg").read_bytes() == b"album Hits"


def test_a_server_with_no_library_snapshot_uploads_nothing_and_says_why(db, tmp_path):
    _sync_collection(db, 6)
    plex = _Plex()

    result = _run(
        db, {"plex1": plex}, {"collections_cache": [_matched_collection(db, tmp_path)]}
    )

    [instance] = result["payload"]["instance_results"]
    assert (plex.calls, instance["error"]) == (
        [],
        "No media cache found for instance 'plex1'",
    )
