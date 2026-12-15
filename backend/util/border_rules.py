"""Plex border rules: which posters a label, genre or collection rule restyles or skips."""

import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from backend.util.config import BorderRule
from backend.util.normalization import normalize_titles
from backend.util.plex_index import PlexMediaIndex
from backend.util.public_error import PublicError

# Rules cover films and series; a season's row carries its series' ids, so it follows the series.
_RULE_TYPES = {"movie": "movie", "show": "show", "tvshow": "show"}
_SECTION_TYPES = ("movie", "show")
_ID_FIELDS = (("tmdb", "tmdb_id"), ("imdb", "imdb_id"), ("tvdb", "tvdb_id"))


class BorderRulesUnreadable(PublicError):
    """The rules could not be matched against Plex, so the border pass must change nothing."""

    public = "the border rules could not be read from Plex, so the border pass changed no poster"


@dataclass
class PlexRules:
    """Each rule's Plex matches; ``known`` (every film and series searched) only when an except rule needs it."""

    rules: List[BorderRule]
    hits: List[PlexMediaIndex]
    known: Optional[PlexMediaIndex] = None

    def pick(self, row: dict) -> Optional[BorderRule]:
        """The first rule that applies to ``row``; an except rule only to a poster Plex has."""
        media_type = _RULE_TYPES.get(row.get("asset_type"))
        if media_type is None:
            return None
        for rule, hits in zip(self.rules, self.hits):
            matched = _resolves(hits, row, media_type)
            if rule.mode != "except":
                if matched:
                    return rule
            elif not matched and self._in_plex(row, media_type):
                return rule
        return None

    def summary(self, used: Sequence[Optional[BorderRule]], bordered: Sequence[dict]) -> str:
        """Posters per rule, from the rule each poster took; with an except rule, the bordered ones Plex doesn't have."""
        counts = Counter(id(rule) for rule in used if rule is not None)
        parts = ", ".join(f"'{rule.name}' {counts[id(rule)]}" for rule in self.rules)
        line = f"Border rules: posters per rule: {parts}."
        if self.known is None:
            return line
        missing = sum(
            1
            for row in bordered
            if row.get("asset_type") in _RULE_TYPES
            and not self._in_plex(row, _RULE_TYPES[row["asset_type"]])
        )
        return f"{line} {missing} not found in Plex take no except rule."

    def _in_plex(self, row: dict, media_type: str) -> bool:
        return self.known is not None and _resolves(self.known, row, media_type)


class EveryPoster(PlexRules):
    """Its one rule on every film and series poster, matching or not: the Assets page's rule preview."""

    def pick(self, row: dict) -> Optional[BorderRule]:
        return self.rules[0] if row.get("asset_type") in _RULE_TYPES else None


def _resolves(index: PlexMediaIndex, row: dict, media_type: str) -> bool:
    """``row`` is in ``index``; by title only for an entry whose ids don't contradict the row's."""
    entries, key = index.resolve(row, media_type=media_type)
    if key != "TITLE":
        return bool(entries)
    return any(not _ids_differ(row, entry) for entry in entries)


def _ids_differ(row: dict, entry: dict) -> bool:
    guids = entry.get("guids") or {}
    return any(
        row.get(field) and guids.get(source) and str(row[field]) != str(guids[source])
        for source, field in _ID_FIELDS
    )


def load_plex_rules(
    rules: Sequence[BorderRule], rows: Sequence[dict], full_config: Any, logger: Any, *, tries: int = 2
) -> Optional[PlexRules]:
    """Match ``rules`` against Plex for ``rows``; None when no rule can apply, BorderRulesUnreadable once the cause is logged."""
    if not rules or not any(row.get("asset_type") in _RULE_TYPES for row in rows):
        return None
    hit_rows: List[List[dict]] = [[] for _ in rules]
    # An except rule applies only to posters Plex has: list every film and series searched.
    known: Optional[List[dict]] = [] if any(r.mode == "except" for r in rules) else None
    searched = False
    for name, sections in _libraries(full_config, tries, logger):
        _search(name, sections, rules, hit_rows, known, logger)
        searched |= bool(sections)
    _need_library(searched, logger)
    return PlexRules(
        list(rules),
        [PlexMediaIndex(found) for found in hit_rows],
        None if known is None else PlexMediaIndex(known),
    )


