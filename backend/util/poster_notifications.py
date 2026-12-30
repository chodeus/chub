"""The Discord/Notifiarr embeds of the poster modules: Poster Renamerr, Asset Renamerr, Sync Gdrive."""

from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Tuple

from backend.util.constants import plural
from backend.util.notification_embeds import (
    GREEN,
    RED,
    embeds,
    line_fields,
    listed,
    md,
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


def _color(failed: Any, changed: Any) -> Optional[int]:
    """Red for a failure, green for a change, else None: the destination's own colour."""
    return RED if failed else GREEN if changed else None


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


def _details(rows: List[Dict[str, Any]]) -> str:
    """What one item got: ``main poster, Season 2, 3 episode cards``; "" for its own poster alone."""
    posters = [row.get("season_number") for row in rows if not row.get("cards")]
    names = _season_names({n for n in posters if n is not None})
    cards = sum(row.get("cards") or 0 for row in rows)
    if cards:
        names.append(plural(cards, "episode card"))
    if names and None in posters:
        names.insert(0, "main poster")
    return ", ".join(names)


def _new_images(rows: List[Dict[str, Any]], one_each: bool, word: str) -> str:
    """``a new poster in Plex``, ``new episode cards``, ``new images``: what these rows are."""
    carded = [bool(row.get("cards")) for row in rows]
    if any(carded):
        what = "new episode cards" if all(carded) else "new images"
    else:
        what = f"a new {word}" if one_each else f"new {word}s"
    return f"{what} in Plex" if all(row.get("in_plex") for row in rows) else what


def _poster_fields(heading: str, word: str, rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    items: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for row in rows:
        key = (row.get("title"), row.get("year"), row.get("artist"))
        items.setdefault(key, []).append(row)
    entries, detailed = [], False
    for got in items.values():
        details = _details(got)
        detailed = detailed or bool(details)
        entries.append(_named(got[0]) + (f": {details}" if details else ""))
    # One poster can have a row per Plex server and library.
    one_each = all(len({row.get("season_number") for row in got}) == 1 for got in items.values())
    name = f"{heading}: {len(items)} got {_new_images(rows, one_each, word)}"
    images = dict.fromkeys(
        (key, row.get("season_number"), row.get("source")) for key, got in items.items() for row in got
    )
    lead = _source_line(source for _, _, source in images)
    return line_fields(name, listed(entries, lead, bullets=detailed))


def build_poster_renamerr_embeds(output: Any) -> List[Dict[str, Any]]:
    """Poster Renamerr's run by kind of media, or one line on why there is nothing new."""
    output = output or {}
    fields: List[Dict[str, str]] = []
    for heading, kind, word in _POSTER_SECTIONS:
        if output.get(kind):
            fields += _poster_fields(heading, word, output[kind])
    failed = output.get("failed") or 0
    lines = [] if fields else [md(output.get("empty_text") or "No new posters this run.")]
    if failed:
        lines.append(f"{plural(failed, 'poster')} could not be placed: see the server log")
    down = _not_uploaded(output)
    color = _color(failed or down, fields or output.get("redone"))
    return embeds(None, "\n".join(lines) or None, fields + down, color)


def build_asset_renamerr_embeds(output: Any) -> List[Dict[str, Any]]:
    """Asset Renamerr's applied artwork by type; what it did not apply is only counted."""
    output = output or {}
    fields: List[Dict[str, str]] = []
    left, failed = [], False
    for image_type, entries in output.items():
        if image_type == "server_errors":
            continue
        failed = failed or any(entry.get("failed") for entry in entries)
        applied = [entry for entry in entries if entry.get("applied")]
        heading = _ARTWORK_HEADINGS.get(image_type, image_type)
        if applied:
            lead = _source_line(
                "fanart.tv" if entry.get("source") == "fanart" else None for entry in applied
            )
            lines = listed([titled(entry) for entry in applied], lead)
            fields += line_fields(f"{heading}: {len(applied)} applied", lines)
        if missed := len(entries) - len(applied):
            kind = heading.lower()
            left.append(f"{missed} {kind.removesuffix('s') if missed == 1 else kind}")
    lines = [] if fields else ["No new artwork this run."]
    if left:
        lines.append(f"Not applied: {', '.join(left)}")
    down = _not_uploaded(output)
    return embeds(None, "\n".join(lines) or None, fields + down, _color(failed or down, fields))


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
    return embeds(None, "\n".join(lines), fields, _color(failed, moved))
