from typing import Any, Dict, List

from .db_base import DatabaseBase


class MusicArtRecords(DatabaseBase):
    """What CHUB knows of the picture an artist or album shows: one row per Plex server and item."""

    def rows(self) -> List[Dict[str, Any]]:
        """Every record."""
        return self.execute_query("SELECT * FROM music_art", fetch_all=True) or []

    def record(self, shown: Dict[str, Any]) -> None:
        """Store ``shown``, a dict keyed by the columns, over its item's last."""
        sql = """
            INSERT INTO music_art
                (instance_name, plex_id, musicbrainz_id, state, thumb, source, upload_key)
            VALUES (:instance_name, :plex_id, :musicbrainz_id, :state, :thumb, :source,
                    :upload_key)
            ON CONFLICT(instance_name, plex_id) DO UPDATE SET
                musicbrainz_id=excluded.musicbrainz_id,
                state=excluded.state,
                thumb=excluded.thumb,
                source=excluded.source,
                upload_key=excluded.upload_key
        """
        self.execute_query(sql, shown)

    def forget(self, musicbrainz_id: str) -> None:
        """Drop an artist's or album's records on every server."""
        sql = "DELETE FROM music_art WHERE musicbrainz_id=?"
        self.execute_query(sql, (musicbrainz_id.lower(),))
