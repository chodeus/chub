"""Plex border rules through real runs: Plex is faked at plexapi."""

import datetime
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.modules.border_replacerr import BorderReplacerr
from backend.util import plex as plex_mod
from backend.util.border_rules import BorderRulesUnreadable, PlexRules
from backend.util.config import BorderHoliday, BorderReplacerrConfig, BorderRule, InstanceDetail
from backend.util.normalization import normalize_titles
from backend.util.plex_index import PlexMediaIndex
from tests.conftest import StubLogger
from tests.test_border_replacerr import _colour_run, _pixel, _preview_db, _shade

GREEN = "#00FF00"
_REAL_CONNECT = plex_mod.connect_plex_with_retry
BAND = (5, 750)

# Plex's side: (ratingKey, library, type, title, year, guids, labels, genres, collections)
PLEX = [
    ("11", "Movies", "movie", "Bluey Film", 2024, {"tmdb": "101"}, ["Kids"], ["Animation"], []),
    ("12", "Movies", "movie", "Heat", 1995, {"tmdb": "102"}, [], ["Crime"], ["Mann"]),
    ("21", "TV", "show", "Bluey", 2018, {"tvdb": "201"}, ["Kids"], ["Animation"], []),
]
# CHUB's posters, in the order _colour_run numbers them.
POSTERS = [
    {"asset_type": "movie", "title": "Bluey Film", "year": 2024, "tmdb_id": 101},
    {"asset_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 102},
    {"asset_type": "show", "title": "Bluey", "year": 2018, "tvdb_id": 201, "season_number": 1},
    {"asset_type": "movie", "title": "Not In Plex", "year": 2001, "tmdb_id": 999},
]


class _Section:
    def __init__(self, title, type_, items):
        self.title, self.type, self.items = title, type_, items
        self.asked, self.listed = [], 0

    def all(self):
        self.listed += 1
        return self.items

    def listFilterChoices(self, field):
        tags = {tag for item in self.items for tag in item.tags[field]}
        return [SimpleNamespace(title=tag, key=f"k-{tag}") for tag in sorted(tags)]

    def search(self, **filters):
        ((field, choice),) = filters.items()
        self.asked.append((field, choice.title))
        return [i for i in self.items if choice.title in i.tags[field]]


def _plex_items(plex=PLEX):
    return [
        SimpleNamespace(
            ratingKey=int(rk), library=lib, type=typ, title=title, year=year,
            guid=f"plex://{typ}/{rk}", guids=[SimpleNamespace(id=f"{k}://{v}") for k, v in guids.items()],
            tags={"label": labels, "genre": genres, "collection": colls},
        )
        for rk, lib, typ, title, year, guids, labels, genres, colls in plex
    ]


def _index_row(item):
    return {
        "plex_id": str(item.ratingKey),
        "instance_name": "plex_main",
        "asset_type": item.type,
        "library_name": item.library,
        "title": item.title,
        "normalized_title": normalize_titles(item.title),
        "season_number": None,
        "year": str(item.year),
        "guids": {g.id.split("://")[0]: g.id.split("://")[1] for g in item.guids},
        "labels": item.tags["label"],
    }


def _rules_run(tmp_path, monkeypatch, rules, posters=POSTERS, plex=None, **settings):
    """A full pass over ``posters`` with ``rules``; Plex holds ``plex``."""
    items = _plex_items() if plex is None else plex
    dests = [tmp_path / "kometa" / f"p{i}.png" for i in range(len(posters))]
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, dests, extra=posters)
    sections = [
        _Section("Movies", "movie", [i for i in items if i.library == "Movies"]),
        _Section("TV", "show", [i for i in items if i.library == "TV"]),
        _Section("Music", "artist", []),
    ]
    server = SimpleNamespace(library=SimpleNamespace(sections=lambda: sections))
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", lambda *a, **k: server)
    br.full_config = SimpleNamespace(
        instances=SimpleNamespace(plex={"plex_main": InstanceDetail(url="http://plex", api="t")})
    )
    br.config.rules = [BorderRule(**r) for r in rules]
    for key, value in settings.items():
        setattr(br.config, key, value)
    return br, dests, sections


def _shades(dests):
    return [_shade(_pixel(d, BAND)) if d.exists() else None for d in dests]


KIDS = {"name": "Kids", "match": "label", "value": "kids", "colors": [GREEN]}
NOT_CRIME = {"name": "Not crime", "match": "genre", "value": "Crime", "mode": "except", "colors": [GREEN]}


