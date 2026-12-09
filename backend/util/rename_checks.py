"""Checks for renameinatorr's file renames and folder moves."""

import posixpath
import re
import unicodedata
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from backend.util.constants import season_regex

ID_TAG = re.compile(
    r"[\[{](tvdb|tmdb|tvmaze|imdb|mbid|musicbrainz)(?:id)?[-=]([^\]}]*)[\]}]",
    re.IGNORECASE,
)
YEAR = re.compile(r"\((\d{4})\)")

KEEP = "keep"
MOVE = "move"
HELD = "held"
BLOCKED = "blocked"


class FolderVerdict(NamedTuple):
    action: str
    reason: str = ""


class FileOutcome(NamedTuple):
    renamed: Dict[str, str]
    not_renamed: List[str]
    missing: List[str]
    left_behind: List[str]
    expected_records: Dict[int, str]


def fold(name: str) -> str:
    """`name` NFC-normalised and casefolded, for clash checks."""
    return unicodedata.normalize("NFC", name).casefold()


def shown_path(path: str) -> str:
    """A rename's path as the report shows it: without its "Season N" folder."""
    return "/".join(
        part for part in path.split("/") if not re.fullmatch(season_regex, part)
    )


def root_of(item: Dict[str, Any]) -> Optional[str]:
    """The item's root folder in one spelling, so listings can be keyed by it."""
    root = item.get("root_folder")
    return posixpath.normpath(root) if root else None


def taken_paths(media: Iterable[Dict[str, Any]]) -> Set[str]:
    """Every item's folder path, folded."""
    return {fold(m["path"].rstrip("/")) for m in media if m.get("path")}


def _parts(name: str) -> Tuple[str, Optional[str], Dict[str, str]]:
    """A folder name's title, its last (YYYY) year and its id tags."""
    ids = {key.lower(): value for key, value in ID_TAG.findall(name)}
    rest = ID_TAG.sub("", name)
    years = list(YEAR.finditer(rest))
    if not years:
        return rest, None, ids
    last = years[-1]
    return rest[: last.start()] + rest[last.end() :], last.group(1), ids


def irregular_reasons(current: str, expected: str) -> List[str]:
    """What renaming `current` to `expected` would lose; empty when nothing."""
    title, year, ids = _parts(current)
    new_title, new_year, new_ids = _parts(expected)
    reasons = []
    if re.search(r"\w", title) and not re.search(r"\w", new_title):
        reasons.append("the new name has no title")
    if year and not new_year:
        reasons.append(f"the new name drops the year {year}")
    reasons += [
        f"the new name drops the {key} id {value}"
        for key, value in ids.items()
        if key not in new_ids
    ]
    reasons += [
        f"the new name has an empty {key} id"
        for key, value in new_ids.items()
        if value.strip() in ("", "0")
    ]
    return reasons


def _name_verdict(path: str, expected: Optional[str]) -> Optional[FolderVerdict]:
    """A verdict from the folder names alone; None when the names don't settle it."""
    if "\\" in path or re.match(r"^[A-Za-z]:", path):
        return FolderVerdict(BLOCKED, "folder renames don't support Windows paths")
    current = posixpath.basename(path)
    if not current:
        return FolderVerdict(BLOCKED, "the arr has no folder path for it")
    if expected is None:
        return FolderVerdict(BLOCKED, "the arr's folder name for it couldn't be read")
    if expected == "":
        return FolderVerdict(BLOCKED, "the arr has no folder name for it")
    if expected == current:
        return FolderVerdict(KEEP)
    if not expected.strip() or "/" in expected or expected.strip() in (".", ".."):
        return FolderVerdict(
            BLOCKED, f"the arr gives an unusable folder name ({expected!r})"
        )
    return None


