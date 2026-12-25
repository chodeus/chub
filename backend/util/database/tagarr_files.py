from typing import Any, Dict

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