def test_an_include_rule_borders_its_films_and_series_seasons_from_its_search_alone(
    tmp_path, monkeypatch
):
    br, dests, sections = _rules_run(tmp_path, monkeypatch, [KIDS])
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "green", "red"]
    assert [s.listed for s in sections] == [0, 0, 0]
    assert "Border rules: posters per rule: 'Kids' 2." in br.logger.messages["info"]


def _unreachable_plex(monkeypatch):
    """CHUB's real connect loop against a Plex that refuses; the waits it sleeps."""
    def _refuse(*a, **k):
        raise ConnectionError("connection refused")

    waits = []
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", _REAL_CONNECT)
    monkeypatch.setattr(plex_mod, "PlexServer", _refuse)
    monkeypatch.setattr(plex_mod.time, "sleep", waits.append)
    return waits


def test_an_unreachable_plex_gets_two_tries_15_s_apart(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [KIDS])
    waits = _unreachable_plex(monkeypatch)

    with pytest.raises(BorderRulesUnreadable):
        br.run(process_all=True)

    assert (waits, _shades(dests)) == ([15], [None, None, None, None])


def test_an_except_rule_borders_only_posters_plex_has_without_the_tag(tmp_path, monkeypatch):
    br, dests, sections = _rules_run(tmp_path, monkeypatch, [NOT_CRIME])
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "green", "red"]
    assert [s.listed for s in sections] == [1, 1, 0]
    assert (
        "Border rules: posters per rule: 'Not crime' 2. 1 not found in Plex take no except rule."
        in br.logger.messages["info"]
    )


@pytest.mark.parametrize("manifest", [False, True], ids=["full-pass", "manifest"])
def test_a_skip_rule_stages_the_source_unbordered(tmp_path, monkeypatch, manifest):
    br, dests, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Mann", "match": "collection", "value": "Mann", "mode": "skip"}]
    )
    if manifest:
        br.run(manifest={"media_cache": [1, 2, 3, 4], "collections_cache": []})
    else:
        br.run(process_all=True)

    assert dests[1].read_bytes() == (tmp_path / "src" / "1.jpg").read_bytes()
    assert _shades(dests) == ["red", "poster", "red", "red"]


def test_the_first_rule_that_applies_wins_and_beats_a_holiday(tmp_path, monkeypatch):
    today = datetime.date.today().strftime("%m/%d")
    br, dests, _ = _rules_run(
        tmp_path,
        monkeypatch,
        [
            {"name": "Kids", "match": "label", "value": "Kids", "mode": "skip"},
            {"name": "Animated", "match": "genre", "value": "Animation", "colors": [GREEN]},
        ],
        holidays=[BorderHoliday(name="Now", schedule=f"range({today}-{today})", colors=["#0000FF"])],
    )
    br.run(process_all=True)

    assert _shades(dests)[:2] == ["poster", "blend"]
    assert _pixel(dests[1], BAND)[2] > 200  # the holiday's blue


def test_a_season_with_its_own_mode_keeps_it(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [KIDS], season_border_mode="remove")
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "poster", "red"]


