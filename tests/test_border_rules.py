"""Plex border rules through real runs: Plex is faked at plexapi and at CHUB's index walk."""

import datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.modules import border_replacerr as border_mod
from backend.modules.border_replacerr import BorderReplacerr, BorderStyle, PosterStyles
from backend.util import plex as plex_mod
from backend.util import plex_refresh
from backend.util.border_rules import BorderRulesUnreadable, PlexRules
from backend.util.config import BorderHoliday, BorderRule, InstanceDetail
from backend.util.database.plex_cache import PlexCache
from backend.util.normalization import normalize_titles
from tests.conftest import StubLogger
from tests.test_border_replacerr import _colour_run, _pixel, _shade

GREEN = "#00FF00"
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
        self.asked = []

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
            ratingKey=int(rk), library=lib, type=typ, title=title, year=year, guids=guids,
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
        "guids": item.guids,
        "labels": item.tags["label"],
    }


def _rules_run(tmp_path, monkeypatch, rules, posters=POSTERS, plex=None, indexed=None, **settings):
    """A full pass over ``posters`` with ``rules``; Plex holds ``plex`` and CHUB's index ``indexed``."""
    items = _plex_items() if plex is None else plex
    dests = [tmp_path / "kometa" / f"p{i}.png" for i in range(len(posters))]
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, dests, extra=posters)
    plex_cache = PlexCache(StubLogger(), str(tmp_path / "b.db"))
    made = border_mod.ChubDB

    def _db(*a, **k):
        db = made(*a, **k)
        db.plex = plex_cache
        return db

    monkeypatch.setattr(border_mod, "ChubDB", _db)
    sections = [
        _Section("Movies", "movie", [i for i in items if i.library == "Movies"]),
        _Section("TV", "show", [i for i in items if i.library == "TV"]),
        _Section("Music", "artist", []),
    ]
    walks = []

    def _walk(db, logger, libraries):
        walks.append(libraries)
        for item in items:
            db.plex.upsert(_index_row(item))

    def _refresh(db, full_config, logger, searched, **k):
        for item in items if indexed is None else indexed:
            db.plex.upsert(_index_row(item))

    monkeypatch.setattr(
        plex_mod,
        "connect_plex_with_retry",
        lambda *a, **k: SimpleNamespace(library=SimpleNamespace(sections=lambda: sections)),
    )
    monkeypatch.setattr(plex_refresh, "refresh_plex_cache_if_stale", _refresh)
    monkeypatch.setattr(plex_refresh, "walk_plex_libraries", _walk)
    br.full_config = SimpleNamespace(
        instances=SimpleNamespace(plex={"plex_main": InstanceDetail(url="http://plex", api="t")})
    )
    br.config.rules = [BorderRule(**r) for r in rules]
    for key, value in settings.items():
        setattr(br.config, key, value)
    return br, dests, sections, walks


def _shades(dests):
    return [_shade(_pixel(d, BAND)) if d.exists() else None for d in dests]


def test_an_include_rule_borders_its_films_and_series_seasons_in_its_colours(
    tmp_path, monkeypatch
):
    br, dests, _, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Kids", "match": "label", "value": "kids", "colors": [GREEN]}]
    )
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "green", "red"]
    assert "Border rules: posters per rule: 'Kids' 2; 1 not found in Plex follow no rule." in (
        br.logger.messages["info"]
    )


def test_an_except_rule_borders_what_does_not_match_and_skips_posters_plex_lacks(
    tmp_path, monkeypatch
):
    br, dests, _, _ = _rules_run(
        tmp_path,
        monkeypatch,
        [{"name": "Not crime", "match": "genre", "value": "Crime", "mode": "except", "colors": [GREEN]}],
    )
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "green", "red"]


@pytest.mark.parametrize("manifest", [False, True], ids=["full-pass", "manifest"])
def test_a_skip_rule_stages_the_source_unbordered(tmp_path, monkeypatch, manifest):
    br, dests, _, _ = _rules_run(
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
    br, dests, _, _ = _rules_run(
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
    br, dests, _, _ = _rules_run(
        tmp_path,
        monkeypatch,
        [{"name": "Kids", "match": "label", "value": "Kids", "colors": [GREEN]}],
        season_border_mode="remove",
    )
    br.run(process_all=True)

    assert _shades(dests) == ["green", "red", "poster", "red"]


def test_a_skip_rule_covers_a_season_with_its_own_mode(tmp_path, monkeypatch):
    br, dests, _, _ = _rules_run(
        tmp_path,
        monkeypatch,
        [{"name": "Kids", "match": "label", "value": "Kids", "mode": "skip"}],
        season_border_mode="colors",
        season_border_colors=["#0000FF"],
    )
    br.run(process_all=True)

    assert dests[2].read_bytes() == (tmp_path / "src" / "2.jpg").read_bytes()


def test_a_tag_a_library_lacks_is_never_sent_to_plex(tmp_path, monkeypatch):
    br, dests, sections, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Mann", "match": "collection", "value": "Mann", "colors": [GREEN]}]
    )
    br.run(process_all=True)

    assert [s.asked for s in sections] == [[("collection", "Mann")], [], []]
    assert _shades(dests) == ["red", "green", "red", "red"]


def test_a_match_missing_from_chubs_index_reads_plex_again(tmp_path, monkeypatch):
    br, dests, _, walks = _rules_run(
        tmp_path,
        monkeypatch,
        [{"name": "Kids", "match": "label", "value": "Kids", "colors": [GREEN]}],
        indexed=_plex_items()[1:],
    )
    br.run(process_all=True)

    assert walks == [{"plex_main": ["Movies", "TV"]}]
    assert _shades(dests) == ["green", "red", "green", "red"]


def test_libraries_chub_may_not_use_are_not_searched(tmp_path, monkeypatch):
    br, dests, sections, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Kids", "match": "label", "value": "Kids", "colors": [GREEN]}]
    )
    br.full_config.instances.plex["plex_main"].enabled_libraries = ["TV"]
    br.run(process_all=True)

    assert [bool(s.asked) for s in sections] == [False, True, False]
    assert _shades(dests) == ["red", "red", "green", "red"]


