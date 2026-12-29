"""Puts each show's episode title cards in Kometa's asset folder, and takes them out."""

import os
import re
import sqlite3
from collections import Counter, defaultdict
from functools import cache
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from backend.modules.episode_cards import Episode, wanted_cards
from backend.util.arr import SonarrClient, create_arr_client
from backend.util.constants import ASSET_IMAGE_EXTENSIONS, plural
from backend.util.database import ChubDB
from backend.util.file_ops import (
    already_in_place,
    inside,
    remove_placed,
    remove_superseded,
    source_mtime,
    stale_link,
)

# PosterRenamerr._put_file: (file, destination, action), an OSError when it fails.
Put = Callable[[str, str, str], None]


def _key(row: dict) -> Episode:
    return row["season_number"], row["episode_number"]


def _code(episode: Episode) -> str:
    return "S{:02d}E{:02d}".format(*episode)


def _folder(row: dict) -> str:
    """The show folder in a placed card's path, whichever layout placed it."""
    parent, name = os.path.split(row["placed_path"])
    stem, code = os.path.splitext(name)[0], _code(_key(row))
    return os.path.basename(parent) if stem == code else stem.removesuffix(f"_{code}")


def _cards_in(root: str) -> Dict[Optional[str], Set[Episode]]:
    """The episodes with a card file in ``root``, by the show folder its name starts with."""
    found: Dict[Optional[str], Set[Episode]] = defaultdict(set)
    try:
        names = os.listdir(root)
    except OSError:
        return found
    for name in names:
        # Capitals only, as Kometa reads them
        card = re.fullmatch(r"(?:(.+)_)?S(\d{2,})E(\d{2,})", os.path.splitext(name)[0])
        if card and name.lower().endswith(ASSET_IMAGE_EXTENSIONS):
            found[card[1]].add((int(card[2]), int(card[3])))
    return found


def cards_there(config: Any) -> Callable[[str], Set[Episode]]:
    """A look-up of the episodes with a card file for the show in a folder, whoever put it there."""
    root = config.destination_dir
    listed = cache(_cards_in)  # the flat layout has all shows in one folder
    if config.asset_folders:
        return lambda folder: listed(os.path.join(root, folder))[None]
    return lambda folder: listed(root)[folder]


def _holds(path: str, file: str, action: str) -> bool:
    """Whether ``path`` holds ``file``'s card already; a dead link holds nothing."""
    try:
        return already_in_place(file, path, action)
    except OSError:
        return False


