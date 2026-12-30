"""Episode title cards uploaded to Plex, through real runs and plexapi; Plex and Sonarr answer over a faked HTTP."""

import os
from hashlib import sha1
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import quoteattr

import pytest
import requests

from backend.modules.poster_renamerr import PosterRenamerr
from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util.config import InstanceDetail, PlexScope
from backend.util.poster_jobs import _has_images
from tests.conftest import StubLogger, discord_text, rename_instance
from tests.test_card_placer import (  # noqa: F401
    BOTH,
    FOLDER,
    SERIES,
    SHOW,
    rig,
)

AGENCY, ANDOR = "101", "102"
IDS = {"The Agency": "tvdb://430769", "Andor": "tvdb://393189"}


def _tag(name, inner="", **attrs):
    given = " ".join(f"{k}={quoteattr(str(v))}" for k, v in attrs.items())
    return f"<{name} {given}>{inner}</{name}>"


class Plex:
    """One Plex server with a TV library: shows, their episodes and each one's pictures."""

    def __init__(self, show=AGENCY, first=201):
        self.up = True
        self.items = {}  # ratingKey -> what Plex knows of a show or an episode
        self.asked = []  # (method, path) of each request
        self.broken = {}  # (method, path) -> the status it answers, or None for no answer
        self.add(show, "The Agency")
        self.add(str(first), "One", show, 1, 1)
        self.add(str(first + 1), "Two", show, 1, 2)

    def add(self, key, title, show=None, season=None, number=None):
        self.items[key] = SimpleNamespace(
            key=key,
            title=title,
            show=show,
            place=(season, number),
            pictures=["metadata://posters/own"],
            shown="metadata://posters/own",
            locked=False,
            labels=[],
        )
        return self.items[key]

    def cards(self):
        """The uploaded picture each episode shows: {ratingKey: its key}."""
        shown = {k: i.shown for k, i in self.items.items() if i.show}
        return {k: key for k, key in shown.items() if key.startswith("upload://")}

    def writes(self):
        """The requests that changed an episode."""
        episodes = [f"/{k}/" for k, item in self.items.items() if item.show]
        return [
            (method, path)
            for method, path in self.asked
            if method != "GET"
            and (path.endswith("/all") or any(key in path for key in episodes))
        ]

    def answer(self, method, url, data=None, headers=None):
        parts = urlparse(url)
        self.asked.append((method, parts.path))
        status = self.broken.get((method, parts.path), 200)
        if not self.up or status is None:
            raise requests.ConnectionError("Connection refused")
        response = requests.Response()
        response.url, body = url, None
        if status == 200:
            asked = parse_qs(parts.query, keep_blank_values=True)
            body = self._page(method, parts.path, asked, data, headers or {})
        response.status_code = 404 if status == 200 and body is None else status
        response._content = (body or "").encode()
        return response

    def _page(self, method, path, asked, data, headers):
        if path == "/library/sections/1/collections":
            return _tag("MediaContainer", _tag("Meta"))
        if path == "/library/sections/1/all":
            return self._edit(asked) if method == "PUT" else self._search(asked)
        if path in ("/", "/library"):
            return _tag("MediaContainer", version="1.41", machineIdentifier="m")
        if path == "/library/sections":
            return _tag(
                "MediaContainer", _tag("Directory", key=1, type="show", title="TV")
            )
        key, part = path.split("/")[3], path.split("/")[4:]
        if part == ["children"] and key.endswith("001"):  # a season's
            return self._episodes(key[:-3], headers)
        item = self.items.get(key)
        if item is None:
            return None
        if not part:
            return _tag("MediaContainer", self._xml(item, whole=True), size=1)
        if part == ["children"]:
            season = f"{key}001"
            own = {"key": f"/library/metadata/{season}/children", "ratingKey": season}
            return _tag(
                "MediaContainer",
                _tag("Directory", type="season", index=1, title="Season 1", **own),
                size=1,
                totalSize=1,
            )
        if part == ["allLeaves"]:
            return self._episodes(item.key, headers)
        if (method, part) == ("GET", ["posters"]):
            photos = [
                _tag(
                    "Photo",
                    key=f"/file/{k}",
                    ratingKey=k,
                    selected=int(k == item.shown),
                )
                for k in item.pictures
            ]
            return _tag("MediaContainer", "".join(photos), size=len(photos))
        if (method, part) == ("POST", ["posters"]):
            key = f"upload://posters/{sha1(data, usedforsecurity=False).hexdigest()}"
            item.pictures = [*dict.fromkeys([*item.pictures, key])]
            item.shown, item.locked = key, True
            return ""
        assert (method, part) == ("PUT", ["poster"]), (method, path)
        [item.shown] = asked["url"]
        item.locked = True
        return ""

    def _episodes(self, show, headers):
        found = [item for item in self.items.values() if item.show == show]
        start = int(headers.get("X-Plex-Container-Start", 0))
        page = found[start : start + int(headers.get("X-Plex-Container-Size", 100))]
        return _tag(
            "MediaContainer",
            "".join(self._xml(item) for item in page),
            size=len(page),
            totalSize=len(found),
        )

    def _search(self, asked):
        if "includeMeta" in asked:  # what a search by year asks first
            field = _tag("Field", key="show.year", type="integer")
            by_year = _tag("Filter", filter="year", filterType="integer")
            kinds = _tag("Type", by_year + field, type="show")
            number = _tag("FieldType", _tag("Operator", key="="), type="integer")
            return _tag("MediaContainer", _tag("Meta", kinds + number))
        shows = [i for i in self.items.values() if not i.show]
        # A walk of the library names no title.
        found = [i for i in shows if i.title in asked.get("title", [i.title])]
        xml = "".join(self._xml(item, whole=True) for item in found)
        return _tag("MediaContainer", xml, size=len(found), totalSize=len(found))

    def _edit(self, asked):
        item = self.items[asked["id"][0]]
        if "thumb.locked" in asked:
            item.locked = asked["thumb.locked"] == ["1"]
        gone = asked.get("label[].tag.tag-", [])
        item.labels = [label for label in item.labels if label not in gone]
        return ""

    @staticmethod
    def _xml(item, whole=False):
        about = {
            "ratingKey": item.key,
            "key": f"/library/metadata/{item.key}",
            "title": item.title,
            "librarySectionID": 1,
            "librarySectionTitle": "TV",
        }
        if not item.show:
            guid = _tag("Guid", id=IDS[item.title])
            return _tag("Directory", guid, type="show", year=2024, **about)
        season, number = item.place
        if number is not None:  # Plex leaves out what it does not know
            about["index"] = number
        labels = "".join(_tag("Label", tag=label) for label in item.labels if whole)
        return _tag("Video", labels, type="episode", parentIndex=season, **about)


