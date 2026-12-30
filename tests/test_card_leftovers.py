"""A show whose only poster was an episode card: card cleared, Plex on its own."""

import errno
import hashlib
import os
import re
import shutil
from types import SimpleNamespace

import pytest
import requests
from plexapi.exceptions import NotFound

from backend.modules.card_leftovers import leftover_cards
from backend.util import constants
from backend.util.config import InstanceDetail
from backend.util.database import ChubDB
from tests.conftest import StubLogger
from tests.test_episode_cards import SHOW, _apply_through, _show_run
from tests.test_poster_renamerr import _notified, _run_summary, _solid_jpeg

CARD = f"cards/{SHOW} - S02E10.jpg"
OWN = "metadata://posters/tv.plex.agents.series_1"


def _key(data):
    return "upload://posters/" + hashlib.sha1(data, usedforsecurity=False).hexdigest()


class _Show:
    """A Plex show as plexapi gives it: its posters, one selected."""

    TYPE = "show"
    ratingKey = 101
    title = "The Agency"

    def __init__(self, *keys):
        self.shown = [
            SimpleNamespace(
                ratingKey=k, selected=False, key=f"/library/101/file?url={k}"
            )
            for k in keys
        ]
        self.shown[-1].selected = True
        self.locked = True

    def posters(self):
        return list(self.shown)

    def setPoster(self, poster):
        for p in self.shown:
            p.selected = p is poster

    def unlockPoster(self):
        self.locked = False

    def selected(self):
        return next(p.ratingKey for p in self.shown if p.selected)


def _plex(monkeypatch, cfg, show, down=False, served=(), fault=None, kids=False):
    """Plex server plex1: ``show`` in TV; a same-named film with an upload in Movies."""
    searched = []
    film = _Show(OWN, _key(b"film poster"))
    # The poster files Plex serves, any other a 404; ``fault``: raised, or a status.
    files = {f"/library/101/file?url={_key(data)}": data for data in served}

    def get(url, headers, timeout):
        if isinstance(fault, Exception):
            raise fault
        found = files.get(url)
        status = fault or (404 if found is None else 200)

        def raise_for_status():
            if status != 200:
                raise requests.HTTPError(f"{status} Error: {url}")

        body = b"Error" if status != 200 else found
        return SimpleNamespace(
            content=body, status_code=status, raise_for_status=raise_for_status
        )

    class Server:
        version = "1.0"
        _session = SimpleNamespace(get=get)
        _timeout = 30
        url = staticmethod(lambda key: key)
        _headers = staticmethod(lambda: {"X-Plex-Token": "x"})

        def __init__(self, url, token):
            if down:
                raise ConnectionError("Plex is down")
            tv = SimpleNamespace(title="TV", type="show", search=self._search)
            films = SimpleNamespace(
                title="Movies", type="movie", search=lambda **k: [film]
            )
            libraries = {"TV": tv, "Movies": films}
            if kids:  # a library Plex lists but cannot open
                libraries["Kids"] = SimpleNamespace(title="Kids", type="show")

            def section(title):
                if title == "Kids":
                    raise ConnectionError("Plex dropped the request")
                return libraries[title]

            self.library = SimpleNamespace(
                sections=lambda: list(libraries.values()), section=section
            )

        @staticmethod
        def _search(**kw):
            searched.append(kw["title"])
            return [show] if show and kw["title"] == "The Agency" else []

        @staticmethod
        def fetchItem(key):
            if show is None or key != show.ratingKey:
                raise NotFound("gone")
            return show

    cfg.instances.plex["plex1"] = InstanceDetail(url="http://127.0.0.1:32400", api="x")
    monkeypatch.setattr("backend.util.plex.PlexServer", Server)
    return searched


def _old_run(m):
    """A run as the parser before cards were left out: it staged the card."""
    with pytest.MonkeyPatch.context() as old_parser:
        old_parser.setattr(constants, "episode_card_regex", re.compile("(?!)"))
        old_parser.setattr(constants, "KIND_FOLDERS", {})
        m.run()


