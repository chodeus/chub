from typing import Any, Dict, Iterable, Set, Tuple

from backend.util.dovi import DolbyVision

from .db_base import DatabaseBase


class _RowPerItem(DatabaseBase):
    """A Tagarr table with one row per item of an instance."""

    TABLE: str

    def for_instance(self, arr_type: str, instance_name: str) -> Dict[int, Dict[str, Any]]:
        """The instance's rows by media id."""
        rows = self.execute_query(
            f"SELECT * FROM {self.TABLE} WHERE arr_type=? AND instance_name=?",
            (arr_type, instance_name),
            fetch_all=True,
        )
        return {row["media_id"]: row for row in rows or []}


class TagarrFiles(_RowPerItem):
    """The Dolby Vision Tagarr read from each item's file, kept so the next run need not open it."""

    TABLE = "tagarr_files"

    def record(
        self,
        arr_type: str,
        instance_name: str,
        media_id: int,
        file_id: int,
        file_size: int,
        film: DolbyVision,
    ) -> None:
        self.execute_query(
            """
            INSERT INTO tagarr_files
                (arr_type, instance_name, media_id, file_id, file_size,
                 profiles, layer, cm_versions, brighter)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(arr_type, instance_name, media_id) DO UPDATE SET
                file_id = excluded.file_id,
                file_size = excluded.file_size,
                profiles = excluded.profiles,
                layer = excluded.layer,
                cm_versions = excluded.cm_versions,
                brighter = excluded.brighter
            """,
            (arr_type, instance_name, media_id, file_id, file_size, *film),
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


class TagarrProfiles(_RowPerItem):
    """The movies Tagarr moved to the FEL quality profile, and the profile each came from."""

    TABLE = "tagarr_profiles"

    def record(
        self,
        arr_type: str,
        instance_name: str,
        profiles: Dict[int, Tuple[int, int]],
        fel_profile_id: int,
    ) -> None:
        """Remember, per media id moved to ``fel_profile_id``, its own profile id and the one it left."""
        sql = """
            INSERT INTO tagarr_profiles
                (arr_type, instance_name, media_id, old_profile_id, moved_from_id, fel_profile_id)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(arr_type, instance_name, media_id) DO UPDATE SET
                old_profile_id = excluded.old_profile_id,
                moved_from_id = excluded.moved_from_id,
                fel_profile_id = excluded.fel_profile_id
        """
        self.execute_transaction(
            [(sql, (arr_type, instance_name, m, *ids, fel_profile_id)) for m, ids in profiles.items()]
        )

    def forget(self, arr_type: str, instance_name: str, media_ids: Iterable[int]) -> None:
        sql = "DELETE FROM tagarr_profiles WHERE arr_type=? AND instance_name=? AND media_id=?"
        self.execute_transaction([(sql, (arr_type, instance_name, m)) for m in media_ids])


class TagarrUpgrades(_RowPerItem):
    """The upgrade profile Tagarr last saw each movie in: its upgrade step moves no movie to that profile again."""

    TABLE = "tagarr_upgrades"

    def record(self, arr_type: str, instance_name: str, profile_id: int, media_ids: Iterable[int]) -> None:
        sql = """
            INSERT INTO tagarr_upgrades (arr_type, instance_name, media_id, profile_id) VALUES (?, ?, ?, ?)
            ON CONFLICT(arr_type, instance_name, media_id) DO UPDATE SET profile_id = excluded.profile_id
        """
        self.execute_transaction([(sql, (arr_type, instance_name, m, profile_id)) for m in media_ids])
