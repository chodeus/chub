"""The Run Summary block poster renamerr prints last, so the end of its log says how the run went."""

from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from backend.util.constants import plural
from backend.util.helper import create_table
from backend.util.upload_posters import server_errors, upload_skip_reason

_ORPHAN_VERBS = {"report": "found (report only)", "move": "moved", "remove": "removed"}

_RENAMES, _BORDER, _UPLOAD = "Posters renamed", "Border replacerr", "Plex upload"
_COUNTED = (_RENAMES, _BORDER, _UPLOAD)

# A step's line and whether the step failed at its job.
Line = Tuple[str, bool]


def _as_is(line: Line) -> Line:
    return line


def _dry(line: Line, dry_run: Any) -> Line:
    """Mark a chained module's line when that module ran as its own dry run."""
    return (f"[DRY RUN] {line[0]}", line[1]) if dry_run else line


def _gdrive_text(summary: Optional[Dict[str, Any]]) -> Line:
    """``summary`` is SyncGDrive.summary, None when the sync stopped before counting its folders."""
    if not summary:
        return "stopped before it counted its folders", True
    total, synced, failed = summary["total"], summary["synced"], summary["failed"]
    if failed:
        return _dry((f"{failed}/{total} folders failed", True), summary.get("dry_run"))
    if not total:
        return "no folders in gdrive_list", False
    if synced < total:
        changes = f", {summary['changes']}" if synced else ""
        return _dry((f"stopped after {synced}/{total} folders{changes}", True), summary.get("dry_run"))
    return _dry((f"{synced}/{total} folders, {summary['changes']}", False), summary.get("dry_run"))


def _arr_text(results: List[Any]) -> Line:
    """``results`` is Connector.update_arr_database's SyncResults; a failed one names its error."""
    if not results:
        return "no arr instances", False
    failed = [r for r in results if not r.success]
    text = f"{len(results) - len(failed)}/{len(results)} instances synced"
    if not failed:
        return text, False
    more = f" (+{len(failed) - 1} more)" if len(failed) > 1 else ""
    return f"{text}, {failed[0].instance_name}: {failed[0].error_message or 'failed'}{more}", True


def _matching_text(counts: Optional[Dict[str, int]]) -> Line:
    """``counts`` is match_assets_to_media's, None when there was nothing to match."""
    if counts is None:
        return "no media or collections to match", False
    matched, review = counts["matched"], counts["needs_review"]
    unmatched = counts["unmatched"]
    text = f"{matched} matched" + (f" ({review} to review)" if review else "")
    if unmatched:
        near = plural(counts["near_miss"], "near miss", "near misses")
        text += f", {unmatched} unmatched ({near})"
    return text, False


def _renames_text(result: Tuple[Dict[str, int], int]) -> Line:
    """``result`` is the renamed count per section and how many posters failed to stage."""
    counts, failed = result
    text = ", ".join(plural(n, kind) for kind, n in counts.items())
    return (f"{text}, {failed} failed", True) if failed else (text, False)


def _orphans_text(result: Dict[str, Any]) -> Line:
    """``result`` is run_orphan_assets_pass's: ``count`` done of ``found``, or ``skipped`` when it could not run."""
    if result.get("skipped"):
        return "skipped, see the cleanarr log", True
    verb = _ORPHAN_VERBS.get(result["mode"], result["mode"])
    text = f"{plural(result['count'], 'orphan')} {verb}"
    missed = result.get("found", result["count"]) - result["count"]
    return (f"{text}, {missed} not {verb}, see the cleanarr log", True) if missed else (text, False)


def _border_text(counts: Optional[Dict[str, int]]) -> Line:
    """``counts`` is BorderReplacerr.run's; None when it had no posters to process."""
    if counts is None:
        return "no posters to process", False
    text = f"{counts['replaced'] + counts['removed']} changed of {counts['processed']} processed"
    line = (f"{text}, {counts['failed']} failed", True) if counts["failed"] else (text, False)
    return _dry(line, counts.get("dry_run"))


def _upload_text(result: Dict[str, Any]) -> Line:
    """``result`` is PosterUploader.run's; a failed one names its first instance error, or why it did not run."""
    payload = result.get("payload") or {}
    failed = payload.get("failed", 0)
    text = f"{payload.get('updated', 0)} uploaded, {failed} failed"
    broken = server_errors(result)
    if broken:
        text += f", {plural(len(broken), 'instance')} with errors ({broken[0]})"
    elif not result.get("success") and not failed:
        text += f" ({upload_skip_reason(result)})"
    return text, bool(failed or broken or not result.get("success"))


