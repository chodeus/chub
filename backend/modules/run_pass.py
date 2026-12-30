"""What the side passes of a poster run share: their outcome, and a turn at each Plex server."""

import io
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

import requests

from backend.util.config import PosterRenamerrConfig
from backend.util.database import ChubDB
from backend.util.plex import PlexClient
from backend.util.upload_posters import PlexConnectionError, PosterUploader

# Requests in a row Plex may leave unanswered before a run leaves that server.
_UNANSWERED = 3


def add_placed(
    output: Dict[str, List[dict]], placed: Iterable[dict]
) -> Dict[str, List[dict]]:
    """``output``, a run's posters by asset type, with what its passes ``placed``."""
    for item in placed:
        output[item["asset_type"]] = [*(output.get(item["asset_type"]) or []), item]
    return output


def written_posters(
    output: Dict[str, List[dict]], border_counts: Optional[Dict[str, Any]]
) -> Dict[str, List[dict]]:
    """``output`` without the posters the border pass could not write."""
    failed = set((border_counts or {}).get("failed_files") or [])
    return {kind: [row for row in rows if row.get("file") not in failed] for kind, rows in output.items()}


class RunPass:
    """What a run's pass did: its counts, and the items that got something."""

    def __init__(
        self, is_cancelled: Callable[[], bool], counts: Dict[str, int]
    ) -> None:
        self._is_cancelled = is_cancelled
        self.counts = counts
        self.error: Optional[Exception] = None  # what stopped the pass
        self.cancelled = False
        self.output: List[dict] = []  # items that got something, as rename_file's

    def notes(self) -> List[str]:
        """What a webhook's job says of what the pass could not do."""
        return []

    def _stops(self) -> bool:
        self.cancelled = self.cancelled or self._is_cancelled()
        return self.cancelled

    def _note(self, row: dict, message: str, **got: Any) -> None:
        """Keep what ``row`` got: ``message`` for the log, ``got`` for the notification."""
        shown = {key: row[key] for key in ("title", "year", "folder", "asset_type")}
        shown["artist"] = row.get("parent_title")
        self.output.append({**shown, "messages": [message], **got})


class PlexPass(RunPass, PosterUploader):
    """A pass that uploads pictures item by item, a Plex server at a time."""

    late = ""  # "<what it places> wait", for the log

    def __init__(
        self,
        is_cancelled: Callable[[], bool],
        counts: Dict[str, int],
        db: ChubDB,
        logger: Any,
        webhook: bool = False,
        config: Optional[PosterRenamerrConfig] = None,
    ) -> None:
        RunPass.__init__(self, is_cancelled, counts)
        PosterUploader.__init__(
            self,
            db,
            logger,
            # A webhook's item is searched live, so it walks the library only when none is stored.
            refresh_plex=not webhook or not db.plex.count(),
            verify_skips=webhook,
            config=config,
        )
        self._waiting: Set[Any] = set()  # items Plex could not be asked about
        self._unanswered = 0
        self._cause = ""  # why an item's first request failed

    def _on_server(
        self,
        name: str,
        items: Iterable[Any],
        settle: Callable[[PlexClient, Any], None],
        finish: Callable[[PlexClient], None] = lambda client: None,
    ) -> List[Any]:
        """``settle`` each item, then ``finish``; returns those left when Plex stops answering, which wait for the next run."""
        self._server, self._unanswered = name, 0
        left = list(items)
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
                f"{self.late} for the next run, Plex server '{name}': {e}"
            )
        finally:
            self._cleanup_connections()
        return left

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

    @staticmethod
    def _find(client: PlexClient, plex_id: str) -> Any:
        """The item with this id in Plex, False when there is none."""
        return client.item_by_key(plex_id) or False

    @staticmethod
    def _send(item: Any, data: bytes) -> bool:
        item.uploadPoster(filepath=io.BytesIO(data))
        return True

    @staticmethod
    def _drop_overlay(item: Any) -> bool:
        """Kometa then puts its overlay on the uploaded picture."""
        if any(label.tag == "Overlay" for label in item.labels):
            item.removeLabel("Overlay")
        return True
