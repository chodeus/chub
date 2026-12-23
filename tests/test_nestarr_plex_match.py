"""Nestarr's Match and Refresh routes, through the real PlexClient and plex_match, with a real database in tmp_path. Fakes: plexapi's PlexServer, the config read and save, the module logger, the clock."""

import functools
import json
from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from backend.api.instances import UpdateLibrariesRequest, update_instance_libraries
from backend.api.nestarr_plex import (
    PlexItemRequest,
    PlexMatchRequest,
    plex_match_apply,
    plex_match_candidates,
    plex_refresh,
)
from backend.modules.nestarr import load_scan_results, save_scan_results
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.database import ChubDB

MOTU_PATH = (
    "/data/media/films/Masters of the Universe (2026) {tmdb-454639}/"
    "Masters of the Universe (2026) {tmdb-454639}.mkv"
)
MOTU_GUID = "plex://movie/5d776d1bad5437001f7cd684"
ROUTES = (plex_match_candidates, plex_match_apply, plex_refresh)


def _result(guid, name, year=None, score=None):
    """One search result as plexapi's SearchResult: year is text, score an int or None."""
    return SimpleNamespace(guid=guid, name=name, year=year, score=score)


MOTU_RESULT = _result(MOTU_GUID, "Masters of the Universe", "2026")


def _item(key, kind, title, path, guid=None, library="Films", year=None, **more):
    """A Plex item. results: search title -> matches() answer (None = Plex's own search); lands: (guid after a write or None = gone, seconds); write_error: what a write raises; reread_error: what each read after a write raises."""
    spec = {"results": {}, "lands": None, "write_error": None, "reread_error": None, **more}
    return SimpleNamespace(
        ratingKey=key,
        type=kind,
        title=title,
        year=year,
        locations=[path],
        guid=guid or f"local://{key}",
        librarySectionTitle=library,
        **spec,
    )


def _motu(**more):
    more.setdefault("results", {"tmdb-454639": [MOTU_RESULT]})
    return _item(301, "movie", "Masters of the Universe", MOTU_PATH, year=2026, **more)


def _artist(guid, **more):
    return _item(9, "artist", "VA", "/data/music/VA", guid, "Music", **more)


