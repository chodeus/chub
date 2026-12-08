"""Folder verdicts and file outcomes renameinatorr checks before and after a rename."""

import pytest

from backend.util.arr import relative_to
from backend.util.rename_checks import (
    BLOCKED,
    HELD,
    KEEP,
    MOVE,
    check_files,
    file_changes,
    fold,
    irregular_reasons,
    parsed_parts,
    plan_folder,
    plan_folders,
    records_drifted,
    taken_paths,
    untracked,
)

ROOT = "/data/media/tv"


def _item(folder, media_id=1, root=ROOT):
    return {"media_id": media_id, "path": f"{root}/{folder}", "root_folder": root}


def _verdict(folder, expected, siblings=None, taken=None, item=None):
    item = item or _item(folder)
    siblings = {folder} if siblings is None else siblings
    return plan_folder(item, expected, taken or taken_paths([item]), siblings)


def test_a_folder_already_named_right_stays():
    assert _verdict("Show (2011)", "Show (2011)").action == KEEP


def test_a_plain_rename_moves():
    assert _verdict("Show 2011", "Show (2011)").action == MOVE


def test_a_capitals_only_rename_is_not_a_clash_with_itself():
    assert _verdict("show (2011)", "Show (2011)").action == MOVE


@pytest.mark.parametrize(
    "current, expected, reason",
    [
        ("Show (2011)", "Show", "the new name drops the year 2011"),
        (
            "Show (2011) {tvdb-12345}",
            "Show (2011)",
            "the new name drops the tvdb id 12345",
        ),
        (
            "Show (2011) [imdbid-tt01]",
            "Show (2011)",
            "the new name drops the imdb id tt01",
        ),
        ("Show (2011)", "Show (2011) {tvdb-0}", "the new name has an empty tvdb id"),
        ("Show (2011)", "Show (2011) {tmdb-}", "the new name has an empty tmdb id"),
        ("Show (2011)", "(2011)", "the new name has no title"),
    ],
)
def test_a_rename_that_loses_information_is_held(current, expected, reason):
    verdict = _verdict(current, expected)

    assert verdict.action == HELD
    assert reason in verdict.reason


def test_a_corrected_year_or_id_is_not_irregular():
    assert irregular_reasons("Show (2010) {tvdb-1}", "Show (2011) {tvdb-2}") == []


@pytest.mark.parametrize(
    "expected, why",
    [
        ("", "has no folder name"),
        ("  ", "unusable"),
        ("a/b", "unusable"),
        ("..", "unusable"),
        (None, "couldn't be read"),
    ],
)
def test_an_unusable_or_unread_name_blocks(expected, why):
    verdict = _verdict("Show", expected)

    assert verdict.action == BLOCKED
    assert why in verdict.reason


def test_a_name_another_folder_has_blocks():
    verdict = _verdict("Show", "Show (2011)", siblings={"Show", "show (2011)"})

    assert verdict.action == BLOCKED
    assert "already exists" in verdict.reason


def test_a_capitals_only_rename_onto_a_separate_folder_blocks():
    verdict = _verdict("show", "Show", siblings={"show", "Show"})

    assert verdict.action == BLOCKED


def test_a_name_another_item_uses_blocks():
    other = _item("Show (2011)", media_id=2)
    item = _item("Show")

    verdict = plan_folder(item, "Show (2011)", taken_paths([item, other]), {"Show"})

    assert verdict.action == BLOCKED
    assert "another item" in verdict.reason


def test_a_nested_folder_blocks():
    item = _item("S/Show")

    verdict = plan_folder(item, "Show (2011)", taken_paths([item]), {"S"})

    assert verdict.action == BLOCKED
    assert "subfolder" in verdict.reason


def test_a_trailing_slash_on_the_root_folder_is_not_nesting():
    item = {"media_id": 1, "path": f"{ROOT}/Show", "root_folder": ROOT + "/"}

    assert plan_folder(item, "Show (2011)", set(), {"Show"}).action == MOVE


