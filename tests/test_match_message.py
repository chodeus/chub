"""A Match nothing placed at once names the next Poster Renamerr run only if that run places it."""

import pytest
from PIL import Image

from backend.util.config import InstanceDetail, PlexScope
from backend.util.database import ChubDB
from tests.conftest import StubLogger
from tests.test_poster_renamerr import (
    _apply_dune_pick,
    _dune_also_in,
    _poster_run_with_chained_assets,
)
from tests.test_poster_plex_identity import _refresh
from tests.test_right_plex_item import _client, _Item, _Section
from tests.test_upload_kinds import _item as _plex_item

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


def _image(picked):
    with Image.new("RGB", (100, 150), "red") as poster:
        poster.save(picked)


def test_a_match_the_border_pass_places_waits_for_the_next_run(module, tmp_path):
    """The border pass places every matched poster, its instance selected or not."""
    other = _dune_also_in(tmp_path, "radarr2", folder="Dune 4K (2021)")

    picked, reply = _apply_dune_pick(tmp_path, media_id=other)
    _image(picked)
    placed = tmp_path / "posters" / "Dune 4K (2021).jpg"
    before = placed.exists()
    module.run()

    assert not reply["data"]["applied"]
    assert NEXT_RUN in reply["message"]
    assert (before, placed.is_file()) == (False, True)


@pytest.mark.parametrize("borders", [True, False])
def test_only_the_border_pass_places_a_row_of_an_instance_not_selected(module, borders):
    module.config.run_border_replacerr = borders
    row = {"instance_name": "radarr2", "renamed_file": "/posters/Dune (2021).jpg"}

    covered = module.covers(row, "media")

    assert covered is borders


def test_a_match_on_an_instance_not_selected_says_to_select_it(
    module, tmp_path, monkeypatch
):
    module.config.run_border_replacerr = False
    monkeypatch.setattr(type(module), "process_file", lambda *a, **k: False)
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


@pytest.fixture
def plex_path(module, tmp_path, monkeypatch):
    """Poster Renamerr uploads to plex1, only "Movies" enabled; call it to set the client."""
    module.config.run_border_replacerr = False
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        _refresh(db, "Movies", _plex_item("1", "Movies", "movie", "Alien", {"tmdb": "348"}))
    cfg = module.full_config
    cfg.poster_renamerr.apply_method = "plex"
    cfg.poster_renamerr.plex_scope = [PlexScope(instance="plex1", add_posters=True)]
    cfg.instances.plex["plex1"] = InstanceDetail(
        url="http://plex", api="t", enabled_libraries=["Movies"]
    )
    monkeypatch.setattr("backend.util.upload_posters.load_config", lambda: cfg)
    return lambda client: monkeypatch.setattr(
        "backend.util.upload_posters.PlexClient", lambda *a: client
    )


@pytest.mark.parametrize("library", ["Movies", "Movies 4K"])
def test_a_match_says_applied_only_when_plex_took_the_poster(plex_path, library, tmp_path):
    film = _Item(8, "Dune", year=2021, tmdb="438631")
    libraries = {name: _Section(name, "movie", []) for name in ("Movies", "Movies 4K")}
    libraries[library].items.append(film)
    plex_path(_client(*libraries.values()))

    _picked, reply = _apply_dune_pick(tmp_path)

    in_plex = library == "Movies"
    assert reply["data"]["applied"] is in_plex
    assert film.uploads == (["poster"] if in_plex else [])
    assert reply["message"] == (
        "Poster applied to Plex"
        if in_plex
        else "Match saved and locked, but nothing was uploaded: only in a Plex library "
        "that is not enabled in CHUB (Movies 4K)"
    )


@pytest.mark.parametrize(
    "turned_off, why",
    [
        (True, "Every Plex server to upload to is turned off in Settings → Instances"),
        (False, "No Plex instances enabled for poster upload"),
    ],
    ids=["plex-turned-off", "no-uploads"],
)
def test_a_match_no_plex_can_take_does_not_promise_the_next_run(
    module, plex_path, tmp_path, turned_off, why
):
    cfg = module.full_config
    cfg.instances.plex["plex1"].enabled = not turned_off
    cfg.poster_renamerr.plex_scope[0].add_posters = turned_off

    _picked, reply = _apply_dune_pick(tmp_path)

    assert not reply["data"]["applied"]
    assert reply["message"] == f"Match saved and locked, but nothing was uploaded: {why}"


@pytest.mark.parametrize("kind", ["media", "collection"])
def test_a_match_for_a_plex_turned_off_beside_one_that_is_on_says_so(
    module, plex_path, tmp_path, kind
):
    cfg = module.full_config
    cfg.instances.plex["plex2"] = InstanceDetail(url="http://p2", api="t", enabled=False)
    cfg.poster_renamerr.plex_scope.append(
        PlexScope(instance="plex2", add_posters=True, match_collections=True)
    )
    plex_path(_client(_Section("Movies", "movie", [])))
    media_id = 1
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        dune = _plex_item("7", "Movies", "movie", "Dune", {"tmdb": "438631"})
        _refresh(db, "Movies", {**dune, "instance_name": "plex2"}, server="plex2")
        if kind == "collection":
            db.collection.upsert({"title": "Dune", "library_name": "Movies"}, "plex2")
            media_id = db.collection.get_by_instance("plex2")[0]["id"]

    _picked, reply = _apply_dune_pick(tmp_path, media_id=media_id, kind=kind)

    assert not reply["data"]["applied"]
    assert reply["message"] == (
        "Match saved and locked, but nothing was uploaded: its Plex server is turned "
        "off in Settings → Instances"
    )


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


def test_a_collection_match_no_run_reads_says_what_to_select(
    module, tmp_path, monkeypatch
):
    module.config.run_border_replacerr = False
    monkeypatch.setattr(type(module), "process_file", lambda *a, **k: False)
    module.config.plex_scope = []
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        db.collection.upsert({"title": "Dune", "library_name": "Movies"}, "plex1")
        row = db.collection.get_by_instance("plex1")[0]

    _picked, reply = _apply_dune_pick(tmp_path, media_id=row["id"], kind="collection")

    assert "Select Movies of plex1 under Plex Libraries" in reply["message"]