def _row(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        return db.media.execute_query(
            "SELECT renamed_file, staged_source, original_file FROM media_cache",
            fetch_one=True,
        )


def _kept(m):
    [warning] = [w for w in m.logger.messages["warning"] if "next run" in w]
    return warning


def _locked(disk, staged):
    """The asset folder refuses to give up ``staged``, on a volume of its own."""
    remove, replace = os.remove, os.replace

    def refused(path, *a, **k):
        if str(path) == str(staged):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        remove(path, *a, **k)

    def across_volumes(src, dst, *a, **k):
        if str(src) == str(staged):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        replace(src, dst, *a, **k)

    disk.setattr(os, "remove", refused)
    disk.setattr(os, "replace", across_volumes)


def _cards_line(m):
    return next(line for line in _run_summary(m) if line.startswith("Episode cards"))


def _card_staged(tmp_path, monkeypatch, action="copy", instances=1):
    m, staged, cfg = _show_run(tmp_path, monkeypatch, {"Artwork": {CARD: b"card"}})
    cfg.poster_renamerr.action_type = action
    if instances == 2:
        with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
            show = dict(
                db.media.execute_query("SELECT * FROM media_cache", fetch_one=True)
            )
            del show["id"]
            db.media.upsert(show, "show", "sonarr", "sonarr2")
        cfg.poster_renamerr.instances = ["sonarr1", "sonarr2"]
    _old_run(m)
    assert staged.read_bytes() == b"card"
    return m, staged, cfg


def test_the_card_leaves_the_asset_folder_and_plex_shows_its_own(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show)
    told = _notified(monkeypatch)

    m.run()

    assert told[0]["other_work"] == ["Episode cards: 1 cleared, 1 Plex poster reset"]
    assert (show.selected(), show.locked) == (OWN, False)
    assert not staged.exists()
    assert (tmp_path / "Artwork" / CARD).read_bytes() == b"card"
    assert dict(_row(tmp_path)) == {
        "renamed_file": None,
        "staged_source": None,
        "original_file": None,
    }
    assert _cards_line(m) == "Episode cards    : 1 cleared, 1 Plex poster reset"


def test_a_card_two_instances_share_goes_with_the_last_of_them(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch, instances=2)
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))

    m.run()

    assert not staged.exists()
    assert _cards_line(m) == "Episode cards    : 2 cleared, 1 Plex poster reset"


def test_a_second_run_finds_nothing_left(tmp_path, monkeypatch):
    m, _staged, cfg = _card_staged(tmp_path, monkeypatch)
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))
    m.run()

    m.run()

    assert not any(line.startswith("Episode cards") for line in _run_summary(m))


def test_under_move_the_card_goes_back_where_it_came_from(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch, action="move")
    home = tmp_path / "Artwork" / CARD
    assert not home.exists()
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert (home.read_bytes(), show.selected()) == (b"card", OWN)
    assert not staged.exists()


def test_under_move_a_card_whose_folder_is_gone_is_removed(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch, action="move")
    (tmp_path / "Artwork" / "cards").rmdir()
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))

    m.run()

    assert not staged.exists()
    assert _cards_line(m) == "Episode cards    : 1 cleared, 1 Plex poster reset"


def test_a_move_home_cut_short_leaves_no_part_file_and_runs_again(
    tmp_path, monkeypatch
):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch, action="move")
    home = tmp_path / "Artwork" / CARD
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))
    replace, copy = os.replace, shutil.copyfileobj

    def across_volumes(src, dst):
        if src == str(staged):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        replace(src, dst)

    def disk_full(fsrc, fdst):
        if os.path.dirname(fdst.name) == str(home.parent):
            fdst.write(fsrc.read(2))
            raise OSError(errno.ENOSPC, "No space left on device")
        copy(fsrc, fdst)

    with monkeypatch.context() as disk:
        disk.setattr(os, "replace", across_volumes)
        disk.setattr(shutil, "copyfileobj", disk_full)
        m.run()

    assert (home.exists(), staged.read_bytes()) == (False, b"card")
    assert "1 not removed, see the log" in _cards_line(m)

    m.run()

    assert (home.read_bytes(), staged.exists()) == (b"card", False)


def test_a_card_home_whose_asset_copy_stays_is_removed_next_run(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch, action="move")
    home = tmp_path / "Artwork" / CARD
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))
    with monkeypatch.context() as disk:
        _locked(disk, staged)
        m.run()

    assert (home.read_bytes(), staged.read_bytes()) == (b"card", b"card")
    assert _row(tmp_path)["renamed_file"] == str(staged)

    m.run()

    assert (home.read_bytes(), staged.exists()) == (b"card", False)


def test_with_borders_under_move_a_card_deleted_at_its_source_stays_gone(
    tmp_path, monkeypatch
):
    card = _solid_jpeg((0, 255, 0))
    m, staged, cfg = _show_run(tmp_path, monkeypatch, {"Artwork": {CARD: card}})
    cfg.poster_renamerr.action_type = "move"
    cfg.poster_renamerr.run_border_replacerr = True
    cfg.border_replacerr.border_workers = 1
    _old_run(m)
    home = tmp_path / "Artwork" / CARD
    home.unlink()
    _plex(monkeypatch, cfg, _Show(OWN, _key(staged.read_bytes())))

    m.run()

    assert not (home.exists() or staged.exists())