def test_a_folder_missing_from_disk_blocks():
    verdict = _verdict("Show", "Show (2011)", siblings={"Other"})

    assert verdict.action == BLOCKED
    assert "isn't on disk" in verdict.reason


def test_an_unreadable_listing_blocks():
    item = _item("Show")

    verdict = plan_folder(item, "Show (2011)", set(), None)

    assert verdict.action == BLOCKED
    assert "couldn't be listed" in verdict.reason


def test_two_items_wanting_one_name_only_move_the_first():
    first, second = _item("Show A", 1), _item("Show B", 2)
    listings = {ROOT: {"Show A", "Show B"}}

    verdicts = plan_folders(
        [first, second], {1: "Show", 2: "Show"}, taken_paths([first, second]), listings
    )

    assert verdicts[1].action == MOVE
    assert verdicts[2].action == BLOCKED


def test_a_planned_move_claims_its_path_for_later_batches():
    item = _item("Show A")
    taken = taken_paths([item])

    plan_folders([item], {1: "Show"}, taken, {ROOT: {"Show A"}})

    assert fold(f"{ROOT}/Show") in taken


def test_relative_to_strips_the_folder_and_a_leading_slash():
    assert (
        relative_to("/music/Artist/Album/01.flac", "/music/Artist") == "Album/01.flac"
    )
    assert relative_to("Season 01/x.mkv", "/tv/Show") == "Season 01/x.mkv"
    assert relative_to("/elsewhere/x.flac", "/music/Artist") == "elsewhere/x.flac"


def test_a_clean_rename_is_reported_and_its_record_expected_at_the_new_name():
    outcome = check_files(
        {"a.mkv", "b.mkv"},
        {1: "a.mkv", 2: "b.mkv"},
        {"a.mkv": "A.mkv"},
        {"A.mkv", "b.mkv"},
        set(),
    )

    assert outcome.renamed == {"a.mkv": "A.mkv"}
    assert outcome.missing == []
    assert outcome.expected_records == {1: "A.mkv", 2: "b.mkv"}


def test_a_rename_that_did_not_happen_is_not_reported():
    outcome = check_files({"a.mkv"}, {1: "a.mkv"}, {"a.mkv": "A.mkv"}, {"a.mkv"}, set())

    assert outcome.renamed == {}
    assert outcome.not_renamed == ["a.mkv"]
    assert outcome.missing == []


def test_a_file_gone_under_both_names_is_missing():
    outcome = check_files({"a.mkv", "b.mkv"}, {}, {"a.mkv": "A.mkv"}, {"b.mkv"}, set())

    assert outcome.missing == ["a.mkv"]


def test_files_left_in_the_old_folder_are_reported_once():
    outcome = check_files(
        {"a.mkv", "b.mkv"}, {}, {"b.mkv": "B.mkv"}, set(), {"a.mkv", "B.mkv"}
    )

    assert outcome.left_behind == ["B.mkv", "a.mkv"]
    assert outcome.missing == []


def test_a_new_download_is_not_a_problem():
    outcome = check_files({"a.mkv"}, {1: "a.mkv"}, {}, {"a.mkv", "new.mkv"}, set())

    assert outcome.missing == []


def test_records_drift_when_one_still_points_at_the_old_name():
    assert records_drifted({1: "A.mkv"}, {1: "a.mkv"}) is True
    assert records_drifted({1: "A.mkv"}, {1: "A.mkv", 9: "new.mkv"}) is False


def test_untracked_lists_files_on_disk_with_no_record():
    assert untracked({1: "A.mkv", 2: "gone.mkv"}, {}, {"A.mkv"}) == ["A.mkv"]


