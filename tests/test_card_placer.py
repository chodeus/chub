"""Episode title cards in Kometa's asset folder, through real runs; Sonarr, the library sync and notifications are faked."""

import json
import os
import shutil
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import GDriveListEntry, InstanceDetail, PlexScope
from backend.util.database import ChubDB
from backend.util.database.episode_cards import EpisodeCards
from backend.util.poster_jobs import _adhoc_rename_and_post
from backend.util.run_summary import RunSummary
from tests.conftest import StubLogger, discord_text
from tests.test_episode_cards import FOLDER, SHOW, _apply_through, _show_run
from tests.test_poster_renamerr import _centre, _solid_jpeg

SERIES = 7  # The Agency's id in Sonarr


def _episode(season, number, has_file=True):
    return {"seasonNumber": season, "episodeNumber": number, "hasFile": has_file}


class FakeSonarr:
    """Sonarr's HTTP side: ``episodes`` per series id, None for one it cannot list."""

    def __init__(self):
        self.up = True
        self.episodes = {SERIES: [_episode(1, 1), _episode(1, 2)]}

    def answer(self, url):
        if not self.up:
            raise requests.ConnectionError("Connection refused")
        parts = urlparse(url)
        body = {"appName": "Sonarr", "version": "4", "instanceName": "Sonarr"}
        if parts.path.endswith("/episode"):
            body = self.episodes[int(parse_qs(parts.query)["seriesId"][0])]
        response = requests.Response()
        response.status_code = 404 if body is None else 200
        response._content = json.dumps(body).encode()
        return response


class Rig:
    """One library with The Agency in it, and the drives of a test."""

    def __init__(self, tmp_path, monkeypatch, drives):
        self.root, self.assets = tmp_path, tmp_path / "assets"
        self.sonarr = FakeSonarr()
        monkeypatch.setattr(
            requests.Session, "get", lambda _s, url, **k: self.sonarr.answer(url)
        )
        monkeypatch.setattr(
            requests.Session,
            "request",
            lambda _s, method, url, **k: self.sonarr.answer(url),
        )
        monkeypatch.setattr("backend.util.arr.time.sleep", lambda _s: None)
        self.sent = []
        manager = SimpleNamespace(send_notification=self.sent.append)
        self.cfg = _show_run(tmp_path, monkeypatch, drives)[2]
        for place in ("backend.modules.poster_renamerr", "backend.util.notification"):
            monkeypatch.setattr(f"{place}.NotificationManager", lambda *a, **k: manager)
        self.cfg.instances.sonarr["sonarr1"] = InstanceDetail(
            url="http://sonarr.test", api="k"
        )
        self.options = self.cfg.poster_renamerr
        self.options.episode_cards = True
        self.options.run_asset_renamerr = False
        self.sql("UPDATE media_cache SET arr_id=?", SERIES)

    def db(self):
        return ChubDB(StubLogger(), db_path=str(self.root / "chub.db"))

    def sql(self, statement, *params):
        with self.db() as db:
            reads = statement.startswith("SELECT")
            return db.media.execute_query(statement, params, fetch_all=reads)

    def add_show(self, series, title, year, folder, instance="sonarr1", **ids):
        row = {
            "title": title,
            "normalized_title": title.lower().replace(" ", ""),
            "alternate_titles": "[]",
            "year": year,
            "folder": folder,
            "arr_id": series,
            "status": "continuing",
            "has_content": 1,
            **ids,
        }
        with self.db() as db:
            db.media.upsert(row, "show", "sonarr", instance)

    def run(self, logger=None):
        """One full run; its Run Summary line for the cards, None without one."""
        logger = logger or StubLogger()
        PosterRenamerr(logger=logger).run()
        lines = [m for m in logger.messages["info"] if "Cards for Kometa" in str(m)]
        return lines[0].split("Cards for Kometa")[1].strip(" :") if lines else None

    def webhook(self, where="1=1"):
        """The job of a webhook that names the rows ``where`` finds."""
        rows = self.sql(f"SELECT * FROM media_cache WHERE {where} ORDER BY id")
        renamer = PosterRenamerr(logger=StubLogger())
        return _adhoc_rename_and_post(renamer, rows, StubLogger(), 1)

    def placed(self):
        """Every file in the asset folder but the show posters: {path: bytes}."""
        return {
            str(p.relative_to(self.assets)): p.read_bytes()
            for p in self.assets.rglob("*")
            if p.is_file() and "poster" not in p.name and p.name != f"{FOLDER}.jpg"
        }

    def recorded(self):
        rows = self.sql("SELECT * FROM episode_cards ORDER BY episode_number")
        return [os.path.relpath(r["placed_path"], self.assets) for r in rows]