def _cards_text(counts: Dict[str, Any]) -> Line:
    """``counts`` is CardLeftovers.run's; a card kept by a fault fails the line."""
    parts = [
        f"{counts['cleared']} cleared",
        plural(counts["reset"], "Plex poster") + " reset",
    ]
    if counts["check"]:
        parts.append(plural(counts["check"], "show") + " to check in Plex")
    if counts["waiting"]:
        parts.append(f"{counts['waiting']} waiting for Plex")
    if counts["failed"]:
        parts.append(f"{counts['failed']} not removed, see the log")
    if counts["left"]:
        parts.append(plural(counts["left"], "file") + " left in place, see the log")
    failed = bool(counts["waiting"] or counts["failed"])
    return _dry((", ".join(parts), failed), counts.get("dry_run"))


def _pass_line(side: Any, parts: List[str], failed: bool, dry_run: bool) -> Line:
    """The line of a RunPass that did something: its ``parts``, then what ended it early."""
    if side.cancelled:
        parts.append("cancelled before the end")
    if side.error:
        parts.append(f"stopped by an error ({side.error}), see the log")
    return _dry((", ".join(parts), failed or bool(side.error)), dry_run)


def _placed_cards_text(result: Tuple[Any, bool]) -> Line:
    """``result`` is a CardPlacer or CardUploader that ran, and whether it was a dry run."""
    cards, dry_run = result
    if not any(cards.counts.values()):
        if cards.error:
            return f"skipped ({cards.error}), see the log", True
        if not cards.cancelled:
            return "no card for an episode you have", False
    parts = (_plex_parts if cards.goes_to == "Plex" else _kometa_parts)(cards.counts)
    if cards.counts["waiting"]:
        shows = plural(cards.counts["waiting"], "show")
        parts.append(f"{shows} waiting for {cards.waits_for}")
    if cards.counts["failed"]:
        parts.append(f"{cards.counts['failed']} failed, see the log")
    failed = bool(cards.counts["waiting"] or cards.counts["failed"])
    return _pass_line(cards, parts, failed, dry_run)


def _music_text(result: Tuple[Any, bool]) -> Line:
    """``result`` is a MusicUploader that ran, and whether it was a dry run."""
    music, dry_run = result
    counts = music.counts
    if music.error and not any(counts.values()):
        return f"skipped ({music.error}), see the log", True
    said = {
        "kept": "left as they are in Plex",
        "none": "with no picture online",
        "unclear": "skipped, another has the same name",
        "later": "left for the next run, the time for lookups is up",
        "waiting": "waiting for an answer, see the log",
        "failed": "failed, see the log",
    }
    parts = [f"{counts['placed']} uploaded", f"{counts['current']} already in Plex"]
    parts += [f"{counts[kind]} {text}" for kind, text in said.items() if counts[kind]]
    failed = bool(counts["waiting"] or counts["failed"])
    return _pass_line(music, parts, failed, dry_run)


def _plex_parts(counts: Dict[str, int]) -> List[str]:
    """What a CardUploader's ``counts`` say, but for what went wrong."""
    parts = [f"{counts['placed']} uploaded", f"{counts['current']} already in Plex"]
    if counts["cleared"]:
        parts.append(f"{counts['cleared']} taken off")
    if counts["kept"]:
        parts.append(f"{counts['kept']} left as they are in Plex")
    if counts["absent"]:
        parts.append(plural(counts["absent"], "show") + " not in a Plex library CHUB uses")
    if counts["off"]:
        parts.append(plural(counts["off"], "show") + " skipped, the Plex server is off")
    return parts


def _kometa_parts(counts: Dict[str, int]) -> List[str]:
    """What a CardPlacer's ``counts`` say, but for what went wrong."""
    parts = [f"{counts['placed']} placed", f"{counts['current']} already in place"]
    if counts["cleared"]:
        parts.append(f"{counts['cleared']} removed")
    if counts["outside"]:
        parts.append(f"{counts['outside']} left outside the asset folder")
    if counts["foreign"]:
        parts.append(f"{counts['foreign']} skipped, a file CHUB did not place is there")
    if counts["off"]:
        parts.append(plural(counts["off"], "show") + " skipped, Sonarr is off")
    return parts


def _assets_text(result: Tuple[Dict[str, List[dict]], Optional[str]]) -> Line:
    """``result`` is match_and_apply_assets' entries by type, and why no Plex server could take them."""
    output, no_server = result
    if not output:
        return "no asset types run", False
    done = [plural(sum(1 for e in entries if e.get("applied")), kind) for kind, entries in output.items()]
    missed = [e for entries in output.values() for e in entries if not e.get("applied")]
    failed = sum(bool(e.get("failed")) for e in missed)
    text = f"{', '.join(done)} applied"
    if no_server:
        text += f" ({no_server})"
    elif absent := len(missed) - failed:
        text += f", {absent} not found in a Plex library"
    if failed:
        text += f", {failed} failed"
    line = text, bool(failed or no_server)
    return _dry(line, any(e.get("dry_run") for entries in output.values() for e in entries))


