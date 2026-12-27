"""Upload records from before CHUB 2.60 (bare library names) become uploaded_items at the next start."""

import json
import sqlite3

import pytest
import yaml

from backend.util.config import ConfigError
from backend.util.database.schema import SchemaManager

TABLES = {"media_cache": "identity_key", "collections_cache": "library_name"}
PLEX = [("plex1", "Films"), ("plex2", "TV"), ("plex1", "Kids"), ("plex2", "Kids")]


@pytest.fixture
def conn(tmp_path):
    """A database of CHUB 2.61: both record columns, and each Plex server's libraries."""
    conn = sqlite3.connect(tmp_path / "chub.db")
    SchemaManager.init_database(conn)
    for table in TABLES:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN uploaded_libraries TEXT")
    conn.executemany(
        "INSERT INTO plex_media_cache (plex_id, instance_name, library_name) VALUES (?, ?, ?)",
        [(str(n), server, library) for n, (server, library) in enumerate(PLEX * 2)],
    )
    conn.commit()
    yield conn
    conn.close()


def _record(conn, table, libraries, items=None, title="Dune"):
    conn.execute(
        f"INSERT INTO {table} (title, {TABLES[table]}, uploaded_libraries, uploaded_items) "
        "VALUES (?, ?, ?, ?)",
        (title, title, libraries, items),
    )
    conn.commit()


def _items(conn, table="media_cache", title="Dune"):
    value = conn.execute(
        f"SELECT uploaded_items FROM {table} WHERE title = ?", (title,)
    ).fetchone()[0]
    return json.loads(value) if value else {}


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize(
    "libraries, items, expected",
    [
        ('["Films", "TV"]', None, {"plex1/Films": "", "plex2/TV": ""}),
        ('["Films", "Gone"]', None, {"plex1/Films": ""}),
        ('["Films", "Kids"]', None, {"plex1/Films": ""}),  # Kids: on both servers
        (
            '["Films"]',
            '{"plex1/Films": "7:g", "plex2/Kids": ""}',
            {"plex1/Films": "7:g", "plex2/Kids": ""},
        ),
        ("[]", '{"plex2/TV": "8:g"}', {"plex2/TV": "8:g"}),
        (None, '{"plex2/TV": "8:g"}', {"plex2/TV": "8:g"}),
        (None, None, {}),
    ],
)
def test_a_start_moves_the_library_names_to_the_server_that_holds_them(
    conn, table, libraries, items, expected
):
    _record(conn, table, libraries, items)

    SchemaManager.init_database(conn)

    assert _items(conn, table) == expected
    assert "uploaded_libraries" not in _columns(conn, table)


def _configure(tmp_path, monkeypatch, text):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    (tmp_path / "config.yml").write_text(text)


def _scopes(**add_posters):
    scopes = [{"instance": n, "add_posters": on} for n, on in add_posters.items()]
    return yaml.safe_dump({"poster_renamerr": {"plex_scope": scopes}})


# Kids is on both servers, TV only on plex2.
@pytest.mark.parametrize(
    "scopes, library, expected",
    [
        ({"plex1": True, "plex2": False}, "Kids", {"plex1/Kids": ""}),
        ({"plex1": True}, "Kids", {"plex1/Kids": ""}),
        ({"plex1": True, "plex2": True}, "Kids", {}),
        ({"plex1": False, "plex2": False}, "Kids", {}),
        ({"plex1": True, "plex2": False}, "TV", {"plex2/TV": ""}),
        ({"plex1": False, "plex2": False}, "TV", {"plex2/TV": ""}),
    ],
)
def test_a_name_goes_to_the_only_server_that_gets_posters_else_the_only_one_with_it(
    conn, tmp_path, monkeypatch, scopes, library, expected
):
    _configure(tmp_path, monkeypatch, _scopes(**scopes))
    _record(conn, "media_cache", json.dumps([library]))

    SchemaManager.init_database(conn)

    assert _items(conn) == expected


@pytest.mark.parametrize("fault", ["not yaml", "not reachable"])
def test_a_config_that_does_not_load_stops_the_start_and_keeps_the_records(
    conn, tmp_path, monkeypatch, fault
):
    _configure(tmp_path, monkeypatch, "poster_renamerr: [")
    path = tmp_path / "config.yml"
    if fault == "not reachable":
        path.unlink()
        path.symlink_to(path)
    _record(conn, "media_cache", '["Kids"]')

    with pytest.raises(ConfigError):
        SchemaManager.init_database(conn)
    kept = "uploaded_libraries" in _columns(conn, "media_cache")
    path.unlink()
    _configure(tmp_path, monkeypatch, _scopes(plex1=True))
    SchemaManager.init_database(conn)

    assert (kept, _items(conn)) == (True, {"plex1/Kids": ""})


def test_a_record_that_is_not_json_does_not_stop_the_others(conn):
    _record(conn, "media_cache", '["Films"]')
    _record(conn, "media_cache", "Films", title="Heat")

    SchemaManager.init_database(conn)

    assert (_items(conn), _items(conn, title="Heat")) == ({"plex1/Films": ""}, {})


def test_a_start_after_that_leaves_the_records_alone(conn):
    _record(conn, "media_cache", '["Films"]')
    SchemaManager.init_database(conn)
    conn.execute("UPDATE media_cache SET uploaded_items = '{\"plex1/Films\": \"7:g\"}'")
    conn.commit()

    SchemaManager.init_database(conn)

    assert _items(conn) == {"plex1/Films": "7:g"}


def test_a_new_database_never_has_the_old_column(tmp_path):
    conn = sqlite3.connect(tmp_path / "new.db")

    SchemaManager.init_database(conn)

    assert not any("uploaded_libraries" in _columns(conn, table) for table in TABLES)
    conn.close()