def test_a_skip_rule_covers_a_season_with_its_own_mode(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(
        tmp_path,
        monkeypatch,
        [{"name": "Kids", "match": "label", "value": "Kids", "mode": "skip"}],
        season_border_mode="colors",
        season_border_colors=["#0000FF"],
    )
    br.run(process_all=True)

    assert dests[2].read_bytes() == (tmp_path / "src" / "2.jpg").read_bytes()


def test_a_tag_a_library_lacks_is_never_sent_to_plex(tmp_path, monkeypatch):
    br, dests, sections = _rules_run(
        tmp_path, monkeypatch, [{"name": "Mann", "match": "collection", "value": "Mann", "colors": [GREEN]}]
    )
    br.run(process_all=True)

    assert [s.asked for s in sections] == [[("collection", "Mann")], [], []]
    assert _shades(dests) == ["red", "green", "red", "red"]


def test_only_libraries_chub_may_use_are_searched_whatever_their_letter_case(
    tmp_path, monkeypatch
):
    br, dests, sections = _rules_run(tmp_path, monkeypatch, [KIDS])
    br.full_config.instances.plex["plex_main"].enabled_libraries = ["tv"]
    br.run(process_all=True)

    assert [bool(s.asked) for s in sections] == [False, True, False]
    assert _shades(dests) == ["red", "red", "green", "red"]


def test_an_except_rule_knows_only_the_libraries_it_searched(tmp_path, monkeypatch):
    br, dests, sections = _rules_run(tmp_path, monkeypatch, [NOT_CRIME])
    br.full_config.instances.plex["plex_main"].enabled_libraries = ["TV"]
    br.run(process_all=True)

    assert [s.listed for s in sections] == [0, 1, 0]
    assert _shades(dests) == ["red", "red", "green", "red"]


def _no_server(br, monkeypatch):
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", lambda *a, **k: None)


def _search_fails(br, monkeypatch):
    def _boom(self, field):
        raise RuntimeError("401 Unauthorized")

    monkeypatch.setattr(_Section, "listFilterChoices", _boom)


def _listing_fails(br, monkeypatch):
    def _boom(self):
        raise RuntimeError("Plex timed out")

    monkeypatch.setattr(_Section, "all", _boom)


def _no_token(br, monkeypatch):
    br.full_config.instances.plex["plex_main"].api = ""


def _music_only(br, monkeypatch):
    music = SimpleNamespace(library=SimpleNamespace(sections=lambda: [_Section("Music", "artist", [])]))
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", lambda *a, **k: music)


def _opted_out(br, monkeypatch):
    br.full_config.instances.plex["plex_main"].enabled_libraries = []


@pytest.mark.parametrize(
    "fault, error",
    [
        (_no_server, "Border rules: Plex 'plex_main' could not be used (the error above says why). To leave a server out of the rules, turn off all its libraries in Settings → Instances."),
        (_search_fails, "Border rules: could not search Plex 'plex_main' library 'Movies' for genre 'Crime': 401 Unauthorized"),
        (_listing_fails, "Border rules: could not search Plex 'plex_main' library 'Movies': Plex timed out"),
        (_no_token, "Border rules: Plex 'plex_main' has no URL or token in Settings → Instances."),
        (_opted_out, "Border rules need a film or series library on a Plex server that CHUB may use: add one in Settings → Instances."),
        (_music_only, "Border rules need a film or series library on a Plex server that CHUB may use: add one in Settings → Instances."),
    ],
    ids=["no-server", "search-fails", "listing-fails", "no-token", "opted-out", "music-only"],
)
def test_rules_plex_cannot_answer_stop_the_run_before_any_write(tmp_path, monkeypatch, fault, error):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [NOT_CRIME])
    fault(br, monkeypatch)

    with pytest.raises(BorderRulesUnreadable) as raised:
        br.run(process_all=True)

    assert raised.value.public == "the border rules could not be read from Plex, so the border pass changed no poster"
    assert br.logger.messages["error"] == [error]
    assert _shades(dests) == [None, None, None, None]


def test_a_rule_colour_change_borders_its_posters_again(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [KIDS])
    br.run(process_all=True)
    br.config.rules[0].colors = ["#0000FF"]
    br.run(process_all=True)

    assert _shades(dests) == ["blend", "red", "blend", "red"]
    assert _pixel(dests[0], BAND)[2] > 200


@pytest.mark.parametrize("field", ["name", "value"])
def test_a_rule_needs_a_name_and_a_value(field):
    rule = {"name": " Kids ", "match": "label", "value": " Kids "}
    assert BorderRule(**rule).value == "Kids"
    with pytest.raises(ValidationError):
        BorderRule(**{**rule, field: "   "})


def test_a_plex_server_opted_out_of_every_library_is_not_asked(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [KIDS])
    connect = plex_mod.connect_plex_with_retry
    monkeypatch.setattr(
        plex_mod,
        "connect_plex_with_retry",
        lambda url, *a, **k: None if url == "http://old" else connect(url, *a, **k),
    )
    br.full_config.instances.plex = {
        "old": InstanceDetail(url="http://old", api="t", enabled_libraries=[]),
        **br.full_config.instances.plex,
    }
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "green", "red"]


def test_collection_posters_follow_no_rule_and_are_not_counted(tmp_path, monkeypatch):
    posters = [*POSTERS, {"asset_type": "collection", "title": "Mann"}]
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [NOT_CRIME], posters=posters)
    br.run(process_all=True)

    assert _shades(dests)[4] == "red"
    assert (
        "Border rules: posters per rule: 'Not crime' 2. 1 not found in Plex take no except rule."
        in br.logger.messages["info"]
    )