@pytest.mark.parametrize(
    "current, expected, reasons",
    [
        ("Blade Runner 2049 (2017)", "Blade Runner 2049 (2017) {imdb-tt1856101}", []),
        ("Show [tvdbid-123]", "Show {tvdb-123}", []),
        ("Show {imdb-tt1}", "Show {imdb-}", ["the new name has an empty imdb id"]),
        ("1917 (2019)", "1917", ["the new name drops the year 2019"]),
        ("Show (2011-2015)", "Show", []),
        ("Show (2011)", "(2011)", ["the new name has no title"]),
    ],
)
def test_irregular_reasons_shapes(current, expected, reasons):
    got = irregular_reasons(current, expected)
    assert got == reasons


def test_case_only_move_with_a_case_twin_on_disk_is_blocked():
    item = {"path": "/tv/show", "root_folder": "/tv", "media_id": 1}
    verdict = plan_folder(item, "Show", {"/tv/show"}, {"show", "Show"})
    assert verdict.action == BLOCKED


def test_windows_hosted_arr_block_reason_is_not_a_false_subfolder_claim():
    item = {"path": "D:\\TV\\Show", "root_folder": "D:\\TV", "media_id": 1}
    verdict = plan_folder(item, "Show (2011)", set(), {"Show"})
    assert verdict.action == BLOCKED
    assert verdict.reason == "folder renames don't support Windows paths"


# Quality ids, sources and resolutions as Sonarr and Radarr define them
SONARR_QUALITY = {
    "HDTV-720p": (4, "television", 720),
    "HDTV-1080p": (9, "television", 1080),
    "WEBDL-720p": (5, "web", 720),
    "WEBDL-1080p": (3, "web", 1080),
    "WEBRip-1080p": (15, "webRip", 1080),
    "Bluray-1080p": (7, "bluray", 1080),
    "Raw-HD": (10, "televisionRaw", 1080),
    "Unknown": (0, "unknown", 0),
}
RADARR_QUALITY = {
    "Bluray-1080p": (7, "bluray", 1080, "none"),
    "Bluray-2160p": (19, "bluray", 2160, "none"),
    "Remux-1080p": (30, "bluray", 1080, "remux"),
}
LANGUAGE_ID = {"Unknown": 0, "English": 1, "Japanese": 8}


def _quality(table, name):
    quality_id, source, resolution, *modifier = table[name]
    quality = {"id": quality_id, "name": name, "source": source, "resolution": resolution}
    if modifier:
        quality["modifier"] = modifier[0]
    return {"quality": quality, "revision": {"version": 1, "real": 0, "isRepack": False}}


def _episode(quality="HDTV-1080p", language="Unknown", **fields):
    """A Sonarr parsedEpisodeInfo as /api/v3/parse gives it (nulls left out), with `fields` set."""
    info = {
        "seriesTitle": "Made Up Show",
        "quality": _quality(SONARR_QUALITY, quality),
        "seasonNumber": 1,
        "episodeNumbers": [4],
        "absoluteEpisodeNumbers": [],
        "languages": [{"id": LANGUAGE_ID[language], "name": language}],
    }
    return {**info, **fields}


def _langs(*names):
    return [{"id": LANGUAGE_ID[name], "name": name} for name in names]


def _movie(quality="Bluray-1080p", **fields):
    """A Radarr parsedMovieInfo as /api/v3/parse gives it (nulls left out), with `fields` set."""
    info = {
        "movieTitles": ["Made Up Film"],
        "quality": _quality(RADARR_QUALITY, quality),
        "languages": [{"id": 1, "name": "English"}],
        "year": 2001,
    }
    return {**info, **fields}


# An anime or daily name has no season or episode numbers
NO_SEASON = {"seasonNumber": 0, "episodeNumbers": []}


SHOW = "Made Up Show - S01E04 - Pilot"
FILM = "Made Up Film (2001)"