def _place_verdict(
    item: Dict[str, Any],
    path: str,
    expected: str,
    taken: Set[str],
    siblings: Optional[Set[str]],
) -> Optional[FolderVerdict]:
    """Why the folder can't move where it sits; None when nothing stands in the way."""
    parent, current = posixpath.split(path)
    root = root_of(item)
    if root is None:
        return FolderVerdict(BLOCKED, "the arr has no root folder for it")
    # The arr moves every item to <root folder>/<name>, so a nested folder would leave its parent
    if posixpath.normpath(parent) != root:
        return FolderVerdict(
            BLOCKED,
            "it's in a subfolder of its root folder, which the move would take it out of",
        )
    if siblings is None:
        return FolderVerdict(BLOCKED, "its root folder couldn't be listed")
    if current not in siblings:
        return FolderVerdict(BLOCKED, "its folder isn't on disk")
    # The arr merges into an existing folder, overwriting files with the same name
    target = fold(posixpath.join(parent, expected))
    if target != fold(path) and target in taken:
        return FolderVerdict(BLOCKED, "another item already uses that folder")
    if any(fold(name) == fold(expected) for name in siblings if name != current):
        return FolderVerdict(BLOCKED, "a folder with that name already exists")
    return None


def plan_folder(
    item: Dict[str, Any],
    expected: Optional[str],
    taken: Set[str],
    siblings: Optional[Set[str]],
) -> FolderVerdict:
    """Whether the item's folder should move to `expected`, and why not when it shouldn't."""
    path = (item.get("path") or "").rstrip("/")
    verdict = _name_verdict(path, expected) or _place_verdict(
        item, path, expected, taken, siblings
    )
    if verdict:
        return verdict
    reasons = irregular_reasons(posixpath.basename(path), expected)
    if reasons:
        return FolderVerdict(HELD, "; ".join(reasons))
    return FolderVerdict(MOVE)


def plan_folders(
    items: Iterable[Dict[str, Any]],
    expected: Dict[int, Optional[str]],
    taken: Set[str],
    listings: Dict[str, Optional[Set[str]]],
) -> Dict[int, FolderVerdict]:
    """A verdict per item; each planned move claims its path in `taken` so no later item takes it."""
    verdicts = {}
    for item in items:
        siblings = listings.get(root_of(item) or "")
        name = expected.get(item["media_id"])
        verdict = plan_folder(item, name, taken, siblings)
        if verdict.action == MOVE:
            parent = posixpath.dirname(item["path"].rstrip("/"))
            taken.add(fold(posixpath.join(parent, name)))
        verdicts[item["media_id"]] = verdict
    return verdicts


def check_files(
    disk_before: Set[str],
    records_before: Dict[int, str],
    renames: Dict[str, str],
    disk_after: Set[str],
    left_behind: Set[str],
) -> FileOutcome:
    """What happened to an item's files; every path is relative to the item's folder."""
    renamed = {
        old: new
        for old, new in renames.items()
        if new in disk_after and old not in disk_after
    }
    not_renamed = sorted(
        old for old in renames if old not in renamed and old in disk_after
    )
    present = disk_after | left_behind
    missing = sorted(
        name
        for name in disk_before
        if name not in present and renames.get(name) not in present
    )
    expected_records = {
        file_id: renamed.get(rel, rel) for file_id, rel in records_before.items()
    }
    return FileOutcome(
        renamed, not_renamed, missing, sorted(left_behind), expected_records
    )


def records_drifted(expected: Dict[int, str], records: Dict[int, str]) -> bool:
    """Whether the arr's records no longer match the files they should point at."""
    return any(records.get(file_id) != rel for file_id, rel in expected.items())


def untracked(
    expected: Dict[int, str], records: Dict[int, str], disk: Set[str]
) -> List[str]:
    """Files on disk that should have a record but have none."""
    tracked = set(records.values())
    return sorted(
        rel for rel in set(expected.values()) if rel in disk and rel not in tracked
    )


