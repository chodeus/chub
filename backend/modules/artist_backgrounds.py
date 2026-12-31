"""Gives the artists that show no background in Plex one from fanart.tv or TheAudioDB."""

import io
import json
from collections import defaultdict
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from backend.modules.music_uploader import TRIES, Key, item_key
from backend.modules.run_pass import PlexPass
from backend.util.config import MUSIC_SOURCES, AssetRenamerrConfig, InstanceDetail
from backend.util.connector import Connector
from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.music_art import SOURCE_NAMES, MusicArt
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from backend.util.upload_posters import PlexConnectionError

Background = Tuple[str, str, bytes]  # its source, URL and picture


def listed_artists(
    client: PlexClient, libraries: Iterable[str], detail: Optional[InstanceDetail]
) -> List[dict]:
    """The artists a Plex server has now in ``libraries``, or in all when none is named."""
    named = set(filter(None, libraries))
    return [
        row
        for section in client.collection_sections()
        if section.type == "artist"
        and (not named or section.title in named)
        and Connector.library_opted_in(detail, section.title)
        for row in client.music_rows(section, "artist")
    ]


def _miss_of(source: str) -> str:
    """What ``source``'s misses are kept under: apart from its answers, which stay good for Poster Renamerr."""
    return f"{source}/background"


