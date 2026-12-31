"""The Discord/Notifiarr embeds of the poster modules: Poster Renamerr, Asset Renamerr, Sync Gdrive."""

from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Tuple

from backend.util.constants import plural
from backend.util.music_art import SOURCE_NAMES
from backend.util.notification_embeds import (
    embeds,
    line_fields,
    listed,
    md,
    outcome_color,
    titled,
    took,
)

# (heading, output key, what one of them gets)
_POSTER_SECTIONS = (
    ("Collections", "collection", "poster"),
    ("Movies", "movie", "poster"),
    ("Shows", "show", "poster"),
    ("Artists", "artist", "picture"),
    ("Albums", "album", "picture"),
)
_ARTWORK_HEADINGS = {
    "logo": "Logos",
    "squareart": "Square art",
    "background": "Backgrounds",
    "banner": "Banners",
}
_OWN_FILES = "your files"
_GDRIVE_COUNTS = ("copied", "deleted", "updated", "renamed")


def _not_uploaded(output: Dict[str, Any]) -> List[Dict[str, str]]:
    """The field that names each Plex server that failed as a whole, if any did."""
    errors = output.get("server_errors")
    return line_fields("Not uploaded", [md(e) for e in errors]) if errors else []


def _source_line(sources: Iterable[Optional[str]]) -> str:
    """``277 from TheAudioDB, 1 from fanart.tv``; "" when all are the user's own files."""
    counts = Counter(source or _OWN_FILES for source in sources)
    if set(counts) <= {_OWN_FILES}:
        return ""
    return ", ".join(f"{count} from {md(name)}" for name, count in counts.most_common())


def _season_names(numbers: Iterable[int]) -> List[str]:
    """``Specials``, ``Season 2`` or ``Seasons 1-3, 5``."""
    runs: List[List[int]] = []
    for number in sorted(n for n in numbers if n):
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    names = ["Specials"] if 0 in numbers else []
    if runs:
        word = "Season" if len(runs) == 1 and runs[0][0] == runs[0][1] else "Seasons"
        names.append(
            f"{word} " + ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)
        )
    return names


def _named(row: Dict[str, Any]) -> str:
    """``Dune (2021)``; an album as ``Nirvana - Nevermind``, for its row's year is the artist's."""
    artist = row.get("artist")
    return titled({"title": f"{artist} - {row.get('title')}"} if artist else row)


def _details(rows: List[Dict[str, Any]], word: str) -> str:
    """What one item got: ``main poster, Season 2, 3 episode cards``; "" for its own ``word`` alone."""
    posters = [row.get("season_number") for row in rows if not row.get("cards")]
    names = _season_names({n for n in posters if n is not None})
    cards = sum(row.get("cards") or 0 for row in rows)
    if cards:
        names.append(plural(cards, "episode card"))
    if names and None in posters:
        names.insert(0, f"main {word}")
    return ", ".join(names)


def _new_images(rows: List[Dict[str, Any]], one_each: bool, word: str) -> str:
    """``a new poster in Plex``, ``new episode cards``, ``new images``: what these rows are."""
    carded = [bool(row.get("cards")) for row in rows]
    if any(carded):
        what = "new episode cards" if all(carded) else "new images"
    else:
        what = f"a new {word}" if one_each else f"new {word}s"
    return f"{what} in Plex" if all(row.get("in_plex") for row in rows) else what


def _by_item(rows: List[Dict[str, Any]], word: str) -> Tuple[List[int], List[str]]:
    """How many images each item got, and the lines that list the items."""
    items: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for row in rows:
        key = (row.get("title"), row.get("year"), row.get("artist"))
        items.setdefault(key, []).append(row)
    details = [_details(got, word) for got in items.values()]
    entries = [
        _named(got[0]) + (f": {detail}" if detail else "") for got, detail in zip(items.values(), details)
    ]
    # One image can have a row per Plex server and library.
    images = dict.fromkeys(
        (key, row.get("season_number"), row.get("source")) for key, got in items.items() for row in got
    )
    lead = _source_line(source for _, _, source in images)
    counts = [len({row.get("season_number") for row in got}) for got in items.values()]
    return counts, listed(entries, lead, bullets=any(details))