# How each arr's quality parser spells a resolution and a source (casefolded); it guesses a
# part the name lacks (.mkv reads as HDTV-720p or WEBDL-720p), so a part counts only where spelled
RESOLUTION_SPELLINGS = {
    360: r"[a-z]{0,8}360p",
    # The arr may file any SD name under 480
    480: r"[a-z]{0,8}(?:480|360|540|576)p|480i|640x480|848x480",
    540: r"[a-z]{0,8}540p",
    576: r"[a-z]{0,8}576p",
    720: r"[a-z]{0,8}720p|1280x720|960p",
    1080: r"[a-z]{0,8}1080p|1080i|1920x1080|1440p|FHD|4kto1080p",
    2160: (
        r"[a-z]{0,8}2160p|3840x2160|UHD|\[4K\]"
        r"|4k[-. ](?:UHD|HEVC|BD|H\.?26[56])|(?:UHD|HEVC|BD|H\.?26[56])[-. ]4k"
    ),
}
_TV = r"HDTV|PDTV|SDTV|TVRip|(?:WS[-. ])?DSR|[HS]D[-. ]TV"
_RAW_HD = r"Raw[-. ]?HD"
# Neither arr's WEB$ form ever matches a file name: the parser sees the extension
_WEB = (
    r"(?:Amazon|iTunes|Maxdome|NetflixU?|Web|HBOMax|Disney)HD|AmazonSD|(?<=\s/\s)WEB(?=\s/\s)"
    r"|(?<=\[)WEB(?=\])|(?<=[\[(])WEB(?=[ .])"
)
_BLURAY = r"BD(?:Mux|Rip|Light|(?:720|1080|2160)p?)?|BRRip|Bluray(?:720|1080|2160)p"
_REMUX = r"(?:(?:BD|UHD)[-. ]?)?Remux"
_WEBRIP = r"WebRip|Web-Rip|WEBMux"
SONARR_SOURCES = {
    "television": _TV,
    "televisionraw": rf"{_RAW_HD}|MPEG[-. ]?2",
    "web": (
        rf"WEB[-. ]DL(?:mux)?|WEBDL|{_WEB}|(?:720|1080|2160)p[-. ]WEB(?=[-. ])"
        r"|(?<=[-. ])WEB[-. ](?:720|1080|2160)p|(?:AMZN|ATVP|DP|NF)[. -]WEB(?=[. -](?!Rip))"
        r"|(?<=[. ])WEB(?=[. ](?:[xh][ .]?26[456]|AVC|HEVC|EAC3|DDP?[ .]?5[. ]1))"
    ),
    "webrip": _WEBRIP,
    "dvd": r"DVD(?:Rip)?|NTSC|PAL|xvidvd",
    "bluray": rf"Blu-?Ray|HD-?DVD|{_BLURAY}",
    "blurayraw": _REMUX,
}
RADARR_SOURCES = {
    "tv": f"{_TV}|{_RAW_HD}",
    "webdl": (
        rf"WEB[-. ]?DL(?:mux)?|{_WEB}|\d{{3,4}}0p[-. ](?:Hybrid[-. ]?)?WEB(?=[-. ])"
        r"|(?<=[-. ])WEB[-. ]\d{3,4}0p|(?:AMZN|NF|DP)[. -]WEB(?=[. -](?!Rip))"
        r"|(?<=[. ])WEB(?=[. ](?:[xh][ .]?26[456]|AVC|HEVC|DDP?5[. ]1))"
    ),
    "webrip": _WEBRIP,
    "dvd": r"\d?x?M?DVD-?[R59]|DVD(?:Rip|SCR(?:EENER)?)?|xvidvd|R\d|REGIONAL|SCR(?:EENER)?",
    "bluray": (
        r"M?Blu[-. ]?Ray|HD[-. ]?DVD(?:Rip)?|UHD2?BD|UHDBDRip|BD(?:ISO|25|50)|BR[-. ]?DISK"
        rf"|{_BLURAY}|{_REMUX}"
    ),
    "cam": r"CAMRIP|(?:NEW)?CAM|HD-?CAM(?:Rip)?|HQCAM",
    "telesync": r"TS(?=[-. ])|TELESYNCH?|HD-?TS|PDVD|TSRip|HDTSRip",
    "telecine": r"TC|TELECINE|HD-?TC",
    "workprint": r"WORKPRINT|WP",
}
# Release tags a last -GROUP may follow; the arr reads a title's last word (Spider-Man,
# Chapter2) and a last [x265] as groups too
_GROUP_TAG = (
    r"(?:BD)?\d{3,4}[pi]|\d{3,4}x\d{3,4}|[48]K|UHD|FHD|S\d+(?:E\d+)+|\d{1,2}-?bit"
    r"|[xh]\.?26[456]|HEVC|AVC|X-?vid(?:HD)?|DivX|AV1|VP9|VC-?1|MPEG-?2"
    r"|WEB[-. ]?(?:DL|Rip)|WEBMux|(?<=\dp[-. ])WEB|HDTV|PDTV|SDTV|TVRip|Raw[-. ]?HD"
    r"|M?Blu[-. ]?Ray|BD(?:Rip|Mux)|BRRip|Remux|DVD(?:Rip|SCR|-?[R59])?"
    r"|HD-?CAM|CAMRip|TELESYNC|HD-?TS|TELECINE|HD-?TC"
    r"|(?:DDP?|DD\+|E?AC-?3|AAC|DTS(?:-?HD)?(?:[-. ]?(?:MA|HRA|ES|X))?|TrueHD|FLAC|Opus|L?PCM|MP3)"
    r"(?:[-. ]?\d\.\d)?|Atmos|HDR(?:10(?:\+|Plus)?)?|DV|DoVi|HLG"
    r"|PROPER|REPACK\d?|RERIP\d?|(?-i:REAL)"
)
# Any script's letter or digit: a spelling glued to one is no word to the arrs' \b
_ALNUM = r"[^\W_]"
# A year as Radarr reads one
_YEAR = r"(?:1[89]|20)\d\d"
# Brackets a last -GROUP may follow when one holds a tag or a year: [WEBDL-1080p][English]-GROUP
_BRACKETS = r"(?:[\[(][^\[\]()]*[\])] ?)+"


