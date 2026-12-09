"""Renameinatorr's Discord report: renames and problems listed, held and blocked folders counted."""

from types import SimpleNamespace

from backend.util.notification_formatting import format_for_discord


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


def _fields(data, stopped=None):
    output = {"sonarr": {"server_name": "Sonarr", "data": data, "stopped": stopped}}
    embeds, ok = format_for_discord(
        SimpleNamespace(module_name="renameinatorr"), output
    )
    assert ok is True
    return [field for embed in embeds.values() for field in embed]


def _named(fields, name):
    return [f["value"] for f in fields if f["name"] == name]


def test_held_and_blocked_folders_are_counted_not_listed():
    fields = _fields(
        [
            _item("Held Show", held="the new name drops the year 2011"),
            _item("Blocked Show", blocked="a folder with that name already exists"),
        ]
    )

    (summary,) = _named(fields, "Summary")
    assert "1 folder rename(s) held" in summary
    assert "1 folder(s) not renamed" in summary
    assert "Held Show" not in summary and "Blocked Show" not in summary
    assert _named(fields, "Renamed") == []


def test_problems_and_a_stop_are_reported():
    fields = _fields(
        [
            _item(
                "Broken Show",
                problems=["1 file(s) went missing, so it wasn't refreshed"],
            )
        ],
        stopped="some renamed items' files need checking (see their problems)",
    )

    (summary,) = _named(fields, "Summary")
    (problems,) = _named(fields, "Problems")
    assert "Stopped on Sonarr" in summary
    assert "Broken Show (2011)" in problems
    assert "went missing" in problems


def test_renames_are_still_listed():
    fields = _fields(
        [_item("Show", new_path_name="Show (2011)", file_info={"a.mkv": "A.mkv"})]
    )

    (renamed,) = _named(fields, "Renamed")
    assert "Show -> Show (2011)" in renamed
    assert "A.mkv" in renamed
    assert _named(fields, "Summary") == []


def test_renames_are_listed_without_their_season_folder():
    renamed = {f"Season 0{n}/a.mkv": f"Season 0{n}/A.mkv" for n in (1, 2)}

    (listed,) = _named(_fields([_item("Show", file_info=renamed)]), "Renamed")

    assert "Season" not in listed
    assert listed.count("a.mkv") == 2 and listed.count("A.mkv") == 2


def test_one_show_renamed_in_two_instances_counts_as_two_items():
    output = {
        server: {
            "server_name": server,
            "data": [_item("Show", file_info={"a.mkv": new})],
            "stopped": None,
        }
        for server, new in (("Sonarr", "A.mkv"), ("Sonarr 4K", "A 4K.mkv"))
    }
    embeds, ok = format_for_discord(
        SimpleNamespace(module_name="renameinatorr"), output
    )

    (renamed,) = _named([f for embed in embeds.values() for f in embed], "Renamed")
    assert ok is True
    assert "2 items renamed" in renamed
    assert renamed.count("Show (2011)") == 2


def test_a_quiet_run_sends_nothing():
    fields = _fields([_item("Show")])

    assert fields == []


def test_held_file_renames_are_counted_with_the_naming_format_hint():
    held_files = {
        "a.mkv": {"new": "A.mkv", "changes": ["group ASW -> Kitsune"]},
        "b.mkv": {"new": "B.mkv", "changes": ["episode S01E04 -> S01E05"]},
    }
    fields = _fields(
        [
            _item("Show", held_files=held_files),
            _item(
                "Moving Show",
                held="1 file rename(s) would change more than the title",
                held_files={"c.mkv": held_files["a.mkv"]},
            ),
        ]
    )

    (summary,) = _named(fields, "Summary")
    assert "3 file rename(s) held: they change more than the title" in summary
    assert (
        "If your naming format changed, they may be fine: "
        "turn off Hold Changed Files, and Renameinatorr renames them when it next "
        "reaches them."
    ) in summary
    assert "1 folder rename(s) held" in summary
    assert "or a file rename would change more than the title" in summary
    assert "a.mkv" not in summary and "Moving Show" not in summary
    assert _named(fields, "Renamed") == []