def _no_server(br, monkeypatch):
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", lambda *a, **k: None)


def _search_fails(br, monkeypatch):
    def _boom(self, field):
        raise RuntimeError("401 Unauthorized")

    monkeypatch.setattr(_Section, "listFilterChoices", _boom)


def _index_fails(br, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("Plex timed out")

    monkeypatch.setattr(plex_refresh, "refresh_plex_cache_if_stale", _boom)


def _index_stays_short(br, monkeypatch):
    monkeypatch.setattr(plex_refresh, "refresh_plex_cache_if_stale", lambda *a, **k: None)
    monkeypatch.setattr(plex_refresh, "walk_plex_libraries", lambda *a, **k: set())


def _no_token(br, monkeypatch):
    br.full_config.instances.plex["plex_main"].api = ""


def _opted_out(br, monkeypatch):
    br.full_config.instances.plex["plex_main"].enabled_libraries = []


@pytest.mark.parametrize(
    "fault, error",
    [
        (_no_server, "Border rules: could not connect to Plex 'plex_main'."),
        (_search_fails, "Border rules: could not search Plex 'plex_main' library 'Movies' for label 'Kids': 401 Unauthorized"),
        (_index_fails, "Border rules: could not update CHUB's Plex index: Plex timed out"),
        (_index_stays_short, "Border rules: 2 Plex item(s) the rules match are not in CHUB's Plex index after reading Plex again, so the rules can't tell which posters they are."),
        (_no_token, "Border rules: Plex 'plex_main' has no URL or token in Settings → Instances."),
        (_opted_out, "Border rules need a film or series library on a Plex server that CHUB may use: add one in Settings → Instances."),
    ],
    ids=["no-server", "search-fails", "index-fails", "index-short", "no-token", "opted-out"],
)
def test_rules_plex_cannot_answer_stop_the_run_before_any_write(tmp_path, monkeypatch, fault, error):
    br, dests, _, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Kids", "match": "label", "value": "Kids", "mode": "skip"}]
    )
    fault(br, monkeypatch)

    with pytest.raises(BorderRulesUnreadable) as raised:
        br.run(process_all=True)

    assert raised.value.public == "the border rules could not be read from Plex, so no poster was changed"
    assert br.logger.messages["error"] == [error]
    assert _shades(dests) == [None, None, None, None]


def test_a_rule_colour_change_borders_its_posters_again(tmp_path, monkeypatch):
    br, dests, _, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Kids", "match": "label", "value": "Kids", "colors": [GREEN]}]
    )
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
    br, dests, _, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Kids", "match": "label", "value": "Kids", "colors": [GREEN]}]
    )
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


def test_collection_posters_follow_no_rule_and_are_not_counted_missing(tmp_path, monkeypatch):
    posters = [*POSTERS, {"asset_type": "collection", "title": "Mann"}]
    br, dests, _, _ = _rules_run(
        tmp_path,
        monkeypatch,
        [{"name": "Not crime", "match": "genre", "value": "Crime", "mode": "except", "colors": [GREEN]}],
        posters=posters,
    )
    br.run(process_all=True)

    assert _shades(dests)[4] == "red"
    assert "Border rules: posters per rule: 'Not crime' 2; 1 not found in Plex follow no rule." in (
        br.logger.messages["info"]
    )


def test_a_rule_paints_its_colours_over_holiday_art():
    br = BorderReplacerr.__new__(BorderReplacerr)
    br.logger = StubLogger()
    main = BorderStyle(art=("frame.png",), width=26)
    rule = BorderRule(name="Kids", match="label", value="Kids", colors=[GREEN])

    (style,) = br.rule_styles(PlexRules([rule], [set()], []), PosterStyles(main, main)).values()

    assert (style.mode, style.colors, style.width) == ("color", ((0, 255, 0),), 26)


def test_a_plex_server_without_film_or_series_libraries_is_not_indexed(tmp_path, monkeypatch):
    br, dests, _, _ = _rules_run(
        tmp_path, monkeypatch, [{"name": "Kids", "match": "label", "value": "Kids", "colors": [GREEN]}]
    )
    connect, refresh = plex_mod.connect_plex_with_retry, plex_refresh.refresh_plex_cache_if_stale
    music = SimpleNamespace(library=SimpleNamespace(sections=lambda: [_Section("Music", "artist", [])]))
    monkeypatch.setattr(
        plex_mod,
        "connect_plex_with_retry",
        lambda url, *a, **k: music if url == "http://music" else connect(url, *a, **k),
    )
    asked = []
    monkeypatch.setattr(
        plex_refresh,
        "refresh_plex_cache_if_stale",
        lambda db, cfg, log, searched, **k: asked.append(dict(searched)) or refresh(db, cfg, log, searched),
    )
    br.full_config.instances.plex["music"] = InstanceDetail(url="http://music", api="t")
    br.run(process_all=True)

    assert asked == [{"plex_main": ["Movies", "TV"]}]
    assert _shades(dests) == ["green", "red", "green", "red"]