def _poster_fields(heading: str, word: str, rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    counts, lines = _by_item(rows, word)
    one_each = all(count == 1 for count in counts)
    return line_fields(f"{heading}: {len(counts)} got {_new_images(rows, one_each, word)}", lines)


def build_poster_renamerr_embeds(output: Any) -> List[Dict[str, Any]]:
    """Poster Renamerr's run by kind of media, or one line on why there is nothing new."""
    output = output or {}
    fields: List[Dict[str, str]] = []
    for heading, kind, word in _POSTER_SECTIONS:
        if output.get(kind):
            fields += _poster_fields(heading, word, output[kind])
    failed = output.get("failed") or 0
    lines = [] if fields else [md(output.get("empty_text") or "No new posters this run.")]
    work = output.get("other_work") or []
    lines += map(md, work)
    if failed:
        lines.append(f"{plural(failed, 'poster')} could not be placed: see the server log")
    steps = output.get("failed_steps") or []
    if steps:
        lines.append(f"Not completed: {', '.join(steps)} (see the server log)")
    down = _not_uploaded(output)
    color = outcome_color(failed or down or steps, fields or work or output.get("redone"))
    quiet = color is None and not output.get("skipped")
    return embeds(None, "\n".join(lines) or None, fields + down, color, quiet)


def _applied(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The ``entries`` that landed, each with its source as the message names it."""
    return [
        {**entry, "source": SOURCE_NAMES.get(entry.get("source"))}
        for entry in entries
        if entry.get("applied")
    ]


def build_asset_renamerr_embeds(output: Any) -> List[Dict[str, Any]]:
    """Asset Renamerr's applied artwork by type; what it did not apply is only counted."""
    output = output or {}
    fields: List[Dict[str, str]] = []
    left, failed = [], 0
    for image_type, entries in output.items():
        if image_type in ("server_errors", "skipped"):
            continue
        failed += sum(bool(entry.get("failed")) for entry in entries)
        applied = _applied(entries)
        heading = _ARTWORK_HEADINGS.get(image_type, image_type)
        kind = heading.lower()
        one = kind.removesuffix("s")
        if applied:
            counts, lines = _by_item(applied, one)
            fields += line_fields(f"{heading}: {sum(counts)} applied", lines)
        if missed := len(entries) - len(applied):
            left.append(f"{missed} {one if missed == 1 else kind}")
    skipped = output.get("skipped")
    lines = [] if fields else [f"No new artwork this run{f' — {skipped}' if skipped else '.'}"]
    if left:
        why = f" ({failed} failed, see the server log)" if failed else ""
        lines.append(f"Not applied: {', '.join(left)}{why}")
    down = _not_uploaded(output)
    color = outcome_color(failed or down, fields)
    return embeds(None, "\n".join(lines) or None, fields + down, color, quiet=color is None and not skipped)


def _moved(counters: Optional[Dict[str, int]]) -> str:
    """``190 copied, 2 deleted``; "" when nothing moved."""
    counters = counters or {}
    return ", ".join(f"{counters[key]} {key}" for key in _GDRIVE_COUNTS if counters.get(key))


def build_sync_gdrive_embeds(output: Any) -> List[Dict[str, Any]]:
    """Sync Gdrive's run: what moved on disk, by folder; never how much a folder holds."""
    total, failed = output["total"], output["failed"]
    moved = _moved(output.get("agg_counters"))
    lines = [
        f"{output['succeeded']} of {plural(total, 'folder')} synced in {took(output.get('elapsed') or 0)}: "
        + (moved or "nothing new")
    ]
    if failed:
        lines.append(f"{plural(failed, 'folder')} failed: see the server log")
    active = [
        f"{md(item.get('owner') or '?')}: {counts}"
        for item in output.get("items") or []
        if (counts := _moved(item.get("counters")))
    ]
    fields = []
    if active:
        fields = line_fields(f"Folders with changes: {len(active)}", listed(active, bullets=True))
    color = outcome_color(failed, moved)
    return embeds(None, "\n".join(lines), fields, color, quiet=color is None)
