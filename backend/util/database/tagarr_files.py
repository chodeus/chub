from typing import Any, Dict, Iterable, Set

from .db_base import DatabaseBase


class TagarrFiles(DatabaseBase):
    """The Dolby Vision layer Tagarr read from each item's file, so a file is read once."""

    def for_instance(self, arr_type: str, instance_name: str) -> Dict[int, Dict[str, Any]]:
        """The instance's rows by media id."""
        rows = self.execute_query(
            "SELECT * FROM tagarr_files WHERE arr_type=? AND instance_name=?",
            (arr_type, instance_name),
            fetch_all=True,
        )
        return {row["media_id"]: row for row in rows or []}

    def record(
        self, arr_type: str, instance_name: str, media_id: int, file_id: int, file_size: int, layer: str
    ) -> None:
        self.execute_query(
            """
            INSERT INTO tagarr_files
                (arr_type, instance_name, media_id, file_id, file_size, layer)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(arr_type, instance_name, media_id) DO UPDATE SET
                file_id = excluded.file_id,
                file_size = excluded.file_size,
                layer = excluded.layer
            """,
            (arr_type, instance_name, media_id, file_id, file_size, layer),
        )


class TagarrTags(DatabaseBase):
    """The tags Tagarr added itself: a tag set by hand is never listed, so never removed."""

    def for_instance(self, arr_type: str, instance_name: str) -> Dict[str, Set[int]]:
        """The media ids per tag."""
        rows = self.execute_query(
            "SELECT tag, media_id FROM tagarr_tags WHERE arr_type=? AND instance_name=?",
            (arr_type, instance_name),
            fetch_all=True,
        )
        owned: Dict[str, Set[int]] = {}
        for row in rows or []:
            owned.setdefault(row["tag"], set()).add(row["media_id"])
        return owned

    def own(self, arr_type: str, instance_name: str, tag: str, media_ids: Iterable[int]) -> None:
        sql = "INSERT OR IGNORE INTO tagarr_tags (arr_type, instance_name, tag, media_id) VALUES (?, ?, ?, ?)"
        self.execute_transaction([(sql, (arr_type, instance_name, tag, m)) for m in media_ids])

    def disown(self, arr_type: str, instance_name: str, tag: str, media_ids: Iterable[int]) -> None:
        sql = "DELETE FROM tagarr_tags WHERE arr_type=? AND instance_name=? AND tag=? AND media_id=?"
        self.execute_transaction([(sql, (arr_type, instance_name, tag, m)) for m in media_ids])
