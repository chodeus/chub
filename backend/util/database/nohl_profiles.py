from typing import Dict

from .db_base import DatabaseBase


class NohlProfiles(DatabaseBase):
    """The ids of the quality profiles Nohl leaves out, by name: a renamed profile keeps its id."""

    def for_instance(self, arr_type: str, instance_name: str) -> Dict[str, int]:
        rows = self.execute_query(
            "SELECT name, profile_id FROM nohl_profiles WHERE arr_type=? AND instance_name=?",
            (arr_type, instance_name),
            fetch_all=True,
        )
        return {row["name"]: row["profile_id"] for row in rows or []}

    def replace(self, arr_type: str, instance_name: str, ids: Dict[str, int]) -> None:
        """Make ``ids`` the only ones remembered for the instance."""
        where = (arr_type, instance_name)
        drop = "DELETE FROM nohl_profiles WHERE arr_type=? AND instance_name=?"
        add = "INSERT INTO nohl_profiles (arr_type, instance_name, name, profile_id) VALUES (?, ?, ?, ?)"
        self.execute_transaction([(drop, where), *((add, (*where, *one)) for one in ids.items())])