class PlexRig:
    """The library of ``rig`` with Poster Renamerr applying to Plex."""

    def __init__(self, library, monkeypatch):
        self.rig, self.options, self.cfg = library, library.options, library.cfg
        self.drive = library.root / "CL2K"
        self.monkeypatch = monkeypatch
        self.servers = {"127.0.0.1": Plex()}
        self.plex = self.servers["127.0.0.1"]
        self.cfg.instances.plex["plex1"] = InstanceDetail(
            url="http://127.0.0.1:32400", api="x"
        )
        self.options.apply_method = "plex"
        self.options.plex_scope = [
            PlexScope(instance="plex1", library_names=["TV"], add_posters=True)
        ]
        self.options.upload_delay_ms = 0
        for place in ("upload_posters", "connector"):
            monkeypatch.setattr(f"backend.util.{place}.load_config", lambda: self.cfg)
        monkeypatch.setattr(
            "backend.util.poster_jobs.ChubDB", lambda logger=None: library.db()
        )

        def send(_session, method, url, data=None, headers=None, **_):
            server = self.servers.get(urlparse(url).hostname)
            if server is None:
                return library.sonarr.answer(url)
            return server.answer(method, url, data, headers)

        monkeypatch.setattr(requests.Session, "request", send)
        monkeypatch.setattr(
            requests.Session, "get", lambda s, url, **kw: send(s, "GET", url, **kw)
        )
        self.snapshot(AGENCY, "The Agency", tvdb="430769")

    def snapshot(self, key, title, instance="plex1", library="TV", year=2024, **guids):
        """The row CHUB's last walk of Plex stored for a show."""
        row = {
            "plex_id": key,
            "instance_name": instance,
            "library_name": library,
            "asset_type": "show",
            "title": title,
            "normalized_title": title.lower().replace(" ", ""),
            "year": year,
            "season_number": None,
            "guids": guids,
            "labels": [],
        }
        with self.rig.db() as db:
            db.plex.upsert(row)

    def add_4k(self):
        """A second copy of The Agency, in a library of its own."""
        self.plex.add("111", "The Agency")
        self.plex.add("211", "One in 4K", "111", 1, 1)
        self.snapshot("111", "The Agency", library="TV 4K", tvdb="430769")

    def second_server(self, show=AGENCY, first="201"):
        self.cfg.instances.plex["plex2"] = InstanceDetail(
            url="http://127.0.0.2:32400", api="x"
        )
        self.options.plex_scope.append(
            PlexScope(instance="plex2", library_names=["TV"], add_posters=True)
        )
        self.snapshot(show, "The Agency", instance="plex2", tvdb="430769")
        self.servers["127.0.0.2"] = Plex(show, int(first))
        return self.servers["127.0.0.2"]

    def add_andor(self):
        self.rig.add_show(8, "Andor", 2022, "Andor (2022)", tvdb_id=393189)
        self.snapshot(ANDOR, "Andor", year=2022, tvdb="393189")
        self.plex.add(ANDOR, "Andor")
        self.plex.add("301", "Kassa", ANDOR, 1, 1)
        self.card("Andor (2022) - S01E01.jpg", b"andor")

    def card(self, name, data):
        (self.drive / name).write_bytes(data)

    def run(self, logger=None):
        """One full run; its Run Summary line for the cards in Plex, None without one."""
        self.plex.asked.clear()
        self.rig.sent.clear()
        logger = logger or StubLogger()
        PosterRenamerr(logger=logger).run()
        lines = [m for m in logger.messages["info"] if "Cards for Plex" in str(m)]
        return lines[0].split("Cards for Plex")[1].strip(" :") if lines else None

    def told(self):
        """What the last run's notification says, as ``{heading: text}``."""
        return discord_text("poster_renamerr", self.rig.sent[0])

    def scanned(self):
        """The cards a run finds on the drives, as the scan hands them on."""
        module = PosterRenamerr(logger=StubLogger())
        with self.rig.db() as db:
            module.merge_assets(source_dirs=module._scan_source_dirs(), db=db)
        return module._cards

    def recorded(self):
        rows = self.rig.sql("SELECT * FROM episode_card_uploads ORDER BY plex_id")
        return {row["plex_id"]: row["upload_key"] for row in rows}


