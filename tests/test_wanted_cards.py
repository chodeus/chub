"""Which episode card each show gets, and what CHUB remembers of a placed one."""

import pytest

from backend.modules.episode_cards import wanted_cards
from backend.modules.poster_renamerr import build_asset_record
from backend.util.constants import card_episodes
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from tests.conftest import StubLogger

IDS = "{tmdb-219971} {tvdb-430769} {imdb-tt26656917}"
AGENCY = {
    "title": "The Agency",
    "normalized_title": "theagency",
    "year": 2024,
    "tmdb_id": 219971,
    "tvdb_id": 430769,
    "imdb_id": "tt26656917",
    "folder": "/tv/The Agency (2024) {tvdb-430769}",
}


def _traitors(year, tvdb_id):
    return {
        "title": "The Traitors",
        "normalized_title": "thetraitors",
        "year": year,
        "tvdb_id": tvdb_id,
        "folder": f"/tv/The Traitors ({year})",
    }


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


@pytest.fixture
def cards_of(db):
    """cards_of(shows, files): {(title, year, instance): {(season, episode): file}}"""

    def run(shows, files, logger=None):
        for instance, show in shows:
            show = {"alternate_titles": "[]", **show}
            db.media.upsert(show, "show", "sonarr", instance)
            db.media.upsert({**show, "season_number": 1}, "show", "sonarr", instance)
            film = {key: show[key] for key in ("title", "normalized_title", "year")}
            db.media.upsert({**film, "tmdb_id": 5}, "movie", "radarr", "radarr1")
        rows = {row["id"]: row for row in db.media.get_all()}
        records = [
            build_asset_record(
                path.rpartition("/")[2], path.rpartition("/")[0], priority=drive
            )
            for drive, path in files
        ]
        wanted = wanted_cards(records, rows.values(), logger or StubLogger())
        return {
            (rows[i]["title"], int(rows[i]["year"]), rows[i]["instance_name"]): cards
            for i, cards in wanted.items()
        }

    return run


@pytest.mark.parametrize(
    "name, numbers",
    [
        (f"The Agency (2024) {IDS} - S02E10", (2, (10,))),
        ("The Agency_s1e2", (1, (2,))),
        ("S00E05", (0, (5,))),
        ("One Piece (1999) - S01E100", (1, (100,))),
        ("The Agency - S01E01E02", (1, (1, 2))),
        ("The Agency - S01E01-E03", (1, (1, 2, 3))),
        ("The Agency - S01E01 - E02", (1, (1, 2))),
        ("The Agency - S01E02E01", (1, (1, 2))),
        ("The Agency - S01E01-S01E02", (1, (1, 2))),
        ("The Agency - S01E01.S01E02", (1, (1, 2))),
        ("The Agency_S01E01_E02", (1, (1, 2))),
        ("The Agency - S01E22-S02E01", (1, (22,))),
        ("The Agency - S01E05 - 1961", (1, (5,))),
        ("The Agency - S01E01-Extra", (1, (1,))),
        ("The Agency - S01E05 - Logo", (1, (5,))),
        ("The Agency_S01E05_Logo", None),
        ("The Agency - S01E01E", None),
        ("The Agency - Season 1", None),
    ],
)
def test_a_card_name_gives_its_season_and_episodes(name, numbers):
    assert card_episodes(name) == numbers


def test_a_double_episode_card_is_for_both_episodes(cards_of):
    card = f"/drive/cards/The Agency (2024) {IDS} - S01E01E02.jpg"
    cards = cards_of([("sonarr1", AGENCY)], [(0, card)])
    assert cards == {("The Agency", 2024, "sonarr1"): {(1, 1): card, (1, 2): card}}


def test_the_last_drive_wins_per_episode(cards_of):
    low = [f"/low/The Agency (2024) {IDS} - S01E0{n}.jpg" for n in (1, 2)]
    top = f"/top/The Agency (2024) {IDS} - S01E01.jpg"
    # The top drive's file comes first, so the order of the list decides nothing.
    cards = cards_of([("sonarr1", AGENCY)], [(1, top), (0, low[0]), (0, low[1])])
    assert cards == {("The Agency", 2024, "sonarr1"): {(1, 1): top, (1, 2): low[1]}}