def _cards(*episodes, ext="jpg"):
    return {f"{SHOW} - {e}.{ext}": e.encode() for e in episodes}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    drive = {f"{SHOW}.jpg": b"poster", **_cards("S01E01", "S01E02")}
    return Rig(tmp_path, monkeypatch, {"CL2K": drive})


BOTH = {f"{FOLDER}/S01E01.jpg": b"S01E01", f"{FOLDER}/S01E02.jpg": b"S01E02"}


@pytest.mark.parametrize("folders", [True, False], ids=["folders", "flat"])
def test_each_episode_sonarr_has_gets_its_card(tmp_path, monkeypatch, folders):
    names = ("S00E05", "S01E01E02", "S01E03", "S01E100")
    rig = Rig(tmp_path, monkeypatch, {"CL2K": _cards(*names)})
    rig.options.asset_folders = folders
    have = [(0, 5), (1, 1), (1, 2), (1, 100), (1, 4)]
    rig.sonarr.episodes[SERIES] = [_episode(*e) for e in have] + [_episode(1, 3, False)]

    line = rig.run()

    prefix = f"{FOLDER}/" if folders else f"{FOLDER}_"
    assert rig.placed() == {
        f"{prefix}S00E05.jpg": b"S00E05",
        f"{prefix}S01E01.jpg": b"S01E01E02",
        f"{prefix}S01E02.jpg": b"S01E01E02",
        f"{prefix}S01E100.jpg": b"S01E100",
    }
    assert line == "4 placed, 0 already in place"


def test_the_notification_counts_the_cards(rig):
    rig.run()
    [(heading, text)] = discord_text("poster_renamerr", rig.sent[0]).items()
    assert (heading, text) == (
        "Shows: 1 got new images", "• The Agency (2024): main poster, 2 episode cards"
    )


def test_a_second_run_leaves_the_placed_cards_alone(rig):
    rig.run()
    before = {p: p.stat().st_mtime_ns for p in rig.assets.rglob("S0*")}
    rig.sent.clear()

    line = rig.run()

    after = {p: p.stat().st_mtime_ns for p in rig.assets.rglob("S0*")}
    assert (line, after) == ("0 placed, 2 already in place", before)
    assert not any(rig.sent[0].values())


def test_a_better_or_changed_card_replaces_the_placed_one(tmp_path, monkeypatch):
    drives = {"CL2K": _cards("S01E01", "S01E02"), "MM2K": {}}
    rig = Rig(tmp_path, monkeypatch, drives)
    rig.run()
    changed = tmp_path / "CL2K" / f"{SHOW} - S01E01.jpg"
    changed.write_bytes(b"redrawn")
    os.utime(changed, (1, 1))
    (tmp_path / "MM2K" / f"{SHOW} - S01E02.png").write_bytes(b"png")

    line = rig.run()

    assert rig.placed() == {
        f"{FOLDER}/S01E01.jpg": b"redrawn",
        f"{FOLDER}/S01E02.png": b"png",
    }
    assert line == "2 placed, 0 already in place"


