"""Plex path: an art pick on one row of an item holds its Plex copies against the item's other rows."""

import os
import time
from types import SimpleNamespace

import pytest

from backend.util.database import ChubDB
from tests.conftest import StubLogger
from tests.test_asset_renamerr import _standalone_run
from tests.test_collection_identity import _sync
from tests.test_unmatched_artwork_stats import _module as _view

DUNE = {"guids": {"tmdb": "438631"}, "title": "Dune", "normalized_title": "dune", "year": 2021}
COPIES = [("Films", "100"), ("Films 4K", "200")]
LOGO = "Dune (2021) {tmdb-438631} - Logo.png"


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


class FakePlex:
    """Plex at its client: what each copy shows, per upload method."""

    def __init__(self):
        self.shown = {}
        self.refuse = False
        self.rejects = set()  # file bytes Plex refuses

    def section_type(self, library_name):
        return "movie"

    def find_live(self, libraries, row, _known=()):
        return [{"library_name": lib} for lib in libraries], []

    def _upload(self, method, library_name, filepath, plex_id):
        with open(filepath, "rb") as f:
            data = f.read()
        if self.refuse or data in self.rejects:
            return False
        self.shown[(library_name, plex_id, method)] = data
        return True

    def upload_logo(self, library_name, item_title, filepath=None, plex_id=None, **kw):
        return self._upload("logo", library_name, filepath, plex_id)

    def upload_art(self, library_name, item_title, filepath=None, plex_id=None, **kw):
        return self._upload("background", library_name, filepath, plex_id)


def _twin(db, instance, folder="Dune (2021)"):
    db.media.upsert(
        {
            "title": "Dune",
            "normalized_title": "dune",
            "alternate_titles": "[]",
            "year": 2021,
            "tmdb_id": 438631,
            "folder": folder,
            "status": "released",
            "has_content": 1,
        },
        "movie",
        "radarr",
        instance,
    )
    return db.media.get_by_instance(instance)[0]["id"]


def _plex_run(db, monkeypatch, tmp_path, instances=("radarr1", "radarr4k"), types=("logo",)):
    """A real run() on the Plex path: radarr1's Dune (from _standalone_run) and its radarr4k twin, two Plex copies."""
    m = _standalone_run(
        db,
        monkeypatch,
        tmp_path,
        tmp_path / "unused",
        apply_method="plex",
        plex_scope=[
            SimpleNamespace(
                instance="plex1", library_names=["Films", "Films 4K"], add_posters=True
            )
        ],
    )
    m.config.instances = list(instances)
    m.config.asset_types = list(types)
    _twin(db, "radarr4k")
    for library, plex_id in COPIES:
        db.plex.upsert(
            {"plex_id": plex_id, "instance_name": "plex1", "asset_type": "movie",
             "library_name": library, "labels": [], "season_number": None, **DUNE}
        )
    plex = FakePlex()
    m._plex_clients = {"plex1": plex}
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *a, **k: False
    )
    return m, plex


def _pick(db, tmp_path, media_id, image_type="logo", kind="media"):
    picks = tmp_path / "picks"
    picks.mkdir(exist_ok=True)
    path = picks / f"{image_type}.png"
    path.write_bytes(b"pick")
    db.media_asset_matches.set_user_confirmed(
        kind, media_id, image_type, True, matched_file=str(path)
    )


def _plex_pick(db, target_id, kind="media"):
    """A pick as the picker leaves it once Plex took it."""
    db.media_asset_matches.set_user_confirmed(kind, target_id, "logo", True, matched_file="/picks/logo.png")
    db.media_asset_matches.upsert(
        target_kind=kind, target_id=target_id, image_type="logo", source="local",
        matched_file="/picks/logo.png", applied_method="plex", match_status="applied",
    )


def _shows(plex, method="logo"):
    return {plex.shown.get((library, plex_id, method)) for library, plex_id in COPIES}


def _update_source(tmp_path, name=LOGO):
    later = time.time() + 60
    os.utime(tmp_path / "src" / name, (later, later))


@pytest.mark.parametrize("picked_row", ["radarr1", "radarr4k"])
def test_a_pick_on_either_twin_stays_in_every_plex_copy(db, monkeypatch, tmp_path, picked_row):
    m, plex = _plex_run(db, monkeypatch, tmp_path)
    _pick(db, tmp_path, db.media.get_by_instance(picked_row)[0]["id"])
    m.run()
    assert _shows(plex) == {b"pick"}
    # The twin's drive file is updated: its newer art still does not cover the pick.
    _update_source(tmp_path)
    m.logger.messages["info"].clear()
    m.run()
    assert _shows(plex) == {b"pick"}
    assert m.logger.messages["info"].count(
        "Did not upload 1 artwork image(s): another row for the same Plex item"
        " has a picked image of that type"
    ) == 1


def test_a_pick_plex_refuses_holds_nothing(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path)
    _pick(db, tmp_path, 1)
    plex.rejects = {b"pick"}
    m.run()
    assert _shows(plex) == {b"png"}
    assert _review(db) == (1, 1)


def test_with_no_pick_both_twins_upload_their_art(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path)
    m.run()
    assert _shows(plex) == {b"png"}
    assert db.media_asset_matches.get_one("media", 2, "logo")["match_status"] == "applied"


