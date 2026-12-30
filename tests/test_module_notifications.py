"""Pins the other modules' Discord messages: what a reader sees, and the bar's colour."""

import pytest

from backend.modules.nohl import Nohl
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
    return {"scanned": scanned, "resolved": resolved, "summary": Nohl.build_summary(scanned, resolved)}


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


@pytest.mark.parametrize("dry_run, did, color", [(False, "cleared", GREEN), (True, "would be cleared", None)])
def test_plex_maintenance(tmp_path, monkeypatch, dry_run, did, color):
    _make_cache(tmp_path, n_files=2, size=512)
    module = make_module(plex_path=str(tmp_path), dry_run=dry_run)
    module.full_config, module.logger.log_outro = None, lambda: None
    sent = []
    monkeypatch.setattr(
        "backend.modules.plex_maintenance.NotificationManager",
        lambda *_a, **_k: type("Manager", (), {"send_notification": staticmethod(sent.append)}),
    )

    module.run()

    [part] = message_parts("plex_maintenance", sent[0])
    assert (part["description"], part.get("color")) == (f"PhotoTranscoder: 2 files {did} (1.0 KB)", color)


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


def test_many_lists_are_told_by_their_headings_only():
    rows = [{"title": f"Film {i}", "year": 2000, "add_remove": {f"label {i}": "add"}} for i in range(9)]
    [(heading, text)] = discord_text("labelarr", rows).items()
    assert heading == "Titles: see the server log"
    assert text.splitlines() == [f"• label {i}: added to 1 item" for i in range(9)]


def test_a_text_over_discords_limit_is_cut():
    item = {"source_dirs": ["x" * 300], "error": "e" * 300}
    [part] = message_parts("jduparr", [item] * 20)
    assert len(part["description"]) == DESCRIPTION_LIMIT


def _tags(failed=False, unread=0):
    return {"Films": {"changes": [{"tally": "1 movie", "titles": ["Dune"], "failed": failed}], "unread": unread}}


def _rename(**item):
    return {"radarr": {"server_name": "Films", "data": [{"title": "Dune", "year": 2021, **item}]}}


def _cleaned(mode, unlisted=0):
    return {"mode": mode, "elapsed": 3, "bloat": {"count": 1, "size_human": "1 KB", "mode": mode, "unlisted": unlisted}}


@pytest.mark.parametrize("module, output, color", [
    ("tagarr", _tags(), GREEN),
    ("tagarr", _tags(failed=True), RED),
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


@pytest.mark.parametrize("dry_run, verb, color", [(False, "deleted", GREEN), (True, "would be deleted", None)])
def test_health_checkarr_says_whether_it_deleted(dry_run, verb, color):
    row = {"title": "Dune", "year": 2021, "instance_name": "Films", "dry_run": dry_run}
    [part] = message_parts("health_checkarr", [row])
    assert part["description"] == "No longer listed on TMDB or TVDB."
    assert part["fields"] == [{"name": f"Films: 1 {verb}", "value": "• Dune (2021)"}]
    assert part.get("color") == color


@pytest.mark.parametrize("module, output", [
    ("renameinatorr", {"radarr": {"server_name": "Films", "data": [{"title": "Dune", "year": 2021}]}}),
    ("tagarr", {"Films": {"changes": [], "unread": 0}}),
    ("queue_cleanarr", {"Films": []}),
    ("health_checkarr", []),
])
def test_a_run_with_nothing_to_tell_sends_nothing(module, output):
    assert message_parts(module, output) == []
