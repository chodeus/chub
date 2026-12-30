"""Every module's Discord/Notifiarr message: its run's output as the embeds a reader sees."""

import datetime
import os
from collections import Counter
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from backend.util.constants import plural
from backend.util.notification_embeds import (
    REASON_CHARS,
    RED,
    clip,
    embeds,
    line_fields,
    listed,
    md,
    outcome_color,
    titled,
    took,
)
from backend.util.poster_notifications import (
    build_asset_renamerr_embeds,
    build_poster_renamerr_embeds,
    build_sync_gdrive_embeds,
)
from backend.util.rename_checks import HELD_FILES_HINT
from backend.util.upgradinatorr_notification import build_upgradinatorr_embeds

Embeds = List[Dict[str, Any]]
# Past this many lists a message carries their headings only.
SECTION_LIMIT = 8


def _message(
    lines: Iterable[str],
    fields: Iterable[Dict[str, str]] = (),
    color: Optional[int] = None,
    quiet: bool = False,
) -> Embeds:
    text, fields = "\n".join(lines), list(fields)
    return embeds(None, text or None, fields, color, quiet) if text or fields else []


def _sections(sections: List[Tuple[str, List[str]]]) -> List[Dict[str, str]]:
    """A field per ``(heading, entries)``, or the headings alone when there are too many lists."""
    if len(sections) > SECTION_LIMIT:
        headings = [md(heading) for heading, _ in sections]
        return line_fields("Titles: see the server log", listed(headings, bullets=True))
    return [f for heading, entries in sections for f in line_fields(md(heading), listed(entries))]


def _local_time(iso: Any) -> str:
    """An ISO timestamp in the server's zone (YYYY-MM-DD HH:MM TZ), else as given."""
    try:
        when = datetime.datetime.fromisoformat(iso).astimezone()
    except (TypeError, ValueError):
        return str(iso)
    return when.strftime("%Y-%m-%d %H:%M %Z")


def _renamed(item: Dict[str, Any]) -> str:
    """``folder and 2 files``: what one item had renamed; "" for nothing."""
    parts = ["folder"] if item.get("new_path_name") else []
    if files := len(item.get("file_info") or {}):
        parts.append(plural(files, "file"))
    return " and ".join(parts)


def _build_renameinatorr(output: Any) -> Embeds:
    """Renameinatorr's renames and problems by title; held and blocked ones only counted."""
    items = [item for run in output.values() for item in run.get("data", [])]
    stopped = [
        f"Stopped on {md(run.get('server_name'))}: {md(run['stopped'])}"
        for run in output.values()
        if run.get("stopped")
    ]
    lines = list(stopped)
    if held := sum(bool(item.get("held")) for item in items):
        lines.append(
            f"{plural(held, 'folder rename')} held: the new name would drop a year, an id or the "
            "title, or leave an id empty, or a file rename would change more than the title. "
            "See the server log"
        )
    if held_files := sum(len(item.get("held_files") or {}) for item in items):
        lines.append(
            f"{plural(held_files, 'file rename')} held: more than the title would change. "
            f"See the server log. {HELD_FILES_HINT}"
        )
    if blocked := sum(bool(item.get("blocked")) for item in items):
        lines.append(f"{plural(blocked, 'folder')} not renamed: see the server log for why")
    renamed = [f"{titled(item)}: {what}" for item in items if (what := _renamed(item))]
    problems = [
        f"{titled(item)}: {md(clip('; '.join(item['problems']), REASON_CHARS))}"
        for item in items
        if item.get("problems")
    ]
    fields: List[Dict[str, str]] = []
    if renamed:
        fields += line_fields(f"Renamed: {len(renamed)}", listed(renamed, bullets=True))
    if problems:
        fields += line_fields(f"Problems: {len(problems)}", listed(problems, bullets=True))
    return _message(lines, fields, outcome_color(stopped or problems, renamed))


