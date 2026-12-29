"""Episode title cards: which card file each episode of a show gets."""

import os
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from backend.util.constants import card_episodes, plural
from backend.util.database.media_cache import MediaCache
from backend.util.helper import (
    is_id_match_reason,
    is_match,
    loose_title,
    parse_alternate_titles,
)
from backend.util.normalization import normalize_titles

_IDS = ("tvdb_id", "tmdb_id", "imdb_id")
# What is_match reads of a card's record: cards alike in it belong to the same shows.
_IDENTITY = ("title", "normalized_title", "year", *_IDS)

Episode = Tuple[int, int]  # season, episode


class CardPass:
    """What a run's pass over the cards did: its counts, and the shows that got some."""

    goes_to = ""  # who shows the cards
    waits_for = ""  # who a show waits for when it does not answer

    def __init__(
        self, is_cancelled: Callable[[], bool], counts: Dict[str, int]
    ) -> None:
        self._is_cancelled = is_cancelled
        self.counts = counts
        self.error: Optional[Exception] = None  # what stopped the pass
        self.cancelled = False
        self.output: List[dict] = []  # shows that got cards, as rename_file reports one
        self.wanted: Set[Episode] = set()  # the episodes Plex is owed a card for
        # (server, season, episode) of each card a copy of its show has no episode for.
        self.unlisted: Set[Tuple[str, int, int]] = set()

    def _stops(self) -> bool:
        self.cancelled = self.cancelled or self._is_cancelled()
        return self.cancelled

    def _note(self, show: dict, message: str) -> None:
        shown = {key: show[key] for key in ("title", "year", "folder")}
        self.output.append({**shown, "asset_type": "show", "messages": [message]})

    def notes(self) -> List[str]:
        """What a webhook's job says of cards it could not place."""
        if self.error:
            return ["episode cards skipped, see the log"]
        waiting, failed = self.counts["waiting"], self.counts["failed"]
        return [
            *([f"episode cards wait for {self.waits_for}"] if waiting else []),
            *([f"{plural(failed, 'episode card')} failed"] if failed else []),
        ]


def _id_keys(row: dict) -> List[Tuple[str, str]]:
    return [(key, str(row[key]).lower()) for key in _IDS if row.get(key)]


def _show_keys(show: dict) -> set:
    """The ids and titles a card of ``show`` can go by."""
    folder = os.path.basename((show.get("folder") or "").rstrip("/"))
    titles = {show.get("normalized_title"), normalize_titles(folder)}
    titles.add(loose_title(show["title"]))
    titles.update(parse_alternate_titles(show.get("normalized_alternate_titles")))
    return {*_id_keys(show), *(("title", title) for title in titles if title)}


class _Shows:
    """The show rows cards are matched to, looked up by id and title."""

    def __init__(self, media: Iterable[dict], logger: Any) -> None:
        self._logger = logger
        self._by_key: Dict[Tuple[str, str], Dict[int, dict]] = {}
        for row in media:
            if row["asset_type"] != "show" or row["season_number"] is not None:
                continue
            for key in _show_keys(row):
                self._by_key.setdefault(key, {})[row["id"]] = row

    def of(self, record: dict) -> Tuple[bool, List[int]]:
        """Whether an id names ``record``'s show, and its row ids, one per Sonarr."""
        near: Dict[int, dict] = {}
        titles = record["normalized_title"], loose_title(record["title"])
        for key in (*_id_keys(record), *(("title", title) for title in titles)):
            near.update(self._by_key.get(key, {}))
        hits, by_id = [], set()
        for show in near.values():
            matched, reason = is_match(record, dict(show))  # is_match writes to it
            if matched:
                hits.append(show)
                if is_id_match_reason(reason):
                    by_id.add(MediaCache.media_identity(show))
        if by_id:  # and the show's row in a Sonarr that lacks that id
            hits = [show for show in hits if MediaCache.media_identity(show) in by_id]
        else:
            hits = self._by_title(record, hits)
        return bool(by_id), [show["id"] for show in hits]

    def _by_title(self, record: dict, shows: List[dict]) -> List[dict]:
        """The rows of the one show in ``shows``: by exact year, then exact title."""
        fits: Dict[str, List[dict]] = {}
        for show in shows:
            fits.setdefault(MediaCache.media_identity(show), []).append(show)
        for key in ("year", "title"):
            name = str(record[key]).casefold()
            # One row is enough: two Sonarrs can differ on a show's year.
            fits = {
                show: rows
                for show, rows in fits.items()
                if any(str(row.get(key)).casefold() == name for row in rows)
            } or fits
        if len(fits) < 2:
            return [row for rows in fits.values() for row in rows]
        names = sorted(f"{s['title']} ({s.get('year')})" for s, *_ in fits.values())
        self._logger.info(
            f"Episode cards named '{record['title']}' fit {len(fits)} shows"
            f" ({', '.join(names)}) and are not used:"
            " a TVDB id in their names tells which show they are for"
        )
        return []


def show_rows(media: Iterable[dict]) -> List[dict]:
    """The shows' own rows among ``media``, of those with a folder."""
    return [
        row
        for row in media
        if row["asset_type"] == "show"
        and row["season_number"] is None
        and row["folder"]
    ]


def wanted_cards(
    records: Iterable[dict], media: Iterable[dict], logger: Any
) -> Dict[int, Dict[Episode, str]]:
    """Each episode's card file, per row id of the shows in ``media``."""
    shows = _Shows(media, logger)
    owners: Dict[tuple, Tuple[bool, List[int]]] = {}
    found = []
    for record in records:
        numbers = card_episodes(os.path.splitext(os.path.basename(record["file"]))[0])
        if numbers is None:
            continue
        identity = tuple(record[key] for key in _IDENTITY)
        if identity not in owners:
            owners[identity] = shows.of(record)
        by_id, ids = owners[identity]
        # The last drive wins; within it an id, then the card for fewer episodes.
        rank = record["priority"], by_id, -len(numbers[1])
        found.append((rank, ids, numbers, record["file"]))
    wanted: Dict[int, Dict[Episode, str]] = {}
    for _, ids, (season, episodes), file in sorted(found, key=lambda card: card[0]):
        for show_id in ids:
            cards = wanted.setdefault(show_id, {})
            cards.update({(season, episode): file for episode in episodes})
    return wanted