@pytest.mark.parametrize("old", ["there", "gone"])
def test_a_higher_drives_card_of_the_same_age_replaces_it(tmp_path, monkeypatch, old):
    drives = {"CL2K": _cards("S01E01"), "MM2K": {}}
    rig = Rig(tmp_path, monkeypatch, drives)
    rig.run()
    low, top = (tmp_path / d / f"{SHOW} - S01E01.jpg" for d in ("CL2K", "MM2K"))
    top.write_bytes(b"better")
    os.utime(top, ns=(low.stat().st_atime_ns, low.stat().st_mtime_ns))
    if old == "gone":
        low.unlink()

    rig.run()

    assert rig.placed() == {f"{FOLDER}/S01E01.jpg": b"better"}


def test_a_dry_run_places_and_removes_nothing(rig):
    rig.options.dry_run = True
    would_place = rig.run()
    assert (rig.placed(), rig.recorded()) == ({}, [])
    rig.options.dry_run = False
    rig.run()
    rig.options.dry_run, rig.options.episode_cards = True, False

    would_remove = rig.run()

    assert (rig.placed(), len(rig.recorded())) == (BOTH, 2)
    assert would_place == "[DRY RUN] 2 placed, 0 already in place"
    assert would_remove == "[DRY RUN] 0 placed, 0 already in place, 2 removed"
    assert rig.sent[-1]["other_work"] == []


def _sonarr_down(rig):
    rig.sonarr.up = False


def _one_show_unread(rig):
    rig.sonarr.episodes[SERIES] = None


def _sonarr_off(rig):
    rig.cfg.instances.sonarr["sonarr1"].enabled = False


@pytest.mark.parametrize(
    "fault, line",
    [
        (_sonarr_down, "❌ 0 placed, 0 already in place, 1 show waiting for Sonarr"),
        (
            _one_show_unread,
            "❌ 0 placed, 0 already in place, 1 show waiting for Sonarr",
        ),
        (
            _sonarr_off,
            "0 placed, 0 already in place, 1 show skipped, Sonarr is off",
        ),
    ],
)
def test_cards_stay_while_sonarr_cannot_say_what_it_has(rig, fault, line):
    rig.run()
    fault(rig)
    told = rig.run()
    assert told == line
    assert (rig.placed(), len(rig.recorded())) == (BOTH, 2)


def test_turning_the_option_off_removes_only_the_placed_cards(rig):
    rig.run()
    by_hand = rig.assets / FOLDER / "S09E09.jpg"
    by_hand.write_bytes(b"mine")
    rig.options.episode_cards = False

    line = rig.run()

    assert rig.placed() == {f"{FOLDER}/S09E09.jpg": b"mine"}
    assert (rig.assets / FOLDER / "poster.jpg").read_bytes() == b"poster"
    assert (rig.recorded(), line) == ([], "0 placed, 0 already in place, 2 removed")
    assert rig.sent[-1]["other_work"] == [f"Cards for Kometa: {line}"]
    after = rig.run()
    assert after is None  # nothing left to say


def test_no_card_goes_while_the_option_is_on_but_no_drive_was_scanned(rig):
    rig.run()
    with rig.db() as db:
        [placer] = PosterRenamerr(logger=StubLogger())._place_episode_cards(db)
    assert (placer.error, rig.placed()) == (None, BOTH)


@pytest.mark.parametrize("option", [True, False])
def test_the_plex_method_takes_kometas_cards_out_only_with_the_option_off(
    rig, monkeypatch, option
):
    rig.run()
    rig.options.episode_cards = option
    _apply_through(rig.root, monkeypatch, rig.cfg, "plex", "kometa")
    after = rig.run()
    line = None if option else "0 placed, 0 already in place, 2 removed"
    assert (after, rig.placed()) == (line, BOTH if option else {})


@pytest.mark.parametrize("option", [True, False])
def test_a_cancelled_run_leaves_the_cards_it_did_not_reach(rig, option):
    rig.run()
    rig.options.episode_cards = option
    rig.sonarr.episodes[SERIES] = []
    module = PosterRenamerr(logger=StubLogger())
    module._cards = [] if option else None
    module.is_cancelled = lambda: True
    summary = RunSummary()
    with rig.db() as db:
        for cards in module._place_episode_cards(db):
            summary.cards_placed(cards, option, False)
    summary.log(module.logger, None, None, True, False)
    assert rig.placed() == BOTH
    told = [m for m in module.logger.messages["info"] if "Cards for Kometa" in m]
    end = "0 placed, 0 already in place, cancelled before the end"
    assert [line.endswith(end) for line in told] == [True] * option