def rule_values(match: str, full_config: Any, logger: Any) -> List[str]:
    """Every ``match`` tag in the libraries the rules search, one per spelling the rules tell apart, sorted."""
    values: Dict[str, str] = {}
    searched = False
    for name, sections in _libraries(full_config, 1, logger):
        searched |= bool(sections)
        for section in sections:
            try:
                choices = section.listFilterChoices(match)
            except Exception as e:
                logger.error(f"Border rules: could not list the {match}s of Plex '{name}' library '{section.title}': {e}")
                raise BorderRulesUnreadable() from e
            for choice in choices:
                values.setdefault(_fold(choice.title), choice.title)
    _need_library(searched, logger)
    return sorted(values.values(), key=_fold)


def _need_library(searched: bool, logger: Any) -> None:
    if not searched:
        logger.error(
            "Border rules need a film or series library on a Plex server that CHUB may "
            "use: add one in Settings → Instances."
        )
        raise BorderRulesUnreadable()


def _libraries(full_config: Any, tries: int, logger: Any) -> Iterator[Tuple[str, list]]:
    """Each Plex server the rules search, with its film and series libraries that CHUB may use."""
    for name, server in full_config.instances.plex.items():
        if not server.enabled or server.enabled_libraries == []:
            continue  # off, or opted out of every library, in Settings → Instances
        yield name, _sections(name, server, tries, logger)


def _sections(name: str, server: Any, tries: int, logger: Any) -> list:
    """The film and series libraries CHUB may use on Plex ``name``; BorderRulesUnreadable once the cause is logged."""
    from backend.util.plex import connect_plex_with_retry

    if not server.url or not server.api:
        logger.error(f"Border rules: Plex '{name}' has no URL or token in Settings → Instances.")
        raise BorderRulesUnreadable()
    plex = connect_plex_with_retry(
        server.url, server.api, logger, instance_name=name, max_retries=tries, backoff=15
    )
    if plex is None:
        logger.error(
            f"Border rules: Plex '{name}' could not be used (the error above says why). To leave "
            "a server out of the rules, turn off all its libraries in Settings → Instances."
        )
        raise BorderRulesUnreadable()
    enabled = None if server.enabled_libraries is None else {_name(lib) for lib in server.enabled_libraries}
    try:
        return [
            s
            for s in plex.library.sections()
            if s.type in _SECTION_TYPES and (enabled is None or _name(s.title) in enabled)
        ]
    except Exception as e:
        logger.error(f"Border rules: could not search Plex '{name}': {e}")
        raise BorderRulesUnreadable() from e


def _search(
    name: str,
    sections: list,
    rules: Sequence[BorderRule],
    hit_rows: List[List[dict]],
    known: Optional[List[dict]],
    logger: Any,
) -> None:
    """Add each rule's matches in ``sections`` of Plex ``name`` to ``hit_rows`` (and every item to ``known``)."""
    where = f"Plex '{name}'"
    try:
        for section in sections:
            where = f"Plex '{name}' library '{section.title}'"
            if known is not None:
                known.extend(_hit_row(name, section, item) for item in section.all())
            for rule, found in zip(rules, hit_rows):
                where = f"Plex '{name}' library '{section.title}' for {rule.match} '{rule.value}'"
                found.extend(_hit_row(name, section, item) for item in _matches(section, rule))
    except Exception as e:
        logger.error(f"Border rules: could not search {where}: {e}")
        raise BorderRulesUnreadable() from e


def _name(library: str) -> str:
    """A library name as the connector compares it."""
    from backend.util.connector import Connector

    return Connector._normalize_library_name(library)


def _matches(section: Any, rule: BorderRule) -> list:
    """The items in ``section`` with the rule's label, genre or collection, in any letter case."""
    wanted = _fold(rule.value)
    choices = [c for c in section.listFilterChoices(rule.match) if _fold(c.title) == wanted]
    # Only real tags: one the library lacks would reach Plex as raw text (plexapi's fallback).
    return [item for choice in choices for item in section.search(**{rule.match: choice})]


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _hit_row(name: str, section: Any, item: Any) -> dict:
    """A Plex item as a Plex index row: plexapi's search carries each item's ids (includeGuids)."""
    from backend.util.plex import item_guids

    item._autoReload = False  # a None year or no guids would fetch the item again from Plex
    return {
        "plex_id": str(item.ratingKey),
        "instance_name": name,
        "asset_type": section.type,
        "library_name": section.title,
        "title": item.title,
        "normalized_title": normalize_titles(item.title),
        "season_number": None,
        "year": str(getattr(item, "year", None) or ""),
        "guids": item_guids(item),
    }
