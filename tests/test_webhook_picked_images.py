"""A second copy gets the poster or logo the user picked on the other instance's row of the title."""

import json

import pytest

from backend.api.posters.matching import get_match_candidates
from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.poster_renamerr import PosterRenamerr
from backend.modules.poster_staging import art_for_plex, picked_art, picked_items, plex_item, with_picks
from backend.util.asset_candidates import with_film_files_of_shows
from backend.util.database.media_cache import MediaCache
from tests.conftest import StubLogger
from tests.test_webhook_second_copy import (
    DONE,
    NEW_FILM,
    OWED,
    SEASON_1,
    _Art,
    _episode,
    _logos_to_plex,
    _Movie,
    _no_poster,
    _retry,
    _show,
    _uhd_film,
    _with_hd_film,
    _with_hd_show,
)
from tests.test_webhook_second_copy import plex as plex  # noqa: PLC0414

HD_PICK, UHD_PICK = (1, b"pick"), (2, b"pick")


def _pick_poster(plex, instance="hd", season=None):
    """The user picks another poster for this instance's film, or its show's season."""
    pick = plex.drive.parent / "pick.jpg"
    pick.write_bytes(b"pick")
    with plex.db() as db:
        rows = db.media.get_by_title_year_instance("Dune", 2021, instance)
        row = next(row for row in rows if row["season_number"] == season)
        db.media.execute_query(
            "UPDATE media_cache SET original_file=?, matched=1 WHERE id=?", (str(pick), row["id"])
        )
        db.media.approve_match(row["id"])
    return pick


@pytest.fixture
def posters(monkeypatch):
    """The bytes of each poster sent to Plex, by ratingKey."""
    sent = {}

    def upload(self, url=None, filepath=None):
        with open(filepath, "rb") as image:
            sent[self.ratingKey] = image.read()
        self.uploads += 1

    monkeypatch.setattr(_Art, "uploadPoster", upload)
    return sent


@pytest.mark.parametrize("drive_has_one", [True, False], ids=["drive-poster", "only-the-pick"])
def test_the_new_copy_gets_the_poster_picked_on_the_other_instance(plex, posters, drive_has_one):
    _with_hd_film(plex)
    pick = _pick_poster(plex)
    if not drive_has_one:
        (plex.drive / "Dune (2021) {tmdb-438631}.jpg").unlink()
    plex.scans.append(lambda: plex.libraries["Movies 4K"].append(_uhd_film()))

    result = plex.webhook(**NEW_FILM)

    assert (posters, result["message"]) == ({1: b"pick", 2: b"pick"}, DONE)
    with plex.db() as db:
        rows = {r["instance_name"]: r for r in db.media.get_all() if r["asset_type"] == "movie"}
    assert (rows["hd"]["original_file"], rows["hd"]["user_confirmed"]) == (str(pick), 1)
    assert not rows["uhd"]["user_confirmed"]


def test_a_pick_reaches_the_new_copy_of_a_retry_too(plex, posters):
    _with_hd_film(plex)
    _pick_poster(plex)
    plex.webhook(**NEW_FILM)
    plex.libraries["Movies 4K"].append(_uhd_film())

    result = _retry(plex)

    assert (result["success"], posters) == (True, {1: b"pick", 2: b"pick"})


def _logos_sent(plex, monkeypatch):
    """_logos_to_plex, with the bytes of each logo beside its ratingKey."""
    sent = []

    def upload(self, url=None, filepath=None):
        with open(filepath, "rb") as image:
            sent.append((self.ratingKey, image.read()))

    _logos_to_plex(plex, monkeypatch)
    monkeypatch.setattr(_Movie, "uploadLogo", upload)
    return sent


def _pick_logo(plex, instance="hd"):
    """The user picks a logo for this instance's film, and Plex takes it."""
    pick = plex.drive.parent / "logo.png"
    pick.write_bytes(b"pick")
    with plex.db() as db:
        row = db.media.get_by_title_year_instance("Dune", 2021, instance)[0]
        applied, detail = AssetRenamerr(logger=StubLogger()).apply_chosen_asset(
            db, "media", row, "logo", str(pick)
        )
    assert applied, detail
    return pick


@pytest.mark.parametrize("types", [["logo"], ["background"]], ids=["logos-on", "logos-off"])
def test_the_new_copy_gets_the_logo_picked_on_the_other_instance(plex, monkeypatch, types):
    _with_hd_film(plex)
    sent = _logos_sent(plex, monkeypatch)
    _pick_logo(plex)
    assert sent == [HD_PICK]
    plex.cfg.asset_renamerr.asset_types = types
    plex.scans.append(lambda: plex.libraries["Movies 4K"].append(_uhd_film()))

    result = plex.webhook(**NEW_FILM)

    assert (sent, result["message"]) == ([HD_PICK, UHD_PICK] if types == ["logo"] else [HD_PICK], DONE)