def test_a_card_two_sonarrs_share_is_removed_with_the_last_of_them(rig):
    rig.add_show(8, "The Agency", 2024, FOLDER, "sonarr2", tvdb_id=430769)
    rig.options.instances = ["sonarr1", "sonarr2"]
    rig.cfg.instances.sonarr["sonarr2"] = InstanceDetail(url="http://two", api="k")
    rig.sonarr.episodes[8] = [_episode(1, 1), _episode(1, 2)]
    rig.run()
    rig.sonarr.episodes[8] = [_episode(1, 1)]
    after = rig.run()
    assert (after, rig.placed()) == ("0 placed, 3 already in place", BOTH)
    rig.sonarr.episodes[SERIES] = [_episode(1, 1)]

    line = rig.run()

    assert line == "0 placed, 2 already in place, 1 removed"
    assert rig.placed() == {f"{FOLDER}/S01E01.jpg": b"S01E01"}


def test_a_card_that_now_fits_two_shows_goes(tmp_path, monkeypatch):
    card = {"The Agency - S01E01.jpg": b"card"}
    rig = Rig(tmp_path, monkeypatch, {"CL2K": card})
    rig.run()
    assert rig.placed() == {f"{FOLDER}/S01E01.jpg": b"card"}
    rig.add_show(8, "The Agency", 1999, "The Agency (1999)")
    rig.sonarr.episodes[8] = [_episode(1, 1)]

    rig.run()

    assert rig.placed() == {}


def test_a_card_lost_with_its_source_is_forgotten(rig):
    rig.run()
    (rig.root / "CL2K" / f"{SHOW} - S01E02.jpg").unlink()
    (rig.assets / FOLDER / "S01E02.jpg").unlink()
    after = rig.run()
    assert after == "0 placed, 1 already in place, 1 removed"
    assert rig.recorded() == [f"{FOLDER}/S01E01.jpg"]


def test_a_card_that_cannot_be_removed_is_tried_again(rig):
    rig.run()
    stuck = rig.assets / FOLDER / "S01E01.jpg"
    stuck.unlink()
    stuck.mkdir()
    rig.options.episode_cards = False

    line = rig.run()

    assert line.endswith("1 removed, 1 failed, see the log")
    assert rig.recorded() == [f"{FOLDER}/S01E01.jpg"]
    stuck.rmdir()
    after = rig.run()
    assert after == "0 placed, 0 already in place, 1 removed"


def test_links_become_files_when_the_action_changes(rig):
    rig.options.action_type = "symlink"
    rig.run()
    rig.options.action_type = "copy"
    rig.run()
    assert not (rig.assets / FOLDER / "S01E01.jpg").is_symlink()
    assert rig.placed() == BOTH


def test_a_card_goes_with_its_episode_but_not_with_its_source(rig):
    rig.run()
    (rig.root / "CL2K" / f"{SHOW} - S01E02.jpg").unlink()
    rig.sonarr.episodes[SERIES] = [_episode(1, 1, False), _episode(1, 2)]

    line = rig.run()

    assert rig.placed() == {f"{FOLDER}/S01E02.jpg": b"S01E02"}
    assert line == "0 placed, 1 already in place, 1 removed"


@pytest.mark.parametrize("action", ["copy", "move", "hardlink", "symlink"])
def test_a_drive_keeps_its_card_whatever_the_action(tmp_path, monkeypatch, action):
    rig = Rig(tmp_path, monkeypatch, {"CL2K": _cards("S01E01E02")})
    rig.options.action_type = action
    rig.run()
    assert (tmp_path / "CL2K" / f"{SHOW} - S01E01E02.jpg").read_bytes() == b"S01E01E02"
    assert set(rig.placed().values()) == {b"S01E01E02"}
    linked = (rig.assets / FOLDER / "S01E02.jpg").is_symlink()
    assert (len(rig.placed()), linked) == (2, action == "symlink")


