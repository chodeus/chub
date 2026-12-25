"""Instance names must differ, even across service types: lookups by bare name rely on it."""

import re
from collections import defaultdict
from typing import Any, Dict, List, Mapping, Optional, Tuple

from backend.util.arr_instances import ARR_TYPES

Entry = Tuple[str, str]  # (service type, instance name)


def _key(name: str) -> str:
    # Matches the loosest lookup (webhook_processor's .strip().lower()).
    return name.strip().lower()


def _entries(instances: Any) -> Dict[str, List[Entry]]:
    found: Dict[str, List[Entry]] = defaultdict(list)
    # Every dict field of InstancesConfig is a service type, so a new one is covered.
    for kind, named in vars(instances).items():
        if isinstance(named, dict):
            for name in named:
                found[_key(name)].append((kind, name))
    return found


def _clash(name: str, others: List[Entry]) -> str:
    named = " and ".join(f"{kind.capitalize()} instance '{n}'" for kind, n in others)
    return (
        f"'{name}' is the same name as the {named}; instance names must differ, "
        "ignoring case, even across services"
    )


def name_taken(
    instances: Any, name: str, kind: str, current: Optional[str] = None
) -> Optional[str]:
    """Why a ``kind`` instance (now ``current``, if renamed) may not be called ``name``."""
    others = [
        e for e in _entries(instances).get(_key(name), []) if e != (kind, current)
    ]
    return _clash(name, others) if others else None


def arr_kind(instances: Any, name: str) -> Optional[str]:
    """The *arr type a bare ``name`` stands for: the first type that has it, switched off or not."""
    return next((k for k in ARR_TYPES if name in (getattr(instances, k, None) or {})), None)


PLEX_TURNED_OFF = "its Plex server is turned off in Settings → Instances"


def turned_off(named: Mapping[str, Any], name: str) -> bool:
    """Whether ``name`` is one of ``named`` and switched off in Settings → Instances."""
    detail = named.get(name)
    return detail is not None and not detail.enabled


def arr_turned_off(instances: Any, name: str) -> bool:
    """Whether the *arr a bare ``name`` stands for is switched off (see arr_kind)."""
    kind = arr_kind(instances, name)
    return kind is not None and turned_off(getattr(instances, kind), name)


def own_name(name: str, kind: str, number: Optional[int] = None) -> str:
    """What CHUB renames a ``kind`` instance to when ``name`` stands for another one."""
    return f"{name} ({kind.capitalize()}{f' {number}' if number else ''})"


def renamed_from(name: str, old: str, kind: str) -> bool:
    """Whether ``name`` is one that CHUB gives a ``kind`` instance called ``old`` (see own_name)."""
    return re.fullmatch(rf"{re.escape(old)} \({kind}( \d+)?\)", name, re.IGNORECASE) is not None


def shadowed(instances: Any, name: str, kind: str) -> Optional[str]:
    """Why the media sync leaves this ``kind`` instance out: its name stands for another one; else None."""
    first = arr_kind(instances, name)
    if kind not in ARR_TYPES or first in (None, kind):
        return None
    return (
        f"The {first.capitalize()} instance is also named '{name}', so CHUB does not sync this "
        "one and its media is missing. Rename one of the two."
    )


def shadowed_instances(instances: Any) -> List[str]:
    """Each switched-on instance the media sync leaves out for its name, with why."""
    return [
        f"{kind.capitalize()} '{name}': {why}"
        for kind in ARR_TYPES
        for name, detail in (getattr(instances, kind, None) or {}).items()
        if getattr(detail, "enabled", True) and (why := shadowed(instances, name, kind))
    ]


def new_shared_name(before: Any, after: Any) -> Optional[str]:
    """Why ``after`` instances must not be saved: an instance newly sharing a name, or None."""
    # Only a new clash is refused, so a config that already has one still saves.
    old = {e for group in _entries(before).values() for e in group}
    for group in _entries(after).values():
        added = [e for e in group if e not in old]
        if added and len(group) > 1:
            return _clash(added[0][1], [e for e in group if e != added[0]])
    return None