def _build_health_checkarr(output: Any) -> Embeds:
    """What Health Checkarr deleted, or would delete, per instance; no message for none."""
    if not output:
        return []
    verb = "would be deleted" if any(item.get("dry_run") for item in output) else "deleted"
    grouped: Dict[str, List[str]] = {}
    left = [titled(item) for item in output if item.get("failed")]
    for item in (item for item in output if not item.get("failed")):
        name = item.get("instance_name") or item.get("config_instance_name") or "Unknown Instance"
        grouped.setdefault(name, []).append(titled(item))
    sections = [(f"{name}: {len(rows)} {verb}", rows) for name, rows in grouped.items()]
    if left:
        sections.append((f"{len(left)} could not be deleted: see the server log", left))
    lines = ["No longer listed on TMDB or TVDB."]
    return _message(lines, _sections(sections), outcome_color(left, grouped))


_QUEUE_OUTCOMES = {
    "moved": "moved to the post-import category",
    "would_move": "would be moved to the post-import category",
    "failed": "could not be checked or moved",
}


def _build_queue_cleanarr(output: Any) -> Embeds:
    """Queue Cleanarr's moves and failures per instance (None: unread); what needs the user is a count."""
    found = Counter(row["status"] for rows in output.values() for row in rows or [])
    unread = [md(instance) for instance, rows in output.items() if rows is None]
    sections = []
    for instance, rows in output.items():
        for status, outcome in _QUEUE_OUTCOMES.items():
            titles = [md(row["title"]) for row in rows or [] if row["status"] == status]
            if titles:
                tally = f"{plural(len(titles), 'stuck torrent')} {outcome}"
                sections.append((f"{instance}: {tally}", titles))
    lines = [f"The queue of {instance} could not be read: see the server log" for instance in unread]
    if left := found["needs_you"]:
        verb = "needs" if left == 1 else "need"
        lines.append(f"{plural(left, 'stuck download')} {verb} you: see the server log")
    return _message(lines, _sections(sections), outcome_color(unread or found["failed"], found["moved"]))


def _build_tagarr(output: Any) -> Embeds:
    """Tagarr's tag changes, listed per instance."""
    changes = [(name, change) for name, result in output.items() for change in result["changes"]]
    unread = sum(result["unread"] for result in output.values())
    unfinished = [md(name) for name, result in output.items() if result["incomplete"]]
    lines = [f"Could not finish {name}: see the server log" for name in unfinished]
    if unread:
        lines.append(f"{plural(unread, 'item')} could not be fully checked: see the server log")
    sections = [
        (f"{name}: {change['tally']}", [md(title) for title in change["titles"]])
        for name, change in changes
    ]
    return _message(lines, _sections(sections), outcome_color(unfinished or unread, changes))


def _build_nohl(output: Any) -> Embeds:
    """Nohl's counts; the titles are a finding of the scan, not a change it made."""
    scanned = (output.get("scanned") or {}).values()
    summary = output.get("summary") or {}
    lines = []
    for key, name, one, files in (
        ("movies", "Movies", "title", "total_scanned_movies"),
        ("series", "Shows", "title", "total_scanned_series"),
    ):
        titles = sum(len(results.get(key) or []) for results in scanned)
        if titles:
            count = plural(summary.get(files, 0), "file")
            lines.append(f"{name}: {plural(titles, one)} with {count} not hardlinked")
    searched = [
        plural(count, one)
        for key, one in (("total_resolved_movies", "movie"), ("total_resolved_series", "episode"))
        if (count := summary.get(key, 0))
    ]
    refused, unread = summary.get("total_refused", 0), len(output.get("unread") or [])
    if searched:
        lines.append(f"Searched: {', '.join(searched)}")
    elif (found := summary.get("total_found", 0)) > refused:
        lines.append(f"{plural(found - refused, 'file')} not hardlinked, none searched")
    if refused:
        lines.append(f"{plural(refused, 'file')} could not be replaced: see the server log")
    if unread:
        lines.append(f"{plural(unread, 'folder')} could not be read: see the server log")
    return _message(
        lines or ["All scanned files are hardlinked."],
        color=outcome_color(refused or unread, searched),
        quiet=not lines,
    )