def test_a_rule_paints_its_colours_over_holiday_art():
    br = BorderReplacerr.__new__(BorderReplacerr)
    br.logger = StubLogger()
    (bluey,) = [_index_row(i) for i in _plex_items() if i.title == "Bluey Film"]
    rule = BorderRule(name="Kids", match="label", value="Kids", colors=[GREEN])
    rules = PlexRules([rule], [PlexMediaIndex([bluey])])

    styles = br.poster_styles(BorderReplacerrConfig(), None, ["frame.png"], rules)

    assert (styles.of(POSTERS[0]).mode, styles.of(POSTERS[0]).colors) == ("color", ((0, 255, 0),))
    assert styles.of(POSTERS[1]).art == ("frame.png",)


def test_a_plex_server_without_film_or_series_libraries_leaves_the_rules_to_the_others(
    tmp_path, monkeypatch
):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [NOT_CRIME])
    connect = plex_mod.connect_plex_with_retry
    music = _Section("Music", "artist", [])
    server = SimpleNamespace(library=SimpleNamespace(sections=lambda: [music]))
    monkeypatch.setattr(
        plex_mod,
        "connect_plex_with_retry",
        lambda url, *a, **k: server if url == "http://music" else connect(url, *a, **k),
    )
    br.full_config.instances.plex["music"] = InstanceDetail(url="http://music", api="t")
    br.run(process_all=True)

    assert (music.listed, _shades(dests)) == (0, ["green", "red", "green", "red"])


def test_a_disabled_plex_server_is_not_asked(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [NOT_CRIME])
    connect = plex_mod.connect_plex_with_retry
    monkeypatch.setattr(
        plex_mod,
        "connect_plex_with_retry",
        lambda url, *a, **k: _plex_down() if url == "http://off" else connect(url, *a, **k),
    )
    br.full_config.instances.plex["off"] = InstanceDetail(url="http://off", api="t", enabled=False)
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "green", "red"]


def test_the_preview_shows_what_the_rules_do(tmp_path, monkeypatch):
    from backend.api import border_replacerr as api
    from backend.util.config import load_config

    br, _, _ = _rules_run(tmp_path, monkeypatch, [])
    films = [
        {**POSTERS[i], "original_file": str(tmp_path / "src" / f"{i}.jpg")} for i in (0, 1)
    ]
    config = load_config()
    config.border_replacerr.border_colors = ["#FF0000"]
    config.border_replacerr.rules = [
        BorderRule(name="Kids", match="label", value="Kids", mode="skip"),
        BorderRule(name="Crime", match="genre", value="Crime", colors=[GREEN]),
    ]
    config.instances.plex = br.full_config.instances.plex
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")

    response = api.generate_preview(2, "default", _preview_db(films, []), StubLogger())

    cards = json.loads(response.body)["data"]["previews"]
    assert [(c["title"], c["excluded"], c["color"]) for c in cards] == [
        ("Bluey Film", True, None),
        ("Heat", False, "#00ff00"),
    ]


def test_the_preview_tries_plex_once_and_says_when_it_cannot_answer(tmp_path, monkeypatch):
    from backend.api import border_replacerr as api
    from backend.util.config import load_config

    config = load_config()
    config.border_replacerr.rules = [BorderRule(**KIDS)]
    config.instances.plex = {"plex_main": InstanceDetail(url="http://plex", api="t")}
    waits = _unreachable_plex(monkeypatch)
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")

    response = api.generate_preview(2, "default", _preview_db([POSTERS[0]], []), StubLogger())

    body = json.loads(response.body)
    assert (response.status_code, body["error_code"], body["message"], waits) == (
        502,
        "BORDER_RULES_UNREADABLE",
        "The Plex rules could not be read from Plex, so no preview was made: see the log.",
        [],
    )


def test_a_search_hit_is_read_as_plex_sent_it_without_asking_plex_again():
    from defusedxml import ElementTree
    from plexapi.video import Movie

    from backend.util.border_rules import _hit_row

    def _refuse(*a, **k):
        raise AssertionError("asked Plex again")

    server = SimpleNamespace(query=_refuse, _baseurl="http://plex", _token="t")
    xml = (
        '<MediaContainer><Video ratingKey="11" key="/library/metadata/11" type="movie" title="Heat"'
        ' year="1995" guid="plex://movie/5d776"><Guid id="imdb://tt0113277"/><Guid id="tmdb://949"/>'
        '</Video><Video ratingKey="12" key="/library/metadata/12" type="movie" title="Home Video"'
        ' guid="local://12"/></MediaContainer>'
    )
    items = [Movie(server, video) for video in ElementTree.fromstring(xml)]

    rows = [_hit_row("plex_main", _Section("Movies", "movie", []), item) for item in items]

    assert [(r["plex_id"], r["title"], r["year"], r["guids"]) for r in rows] == [
        ("11", "Heat", "1995", {"imdb": "tt0113277", "tmdb": "949"}),
        ("12", "Home Video", "", {}),
    ]


