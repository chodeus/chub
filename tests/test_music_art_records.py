"""The record of which picture an artist or album shows in Plex, in a real database."""

import pytest

from backend.util.database import ChubDB
from tests.conftest import StubLogger, rename_instance

SHOWN = {
    "instance_name": "plex1",
    "plex_id": "11",
    "musicbrainz_id": "abc",
    "state": "placed",
    "thumb": None,
    "source": "fanart",
    "upload_key": "upload://posters/1",
}


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        database.music_art.record([SHOWN])
        yield database


def _rows(db):
    return [{key: row[key] for key in SHOWN} for row in db.music_art.rows()]


def test_an_item_has_one_record_on_each_server(db):
    db.music_art.record([{**SHOWN, "instance_name": "plex2"}])
    now = {**SHOWN, "musicbrainz_id": "xyz", "state": "kept", "thumb": "/t/2"}
    now |= {"source": None, "upload_key": None}
    db.music_art.record([now])
    assert _rows(db) == [now, {**SHOWN, "instance_name": "plex2"}]


def test_an_artist_is_forgotten_on_every_server(db):
    other = {**SHOWN, "plex_id": "12", "musicbrainz_id": "other"}
    db.music_art.record([{**SHOWN, "instance_name": "plex2"}, other])
    db.music_art.forget("ABC")
    assert [row["plex_id"] for row in _rows(db)] == ["12"]


def test_records_follow_a_renamed_plex_and_go_with_a_removed_one(db):
    rename_instance(db, "plex1", "home", "plex")
    assert _rows(db) == [{**SHOWN, "instance_name": "home"}]
    db.drop_instance("home", "plex")
    assert _rows(db) == []