@pytest.mark.parametrize(
    "old, old_info, new, new_info, changes",
    [
        (
            f"{SHOW} [HDTV-1080p].mkv",
            _episode("HDTV-1080p"),
            f"{SHOW} [HDTV-720p].mkv",
            _episode("HDTV-720p"),
            ("quality HDTV-1080p -> HDTV-720p",),
        ),
        (
            f"{SHOW} [HDTV-1080p].mkv",
            _episode("HDTV-1080p"),
            f"{SHOW} [WEBRip-1080p].mkv",
            _episode("WEBRip-1080p"),
            ("quality HDTV-1080p -> WEBRip-1080p",),
        ),
        (
            f"{FILM} [Remux-1080p].mkv",
            _movie("Remux-1080p"),
            f"{FILM} [Bluray-1080p].mkv",
            _movie("Bluray-1080p"),
            ("quality Remux-1080p -> Bluray-1080p",),
        ),
        (
            f"{FILM} 4K Bluray.mkv",
            _movie("Bluray-2160p"),
            f"{FILM} [Bluray-1080p].mkv",
            _movie("Bluray-1080p"),
            ("quality Bluray-2160p -> Bluray-1080p",),
        ),
        (
            f"{SHOW} [HDTV-1080p]-ASW.mkv",
            _episode(releaseGroup="ASW"),
            f"{SHOW} [HDTV-1080p]-Kitsune.mkv",
            _episode(releaseGroup="Kitsune"),
            ("group ASW -> Kitsune",),
        ),
        (
            f"{SHOW} [HDTV-1080p][Japanese].mkv",
            _episode(language="Japanese"),
            f"{SHOW} [HDTV-1080p][English].mkv",
            _episode(language="English"),
            ("language Japanese -> English",),
        ),
        (
            f"{SHOW} [HDTV-1080p].mkv",
            _episode(),
            "Made Up Show - S01E05 - Pilot [HDTV-1080p].mkv",
            _episode(episodeNumbers=[5]),
            ("episode S01E04 -> S01E05",),
        ),
        (
            "[ASW] Made Up Show - 05 [1080p].mkv",
            _episode(absoluteEpisodeNumbers=[5], releaseGroup="ASW", **NO_SEASON),
            "[ASW] Made Up Show - 06 [1080p].mkv",
            _episode(absoluteEpisodeNumbers=[6], releaseGroup="ASW", **NO_SEASON),
            ("absolute episode 5 -> 6",),
        ),
        (
            "Made Up Show - 2024-01-05 - Pilot [HDTV-1080p].mkv",
            _episode(airDate="2024-01-05", **NO_SEASON),
            "Made Up Show - 2024-01-06 - Pilot [HDTV-1080p].mkv",
            _episode(airDate="2024-01-06", **NO_SEASON),
            ("air date 2024-01-05 -> 2024-01-06",),
        ),
        (
            f"{FILM} {{edition-Extended}} [Bluray-1080p].mkv",
            _movie(edition="Extended"),
            f"{FILM} {{edition-Director's Cut}} [Bluray-1080p].mkv",
            _movie(edition="Director's Cut"),
            ("edition Extended -> Director's Cut",),
        ),
        (
            f"{SHOW} [HDTV-1080p]-ASW.mkv",
            _episode("HDTV-1080p", releaseGroup="ASW"),
            f"{SHOW} [HDTV-720p]-Kitsune.mkv",
            _episode("HDTV-720p", releaseGroup="Kitsune"),
            ("quality HDTV-1080p -> HDTV-720p", "group ASW -> Kitsune"),
        ),
        (
            f"{SHOW} [Raw-HD].mkv",
            _episode("Raw-HD"),
            f"{SHOW} [HDTV-1080p].mkv",
            _episode("HDTV-1080p"),
            ("source televisionRaw -> television",),
        ),
        (
            "Made.Up.Show.S01E04.1080p.Blu-ray.x264-ASW.mkv",
            _episode("Bluray-1080p", releaseGroup="ASW"),
            f"{SHOW} [WEBDL-1080p]-ASW.mkv",
            _episode("WEBDL-1080p", releaseGroup="ASW"),
            ("quality Bluray-1080p -> WEBDL-1080p",),
        ),
        # The old name doesn't show the source the arr guessed, so the message leaves it out
        (
            f"{SHOW} [1080p].mkv",
            _episode("HDTV-1080p"),
            f"{SHOW} [WEBDL-720p].mkv",
            _episode("WEBDL-720p"),
            ("resolution 1080p -> 720p",),
        ),
    ],
)
def test_a_rename_that_changes_more_than_the_title_says_what(
    old, old_info, new, new_info, changes
):
    got = file_changes(parsed_parts(old_info, old), parsed_parts(new_info, new))

    assert got == changes


