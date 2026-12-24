"""A Match nothing placed at once names the next Poster Renamerr run only if that run places it."""

import pytest

from backend.util.config import PlexScope
from backend.util.database import ChubDB
from tests.conftest import StubLogger
from tests.test_poster_renamerr import (
    _apply_dune_pick,
    _dune_also_in,
    _poster_run_with_chained_assets,
)

NEXT_RUN = "it will be applied on the next poster_renamerr run"


@pytest.fixture
def module(tmp_path, monkeypatch):
    """Poster Renamerr on radarr1 with Border Replacerr on, so a Match copies nothing itself."""
    m, *_ = _poster_run_with_chained_assets(tmp_path, monkeypatch)
    m.config.run_border_replacerr = True
    return m


def test_a_match_on_a_selected_instance_waits_for_the_next_run(module, tmp_path):
    assert module.config.instances == ["radarr1"]

    _picked, reply = _apply_dune_pick(tmp_path)

    assert not reply["data"]["applied"]
    assert NEXT_RUN in reply["message"]


def test_a_match_on_an_instance_not_selected_says_to_select_it(module, tmp_path):
    other = _dune_also_in(tmp_path, "radarr2")

    _picked, reply = _apply_dune_pick(tmp_path, media_id=other)

    assert not reply["data"]["applied"]
    assert NEXT_RUN not in reply["message"]
    assert "Select radarr2 under Instances in its settings" in reply["message"]
    assert "Upload posters" not in reply["message"]


@pytest.mark.parametrize("kind", ["media", "collection"])
def test_a_match_for_plex_says_to_turn_uploads_on(module, tmp_path, kind):
    """Selecting the instance alone would match the poster and never upload it."""
    module.config.apply_method = "plex"
    module.config.plex_scope = []
    media_id = _dune_also_in(tmp_path, "radarr2")
    if kind == "collection":
        with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
            db.collection.upsert({"title": "Dune", "library_name": "Movies"}, "plex1")
            media_id = db.collection.get_by_instance("plex1")[0]["id"]

    _picked, reply = _apply_dune_pick(tmp_path, media_id=media_id, kind=kind)

    assert not reply["data"]["applied"]
    assert "Upload posters on, in its settings" in reply["message"]


SCOPES = {
    "library named": (PlexScope(instance="plex1", library_names=["Movies"], match_collections=True), True),
    "no library named": (PlexScope(instance="plex1", match_collections=True), True),
    "collections off": (PlexScope(instance="plex1", library_names=["Movies"]), False),
    "another library": (PlexScope(instance="plex1", library_names=["TV"], match_collections=True), False),
    "another server": (PlexScope(instance="plex2", match_collections=True), False),
}


@pytest.mark.parametrize("case", SCOPES)
def test_a_collection_is_covered_when_a_run_reads_it(module, tmp_path, case):
    scope, expected = SCOPES[case]
    module.config.plex_scope = [scope]
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.collection.upsert({"title": "Dune Saga", "library_name": "Movies"}, "plex1")
        row = db.collection.get_by_instance("plex1")[0]
        run = [r["title"] for r in module._rows_in_scope(db)]

    assert ("Dune Saga" in run) is expected
    assert module.covers(row, "collection") is expected


def test_a_collection_match_no_run_reads_says_what_to_select(module, tmp_path):
    module.config.plex_scope = []
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.collection.upsert({"title": "Dune", "library_name": "Movies"}, "plex1")
        row = db.collection.get_by_instance("plex1")[0]

    _picked, reply = _apply_dune_pick(tmp_path, media_id=row["id"], kind="collection")

    assert "Select Movies of plex1 under Plex Libraries" in reply["message"]