def test_a_season_poster_picked_on_the_other_instance_reaches_the_new_copy(plex, posters):
    _with_hd_show(plex)
    uhd = _show(2, "/data/uhd/tv/Dune (2021)", s1=["uhd1.mkv"])
    plex.webhook("tv-hd", **SEASON_1, episodeFile=_episode("hd1.mkv"))
    _pick_poster(plex, "tv-hd", season=1)
    plex.libraries["TV 4K"].append(uhd)

    result = plex.webhook("tv-uhd", **SEASON_1, episodeFile=_episode("uhd1.mkv"))

    assert (posters, result["message"]) == ({1: b"poster", 11: b"pick", 2: b"poster", 21: b"pick"}, DONE)


def _hd_file_gone(plex):
    """Radarr HD keeps the film, without its file."""
    with plex.db() as db:
        db.media.execute_query("UPDATE media_cache SET has_content = 0 WHERE instance_name = 'hd'")


def _hd_left_out(plex):
    """The settings of both modules leave Radarr HD out."""
    plex.cfg.asset_renamerr.instances = plex.cfg.poster_renamerr.instances = ["uhd"]


@pytest.mark.parametrize("change", [_hd_file_gone, _hd_left_out])
def test_a_logo_picked_on_a_row_that_gets_no_other_art_reaches_the_new_copy(plex, monkeypatch, change):
    _with_hd_film(plex)
    sent = _logos_sent(plex, monkeypatch)
    _pick_logo(plex)
    change(plex)
    plex.libraries["Movies 4K"].append(_uhd_film())

    result = plex.webhook(**NEW_FILM)

    assert (sent, result["message"]) == ([HD_PICK, UHD_PICK], DONE)


