from typing import List, Tuple

from .db_base import DatabaseBase


class ModuleDue(DatabaseBase):
    """The module runs an event asked for; the scheduler queues each when its time has come."""

    def mark(self, module_name: str, origin: str, delay_seconds: int = 0) -> None:
        """Ask for a run ``delay_seconds`` from now; a run already asked for keeps its time."""
        self.execute_query(
            """
            INSERT INTO module_due (module_name, origin, due_at)
            VALUES (?, ?, CAST(strftime('%s','now') AS INTEGER) + ?)
            ON CONFLICT(module_name) DO NOTHING
            """,
            (module_name, origin, delay_seconds),
        )

    def due(self) -> List[Tuple[str, str]]:
        """The module name and origin of each run whose time has come."""
        rows = self.execute_query(
            "SELECT module_name, origin FROM module_due "
            "WHERE due_at <= CAST(strftime('%s','now') AS INTEGER) ORDER BY due_at",
            fetch_all=True,
        )
        return [(row["module_name"], row["origin"]) for row in rows or []]

    def postpone(self, module_name: str, delay_seconds: int) -> None:
        """Move a run that is asked for to ``delay_seconds`` from now."""
        self.execute_query(
            "UPDATE module_due SET due_at = CAST(strftime('%s','now') AS INTEGER) + ? WHERE module_name=?",
            (delay_seconds, module_name),
        )

    def clear(self, module_name: str) -> None:
        self.execute_query("DELETE FROM module_due WHERE module_name=?", (module_name,))