@pytest.fixture
def lib(rig, monkeypatch):  # noqa: F811
    return PlexRig(rig, monkeypatch)


def _key(data):
    return f"upload://posters/{sha1(data, usedforsecurity=False).hexdigest()}"


UPLOADED = {"201": _key(b"S01E01"), "202": _key(b"S01E02")}


def test_each_episode_in_plex_gets_its_card(lib):
    lib.plex.add("203", "Three", AGENCY, 1, 3)
    lib.plex.add("204", "Four", AGENCY, 1, 4)
    lib.plex.add("205", "Five", AGENCY, 1, 5)
    lib.plex.add("206", "Special", AGENCY, 0, 1)
    lib.plex.add("207", "By date", AGENCY, 1)
    lib.card(f"{SHOW} - S01E04E05.jpg", b"both")
    lib.card(f"{SHOW} - S00E01.jpg", b"special")

    line = lib.run()

    pair = dict.fromkeys(("204", "205"), _key(b"both"))
    assert lib.plex.cards() == {**UPLOADED, **pair, "206": _key(b"special")}
    assert line == "5 uploaded, 0 already in Plex"
    assert "• The Agency (2024): main poster, 5 episode cards" in lib.told().values()
    assert lib.recorded() == lib.plex.cards()
    assert lib.rig.placed() == {}


def test_a_show_with_more_episodes_than_a_page_gets_them_all(lib):
    for number in range(3, 141):
        lib.plex.add(str(1000 + number), "x", AGENCY, 1, number)
    lib.card(f"{SHOW} - S01E140.jpg", b"last")
    lib.run()
    assert lib.plex.cards() == {**UPLOADED, "1140": _key(b"last")}


def test_a_second_run_uploads_nothing(lib):
    lib.run()
    line = lib.run()
    assert (line, lib.plex.writes()) == ("0 uploaded, 2 already in Plex", [])
    assert not any("episode card" in text for text in lib.told().values())


def test_a_card_seen_before_is_neither_read_nor_asked_about(lib):
    lib.plex.add("207", "By date", AGENCY, 1)
    lib.run()
    for name in ("S01E01", "S01E02"):  # a new date alone: read once more, then known
        os.utime(lib.drive / f"{SHOW} - {name}.jpg", (1, 1))
    lib.run()
    for name in ("S01E01", "S01E02"):
        os.chmod(lib.drive / f"{SHOW} - {name}.jpg", 0)

    line = lib.run()

    assert line == "0 uploaded, 2 already in Plex"
    keys = {path.split("/")[3] for _, path in lib.plex.asked if "/metadata/" in path}
    assert keys == {AGENCY}


def test_only_a_card_with_another_picture_is_uploaded_again(lib):
    lib.run()
    lib.card(f"{SHOW} - S01E01.jpg", b"better")
    os.utime(lib.drive / f"{SHOW} - S01E01.jpg", (1, 1))
    os.utime(lib.drive / f"{SHOW} - S01E02.jpg", (1, 1))  # a new date alone

    lines = [lib.run(), lib.run()]

    assert lines == ["1 uploaded, 1 already in Plex", "0 uploaded, 2 already in Plex"]
    assert lib.plex.cards() == {**UPLOADED, "201": _key(b"better")}


def test_an_episode_that_came_later_gets_its_card(lib):
    lib.card(f"{SHOW} - S01E03.jpg", b"three")
    lib.run()
    lib.plex.add("203", "Three", AGENCY, 1, 3)
    line = lib.run()
    assert line == "1 uploaded, 2 already in Plex"
    assert lib.plex.cards() == {**UPLOADED, "203": _key(b"three")}


def test_an_episode_plex_added_again_gets_its_card_again(lib):
    lib.run()
    del lib.plex.items["202"]
    lib.plex.add("212", "Two", AGENCY, 1, 2)
    line = lib.run()
    assert line == "1 uploaded, 1 already in Plex"
    assert lib.recorded() == {"201": UPLOADED["201"], "212": UPLOADED["202"]}


def test_episodes_plex_moved_to_another_entry_keep_their_cards(lib):
    lib.run()
    lib.plex.add("103", "The Agency")
    for key in UPLOADED:
        lib.plex.items[key].show = "103"
    del lib.plex.items[AGENCY]
    lib.rig.sql("DELETE FROM plex_media_cache")
    lib.snapshot("103", "The Agency", tvdb="430769")

    line = lib.run()

    assert (line, lib.recorded()) == ("0 uploaded, 2 already in Plex", UPLOADED)


@pytest.mark.parametrize("option", [True, False])
def test_the_card_of_an_episode_plex_moved_to_another_show_comes_off(lib, option):
    lib.rig.add_show(8, "Andor", 2022, "Andor (2022)", tvdb_id=393189)
    lib.snapshot(ANDOR, "Andor", year=2022, tvdb="393189")
    lib.plex.add(ANDOR, "Andor")
    lib.run()
    lib.plex.items["202"].show = ANDOR
    lib.options.episode_cards = option

    line = lib.run()

    left = {"201": UPLOADED["201"]} if option else {}
    assert line.endswith(f"{2 - option} taken off")
    assert lib.plex.cards() == lib.recorded() == left