def _build_labelarr(output: Any) -> Embeds:
    """The titles each label was added to or removed from."""
    changes: Dict[Tuple[str, str], List[str]] = {}
    for item in output:
        for label, action in item["add_remove"].items():
            changes.setdefault((label, action), []).append(titled(item))
    sections = [
        (f"{label}: {'added to' if action == 'add' else 'removed from'} {plural(len(rows), 'item')}", rows)
        for (label, action), rows in changes.items()
    ]
    failed = sum(bool(item.get("failed")) for item in output)
    lines = [f"{plural(failed, 'item')} could not be changed: see the server log"] if failed else []
    return _message(lines, _sections(sections), outcome_color(failed, changes))


_NESTARR_ISSUES = {
    "arr_not_in_plex": "In the ARR, not in Plex",
    "plex_not_in_arr": "In Plex, not in the ARR",
    "unmatched_in_plex": "Unmatched in Plex",
    "plex_match_incomplete": "Match incomplete in Plex",
    "stray_folder": "Stray folders",
    "stray_file": "Stray files",
    "extra_video_in_folder": "Extra video files",
    "missing_file": "Missing files",
}


def _build_nestarr(output: Any) -> Embeds:
    """Nestarr's issues, counted by kind: a finding of the scan, not a change it made."""
    if not output:
        return _message(["No issues found."], quiet=True)
    kinds = Counter(issue["type"] for issue in output)
    lines = [f"{plural(len(output), 'issue')} found: see the server log"]
    lines += [
        # The nested kinds read well as they are: "artist_in_movie".
        f"• {_NESTARR_ISSUES.get(kind) or kind.replace('_', ' ').capitalize()}: {n}"
        for kind, n in kinds.most_common()
    ]
    return _message(lines)


def _build_jduparr(output: Any) -> Embeds:
    """A line per folder: how many files were linked again, and what went wrong."""
    lines, failed, linked, quiet = [], False, False, True
    for item in output:
        dirs = item.get("source_dirs") or [item.get("source_dir", "Unknown")]
        label = ", ".join(os.path.basename(os.path.normpath(path)) or path for path in dirs)
        did = []
        if item.get("linked_count"):
            did.append(f"{plural(item['linked_count'], 'file')} relinked")
        elif item.get("sub_count") and not item.get("failed"):
            did.append(f"{plural(item['sub_count'], 'file')} to relink")
        if item.get("failed"):
            did.append(f"{plural(len(item['failed']), 'file')} still not linked")
        if item.get("error"):
            did.append(md(clip(item["error"], REASON_CHARS)))
        lines.append(f"{md(label)}: {', '.join(did) or 'nothing to relink'}")
        failed = failed or bool(item.get("failed") or item.get("error"))
        linked = linked or bool(item.get("linked_count"))
        quiet = quiet and not did
    return _message(listed(lines, bullets=True), color=outcome_color(failed, linked), quiet=quiet)


_CLEANED = {"move": "moved", "remove": "removed", "restore": "restored", "clear": "cleared"}


def _build_poster_cleanarr(output: Any) -> Embeds:
    """What each pass that found files did with them, by count and size."""
    lines, changed = [], False
    for name, key in (
        ("Bloat images", "bloat"),
        ("Orphan assets", "orphan"),
        ("Stale duplicates", "stale"),
    ):
        part = output.get(key) or {}
        if part.get("count", 0) > 0:
            did = _CLEANED.get(part.get("mode") or output.get("mode"))
            changed = changed or bool(did)
            size = part.get("size_human", "0 B")
            lines.append(f"{name}: {plural(part['count'], 'file')} {did or 'found'} ({size})")
    if unlisted := (output.get("bloat") or {}).get("unlisted", 0):
        lines.append(f"{plural(unlisted, 'folder')} could not be read: see the server log")
    if shortfall := output.get("shortfall"):
        lines.append(f"{shortfall[:1].upper()}{shortfall[1:]}: see the server log")
    lines.append(f"Finished in {took(output.get('elapsed') or 0)}")
    return _message(lines, color=outcome_color(unlisted or shortfall, changed))