class _Read:
    """One read of an item, as plexapi hands it over: its guid stays what it was at the read."""

    def __init__(self, state, spec):
        self._state, self._spec = state, spec
        for name in (
            "ratingKey type title year locations guid librarySectionTitle".split()
        ):
            setattr(self, name, getattr(spec, name))

    def matches(self, title=None, year=None):
        self._state.calls.append(("search", title, year))
        found = self._spec.results.get(title, [])
        if isinstance(found, Exception):
            raise found
        return list(found)

    def _write(self, call):
        self._state.calls.append(call)
        if self._spec.write_error:
            raise self._spec.write_error
        self._state.unreadable = self._spec.reread_error
        if self._spec.lands:
            outcome, seconds = self._spec.lands
            self._state.due[self.ratingKey] = (self._state.clock.now + seconds, outcome)

    def fixMatch(self, searchResult=None):
        self._write(("match", searchResult.guid, searchResult.name))

    def refresh(self):
        self._write(("refresh",))


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def plex(monkeypatch, stub_logger, tmp_path):
    """Plex server plex_main with Films and Music opted in, and a saved scan list of one card."""
    state = SimpleNamespace(
        items={},
        due={},
        calls=[],
        down=False,
        unreadable=None,
        clock=_Clock(),
        cfg=ChubConfig(),
    )
    state.cfg.instances.plex["plex_main"] = InstanceDetail(
        url="http://127.0.0.1:32400", api="x", enabled_libraries=["Films", "Music"]
    )

    class Server:
        version = "1.0"

        def __init__(self, url, token):
            if state.down:
                raise ConnectionError("Plex is down")

        def fetchItem(self, key):
            if state.unreadable:
                raise state.unreadable
            when, outcome = state.due.get(key, (None, None))
            if when is not None and state.clock.now >= when:
                del state.due[key]
                if outcome is None:
                    del state.items[key]
                else:
                    state.items[key].guid = outcome
            if key not in state.items:
                raise NotFound(f"no item {key}")
            return _Read(state, state.items[key])

    monkeypatch.setattr("backend.util.plex.PlexServer", Server)
    monkeypatch.setattr("backend.util.plex_match.time", state.clock)
    monkeypatch.setattr("backend.api.nestarr_plex.load_config", lambda: state.cfg)
    monkeypatch.setattr(
        "backend.api.nestarr_plex.get_module_logger", lambda *a: stub_logger
    )
    with ChubDB(stub_logger, db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        save_scan_results(db, [{"id": "a saved card"}], ["plex_main"])
        state.db = db
        yield state


def _add(plex, *specs):
    plex.items = {spec.ratingKey: spec for spec in specs}


def _call(plex, route, plex_id="301", instance="plex_main", guid=MOTU_GUID):
    """(status, error code or None, message, data) of the route's answer."""
    if route is plex_match_apply:
        body = PlexMatchRequest(instance=instance, plex_id=plex_id, guid=guid)
    else:
        body = PlexItemRequest(instance=instance, plex_id=plex_id)
    args = (SimpleNamespace(), body)
    response = route(*args, plex.db)
    payload = json.loads(response.body)
    return (
        response.status_code,
        payload.get("error_code"),
        payload["message"],
        payload.get("data"),
    )


def _writes(plex):
    return [call for call in plex.calls if call[0] != "search"]


def _saved_cards(plex):
    saved = load_scan_results(plex.db)
    return saved and saved["issues"]


KEPT = [{"id": "a saved card"}]


def test_candidates_come_from_the_tmdb_id_in_the_film_folder_name(plex):
    _add(plex, _motu())

    answer = _call(plex, plex_match_candidates)

    assert answer == (
        200,
        None,
        "Plex match candidates loaded",
        {
            "title": "Masters of the Universe",
            "year": 2026,
            "query": "tmdb-454639",
            "candidates": [
                {
                    "guid": MOTU_GUID,
                    "name": "Masters of the Universe",
                    "year": "2026",
                    "score": None,
                }
            ],
        },
    )
    assert plex.calls == [("search", "tmdb-454639", "")]


def test_a_show_tries_its_tvdb_id_first_then_the_next_id_plex_knows(plex):
    hit = _result("plex://show/5d9c", "Bluey", "2018", 97)
    show = _item(
        77,
        "show",
        "Bluey",
        "/data/tv/Bluey (2018) {imdb-tt7678620} {tvdb-353546}",
        library="Films",
        results={"imdb-tt7678620": [hit]},
    )
    _add(plex, show)

    status, _, _, data = _call(plex, plex_match_candidates, plex_id="77")

    assert (status, data["query"]) == (200, "imdb-tt7678620")
    assert data["candidates"] == [
        {"guid": "plex://show/5d9c", "name": "Bluey", "year": "2018", "score": 97}
    ]
    assert plex.calls == [("search", "tvdb-353546", ""), ("search", "imdb-tt7678620", "")]


def test_a_film_inside_another_films_folder_is_searched_by_its_own_id(plex):
    path = "/data/films/Dune (2021) {tmdb-438631}/Dune Part Two (2024) {tmdb-693134}/a.mkv"
    part_two = _result("plex://movie/693", "Dune: Part Two", "2024")
    _add(
        plex,
        _item(
            5,
            "movie",
            "Dune",
            path,
            results={
                "tmdb-693134": [part_two],
                "tmdb-438631": [_result("plex://movie/438", "Dune", "2021")],
            },
        ),
    )

    status, _, _, data = _call(plex, plex_match_candidates, plex_id="5")

    assert (status, data["query"]) == (200, "tmdb-693134")
    assert [c["name"] for c in data["candidates"]] == ["Dune: Part Two"]


SEVEN = [_result(f"plex://movie/{n}", f"Candidate {n}", "2026", 90 - n) for n in range(7)]


@pytest.mark.parametrize(
    "path, searches",
    [
        ("/data/films/Home Video/clip.mkv", [("search", None, None)]),
        (
            "/data/films/Home Video {tmdb-1}/clip.mkv",
            [("search", "tmdb-1", ""), ("search", None, None)],
        ),
    ],
    ids=["no id in the path", "an id Plex finds nothing for"],
)
def test_without_a_usable_id_plex_offers_its_own_top_five(plex, path, searches):
    _add(plex, _item(301, "movie", "Home Video", path, results={None: SEVEN}))

    status, _, _, data = _call(plex, plex_match_candidates)

    assert (status, data["query"]) == (200, None)
    assert [c["name"] for c in data["candidates"]] == [
        f"Candidate {n}" for n in range(5)
    ]
    assert plex.calls == searches


def test_match_applies_the_chosen_result_and_waits_until_plex_shows_it_matched(plex):
    _add(plex, _motu(lands=(MOTU_GUID, 3)))

    answer = _call(plex, plex_match_apply)

    assert answer == (
        200,
        None,
        "Matched 'Masters of the Universe' in Plex",
        {"plex_id": "301", "guid": MOTU_GUID},
    )
    assert _writes(plex) == [("match", MOTU_GUID, "Masters of the Universe")]
    assert plex.clock.now == 3
    assert _saved_cards(plex) is None


def test_match_refuses_a_guid_the_fresh_search_does_not_offer(plex):
    _add(plex, _motu(lands=(MOTU_GUID, 1)))

    answer = _call(plex, plex_match_apply, guid="plex://movie/some-other-film")

    assert answer == (
        409,
        "PLEX_CANDIDATE_GONE",
        "Plex no longer offers that match: close this dialog and open Match again",
        None,
    )
    assert _writes(plex) == []
    assert _saved_cards(plex) == KEPT


def test_match_refuses_a_result_below_the_five_the_dialog_offers(plex):
    _add(
        plex,
        _item(301, "movie", "Home Video", "/data/films/Home Video/clip.mkv", results={None: SEVEN}),
    )

    answer = _call(plex, plex_match_apply, guid="plex://movie/5")

    assert answer[:2] == (409, "PLEX_CANDIDATE_GONE")
    assert _writes(plex) == []


def test_match_that_plex_never_shows_says_so_and_drops_the_saved_list(plex):
    _add(plex, _motu())

    answer = _call(plex, plex_match_apply)

    assert answer == (
        502,
        "PLEX_MATCH_NOT_CONFIRMED",
        "Plex took the match for 'Masters of the Universe' but still lists it as "
        "unmatched after 15 s. Scan again to check.",
        None,
    )
    assert plex.clock.now == 15
    assert _saved_cards(plex) is None


def test_match_counts_an_item_plex_merged_away_as_matched(plex):
    _add(plex, _motu(lands=(None, 2)))

    answer = _call(plex, plex_match_apply)

    assert answer == (
        200,
        None,
        "Matched 'Masters of the Universe' in Plex",
        {"plex_id": "301", "guid": None},
    )


@pytest.mark.parametrize(
    "route, more, message",
    [
        (
            plex_match_candidates,
            {"results": {"tmdb-454639": ConnectionError("http://plex?X-Plex-Token=s3cret")}},
            "Plex match search failed: could not connect — see the server log",
        ),
        (
            plex_match_apply,
            {"write_error": ConnectionError("http://plex?X-Plex-Token=s3cret")},
            "Plex match failed: could not connect — see the server log",
        ),
        (
            plex_refresh,
            {"write_error": TimeoutError("http://plex?X-Plex-Token=s3cret"), "guid": "mbid://aa"},
            "Plex refresh failed: timed out — see the server log",
        ),
    ],
    ids=["search", "match", "refresh"],
)
def test_a_plex_error_reaches_the_browser_as_a_fixed_phrase(
    plex, stub_logger, route, more, message
):
    _add(plex, _motu(**more))

    answer = _call(plex, route)

    assert answer == (502, "PLEX_REQUEST_FAILED", message, None)
    assert "s3cret" in stub_logger.messages["error"][-1]
    assert _saved_cards(plex) == KEPT


def test_refresh_waits_until_plex_holds_the_artist_under_a_plex_id(plex):
    _add(plex, _artist("mbid://89ad4ac3", lands=("plex://artist/5d07", 4)))

    answer = _call(plex, plex_refresh, plex_id="9")

    assert answer == (
        200,
        None,
        "Plex now holds 'VA' under a Plex id",
        {"plex_id": "9", "resolved": True},
    )
    assert _writes(plex) == [("refresh",)]
    assert plex.clock.now == 4
    assert _saved_cards(plex) is None


def test_refresh_that_leaves_the_musicbrainz_id_says_so_and_keeps_the_saved_list(plex):
    _add(plex, _artist("mbid://89ad4ac3"))

    answer = _call(plex, plex_refresh, plex_id="9")

    assert answer == (
        200,
        None,
        "Plex still holds 'VA' under its MusicBrainz id only, 15 s after the refresh. "
        "Scan again later to check.",
        {"plex_id": "9", "resolved": False},
    )
    assert _writes(plex) == [("refresh",)]
    assert plex.clock.now == 15
    assert _saved_cards(plex) == KEPT


def test_refresh_of_an_item_plex_drops_meanwhile_says_it_is_gone(plex):
    _add(plex, _artist("mbid://89ad4ac3", lands=(None, 1)))

    answer = _call(plex, plex_refresh, plex_id="9")

    assert answer == (404, "PLEX_ITEM_GONE", "Plex no longer has this item", None)
    assert _saved_cards(plex) is None


@pytest.mark.parametrize(
    "route, spec, message, write, saved",
    [
        (
            plex_match_apply,
            _motu(reread_error=ConnectionError("http://plex?X-Plex-Token=s3cret")),
            "Plex took the match for 'Masters of the Universe'. Reading the result back "
            "failed: could not connect — see the server log. Scan again to check.",
            ("match", MOTU_GUID, "Masters of the Universe"),
            None,
        ),
        (
            plex_refresh,
            _item(
                301,
                "artist",
                "VA",
                "/data/music/VA",
                "mbid://89ad4ac3",
                reread_error=TimeoutError("http://plex?X-Plex-Token=s3cret"),
            ),
            "Plex took the refresh for 'VA'. Reading the result back failed: timed out "
            "— see the server log. Scan again to check.",
            ("refresh",),
            KEPT,
        ),
    ],
    ids=["match", "refresh"],
)
def test_a_write_plex_took_is_not_called_failed_when_the_read_back_fails(
    plex, stub_logger, route, spec, message, write, saved
):
    _add(plex, spec)

    answer = _call(plex, route)

    assert answer == (502, "PLEX_REREAD_FAILED", message, None)
    assert _writes(plex) == [write]
    assert "s3cret" in stub_logger.messages["error"][-1]
    assert _saved_cards(plex) == saved


@pytest.mark.parametrize(
    "guid, answer",
    [
        (
            "local://9",
            (
                400,
                "NOT_REFRESHABLE",
                "Refresh only helps an item Plex holds under a MusicBrainz id",
                None,
            ),
        ),
        (
            "plex://artist/5d07",
            (409, "PLEX_ALREADY_MATCHED", "Plex has already matched this item", None),
        ),
    ],
    ids=["unmatched", "matched"],
)
def test_refresh_leaves_alone_what_is_not_held_under_a_musicbrainz_id(
    plex, guid, answer
):
    _add(plex, _artist(guid))

    got = _call(plex, plex_refresh, plex_id="9")

    assert got == answer
    assert plex.calls == []
    # a matched artist's card is stale: the saved list goes with it
    assert _saved_cards(plex) == (None if answer[1] == "PLEX_ALREADY_MATCHED" else KEPT)


@pytest.mark.parametrize("route", [plex_match_candidates, plex_match_apply])
@pytest.mark.parametrize(
    "spec, answer",
    [
        (
            _artist("local://9"),
            (400, "NOT_MATCHABLE", "Only a film or a show can be matched from here", None),
        ),
        (
            _item(9, "movie", "Dune", "/data/films/Dune/a.mkv", "plex://movie/438"),
            (409, "PLEX_ALREADY_MATCHED", "Plex has already matched this item", None),
        ),
    ],
    ids=["an artist", "a matched film"],
)
def test_match_leaves_alone_what_is_not_an_unmatched_film_or_show(
    plex, route, spec, answer
):
    _add(plex, spec)

    got = _call(plex, route, plex_id="9")

    assert got == answer
    assert plex.calls == []
    # a matched film's card is stale: the saved list goes with it
    assert _saved_cards(plex) == (None if answer[1] == "PLEX_ALREADY_MATCHED" else KEPT)


def _unknown_instance(plex):
    return {"instance": "plex_other"}


def _instance_off(plex):
    plex.cfg.instances.plex["plex_main"].enabled = False


def _no_token(plex):
    plex.cfg.instances.plex["plex_main"].api = ""


def _no_url(plex):
    plex.cfg.instances.plex["plex_main"].url = ""


def _server_down(plex):
    plex.down = True


def _item_gone(plex):
    plex.items = {}


def _bad_key(plex):
    return {"plex_id": "301; DROP"}


def _library_off(plex):
    plex.cfg.instances.plex["plex_main"].enabled_libraries = ["Music"]


def _every_library_off(plex):
    plex.cfg.instances.plex["plex_main"].enabled_libraries = []


OFF = "Plex instance 'plex_main' is off or not set up"
LIBRARY_OFF = "Library 'Films' on Plex 'plex_main' is turned off in Settings → Instances"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "arrange, answer",
    [
        (
            _unknown_instance,
            (404, "INSTANCE_NOT_FOUND", "Plex instance 'plex_other' not found", None),
        ),
        (_instance_off, (400, "INSTANCE_DISABLED", OFF, None)),
        (_no_token, (400, "INSTANCE_DISABLED", OFF, None)),
        (_no_url, (400, "INSTANCE_DISABLED", OFF, None)),
        (
            _server_down,
            (502, "CONNECTION_FAILED", "Cannot connect to Plex 'plex_main'", None),
        ),
        (_item_gone, (404, "PLEX_ITEM_GONE", "Plex no longer has this item", None)),
        (_bad_key, (404, "PLEX_ITEM_GONE", "Plex no longer has this item", None)),
        (_library_off, (403, "LIBRARY_NOT_OPTED_IN", LIBRARY_OFF, None)),
        (_every_library_off, (403, "LIBRARY_NOT_OPTED_IN", LIBRARY_OFF, None)),
    ],
)
def test_every_route_refuses_without_a_search_or_a_write(plex, route, arrange, answer):
    _add(plex, _motu(lands=(MOTU_GUID, 1)))
    overrides = arrange(plex) or {}

    got = _call(plex, route, **overrides)

    assert got == answer
    assert plex.calls == []
    # an item Plex no longer has leaves a stale card: the saved list goes with it
    assert _saved_cards(plex) == (None if answer[1] == "PLEX_ITEM_GONE" else KEPT)


