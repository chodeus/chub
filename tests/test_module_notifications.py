"""Pins the other modules' Discord messages: what a reader sees, and the bar's colour."""

import logging
import os
from types import SimpleNamespace

import pytest

from backend.modules.nohl import Nohl
from backend.modules.plex_maintenance import PlexMaintenance
from backend.util.notification import DEFAULT_COLOR, NotificationManager
from backend.util.notification_embeds import DESCRIPTION_LIMIT, GREEN, RED
from backend.util.notification_formatting import message_parts
from tests.conftest import discord_text
from tests.test_plex_maintenance import _make_cache, make_module


def _borders(**counts):
    return {"processed": 9, "skipped": 0, "replaced": 0, "removed": 0, "failed": 0,
            "active_holiday": None, **counts}


@pytest.mark.parametrize("output, text, color", [
    (_borders(replaced=3, active_holiday="Christmas"), "3 borders replaced\nHoliday: Christmas", GREEN),
    (_borders(removed=1), "1 border removed", GREEN),
    (_borders(removed=4, failed=2), "4 borders removed\n2 posters failed: see the server log", RED),
])
def test_border_replacerr(output, text, color):
    [part] = message_parts("border_replacerr", output)
    assert (part["description"], part["fields"], part["color"]) == (text, [], color)


def _nohl(movies=(), series=(), searched=()):
    scanned = {"/media": {"movies": list(movies), "series": list(series)}}
    resolved = {"radarr": {"instance_type": "radarr", "data": {"search_media": list(searched)}}}
    summary = Nohl.build_summary(scanned, resolved, {"movies": [], "series": []})
    return {"scanned": scanned, "resolved": resolved, "summary": summary}


@pytest.mark.parametrize("found, text, color", [
    ({}, "All scanned files are hardlinked.", None),
    ({"movies": [{"title": "Dune", "year": 2021, "nohl": ["a.mkv", "b.mkv"]}],
      "series": [{"title": "Lost", "season_info": [{"season_number": 1, "nohl": ["c.mkv"]}]}]},
     "Movies: 1 title with 2 files not hardlinked\nShows: 1 title with 1 file not hardlinked", None),
    ({"movies": [{"title": "Dune", "year": 2021, "nohl": ["a.mkv"]}], "searched": [{"title": "Dune"}]},
     "Movies: 1 title with 1 file not hardlinked\nSearched: 1 movie", GREEN),
])
def test_nohl(found, text, color):
    [part] = message_parts("nohl", _nohl(**found))
    assert (part["description"], part.get("color")) == (text, color)


def _maintained(monkeypatch, tmp_path, **settings):
    """The message part of a Plex Maintenance run that finds two cached files."""
    _make_cache(tmp_path, n_files=2, size=512)
    module = make_module(plex_path=str(tmp_path))
    vars(module.config).update(settings)
    module.full_config, module.logger.log_outro = None, lambda: None
    sent = []
    monkeypatch.setattr(
        "backend.modules.plex_maintenance.NotificationManager",
        lambda *_a, **_k: type("Manager", (), {"send_notification": staticmethod(sent.append)}),
    )

    module.run()
    [part] = message_parts("plex_maintenance", sent[0])
    return part


@pytest.mark.parametrize("dry_run, did", [(False, "cleared"), (True, "would be cleared")])
def test_plex_maintenance(tmp_path, monkeypatch, dry_run, did):
    part = _maintained(monkeypatch, tmp_path, dry_run=dry_run)
    assert (part["description"], part["color"]) == (f"PhotoTranscoder: 2 files {did} (1.0 KB)", GREEN)


def test_plex_maintenance_says_which_tasks_plex_did_not_answer_for(tmp_path, monkeypatch):
    monkeypatch.setattr(PlexMaintenance, "_server_turned_off", lambda _self: False)
    monkeypatch.setattr(PlexMaintenance, "_get_plex_server", lambda _self: None)
    part = _maintained(monkeypatch, tmp_path, empty_trash=True, optimize_db=True)
    assert part["description"].splitlines() == [
        "PhotoTranscoder: 2 files cleared (1.0 KB)", "Not run: Empty Trash, Optimize DB, see the server log",
    ]
    assert part["color"] == RED


def test_plex_maintenance_counts_the_files_it_could_not_clear(tmp_path, monkeypatch):
    remove = os.remove

    def refuse_one(path):
        if path.endswith("0.jpg"):
            raise PermissionError(path)
        remove(path)

    monkeypatch.setattr("backend.modules.plex_maintenance.os.remove", refuse_one)
    part = _maintained(monkeypatch, tmp_path)
    assert part["description"].splitlines() == [
        "PhotoTranscoder: 1 file cleared (512.0 B)",
        "PhotoTranscoder: 1 file could not be cleared, see the server log",
    ]
    assert part["color"] == RED


def test_a_failed_plex_task_is_named_and_its_reason_stays_in_the_log():
    tasks = {"Empty Trash": "success", "Optimize DB": "failed: http://plex:32400/library/optimize"}
    [part] = message_parts("plex_maintenance", {"maintenance": tasks, "dry_run": False})
    assert part["description"] == "Empty Trash: done\nOptimize DB: failed, see the server log"
    assert part["color"] == RED


