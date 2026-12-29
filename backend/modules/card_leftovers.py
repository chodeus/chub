"""Episode cards left staged for unmatched shows: cleared; Plex reset if proven."""

import hashlib
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.modules.poster_staging import is_card
from backend.util.connector import Connector
from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.file_ops import inside, is_free, remove_placed
from backend.util.plex import PlexClient
from backend.util.plex_index import PlexMediaIndex
from backend.util.plex_metadata import upload_key

# A Plex server read this run: name, client, snapshot index or None, show libraries.
Server = Tuple[str, PlexClient, Optional[PlexMediaIndex], List[str]]
# PosterRenamerr._current_targets: a row's snapshot entries.
Targets = Callable[[dict, List[PlexMediaIndex]], List[dict]]
# Whether the upload Plex shows (its key, then its bytes on demand) came from the card.
Proof = Callable[[str, Callable[[], Optional[bytes]]], bool]


def leftover_cards(rows: List[dict]) -> List[dict]:
    """Unmatched, unpicked show rows whose staged poster is an episode card."""
    return [
        row
        for row in rows
        if row.get("asset_type") == "show"
        and not (row.get("matched") or row.get("user_confirmed"))
        and row.get("staged_source")
        and is_card(row["staged_source"])
    ]


def _name(row: dict) -> str:
    season = row.get("season_number")
    return f"{row.get('title')}" + ("" if season is None else f" Season {season}")


def _read(path: Optional[str]) -> Optional[bytes]:
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def card_proof(row: dict, card: Optional[str]) -> Proof:
    """The card's bytes as Plex names them, or CHUB's last upload if it was the card."""
    data = _read(card)
    if data is None:
        return lambda shown, fetch: False
    key = upload_key(data)
    # file_hash: the (bordered) file CHUB last uploaded; source_file_hash: its source.
    was_card = row.get("source_file_hash") == hashlib.sha256(data).hexdigest()
    uploaded = row.get("file_hash") if was_card else None

    def ours(shown: str, fetch: Callable[[], Optional[bytes]]) -> bool:
        if shown == key:
            return True
        served = fetch() if uploaded else None
        return served is not None and hashlib.sha256(served).hexdigest() == uploaded

    return ours


