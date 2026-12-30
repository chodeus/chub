"""Unmatched Assets counts music with an online source by the pictures Plex shows, through real runs."""

import pytest

from backend.modules.music_uploader import MusicUploader
from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util.config import InstanceDetail, PlexScope
from tests.conftest import StubLogger
from tests.test_music_uploader import (  # noqa: F401
    ARTIST_FILE,
    FANART,
    NEVERMIND,
    NIRVANA,
    MusicPlex,
    _key,
    lib,
)

NONE = "No picture in Plex"
LASTFM = "The picture in Plex is from Last.fm"
NO_FILE = "No album poster with this title or id"


@pytest.fixture
def report(lib):  # noqa: F811
    """What the page lists: {title: why}, and the (total, unmatched) of artists and albums."""

    def _report():
        with lib.db() as db:
            stats = UnmatchedAssets(logger=StubLogger()).get_stats(db)
        listed = [*stats["unmatched"]["artists"], *stats["unmatched"]["albums"]]
        counts = [stats["summary"][kind] for kind in ("artists", "albums")]
        return (
            {row["title"]: row["match_reason"] for row in listed},
            *((count["total"], count["unmatched"]) for count in counts),
        )

    return _report


def test_what_a_run_found_and_placed_is_what_counts(lib, report):  # noqa: F811
    lib.fanart(artist=b"fan artist")
    lib.options.artist_sources = ["audiodb"]
    no_run_yet = {"Nirvana": None, "Nevermind": None}
    assert report() == (no_run_yet, (1, 1), (1, 1))

    lib.run()
    assert report() == ({"Nirvana": LASTFM, "Nevermind": NONE}, (1, 1), (1, 1))

    lib.options.artist_sources = ["fanart"]
    lib.run()
    assert report() == ({"Nevermind": NONE}, (1, 0), (1, 1))


