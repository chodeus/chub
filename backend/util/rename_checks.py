"""Checks for renameinatorr's file renames and folder moves."""

import posixpath
import re
import unicodedata
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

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


# The words a name shows each parsed source by (source casefolded); the arr guesses a
# source for a name without one, so a source counts only when the name shows it
SOURCE_WORDS = {
    "television": {"hdtv", "sdtv", "pdtv", "dsr", "tvrip"},
    "tv": {"hdtv", "sdtv", "pdtv", "dsr", "tvrip", "rawhd"},
    "televisionraw": {"rawhd"},
    "web": {"web", "webdl"},
    "webdl": {"web", "webdl"},
    "webrip": {"webrip"},
    "dvd": {"dvd", "dvdrip", "dvdscr", "screener"},
    "bluray": {"bluray", "bdrip", "brrip", "remux"},
    "blurayraw": {"bluray", "remux"},
    "cam": {"cam"},
    "telesync": {"telesync"},
    "telecine": {"telecine"},
    "workprint": {"workprint"},
}


def _text(value: Any) -> Optional[str]:
    """`value` when it's a non-empty string, else None."""
    return value if isinstance(value, str) and value else None


def _numbers(value: Any) -> List[int]:
    """The ints in `value` when it's a list."""
    return [n for n in value if isinstance(n, int)] if isinstance(value, list) else []


def _words(name: str) -> Set[str]:
    """`name`'s lower-case words, with blu-ray and raw-hd also joined up."""
    low = name.lower()
    joined = {w.replace("-", "") for w in ("blu-ray", "raw-hd") if w in low}
    return set(re.split(r"[^a-z0-9]+", low)) | joined


def _resolution(quality: Dict[str, Any], words: Set[str]) -> Optional[str]:
    """The parsed resolution, as 1080p, when the name has it (2160p may be written 4k or uhd)."""
    res = quality.get("resolution")
    if not isinstance(res, int):
        return None
    if f"{res}p" in words or (res == 2160 and words & {"4k", "uhd"}):
        return f"{res}p"
    return None


def _source(quality: Dict[str, Any], words: Set[str]) -> Optional[str]:
    """The parsed source, and Radarr's modifier unless none, when the name has a word for it."""
    source = _text(quality.get("source"))
    if source is None or not words & SOURCE_WORDS.get(source.casefold(), set()):
        return None
    modifier = _text(quality.get("modifier"))
    return f"{source}/{modifier}" if modifier and modifier != "none" else source


def _group(info: Dict[str, Any], stem: str) -> Optional[str]:
    """The parsed group where the name shows it: [GROUP] first, or -GROUP last after a tag (], 1080p)."""
    group = _text(info.get("releaseGroup"))
    if group is None:
        return None
    g = re.escape(group)
    # The arr reads a title's last word (Spider-Man) and a last [x265] as groups too
    tag = r"(?:[\])]|\d[a-z]*|\b(?:proper|repack|real))"
    found = re.search(rf"^\[{g}\]|{tag}-{g}$", stem, re.IGNORECASE)
    return group if found else None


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
    words = _words(name)
    quality = info.get("quality")
    quality = quality.get("quality") if isinstance(quality, dict) else None
    quality = quality if isinstance(quality, dict) else {}
    return {
        "quality": _text(quality.get("name")),
        "resolution": _resolution(quality, words),
        "source": _source(quality, words),
        "group": _group(info, posixpath.splitext(name)[0]),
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
    return not (old_set <= new_set or new_set <= old_set)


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