@pytest.mark.parametrize(
    "old, old_info, new, new_info",
    [
        # A plain name gets HDTV-720p guessed and Unknown language: a format adding parts isn't held
        (
            "Made Up Show - S01E04.mkv",
            _episode("HDTV-720p"),
            f"{SHOW} [WEBDL-1080p][English]-Kitsune.mkv",
            _episode("WEBDL-1080p", "English", releaseGroup="Kitsune"),
        ),
        (
            f"{SHOW} [WEBDL-1080p][English]-Kitsune.mkv",
            _episode("WEBDL-1080p", "English", releaseGroup="Kitsune"),
            "Made Up Show - S01E04.mkv",
            _episode("HDTV-720p"),
        ),
        # Only the group's case differs, then only its Unicode form
        (
            f"{SHOW} [HDTV-1080p]-asw.mkv",
            _episode(releaseGroup="asw"),
            f"{SHOW} [HDTV-1080p]-ASW.mkv",
            _episode(releaseGroup="ASW"),
        ),
        (
            f"{SHOW} [HDTV-1080p]-Cafe\u0301.mkv",
            _episode(releaseGroup="Cafe\u0301"),
            f"{SHOW} [HDTV-1080p]-Caf\u00e9.mkv",
            _episode(releaseGroup="Caf\u00e9"),
        ),
        # A source word in a title doesn't make the guessed quality of a plain name count
        (
            "Made Up Show - S01E04 - Web of Lies.mkv",
            _episode("HDTV-720p"),
            "Made Up Show - S01E04 - Web of Lies [WEBDL-1080p].mkv",
            _episode("WEBDL-1080p"),
        ),
        # An absolute-only anime name renamed to a format that adds SxxEyy
        (
            "[ASW] Made Up Show - 05 [1080p].mkv",
            _episode(absoluteEpisodeNumbers=[5], releaseGroup="ASW", **NO_SEASON),
            "Made Up Show - S01E05 - 005 - Pilot [WEBDL-1080p].mkv",
            _episode("WEBDL-1080p", episodeNumbers=[5], absoluteEpisodeNumbers=[5]),
        ),
        # Sonarr reads a title ending in a hyphenated word as a release group
        (
            "Made Up Show - S01E04 - Walk-In.mkv",
            _episode("HDTV-720p", releaseGroup="In"),
            "Made Up Show - S01E04 - Walk-In [HDTV-720p]-Kitsune.mkv",
            _episode("HDTV-720p", releaseGroup="Kitsune"),
        ),
        # A format that adds a language, then one that drops it
        (
            f"{SHOW} [HDTV-1080p][Japanese].mkv",
            _episode(languages=_langs("Japanese")),
            f"{SHOW} [HDTV-1080p][Japanese][English].mkv",
            _episode(languages=_langs("Japanese", "English")),
        ),
        (
            f"{SHOW} [HDTV-1080p][Japanese][English].mkv",
            _episode(languages=_langs("Japanese", "English")),
            f"{SHOW} [HDTV-1080p][Japanese].mkv",
            _episode(languages=_langs("Japanese")),
        ),
        # The arr reads a last [tag], or a title's last word after the quality, as a group
        (
            f"{SHOW} [x265].mkv",
            _episode(releaseGroup="x265"),
            f"{SHOW} [HDTV-1080p]-Kitsune.mkv",
            _episode(releaseGroup="Kitsune"),
        ),
        (
            "Made Up Show - S01E04 [HDTV-1080p] - Walk-In.mkv",
            _episode(releaseGroup="In"),
            f"{SHOW} [HDTV-1080p]-Kitsune.mkv",
            _episode(releaseGroup="Kitsune"),
        ),
    ],
)
def test_a_part_one_name_lacks_or_spells_differently_is_not_a_change(
    old, old_info, new, new_info
):
    got = file_changes(parsed_parts(old_info, old), parsed_parts(new_info, new))

    assert got == ()