def _build_plex_maintenance(output: Any) -> Embeds:
    """The transcoder files cleared and how each Plex task ended."""
    lines, dry_run = [], output.get("dry_run")
    cleared = output.get("photo_transcoder") or {}
    if count := cleared.get("count", 0):
        did = "would be cleared" if dry_run else "cleared"
        size = cleared.get("size_human", "0 B")
        lines.append(f"PhotoTranscoder: {plural(count, 'file')} {did} ({size})")
    tasks = output.get("maintenance") or {}
    words = {"success": "done", "dry run": "would run"}
    lines += [
        f"{task}: {words.get(status, 'failed, see the server log')}" for task, status in tasks.items()
    ]
    failed = [status for status in tasks.values() if status not in words]
    if kept := cleared.get("failed", 0):
        lines.append(f"PhotoTranscoder: {plural(kept, 'file')} could not be cleared, see the server log")
    if not_run := output.get("not_run"):
        lines.append(f"Not run: {', '.join(not_run)}, see the server log")
    return _message(lines, color=outcome_color(failed or kept or not_run, True))


def _build_border_replacerr(output: Any) -> Embeds:
    """The borders replaced and removed, and the posters that failed."""
    did = [
        f"{plural(output[key], 'border')} {key}" for key in ("replaced", "removed") if output.get(key)
    ]
    lines = [", ".join(did)]
    if output.get("active_holiday"):
        lines.append(f"Holiday: {md(output['active_holiday'])}")
    if failed := output.get("failed"):
        lines.append(f"{plural(failed, 'poster')} failed: see the server log")
    return _message(lines, color=outcome_color(failed, did))


def _build_unmatched_assets(output: Any) -> Embeds:
    """Counts only: it changes nothing."""
    table = (output.get("summary") if isinstance(output, dict) else None) or []
    rows = [row for row in table[1:] if isinstance(row, (list, tuple)) and len(row) >= 4]
    if not rows:
        return _message(["No media to check yet."], quiet=True)
    lines = [
        f"{md(row[0])}: {row[2]} of {row[1]} unmatched" + (f" ({row[3]} complete)" if row[1] else "")
        for row in rows
    ]
    last = output.get("last_match")
    when = f" ({_local_time(last)})" if last else ""
    lines.append(f"Based on Poster Renamerr's last match{when}")
    return _message(lines, quiet=not any(row[2] for row in rows))


def _build_error_notify(output: Any) -> Embeds:
    """A logged error in short; its traceback stays in the log."""
    from backend.modules import MODULES

    module = output.get("source_module")
    source = module.replace("_", " ").title() if module in MODULES else "CHUB"
    lines = [md(clip(output.get("error_message") or "Unknown error", 500))]
    if output.get("last"):
        lines.append("Details: see the server log. More errors this hour may only be there.")
    else:
        lines.append("Details: see the server log")
    return embeds(f"{source}: error", "\n".join(lines), [], RED)


_BUILDERS: Dict[str, Callable[[Any], Embeds]] = {
    "poster_renamerr": build_poster_renamerr_embeds,
    "asset_renamerr": build_asset_renamerr_embeds,
    "sync_gdrive": build_sync_gdrive_embeds,
    "upgradinatorr": build_upgradinatorr_embeds,
    "renameinatorr": _build_renameinatorr,
    "health_checkarr": _build_health_checkarr,
    "queue_cleanarr": _build_queue_cleanarr,
    "tagarr": _build_tagarr,
    "nohl": _build_nohl,
    "labelarr": _build_labelarr,
    "nestarr": _build_nestarr,
    "jduparr": _build_jduparr,
    "poster_cleanarr": _build_poster_cleanarr,
    "plex_maintenance": _build_plex_maintenance,
    "border_replacerr": _build_border_replacerr,
    "unmatched_assets": _build_unmatched_assets,
    "error_notify": _build_error_notify,
}


def message_parts(module_name: str, output: Any) -> Embeds:
    """The embeds ``module_name``'s run is told in; [] when there is nothing to send."""
    # Lazy import: this module loads during core init, before extensions are ready.
    from backend.extensions import extension_notification_formatters

    builder = {**_BUILDERS, **extension_notification_formatters()}.get(module_name)
    return builder(output) if builder else []