@pytest.mark.parametrize("source", ["there", "gone"])
@pytest.mark.parametrize("action", ["copy", "hardlink", "symlink"])
def test_cards_follow_a_renamed_show_folder(rig, action, source):
    rig.options.action_type = action
    rig.run()
    if source == "gone":  # the drive leaves the settings, its files stay on disk
        rig.options.source_dirs = []
    new = "The Agency (2024) {tvdb-430769}"
    rig.sql("UPDATE media_cache SET folder=?", new)

    rig.run()

    assert {p: b for p, b in rig.placed().items() if "S0" in p} == {
        f"{new}/S01E01.jpg": b"S01E01",
        f"{new}/S01E02.jpg": b"S01E02",
    }
    assert rig.recorded() == [f"{new}/S01E01.jpg", f"{new}/S01E02.jpg"]
    rig.options.source_dirs = [str(rig.root / "CL2K")]
    after = rig.run()
    assert after == "0 placed, 2 already in place"


def test_the_users_copy_of_a_card_in_a_renamed_folder_stays_theirs(rig):
    rig.run()
    new = rig.assets / "The Agency (2024)"
    new.mkdir()
    shutil.copy(rig.assets / FOLDER / "S01E01.jpg", new)
    rig.sql("UPDATE media_cache SET folder=?", new.name)

    line = rig.run()

    skipped = "1 skipped, a file CHUB did not place is there"
    assert line == f"1 placed, 0 already in place, {skipped}"
    assert rig.recorded() == [f"{FOLDER}/S01E01.jpg", f"{new.name}/S01E02.jpg"]
    rig.options.episode_cards = False
    rig.run()
    assert {p for p in rig.placed() if "S0" in p} == {f"{new.name}/S01E01.jpg"}


def test_a_gone_shows_cards_stay_until_the_option_goes_off(rig):
    rig.add_show(8, "Andor", 2022, "Andor (2022)")  # so the library is not empty
    rig.sonarr.episodes[8] = []
    rig.run()
    rig.sql("DELETE FROM media_cache WHERE title='The Agency'")
    rig.run()
    assert (rig.placed(), len(rig.recorded())) == (BOTH, 2)
    rig.options.episode_cards = False

    line = rig.run()

    assert (rig.placed(), rig.recorded()) == ({}, [])
    assert line == "0 placed, 0 already in place, 2 removed"


def test_a_gone_shows_card_is_forgotten_once_its_file_is_gone(rig):
    rig.add_show(8, "Andor", 2022, "Andor (2022)")  # so the library is not empty
    rig.sonarr.episodes[8] = []
    rig.run()
    rig.sql("DELETE FROM media_cache WHERE title='The Agency'")
    (rig.assets / FOLDER / "S01E01.jpg").unlink()  # as the orphan pass does
    rig.options.dry_run = True
    rig.run()
    assert len(rig.recorded()) == 2
    rig.options.dry_run = False

    rig.run()

    assert rig.recorded() == [f"{FOLDER}/S01E02.jpg"]


@pytest.mark.parametrize("folders", [True, False], ids=["folders", "flat"])
def test_a_show_known_by_a_new_id_keeps_its_cards(rig, folders):
    rig.options.asset_folders = folders
    rig.run()
    before = rig.placed()
    # S01E02 is a card whose source is gone, so only its record can tell whose it is
    (rig.root / "CL2K" / f"{SHOW} - S01E02.jpg").unlink()
    rig.sql("UPDATE media_cache SET identity_key='show|imdb:tt26656917'")
    rig.options.dry_run = True
    after = rig.run()
    assert after == "[DRY RUN] 0 placed, 2 already in place"
    rig.options.dry_run = False

    line = rig.run()

    keys = [r["identity_key"] for r in rig.sql("SELECT * FROM episode_cards")]
    assert (rig.placed(), keys) == (before, ["show|imdb:tt26656917"] * 2)
    assert line == "0 placed, 2 already in place"
    rig.sonarr.episodes[SERIES] = [_episode(1, 1)]
    after = rig.run()
    assert after == "0 placed, 1 already in place, 1 removed"


