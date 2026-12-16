"""The Plex item an upload reached: the snapshot keeps each item's guid, and a change shows as moved."""

import json
from types import SimpleNamespace

import pytest

from backend.util.plex import PlexClient
from backend.util.plex_identity import (
    after_skip,
    coverage,
    coverage_json,
    item_identity,
    items_json,
    library_items,
    moved,
    parse_items,
)
from backend.util.plex_index import PlexMediaIndex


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
        ('{"plex1/Films": 7, "plex1/4K": ""}', {"plex1/4K": ""}),  # "": item unknown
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
        "f": "13:plex://movie/f",  # reached by a live search: no item on record
    }

    assert moved({**recorded, "e": "12:plex://movie/e", "f": ""}, current) == {"a", "b"}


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


@pytest.mark.parametrize(
    "legacy, items, covered",
    [
        (None, None, {}),
        ("not-json", "", {}),
        ('{"x": 1}', None, {}),
        ('["A", "B"]', None, {"plex1/A": "", "plex2/B": ""}),
        ('["A", "Gone"]', None, {"plex1/A": ""}),  # a library no server holds now
        (
            '["A"]',
            '{"plex1/A": "7:g", "plex2/B": ""}',
            {"plex1/A": "7:g", "plex2/B": ""},
        ),
    ],
)
def test_a_legacy_library_name_counts_for_the_server_holding_it(legacy, items, covered):
    row = {"uploaded_libraries": legacy, "uploaded_items": items}

    assert coverage(row, {"A": "plex1", "B": "plex2"}) == covered


@pytest.mark.parametrize(
    "current, recorded, expected",
    [
        ({"a": "8:g"}, {"a": "7:g"}, {"a": "8:g"}),  # known now wins
        ({"a": None}, {"a": "7:g"}, {"a": "7:g"}),  # unknown now keeps the record
        ({"a": None}, {}, {"a": ""}),  # a live search: covered, item unknown
    ],
)
def test_coverage_json_keeps_a_key_whose_item_is_unknown(current, recorded, expected):
    assert json.loads(coverage_json(["a"], current, recorded)) == expected


def test_library_items_names_every_copy_in_a_library():
    entries = [
        {"instance_name": "plex1", "library_name": "Films", "plex_id": "8", "plex_guid": "g2"},
        {"instance_name": "plex1", "library_name": "Films", "plex_id": "7", "plex_guid": "g1"},
        {"instance_name": "plex1", "library_name": "4K", "plex_id": "9", "plex_guid": None},
        {"instance_name": "plex1", "library_name": "4K", "plex_id": "10", "plex_guid": "g1"},
        {"library_name": "Live", "plex_id": None},  # a live-search target names no instance
    ]

    assert library_items(entries) == {"plex1/Films": "7:g1,8:g2", "plex1/4K": None}
    assert library_items(entries[4:], "plex2") == {"plex2/Live": None}


@pytest.mark.parametrize(
    "current, recorded, expected",
    [
        ({"a": "7:g"}, {}, {"a": "7:g"}),  # the first skip records the baseline
        ({"a": "7:g"}, {"a": "7:g"}, None),  # nothing changed: nothing to write
        ({"a": None}, {"a": "7:g", "b": "8:g"}, None),  # unknown now, or out of targets
        ({"a": "7:g"}, {"b": "8:g"}, {"a": "7:g", "b": "8:g"}),
    ],
)
def test_after_skip_adds_what_is_known_and_keeps_the_rest(current, recorded, expected):
    result = after_skip(current, recorded)
    assert (json.loads(result) if result else None) == expected


def test_a_show_standing_in_for_its_season_carries_no_identity():
    show = {
        "plex_id": "10", "instance_name": "plex1", "asset_type": "show",
        "library_name": "TV", "title": "Daredevil", "normalized_title": "daredevil",
        "season_number": None, "guids": {"tvdb": "281662"}, "plex_guid": "plex://show/d",
    }
    index = PlexMediaIndex([show])
    asset = {"title": "Daredevil", "tvdb_id": 281662}

    seasons, _ = index.resolve(
        {**asset, "season_number": 2}, media_type="season", season_number=2
    )
    shows, _ = index.resolve(asset, media_type="show")

    assert [(e["plex_id"], item_identity(e)) for e in seasons] == [("10", None)]
    assert [item_identity(e) for e in shows] == ["10:plex://show/d"]
