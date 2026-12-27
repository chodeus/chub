"""plex_collections reads a whole Plex server live; a failed library listing fails."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from plexapi.exceptions import NotFound

from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector, plex_collections
from backend.util.database import ChubDB
from backend.util.instance_connections import ConnectionManager
from backend.util.plex import PlexClient


def _logger():
    return SimpleNamespace(
        debug=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        get_adapter=lambda *a, **k: _logger(),
    )


def plex_server(sections, photos=()):
    """A plexapi server: library -> its collection titles (a dict or pairs, for a
    repeated title); an error raises where read."""

    def library(name, held):
        def search(libtype):
            if isinstance(held, Exception):
                raise held
            return [
                SimpleNamespace(
                    title=t, smart=False, minYear=None, ratingKey=i, guid=f"c://{i}"
                )
                for i, t in enumerate(held, 1)
            ]

        kind = "photo" if name in photos else "movie"
        return SimpleNamespace(title=name, type=kind, language="en-US", search=search)

    def listing():
        if isinstance(sections, Exception):
            raise sections
        pairs = sections.items() if isinstance(sections, dict) else sections
        return [library(name, held) for name, held in pairs]

    def section(name):  # plexapi returns the last of a repeated title
        return [s for s in listing() if s.title == name][-1]

    return SimpleNamespace(library=SimpleNamespace(sections=listing, section=section))


@pytest.fixture
def plex(monkeypatch, tmp_path):
    """The real Connector over plex_main, which opted in Movies only."""
    cfg = ChubConfig()
    cfg.instances.plex["plex_main"] = InstanceDetail(
        url="http://plex:32400", api="token", enabled_libraries=["Movies"]
    )
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.connector.load_config", lambda: cfg)
    state = SimpleNamespace(cfg=cfg, sections={}, photos=(), connects=0, seeded=[])

    @contextmanager
    def connect(self, instance_config):
        state.connects += 1
        client = object.__new__(PlexClient)
        client.logger = _logger()
        client.plex = plex_server(state.sections, state.photos)
        yield client

    def seed(name, libraries):
        state.seeded.append((name, libraries))
        return True

    monkeypatch.setattr(ConnectionManager, "get_plex_client", connect)
    monkeypatch.setattr("backend.util.connector.seed_plex_enabled_libraries", seed)
    with ChubDB(_logger(), db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        state.db = db
        yield state


def test_reads_every_library_whatever_the_opt_in_and_caches_nothing(plex):
    plex.sections = {"Movies": ["Star Wars"], "TV Shows": ["Arrowverse"]}

    rows = plex_collections(plex.db, _logger(), ["plex_main"], "the check")

    assert sorted((r["instance_name"], r["title"]) for r in rows) == [
        ("plex_main", "Arrowverse"),
        ("plex_main", "Star Wars"),
    ]
    assert plex.db.collection.get_all() == []


def test_reads_two_libraries_that_share_a_title(plex):
    plex.sections = [("Movies", ["Star Wars"]), ("Movies", ["Arrowverse"])]

    rows = plex_collections(plex.db, _logger(), ["plex_main"], "the check")

    assert sorted(r["title"] for r in rows) == ["Arrowverse", "Star Wars"]


# plexapi: "Collections are not available for a Photo library"
def test_skips_a_photo_library(plex):
    plex.sections = {"Movies": ["Star Wars"], "Photos": RuntimeError("bad_request")}
    plex.photos = {"Photos"}

    rows = plex_collections(plex.db, _logger(), ["plex_main"], "the check")

    assert [r["title"] for r in rows] == ["Star Wars"]


@pytest.mark.parametrize(
    "sections",
    [
        RuntimeError("timed out"),
        {"Movies": ["Star Wars"], "TV Shows": OSError("reset")},
        {"Movies": ["Star Wars"], "TV Shows": NotFound("gone since the listing")},
    ],
    ids=["listing-fails", "library-fails", "library-gone"],
)
def test_a_server_it_cannot_read_whole_returns_none(plex, sections):
    plex.sections = sections

    found = plex_collections(plex.db, _logger(), ["plex_main"], "the check")

    assert found is None


@pytest.mark.parametrize("disable", [False, True], ids=["unknown", "disabled"])
def test_refuses_a_name_it_cannot_read(plex, disable):
    plex.sections = {"Movies": ["Star Wars"]}
    plex.cfg.instances.plex["plex_main"].enabled = not disable
    name = "plex_main" if disable else "plex_4k"

    found = plex_collections(plex.db, _logger(), [name], "the check")

    assert found is None
    assert plex.connects == 0


@pytest.mark.parametrize(
    "sync", ["update_plex_database", "update_collections_database"]
)
def test_a_failed_library_listing_fails_the_sync_and_opts_nothing_out(plex, sync):
    plex.cfg.instances.plex["plex_main"].enabled_libraries = None
    plex.sections = RuntimeError("timed out")
    instance_map = {"arrs": [], "plex": {"plex_main": []}}

    with Connector(db=plex.db, logger=_logger(), instance_map=instance_map) as c:
        results = getattr(c, sync)()

    assert [r.success for r in results] == [False]
    assert plex.seeded == []
