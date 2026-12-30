"""Renameinatorr's Discord report: renames and problems listed, held and blocked folders counted."""

from backend.util.constants import NOTIFICATION_ITEM_CAP
from tests.conftest import discord_text


def _item(title, **fields):
    item = {
        "title": title,
        "year": 2011,
        "path_name": title,
        "new_path_name": None,
        "file_info": {},
        "held": None,
        "blocked": None,
        "problems": [],
    }
    item.update(fields)
    return item


def _told(data, stopped=None):
    return discord_text(
        "renameinatorr", {"sonarr": {"server_name": "Sonarr", "data": data, "stopped": stopped}}
    )


def test_held_and_blocked_folders_are_counted_not_listed():
    told = _told(
        [
            _item("Held Show", held="the new name drops the year 2011"),
            _item("Blocked Show", blocked="a folder with that name already exists"),
        ]
    )

    [summary] = told.values()
    assert "1 folder rename held: the new name would drop a year" in summary
    assert "or a file rename would change more than the title" in summary
    assert "1 folder not renamed: see the server log for why" in summary
    assert "Held Show" not in summary and "Blocked Show" not in summary


def test_problems_and_a_stop_are_reported():
    told = _told(
        [_item("Broken_Show", problems=["1 file(s) went missing, so it wasn't refreshed", "no tag"])],
        stopped="some renamed items' files need checking (see their problems)",
    )

    assert told == {
        "": "Stopped on Sonarr: some renamed items' files need checking (see their problems)",
        "Problems: 1": "• Broken\\_Show (2011): 1 file(s) went missing, so it wasn't refreshed; no tag",
    }


def test_renames_are_told_by_title_not_by_file_name():
    renames = {f"Season 0{n}/a.mkv": f"Season 0{n}/A.mkv" for n in (1, 2)}
    told = _told(
        [
            _item("Show", new_path_name="Show (2011)", file_info=renames),
            _item("Folder", new_path_name="Folder (2011)"),
            _item("File", file_info={"a.mkv": "A.mkv"}),
        ]
    )

    assert told == {
        "Renamed: 3": "• Show (2011): folder and 2 files\n• Folder (2011): folder\n• File (2011): 1 file"
    }


def test_one_show_renamed_in_two_instances_counts_as_two_items():
    run = {"data": [_item("Show", file_info={"a.mkv": "A.mkv"})], "stopped": None}
    told = discord_text(
        "renameinatorr",
        {"a": {"server_name": "Sonarr", **run}, "b": {"server_name": "Sonarr 4K", **run}},
    )

    assert told == {"Renamed: 2": "• Show (2011): 1 file\n• Show (2011): 1 file"}


def test_a_long_list_is_capped():
    told = _told([_item(f"Show {n}", new_path_name="x") for n in range(NOTIFICATION_ITEM_CAP + 7)])

    text = "\n".join(told.values())
    assert text.count("•") == NOTIFICATION_ITEM_CAP
    assert text.endswith("…and 7 more — see the server log")


def test_a_quiet_run_sends_nothing():
    assert _told([_item("Show")]) == {}


def test_held_file_renames_are_counted_with_the_naming_format_hint():
    held_files = {
        "a.mkv": {"new": "A.mkv", "changes": ["group ASW -> Kitsune"]},
        "b.mkv": {"new": "B.mkv", "changes": ["episode S01E04 -> S01E05"]},
    }
    told = _told(
        [
            _item("Show", held_files=held_files),
            _item(
                "Moving Show",
                held="1 file rename(s) would change more than the title",
                held_files={"c.mkv": held_files["a.mkv"]},
            ),
        ]
    )

    [summary] = told.values()
    assert "3 file renames held: more than the title would change" in summary
    assert (
        "If your naming format changed, they may be fine: turn off Hold Changed Files, "
        "and Renameinatorr renames them when it next reaches them."
    ) in summary
    assert "1 folder rename held" in summary
    assert "a.mkv" not in summary and "Moving Show" not in summary