@pytest.mark.parametrize("replaces", ["missing", "all"])
def test_a_picture_plex_has_itself_counts(lib, report, replaces):  # noqa: F811
    lib.options.music_online_replaces = replaces
    lib.plex.add("11", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    lib.plex.add("21", "Nevermind", "Nirvana", year=1991, provider="embedded")
    lib.run()
    assert report() == ({}, (1, 0), (1, 0))
    assert lib.plex.count("GET", "/21/posters") == 0  # a look each: too many albums


@pytest.mark.parametrize("replaces", ["missing", "all"])
def test_an_artist_picture_is_looked_at_once(lib, report, replaces):  # noqa: F811
    lib.options.music_online_replaces = replaces
    lib.run()
    assert report()[0]["Nirvana"] == LASTFM
    looks = lib.plex.count("GET", "/11/posters")
    lib.run()
    assert (looks, lib.plex.count("GET", "/11/posters")) == (1, 0)


@pytest.mark.parametrize("own", [True, False])
def test_a_file_counts_where_files_are_used(lib, report, own):  # noqa: F811
    lib.file(ARTIST_FILE, b"my file")
    lib.options.artist_sources = ["fanart", "local"] if own else ["fanart"]
    lib.run()
    assert report()[0] == {"Nevermind": NONE, **({} if own else {"Nirvana": LASTFM})}


def test_a_file_the_user_picked_counts_without_files_among_the_sources(
    lib,  # noqa: F811
    report,
):
    lib.file(ARTIST_FILE, b"my file")
    lib.options.artist_sources = ["fanart"]
    lib.run()
    assert report()[0]["Nirvana"] == LASTFM
    with lib.db() as db:
        db.media.execute_query(
            "UPDATE media_cache SET user_confirmed=1 WHERE matched=1"
        )
    assert report()[1] == (1, 0)


def test_only_the_users_files_count_without_an_online_source(lib, report):  # noqa: F811
    lib.plex.add("11", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    lib.run()
    lib.options.album_sources = ["local"]
    with lib.db() as db:
        db.media.execute_query(
            "UPDATE media_cache SET match_reason='no file' WHERE asset_type='album'"
        )
    assert report() == ({"Nevermind": "no file"}, (1, 0), (1, 1))


def test_a_copy_without_a_picture_counts_until_its_server_is_left_out(
    lib,  # noqa: F811
    report,
):
    lib.plex.add("11", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    second = lib.servers["127.0.0.2"] = MusicPlex()
    second.add("7", "Nirvana", mbid=NIRVANA, provider=None)
    lib.cfg.instances.plex["plex2"] = InstanceDetail(
        url="http://127.0.0.2:32400", api="x"
    )
    lib.options.plex_scope.append(
        PlexScope(instance="plex2", library_names=["Music"], add_posters=True)
    )
    lib.run()
    assert report()[0]["Nirvana"] == NONE
    lib.options.plex_scope[1].add_posters = False
    assert "Nirvana" not in report()[0]


def _turn_off(server, how):
    if how == "in the settings":
        server.enabled = False
    else:
        server.enabled_libraries = []


OFF = ["in the settings", "library by library"]


@pytest.mark.parametrize("off", ["for uploads", *OFF])
def test_without_a_server_for_them_the_users_files_count(lib, report, off):  # noqa: F811
    lib.file(ARTIST_FILE, b"my file")
    lib.options.artist_sources = ["fanart"]
    lib.run()
    assert set(report()[0]) == {"Nirvana", "Nevermind"}
    if off == "for uploads":
        lib.options.plex_scope[0].add_posters = False
    else:
        _turn_off(lib.cfg.instances.plex["plex1"], off)
    assert list(report()[0]) == ["Nevermind"]


@pytest.mark.parametrize("off", OFF)
def test_a_server_that_was_turned_off_counts_no_more(lib, report, off):  # noqa: F811
    lib.plex.add("11", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    second = lib.servers["127.0.0.2"] = MusicPlex()
    second.add("7", "Nirvana", mbid=NIRVANA, provider=None)
    lib.cfg.instances.plex["plex2"] = InstanceDetail(
        url="http://127.0.0.2:32400", api="x"
    )
    lib.options.plex_scope.append(
        PlexScope(instance="plex2", library_names=["Music"], add_posters=True)
    )
    lib.run()
    assert report()[0]["Nirvana"] == NONE
    _turn_off(lib.cfg.instances.plex["plex2"], off)
    assert "Nirvana" not in report()[0]


@pytest.mark.parametrize(
    "sources,by_file",
    [
        (["fanart"], True),
        (["audiodb", "local"], True),
        (["fanart", "coverart"], False),  # one of them needs no key
    ],
)
def test_sources_without_their_key_leave_the_users_files_to_count(
    lib,  # noqa: F811
    report,
    sources,
    by_file,
):
    lib.options.album_sources = sources
    lib.run()
    assert report()[0]["Nevermind"] == NONE
    lib.cfg.fanart.client_key, lib.cfg.audiodb.client_key = "", " "
    lib.run()
    assert report()[0]["Nevermind"] == (NO_FILE if by_file else NONE)


@pytest.mark.parametrize("listed", [True, False])
def test_a_pass_writes_nothing_over_what_another_job_stored(lib, monkeypatch, listed):  # noqa: F811
    lib.fanart(artist=b"fan artist", album=b"fan album")
    if listed:
        lib.plex.add("21", "Nevermind", "Nirvana", year=1991)
    else:  # it is on record, but back in Plex only after this pass read the list
        lib.options.album_sources = ["coverart"]
        lib.run()
        assert lib.states()["21"][0] == "none"
        del lib.plex.items["21"]
        lib.options.album_sources = ["fanart"]
    read, others = MusicUploader._read_copies, []

    def read_before_the_other(self, client):
        copies = read(self, client)
        if not others:
            others.append("runs")
            lib.plex.add("21", "Nevermind", "Nirvana", year=1991, provider=None)
            lib.run()
        return copies

    monkeypatch.setattr(MusicUploader, "_read_copies", read_before_the_other)
    lib.run()
    assert lib.states()["21"] == ("placed", "fanart")


def test_what_plex_no_longer_lists_is_forgotten_but_for_chubs_own(lib, report):  # noqa: F811
    lib.fanart(artist=b"fan artist")
    lib.run()
    # Plex took both in again, under new numbers.
    lib.plex.items.clear()
    lib.plex.add("12", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    lib.plex.add("22", "Nevermind", "Nirvana", year=1991, provider="embedded")
    lib.options.artist_sources = ["audiodb"]
    lib.run()
    assert set(lib.states()) == {"11", "12", "22"}
    assert report() == ({}, (1, 0), (1, 0))


def test_what_no_run_has_seen_in_plex_counts_by_the_users_files(lib, report):  # noqa: F811
    lib.file(ARTIST_FILE, b"my file")
    lib.options.dry_run = True
    lib.run()
    assert report() == ({"Nevermind": NO_FILE}, (1, 0), (1, 1))


def test_a_cover_uploaded_again_after_it_was_taken_off_stays_on_record(lib, report):  # noqa: F811
    lib.fanart(album=b"fan album")
    lib.run()
    lib.plex.items["21"].shown = None
    lib.run()
    assert lib.states()["21"] == ("placed", "fanart")
    assert "Nevermind" not in report()[0]


@pytest.mark.parametrize(
    "back,replaced", [(_key(b"adb artist"), True), ("upload://posters/mine", False)]
)
def test_a_picture_gone_for_one_run_is_still_known_as_chubs(lib, back, replaced):  # noqa: F811
    lib.options.artist_sources, lib.options.album_sources = ["audiodb"], ["local"]
    lib.options.music_online_replaces = "missing" if replaced else "all"
    lib.audiodb(b"adb artist")
    lib.run()
    artist = lib.plex.items["11"]
    artist.shown, lib.options.artist_sources = None, ["fanart"]
    lib.pages[FANART + NIRVANA] = (500, b"", {})
    lib.run()
    assert lib.states()["11"][0] == "none"

    lib.plex.show(artist, back)
    lib.fanart(artist=b"fan artist")
    lib.run()
    assert artist.shown == (_key(b"fan artist") if replaced else back)


def test_a_cover_gone_for_one_run_is_still_known_as_chubs(lib):  # noqa: F811
    lib.fanart(album=b"fan album")
    lib.run()
    album = lib.plex.items["21"]
    album.shown, lib.options.album_sources = None, ["coverart"]
    lib.run()
    assert lib.states()["21"][0] == "none"

    lib.plex.show(album, _key(b"fan album"))
    lib.run()
    assert lib.states()["21"] == ("placed", "fanart")


def test_a_dry_run_records_nothing(lib):  # noqa: F811
    lib.run()
    before = lib.states()
    lib.options.dry_run = True
    lib.plex.items.clear()
    lib.plex.add("22", "Nevermind", "Nirvana", year=1991)
    lib.run()
    assert lib.states() == before


def test_a_row_without_an_id_is_found_by_its_name(lib, report):  # noqa: F811
    lib.plex.add("11", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    with lib.db() as db:
        db.media.execute_query(
            "UPDATE media_cache SET musicbrainz_id=NULL WHERE musicbrainz_id=?",
            (NEVERMIND,),
        )
    lib.run()
    assert report()[0] == {"Nevermind": NONE}
