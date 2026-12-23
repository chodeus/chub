"""Nestarr's Plex actions: match an item Plex left unmatched, refresh one it holds under a MusicBrainz id only."""

from typing import Any, Callable, Optional, Tuple

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.api.utils import error, get_database, get_module_logger, ok
from backend.modules.nestarr import clear_scan_results
from backend.util import plex_match
from backend.util.config import ConfigError, load_config
from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.plex import PlexClient
from backend.util.public_error import failure_text

router = APIRouter(
    prefix="/api/nestarr",
    tags=["nestarr"],
)

MATCHABLE_TYPES = ("movie", "show")


class PlexItemRequest(BaseModel):
    instance: str
    plex_id: str


class PlexMatchRequest(PlexItemRequest):
    guid: str


class _Refused(Exception):
    """A guard's or a step's refusal: the route answers with ``response``."""

    def __init__(
        self, message: str, code: str, status_code: int = 400, stale_card: bool = False
    ):
        super().__init__(message)
        self.response = error(message, code=code, status_code=status_code)
        # True: the card no longer describes the item in Plex (STALE_CARD in the frontend's nestarr.js)
        self.stale_card = stale_card


def _already_matched() -> _Refused:
    return _Refused(
        "Plex has already matched this item", "PLEX_ALREADY_MATCHED", 409, True
    )


def _gone() -> _Refused:
    return _Refused("Plex no longer has this item", "PLEX_ITEM_GONE", 404, True)


def _refusal(refused: _Refused, db: ChubDB, logger: Any) -> JSONResponse:
    """The refusal's answer; a stale card also leaves the saved list, as the browser drops it."""
    if refused.stale_card:
        clear_scan_results(db, logger=logger)
    return refused.response


def _plex_failed(logger: Any, what: str, exc: Exception) -> JSONResponse:
    logger.error(f"{what} failed: {exc}", exc_info=True)
    return error(failure_text(what, exc), code="PLEX_REQUEST_FAILED", status_code=502)


def _plex_item(body: PlexItemRequest, logger: Any) -> Tuple[PlexClient, Any]:
    """(client, item) for the card's Plex item as it is now; _Refused says why not."""
    name = body.instance
    detail = load_config().instances.plex.get(name)
    if not detail:
        raise _Refused(f"Plex instance '{name}' not found", "INSTANCE_NOT_FOUND", 404)
    if not (detail.enabled and detail.url and detail.api):
        raise _Refused(
            f"Plex instance '{name}' is off or not set up", "INSTANCE_DISABLED"
        )
    client = PlexClient(detail.url, detail.api, logger)
    if not client.is_connected():
        raise _Refused(f"Cannot connect to Plex '{name}'", "CONNECTION_FAILED", 502)
    item = client.item_by_key(body.plex_id)
    if item is None:
        raise _gone()
    library = item.librarySectionTitle
    if not Connector.library_opted_in(detail, library):
        raise _Refused(
            f"Library '{library}' on Plex '{name}' is turned off in Settings → Instances",
            "LIBRARY_NOT_OPTED_IN",
            403,
        )
    return client, item


def _guid_after(
    what: str,
    title: str,
    client: PlexClient,
    plex_id: str,
    settled: Callable[[str], bool],
    logger: Any,
) -> Optional[str]:
    """``plex_match.settled_guid`` once Plex took a write; a failed re-read is refused as unconfirmed, not as a failed write."""
    try:
        return plex_match.settled_guid(client, plex_id, settled)
    except Exception as e:
        logger.error(f"Plex took the {what}; the re-read failed: {e}", exc_info=True)
        raise _Refused(
            f"Plex took the {what} for '{title}'. "
            f"{failure_text('Reading the result back', e)}. Scan again to check.",
            "PLEX_REREAD_FAILED",
            502,
        ) from e


