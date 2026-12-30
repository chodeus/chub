"""Picking an online picture for an artist or album by hand, through the poster API; Plex and the sources answer at requests' transport."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.posters import router
from backend.modules.music_uploader import MusicUploader
from backend.modules.poster_renamerr import PosterRenamerr
from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util.config import InstanceDetail, PlexScope
from tests.conftest import StubLogger
from tests.test_music_uploader import (  # noqa: F401
    AGENT,
    ARTIST_FILE,
    COVERART,
    FANART,
    NEVERMIND,
    NIRVANA,
    MusicPlex,
    _key,
    lib,
)

ON_PLEX = "fanart.tv picture uploaded to Plex"
SAVED = "Picture saved and locked, but not in Plex yet: "
AGAIN = "The next Poster Renamerr run tries again"


def _move_out(placed):
    return f"Move {placed} out of the asset folder, or Kometa can show it again"


class Picker:
    """The poster picker of Unmatched Assets."""

    def __init__(self, library, monkeypatch):
        self.lib = library
        place = "backend.api.posters.online_pictures.load_config"
        monkeypatch.setattr(place, lambda: library.cfg)
        self.app = FastAPI()
        self.app.state.logger = StubLogger()
        self.app.include_router(router)

    def row(self, title, lidarr="lidarr1"):
        with self.lib.db() as db:
            rows = db.media.get_by_instance(lidarr)
        return next(row for row in rows if row["title"] == title)

    def call(self, method, title, action, lidarr="lidarr1", **asked):
        with self.lib.db() as db:
            self.app.state.db = db
            url = f"/api/posters/match/{self.row(title, lidarr)['id']}/{action}"
            return TestClient(self.app).request(method, url, params=asked)

    def offered(self, title):
        answer = self.call("GET", title, "online")
        assert answer.status_code == 200, answer.text
        return answer.json()["data"]

    def pick(self, title, name, source="fanart", lidarr="lidarr1"):
        """Pick the picture ``name`` of ``source``; what CHUB answers."""
        url = self.lib.url(name)
        answer = self.call(
            "POST", title, "apply-online", lidarr, source=source, url=url
        )
        return answer.json()["message"]

    def tabs(self):
        """What each tab lists: {title: why}."""
        with self.lib.db() as db:
            stats = UnmatchedAssets(logger=StubLogger()).get_stats(db)
        missing = [*stats["unmatched"]["artists"], *stats["unmatched"]["albums"]]
        lists = {"missing": missing} | {
            tab: stats[tab] for tab in ("needs_review", "locked")
        }
        return {
            tab: {row["title"]: row["match_reason"] for row in rows}
            for tab, rows in lists.items()
        }


@pytest.fixture
def picker(lib, monkeypatch):  # noqa: F811
    lib.options.artist_sources = lib.options.album_sources = ["local"]
    lib.fanart(artist=b"fan artist", album=b"fan album")
    return Picker(lib, monkeypatch)


def test_each_source_is_asked_whatever_the_settings_use(lib, picker):  # noqa: F811
    front = {"front": True, "thumbnails": {"1200": "https://archive.org/1200.jpg"}}
    lib.serves(COVERART + NEVERMIND, {"images": [front]})
    lib.audiodb(b"adb artist")

    found = picker.offered("Nevermind")
    assert found == {
        "pictures": [
            {"source": "fanart", "name": "fanart.tv", "url": lib.url("album")},
            {
                "source": "coverart",
                "name": "Cover Art Archive",
                "url": "https://archive.org/1200.jpg",
            },
        ],
        "silent": [],
        "without_key": [],
    }
    names = [picture["name"] for picture in picker.offered("Nirvana")["pictures"]]
    assert names == ["fanart.tv", "TheAudioDB"]


def test_a_source_that_cannot_tell_is_named(lib, picker):  # noqa: F811
    lib.pages[FANART + NIRVANA] = (500, b"", {})
    lib.cfg.audiodb.client_key = ""
    found = picker.offered("Nirvana")
    assert (found["silent"], found["without_key"]) == (["fanart.tv"], ["TheAudioDB"])
    assert lib.online == [FANART + NIRVANA]  # once: somebody waits for it

    lib.pages[FANART + NIRVANA] = (401, b"", {})
    found = picker.offered("Nirvana")
    assert found["without_key"] == ["fanart.tv", "TheAudioDB"]


def test_a_source_whose_key_was_taken_out_offers_nothing(lib, picker):  # noqa: F811
    found = picker.offered("Nirvana")
    assert found["pictures"]
    lib.cfg.fanart.client_key = ""
    found = picker.offered("Nirvana")
    assert (found["pictures"], "fanart.tv" in found["without_key"]) == ([], True)
    said = picker.pick("Nirvana", "artist")
    assert (
        said == "Nothing was saved: fanart.tv needs a valid key in Settings → General"
    )
    assert not picker.tabs()["locked"]


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_a_pick_goes_over_the_users_file_and_stays(lib, picker, apply_method):  # noqa: F811
    lib.options.apply_method = apply_method
    lib.file(ARTIST_FILE, b"my file")
    lib.run()

    said = picker.pick("Nirvana", "artist")
    assert said == ON_PLEX
    for _ in range(2):
        assert lib.plex.shown()["11"] == _key(b"fan artist")
        tabs = picker.tabs()
        assert tabs["locked"] == {"Nirvana": "Picked from fanart.tv"}
        assert "Nirvana" not in {**tabs["missing"], **tabs["needs_review"]}
        lib.run()
        assert not list((lib.root / "assets").rglob("*.jpg"))


def test_a_run_uploads_a_pick_once(lib, picker):  # noqa: F811
    picker.pick("Nirvana", "artist")
    line = lib.run()
    assert line == "0 uploaded, 1 already in Plex"
    line = lib.run()
    assert line == "0 uploaded, 1 already in Plex"
    assert lib.plex.count("POST", "/posters") == 0


@pytest.mark.parametrize("sources", [["local"], ["audiodb", "local"]])
def test_an_unlocked_pick_makes_way_for_what_the_settings_say(lib, picker, sources):  # noqa: F811
    lib.options.artist_sources = sources
    lib.file(ARTIST_FILE, b"my file")
    lib.audiodb(b"adb artist")
    lib.run()
    picker.pick("Nirvana", "artist")

    picker.call("POST", "Nirvana", "unlock")
    assert "Nirvana" in picker.tabs()["needs_review"]
    lib.run()
    wanted = b"my file" if sources == ["local"] else b"adb artist"
    assert lib.plex.shown()["11"] == _key(wanted)


def test_a_run_counts_a_pick_without_a_file_as_matched(lib, picker):  # noqa: F811
    picker.pick("Nirvana", "artist")
    lib.run()
    lines = [str(m) for m in lib.logger.messages["info"]]
    assert any("1 matched" in line and "1 unmatched" in line for line in lines), lines


def test_an_unlocked_pick_without_a_file_has_no_match_to_review(lib, picker):  # noqa: F811
    picker.pick("Nevermind", "album")
    assert "Nevermind" not in picker.tabs()["missing"]
    picker.call("POST", "Nevermind", "unlock")
    tabs = picker.tabs()
    assert "Nevermind" in tabs["missing"] and not tabs["needs_review"]


@pytest.mark.parametrize("over", ["file", "approve", "ignore"])
def test_a_later_decision_ends_a_pick(lib, picker, over):  # noqa: F811
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    picker.pick("Nirvana", "artist")
    with lib.db() as db:
        [poster] = db.poster.execute_query(
            "SELECT id FROM poster_cache", fetch_all=True
        )

    if over == "file":
        picker.call("POST", "Nirvana", "apply", poster_id=poster["id"])
    elif over == "approve":
        picker.call("POST", "Nirvana", "approve")
    else:
        picker.call("POST", "Nirvana", "ignore", ignored=True)
        picker.call("POST", "Nirvana", "ignore", ignored=False)
    lib.run()

    assert lib.plex.shown()["11"] == _key(b"my file")


def test_a_pick_outlives_the_file_it_went_over(lib, picker):  # noqa: F811
    lib.options.artist_sources = ["audiodb", "local"]
    lib.audiodb(b"adb artist")
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    picker.pick("Nirvana", "artist")
    with lib.db() as db:
        picker.app.state.db = db
        [poster] = db.poster.execute_query(
            "SELECT id FROM poster_cache", fetch_all=True
        )
        url = f"/api/posters/{poster['id']}"
        deleted = TestClient(picker.app).delete(url).json()["data"]
        assert (deleted["media_unmatched"], db.media.count_unmatched()) == (0, 1)
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")
    assert picker.tabs()["locked"] == {"Nirvana": "Picked from fanart.tv"}

    picker.call("POST", "Nirvana", "unlock")
    with lib.db() as db:
        assert db.media.count_unmatched() == 2
    gone = f"Its poster {ARTIST_FILE} was deleted"
    assert picker.row("Nirvana")["match_reason"] == gone


def test_a_pick_whose_file_was_deleted_needs_no_review(lib, picker):  # noqa: F811
    """A run looks for posters of a similar name for what it left unmatched."""
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    picker.pick("Nirvana", "artist")
    with lib.db() as db:
        picker.app.state.db = db
        [poster] = db.poster.execute_query(
            "SELECT id FROM poster_cache", fetch_all=True
        )
        TestClient(picker.app).delete(f"/api/posters/{poster['id']}")
    (lib.drive / ARTIST_FILE).unlink(missing_ok=True)
    lib.file(f"Nirvanaa {{mbid-{'c' * 8}-1111-4111-8111-{'c' * 12}}}.jpg", b"similar")
    lib.run()
    tabs = picker.tabs()
    assert (list(tabs["locked"]), tabs["needs_review"]) == (["Nirvana"], {})


def test_a_pick_for_another_lidarrs_row_is_no_missing_file(lib, picker):  # noqa: F811
    lib.cfg.instances.lidarr["lidarr2"] = InstanceDetail(url="http://two.test", api="k")
    lib.options.instances = ["lidarr1", "lidarr2"]
    lib.add_row("Nirvana", NIRVANA, lidarr="lidarr2")
    picker.pick("Nirvana", "artist", lidarr="lidarr2")
    module = PosterRenamerr(logger=StubLogger())
    with module.apply_staging():
        module.run_poster_rename_adhoc([picker.row("Nirvana")])
    said = module.logger.messages["warning"]
    assert not [text for text in said if "is gone" in text]


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_a_pick_made_during_a_run_keeps_the_users_file_out(
    lib,  # noqa: F811
    picker,
    monkeypatch,
    apply_method,
):
    lib.options.apply_method = apply_method
    lib.file(ARTIST_FILE, b"my file")
    renames = PosterRenamerr.rename_files

    def pick_first(self, *args, **kwargs):
        said.append(picker.pick("Nirvana", "artist"))
        return renames(self, *args, **kwargs)

    said = []
    monkeypatch.setattr(PosterRenamerr, "rename_files", pick_first)
    lib.run()
    assert said == [ON_PLEX]
    assert lib.plex.shown()["11"] == _key(b"fan artist")
    assert not list((lib.root / "assets").rglob("*.jpg"))


@pytest.mark.parametrize("then", ["pick", "unlock"])
def test_a_choice_made_during_a_run_stands(lib, picker, monkeypatch, then):  # noqa: F811
    """Made on both servers before the run lists what the second one has."""
    lib.options.artist_sources = ["audiodb"]
    lib.options.music_online_replaces = "all"
    second = lib.servers["127.0.0.2"] = MusicPlex()
    second.add("7", "Nirvana", mbid=NIRVANA)
    plex2 = InstanceDetail(url="http://127.0.0.2:32400", api="x")
    lib.cfg.instances.plex["plex2"] = plex2
    lib.options.plex_scope.append(PlexScope(instance="plex2", add_posters=True))
    if then == "unlock":
        lib.audiodb(b"adb artist")
        picker.pick("Nirvana", "artist")
        second.show(second.items["7"], "upload://posters/chosen")
    else:
        lib.audiodb(b"adb artist")
    listing, visits = MusicUploader._read_copies, []

    def choose_first(self, client):
        if len(visits) < 2:  # the later ones are the pick's own
            visits.append(client)
            if len(visits) == 2:
                if then == "pick":
                    picker.pick("Nirvana", "artist")
                else:
                    picker.call("POST", "Nirvana", "unlock")
        return listing(self, client)

    monkeypatch.setattr(MusicUploader, "_read_copies", choose_first)
    lib.run()
    assert len(visits) == 2
    picked = _key(b"fan artist")
    assert second.shown()["7"] == (
        picked if then == "pick" else "upload://posters/chosen"
    )


def test_a_pick_goes_over_a_picture_chosen_in_plex_until_the_next_choice(lib, picker):  # noqa: F811
    lib.options.artist_sources = ["fanart"]
    lib.run()
    lib.plex.show(lib.plex.items["11"], "upload://posters/chosen")
    lib.run()

    said = picker.pick("Nirvana", "artist")
    assert said == ON_PLEX
    assert lib.plex.shown()["11"] == _key(b"fan artist")
    lib.plex.show(lib.plex.items["11"], "upload://posters/later")
    lib.run()
    assert lib.plex.shown()["11"] == "upload://posters/later"


@pytest.mark.parametrize("picked", ["artist", "other"])
def test_a_pick_goes_over_a_picture_chosen_over_an_earlier_pick(lib, picker, picked):  # noqa: F811
    pictures = [{"url": lib.url(name), "likes": "1"} for name in ("artist", "other")]
    data = {"artist": b"fan artist", "other": b"other"}
    lib.serves(FANART + NIRVANA, {"artistthumb": pictures}, **data)
    picker.pick("Nirvana", "artist")
    lib.plex.show(lib.plex.items["11"], "upload://posters/chosen")
    lib.run()
    said = picker.pick("Nirvana", picked)
    assert said == ON_PLEX
    assert lib.plex.shown()["11"] == _key(data[picked])


@pytest.mark.parametrize("off", ["dry run", "plex down"])
def test_an_unlocked_pick_that_never_got_to_plex_changes_nothing(lib, picker, off):  # noqa: F811
    lib.options.artist_sources = ["fanart"]
    lib.options.music_online_replaces = "all"
    lib.run()
    lib.plex.show(lib.plex.items["11"], "upload://posters/chosen")
    lib.run()

    lib.options.dry_run, lib.plex.up = off == "dry run", off != "plex down"
    picker.pick("Nirvana", "artist")
    picker.call("POST", "Nirvana", "unlock")
    lib.options.dry_run, lib.plex.up = False, True
    lib.run()
    assert lib.plex.shown()["11"] == "upload://posters/chosen"


def test_of_two_picks_the_later_one_counts(lib, picker, monkeypatch):  # noqa: F811
    names = {"first": "9", "second": "5"}
    pictures = [{"url": lib.url(n), "likes": likes} for n, likes in names.items()]
    lib.serves(FANART + NIRVANA, {"artistthumb": pictures}, first=b"1st", second=b"2nd")
    lib.cfg.instances.lidarr["lidarr2"] = InstanceDetail(url="http://two.test", api="k")
    lib.options.instances = ["lidarr1", "lidarr2"]
    lib.add_row("Nirvana", NIRVANA, lidarr="lidarr2")

    for lidarr, name, shown in (
        ("lidarr2", "first", b"1st"),
        ("lidarr1", "second", b"2nd"),
        ("lidarr2", "first", b"1st"),
    ):
        said = picker.pick("Nirvana", name, lidarr=lidarr)
        assert said == ON_PLEX
        with lib.db() as db:  # they are a second apart at least
            db.media.execute_query(
                "UPDATE media_cache SET matched_at=datetime(matched_at, '-1 day')"
            )
        lib.run()
        assert lib.plex.shown()["11"] == _key(shown)


def test_a_pick_for_an_artist_keeps_what_is_known_of_albums(lib, picker):  # noqa: F811
    lib.options.album_sources = ["audiodb"]
    lib.run()
    assert "21" in lib.states()
    picker.pick("Nirvana", "artist")
    assert lib.states() == {"11": ("placed", lib.url("artist")), "21": ("none", None)}


def test_a_pick_touches_no_other_item(lib, picker):  # noqa: F811
    lib.options.artist_sources = lib.options.album_sources = ["fanart"]
    picker.pick("Nirvana", "artist")
    assert lib.plex.shown() == {"11": _key(b"fan artist"), "21": None}


def _plex_off(lib):  # noqa: F811
    lib.plex.up = False


def _upload_fails(lib):  # noqa: F811
    lib.plex.broken["POST", "/library/metadata/21/posters"] = 500


def _picture_gone(lib):  # noqa: F811
    del lib.pages[lib.url("album")]


def _host_silent(lib):  # noqa: F811
    lib.pages[lib.url("album")] = (503, b"", {})


def _twin(lib):  # noqa: F811
    lib.plex.add("22", "Nevermind", "Nirvana", year=1991)
    lib.add_row("Nevermind", "a" * 36, "Nirvana", "1991-09-24")


def _not_in_plex(lib):  # noqa: F811
    del lib.plex.items["21"]


def _no_server(lib):  # noqa: F811
    lib.options.plex_scope[0].add_posters = False


def _library_left_out(lib):  # noqa: F811
    lib.cfg.instances.plex["plex1"].enabled_libraries = ["Films"]


@pytest.mark.parametrize(
    "fault,why",
    [
        (_plex_off, f"fanart.tv or Plex did not answer. {AGAIN}"),
        (_host_silent, f"fanart.tv or Plex did not answer. {AGAIN}"),
        (_upload_fails, f"the upload failed, see the log. {AGAIN}"),
        (_picture_gone, "fanart.tv no longer has it. Pick another one"),
        (_twin, "Plex has another item of the same name, so CHUB can't tell"),
        (_not_in_plex, "Plex does not list it in a library that CHUB may use"),
        (_library_left_out, "Plex does not list it in a library that CHUB may use"),
        (_no_server, "no Plex server is on for poster uploads"),
    ],
)
def test_why_a_pick_is_not_in_plex_is_said(lib, picker, fault, why):  # noqa: F811
    fault(lib)
    said = picker.pick("Nevermind", "album")
    assert said.startswith(SAVED + why)
    assert picker.tabs()["locked"] == {"Nevermind": "Picked from fanart.tv"}


def test_an_error_text_is_said_as_it_is(lib, picker, monkeypatch):  # noqa: F811
    def broken(*_args):
        raise RuntimeError("bad {answer}")

    monkeypatch.setattr(MusicUploader, "place", broken)
    said = picker.pick("Nevermind", "album")
    assert said == SAVED + "bad {answer}"


def test_a_pick_that_waits_for_its_upload_is_not_missing(lib, picker):  # noqa: F811
    lib.options.album_sources = ["audiodb"]
    lib.run()
    assert "Nevermind" in picker.tabs()["missing"]
    _upload_fails(lib)
    picker.pick("Nevermind", "album")
    assert "Nevermind" not in picker.tabs()["missing"]


@pytest.mark.parametrize("fault", [_plex_off, _host_silent, _upload_fails])
def test_the_next_run_uploads_it(lib, picker, fault):  # noqa: F811
    fault(lib)
    picker.pick("Nevermind", "album")
    lib.plex.up = True
    lib.plex.broken.clear()
    lib.fanart(artist=b"fan artist", album=b"fan album")
    line = lib.run()
    assert line == "1 uploaded, 0 already in Plex"
    assert lib.plex.shown() == {"11": AGENT, "21": _key(b"fan album")}


@pytest.mark.parametrize("key", ["taken out", "refused"])
def test_the_next_run_needs_no_key_for_a_picked_picture(lib, picker, key):  # noqa: F811
    _upload_fails(lib)
    picker.pick("Nevermind", "album")
    lib.plex.broken.clear()
    if key == "taken out":
        lib.cfg.fanart.client_key = ""
    else:  # the artist asks first
        lib.options.artist_sources = ["fanart"]
        lib.pages[FANART + NIRVANA] = (401, b"", {})
        with lib.db() as db:
            db.music_images.execute_query("DELETE FROM music_images_cache")
    lib.run()
    assert lib.plex.shown()["21"] == _key(b"fan album")


def test_a_run_without_the_key_says_a_picked_picture_waits(lib, picker):  # noqa: F811
    _host_silent(lib)
    picker.pick("Nevermind", "album")
    lib.cfg.fanart.client_key = ""
    lib.run()
    waits = "The picture of Nirvana - Nevermind waits for the next run: fanart.tv did not answer"
    assert waits in lib.logger.messages["warning"]


@pytest.mark.parametrize("plex_up", [True, False])
def test_the_only_copy_left_that_kometa_can_show_again_is_named(lib, picker, plex_up):  # noqa: F811
    lib.options.apply_method = "kometa"
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    [placed] = (lib.root / "assets").rglob("*.jpg")
    (lib.drive / ARTIST_FILE).unlink()
    lib.plex.up = plex_up
    said = picker.pick("Nirvana", "artist")
    assert said.endswith(f". {_move_out(placed)}")
    assert placed.read_bytes() == b"my file"


def test_a_dry_run_leaves_the_file_for_the_next_run_to_take_out(lib, picker):  # noqa: F811
    lib.options.apply_method = "kometa"
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    [placed] = (lib.root / "assets").rglob("*.jpg")
    lib.options.dry_run = True
    said = picker.pick("Nirvana", "artist")
    assert said.endswith("Dry Run is on in Poster Renamerr") and placed.exists()
    lib.options.dry_run = False
    lib.run()
    assert not placed.exists()


def test_a_dry_run_saves_the_pick_and_uploads_nothing(lib, picker):  # noqa: F811
    lib.options.dry_run = True
    said = picker.pick("Nevermind", "album")
    assert "Nothing was uploaded: Dry Run is on" in said
    assert lib.plex.shown()["21"] is None
    lib.options.dry_run = False
    lib.run()
    assert lib.plex.shown()["21"] == _key(b"fan album")


def test_a_pick_for_a_lidarr_poster_renamerr_leaves_out_says_what_to_select(
    lib,  # noqa: F811
    picker,
):
    lib.options.instances = []
    said = picker.pick("Nevermind", "album")
    assert "Select lidarr1 under Instances" in said
    assert lib.plex.shown()["21"] is None


@pytest.mark.parametrize(
    "answer,name,status,said",
    [
        (None, "other", 404, "fanart.tv has no such picture"),
        (
            (500, b"", {}),
            "artist",
            502,
            "fanart.tv did not answer, so nothing was saved",
        ),
    ],
)
def test_only_a_picture_the_source_lists_is_taken(
    lib,  # noqa: F811
    picker,
    answer,
    name,
    status,
    said,
):
    if answer:
        lib.pages[FANART + NIRVANA] = answer
    asked = {"source": "fanart", "url": lib.url(name)}
    refused = picker.call("POST", "Nirvana", "apply-online", **asked)
    assert refused.status_code == status and said in refused.json()["message"]
    assert not picker.tabs()["locked"]
    assert lib.online == [FANART + NIRVANA]  # once: somebody waits for it


@pytest.mark.parametrize("own", [{"asset_type": "movie"}, {"musicbrainz_id": None}])
def test_only_music_with_an_id_has_online_pictures(lib, picker, own):  # noqa: F811
    [(column, value)] = own.items()
    with lib.db() as db:
        db.media.execute_query(
            f"UPDATE media_cache SET {column}=? WHERE title='Nirvana'", (value,)
        )
    asked = {"source": "fanart", "url": lib.url("artist")}
    offered = picker.call("GET", "Nirvana", "online")
    assert offered.status_code == 404
    refused = picker.call("POST", "Nirvana", "apply-online", **asked)
    assert refused.status_code == 404 and not lib.online