def test_labels_are_listed_by_what_happened_to_them():
    rows = [
        {"title": "Dune", "year": 2021, "add_remove": {"kids": "add", "new": "remove"}},
        {"title": "Cars", "year": 2006, "add_remove": {"kids": "add"}},
    ]
    assert discord_text("labelarr", rows) == {
        "kids: added to 2 items": "• Dune (2021)\n• Cars (2006)",
        "new: removed from 1 item": "• Dune (2021)",
    }


def test_the_label_writes_that_failed_are_counted():
    rows = [{"title": "Dune", "year": 2021, "add_remove": {"kids": "add"}}, {"add_remove": {}, "failed": True}]
    [part] = message_parts("labelarr", rows)
    assert part["description"] == "1 item could not be changed: see the server log"
    assert [field["name"] for field in part["fields"]] == ["kids: added to 1 item"]
    assert part["color"] == RED


def test_many_lists_are_told_by_their_headings_only():
    rows = [{"title": f"Film {i}", "year": 2000, "add_remove": {f"label {i}": "add"}} for i in range(9)]
    [(heading, text)] = discord_text("labelarr", rows).items()
    assert heading == "Titles: see the server log"
    assert text.splitlines() == [f"• label {i}: added to 1 item" for i in range(9)]


def test_a_text_over_discords_limit_is_cut():
    item = {"source_dirs": ["x" * 300], "error": "e" * 300}
    [part] = message_parts("jduparr", [item] * 20)
    assert len(part["description"]) == DESCRIPTION_LIMIT


def _tags(incomplete=False, unread=0):
    change = {"tally": "1 movie", "titles": ["Dune"]}
    return {"Films": {"changes": [change], "unread": unread, "incomplete": incomplete}}


def _rename(**item):
    return {"radarr": {"server_name": "Films", "data": [{"title": "Dune", "year": 2021, **item}]}}


def _cleaned(mode, unlisted=0):
    return {"mode": mode, "elapsed": 3, "bloat": {"count": 1, "size_human": "1 KB", "mode": mode, "unlisted": unlisted}}


@pytest.mark.parametrize("module, output, color", [
    ("tagarr", _tags(), GREEN),
    ("tagarr", _tags(incomplete=True), RED),
    ("tagarr", _tags(unread=1), RED),
    ("renameinatorr", _rename(new_path_name="Dune (2021)"), GREEN),
    ("renameinatorr", _rename(problems=["Radarr did not answer"]), RED),
    ("renameinatorr", _rename(held=True), None),
    ("poster_cleanarr", _cleaned("report"), None),
    ("poster_cleanarr", _cleaned("move"), GREEN),
    ("poster_cleanarr", _cleaned("remove", unlisted=1), RED),
])
def test_the_bar_is_green_for_a_change_and_red_only_for_a_failure(module, output, color):
    assert [part.get("color") for part in message_parts(module, output)] == [color]


@pytest.mark.parametrize("dry_run, verb", [(False, "deleted"), (True, "would be deleted")])
def test_health_checkarr_says_whether_it_deleted(dry_run, verb):
    row = {"title": "Dune", "year": 2021, "instance_name": "Films", "dry_run": dry_run}
    [part] = message_parts("health_checkarr", [row])
    assert part["description"] == "No longer listed on TMDB or TVDB."
    assert part["fields"] == [{"name": f"Films: 1 {verb}", "value": "• Dune (2021)"}]


@pytest.mark.parametrize("method, settings", [("discord", {}), ("notifiarr", {"channel_id": 1})])
@pytest.mark.parametrize("dry_run, unread, color", [
    (False, 0, GREEN), (True, 0, DEFAULT_COLOR), (True, 1, RED),
])
def test_a_dry_run_is_marked_and_never_green(monkeypatch, method, settings, dry_run, unread, color):
    destination = {
        "id": "d", "method": method, "enabled": True, "modules": ["tagarr"],
        "events": {"success": True}, "config": {"webhook": "https://example.com/hook", **settings},
    }
    config = SimpleNamespace(
        tagarr=SimpleNamespace(dry_run=dry_run), notifications={"destinations": [destination]}
    )
    posted = []
    monkeypatch.setattr(
        NotificationManager, "safe_post",
        lambda _self, _url, payload: posted.append(payload) or SimpleNamespace(status_code=204),
    )

    logger = logging.getLogger("chub.notification")
    NotificationManager(config, logger, "tagarr").send_notification(_tags(unread=unread))

    [payload] = posted
    if method == "discord":
        marked, shown = "Dry Run" in payload.get("content", ""), payload["embeds"][0]["color"]
    else:
        marked = "(dry run)" in payload["discord"]["text"]["title"]
        shown = int(payload["discord"]["color"], 16)
    assert (marked, shown) == (dry_run, color)


@pytest.mark.parametrize("module, output", [
    ("renameinatorr", {"radarr": {"server_name": "Films", "data": [{"title": "Dune", "year": 2021}]}}),
    ("tagarr", {"Films": {"changes": [], "unread": 0, "incomplete": False}}),
    ("queue_cleanarr", {"Films": []}),
    ("health_checkarr", []),
])
def test_a_run_with_nothing_to_tell_sends_nothing(module, output):
    assert message_parts(module, output) == []