def test_an_episode_moved_between_two_entries_keeps_the_users_picture(lib):
    lib.plex.add("111", "The Agency")
    lib.snapshot("111", "The Agency", tvdb="430769")
    lib.run()
    lib.plex.items["201"].show = "111"
    lib.plex.items["201"].shown = "metadata://posters/own"

    line = lib.run()

    assert line == "0 uploaded, 2 already in Plex"
    assert lib.plex.cards() == {"202": UPLOADED["202"]}


def test_a_moved_episode_plex_cannot_show_now_is_seen_to_later(lib):
    lib.run()
    lib.plex.add(ANDOR, "Andor")
    lib.plex.items["202"].show = ANDOR
    lib.plex.broken["GET", "/library/metadata/202"] = 500
    first, kept = lib.run(), lib.recorded()
    lib.card(f"{SHOW} - S01E03.jpg", b"three")
    lib.plex.add("203", "Three", AGENCY, 1, 3)
    lib.plex.broken = {
        ("POST", "/library/metadata/203/posters"): 503,
        ("GET", "/library/metadata/202/posters"): 500,
    }
    logger = StubLogger()
    second = lib.run(logger)
    del lib.plex.items["203"]
    lib.plex.broken = {}
    third = lib.run()
    assert first == "❌ 0 uploaded, 1 already in Plex, 1 failed, see the log"
    assert kept == UPLOADED
    assert second == "❌ 0 uploaded, 1 already in Plex, 2 failed, see the log"
    [told] = [m for m in logger.messages["warning"] if "not taken off in Plex" in m]
    assert "(500)" in told
    assert third == "0 uploaded, 1 already in Plex, 1 taken off"


def test_a_card_moves_with_the_episodes_numbers(lib):
    lib.run()
    lib.plex.items["201"].place, lib.plex.items["202"].place = (1, 7), (1, 1)

    line = lib.run()

    assert line == "1 uploaded, 0 already in Plex, 1 taken off"
    assert lib.plex.cards() == lib.recorded() == {"202": _key(b"S01E01")}


def test_a_card_for_two_episodes_follows_their_numbers(lib):
    lib.card(f"{SHOW} - S01E04E05.jpg", b"both")
    lib.plex.add("204", "Four", AGENCY, 1, 4)
    lib.run()
    lib.plex.items["204"].place = (1, 5)
    line = lib.run()
    [row] = lib.rig.sql("SELECT * FROM episode_card_uploads WHERE plex_id = '204'")
    assert (line, row["episode_number"]) == ("0 uploaded, 3 already in Plex", 5)


def test_a_card_stays_when_its_source_is_gone(lib):
    lib.run()
    (lib.drive / f"{SHOW} - S01E01.jpg").unlink()
    line = lib.run()
    assert line == "0 uploaded, 1 already in Plex"
    assert lib.plex.cards() == lib.recorded() == UPLOADED


def test_kometas_overlay_label_goes_with_the_new_card(lib):
    lib.plex.items["201"].labels = ["Overlay", "Mine"]
    lib.run()
    assert lib.plex.items["201"].labels == ["Mine"]
    edits = [write for write in lib.plex.writes() if write[0] == "PUT"]
    assert len(edits) == 1


def test_a_card_whose_overlay_label_stays_is_done_again(lib):
    lib.plex.items["201"].labels = ["Overlay"]
    edit = ("PUT", "/library/sections/1/all")
    lib.plex.broken[edit] = 500

    first, recorded = lib.run(), lib.recorded()
    del lib.plex.broken[edit]
    second = lib.run()

    assert first == "❌ 1 uploaded, 0 already in Plex, 1 failed, see the log"
    assert recorded == UPLOADED
    assert second == "1 uploaded, 1 already in Plex"
    assert lib.plex.items["201"].labels == []


def test_a_picture_chosen_while_the_overlay_label_stays_is_not_covered(lib):
    lib.plex.items["201"].labels = ["Overlay"]
    lib.plex.broken["PUT", "/library/sections/1/all"] = 500
    lib.run()
    lib.plex.broken.clear()
    mine = _key(b"mine")
    lib.plex.items["201"].pictures.append(mine)
    lib.plex.items["201"].shown = mine
    lib.run()
    assert lib.plex.items["201"].shown == mine
    assert lib.plex.items["201"].labels == []


def test_a_card_whose_overlay_label_stays_comes_out_with_the_option_off(lib):
    lib.plex.items["201"].labels = ["Overlay"]
    lib.plex.broken["PUT", "/library/sections/1/all"] = 500
    lib.run()
    lib.plex.broken.clear()
    lib.options.episode_cards = False
    line = lib.run()
    assert (line, lib.plex.cards()) == (
        "0 uploaded, 0 already in Plex, 2 taken off",
        {},
    )


