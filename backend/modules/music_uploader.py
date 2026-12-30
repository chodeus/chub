"""Puts online pictures on the artists and albums in Plex that a source ranks above the user's own files, or that have none."""

import os
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from backend.modules.poster_staging import Drives, out_of_reach
from backend.modules.run_pass import PlexPass
from backend.util.config import MUSIC_SOURCES, PosterRenamerrConfig
from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.music_art import SOURCE_NAMES, MusicArt
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from backend.util.plex_metadata import upload_key
from backend.util.upload_posters import PlexConnectionError, PosterUploadError

LOCAL = "local"  # the user's own files, in a config's list of sources

# What an item shows in Plex, as stored in music_art.
SHOWS_NONE = "none"  # no picture
_PLACED = "placed"  # the one CHUB uploaded
_CHOSEN = "chosen"  # one that somebody put over CHUB's
SHOWS_POOR = "poor"  # Last.fm's
_KEPT = "kept"  # any other
_REPLACED = {
    SHOWS_NONE,
    SHOWS_POOR,
    _PLACED,
}  # by an online picture, whatever the settings

_TRIES = 3  # pictures of a source tried when the first ones can't be had

Key = Tuple[str, str]  # an artist's or album's kind and MusicBrainz id


@dataclass
class _Item:
    """One artist or album: its row in each Lidarr that has it, and the sources to ask for a picture."""

    rows: List[dict] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)
    file_next: bool = False  # the user's own file comes after them
    picked: str = ""  # the URL of the picture picked by hand, of its one source

    def is_among(self, only: Optional[Set[int]]) -> bool:
        """Whether one of its rows is in ``only``; None stands for them all."""
        return only is None or any(row["id"] in only for row in self.rows)

    @property
    def name(self) -> str:
        row = self.rows[0]
        artist = f"{row['parent_title']} - " if row.get("parent_title") else ""
        return f"{artist}{row['title']}"

    @property
    def year(self) -> str:
        # An album row's year is its artist's.
        return str(self.rows[0].get("release_date") or "")[:4]


def item_key(row: Dict[str, Any]) -> Key:
    """The item a media row is of; without a MusicBrainz id each row is its own."""
    mbid = str(row.get("musicbrainz_id") or "").lower()
    return row["asset_type"], mbid or f"row {row['id']}"


