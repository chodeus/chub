# backend/util/poster_self_heal/notify.py
"""Poster Self Heal's Discord/Notifiarr embed, registered through the extension manifest."""

from typing import Any, Dict, List

from backend.util.constants import plural
from backend.util.notification_embeds import embeds, outcome_color

_OUTCOMES = (
    ("applied", "applied"),
    ("proposed", "proposed for review"),
    ("pending", "to pick by hand"),
    ("failed", "could not be applied"),
)


def build_poster_self_heal_embeds(output: Any) -> List[Dict[str, Any]]:
    """One embed that says what a healer run did and what waits for the user."""
    o = output if isinstance(output, dict) else {}
    did = ", ".join(f"{o[key]} {text}" for key, text in _OUTCOMES if o.get(key))
    lines = [f"{plural(o.get('scanned') or 0, 'poster')} scanned: {did or 'nothing to fix'}"]
    if o.get("open"):
        lines.append(f"{o['open']} open for review")
    color = outcome_color(o.get("failed"), o.get("applied"))
    return embeds(None, "\n".join(lines), [], color, quiet=not did)