def test_a_dry_run_from_a_schedule_block_changes_nothing_in_plex(lib):
    module = PosterRenamerr(logger=StubLogger())
    # As the job processor does: on the module's own settings, not the saved ones.
    module.config = module.config.model_copy(update={"dry_run": True})
    module.run()
    said = [m for m in module.logger.messages["info"] if ": " in str(m)]
    [cards] = [m for m in said if m.startswith("Cards for Plex")]
    [posters] = [m for m in said if m.startswith("Plex upload")]
    assert cards.endswith(": [DRY RUN] 2 uploaded, 0 already in Plex")
    assert posters.endswith(": 1 uploaded, 0 failed")
    assert [path for method, path in lib.plex.asked if method != "GET"] == []
    assert lib.recorded() == {}


@pytest.mark.parametrize("method", ["plex", "kometa"])
def test_turning_the_option_off_gives_each_episode_its_own_picture(lib, method):
    lib.run()
    mine = _key(b"mine")
    lib.plex.items["202"].pictures.append(mine)
    lib.plex.items["202"].shown = mine
    lib.options.episode_cards, lib.options.apply_method = False, method

    first, second = lib.run(), lib.run()

    assert (
        first
        == "0 uploaded, 0 already in Plex, 1 taken off, 1 left as they are in Plex"
    )
    assert second is None
    own = lib.plex.items["201"]
    assert (own.shown, own.locked) == ("metadata://posters/own", False)
    assert (lib.plex.items["202"].shown, lib.recorded()) == (mine, {})


def test_a_card_comes_off_once_plex_has_a_picture_of_its_own(lib):
    lib.plex.items["202"].pictures = []
    lib.run()
    lib.options.episode_cards = False
    without, kept = lib.run(), lib.recorded()
    lib.plex.items["202"].pictures.append("metadata://posters/own")
    with_one = lib.run()
    left = "0 uploaded, 0 already in Plex, 1 taken off, 1 left as they are in Plex"
    assert (without, kept) == (left, {"202": UPLOADED["202"]})
    assert with_one == "0 uploaded, 0 already in Plex, 1 taken off"
    assert (lib.plex.cards(), lib.recorded()) == ({}, {})


def test_a_picture_the_user_chose_since_is_not_covered_again(lib):
    lib.run()
    mine = _key(b"mine")
    lib.plex.items["201"].pictures.append(mine)
    lib.plex.items["201"].shown = mine
    lib.run()
    assert lib.plex.items["201"].shown == mine


def test_a_dry_run_changes_nothing_in_plex(lib):
    lib.options.dry_run = True
    first = lib.run()
    assert (lib.plex.writes(), lib.recorded()) == ([], {})
    lib.options.dry_run = False
    lib.run()
    lib.options.dry_run, lib.options.episode_cards = True, False

    second = lib.run()

    assert (lib.plex.writes(), lib.recorded()) == ([], UPLOADED)
    assert first == "[DRY RUN] 2 uploaded, 0 already in Plex"
    assert second == "[DRY RUN] 0 uploaded, 0 already in Plex, 2 taken off"


def test_a_show_plex_removed_is_forgotten(lib):
    lib.run()
    lib.plex.items.clear()
    lib.rig.sql("DELETE FROM plex_media_cache")
    lib.snapshot(ANDOR, "Andor", year=2022, tvdb="393189")

    line = lib.run()

    assert (
        line == "0 uploaded, 0 already in Plex, 1 show not in a Plex library CHUB uses"
    )
    assert lib.recorded() == {}


def test_an_episode_plex_removed_is_forgotten_with_its_source_gone_too(lib):
    lib.run()
    for card in lib.drive.glob("*S01E*"):
        card.unlink()
    del lib.plex.items["202"]
    lib.run()
    assert lib.recorded() == {"201": UPLOADED["201"]}


def test_a_library_taken_out_of_the_settings_keeps_its_cards_until_the_option_is_off(
    lib,
):
    lib.add_4k()
    lib.run()
    lib.rig.sql("DELETE FROM plex_media_cache WHERE library_name = 'TV 4K'")
    lib.run()
    kept = lib.recorded()
    lib.options.episode_cards = False
    line = lib.run()
    assert kept == {**UPLOADED, "211": UPLOADED["201"]}
    assert line == "0 uploaded, 0 already in Plex, 3 taken off"


def test_an_episode_gone_from_plex_is_forgotten_as_the_option_goes_off(lib):
    lib.run()
    del lib.plex.items["202"]
    lib.options.episode_cards = False
    line = lib.run()
    assert line == "0 uploaded, 0 already in Plex, 1 taken off"
    assert lib.recorded() == {}


def test_a_card_plex_cannot_be_asked_about_counts_as_failed(lib):
    lib.run()
    lib.plex.items["202"].show = ANDOR  # moved: no longer among its show's episodes
    lib.plex.broken["GET", "/library/metadata/202"] = 500
    lib.options.episode_cards = False
    logger = StubLogger()
    line = lib.run(logger)
    assert line == (
        "❌ 0 uploaded, 0 already in Plex, 1 taken off, 1 failed, see the log"
    )
    assert lib.recorded() == {"202": UPLOADED["202"]}
    [told] = [m for m in logger.messages["warning"] if "not taken off" in m]
    assert "(500)" in told


@pytest.mark.parametrize("cards", [True, False])
def test_a_show_whose_episodes_cannot_be_read_waits(lib, cards):
    lib.run()
    lib.options.episode_cards = cards
    lib.plex.broken["GET", f"/library/metadata/{AGENCY}/allLeaves"] = 500
    logger = StubLogger()
    line = lib.run(logger)
    assert line == "❌ 0 uploaded, 0 already in Plex, 1 show waiting for Plex"
    assert lib.recorded() == UPLOADED
    [told] = [m for m in logger.messages["warning"] if "wait for the next run" in m]
    assert ["The Agency" in told, "(500)" in told] == [True, True]


