"""A list of movies in Radarr's custom list format: a JSON array of ``{"id": <TMDB id>}``."""

from typing import Set

import requests

from backend.util.public_error import PublicError, public_reason
from backend.util.ssrf_guard import safe_external_get


class ListUnreadable(PublicError):
    """The list could not be fetched, or it is not a list of TMDB ids."""

    public = "the list could not be read"


def read_tmdb_ids(url: str) -> Set[int]:
    """The TMDB ids that the list at ``url`` names."""
    if not url.strip():
        raise ListUnreadable("no address is set")
    try:
        response = safe_external_get(url.strip(), timeout=30)
    # First: requests' own URL errors are ValueErrors too, and their text quotes the address
    except requests.RequestException as e:
        raise ListUnreadable(public_reason(e)) from e
    except ValueError as e:
        raise ListUnreadable(f"its address is refused ({e})") from e
    if response.status_code != 200:
        raise ListUnreadable(f"the server answered {response.status_code}")
    try:
        entries = response.json()
    except ValueError as e:
        raise ListUnreadable("it is not JSON") from e
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) and type(entry.get("id")) is int for entry in entries
    ):
        raise ListUnreadable("it is not a list of TMDB ids")
    return {entry["id"] for entry in entries}
