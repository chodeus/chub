"""The Plex item an upload reached: the snapshot keeps each item's guid, and a change shows as moved."""

from types import SimpleNamespace

import pytest

from backend.util.plex import PlexClient
from backend.util.plex_identity import item_identity, moved, parse_items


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
    }

    assert moved(recorded, current) == {"a", "b"}
