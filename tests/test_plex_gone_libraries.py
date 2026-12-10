"""A library Plex no longer lists leaves the cache on the next sync."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector, InstanceConfig
from backend.util.database import ChubDB
from backend.util.plex import PlexClient
from tests.conftest import StubLogger


class _Movie:
    title = "Heat"
    year = 1995
    ratingKey = 7
    guid = None
    guids = (SimpleNamespace(id="tmdb://949"),)  # an id, so no title-only warning
    media = labels = ()


@pytest.fixture
def db(tmp_path, stub_logger):
    with ChubDB(stub_logger, db_path=str(tmp_path / "chub.db")) as database:
        for instance, library in (("plex1", "Old Movies"), ("plex2", "Old Movies")):
            database.plex.execute_query(
                "INSERT INTO plex_media_cache (plex_id, instance_name, library_name, "
                "title) VALUES ('9', ?, ?, 'Alien')",
                (instance, library),
            )
            database.collection.execute_query(
                "INSERT INTO collections_cache (title, instance_name, library_name) "
                "VALUES ('Marvel', ?, ?)",
                (instance, library),
            )
        yield database


def _connector(db, sections, items=None):
    """Connector and PlexClient code over a fake plex1 that lists ``sections``."""

    def listed():
        if sections is None:
            raise ConnectionError("Plex unreachable")
        return [SimpleNamespace(title=t) for t in sections]

    client = PlexClient.__new__(PlexClient)
    client.logger = StubLogger()
    movies = SimpleNamespace(type="movie", search=lambda libtype: [])
    client.plex = SimpleNamespace(
        library=SimpleNamespace(sections=listed, section=lambda name: movies)
    )
    found = [_Movie()] if items is None else items
    client.fetch_all_plex_media_with_paging = lambda logger, sec: found

    @contextmanager
    def plex_client(_config):
        yield client

    cfg = ChubConfig()
    cfg.instances.plex["plex1"] = InstanceDetail(
        url="http://plex:32400", api="token", enabled_libraries=["Movies"]
    )
    connector = object.__new__(Connector)
    connector.db, connector.config = db, cfg
    connector.connection_manager = SimpleNamespace(get_plex_client=plex_client)
    return connector


def _libraries(db, instance):
    return (
        sorted(db.plex.get_library_names_for_instance(instance)),
        sorted(db.collection.get_library_names_for_instance(instance)),
    )


_PLEX1 = InstanceConfig(name="plex1", type="plex", url="http://p", api_key="k")
_GONE = (
    "Plex 'plex1' no longer lists 'Old Movies': cleared 1 cached row(s). "
    "If it was renamed, opt in its new name"
)


@pytest.mark.parametrize(
    "sync, left",
    [
        ("_sync_single_plex_instance", (["Movies"], ["Old Movies"])),
        ("_sync_single_plex_collections", (["Old Movies"], [])),
    ],
)
def test_a_library_gone_from_plex_leaves_that_syncs_cache(db, sync, left):
    log = StubLogger()

    result = getattr(_connector(db, ["Movies"]), sync)(_PLEX1, log)

    assert result.success
    assert _libraries(db, "plex1") == left
    assert _libraries(db, "plex2") == (["Old Movies"], ["Old Movies"])
    assert log.messages["warning"] == [_GONE]


def test_a_library_plex_lists_empty_leaves_the_media_cache(db):
    db.plex.execute_query(
        "INSERT INTO plex_media_cache (plex_id, instance_name, library_name, title) "
        "VALUES ('8', 'plex1', 'Movies', 'Alien')"
    )

    connector = _connector(db, ["Movies", "Old Movies"], items=[])

    result = connector._sync_single_plex_instance(_PLEX1, StubLogger())

    assert result.success
    assert _libraries(db, "plex1")[0] == ["Old Movies"]  # not opted in: not synced


class _Unreadable(_Movie):
    @property
    def ratingKey(self):
        raise ConnectionError("Plex went away")


_KEPT = (
    "Plex 'plex1' 'Movies': {} item(s) could not be read, so no cached row was removed"
)


@pytest.mark.parametrize(
    "items, titles, warnings",
    [
        ([_Unreadable(), _Unreadable()], ["Alien"], [_KEPT.format(2)]),
        ([_Movie(), _Unreadable()], ["Alien", "Heat"], [_KEPT.format(1)]),
        ([_Movie()], ["Heat"], []),
    ],
    ids=["every-item-failed", "one-item-failed", "none-failed"],
)
def test_a_sync_removes_cached_rows_only_when_every_item_was_read(
    db, items, titles, warnings
):
    db.plex.execute_query(
        "INSERT INTO plex_media_cache (plex_id, instance_name, library_name, title) "
        "VALUES ('8', 'plex1', 'Movies', 'Alien')"
    )
    log = StubLogger()

    connector = _connector(db, ["Movies", "Old Movies"], items=items)
    result = connector._sync_single_plex_instance(_PLEX1, log)

    rows = db.plex.get_by_instance_and_library("plex1", "Movies") or []
    assert result.success
    assert sorted(r["title"] for r in rows) == titles
    assert log.messages["warning"] == warnings


def test_a_library_renamed_only_in_case_leaves_no_stale_twin(db):
    db.plex.execute_query(
        "INSERT INTO plex_media_cache (plex_id, instance_name, library_name, title) "
        "VALUES ('8', 'plex1', 'movies', 'Alien')"
    )

    _connector(db, ["Movies"])._sync_single_plex_instance(_PLEX1, StubLogger())

    assert _libraries(db, "plex1")[0] == ["Movies"]


@pytest.mark.parametrize("sections", [None, []], ids=["failed", "empty"])
@pytest.mark.parametrize(
    "sync", ["_sync_single_plex_instance", "_sync_single_plex_collections"]
)
def test_a_library_list_plex_fails_to_give_keeps_the_cache(db, sync, sections):
    getattr(_connector(db, sections), sync)(_PLEX1, StubLogger())

    assert _libraries(db, "plex1") == (["Old Movies"], ["Old Movies"])


def test_a_failed_clear_is_logged_and_the_sync_goes_on(db, monkeypatch):
    def refuse(*_a):
        raise OSError("database is locked")

    monkeypatch.setattr(db.plex, "clear_library", refuse)
    log = StubLogger()

    result = _connector(db, ["Movies"])._sync_single_plex_instance(_PLEX1, log)

    assert result.success and result.items_processed == 1
    assert log.messages["warning"] == [
        "Could not clear Plex 'plex1' libraries it no longer lists: database is locked"
    ]
