"""Plex border rules: which posters a label, genre or collection rule restyles or skips."""

from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from backend.util.config import BorderRule
from backend.util.plex_index import PlexMediaIndex
from backend.util.public_error import PublicError

# Rules cover films and series; a season's row carries its series' ids, so it follows the series.
_RULE_TYPES = {"movie": "movie", "show": "show", "tvshow": "show"}
_SECTION_TYPES = ("movie", "show")

PlexKey = Tuple[str, str]  # (Plex instance, ratingKey)


class BorderRulesUnreadable(PublicError):
    """The rules could not be matched against Plex, so the run must change nothing."""

    public = "the border rules could not be read from Plex, so no poster was changed"


@dataclass
class PlexRules:
    """Each rule with the Plex items it matches, and CHUB's index of each Plex server."""

    rules: List[BorderRule]
    hits: List[Set[PlexKey]]
    indexes: List[Tuple[str, PlexMediaIndex]]

    def pick(self, row: dict) -> Optional[BorderRule]:
        """The first rule that applies to ``row``; None when none does or Plex doesn't have it."""
        return self._first(self._plex_keys(row))

    def summary(self, rows: Sequence[dict]) -> str:
        """Posters per rule, and how many Plex doesn't have."""
        picked: Counter = Counter()
        missing = 0
        for row in rows:
            keys = self._plex_keys(row)
            if row.get("asset_type") in _RULE_TYPES and not keys:
                missing += 1
            rule = self._first(keys)
            if rule is not None:
                picked[rule.name] += 1
        parts = [f"'{name}' {count}" for name, count in picked.items()] or ["none"]
        return (
            f"Border rules: posters per rule: {', '.join(parts)}; "
            f"{missing} not found in Plex follow no rule."
        )

    def _first(self, keys: Set[PlexKey]) -> Optional[BorderRule]:
        if not keys:
            return None
        for rule, hits in zip(self.rules, self.hits):
            if bool(keys & hits) != (rule.mode == "except"):
                return rule
        return None

    def _plex_keys(self, row: dict) -> Set[PlexKey]:
        media_type = _RULE_TYPES.get(row.get("asset_type"))
        if media_type is None:
            return set()
        keys: Set[PlexKey] = set()
        for name, index in self.indexes:
            entries, _key = index.resolve(row, media_type=media_type)
            keys.update((name, str(e.get("plex_id"))) for e in entries)
        return keys


def load_plex_rules(
    rules: Sequence[BorderRule], full_config: Any, db: Any, logger: Any
) -> Optional[PlexRules]:
    """Match ``rules`` against Plex; None without rules, BorderRulesUnreadable once the cause is logged."""
    if not rules:
        return None
    hits: List[Set[PlexKey]] = [set() for _ in rules]
    searched: Dict[str, List[str]] = {}
    for name, server in full_config.instances.plex.items():
        if server.enabled_libraries == []:
            continue  # opted out of every library in Settings → Instances
        libraries = _search(name, server, rules, hits, logger)
        if libraries:  # an empty list would make the index refresh read the whole server
            searched[name] = libraries
    if not searched:
        logger.error(
            "Border rules need a film or series library on a Plex server that CHUB may "
            "use: add one in Settings → Instances."
        )
        raise BorderRulesUnreadable()
    rows = _indexed_rows(db, full_config, logger, searched, set().union(*hits))
    indexes = [(name, PlexMediaIndex(entries)) for name, entries in rows.items()]
    return PlexRules(list(rules), hits, indexes)


def _search(
    name: str, server: Any, rules: Sequence[BorderRule], hits: List[Set[PlexKey]], logger: Any
) -> List[str]:
    """Add each rule's matches on Plex ``name`` to ``hits``; returns the libraries searched."""
    from backend.util.plex import connect_plex_with_retry

    if not server.url or not server.api:
        logger.error(f"Border rules: Plex '{name}' has no URL or token in Settings → Instances.")
        raise BorderRulesUnreadable()
    plex = connect_plex_with_retry(server.url, server.api, logger, instance_name=name)
    if plex is None:
        logger.error(f"Border rules: could not connect to Plex '{name}'.")
        raise BorderRulesUnreadable()
    where = f"Plex '{name}'"
    try:
        sections = [
            s
            for s in plex.library.sections()
            if s.type in _SECTION_TYPES
            and (server.enabled_libraries is None or s.title in server.enabled_libraries)
        ]
        for section in sections:
            for rule, found in zip(rules, hits):
                where = f"Plex '{name}' library '{section.title}' for {rule.match} '{rule.value}'"
                found.update((name, str(item.ratingKey)) for item in _matches(section, rule))
    except Exception as e:
        logger.error(f"Border rules: could not search {where}: {e}")
        raise BorderRulesUnreadable() from e
    return [s.title for s in sections]


def _matches(section: Any, rule: BorderRule) -> list:
    """The items in ``section`` with the rule's label, genre or collection; none when the library has no such tag."""
    wanted = rule.value.lower()
    choice = next(
        (c for c in section.listFilterChoices(rule.match) if c.title.lower() == wanted),
        None,
    )
    # A tag the library lacks would reach Plex as raw text (plexapi's fallback): ask only for a real one.
    return section.search(**{rule.match: choice}) if choice else []


def _indexed_rows(
    db: Any, full_config: Any, logger: Any, searched: Dict[str, List[str]], matched: Set[PlexKey]
) -> Dict[str, List[dict]]:
    """CHUB's Plex index rows per server, holding every matched item; BorderRulesUnreadable if one stays missing."""
    from backend.util.plex_refresh import refresh_plex_cache_if_stale, walk_plex_libraries

    try:
        refresh_plex_cache_if_stale(db, full_config, logger, searched)
        rows = {name: db.plex.get_by_instance(name) or [] for name in searched}
        stale = {name for name, _id in matched - _keys(rows)}
        if stale:
            # Matched items the index lacks (added since it was read): read those servers again.
            walk_plex_libraries(db, logger, {name: searched[name] for name in stale})
            rows.update({name: db.plex.get_by_instance(name) or [] for name in stale})
    except Exception as e:
        logger.error(f"Border rules: could not update CHUB's Plex index: {e}")
        raise BorderRulesUnreadable() from e
    missing = matched - _keys(rows)
    if missing:
        logger.error(
            f"Border rules: {len(missing)} Plex item(s) the rules match are not in CHUB's Plex "
            "index after reading Plex again, so the rules can't tell which posters they are."
        )
        raise BorderRulesUnreadable()
    return rows


def _keys(rows: Dict[str, List[dict]]) -> Set[PlexKey]:
    return {(name, str(r.get("plex_id"))) for name, entries in rows.items() for r in entries}
