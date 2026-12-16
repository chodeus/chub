"""The Plex item an upload reached: the snapshot keeps each item's guid, and a change shows as moved."""

import json
from types import SimpleNamespace

import pytest

from backend.util.plex import PlexClient
from backend.util.plex_identity import item_identity, items_json, moved, parse_items


def _item(guid, **kw):
    base = dict(
        title="Heat", year=1995, ratingKey=7, guid=guid, guids=[], labels=[], media=[]
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _rows(section_type, item):
    client = PlexClient.__new__(PlexClient)
    section = SimpleNamespace(type=section_type)
    client.plex = SimpleNamespace(library=SimpleNamespace(section=lambda name: section))
    client.fetch_all_plex_media_with_paging = lambda logger, sec: [item]
    noop = lambda *a, **k: None  # noqa: E731
    log = SimpleNamespace(debug=noop, info=noop, warning=noop, error=noop)
    rows, unread = client.get_all_plex_media("Lib", log, "Plex")
    assert unread == []
    return rows


def test_a_movie_row_keeps_its_plex_guid():
    rows = _rows("movie", _item("plex://movie/5d77"))

    assert [r["plex_guid"] for r in rows] == ["plex://movie/5d77"]


def test_a_season_row_keeps_its_shows_guid():
    season = SimpleNamespace(ratingKey=71, index=1, guid="plex://season/aa")
    show = _item("plex://show/5d9c", locations=[], seasons=lambda: [season])

    rows = _rows("show", show)

    assert [(r["plex_id"], r["plex_guid"]) for r in rows] == [
        ("7", "plex://show/5d9c"),
        ("71", "plex://show/5d9c"),
    ]


def test_an_album_row_keeps_its_own_guid():
    album = SimpleNamespace(
        ratingKey=81, title="Heat", year=1995, guid="plex://album/bb", guids=[], labels=[]
    )
    artist = _item("plex://artist/cc", locations=[], albums=lambda: [album])

    rows = _rows("artist", artist)

    assert [(r["plex_id"], r["plex_guid"]) for r in rows] == [
        ("7", "plex://artist/cc"),
        ("81", "plex://album/bb"),
    ]


@pytest.mark.parametrize(
    "entry, identity",
    [
        ({"plex_id": "7", "plex_guid": "plex://movie/a"}, "7:plex://movie/a"),
        ({"plex_id": "7", "plex_guid": None}, None),
        ({"plex_id": None, "plex_guid": "plex://movie/a"}, None),
    ],
)
def test_item_identity(entry, identity):
    assert item_identity(entry) == identity


@pytest.mark.parametrize(
    "value, parsed",
    [
        ('{"plex1/Films": "7:plex://movie/a"}', {"plex1/Films": "7:plex://movie/a"}),
        (None, {}),
        ("not json", {}),
        ('["plex1/Films"]', {}),
        ('{"plex1/Films": 7, "plex1/4K": ""}', {}),
    ],
)
def test_parse_items_reads_only_a_map_of_identities(value, parsed):
    assert parse_items(value) == parsed


def test_moved_is_a_recorded_key_whose_item_changed():
    recorded = {"a": "7:plex://movie/a", "b": "8:plex://movie/a", "c": "9:plex://movie/c"}
    current = {
        "a": "7:plex://movie/b",  # re-matched
        "b": "10:plex://movie/a",  # re-added
        "c": "9:plex://movie/c",  # unchanged
        "d": "11:plex://movie/d",  # nothing on record yet
        "e": None,  # not in the snapshot now
    }

    assert moved({**recorded, "e": "12:plex://movie/e"}, current) == {"a", "b"}


@pytest.mark.parametrize(
    "current, keys, recorded, expected",
    [
        ({"a": "7:g"}, ["a"], {}, {"a": "7:g"}),
        ({"a": "8:g"}, ["a"], {"a": "7:g"}, {"a": "8:g"}),  # known now wins
        ({"a": None}, ["a"], {"a": "7:g"}, {"a": "7:g"}),  # unknown now keeps the record
        ({}, ["a", "b"], {"b": "9:g"}, {"b": "9:g"}),  # a key outside current keeps it too
        ({"a": None}, ["a"], {}, None),
    ],
)
def test_items_json_takes_the_known_item_else_the_recorded_one(
    current, keys, recorded, expected
):
    result = items_json(current, keys, recorded)
    assert (json.loads(result) if result else None) == expected