def _text(value: Any) -> Optional[str]:
    """`value` when it's a non-empty string, else None."""
    return value if isinstance(value, str) and value else None


def _numbers(value: Any) -> List[int]:
    """The ints in `value` when it's a list."""
    return [n for n in value if isinstance(n, int)] if isinstance(value, list) else []


def _spelled(spellings: str, text: str) -> bool:
    """Whether `text` has one of `spellings` as a whole word."""
    found = re.search(rf"(?<!{_ALNUM})(?:{spellings})(?!{_ALNUM})", text, re.IGNORECASE)
    return found is not None


def _resolution(quality: Dict[str, Any], text: str) -> Optional[str]:
    """The parsed resolution, as 1080p, when the name spells it."""
    res = quality.get("resolution")
    spellings = RESOLUTION_SPELLINGS.get(res) if isinstance(res, int) else None
    return f"{res}p" if spellings and _spelled(spellings, text) else None


def _source(quality: Dict[str, Any], text: str) -> Optional[str]:
    """The parsed source, and Radarr's modifier unless none, when the name spells the source."""
    source = _text(quality.get("source"))
    # Only Radarr's quality has a modifier
    table = RADARR_SOURCES if "modifier" in quality else SONARR_SOURCES
    spellings = table.get(source.casefold()) if source else None
    if not spellings or not _spelled(spellings, text):
        return None
    modifier = _text(quality.get("modifier"))
    return f"{source}/{modifier}" if modifier and modifier != "none" else source


