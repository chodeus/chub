"""A webhook's wait for Plex goes by the import's ids: Plex can have it under another title or year than the *arr."""

from types import SimpleNamespace

import pytest

from tests.test_webhook_second_copy import (
    DONE,
    HD,
    HD_SIZE,
    NEW_FILM,
    OWED,
    SEASON_1,
    _cache_lacks_the_film,
    _episode,
    _media,
    _Movie,
    _show,
    _uhd_film,
    _with_hd_film,
    _with_hd_show,
    _xml,
)
from tests.test_webhook_second_copy import plex as plex  # noqa: PLC0414


def _in_plex(plex, title, year, *ids):
    """The new HD film as Plex lists it; CHUB's copy of the Plex library is older."""
    inner = _media(f"/data/hd/movies/Dune (2021)/{HD}", HD_SIZE) + "".join(f'<Guid id="{i}"/>' for i in ids)
    dated = {"year": year} if year else {}
    film = _Movie(None, _xml("Video", 1, title, "plex://movie/1", inner, type="movie", **dated))
    _with_hd_film(plex)
    _cache_lacks_the_film(plex)
    plex.libraries["Movies"] = [film]
    return film


@pytest.mark.parametrize(
    "title, year, ids",
    [
        ("Dune: Part One", 2021, ["tmdb://438631"]),
        ("Dune", 2022, ["tmdb://438631"]),
        ("Dune: Part One", 2024, ["tmdb://438631"]),
        ("Dune", 2022, []),
        ("Dune", None, []),
        ("Der Wüstenplanet", 2022, ["tmdb://438631"]),
    ],
    ids=["another-title", "another-year", "both", "another-year-and-no-id", "no-year-and-no-id", "in-another-language"],
)
def test_a_new_film_plex_lists_already_is_not_waited_for(plex, title, year, ids):
    film = _in_plex(plex, title, year, *ids)

    result = plex.webhook("hd")

    assert (result["message"], film.uploads, plex.slept) == (DONE, 1, [])


def test_a_film_plex_matched_wrongly_is_not_waited_for(plex):
    _in_plex(plex, "Dune", 2021, "tmdb://999")

    plex.webhook("hd")

    assert plex.slept == []


@pytest.mark.parametrize(
    "title, year, ids",
    [
        ("Dune", 2022, ["tmdb://999"]),
        ("Dune", None, ["tmdb://999"]),
        ("Dune: Part Two", 2021, ["tmdb://693134"]),
        ("Dune", 2023, []),
    ],
    ids=["same-title-a-year-later", "same-title-and-no-year", "sequel", "no-id-and-two-years-off"],
)
def test_another_film_of_that_title_does_not_end_the_wait(plex, title, year, ids):
    _in_plex(plex, title, year, *ids)

    plex.webhook("hd")

    assert len(plex.slept) == 3


@pytest.mark.parametrize(
    "library, title, year, guids",
    [
        ("Music", "Dune", None, []),
        ("TV", "Dune", 2022, ["tvdb://999"]),
        ("TV", "Dune: Prophecy", 2024, ["tmdb://438631"]),
    ],
    ids=["band", "show-a-year-later", "show-with-the-films-tmdb-number"],
)
def test_a_band_or_show_like_the_film_does_not_end_the_wait(plex, library, title, year, guids):
    film = _in_plex(plex, "Dune", 2021, "tmdb://438631")
    plex.libraries["Movies"] = []
    ids = [SimpleNamespace(id=guid) for guid in guids]
    other = SimpleNamespace(title=title, year=year, ratingKey=5, guid="plex://other/1", guids=ids)
    plex.libraries[library] = [other]
    plex.scans.append(lambda: plex.libraries["Movies"].append(film))

    result = plex.webhook("hd")

    assert (result["message"], film.uploads, len(plex.slept)) == (DONE, 1, 1)


def test_a_film_like_the_show_does_not_end_the_wait_for_the_show(plex):
    _with_hd_show(plex)
    _cache_lacks_the_film(plex)
    plex.libraries["TV"] = []
    _in_plex(plex, "Dune", 2021)

    plex.webhook("tv-hd")

    assert len(plex.slept) == 3


TITLES = pytest.mark.parametrize("title", ["Dune: Part One", "Der Wüstenplanet"])


@TITLES
def test_a_second_copy_under_another_title_is_not_waited_for(plex, title):
    _in_plex(plex, title, 2021, "tmdb://438631")
    uhd = _uhd_film(title)
    plex.libraries["Movies 4K"].append(uhd)

    result = plex.webhook(**NEW_FILM)

    assert (result["message"], uhd.uploads, plex.slept) == (DONE, 1, [])


@pytest.mark.parametrize("title, year", [("Dune: The Series", 2024), ("Der Wüstenplanet", 2021)])
def test_a_season_of_a_show_under_another_title_is_not_waited_for(plex, title, year):
    _with_hd_show(plex)
    _cache_lacks_the_film(plex)
    show = _show(1, "/data/hd/tv/Dune (2021)", s1=["hd1.mkv"])
    show.title, show.year = title, year
    plex.libraries["TV"] = [show]

    result = plex.webhook("tv-hd", **SEASON_1, episodeFile=_episode("hd1.mkv"))

    assert (result["message"], show._listed[0].uploads, plex.slept) == (DONE, 1, [])


def test_an_episode_file_of_that_name_in_another_show_does_not_end_the_wait(plex):
    hd, other = _with_hd_show(plex), _show(5, "/data/hd/tv/Dune Prophecy", s1=["S01E01.mkv"])
    other.title, other.guid, other.guids = "Dune: Prophecy", "plex://show/prophecy", []
    plex.libraries["TV"] = [hd, other]

    result = plex.webhook("tv-uhd", **SEASON_1, episodeFile=_episode("S01E01.mkv"))

    assert (result["message"], len(plex.slept)) == (OWED, 3)