@pytest.mark.parametrize(
    "enabled", [None, ["films "]], ids=["never set", "another letter case"]
)
def test_a_library_counts_as_opted_in_as_a_sync_counts_it(plex, enabled):
    plex.cfg.instances.plex["plex_main"].enabled_libraries = enabled
    _add(plex, _motu(lands=(MOTU_GUID, 1)))

    status, code, _, _ = _call(plex, plex_match_apply)

    assert (status, code) == (200, None)
    assert plex.cfg.instances.plex["plex_main"].enabled_libraries == enabled


def test_saving_a_plex_library_opt_in_drops_the_saved_scan_list(
    plex, stub_logger, tmp_path, monkeypatch
):
    saved = []
    monkeypatch.setattr("backend.api.instances.load_config", lambda: plex.cfg)
    monkeypatch.setattr("backend.api.instances.save_config", saved.append)
    monkeypatch.setattr(
        "backend.api.instances.ChubDB",
        functools.partial(ChubDB, db_path=str(tmp_path / "chub.db"), quiet=True),
    )

    response = update_instance_libraries(
        "plex_main", UpdateLibrariesRequest(enabled_libraries=["Music"]), stub_logger
    )

    assert response.status_code == 200
    assert saved[0].instances.plex["plex_main"].enabled_libraries == ["Music"]
    assert _saved_cards(plex) is None
