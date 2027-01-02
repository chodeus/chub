"""A list of movies in Radarr's custom list format: a JSON array of ``{"id": <TMDB id>}``."""

from typing import Any, Set

import requests

from backend.util.public_error import PublicError, public_reason
from backend.util.ssrf_guard import safe_external_get


class ListUnreadable(PublicError):
    """The list could not be read as a list of movies."""

    public = "the list could not be read"


def _tmdb_id(value: Any) -> int:
    """The id that an entry gives: a whole number, also one written as a string of digits; else 0."""
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 10:
        return int(value)
    return 0


def read_tmdb_ids(url: str) -> Set[int]:
    """The TMDB ids above 0 that the list at ``url`` names."""
    if not url.strip():
        raise ListUnreadable("no address is set")
    try:
        response = safe_external_get(url.strip(), timeout=30)
    # First: requests' own URL errors are ValueErrors too, and their text quotes the address
    except requests.RequestException as e:
        raise ListUnreadable(public_reason(e)) from e
    except ValueError as e:
        raise ListUnreadable(f"its address cannot be used ({e})") from e
    if response.is_redirect:
        raise ListUnreadable(f"its address redirects to {response.headers['location']}: set that one")
    if response.status_code != 200:
        raise ListUnreadable(f"the server answered {response.status_code}")
    try:
        entries = response.json()
    # RecursionError: what a deeply nested answer raises in the reader
    except (ValueError, RecursionError) as e:
        raise ListUnreadable("it is not JSON") from e
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ListUnreadable("it is not a list of movies")
    # Radarr too passes over an entry with no id above 0
    return {i for i in (_tmdb_id(entry.get("id")) for entry in entries) if i > 0}
