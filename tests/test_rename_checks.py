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
    shown_path,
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
    "SDTV": (1, "television", 480),
    "DVD": (2, "dvd", 480),
    "HDTV-720p": (4, "television", 720),
    "HDTV-1080p": (9, "television", 1080),
    "HDTV-2160p": (16, "television", 2160),
    "WEBDL-720p": (5, "web", 720),
    "WEBDL-1080p": (3, "web", 1080),
    "WEBRip-1080p": (15, "webRip", 1080),
    "Bluray-576p": (22, "bluray", 576),
    "Bluray-1080p": (7, "bluray", 1080),
    "Bluray-2160p": (19, "bluray", 2160),
    "Bluray-1080p Remux": (20, "blurayRaw", 1080),
    "Raw-HD": (10, "televisionRaw", 1080),
    "Unknown": (0, "unknown", 0),
}
RADARR_QUALITY = {
    "WORKPRINT": (24, "workprint", 0, "none"),
    "CAM": (25, "cam", 0, "none"),
    "TELESYNC": (26, "telesync", 0, "none"),
    "TELECINE": (27, "telecine", 0, "none"),
    "DVDSCR": (28, "dvd", 480, "screener"),
    "REGIONAL": (29, "dvd", 480, "regional"),
    "DVD": (2, "dvd", 0, "none"),
    "DVD-R": (23, "dvd", 480, "remux"),
    "HDTV-1080p": (9, "tv", 1080, "none"),
    "Raw-HD": (10, "tv", 1080, "rawhd"),
    "WEBDL-720p": (5, "webdl", 720, "none"),
    "WEBDL-1080p": (3, "webdl", 1080, "none"),
    "WEBRip-1080p": (15, "webrip", 1080, "none"),
    "Bluray-1080p": (7, "bluray", 1080, "none"),
    "Bluray-2160p": (19, "bluray", 2160, "none"),
    "Remux-1080p": (30, "bluray", 1080, "remux"),
    "BR-DISK": (22, "bluray", 1080, "brdisk"),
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
            f"{FILM} 4K UHD Bluray.mkv",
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
        (
            "Made.Up.Show.S01E04.WEB-Rip.1080p.mkv",
            _episode("WEBRip-1080p"),
            f"{SHOW} [HDTV-1080p].mkv",
            _episode("HDTV-1080p"),
            ("quality WEBRip-1080p -> HDTV-1080p",),
        ),
        (
            "Made.Up.Show.S01E04.HDTV.1080i.mkv",
            _episode("HDTV-1080p"),
            f"{SHOW} [HDTV-720p].mkv",
            _episode("HDTV-720p"),
            ("quality HDTV-1080p -> HDTV-720p",),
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
        (
            "Made Up Web Film (2001).mkv",
            _movie("WEBDL-720p"),
            "Made Up Web Film (2001) [Bluray-1080p].mkv",
            _movie("Bluray-1080p"),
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
        (
            "Made Up Show - S01E04 - Chapter2-ASW.mkv",
            _episode("HDTV-720p", releaseGroup="ASW"),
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


# A release tag of each kind a last -GROUP may follow
GROUP_TAGS = (
    *("BD1080p", "1920x1080", "4K", "UHD", "FHD", "10bit", "10-bit", "x264", "H.265", "HEVC"),
    *("AVC", "XviD", "X-vid", "XvidHD", "DivX", "AV1", "VP9", "VC-1", "MPEG2", "WEB-DL"),
    *("WEBRip", "WEBMux", "1080p.WEB", "HDTV", "PDTV", "SDTV", "TVRip", "RawHD", "BluRay"),
    *("Blu-Ray", "BDRip", "BDMux", "BRRip", "Remux", "DVD", "DVDRip", "DVDSCR", "DVD-R"),
    *("HDCAM", "CAMRip", "TELESYNC", "HDTS", "TELECINE", "HDTC", "DDP5.1", "DD+5.1", "EAC3"),
    *("AC3", "AAC2.0", "DTS-HD.MA.5.1", "DTS-X", "TrueHD.7.1", "FLAC", "Opus", "LPCM", "MP3"),
    *("Atmos", "HDR", "HDR10", "HDR10+", "DV", "DoVi", "HLG", "REPACK", "REPACK2", "RERIP", "REAL"),
)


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
        ("Made_Up_Show_S01E04_720p_HDTV_x264-ASW.mkv", "ASW"),
        ("Made Up Show - S01E04-ASW.mkv", "ASW"),
        ("Made Up Film (2001)-ASW.mkv", "ASW"),
        ("Made Up Film [2001]-ASW.mkv", "ASW"),
        ("Made Up Film (1895)-ASW.mkv", "ASW"),
        ("Made Up Show - S01E04 [WEBDL-1080p][English]-ASW.mkv", "ASW"),
        ("Made Up Film (2001) [Bluray-1080p] [English]-ASW.mkv", "ASW"),
        *[(f"Made.Up.Show.S01E04.{tag}-ASW.mkv", "ASW") for tag in GROUP_TAGS],
        ("Made Up Show - S01E04 [ASW].mkv", None),
        ("Made Up Show - S01E04 - Pilot-ASW.mkv", None),
        ("Made Up Show - S01E04 [HDTV-1080p] - Pilot-ASW.mkv", None),
        ("Made Up Show - S01E04 - Unreal-ASW.mkv", None),
        ("Made Up Show - S01E04 - Improper-ASW.mkv", None),
        ("Made Up Show - S01E04 - Get Real-ASW.mkv", None),
        ("Made Up Show - S01E04 - Chapter2-ASW.mkv", None),
        ("Made Up Show - S01E04 - Caf\u00e9HDR-ASW.mkv", None),
        ("Made Up Show - S01E04 - Part 2-ASW.mkv", None),
        ("Made Up Show - S01E04 - Spider Web-ASW.mkv", None),
        ("Made Up Show - S01E04 - (Walk)-ASW.mkv", None),
        ("Made Up Show - S01E04 - (Room 1701)-ASW.mkv", None),
        ("Made Up Show - S01E04 - [Redacted] [English]-ASW.mkv", None),
        ("Made Up Show - ASW - S01E04.mkv", None),
    ],
)
def test_a_group_counts_first_in_brackets_or_last_after_a_tag(name, group):
    parts = parsed_parts(_episode(releaseGroup="ASW"), name)

    assert parts["group"] == group


def _each(template, info, part, *spellings):
    return [pytest.param(template.format(s), info, part, id=f"{part}:{s}") for s in spellings]


SCENE_SHOW = "Made.Up.Show.S01E04.{}.x264-ASW.mkv"
SCENE_FILM = "Made.Up.Film.2001.{}.x264-ASW.mkv"
SCENE_SHOW_GROUP = "Made.Up.Show.S01E04.{}-ASW.mkv"
# The spelling right before the extension, as the arr reads it
SCENE_SHOW_BARE = "Made.Up.Show.S01E04.{}.mkv"


@pytest.mark.parametrize(
    "name, info, resolution",
    [
        *_each(SCENE_SHOW, _episode("SDTV"), "480p", "480p", "480i", "640x480", "848x480"),
        *_each(SCENE_SHOW, _episode("SDTV"), "480p", "360p", "540p", "576p"),
        *_each(SCENE_SHOW, _episode("Bluray-576p"), "576p", "576p.BluRay"),
        *_each(SCENE_SHOW, _episode("HDTV-720p"), "720p", "720p", "1280x720", "960p"),
        *_each(
            SCENE_SHOW,
            _episode("HDTV-1080p"),
            "1080p",
            *("1080p", "1080i", "1920x1080", "1440p", "FHD", "4kto1080p", "PDTV.x1080p"),
        ),
        *_each(SCENE_SHOW, _episode("Bluray-1080p"), "1080p", "BD1080p", "Bluray1080p"),
        *_each(
            SCENE_SHOW,
            _episode("HDTV-2160p"),
            "2160p",
            *("2160p", "3840x2160", "UHD", "[4K]", "4K.UHD", "4k-HEVC", "H265.4K"),
        ),
        *_each(SCENE_SHOW, _episode("Bluray-2160p"), "2160p", "BD.4K"),
    ],
)
def test_a_resolution_counts_in_each_spelling_the_arr_reads(name, info, resolution):
    assert parsed_parts(info, name)["resolution"] == resolution


@pytest.mark.parametrize(
    "name, info, source",
    [
        *_each(
            SCENE_SHOW,
            _episode("HDTV-720p"),
            "television",
            *("HDTV", "PDTV", "SDTV", "TVRip", "DSR", "WS.DSR", "HD.TV", "SD TV"),
        ),
        *_each(SCENE_SHOW, _episode("Raw-HD"), "televisionRaw", "RawHD", "Raw.HD", "HDTV.MPEG2"),
        *_each(
            SCENE_SHOW,
            _episode("WEBDL-1080p"),
            "web",
            *("WEB-DL", "WEBDL", "WEB.DL", "WEB-DLMux", "AmazonHD", "AmazonSD", "iTunesHD"),
            *("MaxdomeHD", "NetflixUHD", "WebHD", "HBOMaxHD", "DisneyHD", "WEB.HEVC", "WEB"),
            "WEB.EAC3",
        ),
        *_each(SCENE_SHOW_GROUP, _episode("WEBDL-720p"), "web", "720p.WEB", "WEB.720p"),
        *_each(SCENE_SHOW_BARE, _episode("WEBDL-720p"), "web", "720p.WEB"),
        *_each(SCENE_SHOW_GROUP, _episode("WEBDL-1080p"), "web", "1080p.WEB", "NF.WEB", "ATVP.WEB"),
        *_each(SCENE_SHOW_BARE, _episode("WEBDL-1080p"), "web", "WEB.1080p", "AMZN.WEB"),
        *_each("Made Up Show - S01E04 {} ASW.mkv", _episode("WEBDL-1080p"), "web", "/ WEB /"),
        *_each(
            "[ASW] Made Up Show - 04 {}.mkv",
            _episode("WEBDL-1080p"),
            "web",
            *("[WEB]", "(WEB 1080p)"),
        ),
        *_each("Made_Up_Show_S01E04_{}_x264-ASW.mkv", _episode("WEBDL-1080p"), "web", "WEB_DL"),
        *_each(SCENE_SHOW, _episode("WEBRip-1080p"), "webRip", "WebRip", "Web-Rip", "WEBMux"),
        *_each(SCENE_SHOW, _episode("DVD"), "dvd", "DVD", "DVDRip", "NTSC", "PAL", "xvidvd"),
        *_each(
            SCENE_SHOW,
            _episode("Bluray-1080p"),
            "bluray",
            *("BluRay", "Blu-Ray", "BDRip", "BDLight", "BRRip", "HD-DVD", "HDDVD", "BDMux"),
            *("BD", "BD1080", "Bluray1080p"),
        ),
        *_each(
            SCENE_SHOW,
            _episode("Bluray-1080p Remux"),
            "blurayRaw",
            *("Remux", "BDRemux", "UHD.Remux"),
        ),
        *_each(SCENE_FILM, _movie("HDTV-1080p"), "tv", "HDTV"),
        *_each(SCENE_FILM, _movie("Raw-HD"), "tv/rawhd", "Raw-HD"),
        *_each(SCENE_FILM, _movie("WEBDL-1080p"), "webdl", "WEB-DL", "WEBDLMux", "WEB"),
        *_each(
            "Made.Up.Film.2001.{}-ASW.mkv",
            _movie("WEBDL-1080p"),
            "webdl",
            *("1080p.WEB", "1440p.WEB", "1080p.Hybrid.WEB", "WEB.1080p", "AMZN.WEB"),
        ),
        *_each(SCENE_FILM, _movie("WEBRip-1080p"), "webrip", "WEBRip"),
        *_each(SCENE_FILM, _movie("DVD"), "dvd", "DVD", "DVDRip", "xvidvd"),
        *_each(SCENE_FILM, _movie("DVD-R"), "dvd/remux", "DVD-R", "DVDR", "DVD9", "2xDVD9"),
        *_each(SCENE_FILM, _movie("REGIONAL"), "dvd/regional", "R5", "REGIONAL"),
        *_each(
            SCENE_FILM,
            _movie("DVDSCR"),
            "dvd/screener",
            *("SCR", "SCREENER", "DVDSCR", "DVDSCREENER"),
        ),
        *_each(
            SCENE_FILM,
            _movie("Bluray-1080p"),
            "bluray",
            *("Blu.Ray", "MBluRay", "HD.DVD", "UHDBD", "UHD2BD", "HD-DVDRip", "UHDBDRip"),
        ),
        *_each(
            "Made.Up.Film.2001.{}.AVC-ASW.m2ts",
            _movie("BR-DISK"),
            "bluray/brdisk",
            *("BR-DISK", "BRDISK", "BD25", "BD50", "BDISO"),
        ),
        *_each(
            SCENE_FILM,
            _movie("CAM"),
            "cam",
            *("CAM", "NEWCAM", "CAMRip", "HDCAM", "HD-CAM", "HDCAMRip", "HQCAM"),
        ),
        *_each(
            SCENE_FILM,
            _movie("TELESYNC"),
            "telesync",
            *("TS", "TELESYNC", "TELESYNCH", "HD-TS", "HDTS", "PDVD", "TSRip", "HDTSRip"),
        ),
        *_each(SCENE_FILM, _movie("TELECINE"), "telecine", "TC", "TELECINE", "HD-TC", "HDTC"),
        *_each(SCENE_FILM, _movie("WORKPRINT"), "workprint", "WORKPRINT", "WP"),
    ],
)
def test_a_source_counts_in_each_spelling_the_arr_reads(name, info, source):
    assert parsed_parts(info, name)["source"] == source


@pytest.mark.parametrize(
    "name, info",
    [
        ("Made Up Show - S01E04 - TV Night.mkv", _episode("HDTV-720p")),
        ("Made Up Show - S01E04 - The Screener.mkv", _episode("HDTV-720p")),
        ("Made.Up.Show.S01E04.xHDTV.mkv", _episode("HDTV-720p")),
        ("Made.Up.Show.S01E04.HDTVx.mkv", _episode("HDTV-720p")),
        ("Made.Up.Show.S01E04.\u00e9HDTV.mkv", _episode("HDTV-720p")),
        ("Made.Up.Show.S01E04.HDTV\u00e9.mkv", _episode("HDTV-720p")),
        ("Made.Up.Show.S01E04.\u540dHDTV.mkv", _episode("HDTV-720p")),
        ("Made.Up.Show.S01E04.MPEG2.mkv", _episode("HDTV-720p")),
        ("Made Up Web Film (2001).mkv", _movie("WEBDL-720p")),
        ("Made.Up.Film.2001.WEB.mkv", _movie("WEBDL-720p")),
        ("Made.Up.Film.2001.WEB.EAC3-ASW.mkv", _movie("WEBDL-720p")),
        ("Made Up Show - S01E04 - The Screener.iso", _episode("DVD")),
        ("Made Up Pal (2001).iso", _movie("DVD")),
    ],
)
def test_a_word_the_arr_does_not_read_as_the_source_does_not_count(name, info):
    assert parsed_parts(info, name)["source"] is None


@pytest.mark.parametrize(
    "info, name",
    [
        *[(_episode(q), f"{SHOW} [{q}].mkv") for q in SONARR_QUALITY if q != "Unknown"],
        *[(_movie(q), f"{FILM} [{q}].mkv") for q in RADARR_QUALITY if q != "BR-DISK"],
        # Radarr reads no BR-DISK from a name holding MKV
        (_movie("BR-DISK"), f"{FILM} [BR-DISK].m2ts"),
    ],
)
def test_the_arrs_own_name_for_a_quality_shows_its_source(info, name):
    quality = info["quality"]["quality"]
    modifier = quality.get("modifier", "none")
    source = quality["source"] + ("" if modifier == "none" else f"/{modifier}")

    assert parsed_parts(info, name)["source"] == source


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
    odd_quality = parsed_parts(
        {"quality": {"quality": {"source": 7, "resolution": [1080]}}},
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
    assert (odd_quality["resolution"], odd_quality["source"]) == (None, None)


@pytest.mark.parametrize(
    "path, shown",
    [
        ("Season 01/Made Up Show - S01E04.mkv", "Made Up Show - S01E04.mkv"),
        ("Made Up Show - S01E04.mkv", "Made Up Show - S01E04.mkv"),
        (
            "Season 01/Made Up Show Season 1 Episode 4.mkv",
            "Made Up Show Season 1 Episode 4.mkv",
        ),
    ],
)
def test_a_rename_is_shown_without_its_season_folder(path, shown):
    assert shown_path(path) == shown
