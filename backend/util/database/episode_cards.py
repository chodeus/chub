from typing import Any, Dict, Iterable, List, Tuple

from .db_base import DatabaseBase


class EpisodeCards(DatabaseBase):
    """The episode title cards CHUB put in place: one row per show and episode."""

    def rows(self) -> List[Dict[str, Any]]:
        """Every placed card."""
        return self.execute_query("SELECT * FROM episode_cards", fetch_all=True) or []

    def holds(self, path: str) -> bool:
        """Whether a card is recorded at ``path``; a database error is raised, not answered."""
        sql = "SELECT 1 FROM episode_cards WHERE placed_path=? LIMIT 1"
        return bool(self.execute_query(sql, (path,), fetch_one=True))

    def record(self, cards: Iterable[Dict[str, Any]]) -> None:
        """Store each card, a dict keyed by the columns, over its episode's last."""
        sql = """
            INSERT INTO episode_cards
                (identity_key, season_number, episode_number,
                 source_file, source_mtime, placed_path)
            VALUES (:identity_key, :season_number, :episode_number,
                    :source_file, :source_mtime, :placed_path)
            ON CONFLICT(identity_key, season_number, episode_number) DO UPDATE SET
                source_file=excluded.source_file,
                source_mtime=excluded.source_mtime,
                placed_path=excluded.placed_path
        """
        self._write_in_chunks((sql, card) for card in cards)

    def rekey(self, rows: Iterable[Tuple[str, int]]) -> None:
        """Give each row, as (new key, id), its show's new identity key."""
        sql = "UPDATE episode_cards SET identity_key=? WHERE id=?"
        self._write_in_chunks((sql, row) for row in rows)

    def forget(self, ids: Iterable[int]) -> None:
        """Drop the rows with these ids."""
        sql = "DELETE FROM episode_cards WHERE id=?"
        self._write_in_chunks((sql, (row_id,)) for row_id in ids)