@pytest.mark.parametrize(
    "name, group",
    [
        ("[ASW] Made Up Show - 05.mkv", "ASW"),
        ("[asw] Made Up Show - 05.mkv", "ASW"),
        ("Made Up Show - S01E04 [HDTV-1080p]-ASW.mkv", "ASW"),
        ("Made Up Show - S01E04 [HDTV-1080p]-asw.mkv", "ASW"),
        ("Made Up Show - S01E04 - Pilot HDTV-1080p-ASW.mkv", "ASW"),
        ("Made Up Show - S01E04 - Pilot HDTV-1080p Proper-ASW.mkv", "ASW"),
        ("Made.Up.Show.S01E04.1080p.WEB.h264-ASW.mkv", "ASW"),
        ("Made Up Show - S01E04-ASW.mkv", "ASW"),
        ("Made Up Film (2001)-ASW.mkv", "ASW"),
        ("Made Up Show - S01E04 [ASW].mkv", None),
        ("Made Up Show - S01E04 - Pilot-ASW.mkv", None),
        ("Made Up Show - S01E04 [HDTV-1080p] - Pilot-ASW.mkv", None),
        ("Made Up Show - S01E04 - Unreal-ASW.mkv", None),
        ("Made Up Show - ASW - S01E04.mkv", None),
    ],
)
def test_a_group_counts_first_in_brackets_or_last_after_a_tag(name, group):
    parts = parsed_parts(_episode(releaseGroup="ASW"), name)

    assert parts["group"] == group


def test_a_radarr_source_leaves_out_a_none_modifier():
    plain = parsed_parts(_movie("Bluray-1080p"), f"{FILM} [Bluray-1080p].mkv")
    remux = parsed_parts(_movie("Remux-1080p"), f"{FILM} [Remux-1080p].mkv")

    assert (plain["source"], remux["source"]) == ("bluray", "bluray/remux")


def test_an_unknown_quality_shows_no_resolution_or_source():
    parts = parsed_parts(_episode("Unknown"), f"{SHOW} [Unknown].mkv")

    assert (parts["resolution"], parts["source"]) == (None, None)


def test_a_name_the_arr_could_not_parse_changes_nothing():
    unparsed = parsed_parts({}, "notes.txt")
    parsed = parsed_parts(_episode(), f"{SHOW} [HDTV-1080p].mkv")
    from_unparsed = file_changes(unparsed, parsed)
    to_unparsed = file_changes(parsed, unparsed)

    assert unparsed is None
    assert from_unparsed == to_unparsed == ()


def test_odd_shapes_in_a_parse_count_as_not_given():
    odd = {
        "quality": ["HDTV-1080p"],
        "languages": {"name": "English"},
        "episodeNumbers": "4",
        "absoluteEpisodeNumbers": 5,
        "releaseGroup": 7,
        "edition": ["Extended"],
        "airDate": 20240105,
    }

    parts = parsed_parts(odd, "Made Up Show - S01E04 [HDTV-1080p]-7.mkv")
    no_season = parsed_parts({"episodeNumbers": [4]}, "Made Up Show - E04.mkv")
    text_quality = parsed_parts(
        {"quality": {"quality": {"source": 7, "resolution": "1080"}}},
        "Made Up Show - S01E04 [HDTV-1080p].mkv",
    )

    assert parts == dict.fromkeys(
        [
            "quality",
            "resolution",
            "source",
            "group",
            "episode",
            "absolute episode",
            "air date",
            "edition",
            "language",
        ]
    )
    assert no_season["episode"] == "S00E04"
    assert (text_quality["resolution"], text_quality["source"]) == (None, None)