class ArtistBackgrounds(PlexPass):
    """A run's pass over the artists it has no file for; a copy that shows a background keeps it."""

    late = "Online artist backgrounds wait"

    def __init__(
        self,
        db: ChubDB,
        logger: Any,
        is_cancelled: Callable[[], bool],
        config: AssetRenamerrConfig,
        progress: Callable[[int], None],
    ) -> None:
        super().__init__(is_cancelled, {"placed": 0, "failed": 0}, db, logger, config=config)
        self._progress = progress  # told how much of the pass is done, in percent
        self._turns = 0
        self._rows: Dict[Key, List[dict]] = defaultdict(list)  # those to give one
        self._namesakes: Dict[Key, List[dict]] = defaultdict(list)  # the run's artists
        self._copies: Optional[Dict[Key, List[dict]]] = None  # this server's without one
        self._reached: Dict[Key, Dict[str, str]] = defaultdict(dict)  # library -> why not, or ""
        self._from: Dict[Key, Tuple[str, str]] = {}  # the source and URL of the one it got
        self._entries: Dict[Key, dict] = {}
        self._none: Set[Key] = set()  # no source has one
        self._unheard: Set[Key] = set()  # a source did not answer
        self._unclear: Set[Key] = set()  # another has their name and Plex item
        self._servers = self._get_enabled_instances()

    def place(self, artists: Iterable[dict], every: Iterable[dict]) -> List[dict]:
        """Give ``artists`` a background each and return them as a run's output; ``every`` artist it has tells those of one name apart."""
        self._art = MusicArt(self.full_config, self.db, self.logger)
        if not any(map(self._art.has_key, MUSIC_SOURCES["artist"])):
            return []
        for row in every:
            if row.get("has_content") in (None, 1):
                self._namesakes[item_key(row)].append(row)
        for row in artists:
            if item_key(row) in self._namesakes and not self._decided(item_key(row)):
                self._rows[item_key(row)].append(row)
        if not self._rows:
            return []
        # Those that got no answer last time come last: a few in a row end a source's turn.
        missed = self.db.music_images.missed()
        keys = sorted(
            self._rows,
            key=lambda key: max(missed.get((_miss_of(s), key[1]), "") for s in MUSIC_SOURCES["artist"]),
        )
        self.logger.info(
            f"Looking online for the backgrounds of {plural(len(keys), 'artist')}; this can take up to 30 minutes"
        )
        try:
            for name in self._servers:
                self._copies = None
                self._waiting.update(self._on_server(name, keys, self._settle))
            for key in self._entries.keys() & (self._waiting | self._unheard):
                self._reached[key]["another Plex server"] = "waits for the next run"
                self._record(key)
        finally:
            self._report()
        return self.entries()

    def entries(self) -> List[dict]:
        """What the artists got so far, as a run's output."""
        return list(self._entries.values())

    def _report(self) -> None:
        got = "would be uploaded" if self.config.dry_run else "uploaded"
        self.logger.info(
            f"Online backgrounds: {self.counts['placed']} {got}, {self.counts['failed']} failed; "
            f"no source has one of {plural(len(self._none), 'artist')}, "
            f"{len(self._unclear)} skipped, another has the same name; "
            f"{plural(len(self._waiting | self._unheard), 'artist')} left for the next run"
        )

    def _read_copies(self, client: PlexClient) -> Dict[Key, List[dict]]:
        """This server's artists without a background, by the item each one is."""
        detail = self.full_config.instances.plex.get(self._server)
        try:
            listed = listed_artists(client, self._servers[self._server], detail)
        except Exception as e:
            raise PlexConnectionError(f"it did not list its artists ({e})") from e
        index = PlexMediaIndex(listed)
        owners: Dict[str, Tuple[dict, Set[Key]]] = {}
        for key, rows in self._namesakes.items():
            for entry in (e for row in rows for e in index.resolve_row(row)[0]):
                owners.setdefault(entry["plex_id"], (entry, set()))[1].add(key)
        copies: Dict[Key, List[dict]] = defaultdict(list)
        for entry, keys in owners.values():
            if entry["art"]:
                continue
            if len(keys) == 1:
                copies[keys.pop()].append(entry)
            else:
                self._unclear |= keys & self._rows.keys()
        return copies

    def _settle(self, client: PlexClient, key: Key) -> None:
        self._turns += 1
        if self._turns % 10 == 0:
            self._progress(self._turns * 100 // (len(self._rows) * len(self._servers)))
        if self._copies is None:
            self._copies = self._read_copies(client)
        copies = self._copies.get(key)
        looks = copies and key not in self._none | self._unheard
        background = self._background(key) if looks else None
        if not background:
            return
        for copy in copies:
            self._upload(client, key, copy, background[2])
        if self._reached[key]:
            self._from[key] = background[:2]
            self._record(key)

    def _background(self, key: Key) -> Optional[Background]:
        """The first background of the first source that has one; None when no source has, or one did not answer."""
        answered = False
        for source in filter(self._art.has_key, MUSIC_SOURCES["artist"]):
            asked = self._art.may_ask(source)
            found = self._first(source, self._rows[key][0])
            if found:
                return source, *found
            answered = answered or found is not None
            if found is None and self._art.has_key(source):  # else its key was refused just now
                if asked:
                    self.db.music_images.put(_miss_of(source), key[1], None)
                self._unheard.add(key)
                self.logger.debug(
                    f"The background of {self._rows[key][0]['title']} waits: {SOURCE_NAMES[source]} did not answer"
                )
                return None
        (self._none if answered else self._unheard).add(key)
        return None

    def _first(self, source: str, row: dict) -> Optional[Tuple]:
        """The URL and bytes of ``source``'s best background that can be had; () when it has none, None when it did not answer."""
        urls = self._art.pictures(source, row, background=True)
        if urls is None:
            return None
        for url in urls[:TRIES]:
            data = b"not downloaded" if self.config.dry_run else self._art.download(source, url)
            if data is None:
                return None
            if data:
                return url, data
        return ()

    def _upload(self, client: PlexClient, key: Key, copy: dict, data: bytes) -> None:
        """Upload to one copy, unless it got a background, or the user a say, since it was listed."""
        library = f"{self._server}/{copy['library_name']}"
        why = ""
        if not self.config.dry_run:
            self._cause = ""
            found = self._ask(self._find, client, copy["plex_id"])
            if found and (found.art or self._decided(key)):
                return
            if not found or not self._ask(self._send, found, data):
                # The cause can name Plex's address, so only the log gets it.
                why = "Plex no longer has it" if found is False else "the upload failed"
                name = self._rows[key][0]["title"]
                self.logger.warning(f"No background for {name} in '{library}': {self._cause or why}")
        self.counts["failed" if why else "placed"] += 1
        self._reached[key][library] = self._reached[key].get(library) or why

    @staticmethod
    def _send(item: Any, data: bytes) -> bool:
        item.uploadArt(filepath=io.BytesIO(data))
        return True

    def _decided(self, key: Key) -> bool:
        """Whether the user picked this artist's background, or marked it as not needed, in any of the run's Lidarrs."""
        rows = self._namesakes[key]
        now = [self.db.media_asset_matches.get_one("media", row["id"], "background") or {} for row in rows]
        return any(match.get("user_confirmed") or match.get("ignored") for match in now)

    def _record(self, key: Key) -> None:
        """Store what an artist got on the servers so far, and keep it for the notification."""
        source, url = self._from[key]
        reached = self._reached[key]
        landed = sorted(library for library, why in reached.items() if not why)
        failed = [f"{why} ({library})" for library, why in reached.items() if why]
        detail = "; ".join([", ".join(landed)] * bool(landed) + failed)
        for row in () if self.config.dry_run else self._rows[key]:
            self.db.media_asset_matches.upsert(
                target_kind="media",
                target_id=row["id"],
                image_type="background",
                source=source,
                matched_url=url,
                applied_method="plex",
                applied_path=", ".join(landed) or None,
                applied_libraries=json.dumps(landed) if landed else None,
                match_status="failed" if failed else "applied",
                detail=detail,
                unless_locked=True,
            )
        self._entries[key] = {
            "title": self._rows[key][0]["title"],
            "year": None,
            "season_number": None,
            "artist": None,
            "source": source,
            "applied": bool(landed),
            "failed": not landed,
            "dry_run": self.config.dry_run,
            "reason": detail,
        }