@pytest.mark.parametrize("change", [lambda _plex: None, _hd_file_gone, _hd_left_out], ids=["covered", "no-file", "left-out"])
def test_a_scheduled_run_takes_the_picked_images_to_a_copy_scanned_since(plex, posters, monkeypatch, change):
    _with_hd_film(plex)
    logos = _logos_sent(plex, monkeypatch)
    plex.cfg.poster_renamerr.instances = ["hd", "uhd"]
    _pick_poster(plex)
    _pick_logo(plex)
    plex.webhook(**NEW_FILM)
    change(plex)
    uhd = _uhd_film()
    plex.libraries["Movies 4K"].append(uhd)
    plex.cache("Movies 4K", uhd)
    monkeypatch.setattr("backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: None)

    renamer = PosterRenamerr(logger=StubLogger())
    with plex.db() as db, renamer.apply_staging():
        carried = [row["original_file"] for row in renamer.get_matched_assets(db)]
        AssetRenamerr(logger=StubLogger()).match_and_apply_assets(db)

    assert (carried, logos) == ([str(plex.drive.parent / "pick.jpg")], [HD_PICK, UHD_PICK])


def test_a_picked_logo_that_plex_takes_in_a_run_is_not_replaced_by_the_next_row(plex, monkeypatch):
    _with_hd_film(plex)
    sent = _logos_sent(plex, monkeypatch)
    plex.webhook("hd")  # reads the drive's own logo
    _pick_logo(plex)
    with plex.db() as db:
        hd = dict(db.media.get_by_title_year_instance("Dune", 2021, "hd")[0])
        db.media.upsert({**hd, "alternate_titles": "[]"}, "movie", "radarr", "uhd")
        db.media.execute_query("UPDATE media_asset_matches SET match_status = 'failed'")
        sent.clear()
        AssetRenamerr(logger=StubLogger()).match_and_apply_assets(db)

    assert sent == [HD_PICK]


def _posters_in_kometa(plex):
    plex.cfg.poster_renamerr.apply_method = "kometa"


@pytest.mark.parametrize("change", [_posters_in_kometa, _no_poster])
def test_a_picked_logo_is_retried_until_plex_lists_the_new_copy(plex, monkeypatch, change):
    _with_hd_film(plex)
    sent = _logos_sent(plex, monkeypatch)
    _pick_logo(plex)
    change(plex)

    result = plex.webhook(**NEW_FILM)
    plex.libraries["Movies 4K"].append(_uhd_film())

    assert (result["message"], sent) == (OWED, [HD_PICK])
    retried = _retry(plex)
    assert (retried["success"], sent) == (True, [HD_PICK, UHD_PICK])


def test_a_picked_poster_whose_file_is_gone_is_not_replaced_and_is_named(plex, posters, monkeypatch):
    _with_hd_film(plex)
    pick = _pick_poster(plex)
    plex.webhook("hd")
    pick.unlink()
    plex.libraries["Movies 4K"].append(_uhd_film())
    warned = []
    monkeypatch.setattr(StubLogger, "warning", lambda _self, message, *_a, **_k: warned.append(message))

    plex.webhook(**NEW_FILM)

    assert posters == {1: b"pick"}
    assert "Dune: the file picked as its poster on hd is gone; pick another poster" in warned


@pytest.mark.parametrize("show_poster", [None, "Dune (2021) {tvdb-121361} - Season 1.jpg"])
def test_the_picker_lists_a_film_poster_however_it_was_filed(plex, show_poster):
    _with_hd_film(plex)
    if show_poster:
        (plex.drive / show_poster).write_bytes(b"season")
        (plex.drive / "Dune (2021) {tvdb-121361}.jpg").write_bytes(b"the show's own")
    plex.webhook("hd")

    with plex.db() as db:
        row = db.media.get_by_title_year_instance("Dune", 2021, "hd")[0]
        answer = get_match_candidates(row["id"], kind="media", limit=24, logger=StubLogger(), db=db)

    [listed] = json.loads(answer.body)["data"]["candidates"]
    assert (listed["title"], listed["season_number"], listed["would_match"]) == ("Dune", None, True)


def test_only_a_film_looks_among_the_shows_files():
    asked = []

    def fetch(asset_type):
        asked.append(asset_type)
        return []

    for kind in ("show", "collection", "movie"):
        with_film_files_of_shows({"tmdb_id": 1, "normalized_title": "dune"}, kind, fetch)

    assert asked == ["show", "collection", "movie", "show"]


def test_a_collection_with_the_picks_row_number_does_not_stand_in_for_it(plex):
    logo = _pick_poster(plex)
    with plex.db() as db:
        pick = dict(db.media.get_by_title_year_instance("Dune", 2021, "hd")[0])
        held = {**pick, "id": pick["id"] + 1, "user_confirmed": 0}
        collection = {"id": pick["id"], "asset_type": "collection", "title": "Dune Collection"}
        picked = {(MediaCache.media_identity(held), "logo"): (pick, str(logo))}
        carried = with_picks([held, collection], picked_items(db))
        art = art_for_plex([held, collection], picked, ["logo"], StubLogger())

    assert [row["id"] for row in carried[2:]] == [pick["id"]]
    assert [row["id"] for row, _types in art[2:]] == [pick["id"]]


@pytest.mark.parametrize("picked_elsewhere", [False, True])
def test_the_run_counts_each_film_that_is_not_out_yet(plex, picked_elsewhere):
    logger, logo = StubLogger(), _pick_poster(plex)
    with plex.db() as db:
        pick = dict(db.media.get_by_title_year_instance("Dune", 2021, "hd")[0])
    held = {**pick, "id": pick["id"] + 1}
    waiting = [{**pick, "id": pick["id"] + n, "title": "Dune 3", "has_content": 0} for n in (2, 3)]
    picked = {(MediaCache.media_identity(held), "logo"): (pick, str(logo))} if picked_elsewhere else {}

    work = art_for_plex([held, *waiting], picked, ["logo"], logger)

    assert len(work) == 1 + picked_elsewhere
    assert [m for m in logger.messages["debug"] if "skipping 2 item(s)" in m]


def test_a_film_pick_and_a_collection_pick_of_one_row_number_are_both_carried():
    film = {"asset_type": "movie", "title": "Dune", "year": 2021, "tmdb_id": 438631}
    collection = {"asset_type": "collection", "title": "Dune Collection", "library_type": "movie"}
    picks = [{**row, "id": 5, "user_confirmed": 1} for row in (film, collection)]
    rows = [{**row, "id": 6} for row in (film, collection)]

    carried = with_picks(rows, {plex_item(pick): pick for pick in picks})

    assert carried == [*rows, *picks]


@pytest.mark.parametrize("latest", ["hd", "uhd"])
def test_of_two_picks_for_one_film_the_later_one_counts(plex, monkeypatch, latest):
    """Plex shows that one on every copy."""
    _with_hd_film(plex)
    _logos_to_plex(plex, monkeypatch)
    plex.libraries["Movies 4K"].append(_uhd_film())
    plex.webhook(**NEW_FILM)
    for instance in ("hd", "uhd"):
        _pick_poster(plex, instance)
        _pick_logo(plex, instance)
    with plex.db() as db:
        for table in ("media_cache", "media_asset_matches"):
            db.media.execute_query(f"UPDATE {table} SET matched_at = '2026-01-01'")
        row = db.media.get_by_title_year_instance("Dune", 2021, latest)[0]
        db.media.execute_query("UPDATE media_cache SET matched_at = '2026-01-02' WHERE id=?", (row["id"],))
        db.media.execute_query("UPDATE media_asset_matches SET matched_at = '2026-01-02' WHERE target_id=?", (row["id"],))
        [poster] = picked_items(db).values()
        [(logo, _file)] = picked_art(db, db.media_asset_matches.get_all()).values()

    assert (poster["instance_name"], logo["instance_name"]) == (latest, latest)


def test_a_picked_logo_whose_file_is_gone_stays_in_plex_and_is_named(plex, monkeypatch):
    _with_hd_film(plex)
    sent = _logos_sent(plex, monkeypatch)
    _pick_logo(plex).unlink()
    plex.libraries["Movies 4K"].append(_uhd_film())
    warned = []
    monkeypatch.setattr(StubLogger, "warning", lambda _self, message, *_a, **_k: warned.append(message))

    plex.webhook(**NEW_FILM)

    assert sent == [HD_PICK]
    assert "Dune: the file picked as its logo on hd is gone; pick another one" in warned