class RunSummary:
    """One line per recorded step, in run order; each is formatted in ``log``, where a fault costs only its own line."""

    def __init__(self) -> None:
        self.lines: List[Tuple[str, Callable[[Any], Line], Any]] = []
        self._untold: Set[str] = set()

    def _add(self, label: str, text: Callable[[Any], Line], result: Any, untold: Any = False) -> None:
        """``untold`` marks work of the step that the notification's list of posters leaves out."""
        self.lines.append((label, text, result))
        if untold:
            self._untold.add(label)

    def gdrive_not_run(self, reason: str, failed: bool) -> None:
        self._add("GDrive sync", _as_is, (reason, failed))

    def gdrive(self, summary: Optional[Dict[str, Any]]) -> None:
        self._add("GDrive sync", _gdrive_text, summary)

    def arr(self, results: List[Any]) -> None:
        self._add("Arr sync", _arr_text, results)

    def matching(self, counts: Optional[Dict[str, int]]) -> None:
        self._add("Matching", _matching_text, counts)

    def renames(self, counts: Dict[str, int], failed: int) -> None:
        self._add(_RENAMES, _renames_text, (counts, failed))

    def cards(self, counts: Dict[str, Any]) -> None:
        """Only in a run that found episode cards left staged."""
        if any(v for k, v in counts.items() if k != "dry_run"):
            self._add("Episode cards", _cards_text, counts, untold=not counts.get("dry_run"))

    def cards_skipped(self, error: Exception) -> None:
        self._add("Episode cards", _as_is, (f"skipped ({error}), see the log", True))

    def cards_placed(self, cards: Any, wanted: bool, dry_run: bool) -> None:
        """Only where a run places cards (``wanted``), or takes the placed ones out."""
        if wanted or cards.error or any(cards.counts.values()):
            untold = cards.counts["cleared"] and not dry_run
            self._add(f"Cards for {cards.goes_to}", _placed_cards_text, (cards, dry_run), untold)

    def music_art(self, music: Any, dry_run: bool) -> None:
        self._add("Online music art", _music_text, (music, dry_run))

    def orphans(self, result: Dict[str, Any]) -> None:
        # Orphans only listed (report) are the same ones run after run: no news.
        self._add("Orphan cleanup", _orphans_text, result, result.get("mode") != "report" and result.get("count"))

    def border(self, counts: Optional[Dict[str, int]]) -> None:
        self._add(_BORDER, _border_text, counts)

    def upload(self, result: Dict[str, Any]) -> None:
        self._add(_UPLOAD, _upload_text, result)

    def assets(self, output: Dict[str, List[dict]], no_server: Optional[str] = None) -> None:
        self._add("Asset renamerr", _assets_text, (output, no_server))

    def _told(self) -> Iterator[Tuple[str, str, bool]]:
        """Each step's label, its line and whether it failed; a result it cannot read costs only that step's line."""
        for label, text, step_result in self.lines:
            try:
                line, failed = text(step_result)
            except Exception as e:
                line, failed = f"could not summarise this step ({type(e).__name__}: {e})", True
            yield label, line, failed

    def failed_steps(self) -> List[str]:
        """The steps so far that failed at their job, but for those whose failed posters the notification counts."""
        return [label for label, _, failed in self._told() if failed and label not in _COUNTED]

    def untold_work(self) -> List[str]:
        """What the steps so far did that the notification's list of posters leaves out, but for the failed ones."""
        return [f"{label}: {line}" for label, line, failed in self._told() if label in self._untold and not failed]

    def log(
        self,
        logger: Any,
        failure: Optional[BaseException],
        phase_failure: Optional[Tuple[str, BaseException]],
        cancelled: bool,
        dry_run: bool,
    ) -> None:
        """Log the block."""
        logger.info(create_table([["Run Summary"]]))
        if dry_run:
            logger.info("Poster renamerr ran as a dry run.")
        any_failed = False
        for label, line, failed in self._told():
            any_failed = any_failed or failed
            logger.info(f"{label:<17}: {'❌ ' if failed else ''}{line}")
        result = result_text(failure, phase_failure, cancelled, any_failed)
        logger.info(f"{'Result':<17}: {result}")


def result_text(
    failure: Optional[BaseException],
    phase_failure: Optional[Tuple[str, BaseException]],
    cancelled: bool,
    steps_failed: bool = False,
) -> str:
    """The Result line; a step is named only when its own exception ended the run."""
    if failure is None:
        if cancelled:
            return "⏹ cancelled"
        return "⚠ finished, with failures above" if steps_failed else "✅ finished"
    if isinstance(failure, KeyboardInterrupt):
        return "⏹ stopped by keyboard interrupt"
    step = phase_failure[0] if phase_failure and phase_failure[1] is failure else None
    where = f" at {step}" if step else ""
    return f"❌ failed{where}: {str(failure) or type(failure).__name__}"
