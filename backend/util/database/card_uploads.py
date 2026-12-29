from typing import Any, Dict, Iterable, List

from .db_base import DatabaseBase


class CardUploads(DatabaseBase):
    """The episode title cards CHUB uploaded: one row per Plex server and episode."""

    def rows(self) -> List[Dict[str, Any]]:
        """Every uploaded card."""
        sql = "SELECT * FROM episode_card_uploads"
        return self.execute_query(sql, fetch_all=True) or []

    def record(self, card: Dict[str, Any]) -> None:
        """Store ``card``, a dict keyed by the columns, over its episode's last."""
        sql = """
            INSERT INTO episode_card_uploads
                (instance_name, plex_id, show_id, identity_key, season_number,
                 episode_number, source_file, source_mtime, upload_key)
            VALUES (:instance_name, :plex_id, :show_id, :identity_key, :season_number,
                    :episode_number, :source_file, :source_mtime, :upload_key)
            ON CONFLICT(instance_name, plex_id) DO UPDATE SET
                show_id=excluded.show_id,
                identity_key=excluded.identity_key,
                season_number=excluded.season_number,
                episode_number=excluded.episode_number,
                source_file=excluded.source_file,
                source_mtime=excluded.source_mtime,
                upload_key=excluded.upload_key
        """
        self.execute_query(sql, card)

    def forget(self, ids: Iterable[int]) -> None:
        """Drop the rows with these ids."""
        sql = "DELETE FROM episode_card_uploads WHERE id=?"
        self._write_in_chunks((sql, (row_id,)) for row_id in ids)