class CardLeftovers:
    """One run's pass: per show, Plex first, then the staged card and its record."""

    def __init__(
        self,
        config: Any,
        plex: Dict[str, Any],
        db: ChubDB,
        logger: Any,
        targets: Targets,
        moves: bool,
    ) -> None:
        self.config, self.db, self.logger = config, db, logger
        # Skip a server off, or opted out of all libraries (as border_rules does).
        self.plex = {
            name: server
            for name, server in plex.items()
            if server.enabled and server.enabled_libraries != []
        }
        self._targets = targets
        self._moves = moves  # PosterRenamerr._carries_moves: the card left its source
        self._servers: Optional[List[Server]] = None
        self._down = ""  # the first Plex server that could not be read
        self._stuck: List[str] = []  # shows whose posters a read server failed on
        self._left: Dict[str, str] = {}  # card file outside the asset folder: source
        self.counts = {"cleared": 0, "reset": 0, "check": 0, "waiting": 0, "failed": 0}
        self._to_check: List[str] = []

    def run(self, rows: List[dict]) -> Dict[str, Any]:
        """Settle each leftover card; the counts feed the Run Summary."""
        for row in leftover_cards(rows):
            self._settle(row)
        self._report()
        left = len(self._left)
        return {**self.counts, "left": left, "dry_run": bool(self.config.dry_run)}

    def _settle(self, row: dict) -> None:
        kometa = getattr(self.config, "apply_method", "kometa") != "plex"
        # Plex got these bytes unless bordered or overlaid (asset file or source).
        card = row.get("renamed_file") if kometa else row.get("staged_source")
        copies = self._reset(row, card_proof(row, card))
        if copies is None:
            self.counts["waiting"] += 1
            return
        self.counts["reset"] += copies.count("reset")
        if not copies or {"upload", "only", "none"} & set(copies):
            self._to_check.append(f"{_name(row)} ({self._why(copies)})")
            self.counts["check"] += 1
        outcome = self._clear(row)
        if outcome != "left":  # counted by file, in run()
            self.counts[outcome] += 1

    def _why(self, copies: List[str]) -> str:
        if {"upload", "only"} & set(copies):
            return "an upload still shown"
        if copies:
            return "no poster selected in Plex"
        return "not found in Plex" if self.plex else "no Plex server on in CHUB"

    def _reset(self, row: dict, ours: Proof) -> Optional[List[str]]:
        """Each Plex copy's reset_upload outcome; None while Plex can't say."""
        servers = self._connect()
        if servers is None:
            return None
        copies: List[str] = []
        for name, client, index, shows in servers:
            found = self._targets(row, [index]) if index else []
            for target in found or [{"library_name": lib} for lib in shows]:
                got = client.reset_upload(
                    target["library_name"],
                    target.get("title") or row.get("title"),
                    ours,
                    year=target.get("year", row.get("year")),
                    season_number=row.get("season_number"),
                    plex_id=target.get("plex_id"),
                    dry_run=bool(self.config.dry_run),
                )
                if got is None:
                    self._stuck.append(f"{_name(row)} on '{name}'")
                    return None
                copies += got
        return copies

    def _connect(self) -> Optional[List[Server]]:
        """Every configured Plex server, read once a run; None when one cannot be."""
        if self._servers is None and not self._down:
            servers = []
            for name, instance in self.plex.items():
                server = self._server(name, instance)
                if server is None:
                    self._down = name
                    return None
                servers.append(server)
            self._servers = servers
        return self._servers

    def _server(self, name: str, instance: Any) -> Optional[Server]:
        client = PlexClient(instance.url, instance.api, self.logger)
        if not client.is_connected():
            return None
        try:
            libraries = client.get_libraries()
        except Exception:
            return None  # get_libraries logged why
        norm = Connector._normalize_library_name
        opted = instance.enabled_libraries
        allowed = None if opted is None else {norm(lib) for lib in opted}
        kinds = {
            lib: client.section_type(lib)
            for lib in libraries
            if allowed is None or norm(lib) in allowed
        }
        if None in kinds.values():
            return None  # section_type logged why
        shows = [lib for lib, kind in kinds.items() if kind == "show"]
        snapshot = self.db.plex.get_by_instance(name)
        return name, client, PlexMediaIndex(snapshot) if snapshot else None, shows

    def _clear(self, row: dict) -> str:
        """Forget the staged card: "cleared", "left" (file outside root) or "failed"."""
        placed, media = row.get("renamed_file"), self.db.media
        root = self.config.destination_dir
        # Outside root, e.g. a Kometa-era file: after a move, maybe the only copy.
        left = bool(placed) and os.path.lexists(placed) and not inside(placed, root)
        if left:
            self._left[placed] = row["staged_source"]
        if self.config.dry_run:
            return "left" if left else "cleared"
        if placed and not left:
            media.set_renamed_file(row["id"], None)  # so only other rows keep the file
            # Removed, or put back where a move took it from when that spot is free.
            home = row["staged_source"] if self._moves else None
            home = home if home and is_free(home) else None
            recorded = self.db.records_placed_path
            if not remove_placed(placed, root, self.logger, recorded, home):
                media.set_renamed_file(row["id"], placed)
                return "failed"
        media.clear_staged(row["id"])
        return "left" if left else "cleared"

    def _report(self) -> None:
        if self._left:
            self.logger.warning(
                f"{plural(len(self._left), 'episode card file')} left where this run"
                " does not write; Kometa still applies them if it reads that folder: "
                + "; ".join(f"{p} (came from {s})" for p, s in self._left.items())
            )
        if self._to_check:
            self.logger.warning(
                f"{plural(len(self._to_check), 'show')} had only an episode card as"
                " poster; Plex may still show it. Check each in Plex (Edit > Poster): "
                + "; ".join(self._to_check)
            )
        if self.counts["waiting"]:
            down = self._down
            why = [f"Plex server '{down}' could not be read"] if down else []
            if self._stuck:
                why.append(
                    "Plex could not read the posters of " + ", ".join(self._stuck)
                )
            self.logger.warning(
                f"{plural(self.counts['waiting'], 'episode card')} kept for the next"
                " run: " + "; ".join(why)
            )
