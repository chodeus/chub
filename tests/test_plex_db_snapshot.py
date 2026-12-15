"""CHUB copies Plex's database itself, whole, without asking Plex or leaving files beside it."""

import os
import sqlite3

import pytest

from backend.util.plex_metadata import (
    copy_plex_db,
    filesystem_of,
    get_in_use_hashes,
    plex_db_file,
    variant_in_use,
)

MOUNTS = (
    "1 0 0:1 / / rw - overlay overlay rw\n"
    "2 1 0:2 / /plex rw,relatime shared:1 - zfs cache/appdata rw\n"
    "3 2 0:3 / /plex/Media rw - nfs4 nas:/media rw\n"
    "4 1 0:4 / /plex\\040x rw - btrfs /dev/sdb rw\n"
    "5 1 0:5 / /data rw - ext4 /dev/sdc rw\n"
    "6 1 0:6 / /data rw - fuse.shfs shfs rw\n"
)


_SCHEMA = "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, user_thumb_url TEXT, user_art_url TEXT)"


def _plex_db(plex, wal_row=None):
    """Plex's DB in WAL mode with 'old' in the main file; returns the writer, still open."""
    db = plex_db_file(str(plex))
    os.makedirs(os.path.dirname(db))
    writer = sqlite3.connect(db)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(_SCHEMA)
    writer.execute("INSERT INTO metadata_items (user_thumb_url) VALUES ('upload://posters/old')")
    writer.commit()
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    if wal_row:
        writer.execute("INSERT INTO metadata_items (user_thumb_url) VALUES (?)", (wal_row,))
        writer.commit()
    return writer


def _stopped_plex(plex):
    """Plex's DB as a stopped Plex leaves it: the main file and nothing beside it."""
    _plex_db(plex).close()
    db = plex_db_file(str(plex))
    for extra in (f"{db}-wal", f"{db}-shm"):  # macOS's SQLite keeps them after close
        if os.path.exists(extra):
            os.remove(extra)
    return os.path.dirname(db)


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/plex/Plug-in Support/Databases/x.db", "zfs"),
        ("/plex", "zfs"),
        ("/plex/Media/a.mkv", "nfs4"),
        ("/plexx/a", "overlay"),
        ("/plex x/a", "btrfs"),
        ("/data/a", "fuse.shfs"),
    ],
    ids=["deepest", "the-mount-point", "nested-share", "name-prefix", "escaped-space", "later-mount-hides"],
)
def test_the_filesystem_is_the_deepest_mount_holding_the_path(
    tmp_path, monkeypatch, path, expected
):
    table = tmp_path / "mountinfo"
    table.write_text(MOUNTS)
    monkeypatch.setattr("backend.util.plex_metadata.MOUNTINFO", str(table))

    assert filesystem_of(path) == expected


@pytest.mark.parametrize("table", [os.devnull, "/nonexistent/mountinfo"], ids=["empty", "missing"])
def test_no_mount_table_means_the_filesystem_is_unknown(monkeypatch, table):
    monkeypatch.setattr("backend.util.plex_metadata.MOUNTINFO", table)

    assert filesystem_of("/plex/x.db") is None


def test_the_copy_holds_what_a_running_plex_has_not_checkpointed(tmp_path, local_disk):
    plex = tmp_path / "plex"
    writer = _plex_db(plex, wal_row="upload://posters/new")
    dest = tmp_path / "work" / "plex.db"

    copied = copy_plex_db(str(plex), str(dest))
    assert copied == str(dest)
    writer.close()
    assert get_in_use_hashes(str(dest)) == {"old", "new"}


def test_an_old_log_beside_the_copy_never_replays_onto_it(tmp_path, local_disk):
    plex = tmp_path / "plex"
    _plex_db(plex).close()
    other = tmp_path / "other.db"
    stale = sqlite3.connect(other)
    stale.execute("PRAGMA journal_mode=WAL")
    stale.execute("PRAGMA wal_autocheckpoint=0")
    stale.execute(_SCHEMA)
    stale.execute("INSERT INTO metadata_items (user_thumb_url) VALUES ('upload://posters/stale')")
    stale.commit()
    dest = tmp_path / "work" / "plex.db"
    dest.parent.mkdir()
    (tmp_path / "work" / "plex.db-wal").write_bytes((tmp_path / "other.db-wal").read_bytes())
    stale.close()

    copy_plex_db(str(plex), str(dest))

    assert get_in_use_hashes(str(dest)) == {"old"}


def test_copying_from_a_stopped_plex_leaves_nothing_in_its_folder(tmp_path, local_disk):
    plex = tmp_path / "plex"
    folder = _stopped_plex(plex)
    dest = tmp_path / "work" / "plex.db"

    copied = copy_plex_db(str(plex), str(dest))
    assert copied == str(dest)
    assert get_in_use_hashes(str(dest)) == {"old"}
    assert os.listdir(folder) == [os.path.basename(plex_db_file(str(plex)))]


def test_checking_a_poster_against_a_stopped_plex_leaves_nothing_in_its_folder(tmp_path):
    folder = _stopped_plex(tmp_path)

    in_use = variant_in_use(str(tmp_path), "old")
    assert in_use is True
    assert os.listdir(folder) == [os.path.basename(plex_db_file(str(tmp_path)))]


def test_a_database_that_cannot_be_copied_leaves_no_part_file(tmp_path, local_disk):
    plex = tmp_path / "plex"
    db = plex_db_file(str(plex))
    os.makedirs(os.path.dirname(db))
    with open(db, "wb") as fh:
        fh.write(b"not a database" * 100)
    dest = tmp_path / "work" / "plex.db"

    copied = copy_plex_db(str(plex), str(dest))
    assert copied is None
    assert os.listdir(dest.parent) == []


def test_off_a_local_disk_the_copy_is_a_plain_file_copy(tmp_path):
    plex = tmp_path / "plex"
    writer = _plex_db(plex, wal_row="upload://posters/new")
    dest = tmp_path / "work" / "plex.db"

    copied = copy_plex_db(str(plex), str(dest))
    assert copied == str(dest)
    with open(plex_db_file(str(plex)), "rb") as src:
        assert dest.read_bytes() == src.read()
    writer.close()


def test_a_relative_plex_path_is_copied_too(tmp_path, local_disk, monkeypatch):
    writer = _plex_db(tmp_path / "plex", wal_row="upload://posters/new")
    monkeypatch.chdir(tmp_path)

    dest = str(tmp_path / "work" / "plex.db")
    copied = copy_plex_db("plex", dest)
    assert copied == dest
    writer.close()
    assert get_in_use_hashes(dest) == {"old", "new"}