@pytest.mark.parametrize(
    "card",
    [
        "/drive/cards/The Agency (2024) - S01E01.jpg",
        "/drive/cards/The Agency - S01E01 - The Bends.jpg",
        "/drive/cards/A New Name (2024) {tvdb-430769} - S01E01.jpg",
        "/drive/cards/Central Intelligence (2024) - S01E01.jpg",
        "/drive/cards/Agency London (2024) - S01E01.jpg",
        "/drive/The Agency (2024)/S01E01.jpg",
        "/drive/The Agency (2024)/S01E01 - The Bends.jpg",
        "/drive/The Agency (2024)/S01E01 - Berlin (1961).jpg",
        "/drive/cards/The Agency (2024) - S01E01 - Berlin (1961).jpg",
    ],
    ids=[
        "title-year",
        "title-only",
        "id",
        "alternate",
        "sonarr-folder",
        "folder",
        "folder-and-title",
        "folder-and-year-in-title",
        "year-in-title",
    ],
)
def test_each_naming_scheme_finds_the_show(cards_of, card):
    show = {
        **AGENCY,
        "normalized_alternate_titles": '["centralintelligence"]',
        "folder": "/tv/Agency London (2024)",
    }
    cards = cards_of([("sonarr1", show)], [(0, card)])
    assert cards == {("The Agency", 2024, "sonarr1"): {(1, 1): card}}


@pytest.mark.parametrize(
    "card",
    [
        "/drive/cards/The Agency (2024) {tvdb-1} - S01E01.jpg",
        "/drive/cards/The Agency (1999) - S01E01.jpg",
        "/drive/cards/Another Show (2024) - S01E01.jpg",
        "/drive/cards/The Agency (2024) - Season 1.jpg",
        "/drive/cards/S01E01.jpg",
        "/drive/The Agency (2024)/S01E01_background.jpg",
        "/drive/cards/The Agency (2024) - S01E01_logo.png",
    ],
    ids=[
        "other-id",
        "other-year",
        "other-title",
        "no-episode",
        "no-show",
        "art",
        "logo",
    ],
)
def test_a_card_of_something_else_is_left_out(cards_of, card):
    cards = cards_of([("sonarr1", AGENCY)], [(0, card)])
    assert cards == {}


def test_every_sonarr_with_the_show_gets_its_card(cards_of):
    card = "/drive/cards/The Agency (2024) - S01E01.jpg"
    shows = [("sonarr1", AGENCY), ("sonarr4k", AGENCY)]
    cards = cards_of(shows, [(0, card)])
    assert cards == {
        ("The Agency", 2024, "sonarr1"): {(1, 1): card},
        ("The Agency", 2024, "sonarr4k"): {(1, 1): card},
    }


def test_a_sonarr_without_the_cards_id_gets_it_too(cards_of):
    bare = {**AGENCY, "tmdb_id": None, "imdb_id": None}
    card = "/drive/cards/The Agency (2024) {imdb-tt26656917} - S01E01.jpg"
    shows = [("sonarr1", AGENCY), ("sonarr4k", bare)]
    cards = cards_of(shows, [(0, card)])
    assert cards == {
        ("The Agency", 2024, "sonarr1"): {(1, 1): card},
        ("The Agency", 2024, "sonarr4k"): {(1, 1): card},
    }


def test_a_sonarr_with_another_year_for_the_show_gets_it_too(cards_of):
    card = "/drive/cards/The Traitors (2023) - S01E01.jpg"
    shows = [
        ("sonarr1", _traitors(2022, 1)),
        ("sonarr1", _traitors(2024, 2)),
        ("sonarr4k", _traitors(2023, 2)),
    ]
    cards = cards_of(shows, [(0, card)])
    assert cards == {
        ("The Traitors", 2024, "sonarr1"): {(1, 1): card},
        ("The Traitors", 2023, "sonarr4k"): {(1, 1): card},
    }


