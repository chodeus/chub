"""The media rows that a Lidarr webhook is about."""

from typing import Any, Dict, List

from backend.util.connector import artist_rows
from backend.util.database import ChubDB
from backend.util.plex_identity import clean_id


def music_rows(artist: Dict[str, Any], album_id: Any) -> List[Dict[str, Any]]:
    """The rows to refresh, first the one Plex must list: the album a webhook names, then its artist; with none named, the artist, then its albums that have files."""
    artist_row, *albums = artist_rows(artist)
    if album_id:
        return [*(row for row in albums if row["arr_id"] == album_id), artist_row]
    return [artist_row, *(row for row in albums if row["has_content"])]


def stored_music(
    db: ChubDB, rows: List[Dict[str, Any]], instance_name: str
) -> List[Dict[str, Any]]:
    """``rows`` as the media cache has them, in the same order."""
    return [
        stored
        for row in rows
        for stored in db.media.get_by_title_year_instance(
            row["title"], None, instance_name
        )
        if clean_id(stored["musicbrainz_id"]) == clean_id(row["musicbrainz_id"])
    ]