def test_a_card_recorded_under_two_keys_is_the_shows_alone(rig):
    rig.run()
    row = rig.sql("SELECT * FROM episode_cards WHERE episode_number=1")[0]
    with rig.db() as db:
        db.episode_cards.record([{**row, "identity_key": "sonarr0|show|tvdb:430769"}])
    rig.sonarr.episodes[SERIES] = [_episode(1, 2)]

    line = rig.run()

    assert rig.placed() == {f"{FOLDER}/S01E02.jpg": b"S01E02"}
    assert (line, rig.recorded()) == (
        "0 placed, 1 already in place, 1 removed",
        [f"{FOLDER}/S01E02.jpg"],
    )


def test_an_older_card_under_a_former_key_goes_with_the_option(rig):
    rig.run()
    old = rig.assets / f"{FOLDER}_S01E01.jpg"
    old.write_bytes(b"flat")
    row = rig.sql("SELECT * FROM episode_cards WHERE episode_number=1")[0]
    former = {"identity_key": "old|show|tvdb:430769", "placed_path": str(old)}
    with rig.db() as db:
        db.episode_cards.record([{**row, **former}])
    after = rig.run()
    assert after == "0 placed, 2 already in place"
    rig.options.episode_cards = False
    off = rig.run()
    assert (off, rig.placed()) == ("0 placed, 0 already in place, 3 removed", {})


def test_a_card_whose_source_only_got_a_new_date_is_not_written_again(rig):
    rig.run()
    before = {p: p.stat().st_ino for p in rig.assets.rglob("S0*")}
    os.utime(rig.root / "CL2K" / f"{SHOW} - S01E01.jpg", (1, 1))

    rig.run()

    assert {p: p.stat().st_ino for p in rig.assets.rglob("S0*")} == before
    after = rig.run()
    assert after == "0 placed, 2 already in place"


def test_a_card_replaces_the_dead_link_of_a_renamed_source(rig):
    rig.options.action_type = "symlink"
    rig.run()
    old = rig.root / "CL2K" / f"{SHOW} - S01E01.jpg"
    old.rename(rig.root / "CL2K" / "The Agency (2024) S01E01.jpg")

    line = rig.run()

    assert (rig.placed(), line) == (BOTH, "1 placed, 1 already in place")


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry run", "run"])
@pytest.mark.parametrize(
    "ext, mine",
    [("jpg", b"my own card"), ("png", b"my own card"), ("jpg", b"S01E01")],
    ids=["same type", "other type", "same bytes as the drive's"],
)
def test_a_card_the_user_put_there_stays(rig, dry_run, ext, mine):
    own = rig.assets / FOLDER / f"S01E01.{ext}"
    own.parent.mkdir(parents=True)
    own.write_bytes(mine)
    rig.options.dry_run = dry_run

    line = rig.run()

    assert own.read_bytes() == mine
    assert "1 placed" in line
    assert "1 skipped, a file CHUB did not place is there" in line
    rig.options.dry_run, rig.options.episode_cards = False, False
    rig.run()
    assert rig.placed() == {f"{FOLDER}/S01E01.{ext}": mine}


def _fails_once(monkeypatch, method):
    """``EpisodeCards.<method>`` meets a locked database the first time it is called."""
    real, calls = getattr(EpisodeCards, method), []

    def called(self, *args):
        calls.append(args)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(self, *args)

    monkeypatch.setattr(EpisodeCards, method, called)