def test_a_region_in_the_title_tells_two_shows_apart(cards_of):
    uk = {**_traitors(2022, 1), "title": "The Traitors"}
    us = {**_traitors(2024, 2), "title": "The Traitors (US)"}
    card = "/drive/cards/The Traitors (US) - S01E01.jpg"
    cards = cards_of([("sonarr1", uk), ("sonarr1", us)], [(0, card)])
    assert cards == {("The Traitors (US)", 2024, "sonarr1"): {(1, 1): card}}


@pytest.mark.parametrize(
    "title, name",
    [("The Office (US)", "The Office US"), ("The Office US", "The Office (US)")],
)
def test_brackets_around_a_region_make_no_difference(cards_of, title, name):
    show = {"title": title, "normalized_title": normalize_titles(title), "year": 2005}
    card = f"/drive/cards/{name} (2005) - S01E01.jpg"
    cards = cards_of([("sonarr1", {**show, "tvdb_id": 73244})], [(0, card)])
    assert cards == {(title, 2005, "sonarr1"): {(1, 1): card}}


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize(
    "winner, other",
    [
        ("The Agency (2024) {tvdb-430769} - S01E01", "The Agency (2024) - S01E01"),
        ("The Agency (2024) - S01E01", "The Agency (2024) - S01E01E02"),
    ],
    ids=["id-over-title", "one-episode-over-two"],
)
def test_the_closer_card_of_a_drive_wins(cards_of, winner, other, order):
    files = [(0, f"/drive/{name}.jpg") for name in (winner, other)[::order]]
    cards = cards_of([("sonarr1", AGENCY)], files)[("The Agency", 2024, "sonarr1")]
    assert cards[(1, 1)] == f"/drive/{winner}.jpg"


def test_a_neighbouring_year_of_the_same_title_does_not_share_a_card(cards_of):
    uk, us = _traitors(2022, 1), _traitors(2023, 2)
    card = "/drive/cards/The Traitors (2023) - S01E01.jpg"
    cards = cards_of([("sonarr1", uk), ("sonarr1", us)], [(0, card)])
    assert cards == {("The Traitors", 2023, "sonarr1"): {(1, 1): card}}


def test_an_id_tells_two_shows_of_one_title_apart(cards_of):
    known = {**_traitors(2022, 1), "imdb_id": "tt100"}
    card = "/drive/cards/The Traitors {imdb-tt100} - S01E01.jpg"
    shows = [("sonarr1", known), ("sonarr1", _traitors(2023, 2))]
    cards = cards_of(shows, [(0, card)])
    assert cards == {("The Traitors", 2022, "sonarr1"): {(1, 1): card}}


def test_a_card_that_fits_two_shows_goes_to_neither_and_says_so(cards_of):
    logger = StubLogger()
    files = [(0, f"/drive/cards/The Traitors - S01E0{n}.jpg") for n in (1, 2)]
    both = (_traitors(2022, 1), _traitors(2023, 2))
    shows = [(sonarr, show) for sonarr in ("sonarr1", "sonarr4k") for show in both]
    cards = cards_of(shows, files, logger)
    assert cards == {}
    assert logger.messages["info"] == [
        "Episode cards named 'The Traitors' fit 2 shows (The Traitors (2022),"
        " The Traitors (2023)) and are not used:"
        " a TVDB id in their names tells which show they are for"
    ]


def _card(episode, placed):
    return {
        "identity_key": "sonarr1|show|tvdb:1",
        "season_number": 1,
        "episode_number": episode,
        "source_file": "/drive/card.jpg",
        "source_mtime": 1.5,
        "placed_path": placed,
    }


def test_a_placed_card_is_recorded_replaced_and_forgotten(db):
    db.episode_cards.record([_card(1, "/assets/old.jpg"), _card(2, "/assets/two.jpg")])
    db.episode_cards.record([_card(1, "/assets/new.jpg")])
    rows = db.episode_cards.rows()
    assert [(r["episode_number"], r["placed_path"]) for r in rows] == [
        (1, "/assets/new.jpg"),
        (2, "/assets/two.jpg"),
    ]
    assert db.records_placed_path("/assets/new.jpg") is True
    assert db.records_placed_path("/assets/old.jpg") is False

    db.episode_cards.forget([rows[0]["id"]])

    assert db.records_placed_path("/assets/new.jpg") is False
    assert [r["episode_number"] for r in db.episode_cards.rows()] == [2]