class MusicUploader(PlexPass):
    """One run's pass over the artists and albums, on each server posters go to."""

    late = "Online music art waits"

    def __init__(
        self,
        db: ChubDB,
        logger: Any,
        is_cancelled: Callable[[], bool],
        config: Optional[PosterRenamerrConfig] = None,
        drives: Drives = (),
    ) -> None:
        counts = {
            "placed": 0,
            "current": 0,
            "kept": 0,  # left with the picture they have
            "none": 0,  # no source has a picture
            "unclear": 0,  # not told apart from another of the same name
            "later": 0,  # left for the next run: this one's time is up
            "waiting": 0,  # left for the next run: a source or Plex did not answer
            "failed": 0,
        }
        super().__init__(is_cancelled, counts, db, logger, config=config)
        # Media rows whose file stays out of this run: files are off, or an online picture goes before it, or may.
        self.claimed: Set[int] = set()
        # Those of them whose staged file is not used any more.
        self.outranked: Set[int] = set()
        self._drives = drives  # the dirs scanned for the user's own files
        # Servers with music that do not list an item asked for: an import can be new to them.
        self.unlisted: Set[str] = set()
        self._items: Dict[Key, _Item] = {}
        self._asked: Set[Key] = set()
        self._copies: Optional[Dict[Key, List[dict]]] = None  # this server's
        self._has_music = False  # this server has a music library that CHUB may use
        self._records: Dict[str, dict] = {}  # this server's, by ratingKey
        self._seen: Dict[str, dict] = {}  # records to store when the server is done
        self._later: Set[Key] = set()
        self._file_goes: Set[Key] = set()  # nothing online goes before their file

    def notes(self) -> List[str]:
        """What a webhook's job says of pictures it could not place."""
        if self.error:
            return ["online music art stopped, see the log"]
        waiting, failed = self.counts["waiting"], self.counts["failed"]
        return [
            *(["online music art waits for the next run"] if waiting else []),
            *([f"{plural(failed, 'online music picture')} failed"] if failed else []),
        ]

    def place(self, media: Iterable[dict], only: Optional[Set[int]] = None) -> None:
        """Give the artists and albums in ``media``, or of them ``only`` those with these row ids, their online pictures."""
        self._art = MusicArt(self.full_config, self.db, self.logger)
        self._read_items(media, only)
        asked = [
            key
            for key, item in self._items.items()
            if item.sources and item.is_among(only)
        ]
        if not asked:
            return
        self._asked = set(asked)
        servers = self._get_enabled_instances()
        if not servers:
            raise PosterUploadError("no Plex server is on for poster uploads")
        left = set(asked)  # all of them when this breaks half way
        try:
            # Those that got no answer last time come last: a few in a row end a source's
            # turn. Then artists first: time can run out.
            missed = self.db.music_images.missed()
            asked.sort(
                key=lambda key: (self._last_miss(key, missed), key[0] == "album")
            )
            records = self.db.music_art.rows()
            left = {k for name in servers for k in self._visit(name, asked, records)}
        finally:
            for key in left - self._file_goes:
                self._hold(self._items[key])
        self.counts["later"] = len(self._later - self._waiting)
        self.counts["waiting"] = len(self._waiting)

    def _last_miss(self, key: Key, missed: Dict[Tuple[str, str], str]) -> str:
        """When a source of an item last gave nothing usable for it; "" when none did."""
        item = self._items[key]
        return max(
            missed.get((source, self._art.asked_id(source, item.rows[0])), "")
            for source in item.sources
        )

    def _visit(self, name: str, asked: List[Key], records: List[dict]) -> List[Key]:
        """One server's turn; returns the items it did not get to."""
        self._copies, self._has_music = None, False
        self._records = {r["plex_id"]: r for r in records if r["instance_name"] == name}
        left = self._on_server(name, asked, self._settle)
        self._save_seen(name)
        return left

    def _sources(self, kind: str) -> List[str]:
        """The order set for ``kind``, without the sources that need a key and have none."""
        order = getattr(self.config, f"{kind}_sources")
        return [s for s in order if s == LOCAL or self._art.has_key(s)]

    def _read_items(self, media: Iterable[dict], only: Optional[Set[int]]) -> None:
        """Collect ``media``'s artists and albums that have music, each with the sources to ask for it; files are claimed of ``only`` these rows."""
        for source in sorted({*self.config.artist_sources, *self.config.album_sources}):
            if source != LOCAL and not self._art.has_key(source):
                self.logger.warning(
                    f"{SOURCE_NAMES[source]} is not asked for music art: it has no key in Settings"
                )
        orders = {kind: self._sources(kind) for kind in MUSIC_SOURCES}
        items: Dict[Key, _Item] = defaultdict(_Item)
        for row in media:
            if row["asset_type"] in MUSIC_SOURCES:
                items[item_key(row)].rows.append(row)
        for key, item in items.items():
            order = orders[key[0]]
            files = [row for row in item.rows if self._has_file(row)]
            picks = [
                row
                for row in item.rows
                if row.get("picked_url") or (row.get("user_confirmed") and row in files)
            ]
            if picks:
                last = max(picks, key=lambda row: row.get("matched_at") or "")
                item.picked = last.get("picked_url") or ""
                order = [last["picked_source"] if item.picked else LOCAL]
            if LOCAL not in order and item.is_among(only):
                self._claim(item)
            if files and LOCAL in order:
                order, item.file_next = order[: order.index(LOCAL)], True
            if not all(row.get("ignored") for row in item.rows):
                item.sources = [source for source in order if source != LOCAL]
            if any(row.get("has_content") in (None, 1) for row in item.rows):
                self._items[key] = item

    def _has_file(self, row: dict) -> bool:
        """Whether a row has a file of the user's: matched now, or before and since moved to where it is staged, or out of reach."""
        if row.get("matched"):
            return True
        staged = row.get("renamed_file")
        if staged and os.path.isfile(staged):
            return True
        return out_of_reach(row.get("original_file"), self._drives)

    def _hold(self, item: _Item) -> None:
        self.claimed.update(row["id"] for row in item.rows)

    def _claim(self, item: _Item) -> None:
        self._hold(item)
        self.outranked.update(row["id"] for row in item.rows if row.get("renamed_file"))

    def _read_copies(self, client: PlexClient) -> Dict[Key, List[dict]]:
        """This server's artists and albums, by the item each one is."""
        kinds = {kind for kind, _ in self._asked}
        listed: List[dict] = []
        self._cause = ""
        sections = self._ask(client.collection_sections)
        for section in sections or ():
            if section.type != "artist" or not self._opted_in(section.title):
                continue
            self._has_music = True
            for kind in sorted(kinds):
                rows = self._ask(client.music_rows, section, kind)
                if rows is None:
                    raise PlexConnectionError(
                        f"it did not list its music ({self._cause})"
                    )
                listed += rows
        if sections is None:
            raise PlexConnectionError(f"it did not list its libraries ({self._cause})")
        index = PlexMediaIndex(listed)
        found: Dict[str, Tuple[dict, List[Key]]] = {}
        for key, item in self._items.items():
            entries = [e for row in item.rows for e in index.resolve_row(row)[0]]
            for plex_id, entry in {e["plex_id"]: e for e in entries}.items():
                found.setdefault(plex_id, (entry, []))[1].append(key)
        copies: Dict[Key, List[dict]] = defaultdict(list)
        for entry, keys in found.values():
            owner = self._owner(entry, keys)
            if owner:
                copies[owner].append(entry)
            elif self._asked.intersection(keys):
                self.counts["unclear"] += 1
        return copies

    def _owner(self, entry: dict, keys: List[Key]) -> Optional[Key]:
        """Which of ``keys`` a Plex item is; an album and its title song share a name."""
        if len(keys) > 1:
            keys = [key for key in keys if self._items[key].year == entry["year"] != ""]
        return keys[0] if len(keys) == 1 else None

    def _replaces_any(self, item: _Item) -> bool:
        """Whether an item's own picture gives way too: a file of the user's would go over it as well."""
        replaces_all = self.config.music_online_replaces == "all"
        return bool(item.picked) or item.file_next or replaces_all

    def _state(self, client: PlexClient, copy: dict, mbid: str) -> Optional[str]:
        """What a copy shows in Plex; None when Plex did not say."""
        was = self._record_of(copy, mbid)
        if not copy["thumb"]:
            return self._saw(copy, mbid, SHOWS_NONE)
        if was.get("thumb") == copy["thumb"]:
            return was["state"]
        ours = bool(was.get("upload_key"))  # also once Plex showed no picture
        if copy["asset_type"] == "album" and not ours:
            return self._saw(copy, mbid, _KEPT)
        # Read again: another import's job can have placed it since this pass began.
        self._records[copy["plex_id"]] = self.db.music_art.of(
            self._server, copy["plex_id"]
        )
        was = self._record_of(copy, mbid)
        ours = bool(was.get("upload_key"))
        item = self._ask(self._find, client, copy["plex_id"])
        if not item:
            return None if item is None else _KEPT  # gone since it was listed
        shown = self._ask(self._shown, item)
        if shown is None:
            return None
        locked = any(f.name == "thumb" and f.locked for f in item.fields)
        if ours and shown["key"] == was["upload_key"]:
            state = _PLACED
        elif locked:  # as an upload or a pick in Plex leaves it
            state = _CHOSEN if ours else _KEPT
        else:
            state = SHOWS_POOR if shown["provider"] == "lastfm" else _KEPT
        self._store(copy, mbid, {**was, "state": state, "thumb": copy["thumb"]})
        return state

    @staticmethod
    def _shown(item: Any) -> Dict[str, Optional[str]]:
        """The key and the provider of the picture ``item`` shows, as Plex names them."""
        shown = next((p for p in item.posters() if p.selected), None)
        return {
            "key": getattr(shown, "ratingKey", None),
            "provider": getattr(shown, "provider", None),
        }

    def _record_of(self, copy: dict, mbid: str) -> dict:
        """The copy's record; Plex can give a removed item's number to another."""
        was = self._records.get(copy["plex_id"]) or {}
        return was if was.get("musicbrainz_id") == mbid else {}

    def _record(self, copy: dict, mbid: str, shown: dict) -> dict:
        return {
            "source": None,
            "upload_key": None,
            **shown,
            "instance_name": self._server,
            "plex_id": copy["plex_id"],
            "musicbrainz_id": mbid,
        }

    def _store(self, copy: dict, mbid: str, shown: dict) -> None:
        self._seen.pop(copy["plex_id"], None)
        if not self.config.dry_run:
            self.db.music_art.record([self._record(copy, mbid, shown)])

    def _saw(self, copy: dict, mbid: str, state: str) -> str:
        """Note a state the listing alone tells, without the ``thumb``: nobody looked at the picture."""
        was = self._record_of(copy, mbid)
        if was.get("state") != state:
            shown = {**was, "state": state, "thumb": None}
            self._seen[copy["plex_id"]] = self._record(copy, mbid, shown)
        return state

    def _save_seen(self, server: str) -> None:
        """Store what this server's listing told, but over nothing written since, and forget the items it no longer has."""
        seen, self._seen = self._seen, {}
        if self._copies is None or self.config.dry_run:
            return
        rows = self.db.music_art.rows()
        now = {r["plex_id"]: r for r in rows if r["instance_name"] == server}
        self.db.music_art.record(
            record
            for plex_id, record in seen.items()
            if now.get(plex_id, {}) == self._records.get(plex_id, {})
        )
        listed = {
            copy["plex_id"] for copies in self._copies.values() for copy in copies
        }
        kinds = {kind for kind, _ in self._asked}  # Plex listed no others
        unlisted = {mbid for kind, mbid in self._items if kind not in kinds}
        gone = {
            plex_id: was["state"]
            for plex_id, was in self._records.items()
            if plex_id not in listed
            and was["musicbrainz_id"] not in unlisted
            and was["state"] not in (_PLACED, _CHOSEN)
        }
        self.db.music_art.drop(server, gone)

    def _settle(self, client: PlexClient, key: Key) -> None:
        """Bring each of an item's copies on this server in line with its sources."""
        if self._copies is None:
            self._copies = self._read_copies(client)
        item, copies = self._items[key], self._copies.get(key, [])
        if self._has_music and not copies and not self.config.dry_run:
            self.unlisted.add(self._server)
        self._cause = ""
        any_goes = self._replaces_any(item)
        open_to = []
        for copy in copies:
            state = self._state(client, copy, key[1])
            if state is None:
                self._wait(key, f"Plex did not answer ({self._cause})")
                return
            source = self._record_of(copy, key[1]).get("source")
            if state == _CHOSEN:  # it goes only for a picture picked in CHUB since
                goes = bool(item.picked) and source != item.picked
            else:
                goes = state in _REPLACED or any_goes
            if goes:
                open_to.append((copy, source if state == _PLACED else None))
                continue
            self.counts["kept"] += 1
            if state == _CHOSEN:
                self._claim(item)  # a file of the user's would go over it
        if open_to:
            self._offer(client, key, open_to)

    def _offer(
        self, client: PlexClient, key: Key, open_to: List[Tuple[dict, Optional[str]]]
    ) -> None:
        """Give the copies in ``open_to``, each with the source of CHUB's picture on it, that of the first source with one."""
        item = self._items[key]
        for source in item.sources:
            wanted = item.picked or source
            left = [(copy, had) for copy, had in open_to if had != wanted]
            if len(left) < len(open_to):
                self.counts["current"] += len(open_to) - len(left)
                self._claim(item)
            if not left:
                return
            open_to = left
            asked = self._art.may_ask(source)
            data = self._picture(source, item)
            if data is None:
                if not item.picked and not self._art.has_key(source):
                    continue  # refused just now: as a source without its key
                if asked:
                    mbid = self._art.asked_id(source, item.rows[0])
                    self.db.music_images.put(source, mbid, None)
                self._wait(key, f"{SOURCE_NAMES[source]} did not answer", source)
                return
            if data:
                self._hold(item)
                for copy, _ in open_to:
                    self._upload(client, key, copy, source, data)
                return
        if item.file_next:
            self._file_goes.add(key)
            return
        placed = sum(1 for _, had in open_to if had)
        self.counts["current"] += placed
        self.counts["none"] += len(open_to) - placed

    def _picture(self, source: str, item: _Item) -> Optional[bytes]:
        """The picked picture, or ``source``'s best that can be had; b"" when it has none, None when it did not answer."""
        urls = (
            [item.picked] if item.picked else self._art.pictures(source, item.rows[0])
        )
        if not urls:
            return None if urls is None else b""
        if self.config.dry_run:
            return b"not downloaded"
        for url in urls[:_TRIES]:
            data = self._art.download(source, url, keyless=bool(item.picked))
            if data or data is None:
                return data
        return b""

    def _wait(self, key: Key, why: str, source: str = "") -> None:
        """Leave an item to the next run, its file too: the source not heard goes before it."""
        self._hold(self._items[key])
        if source and self._art.time_is_up:
            self._later.add(key)
            return
        self._waiting.add(key)
        # One warning was logged when the source was given up.
        log = self.logger.debug if source in self._art.off else self.logger.warning
        log(f"The picture of {self._items[key].name} waits for the next run: {why}")

    def _picked_since(self, item: _Item) -> bool:
        """Whether an online picture was picked, or unlocked, since this pass read the rows."""
        now = [self.db.media.get_by_id(row["id"]) or row for row in item.rows]
        return any(
            new["picked_url"] != row["picked_url"] for new, row in zip(now, item.rows)
        )

    def _upload(
        self, client: PlexClient, key: Key, copy: dict, source: str, data: bytes
    ) -> None:
        """Upload a picture to one copy and count it: "placed" or "failed", "kept" when its own changed meanwhile."""
        if self.config.dry_run:
            self.counts["placed"] += 1
            return
        item, library = self._items[key], copy["library_name"]
        found = self._ask(self._find, client, copy["plex_id"])
        if found and (found.thumb != copy["thumb"] or self._picked_since(item)):
            self.counts["kept"] += 1  # somebody may have picked it: the next run looks
            return
        if not found or not self._ask(self._send, found, data):
            why = self._cause or "Plex no longer has it"
            self.logger.warning(f"No picture for {item.name} in '{library}': {why}")
            self.counts["failed"] += 1
            return
        # It is in Plex: counted before a step below can fail.
        self.counts["placed"] += 1
        name = SOURCE_NAMES[source]
        told = f"{name} picture uploaded to {library}"
        self._note(item.rows[0], told, source=name, in_plex=True)
        self._claim(item)
        # Plex's name for the picture shows at the next run.
        self._store(
            copy,
            key[1],
            {
                "state": _PLACED,
                "thumb": None,
                "source": item.picked or source,
                "upload_key": upload_key(data),
            },
        )
        self.db.media.forget_uploads([row["id"] for row in item.rows])
        if key[0] == "artist":
            self._lock_artist_art(client, copy)
        self._ask(self._drop_overlay, found)
        self._throttle()
