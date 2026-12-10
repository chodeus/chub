"""walk_plex_libraries reports only the asked-for libraries its walk read in full."""

from backend.util import plex_refresh
from backend.util.connector import SyncResult


def test_walk_returns_only_asked_libraries_read_in_full(monkeypatch, stub_logger):
    seen = {}

    class _Connector:
        def __init__(self, db, logger, instance_map):
            seen["instance_map"] = instance_map

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def update_plex_database(self):
            # TV failed or was read in part; Kids was read but not asked for
            read = ["Movies", "Kids"]
            return [SyncResult("plex_main", "plex", True, libraries_read=read)]

    monkeypatch.setattr("backend.util.connector.Connector", _Connector)
    libraries = {"plex_main": ["Movies", "TV", "Anime"]}
    refreshed = plex_refresh.walk_plex_libraries(None, stub_logger, libraries)

    assert refreshed == {("plex_main", "Movies")}
    assert seen["instance_map"] == {"plex": libraries}