def test_cards_wait_for_a_server_that_is_down(lib):
    lib.run()
    lib.plex.up = False
    lib.card(f"{SHOW} - S01E01.jpg", b"better")
    os.utime(lib.drive / f"{SHOW} - S01E01.jpg", (1, 1))

    down = lib.run()
    lib.plex.up = True
    back = lib.run()

    assert down == "❌ 0 uploaded, 0 already in Plex, 1 show waiting for Plex"
    assert back == "1 uploaded, 1 already in Plex"


def test_cards_stay_recorded_while_the_option_goes_off_with_plex_down(lib):
    lib.run()
    lib.options.episode_cards, lib.plex.up = False, False
    down, kept = lib.run(), lib.recorded()
    lib.plex.up = True
    lib.run()
    assert down == "❌ 0 uploaded, 0 already in Plex, 1 show waiting for Plex"
    assert (kept, lib.recorded(), lib.plex.cards()) == (UPLOADED, {}, {})


def test_a_run_leaves_a_server_that_stops_answering(lib):
    for number in range(3, 13):
        lib.plex.add(str(200 + number), "x", AGENCY, 1, number)
        lib.card(f"{SHOW} - S01E{number:02d}.jpg", b"%d" % number)
    lib.add_andor()
    for key in lib.plex.items:
        if key not in ("201", "202"):
            lib.plex.broken["POST", f"/library/metadata/{key}/posters"] = None
    logger = StubLogger()

    line = lib.run(logger)

    tried = [w for w in lib.plex.writes() if w[0] == "POST"]
    assert len(tried) == 5  # 201, 202 and three in a row
    assert line == (
        "❌ 2 uploaded, 0 already in Plex, 2 shows waiting for Plex, 2 failed, see the log"
    )
    assert (
        len([m for m in logger.messages["warning"] if "Plex server 'plex1'" in m]) == 1
    )


@pytest.mark.parametrize(
    "answers",
    [
        {201: 500, 202: 500, 203: 500, 204: 500},  # it answers, though with a refusal
        {201: None, 202: None, 204: None, 205: None},  # never three in a row
    ],
)
def test_a_run_goes_on_while_plex_still_answers(lib, answers):
    for number in range(3, 7):
        lib.plex.add(str(200 + number), "x", AGENCY, 1, number)
        lib.card(f"{SHOW} - S01E{number:02d}.jpg", b"%d" % number)
    for key, answer in answers.items():
        lib.plex.broken["POST", f"/library/metadata/{key}/posters"] = answer
    line = lib.run()
    assert line == "❌ 2 uploaded, 0 already in Plex, 4 failed, see the log"
    assert "206" in lib.plex.cards()


def test_each_show_that_waits_is_told_with_its_own_fault_as_the_option_goes_off(lib):
    lib.add_andor()
    lib.run()
    lib.options.episode_cards = False
    for show, status in ((AGENCY, 500), (ANDOR, 503)):
        lib.plex.broken["GET", f"/library/metadata/{show}/allLeaves"] = status
    logger = StubLogger()
    lib.run(logger)
    told = [m for m in logger.messages["warning"] if "wait for the next run" in m]
    assert ["The Agency" in told[0], "(500)" in told[0]] == [True, True]
    assert ["Andor" in told[1], "(503)" in told[1]] == [True, True]


def test_each_show_is_told_with_its_own_fault(lib):
    lib.add_andor()
    lib.plex.broken["POST", "/library/metadata/201/posters"] = 500
    lib.plex.broken["POST", "/library/metadata/301/posters"] = 503
    logger = StubLogger()
    lib.run(logger)
    told = [m for m in logger.messages["warning"] if "episode card" in m]
    assert ["The Agency" in told[0], "(500)" in told[0]] == [True, True]
    assert ["Andor" in told[1], "(503)" in told[1]] == [True, True]


def test_an_episode_plex_refuses_costs_only_its_own_card(lib):
    lib.plex.broken["POST", "/library/metadata/201/posters"] = 500
    logger = StubLogger()

    line = lib.run(logger)

    assert line == "❌ 1 uploaded, 0 already in Plex, 1 failed, see the log"
    assert lib.plex.cards() == lib.recorded() == {"202": UPLOADED["202"]}
    [told] = [m for m in logger.messages["warning"] if "episode card" in m]
    assert "The Agency" in told and "500" in told
    assert [m for m in logger.messages["error"] if "episode card" in m] == [
        "1 episode card failed, see the warnings above"
    ]


def test_a_card_that_cannot_be_taken_off_is_tried_again(lib):
    lib.run()
    lib.options.episode_cards = False
    page = ("GET", "/library/metadata/201/posters")
    lib.plex.broken[page] = 500
    logger = StubLogger()
    first, kept = lib.run(logger), lib.recorded()
    del lib.plex.broken[page]
    second = lib.run()
    assert first.endswith("1 taken off, 1 failed, see the log")
    [told] = [m for m in logger.messages["warning"] if "not taken off" in m]
    assert "(500)" in told
    assert kept == {"201": UPLOADED["201"]}
    assert second.endswith("1 taken off")
    assert (lib.recorded(), lib.plex.cards()) == ({}, {})


