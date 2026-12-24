from typing import List, Optional, Tuple

from .db_base import DatabaseBase

COLLECTIONS_SCOPE = "plex_collections"


class SyncState(DatabaseBase):
    """Per-(scope, instance) timestamp of the last *completed* sync.

    Cache tables only bump a row's updated_at when that row changes, so they
    track "last row change", not "last sync" — a stable library would look
    stale right after a fresh sync. This table is written once when a sync run
    finishes, giving an accurate "Synced N ago" signal regardless of churn.

    `scope` is the service type ("radarr", "sonarr", "lidarr", "plex"), so
    instance names are namespaced per service.
    """

    @staticmethod
    def scopes(service: str) -> Tuple[str, ...]:
        """The scopes of a ``service``: Plex collections have a sync of their own."""
        return ("plex", COLLECTIONS_SCOPE) if service == "plex" else (service,)

    def mark_synced(self, scope: str, instance_name: str) -> None:
        """Record that `(scope, instance_name)` just finished syncing."""
        self.execute_query(
            """
            INSERT INTO sync_state (scope, instance_name, synced_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(scope, instance_name) DO UPDATE SET
                synced_at = CURRENT_TIMESTAMP
            """,
            (scope, instance_name),
        )

    def forget(self, service: str, instance_name: str) -> None:
        """Record that the instance was read, but clear when: its cached rows are removed."""
        for scope in self.scopes(service):
            self.execute_query(
                "INSERT INTO sync_state (scope, instance_name, synced_at) "
                "VALUES (?, ?, NULL) "
                "ON CONFLICT(scope, instance_name) DO UPDATE SET synced_at = NULL",
                (scope, instance_name),
            )

    def is_read(self, scope: str, instance_name: str, has_rows: bool) -> bool:
        """True when a sync completed since a removal; no record: ``has_rows``."""
        row = self.execute_query(
            "SELECT synced_at FROM sync_state WHERE scope=? AND instance_name=?",
            (scope, instance_name),
            fetch_one=True,
        )
        return row["synced_at"] is not None if row else has_rows

    def instance_names(self) -> List[str]:
        """Every instance name CHUB has a record of, removed instances included."""
        rows = self.execute_query(
            "SELECT DISTINCT instance_name FROM sync_state", fetch_all=True
        )
        return [row["instance_name"] for row in rows or []]

    def age_seconds(self, scope: str, instance_name: str) -> Optional[float]:
        """Seconds since this instance's last completed sync; None without a cached library."""
        # SQLite's clock, the one mark_synced writes with.
        row = self.execute_query(
            "SELECT CAST(strftime('%s','now') - strftime('%s', synced_at) AS REAL) AS age "
            "FROM sync_state WHERE scope=? AND instance_name=?",
            (scope, instance_name),
            fetch_one=True,
        )
        if not row or row.get("age") is None:
            return None
        try:
            return max(0.0, float(row["age"]))
        except (TypeError, ValueError):
            return None