def test_a_card_there_stays_when_its_record_cannot_be_read(rig, monkeypatch):
    own = rig.assets / FOLDER / "S01E01.jpg"
    own.parent.mkdir(parents=True)
    own.write_bytes(b"my own card")
    _fails_once(monkeypatch, "holds")

    line = rig.run()

    assert rig.placed() == {**BOTH, f"{FOLDER}/S01E01.jpg": b"my own card"}
    assert rig.recorded() == [f"{FOLDER}/S01E02.jpg"]
    assert line == "❌ 1 placed, 0 already in place, 1 failed, see the log"


@pytest.mark.parametrize("before", ["no card", "an older card"])
def test_cards_that_cannot_be_recorded_are_placed_by_the_next_run(
    rig, monkeypatch, before
):
    if before == "an older card":
        rig.run()
        for number in (1, 2):
            source = rig.root / "CL2K" / f"{SHOW} - S01E0{number}.jpg"
            source.write_bytes(b"redrawn")
            os.utime(source, (1, 1))
    _fails_once(monkeypatch, "record")

    rig.sent.clear()
    line = rig.run()
    said, after = str(rig.sent), rig.placed()
    again = rig.run()

    if before == "no card":  # they are taken out again
        assert line == "❌ skipped (database is locked), see the log"
        assert (after, rig.placed()) == ({}, BOTH)
    else:
        assert line == (
            "❌ 2 placed, 0 already in place,"
            " stopped by an error (database is locked), see the log"
        )
        assert after == rig.placed() == dict.fromkeys(BOTH, b"redrawn")
    assert ("2 episode cards placed" in said) == bool(after)
    assert again == "2 placed, 0 already in place"


def test_a_placed_card_is_replaced_by_one_of_another_type_in_capitals(rig):
    source = rig.root / "CL2K" / f"{SHOW} - S01E01.jpg"
    source.rename(source.with_suffix(".JPG"))
    rig.run()
    source.with_suffix(".JPG").unlink()
    source.with_suffix(".PNG").write_bytes(b"png")

    line = rig.run()

    cards = sorted(p.name for p in rig.assets.rglob("S0*"))
    assert (cards, line) == (
        ["S01E01.png", "S01E02.jpg"],
        "1 placed, 1 already in place",
    )


def test_no_card_is_written_through_a_linked_show_folder(rig):
    outside = rig.root / "elsewhere"
    outside.mkdir()
    rig.assets.mkdir(exist_ok=True)
    (rig.assets / FOLDER).symlink_to(outside)

    line = rig.run()

    assert list(outside.iterdir()) == []
    assert line.endswith("0 placed, 0 already in place, 2 failed, see the log")


def test_cards_left_in_a_former_destination_are_not_called_removed(rig):
    rig.run()
    rig.options.destination_dir = str(rig.root / "new assets")
    rig.options.episode_cards = False

    line = rig.run()

    assert rig.placed() == BOTH
    assert line == "0 placed, 0 already in place, 2 left outside the asset folder"
    after = rig.run()
    assert after is None


def test_a_folder_two_sonarrs_share_keeps_the_card_one_still_has(rig):
    rig.add_show(8, "The Agency", 2024, FOLDER, "sonarr2", tvdb_id=430769)
    rig.options.instances = ["sonarr1", "sonarr2"]
    rig.cfg.instances.sonarr["sonarr2"] = InstanceDetail(url="http://two.test", api="k")
    rig.sonarr.episodes[8] = [_episode(1, 1), _episode(1, 2)]
    rig.run()
    rig.sonarr.episodes[8] = [_episode(1, 1, False), _episode(1, 2, False)]

    rig.run()

    assert (rig.placed(), len(rig.recorded())) == (BOTH, 2)


def test_a_browse_only_drives_cards_are_not_placed(rig):
    browse = rig.root / "Extras"
    browse.mkdir()
    (browse / f"{SHOW} - S01E01.jpg").write_bytes(b"extra")
    rig.cfg.sync_gdrive.gdrive_list = [
        GDriveListEntry(id="x", name="Extras", location=str(browse), search_only=True)
    ]
    rig.run()
    assert rig.placed() == BOTH