def test_every_server_and_library_with_the_show_gets_the_cards(lib):
    other = lib.second_server()
    lib.add_4k()

    line = lib.run()

    assert lib.plex.cards() == {**UPLOADED, "211": UPLOADED["201"]}
    assert other.cards() == UPLOADED
    assert line == "5 uploaded, 0 already in Plex"
    assert "• The Agency (2024): main poster, 5 episode cards" in lib.told().values()
    again = lib.run()
    assert again == "0 uploaded, 5 already in Plex"


def test_two_servers_with_other_ids_for_a_show_each_keep_their_cards(lib):
    other = lib.second_server(show="901", first="951")
    lines = [lib.run(), lib.run()]
    assert lines == ["4 uploaded, 0 already in Plex", "0 uploaded, 4 already in Plex"]
    assert {**lib.plex.cards(), **other.cards()} == lib.recorded()


def test_a_server_that_cannot_list_a_show_keeps_its_cards(lib):
    other = lib.second_server()  # the two give their episodes the same ids
    lib.run()
    other.broken["GET", f"/library/metadata/{AGENCY}/allLeaves"] = 500
    line = lib.run()
    assert line == "❌ 0 uploaded, 2 already in Plex, 1 show waiting for Plex"
    assert other.cards() == UPLOADED


def test_a_show_in_two_sonarrs_is_uploaded_once(lib):
    lib.rig.add_show(8, "The Agency", 2024, FOLDER, "sonarr2", tvdb_id=430769)
    lib.options.instances = ["sonarr1", "sonarr2"]
    line = lib.run()
    assert line == "2 uploaded, 0 already in Plex"
    assert len([w for w in lib.plex.writes() if w[0] == "POST"]) == 2


def test_one_servers_fault_leaves_the_other_its_cards(lib):
    other = lib.second_server()
    lib.plex.up = False
    line = lib.run()
    assert (other.cards(), lib.plex.cards()) == (UPLOADED, {})
    assert line == "❌ 2 uploaded, 0 already in Plex, 1 show waiting for Plex"


def test_cards_on_a_server_turned_off_stay_until_it_is_on(lib):
    lib.run()
    lib.options.episode_cards = False
    lib.cfg.instances.plex["plex1"].enabled = False
    off, kept = lib.run(), lib.recorded()
    lib.cfg.instances.plex["plex1"].enabled = True
    on = lib.run()
    assert (
        off == "0 uploaded, 0 already in Plex, 1 show skipped, the Plex server is off"
    )
    assert (kept, lib.recorded()) == (UPLOADED, {})
    assert on.endswith("2 taken off")


def test_cards_on_a_server_no_longer_in_the_settings_are_forgotten(lib):
    lib.run()
    lib.options.episode_cards, lib.options.plex_scope = False, []
    del lib.cfg.instances.plex["plex1"]
    line = lib.run()
    assert (line, lib.recorded()) == (None, {})


def _rename_plex(library):
    with library.rig.db() as db:
        rename_instance(db, "plex1", "Shows", "sonarr")  # a Sonarr of the same name
        rename_instance(db, "plex1", "Home", "plex")
    library.cfg.instances.plex["Home"] = library.cfg.instances.plex.pop("plex1")
    library.options.plex_scope[0].instance = "Home"


def test_a_renamed_server_keeps_its_cards_and_the_users_picture(lib):
    lib.run()
    lib.plex.items["201"].shown = "metadata://posters/own"
    _rename_plex(lib)
    line = lib.run()
    assert line == "0 uploaded, 2 already in Plex"
    assert lib.plex.cards() == {"202": UPLOADED["202"]}


def test_the_cards_of_a_deleted_server_are_forgotten_others_not(lib):
    other = lib.second_server(show="901", first="951")
    lib.run()
    with lib.rig.db() as db:
        db.drop_instance("plex1", "plex")
    assert lib.recorded() == other.cards()


def test_no_server_to_upload_to_is_said_once_there_are_cards(lib):
    lib.options.plex_scope = []
    logger = StubLogger()
    line = lib.run(logger)
    cause = "no Plex server is on for poster uploads"
    assert line == f"❌ skipped ({cause}), see the log"
    assert f"Episode cards for Plex stopped: {cause}" in logger.messages["warning"]


def test_a_run_cancelled_while_it_uploads_leaves_the_rest_to_the_next(lib):
    module = PosterRenamerr(logger=StubLogger())
    module._cards = lib.scanned()
    module.is_cancelled = lambda: bool(lib.plex.writes())  # once the first is up
    with lib.rig.db() as db:
        [cards] = module._place_episode_cards(db)
    assert (cards.cancelled, cards.counts["placed"]) == (True, 1)
    assert lib.recorded() == lib.plex.cards() == {"201": UPLOADED["201"]}


def test_a_cancelled_run_leaves_the_rest_to_the_next(lib):
    lib.run()
    lib.options.episode_cards = False
    lib.plex.asked.clear()
    module = PosterRenamerr(logger=StubLogger())
    module.is_cancelled = lambda: bool(lib.plex.writes())  # once the first is off
    with lib.rig.db() as db:
        cards, _ = module._place_episode_cards(db)
    assert (cards.cancelled, cards.counts["cleared"]) == (True, 1)
    assert lib.recorded() == lib.plex.cards() == {"202": UPLOADED["202"]}