def test_under_copy_a_card_deleted_at_its_source_is_not_brought_back(
    tmp_path, monkeypatch
):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    home = tmp_path / "Artwork" / CARD
    home.unlink()
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))

    m.run()

    assert not (home.exists() or staged.exists())


def test_under_move_a_file_now_at_its_old_place_stays(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch, action="move")
    home = tmp_path / "Artwork" / CARD
    home.write_bytes(b"newer card")
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))

    m.run()

    assert home.read_bytes() == b"newer card"
    assert not staged.exists()


def test_another_upload_stays_and_the_show_is_named(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card with an overlay"))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert show.selected() == _key(b"card with an overlay")
    assert not staged.exists()
    [warning] = [w for w in m.logger.messages["warning"] if "episode card" in w]
    assert warning.endswith("Edit > Poster): The Agency (an upload still shown)")
    assert _cards_line(m) == (
        "Episode cards    : 1 cleared, 0 Plex posters reset, 1 show to check in Plex"
    )


def test_plex_already_on_its_own_poster_is_left_as_it_is(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(_key(b"card"), OWN)
    _plex(monkeypatch, cfg, show)

    m.run()

    assert (show.selected(), show.locked, staged.exists()) == (OWN, True, False)
    assert _cards_line(m) == "Episode cards    : 1 cleared, 0 Plex posters reset"


def test_plex_with_only_uploads_is_left_to_the_user(tmp_path, monkeypatch):
    m, _staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(_key(b"other"), _key(b"card"))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert show.selected() == _key(b"card")
    assert "1 show to check in Plex" in _cards_line(m)
    [warning] = [w for w in m.logger.messages["warning"] if "episode card" in w]
    assert warning.endswith("The Agency (an upload still shown)")


@pytest.mark.parametrize(
    "plex, why", [(True, "not found in Plex"), (False, "no Plex server on in CHUB")]
)
def test_a_show_no_plex_server_holds_is_named(tmp_path, monkeypatch, plex, why):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    if plex:
        _plex(monkeypatch, cfg, None)

    m.run()

    assert not staged.exists()
    [warning] = [w for w in m.logger.messages["warning"] if "episode card" in w]
    assert f"The Agency ({why}" in warning


@pytest.mark.parametrize(
    "off", [{"enabled": False}, {"enabled_libraries": []}], ids=["off", "opted-out"]
)
@pytest.mark.parametrize("down", [False, True], ids=["up", "down"])
def test_a_server_turned_off_in_chub_is_left_alone(tmp_path, monkeypatch, off, down):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show, down=down)
    for field, value in off.items():
        setattr(cfg.instances.plex["plex1"], field, value)

    m.run()

    assert (show.selected(), staged.exists()) == (_key(b"card"), False)
    [warning] = [w for w in m.logger.messages["warning"] if "episode card" in w]
    assert "The Agency (no Plex server on in CHUB)" in warning


@pytest.mark.parametrize(
    "libraries, reset", [(["Movies", " tv"], True), (["Movies"], False)]
)
def test_the_live_search_keeps_to_the_libraries_opted_in(
    tmp_path, monkeypatch, libraries, reset
):
    m, _staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    searched = _plex(monkeypatch, cfg, show)
    cfg.instances.plex["plex1"].enabled_libraries = libraries

    m.run()

    assert (show.selected() == OWN, searched == ["The Agency"]) == (reset, reset)


@pytest.mark.parametrize(
    "fault", [requests.Timeout("read timed out"), 500], ids=["timeout", "500"]
)
def test_a_poster_plex_fails_to_serve_waits_a_run(tmp_path, monkeypatch, fault):
    m, cfg, bordered = _bordered(tmp_path, monkeypatch)
    show = _Show(OWN, _key(bordered))
    _plex(monkeypatch, cfg, show, served=[bordered], fault=fault)

    m.run()

    assert show.selected() == _key(bordered)
    assert _row(tmp_path)["staged_source"] == str(tmp_path / "Artwork" / CARD)
    assert "1 waiting for Plex" in _cards_line(m)
    assert _kept(m) == (
        "1 episode card kept for the next run:"
        " Plex could not read the posters of The Agency on 'plex1'"
    )


def test_a_fault_in_the_card_pass_skips_only_that_line(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))

    def fault(self, rows):
        raise RuntimeError("database is locked")

    monkeypatch.setattr("backend.modules.card_leftovers.CardLeftovers.run", fault)

    m.run()

    assert _run_summary(m)[-3:] == [
        "Episode cards    : ❌ skipped (database is locked), see the log",
        "Asset renamerr   : 0 logos applied",
        "Result           : ⚠ finished, with failures above",
    ]
    assert staged.read_bytes() == b"card"


