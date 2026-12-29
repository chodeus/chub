import json
from typing import Dict, List

from .db_base import DatabaseBase


class MusicImagesCache(DatabaseBase):
    """What an online source answered for a MusicBrainz id: picture URLs by the id they belong to."""

    def kept(self, source: str, days: int) -> Dict[str, Dict[str, List[str]]]:
        """``source``'s answers of the last ``days`` days, by the id asked for."""
        rows = self.execute_query(
            "SELECT mbid, images FROM music_images_cache "
            "WHERE source=? AND cached_at > datetime('now', ?)",
            (source, f"-{int(days)} days"),
            fetch_all=True,
        )
        return {row["mbid"]: json.loads(row["images"]) for row in rows or []}

    def put(self, source: str, mbid: str, images: Dict[str, List[str]]) -> None:
        """Keep an answer over the last one."""
        self.execute_query(
            """INSERT INTO music_images_cache (source, mbid, images, cached_at)
               VALUES (?, ?, ?, datetime('now'))
               ON CONFLICT(source, mbid)
               DO UPDATE SET images=excluded.images, cached_at=excluded.cached_at""",
            (source, mbid, json.dumps(images)),
        )
