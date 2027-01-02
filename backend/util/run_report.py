"""What a module's run tells the Jobs page: notes, warnings and its notification in plain sections."""

import re
from typing import Any, Dict, Iterable, List, Optional

from backend.util.notification_embeds import BLANK

_ESCAPED = re.compile(r"\\([\\*_~`|\[\]#>+-])")
# A format list that wraps in a diff block goes on in an indented row.
_WRAPPED = " ·     "


def _plain(text: str) -> str:
    return _ESCAPED.sub(r"\1", text)


def _lines(text: str) -> List[str]:
    """A message's rows without its markup; a diff block's as one "Before" and one "After"."""
    lines: List[str] = []
    sides = {"-": "Before", "+": "After"}
    for row in text.replace(BLANK, "").split("\n"):
        if row.startswith("```") or not row:
            continue
        if row[:2] not in ("- ", "+ "):
            lines.append(_plain(row.removeprefix("• ")))
        elif side := sides.pop(row[0], None):
            lines.append(f"{side}: {row[2:]}")
        else:
            lines[-1] = f"{lines[-1]} · {row[2:]}".replace(_WRAPPED, " ")
    return lines


def _extend(lines: List[str], more: List[str]) -> None:
    """Add the rows of the next field; a list cut after a comma goes on in its own row."""
    if lines[-1].endswith(",") and more:
        lines[-1] = f"{lines[-1]} {more.pop(0)}"
    lines += more


def plain_sections(parts: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The embeds of ``message_parts`` as ``{"heading", "lines"}``, the heading "" for text without one."""
    sections: List[Dict[str, Any]] = []
    for part in parts:
        if part.get("description"):
            heading = _plain((part.get("title") or "").partition(": ")[2])
            sections.append({"heading": heading, "lines": _lines(part["description"])})
        for field in part["fields"]:
            if field["name"] == BLANK:
                _extend(sections[-1]["lines"], _lines(field["value"]))
            else:
                sections.append({"heading": _plain(field["name"]), "lines": _lines(field["value"])})
    return sections


class RunReport:
    """The part of a module that words its run for the Jobs page."""

    run_notes: Iterable[str] = ()
    run_warnings: Iterable[str] = ()
    run_sections: Iterable[Dict[str, Any]] = ()

    def _tell(self, kind: str, *items: Any) -> None:
        # Upgradinatorr tells from one thread per instance: append, never read and replace.
        vars(self).setdefault(kind, []).extend(items)

    def note(self, text: str, level: str = "info") -> None:
        """Log ``text`` and show it with the run."""
        getattr(self.logger, level)(text)
        self._tell("run_notes", text)

    def warn(self, text: str, level: Optional[str] = "warning") -> None:
        """Log ``text``, unless ``level`` is None, and show it with the run as a warning."""
        if level:
            getattr(self.logger, level)(text)
        self._tell("run_warnings", text)

    def report(self, module_name: str, output: Any, nothing: str = "") -> None:
        """Show ``module_name``'s message on ``output``, or ``nothing`` after a run that checked all it should."""
        from backend.util.notification_formatting import message_parts

        try:
            sections = plain_sections(message_parts(module_name, output))
        except Exception as e:  # the run's work is done: never fail it over its words
            self.logger.warning(f"This run has no details on the Jobs page: {e}", exc_info=True)
            return
        self._tell("run_sections", *sections)
        if nothing and not (sections or self.run_warnings or self.is_cancelled()):
            self.note(nothing)


def told(module: Any) -> Dict[str, Any]:
    """What ``module``'s run told, for its job's data; without what it had nothing of."""
    words = {
        "dry_run": bool(getattr(module.config, "dry_run", False)),
        "notes": list(module.run_notes),
        "warnings": list(module.run_warnings),
        "report": list(module.run_sections),
    }
    return {key: value for key, value in words.items() if value}