def _plex_down(*a, **k):
    raise AssertionError("asked Plex")


def test_a_run_with_nothing_to_border_never_asks_plex(tmp_path, monkeypatch):
    br, _, _ = _rules_run(tmp_path, monkeypatch, [NOT_CRIME])
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", _plex_down)

    counts = br.run(manifest={"media_cache": [], "collections_cache": []})

    assert counts is None


def test_collection_posters_alone_never_ask_plex(tmp_path, monkeypatch):
    posters = [{"asset_type": "collection", "title": "Mann"}]
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [NOT_CRIME], posters=posters)
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", _plex_down)
    br.run(process_all=True)

    assert _shades(dests) == ["red"]


@pytest.mark.parametrize(
    "tag, value",
    [("KIDS", "kids"), ("Straße", "STRASSE"), ("Ame\u0301lie", "Am\u00e9lie")],
    ids=["case", "casefold", "nfd"],
)
def test_a_rule_finds_every_spelling_of_its_tag(tmp_path, monkeypatch, tag, value):
    plex = [
        ("11", "Movies", "movie", "Bluey Film", 2024, {"tmdb": "101"}, [tag], [], []),
        ("12", "Movies", "movie", "Heat", 1995, {"tmdb": "102"}, [value], [], []),
    ]
    rule = {"name": "R", "match": "label", "value": value, "colors": [GREEN]}
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [rule], plex=_plex_items(plex))
    br.run(process_all=True)

    assert _shades(dests) == ["green", "green", "red", "red"]


@pytest.mark.parametrize(
    "settings",
    [{"season_border_mode": "remove"}, {"exclusion_list": ["Bluey"]}],
    ids=["season-own-mode", "exclusion-list"],
)
def test_posters_per_rule_counts_what_each_rule_did(tmp_path, monkeypatch, settings):
    rules = [
        {"name": "Mann", "match": "collection", "value": "Mann", "mode": "skip"},
        KIDS,
        {"name": "Kids", "match": "genre", "value": "Animation", "colors": ["#0000FF"]},
    ]
    br, _, _ = _rules_run(tmp_path, monkeypatch, rules, **settings)
    br.run(process_all=True)

    assert "Border rules: posters per rule: 'Mann' 1, 'Kids' 1, 'Kids' 0." in br.logger.messages["info"]


def test_a_rule_without_colours_removes_the_border(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [{**KIDS, "colors": []}])
    br.run(process_all=True)

    assert _shades(dests) == ["poster", "red", "poster", "red"]


def test_a_run_whose_posters_a_rule_all_skips_still_counts_them(tmp_path, monkeypatch):
    skip_kids = {"name": "Kids", "match": "label", "value": "Kids", "mode": "skip"}
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [skip_kids], posters=[POSTERS[0]])
    br.run(process_all=True)

    assert dests[0].read_bytes() == (tmp_path / "src" / "0.jpg").read_bytes()
    assert "Border rules: posters per rule: 'Kids' 1." in br.logger.messages["info"]


HEATS = [
    ("11", "Movies", "movie", "Heat", 1995, {"tmdb": "102"}, ["Kids"], ["Crime"], []),
    ("12", "Movies", "movie", "Heat", 1995, {"tmdb": "999"}, [], ["Drama"], []),
]
HEAT_POSTERS = [
    {"asset_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 999},
    {"asset_type": "movie", "title": "Heat", "year": 1995},
    {"asset_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 102},
    {"asset_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 555},
]


@pytest.mark.parametrize(
    "rule, shades",
    [(KIDS, ["red", "green", "green", "red"]), (NOT_CRIME, ["green", "red", "red", "red"])],
    ids=["include", "except"],
)
def test_a_same_title_film_with_other_ids_takes_no_rule_from_it(tmp_path, monkeypatch, rule, shades):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [rule], posters=HEAT_POSTERS, plex=_plex_items(HEATS))
    br.run(process_all=True)

    assert _shades(dests) == shades
