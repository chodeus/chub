"""Uploads each show's episode title cards to Plex, and takes them off."""

import io
import os
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import requests

from backend.modules.episode_cards import CardPass, Episode, show_rows, wanted_cards
from backend.util.config import PosterRenamerrConfig
from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.database.media_cache import MediaCache
from backend.util.file_ops import source_mtime
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from backend.util.plex_metadata import upload_key
from backend.util.upload_posters import (
    PlexConnectionError,
    PosterUploader,
    PosterUploadError,
    upload_index,
)

# Requests in a row Plex may leave unanswered before a run leaves that server.
_UNANSWERED = 3


def _numbers(item: Any) -> Episode:
    """A Plex episode's numbers; vars: plexapi asks Plex again at each look at one it lacks."""
    return vars(item)["parentIndex"], vars(item)["index"]


class CardUploader(CardPass, PosterUploader):
    """One run's pass over the cards of a set of shows, on each server posters go to."""

    goes_to = waits_for = "Plex"

    def __init__(
        self,
        db: ChubDB,
        logger: Any,
        is_cancelled: Callable[[], bool],
        webhook: bool = False,
        config: Optional[PosterRenamerrConfig] = None,
    ) -> None:
        counts = {
            "placed": 0,
            "current": 0,
            "cleared": 0,
            "kept": 0,  # not cleared: Plex shows another picture, or has none of its own
            "absent": 0,  # shows with cards that no server has
            "off": 0,  # shows whose cards stay: their server is disabled
            "waiting": 0,  # shows left as they are: Plex did not answer
            "failed": 0,
        }
        CardPass.__init__(self, is_cancelled, counts)
        PosterUploader.__init__(
            self,
            db,
            logger,
            # A webhook's show is searched live: no walk of the whole library.
            refresh_plex=not webhook or not db.plex.count(),
            verify_skips=webhook,
            config=config,
        )
        self._scanned: Set[str] = set()
        self._walked: Set[str] = (
            set()
        )  # ids of this server's shows, their episodes seen
        self._waiting: Set[str] = set()  # shows Plex could not be asked about
        self._absent: Set[str] = set()
        self._unanswered = 0
        self._cause = ""  # why the first card of a show failed

    def place(
        self, media: Iterable[dict], records: List[dict], only: Optional[Set[int]]
    ) -> None:
        """Bring the shows in ``media``, or ``only`` these ids, in line with ``records``."""
        rows = self.db.card_uploads.rows()
        busy = self._busy(show_rows(media), records, only, rows)
        if not busy:
            return
        servers = self._get_enabled_instances()
        if not servers:
            raise PosterUploadError("no Plex server is on for poster uploads")
        if self.refresh_plex:
            self._update_plex_database(servers)
        self._scanned = {record["file"] for record in records}
        self._absent = {key for key, (_, wanted) in busy.items() if wanted}
        for name in servers:
            index = upload_index(self.db, name)
            here = {r["plex_id"]: r for r in rows if r["instance_name"] == name}
            settle = partial(self._settle_show, index=index, busy=busy, rows=here)
            self._on_server(name, busy, settle, partial(self._see_off, rows=here))
        self.counts["waiting"] = len(self._waiting)
        if not self.cancelled:
            self.counts["absent"] = len(self._absent - self._waiting)

    def clear_all(self) -> None:
        """Give each episode with an uploaded card Plex's own picture: the option is off."""
        servers: Dict[str, Dict[str, List[dict]]] = {}
        for row in self.db.card_uploads.rows():
            shows = servers.setdefault(row["instance_name"], {})
            shows.setdefault(row["show_id"], []).append(row)
        for name, shows in servers.items():
            server = self.full_config.instances.plex.get(name)
            if server is None:  # gone from the settings: nothing left to ask
                self._forget(row for rows in shows.values() for row in rows)
            elif not server.enabled:
                self.counts["off"] += len(shows)
            else:
                self._on_server(name, shows, partial(self._clear_show, shows=shows))
        self.counts["waiting"] = len(self._waiting)

    def _busy(
        self,
        shows: List[dict],
        records: List[dict],
        only: Optional[Set[int]],
        rows: List[dict],
    ) -> Dict[str, Tuple[List[dict], Dict[Episode, str]]]:
        """Each show with cards, now or uploaded before: its rows, one per Sonarr, and its cards."""
        cards = wanted_cards(records, shows, self.logger)
        uploaded = {row["identity_key"] for row in rows}
        same: Dict[str, List[dict]] = {}
        for show in shows:
            same.setdefault(MediaCache.media_identity(show), []).append(show)
        busy = {}
        for key, group in same.items():
            wanted = {e: f for s in group for e, f in cards.get(s["id"], {}).items()}
            named = only is None or any(show["id"] in only for show in group)
            if named and (wanted or key in uploaded):
                busy[key] = group, wanted
                self.wanted |= set(wanted)
        return busy

    def _on_server(
        self,
        name: str,
        shows: Iterable[str],
        settle: Callable[[PlexClient, str], None],
        finish: Callable[[PlexClient], None] = lambda client: None,
    ) -> None:
        """``settle`` each show, then ``finish``; those left when Plex stops answering wait for the next run."""
        self._server, self._unanswered, self._walked = name, 0, set()
        left = list(shows)
        try:
            server = self.full_config.instances.plex.get(name)
            if server is None:
                raise PlexConnectionError("it is not in Settings → Instances")
            with self._get_plex_client(name, server.url, server.api) as client:
                while left and not self._stops():
                    settle(client, left[0])
                    left.pop(0)
                finish(client)
        except PlexConnectionError as e:
            self._waiting.update(left)
            self.logger.warning(
                f"Episode cards wait for the next run, Plex server '{name}': {e}"
            )
        finally:
            self._cleanup_connections()

    def _ask(self, call: Callable[..., Any], *args: Any) -> Any:
        """``call``'s answer, None when it failed; several unanswered in a row end this server's turn."""
        try:
            answer = call(*args)
        except Exception as e:
            self._cause = self._cause or str(e)
            unanswered = isinstance(e, requests.RequestException)
            self._unanswered = self._unanswered + 1 if unanswered else 0
            if self._unanswered == _UNANSWERED:
                raise PlexConnectionError(f"it stopped answering ({e})") from e
            return None
        self._unanswered = 0
        return answer

    def _settle_show(
        self,
        client: PlexClient,
        key: str,
        index: Optional[PlexMediaIndex],
        busy: Dict[str, Tuple[List[dict], Dict[Episode, str]]],
        rows: Dict[str, dict],
    ) -> None:
        """Bring each of a show's copies on this server in line; ``rows``: its uploads not seen yet, by episode."""
        if index is None:
            raise PlexConnectionError("its libraries were not read yet")
        group, wanted = busy[key]
        copies: Dict[str, str] = {}
        for show in group:
            entries, _, miss = self._plex_entries(client, show, index)
            copies.update((str(e["plex_id"]), e["library_name"]) for e in entries)
            if miss.get("action") == "failed":
                self._waiting.add(key)
        if copies:
            self._absent.discard(key)
        else:
            self._miss(wanted)
        for show_id, library in copies.items():
            before = dict(self.counts)
            self._cause = ""
            episodes = self._ask(client.show_episodes, show_id)
            self._miss(wanted, episodes or ())
            if episodes is None:
                self._wait(key, f"of {group[0]['title']} in '{library}'")
                continue
            try:
                self._settle_copy(client, key, show_id, episodes, wanted, rows)
            finally:
                self._report(group[0], library, before)
        for show_id in {
            r["show_id"] for r in rows.values() if r["identity_key"] == key
        }:
            if self._ask(client.show_episodes, show_id) == []:
                self._walked.add(show_id)  # Plex removed that copy

    def _miss(self, wanted: Iterable[Episode], episodes: Iterable[Any] = ()) -> None:
        """Note the ``wanted`` cards with no episode among ``episodes``; a dry run owes none."""
        if self.config.dry_run:
            return
        left = set(wanted) - {_numbers(item) for item in episodes}
        self.unlisted |= {(self._server, *episode) for episode in left}

    def _wait(self, show: str, which: str) -> None:
        self._waiting.add(show)
        self.logger.warning(
            f"Episode cards {which} wait for the next run,"
            f" Plex did not list the episodes: {self._cause}"
        )

    def _settle_copy(
        self,
        client: PlexClient,
        key: str,
        show_id: str,
        episodes: List[Any],
        wanted: Dict[Episode, str],
        rows: Dict[str, dict],
    ) -> None:
        """Upload the ``wanted`` cards to one copy of a show, and see to its other ``rows``."""
        for item in episodes:
            if self._stops():
                return
            season, number = _numbers(item)
            now = {
                "instance_name": self._server,
                "plex_id": str(item.ratingKey),
                "show_id": show_id,
                "identity_key": key,
                "season_number": season,
                "episode_number": number,
            }
            row = rows.pop(now["plex_id"], None)
            file = wanted.get((season, number))
            if file:
                self.counts[self._upload(item, file, row, now)] += 1
            elif row and row["source_file"] in self._scanned:
                self._take_off(client, item, row)
            elif row:  # a card whose source is gone stays, as a poster does
                self._refresh(row, now)
        self._walked.add(show_id)

    def _see_off(self, client: PlexClient, rows: Dict[str, dict]) -> None:
        """Clear the ``rows`` whose episode was in none of the shows walked."""
        left = [row for row in rows.values() if row["show_id"] in self._walked]
        self._clear(client, left, {})

    def _upload(self, item: Any, file: str, row: Optional[dict], now: dict) -> str:
        """Give an episode the card in ``file``: "placed", "current" or "failed"."""
        mtime = source_mtime(file)  # before the read: a card replaced meanwhile is new
        if row and (row["source_file"], row["source_mtime"]) == (file, mtime):
            self._refresh(row, now)
            return "current"
        try:
            with open(file, "rb") as f:
                data = f.read()
        except OSError as e:
            self._cause = self._cause or str(e)
            return "failed"
        key = upload_key(data)
        sent = row is not None and row["upload_key"] == key
        # No mtime: a card whose Overlay label is still on.
        done = sent and row["source_mtime"] is not None
        outcome = "current" if done else "placed"
        if self.config.dry_run:
            return outcome
        card = {**now, "source_file": file, "source_mtime": mtime, "upload_key": key}
        if outcome == "placed":
            # Sent once only: a picture chosen in Plex since then stays.
            if not sent and not self._ask(self._send, item, data):
                return "failed"
            # On record before the next step can fail: Plex shows it now.
            self.db.card_uploads.record({**card, "source_mtime": None})
            if not self._ask(self._drop_overlay, item):
                return "failed"
            self._throttle()
        self.db.card_uploads.record(card)
        return outcome

    @staticmethod
    def _send(item: Any, data: bytes) -> bool:
        item.uploadPoster(filepath=io.BytesIO(data))
        return True

    @staticmethod
    def _drop_overlay(item: Any) -> bool:
        """Kometa then puts its overlay on the card."""
        if any(label.tag == "Overlay" for label in item.labels):
            item.removeLabel("Overlay")
        return True

    def _refresh(self, row: dict, now: dict) -> None:
        """Store what changed of ``row``'s episode in Plex or in the library."""
        if not self.config.dry_run and {**row, **now} != row:
            self.db.card_uploads.record({**row, **now})

    def _take_off(self, client: PlexClient, item: Any, row: dict) -> None:
        """Give an episode Plex's own picture again, unless it shows another than the card."""
        shown = self._ask(
            client.reset_copy,
            item,
            lambda key, _: key == row["upload_key"],
            self.config.dry_run,
        )
        if shown is None:
            self.counts["failed"] += 1
            return
        if shown != "own":
            self.counts["cleared" if shown == "reset" else "kept"] += 1
        if shown != "only":  # that one comes off once Plex has its own
            self._forget([row])

    def _clear_show(
        self, client: PlexClient, show_id: str, shows: Dict[str, List[dict]]
    ) -> None:
        """Take one show's cards off."""
        self._cause, rows = "", shows[show_id]
        episodes = self._ask(client.show_episodes, show_id)
        if episodes is None:
            card = os.path.basename(rows[0]["source_file"])
            self._wait(show_id, f"such as '{card}'")
            return
        self._clear(client, rows, {str(item.ratingKey): item for item in episodes})

    def _clear(
        self, client: PlexClient, rows: List[dict], items: Dict[str, Any]
    ) -> None:
        """Take the cards of ``rows`` off; an episode not in ``items`` moved to another show, or is gone."""
        self._cause, failed = "", self.counts["failed"]
        for row in rows:
            if self._stops():
                break
            key = row["plex_id"]
            item = items.get(key) or self._ask(self._find, client, key)
            if item:
                self._take_off(client, item, row)
            elif item is False:
                self._forget([row])
            else:
                self.counts["failed"] += 1
        if self.counts["failed"] > failed:
            self.logger.warning(f"Episode cards not taken off in Plex: {self._cause}")

    @staticmethod
    def _find(client: PlexClient, plex_id: str) -> Any:
        """The item with this id in Plex, False when there is none."""
        return client.item_by_key(plex_id) or False

    def _forget(self, rows: Iterable[dict]) -> None:
        if not self.config.dry_run:
            self.db.card_uploads.forget([row["id"] for row in rows])

    def _report(self, show: dict, library: str, before: Dict[str, int]) -> None:
        """Log and note what ``show`` got in ``library`` since the counts were ``before``."""
        placed = self.counts["placed"] - before["placed"]
        failed = self.counts["failed"] - before["failed"]
        if failed:
            self.logger.warning(
                f"{plural(failed, 'episode card')} of {show['title']} failed in"
                f" '{library}': {self._cause}"
            )
        if placed:
            self._note(show, f"{plural(placed, 'episode card')} uploaded to {library}")