def test_kometa_takes_over_with_plexs_cards_left_in_place(lib):
    lib.run()
    lib.options.apply_method = "kometa"
    line = lib.run()
    assert (line, lib.rig.placed()) == (None, BOTH)
    assert lib.plex.cards() == lib.recorded() == UPLOADED


def test_a_webhook_uploads_the_cards_of_its_show_only(lib):
    lib.run()
    lib.add_andor()
    lib.run()
    for key in UPLOADED:
        lib.plex.items[key].shown = "metadata://posters/own"
    lib.rig.sql("DELETE FROM episode_card_uploads WHERE show_id = ?", AGENCY)
    lib.plex.asked.clear()
    lib.rig.sent.clear()

    result = lib.rig.webhook("title='The Agency'")

    assert UPLOADED.items() <= lib.plex.cards().items()
    assert not [path for _, path in lib.plex.asked if f"/{ANDOR}" in path]
    assert result["notes"] == []
    assert any("2 episode cards" in text for text in lib.told().values())


def test_a_webhook_finds_a_show_plex_added_since_the_last_walk(lib):
    lib.rig.sql("DELETE FROM plex_media_cache")
    lib.snapshot(ANDOR, "Andor", year=2022, tvdb="393189")
    lib.rig.webhook()
    assert lib.plex.cards() == UPLOADED


def test_a_webhook_reaches_a_copy_newer_than_the_last_walk(lib):
    lib.plex.add("111", "The Agency")
    lib.plex.add("211", "One again", "111", 1, 1)
    lib.rig.webhook()
    assert lib.plex.cards() == {**UPLOADED, "211": UPLOADED["201"]}


def test_a_webhook_does_not_walk_the_library(lib):
    lib.cfg.general.plex_cache_ttl_seconds = 0
    walks = []
    lib.monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale",
        lambda *args, **kwargs: walks.append(args),
    )
    lib.rig.webhook()
    assert (walks, lib.plex.cards()) == ([], UPLOADED)


def test_a_webhook_reads_the_libraries_when_none_was_ever_read(lib):
    lib.rig.sql("DELETE FROM plex_media_cache")
    result = lib.rig.webhook()
    assert (result["notes"], lib.plex.cards()) == ([], UPLOADED)


def test_a_webhook_says_so_of_a_server_whose_libraries_were_never_read(lib):
    lib.second_server()
    lib.rig.sql("DELETE FROM plex_media_cache WHERE instance_name = 'plex2'")
    result = lib.rig.webhook()
    assert lib.plex.cards() == UPLOADED
    assert "episode cards wait for Plex" in result["notes"]


def test_a_webhook_whose_search_fails_has_its_cards_wait(lib):
    lib.rig.sql("DELETE FROM plex_media_cache")
    lib.snapshot(ANDOR, "Andor", year=2022, tvdb="393189")
    lib.plex.broken["GET", "/library/sections/1/all"] = 500
    result = lib.rig.webhook()
    assert "episode cards wait for Plex" in result["notes"]


def test_a_full_run_walks_a_library_that_was_never_read(lib):
    lib.rig.sql("DELETE FROM plex_media_cache")
    lib.run()
    assert lib.plex.cards() == UPLOADED


def test_a_webhook_that_only_placed_cards_still_tells(lib):
    lib.plex.broken["POST", f"/library/metadata/{AGENCY}/posters"] = 500
    lib.rig.webhook()
    assert lib.told() == {
        "": "1 poster could not be placed: see the server log",
        "Shows: 1 got new episode cards in Plex": "• The Agency (2024): 2 episode cards"
    }


@pytest.mark.parametrize(
    "cards, imported, owed",
    [(True, (1, 1), True), (True, (5, 3), False), (False, (1, 1), False)],
)
def test_an_import_plex_has_not_scanned_is_owed_its_card(lib, cards, imported, owed):
    (lib.drive / f"{SHOW}.jpg").unlink()  # its poster alone would be owed too
    lib.options.episode_cards = cards
    result = lib.rig.webhook()
    has_images = _has_images(result, lib.options, {imported})
    assert has_images is owed


def test_a_webhook_says_when_the_cards_had_to_wait_for_plex(lib):
    lib.plex.up = False
    result = lib.rig.webhook()
    assert "episode cards wait for Plex" in result["notes"]


def test_unmatched_assets_counts_the_cards_in_plex(lib):
    lib.rig.sql(
        "INSERT INTO media_cache (identity_key, instance_name, title, normalized_title,"
        " asset_type, season_number, arr_id, folder, status, has_content, episode_files)"
        " VALUES ('s1', 'sonarr1', 'The Agency', 'theagency', 'show', 1, ?, ?,"
        " 'continuing', 1, 3)",
        SERIES,
        FOLDER,
    )
    lib.run()
    (lib.rig.assets / FOLDER).mkdir(exist_ok=True)
    (lib.rig.assets / FOLDER / "S01E03.jpg").write_bytes(b"for Kometa")

    with lib.rig.db() as db:
        stats = UnmatchedAssets(logger=StubLogger()).get_stats(db)

    [show] = stats["unmatched"]["episode_cards"]
    assert (show["title"], show["placed"], show["total"]) == ("The Agency", 2, 3)
