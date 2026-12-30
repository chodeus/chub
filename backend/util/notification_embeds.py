"""What each module's Discord/Notifiarr embeds are built from: limits, escaping, capped lists."""

import re
from typing import Any, Dict, List, Optional

from backend.util.constants import NOTIFICATION_ITEM_CAP

# Discord's title cap is 256; the rest is room for the " (part i of n)" suffix.
TITLE_CHARS = 200
FIELD_NAME_LIMIT = 256
FIELD_VALUE_LIMIT = 1024
DESCRIPTION_LIMIT = 4096
EMBED_FIELD_LIMIT = 25
# Discord rejects an embed over 6000 characters; the rest covers footer and part suffix.
EMBED_CHAR_BUDGET = 5500
BLANK = "\u200b"
# Past this many, names without a detail of their own share rows instead of a bullet each.
BULLET_LIMIT = 10

# A reason or an error in a list: long enough to say what is wrong.
REASON_CHARS = 200

RED = 0xE74C3C
GREEN = 0x2ECC71

# Brackets too: an escaped [ can't open a masked link.
_MARKDOWN = str.maketrans({char: f"\\{char}" for char in "\\*_~`|[]"})


def outcome_color(failed: Any, changed: Any) -> Optional[int]:
    """Red for a failure, green for a change, else None: the destination's own colour."""
    return RED if failed else GREEN if changed else None


def md(text: Any) -> str:
    return str(text).translate(_MARKDOWN)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def more_line(count: int) -> str:
    return f"…and {count} more — see the server log"


def titled(row: Dict[str, Any]) -> str:
    """``Dune (2021)``, escaped; the title alone without a year."""
    year = row.get("year")
    return md(f"{row.get('title') or 'Unknown'}{f' ({year})' if year else ''}")


def took(seconds: float) -> str:
    """``5s``, ``6m 52s``, ``1h 2m``."""
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {rest}s" if minutes else f"{rest}s"


def line_fields(name: str, lines: List[str]) -> List[Dict[str, str]]:
    """Lines packed into as few fields as fit, the name on the first only."""
    chunks: List[List[str]] = [[]]
    for line in lines:
        line = clip(line, FIELD_VALUE_LIMIT)
        if chunks[-1] and len("\n".join(chunks[-1] + [line])) > FIELD_VALUE_LIMIT:
            chunks.append([])
        chunks[-1].append(line)
    return [
        {"name": clip(name, FIELD_NAME_LIMIT) if i == 0 else BLANK, "value": "\n".join(c)}
        for i, c in enumerate(chunks)
    ]


def _rows(names: List[str], used: int) -> List[str]:
    """Names joined by commas, a new row only where the field is full; ``used`` is taken already."""
    # A name that opens a row must not read as a heading, a quote or a list.
    names = [re.sub(r"^([#>+-])", r"\\\1", name) for name in names]
    rows = [names[0]]
    for name in names[1:]:
        if used + len(rows[-1]) + len(name) + 3 > FIELD_VALUE_LIMIT:
            rows[-1] += ","
            rows.append(name)
            used = 0
        else:
            rows[-1] += f", {name}"
    return rows


def listed(entries: List[str], lead: str = "", bullets: bool = False) -> List[str]:
    """``lead``, then the first NOTIFICATION_ITEM_CAP escaped entries and how many are left out."""
    shown = entries[:NOTIFICATION_ITEM_CAP]
    if bullets or len(entries) <= BULLET_LIMIT:
        lines = [f"• {entry}" for entry in shown]
    else:
        lines = _rows(shown, len(lead) + 1 if lead else 0)
    if len(entries) > len(shown):
        lines.append(more_line(len(entries) - len(shown)))
    return [lead, *lines] if lead else lines


def embeds(
    title: Optional[str],
    description: Optional[str],
    fields: List[Dict[str, str]],
    color: Optional[int] = None,
    quiet: bool = False,
) -> List[Dict[str, Any]]:
    """Fields split across embeds by Discord's limits; no title means the module's name, no colour the
    destination's. ``quiet`` marks a message that only says nothing happened."""
    description = clip(description, DESCRIPTION_LIMIT) if description else None
    parts = [{"title": title, "description": description, "fields": []}]
    size = len(title or "") + len(description or "")
    for field in fields:
        cost = len(field["name"]) + len(field["value"])
        current = parts[-1]["fields"]
        if current and (
            len(current) >= EMBED_FIELD_LIMIT or size + cost > EMBED_CHAR_BUDGET
        ):
            parts.append({"title": title, "description": None, "fields": []})
            size = len(title or "")
        parts[-1]["fields"].append(field)
        size += cost
    for index, part in enumerate(parts, 1):
        if len(parts) > 1:
            part["part"] = f" (part {index} of {len(parts)})"
        if color is not None:
            part["color"] = color
        if quiet:
            part["quiet"] = True
    return parts