def test_a_show_with_no_poster_selected_is_named(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    show.shown[-1].selected = False
    _plex(monkeypatch, cfg, show)

    m.run()

    assert (any(p.selected for p in show.shown), show.locked) == (False, True)
    assert not staged.exists()
    [warning] = [w for w in m.logger.messages["warning"] if "episode card" in w]
    assert warning.endswith("The Agency (no poster selected in Plex)")
    assert "1 show to check in Plex" in _cards_line(m)


def test_plex_down_keeps_the_card_until_a_run_reaches_it(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    _plex(monkeypatch, cfg, None, down=True)

    m.run()

    assert staged.read_bytes() == b"card"
    assert _row(tmp_path)["staged_source"] == str(tmp_path / "Artwork" / CARD)
    assert _cards_line(m) == (
        "Episode cards    : ❌ 0 cleared, 0 Plex posters reset, 1 waiting for Plex"
    )
    assert _kept(m) == (
        "1 episode card kept for the next run: Plex server 'plex1' could not be read"
    )
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert (show.selected(), staged.exists()) == (OWN, False)


def test_a_poster_list_plex_cannot_give_keeps_the_card(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    show.posters = lambda: (_ for _ in ()).throw(ConnectionError("timed out"))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert staged.read_bytes() == b"card"
    assert "1 waiting for Plex" in _cards_line(m)
    assert _kept(m) == (
        "1 episode card kept for the next run:"
        " Plex could not read the posters of The Agency on 'plex1'"
    )


def test_a_dry_run_names_a_card_file_it_would_leave(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    _apply_through(tmp_path, monkeypatch, cfg, "plex", "kometa")
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))
    cfg.poster_renamerr.dry_run = True

    m.run()

    assert _row(tmp_path)["renamed_file"] == str(staged)
    assert _cards_line(m) == (
        "Episode cards    : [DRY RUN] 0 cleared, 1 Plex poster reset,"
        " 1 file left in place, see the log"
    )


@pytest.mark.parametrize("opted_in", [True, False], ids=["opted-in", "opted-out"])
def test_a_library_plex_cannot_open_holds_the_card_if_opted_in(
    tmp_path, monkeypatch, opted_in
):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")), kids=True)
    libraries = ["TV", "Movies"] + (["Kids"] if opted_in else [])
    cfg.instances.plex["plex1"].enabled_libraries = libraries

    m.run()

    assert staged.exists() == opted_in
    expected = "1 waiting for Plex" if opted_in else "1 Plex poster reset"
    assert expected in _cards_line(m)


def test_a_dry_run_changes_nothing_and_says_what_it_would(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show)
    cfg.poster_renamerr.dry_run = True
    told = _notified(monkeypatch)

    m.run()

    assert told[0]["other_work"] == []
    assert (show.selected(), show.locked) == (_key(b"card"), True)
    assert staged.read_bytes() == b"card"
    assert _row(tmp_path)["renamed_file"] == str(staged)
    assert _cards_line(m) == (
        "Episode cards    : [DRY RUN] 1 cleared, 1 Plex poster reset"
    )


def test_a_picked_card_stays(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show)
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query("UPDATE media_cache SET user_confirmed = 1")

    m.run()

    assert (show.selected(), staged.read_bytes()) == (_key(b"card"), b"card")


def test_the_plex_snapshot_finds_the_show_by_its_key(tmp_path, monkeypatch):
    m, _staged, cfg = _card_staged(tmp_path, monkeypatch)
    show = _Show(OWN, _key(b"card"))
    _apply_through(tmp_path, monkeypatch, cfg, "kometa", "kometa")  # snapshot: key 101
    searched = _plex(monkeypatch, cfg, show)

    m.run()

    assert (show.selected(), searched) == (OWN, [])


def test_on_the_plex_path_a_bordered_upload_is_proven_by_its_bytes(
    tmp_path, monkeypatch
):
    card = _solid_jpeg((0, 255, 0))
    m, cfg, bordered = _bordered(tmp_path, monkeypatch)
    assert bordered != card
    show = _Show(OWN, _key(bordered))
    _plex(monkeypatch, cfg, show, served=[bordered])

    m.run()

    assert show.selected() == OWN
    assert _cards_line(m) == "Episode cards    : 1 cleared, 1 Plex poster reset"


def _bordered(tmp_path, monkeypatch):
    """A card staged before v2.59.0 and uploaded bordered on the Plex path."""
    card = _solid_jpeg((0, 255, 0))
    m, _staged, cfg = _show_run(tmp_path, monkeypatch, {"Artwork": {CARD: card}})
    cfg.poster_renamerr.run_border_replacerr = True
    cfg.border_replacerr.border_workers = 1
    cfg.border_replacerr.border_colors = ["#0000FF"]
    uploads = _apply_through(tmp_path, monkeypatch, cfg, "plex", "kometa")
    _old_run(m)
    return m, cfg, uploads[0][1]


def test_a_poster_plex_will_not_serve_is_left_to_check(tmp_path, monkeypatch):
    m, cfg, bordered = _bordered(tmp_path, monkeypatch)
    show = _Show(OWN, _key(bordered))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert show.selected() == _key(bordered)
    assert _cards_line(m) == (
        "Episode cards    : 1 cleared, 0 Plex posters reset, 1 show to check in Plex"
    )


def test_a_real_poster_chub_uploaded_before_the_card_stays(tmp_path, monkeypatch):
    m, cfg, _bordered_card = _bordered(tmp_path, monkeypatch)
    real = _solid_jpeg((255, 0, 0))
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.media.execute_query(
            "UPDATE media_cache SET file_hash = ?, source_file_hash = ?",
            (hashlib.sha256(real).hexdigest(), hashlib.sha256(b"real src").hexdigest()),
        )
    show = _Show(OWN, _key(real))
    _plex(monkeypatch, cfg, show, served=[real])

    m.run()

    assert show.selected() == _key(real)
    assert "1 show to check in Plex" in _cards_line(m)


def test_a_card_left_in_the_kometa_folder_after_a_switch_is_named(
    tmp_path, monkeypatch
):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    _apply_through(tmp_path, monkeypatch, cfg, "plex", "kometa")
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert (show.selected(), staged.read_bytes()) == (OWN, b"card")
    assert _row(tmp_path)["staged_source"] is None
    assert _cards_line(m) == (
        "Episode cards    : 0 cleared, 1 Plex poster reset,"
        " 1 file left in place, see the log"
    )
    [warning] = [w for w in m.logger.messages["warning"] if "does not write" in w]
    source = tmp_path / "Artwork" / CARD
    assert warning.endswith(f"reads that folder: {staged} (came from {source})")


def test_on_the_plex_path_the_card_source_proves_the_upload(tmp_path, monkeypatch):
    m, _staged, cfg = _show_run(tmp_path, monkeypatch, {"Artwork": {CARD: b"card"}})
    uploads = _apply_through(tmp_path, monkeypatch, cfg, "plex", "kometa")
    _old_run(m)
    assert uploads[0] == ("poster", b"card")
    show = _Show(OWN, _key(b"card"))
    _plex(monkeypatch, cfg, show)

    m.run()

    assert show.selected() == OWN
    assert (tmp_path / "Artwork" / CARD).read_bytes() == b"card"
    assert _row(tmp_path)["staged_source"] is None


def test_a_card_that_cannot_be_removed_stays_recorded(tmp_path, monkeypatch):
    m, staged, cfg = _card_staged(tmp_path, monkeypatch)
    _plex(monkeypatch, cfg, _Show(OWN, _key(b"card")))
    with monkeypatch.context() as disk:
        _locked(disk, staged)
        m.run()

    assert (_row(tmp_path)["renamed_file"], staged.exists()) == (str(staged), True)
    assert _cards_line(m) == (
        "Episode cards    : ❌ 0 cleared, 1 Plex poster reset,"
        " 1 not removed, see the log"
    )


@pytest.mark.parametrize(
    "row, left",
    [
        ({"asset_type": "show"}, True),
        ({"asset_type": "collection"}, False),
        ({"asset_type": "show", "matched": 1}, False),
        ({"asset_type": "show", "user_confirmed": 1}, False),
        (
            {"asset_type": "show", "staged_source": "/drives/Solen/The Agency.jpg"},
            False,
        ),
    ],
)
def test_only_an_unmatched_show_staged_from_a_card_is_left_over(row, left):
    row = {"staged_source": f"/drives/Artwork/{CARD}", **row}

    found = leftover_cards([row])

    assert found == ([row] if left else [])