def test_the_border_pass_leaves_cards_alone(tmp_path, monkeypatch):
    red = _solid_jpeg((255, 0, 0))
    drive = {f"{SHOW}.jpg": red, f"{SHOW} - S01E01.jpg": red}
    rig = Rig(tmp_path, monkeypatch, {"CL2K": drive})
    rig.options.run_border_replacerr = True
    rig.cfg.border_replacerr.border_workers = 1
    rig.run()
    rig.run()
    assert _centre(rig.assets / FOLDER / "poster.jpg") == "red"
    assert rig.placed() == {f"{FOLDER}/S01E01.jpg": red}


def test_cards_are_placed_beside_matched_collections(rig):
    with rig.db() as db:
        db.collection.upsert({"title": "Alien", "library_name": "Films"}, "plex1")
    rig.options.plex_scope = [
        PlexScope(instance="plex1", library_names=["Films"], match_collections=True)
    ]
    after = rig.run()
    assert after == "2 placed, 0 already in place"


def test_cards_whose_show_folder_cannot_be_made_are_counted(rig):
    (rig.assets / FOLDER).write_bytes(b"a file, not a folder")
    logger = StubLogger()
    line = rig.run(logger)
    assert line == "❌ 0 placed, 0 already in place, 2 failed, see the log"
    # Each ERROR can be a notification, so all the cards share one.
    told = [m for m in logger.messages["error"] if "episode card" in m.lower()]
    assert told == ["2 episode cards failed, see the warnings above"]
    assert rig.recorded() == []


def test_a_card_that_cannot_be_placed_is_counted_and_tried_again(rig):
    rig.options.asset_folders = False
    blocked = rig.assets / f"{FOLDER}_S01E01.jpg"
    blocked.mkdir()

    line = rig.run()

    assert line == "❌ 1 placed, 0 already in place, 1 failed, see the log"
    assert rig.recorded() == [f"{FOLDER}_S01E02.jpg"]
    shutil.rmtree(blocked)
    after = rig.run()
    assert after == "1 placed, 1 already in place"


def test_a_fault_in_the_cards_costs_only_their_line(rig):
    rig.sonarr.episodes[SERIES] = [{"hasFile": True}]
    line = rig.run()
    assert line == "❌ skipped ('seasonNumber'), see the log"
    assert (rig.assets / FOLDER / "poster.jpg").read_bytes() == b"poster"


def test_a_webhook_places_the_cards_of_its_show_only(rig):
    rig.add_show(8, "Andor", 2022, "Andor (2022)")
    rig.sonarr.episodes[8] = [_episode(1, 1)]
    (rig.root / "CL2K" / "Andor (2022) - S01E01.jpg").write_bytes(b"andor")

    result = rig.webhook("title='The Agency'")

    assert rig.placed() == BOTH
    assert (result["notes"], result["stats"]["renamed_items"]) == ([], 1)
    [text] = discord_text("poster_renamerr", rig.sent[0]).values()
    assert text.endswith("2 episode cards")


def test_a_webhook_says_when_the_cards_had_to_wait(rig):
    rig.sonarr.up = False
    result = rig.webhook()
    assert (result["success"], rig.placed()) == (True, {})
    assert result["notes"] == ["episode cards wait for Sonarr"]


def test_a_webhook_places_and_removes_nothing_with_the_option_off(rig):
    rig.run()
    rig.options.episode_cards = False
    rig.webhook()
    assert rig.placed() == BOTH


def test_a_webhook_sees_that_two_shows_share_a_title(tmp_path, monkeypatch):
    card = {"The Traitors - S01E01.jpg": b"whose?"}
    rig = Rig(tmp_path, monkeypatch, {"CL2K": card})
    for series, year in ((8, 2022), (9, 2023)):
        rig.add_show(series, "The Traitors", year, f"The Traitors ({year})")
        rig.sonarr.episodes[series] = [_episode(1, 1)]
    rig.webhook("year=2022")
    assert rig.placed() == {}