class CardPlacer:
    """One run's pass over the cards of a set of shows."""

    def __init__(
        self,
        config: Any,
        sonarrs: Dict[str, Any],
        db: ChubDB,
        logger: Any,
        put: Put,
        is_cancelled: Callable[[], bool],
    ) -> None:
        self.config, self.db, self.logger = config, db, logger
        self._sonarrs = sonarrs
        self._put = put
        self._is_cancelled = is_cancelled
        # A drive's card is never moved away: one file can be the card of two episodes.
        action = config.action_type
        self._action = "copy" if action == "move" else action
        self.counts: Dict[str, int] = {
            "placed": 0,
            "current": 0,
            "cleared": 0,
            "outside": 0,  # forgotten where they are: the destination changed since
            "foreign": 0,  # not placed: a file CHUB did not place is there
            "off": 0,  # shows left as they are: their Sonarr is disabled
            "waiting": 0,  # shows left as they are: Sonarr did not answer
            "failed": 0,
        }
        self.error: Optional[Exception] = None  # what stopped the pass
        self.cancelled = False
        self.output: List[dict] = []  # shows that got cards, as rename_file reports one

    def run(
        self, media: Iterable[dict], records: List[dict], only: Optional[Set[int]]
    ) -> None:
        """Bring the shows in ``media``, or ``only`` these ids, in line with ``records``."""
        shows = [
            row
            for row in media
            if row["asset_type"] == "show"
            and row["season_number"] is None
            and row["folder"]
        ]
        # Matched to every show: ``only`` some would hide that two share a title.
        cards = wanted_cards(records, shows, self.logger)
        scanned = {record["file"] for record in records}
        placed = self._placed(shows)
        busy = [
            show
            for show in shows
            if (only is None or show["id"] in only)
            and (show["id"] in cards or show["identity_key"] in placed)
        ]
        for show, owned in self._owned(busy):
            if self._stops():
                break
            self.db.media.set_downloaded(show["id"], owned)
            rows = placed.get(show["identity_key"], {})
            # A card whose source is gone stays, as a poster does.
            kept = {
                episode: row["placed_path"]
                for episode, row in rows.items()
                if row["source_file"] not in scanned
                and os.path.isfile(row["placed_path"])
            }
            wanted = {**kept, **cards.get(show["id"], {})}
            self._settle(show, {e: f for e, f in wanted.items() if e in owned}, rows)

    def _placed(self, shows: List[dict]) -> Dict[str, Dict[Episode, dict]]:
        """The placed cards by show key; under a key no show has, the show with that folder has them."""
        keys = {show["identity_key"] for show in shows}
        by_folder = {show["folder"]: show["identity_key"] for show in shows}
        placed: Dict[str, Dict[Episode, dict]] = {}
        moved, gone = [], []
        rows = self.db.episode_cards.rows()
        for row in sorted(rows, key=lambda row: row["identity_key"] not in keys):
            known = row["identity_key"] in keys
            key = row["identity_key"] if known else by_folder.get(_folder(row))
            if key is None:  # kept while its file is there: the option can still go off
                gone += [] if os.path.lexists(row["placed_path"]) else [row["id"]]
                continue
            held = placed.setdefault(key, {}).setdefault(_key(row), row)
            if held is row:
                moved += [] if known else [(key, row["id"])]
            elif held["placed_path"] == row["placed_path"]:
                gone.append(row["id"])
        if not self.config.dry_run:
            self.db.episode_cards.forget(gone)
            self.db.episode_cards.rekey(moved)
        return placed

    def clear_all(self) -> None:
        """Take out every card CHUB placed: the option is off."""
        for row in self.db.episode_cards.rows():
            if self._stops():
                break
            self._clear(row)

    def _stops(self) -> bool:
        self.cancelled = self.cancelled or self._is_cancelled()
        return self.cancelled

    def notes(self) -> List[str]:
        """What a webhook's job says of cards it could not place."""
        if self.error:
            return ["episode cards skipped, see the log"]
        waiting, failed = self.counts["waiting"], self.counts["failed"]
        return [
            *(["episode cards wait for Sonarr"] if waiting else []),
            *([f"{plural(failed, 'episode card')} failed"] if failed else []),
        ]

    def _owned(self, shows: List[dict]) -> Iterator[Tuple[dict, Set[Episode]]]:
        """Each show its Sonarr can tell of, with the episodes it has a file for."""
        by_sonarr: Dict[str, List[dict]] = {}
        for show in shows:
            by_sonarr.setdefault(show["instance_name"], []).append(show)
        for name, group in by_sonarr.items():
            sonarr = self._sonarrs.get(name)
            if not (sonarr and sonarr.enabled):
                self.counts["off"] += len(group)
                continue
            found = self._episodes(sonarr, [show["arr_id"] for show in group])
            for show in group:
                seasons = found.get(show["arr_id"])
                if seasons is None:
                    self.counts["waiting"] += 1
                    continue
                episodes = (e for season in seasons.values() for e in season)
                yield (
                    show,
                    {
                        (e["seasonNumber"], e["episodeNumber"])
                        for e in episodes
                        if e.get("hasFile")
                    },
                )
            unread = sum(found.get(show["arr_id"]) is None for show in group)
            if unread:
                self.logger.warning(
                    f"Episode cards of {plural(unread, 'show')} stay as they are:"
                    f" '{name}' did not list their episodes"
                )

    def _episodes(self, sonarr: Any, ids: List[int]) -> Dict[int, Any]:
        """Per series id its episodes by season; empty when Sonarr does not answer."""
        client = create_arr_client(sonarr.url, sonarr.api, self.logger)
        if not isinstance(client, SonarrClient):
            return {}
        try:
            return client.get_episodes_by_series(ids)
        finally:
            client.session.close()

    def _settle(
        self, show: dict, wanted: Dict[Episode, str], rows: Dict[Episode, dict]
    ) -> None:
        """Place the ``wanted`` cards, then clear those of ``rows`` not among them."""
        new = []
        tried: Counter = Counter()
        for episode, file in sorted(wanted.items()):
            row = rows.get(episode)
            path = self._path(show, episode, file)
            if row and self._is_current(row, file, path):
                self.counts["current"] += 1
                continue
            kept = row and file == row["placed_path"]
            # A kept card's old copy goes, so the new one cannot link to it.
            outcome = self._place(file, path, "copy" if kept else self._action)
            tried[outcome] += 1
            if outcome != "placed":
                continue
            new.append(
                {
                    "identity_key": show["identity_key"],
                    "season_number": episode[0],
                    "episode_number": episode[1],
                    "source_file": row["source_file"] if kept else file,
                    "source_mtime": row["source_mtime"] if kept else source_mtime(file),
                    "placed_path": path,
                }
            )
        self._report(show, tried)
        if not self.config.dry_run:
            self._record(new)
            for card in new:  # recorded elsewhere now, so the old copy is nobody's
                self._drop_old(rows.get(_key(card)), card["placed_path"])
        for episode, row in rows.items():
            if episode not in wanted:
                self._clear(row)

    def _record(self, new: List[dict]) -> None:
        """Record the ``new`` cards; one that cannot be recorded goes, or it would pass for the user's."""
        try:
            self.db.episode_cards.record(new)
        except sqlite3.Error:
            root, recorded = self.config.destination_dir, self.db.records_placed_path
            for card in new:
                remove_placed(card["placed_path"], root, self.logger, recorded)
            raise

    def _report(self, show: dict, tried: Counter) -> None:
        for outcome, count in tried.items():
            self.counts[outcome] += count
        if tried["foreign"]:
            self.logger.info(
                f"{plural(tried['foreign'], 'episode card')} of {show['title']} not placed:"
                " a file CHUB did not place is there"
            )
        if tried["placed"]:
            message = f"{plural(tried['placed'], 'episode card')} placed"
            shown = {key: show[key] for key in ("title", "year", "folder")}
            self.output.append({**shown, "asset_type": "show", "messages": [message]})

    def _path(self, show: dict, episode: Episode, file: str) -> str:
        """Where Kometa reads the card of ``episode``."""
        name = _code(episode) + os.path.splitext(file)[1].lower()
        if self.config.asset_folders:
            return os.path.join(self.config.destination_dir, show["folder"], name)
        return os.path.join(self.config.destination_dir, f"{show['folder']}_{name}")

    def _is_current(self, row: dict, file: str, path: str) -> bool:
        if row["placed_path"] != path or not os.path.isfile(path):
            return False
        if file == path:
            return True
        return (
            row["source_file"] == file
            and row["source_mtime"] == source_mtime(file)
            and not stale_link(path, self._action)
        )

    def _is_foreign(self, path: str) -> bool:
        """Whether a card no row records has ``path``'s name, in any type: the user's own."""
        stem = os.path.splitext(path)[0]
        return any(
            os.path.isfile(other) and not self.db.episode_cards.holds(other)
            for other in (stem + ext for ext in ASSET_IMAGE_EXTENSIONS)
        )

    def _place(self, file: str, path: str, action: str) -> str:
        """Put ``file`` at ``path``: "placed", "foreign" when the user's own is there, or "failed"."""
        try:
            if self._is_foreign(path):
                return "foreign"
        except sqlite3.Error as e:  # whose file is there is not known
            self.logger.warning(f"Episode card not placed at {path}: {e}")
            return "failed"
        if not inside(path, self.config.destination_dir):
            self.logger.warning(
                f"Episode card not placed: {path} leads out of the asset folder"
            )
            return "failed"
        if self.config.dry_run or _holds(path, file, action):
            return "placed"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self._put(file, path, action)
        except OSError as e:
            self.logger.warning(f"Episode card not placed at {path}: {e}")
            return "failed"
        return "placed"

    def _drop_old(self, row: Optional[dict], path: str) -> None:
        remove_superseded(
            row and row["placed_path"],
            path,
            self.config.destination_dir,
            self.logger,
            self.db.records_placed_path,
        )

    def _clear(self, row: dict) -> None:
        """Take a placed card out: its record first, so only another row keeps the file."""
        path, root = row["placed_path"], self.config.destination_dir
        if not self.config.dry_run:
            self.db.episode_cards.forget([row["id"]])
            recorded = self.db.records_placed_path
            if not remove_placed(path, root, self.logger, recorded):
                self.db.episode_cards.record([row])  # tried again by the next run
                self.counts["failed"] += 1
                return
        if not inside(path, root):
            self.counts["outside"] += 1
        elif self.config.dry_run or not os.path.lexists(path):
            self.counts["cleared"] += 1