def test_a_pick_holds_only_its_own_image_type(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path, types=("logo", "background"))
    (tmp_path / "src" / "Dune (2021) {tmdb-438631} - Background.png").write_bytes(b"art")
    _pick(db, tmp_path, 1, "logo")
    m.run()
    assert _shows(plex, "logo") == {b"pick"}
    assert _shows(plex, "background") == {b"art"}


@pytest.mark.parametrize("plex_took_it", [True, False])
def test_a_pick_on_a_row_outside_the_run_holds_its_twin_once_plex_has_it(
    db, monkeypatch, tmp_path, plex_took_it
):
    m, plex = _plex_run(db, monkeypatch, tmp_path, instances=("radarr4k",))
    pick = tmp_path / "mine.png"
    pick.write_bytes(b"pick")
    plex.refuse = not plex_took_it
    applied, _detail = m.apply_chosen_asset(db, "media", db.media.get_by_id(1), "logo", str(pick))
    assert applied is plex_took_it
    plex.refuse = False
    m.run()
    # A pick Plex never got holds nothing: the twin's art is better than none.
    assert _shows(plex) == ({b"pick"} if plex_took_it else {b"png"})


def test_a_collection_pick_never_holds_a_movie_with_its_id(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path)
    _plex_pick(db, 1, kind="collection")
    m.run()
    assert _shows(plex) == {b"png"}


def test_a_pick_whose_media_row_is_gone_holds_nothing(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path)
    _plex_pick(db, 999)
    m.run()
    assert _shows(plex) == {b"png"}


def test_on_the_kometa_path_a_twin_with_its_own_folder_gets_its_own_art(db, monkeypatch, tmp_path):
    dest = tmp_path / "kometa"
    dest.mkdir()
    m = _standalone_run(db, monkeypatch, tmp_path, dest)
    m.config.instances = ["radarr1", "radarr4k"]
    _twin(db, "radarr4k", folder="Dune 4K (2021)")
    # The pick was made while art went to Plex; then art moved to Kometa.
    m.config.apply_method = "plex"
    m.config.plex_scope = [
        SimpleNamespace(instance="plex1", library_names=["Films"], add_posters=True)
    ]
    m._plex_clients = {"plex1": FakePlex()}
    pick = tmp_path / "mine.png"
    pick.write_bytes(b"pick")
    applied, _detail = m.apply_chosen_asset(db, "media", db.media.get_by_id(1), "logo", str(pick))
    assert applied
    m.config.apply_method = "kometa"
    m.run()
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == {
        "Dune (2021)_logo.png": b"pick",
        "Dune 4K (2021)_logo.png": b"png",
    }


def _review(db):
    """The artwork view's logo counts, as the Unmatched page shows them."""
    view = _view(["logo"])
    view.config.instances = ["radarr1", "radarr4k"]
    stats = view.get_artwork_stats(db)["types"]["logo"]
    return stats["applied"], stats["needs_review"]


def test_a_held_twin_leaves_needs_review_once_the_pick_covers_it(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path)
    plex.refuse = True
    m.run()
    assert _review(db) == (0, 2)
    plex.refuse = False
    pick = tmp_path / "mine.png"
    pick.write_bytes(b"pick")
    m.apply_chosen_asset(db, "media", db.media.get_by_id(1), "logo", str(pick))
    m.run()
    assert _shows(plex) == {b"pick"}
    assert _review(db) == (2, 0)


def test_after_an_unlock_the_twin_uploads_its_own_art_again(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path, instances=("radarr4k",))
    m.run()
    pick = tmp_path / "mine.png"
    pick.write_bytes(b"pick")
    m.apply_chosen_asset(db, "media", db.media.get_by_id(1), "logo", str(pick))
    m.run()
    assert _shows(plex) == {b"pick"}
    db.media_asset_matches.set_user_confirmed("media", 1, "logo", False)
    m.run()
    assert _shows(plex) == {b"png"}


def test_a_dry_run_records_no_held_twin(db, monkeypatch, tmp_path):
    m, plex = _plex_run(db, monkeypatch, tmp_path)
    _pick(db, tmp_path, 1)
    m.config.dry_run = True
    m.run()
    assert db.media_asset_matches.get_one("media", 2, "logo") is None


def test_a_collection_pick_never_holds_a_same_titled_collection_elsewhere(db, monkeypatch, tmp_path):
    m = _standalone_run(db, monkeypatch, tmp_path, tmp_path / "unused", apply_method="plex")
    m.config.instances = []
    m.config.plex_scope = [
        SimpleNamespace(
            instance="plex1",
            library_names=["Movies", "Movies 4K"],
            add_posters=True,
            match_collections=True,
        )
    ]
    _sync(db, ("Star Wars Collection", "50", "collection://a"), library="Movies")
    _sync(db, ("Star Wars Collection", "60", "collection://b"), library="Movies 4K")
    (tmp_path / "src" / "Star Wars Collection - Logo.png").write_bytes(b"png")
    plex = FakePlex()
    m._plex_clients = {"plex1": plex}
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *a, **k: False
    )
    picked = db.collection.get_by_instance_and_library("plex1", "Movies")[0]["id"]
    _pick(db, tmp_path, picked, kind="collection")
    m.run()
    assert plex.shown == {
        ("Movies", "50", "logo"): b"pick",
        ("Movies 4K", "60", "logo"): b"png",
    }
