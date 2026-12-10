"""A Plex sync names the films and series that posters can reach by title only."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector, InstanceConfig
from backend.util.database import ChubDB
from backend.util.plex import PlexClient
from backend.util.plex_index import warn_title_only
from tests.conftest import StubLogger


class _Item:
    labels = locations = media = ()

    def __init__(self, key, title, year, guid=None, guids=(), seasons=(), paths=()):
        self.ratingKey, self.title, self.year, self.guid = key, title, year, guid
        self.locations = list(paths)
        self.media = [SimpleNamespace(parts=[SimpleNamespace(file=p)]) for p in paths]
        self.guids = [SimpleNamespace(id=g) for g in guids]
        self._seasons = [SimpleNamespace(ratingKey=k, index=i) for k, i in seasons]

    def seasons(self):
        return self._seasons


def _sync_warnings(tmp_path, stub_logger, kind, library, items):
    """Warnings from syncing one library of a fake plex1 through the connector."""
    client = PlexClient.__new__(PlexClient)
    client.logger = StubLogger()
    section = SimpleNamespace(type=kind)
    client.plex = SimpleNamespace(
        library=SimpleNamespace(
            sections=lambda: [SimpleNamespace(title=library)],
            section=lambda name: section,
        )
    )
    client.fetch_all_plex_media_with_paging = lambda logger, sec: items

    @contextmanager
    def plex_client(_config):
        yield client

    cfg = ChubConfig()
    cfg.instances.plex["plex1"] = InstanceDetail(
        url="http://plex:32400", api="token", enabled_libraries=[library]
    )
    log = StubLogger()
    with ChubDB(stub_logger, db_path=str(tmp_path / "chub.db")) as db:
        connector = object.__new__(Connector)
        connector.db, connector.config = db, cfg
        connector.connection_manager = SimpleNamespace(get_plex_client=plex_client)
        instance = InstanceConfig(name="plex1", type="plex", url="u", api_key="k")
        result = connector._sync_single_plex_instance(instance, log)
    assert result.success
    return log.messages["warning"]


def test_a_sync_names_the_films_with_no_id(tmp_path, stub_logger):
    films = [
        _Item(1, "Heat", 1995, guids=["tmdb://949"]),
        _Item(2, "Hello, Dolly!", 1969, guid="local://12"),
        _Item(3, "Plex Only", None, guid="plex://movie/5d77"),
        _Item(4, "Old Agent", 1999, guid="com.plexapp.agents.imdb://tt0113277"),
        _Item(5, "Tvdb Only", 2001, guids=["tvdb://81189"]),
    ]

    warnings = _sync_warnings(tmp_path, stub_logger, "movie", "Movies", films)

    assert warnings == [
        "Plex 'plex1' 'Movies': 3 item(s) have no TMDB/IMDb id, so posters reach "
        "them by title only: Hello, Dolly! (1969); Plex Only; Tvdb Only (2001)"
    ]


def test_a_sync_names_each_series_with_no_id_once(tmp_path, stub_logger):
    shows = [
        _Item(1, "Dark", 2017, guids=["tvdb://334824"], seasons=[(11, 1)]),
        _Item(2, "Home Movies", 2019, guid="local://7", seasons=[(21, 1), (22, None)]),
    ]

    warnings = _sync_warnings(tmp_path, stub_logger, "show", "TV", shows)

    assert warnings == [
        "Plex 'plex1' 'TV': 1 item(s) have no TVDB/TMDB/IMDb id, so posters reach "
        "them by title only: Home Movies (2019)"
    ]


@pytest.mark.parametrize(
    "kind, ids, seasons",
    [("movie", "TMDB/IMDb", ()), ("show", "TVDB/TMDB/IMDb", [(9, 1), (8, None)])],
    ids=["films", "series"],
)
def test_two_items_with_one_title_and_year_count_as_two(
    tmp_path, stub_logger, kind, ids, seasons
):
    twins = [
        _Item(1, "Twin", 2020, guid="local://1", seasons=seasons, paths=["/a/Twin"]),
        _Item(2, "Twin", 2020, guid="local://2", seasons=seasons, paths=["/b/Twin"]),
    ]

    warnings = _sync_warnings(tmp_path, stub_logger, kind, "Library", twins)

    assert warnings == [
        f"Plex 'plex1' 'Library': 2 item(s) have no {ids} id, so posters reach "
        "them by title only: Twin (2020); Twin (2020)"
    ]


def _row(title, asset_type="movie", guids=None):
    return {
        "title": title,
        "year": "2001",
        "asset_type": asset_type,
        "guids": guids or {},
    }


def test_a_long_list_names_fifteen_and_debug_logs_all():
    rows = [_row(f"Film {n}") for n in range(17)] + [
        _row("Saw", guids='{"imdb": "tt0387564"}'),
        _row("Alien", "collection"),
    ]
    log = StubLogger()

    warn_title_only(rows, "Plex 'plex1' 'Films'", log)

    named = "; ".join(f"Film {n} (2001)" for n in range(15))
    assert log.messages["warning"] == [
        "Plex 'plex1' 'Films': 17 item(s) have no TMDB/IMDb id, so posters reach "
        f"them by title only: {named} and 2 more (debug log lists them all)"
    ]
    every = "; ".join(f"Film {n} (2001)" for n in range(17))
    assert log.messages["debug"] == [
        f"Plex 'plex1' 'Films': every item with no id: {every}"
    ]
