from typing import Any, Dict, Iterable, List

from .db_base import DatabaseBase


class MusicArtRecords(DatabaseBase):
    """What CHUB knows of the picture an artist or album shows: one row per Plex server and item."""

    def rows(self) -> List[Dict[str, Any]]:
        """Every record."""
        return self.execute_query("SELECT * FROM music_art", fetch_all=True) or []

    def of(self, instance_name: str, plex_id: str) -> Dict[str, Any]:
        """The record of one server's item, {} without one."""
        sql = "SELECT * FROM music_art WHERE instance_name=? AND plex_id=?"
        return self.execute_query(sql, (instance_name, plex_id), fetch_one=True) or {}

    def record(self, shown: Iterable[Dict[str, Any]]) -> None:
        """Store each of ``shown``, dicts keyed by the columns, over its item's last."""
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
        self._write_in_chunks((sql, row) for row in shown)

    def drop(self, instance_name: str, states: Dict[str, str]) -> None:
        """Drop the records of one server's items in ``states``, {plex_id: state}, but one that has another state by now."""
        sql = "DELETE FROM music_art WHERE instance_name=? AND plex_id=? AND state=?"
        self._write_in_chunks((sql, (instance_name, *item)) for item in states.items())

    def forget(self, musicbrainz_id: str) -> None:
        """Drop an artist's or album's records on every server."""
        sql = "DELETE FROM music_art WHERE musicbrainz_id=?"
        self.execute_query(sql, (musicbrainz_id.lower(),))

    def forget_source(self, musicbrainz_id: str) -> None:
        """Forget where CHUB's picture of an artist or album is from, on every server."""
        sql = "UPDATE music_art SET source=NULL WHERE musicbrainz_id=?"
        self.execute_query(sql, (musicbrainz_id.lower(),))