def _group(info: Dict[str, Any], stem: str) -> Optional[str]:
    """The parsed group where the name shows it: [GROUP] first, or -GROUP last after a tag or year."""
    group = _text(info.get("releaseGroup"))
    if group is None:
        return None
    g = re.escape(group)
    if re.search(rf"^\[{g}\]|(?<!{_ALNUM})(?:{_GROUP_TAG})-{g}$", stem, re.IGNORECASE):
        return group
    brackets = re.search(rf"{_BRACKETS}(?=-{g}$)", stem, re.IGNORECASE)
    tagged = brackets is not None and _spelled(rf"{_GROUP_TAG}|{_YEAR}", brackets.group())
    return group if tagged else None


def _episodes(info: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The episode as S01E04 (S01E04E05 for two), its absolute numbers (5-6) and its air date."""
    numbers = _numbers(info.get("episodeNumbers"))
    season = info.get("seasonNumber")
    season = season if isinstance(season, int) else 0
    episode = f"S{season:02d}" + "".join(f"E{n:02d}" for n in numbers)
    absolute = "-".join(str(n) for n in _numbers(info.get("absoluteEpisodeNumbers")))
    return {
        "episode": episode if numbers else None,
        "absolute episode": absolute or None,
        "air date": _text(info.get("airDate")),
    }


def _languages(info: Dict[str, Any]) -> Optional[str]:
    """The parsed languages but Unknown, sorted and joined; None when there are none."""
    languages = info.get("languages")
    names = {
        _text(lang.get("name"))
        for lang in (languages if isinstance(languages, list) else [])
        if isinstance(lang, dict)
    }
    return ", ".join(sorted(n for n in names if n and n != "Unknown")) or None


def parsed_parts(info: Dict[str, Any], name: str) -> Optional[Dict[str, Optional[str]]]:
    """The parts the arr parsed from `name`; resolution, source and group only where it shows them."""
    if not info:
        return None
    stem = posixpath.splitext(name)[0]
    # The arr's quality parser reads the whole name, _ as a space
    text = name.replace("_", " ")
    quality = info.get("quality")
    quality = quality.get("quality") if isinstance(quality, dict) else None
    quality = quality if isinstance(quality, dict) else {}
    return {
        "quality": _text(quality.get("name")),
        "resolution": _resolution(quality, text),
        "source": _source(quality, text),
        "group": _group(info, stem),
        **_episodes(info),
        "edition": _text(info.get("edition")),
        "language": _languages(info),
    }


def _changed(old: Optional[str], new: Optional[str]) -> bool:
    """Both names have the part and it differs, case and Unicode form aside."""
    return bool(old and new) and fold(old) != fold(new)


def _languages_changed(old: Optional[str], new: Optional[str]) -> bool:
    """Both names show languages and neither name's set includes the other's."""
    if not (old and new):
        return False
    # Splits what _languages joined
    old_set, new_set = (set(fold(names).split(", ")) for names in (old, new))
    return not (old_set.issubset(new_set) or new_set.issubset(old_set))


def file_changes(
    old: Optional[Dict[str, Optional[str]]], new: Optional[Dict[str, Optional[str]]]
) -> Tuple[str, ...]:
    """What a rename changes besides the title; a part only one name's parsed_parts has doesn't count."""
    if not (old and new):
        return ()
    quality = [key for key in ("resolution", "source") if _changed(old[key], new[key])]
    # The arr guesses what a name doesn't show: full quality names only when both show both
    if quality and all(parts["resolution"] and parts["source"] for parts in (old, new)):
        changes = [f"quality {old['quality']} -> {new['quality']}"]
    else:
        changes = [f"{key} {old[key]} -> {new[key]}" for key in quality]
    for key in ("group", "episode", "absolute episode", "air date", "edition"):
        if _changed(old[key], new[key]):
            changes.append(f"{key} {old[key]} -> {new[key]}")
    if _languages_changed(old["language"], new["language"]):
        changes.append(f"language {old['language']} -> {new['language']}")
    return tuple(changes)


# The log and the notification both give it with held file renames
HELD_FILES_HINT = "If your naming format changed, they may be fine: turn off Hold Changed Files, and Renameinatorr renames them when it next reaches them."