def _unmatched_item(body: PlexItemRequest, logger: Any) -> Tuple[PlexClient, Any]:
    """``_plex_item`` narrowed to a film or show Plex still holds unmatched."""
    client, item = _plex_item(body, logger)
    if item.type not in MATCHABLE_TYPES:
        raise _Refused("Only a film or a show can be matched from here", "NOT_MATCHABLE")
    if not item.guid.startswith("local://"):
        raise _already_matched()
    return client, item


@router.post("/plex-match/candidates")
def plex_match_candidates(
    request: Request, body: PlexItemRequest, db: ChubDB = Depends(get_database)
):
    """What Plex offers for an unmatched film or show: by the id in its path, else Plex's own search."""
    logger = get_module_logger(request, "nestarr")
    try:
        _, item = _unmatched_item(body, logger)
        return ok(
            "Plex match candidates loaded",
            {
                "title": item.title,
                "year": getattr(item, "year", None),
                **plex_match.candidates(item),
            },
        )
    except _Refused as refused:
        return _refusal(refused, db, logger)
    except ConfigError:
        raise
    except Exception as e:
        return _plex_failed(logger, "Plex match search", e)


@router.post("/plex-match")
def plex_match_apply(
    request: Request, body: PlexMatchRequest, db: ChubDB = Depends(get_database)
):
    """Match an unmatched film or show to one result of a fresh search, then wait for Plex to show it matched."""
    logger = get_module_logger(request, "nestarr")
    try:
        client, item = _unmatched_item(body, logger)
        if not plex_match.apply(item, body.guid):
            raise _Refused(
                "Plex no longer offers that match: close this dialog and open Match again",
                "PLEX_CANDIDATE_GONE",
                409,
            )
        # Plex took the write: the saved list is stale whatever the re-read finds
        clear_scan_results(db, logger=logger)
        guid = _guid_after(
            "match",
            item.title,
            client,
            body.plex_id,
            lambda g: not g.startswith("local://"),
            logger,
        )
        if guid is not None and guid.startswith("local://"):
            raise _Refused(
                f"Plex took the match for '{item.title}' but still lists it as "
                f"unmatched after {plex_match.GUID_WAIT_SECONDS} s. Scan again to check.",
                "PLEX_MATCH_NOT_CONFIRMED",
                502,
            )
        logger.info(
            f"Matched Plex item {body.plex_id} '{item.title}' on {body.instance}"
        )
        return ok(
            f"Matched '{item.title}' in Plex", {"plex_id": body.plex_id, "guid": guid}
        )
    except _Refused as refused:
        return _refusal(refused, db, logger)
    except ConfigError:
        raise
    except Exception as e:
        return _plex_failed(logger, "Plex match", e)


@router.post("/plex-refresh")
def plex_refresh(
    request: Request, body: PlexItemRequest, db: ChubDB = Depends(get_database)
):
    """Refresh the metadata of an item Plex holds under a MusicBrainz id only, then wait for its Plex id."""
    logger = get_module_logger(request, "nestarr")
    try:
        client, item = _plex_item(body, logger)
        if item.guid.startswith("plex://"):
            raise _already_matched()
        if not item.guid.startswith("mbid://"):
            raise _Refused(
                "Refresh only helps an item Plex holds under a MusicBrainz id",
                "NOT_REFRESHABLE",
            )
        item.refresh()
        guid = _guid_after(
            "refresh",
            item.title,
            client,
            body.plex_id,
            lambda g: g.startswith("plex://"),
            logger,
        )
        if guid is None:
            raise _gone()
        resolved = guid.startswith("plex://")
        if resolved:
            clear_scan_results(db, logger=logger)
            message = f"Plex now holds '{item.title}' under a Plex id"
        else:
            message = (
                f"Plex still holds '{item.title}' under its MusicBrainz id only, "
                f"{plex_match.GUID_WAIT_SECONDS} s after the refresh. Scan again later to check."
            )
        logger.info(f"{message} (item {body.plex_id} on {body.instance})")
        return ok(message, {"plex_id": body.plex_id, "resolved": resolved})
    except _Refused as refused:
        return _refusal(refused, db, logger)
    except ConfigError:
        raise
    except Exception as e:
        return _plex_failed(logger, "Plex refresh", e)
