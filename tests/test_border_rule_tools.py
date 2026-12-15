"""Plex rule width, the rule editor's Plex values and the rule preview: Plex is faked at plexapi."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from backend.util import plex as plex_mod
from backend.util.border_rules import BorderRulesUnreadable, rule_values
from backend.util.config import BorderRule, InstanceDetail
from tests.conftest import StubLogger
from tests.test_border_replacerr import _pixel, _preview_db, _shade
from tests.test_border_rules import (
    KIDS,
    POSTERS,
    _plex_down,
    _plex_items,
    _rules_run,
    _search_fails,
    _Section,
    _unreachable_plex,
)

INSIDE_60 = (40, 750)  # inside a 60 px band, past the 26 px crop


def test_a_rule_with_its_own_width_borders_its_posters_that_wide(tmp_path, monkeypatch):
    br, dests, _ = _rules_run(tmp_path, monkeypatch, [{**KIDS, "width": 60}])
    br.run(process_all=True)
    wide = [_shade(_pixel(d, INSIDE_60)) for d in dests]
    br.config.rules[0].width = None
    br.run(process_all=True)

    assert (wide, [_shade(_pixel(d, INSIDE_60)) for d in dests]) == (
        ["green", "poster", "green", "poster"],
        ["poster", "poster", "poster", "poster"],
    )


@pytest.mark.parametrize("width", [-1, 201])
def test_a_rule_width_stays_within_0_to_200(width):
    with pytest.raises(ValidationError):
        BorderRule(**KIDS, width=width)


# Plex's side: (ratingKey, library, type, title, year, guids, labels, genres, collections)
TAGGED = [
    ("11", "Movies", "movie", "A", 2000, {}, ["Kids", "zebra"], [], []),
    ("21", "TV", "show", "B", 2001, {}, ["kids", "Adults", "bears"], [], []),
    ("31", "Other", "movie", "C", 2002, {}, ["Secret"], [], []),
    ("41", "Music", "artist", "D", 2003, {}, ["Rock"], [], []),
]


def _plex_with(monkeypatch, plex=TAGGED, **server):
    """A full config whose one Plex server holds ``plex``, a library per item's library name."""
    items = _plex_items(plex)
    libraries = {(i.library, i.type): [] for i in items}
    for item in items:
        libraries[(item.library, item.type)].append(item)
    sections = [_Section(title, type_, found) for (title, type_), found in libraries.items()]
    plex_server = SimpleNamespace(library=SimpleNamespace(sections=lambda: sections))
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", lambda *a, **k: plex_server)
    detail = InstanceDetail(url="http://plex", api="t", **server)
    return SimpleNamespace(instances=SimpleNamespace(plex={"plex_main": detail}))


def test_rule_values_lists_each_tag_once_from_the_libraries_the_rules_search(monkeypatch):
    config = _plex_with(monkeypatch, enabled_libraries=["movies", "TV", "Music"])

    values = rule_values("label", config, StubLogger())

    assert values == ["Adults", "bears", "Kids", "zebra"]


def test_rule_values_with_no_library_to_search_says_where_to_add_one(monkeypatch):
    config = _plex_with(monkeypatch, enabled_libraries=["Music"])
    logger = StubLogger()

    with pytest.raises(BorderRulesUnreadable):
        rule_values("label", config, logger)

    assert logger.messages["error"] == [
        "Border rules need a film or series library on a Plex server that CHUB may use: add one in Settings → Instances."
    ]


def test_rule_values_names_the_library_plex_could_not_list(monkeypatch):
    config = _plex_with(monkeypatch)
    _search_fails(None, monkeypatch)
    logger = StubLogger()

    with pytest.raises(BorderRulesUnreadable):
        rule_values("genre", config, logger)

    assert logger.messages["error"] == [
        "Border rules: could not list the genres of Plex 'plex_main' library 'Movies': 401 Unauthorized"
    ]


def test_rule_values_tries_an_unreachable_plex_once(monkeypatch):
    config = _plex_with(monkeypatch)
    waits = _unreachable_plex(monkeypatch)

    with pytest.raises(BorderRulesUnreadable):
        rule_values("label", config, StubLogger())

    assert waits == []


def _api(monkeypatch, tmp_path, config_plex, rules=()):
    from backend.api import border_replacerr as api
    from backend.util.config import load_config

    config = load_config()
    config.border_replacerr.border_colors = ["#FF0000"]
    config.border_replacerr.rules = [BorderRule(**r) for r in rules]
    config.instances.plex = config_plex.instances.plex
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")
    return api


def test_the_rule_values_endpoint_answers_with_plex_values_or_says_it_could_not(
    tmp_path, monkeypatch
):
    api = _api(monkeypatch, tmp_path, _plex_with(monkeypatch))
    found = json.loads(api.get_rule_values("label", StubLogger()).body)["data"]["values"]
    _search_fails(None, monkeypatch)
    failed = api.get_rule_values("label", StubLogger())

    assert (found, failed.status_code, json.loads(failed.body)["message"]) == (
        ["Adults", "bears", "Kids", "Secret", "zebra"],
        502,
        "Plex's values could not be read: see the log.",
    )


def test_the_rule_values_endpoint_refuses_an_unknown_match(tmp_path, monkeypatch):
    api = _api(monkeypatch, tmp_path, _plex_with(monkeypatch))
    app = FastAPI()
    app.state.logger = StubLogger()
    app.include_router(api.router)

    response = TestClient(app).get("/api/border-replacerr/rule-values?match=studio")

    assert response.status_code == 422


def _samples(tmp_path):
    """Bluey Film and Heat (films), a Bluey season and a collection, each a plain poster on disk."""
    (tmp_path / "src").mkdir()
    collection = {"asset_type": "collection", "title": "Mann Collection"}
    rows = []
    for i, poster in enumerate([POSTERS[0], POSTERS[1], POSTERS[2], collection]):
        src = tmp_path / "src" / f"{i}.jpg"
        Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
        rows.append({**poster, "original_file": str(src)})
    db = _preview_db(rows[:2], rows[2:3])
    db.collection = SimpleNamespace(get_matched_with_files=lambda limit: rows[3:])
    return db


def test_previewing_a_rule_draws_it_on_films_and_series_alone_without_asking_plex(
    tmp_path, monkeypatch
):
    plex = _plex_with(monkeypatch)
    monkeypatch.setattr(plex_mod, "connect_plex_with_retry", _plex_down)
    api = _api(monkeypatch, tmp_path, plex, [KIDS, {**KIDS, "name": "Wide", "width": 60}])

    response = api.generate_preview(4, "default", _samples(tmp_path), StubLogger(), rule=1, rule_name="Wide")

    cards = json.loads(response.body)["data"]["previews"]
    bordered = [tmp_path / "previews" / f"{c['token']}.jpg" for c in cards]
    assert [(c["title"], c["color"]) for c in cards] == [
        ("Bluey Film", "#00ff00"),
        ("Bluey", "#00ff00"),
        ("Mann Collection", "#ff0000"),
        ("Heat", "#00ff00"),
    ]
    shades = [_shade(_pixel(p, (1000 + INSIDE_60[0], INSIDE_60[1]))) for p in bordered]
    assert shades == ["green", "green", "poster", "green"]


def test_the_preview_header_describes_the_rule_it_draws(tmp_path, monkeypatch):
    api = _api(monkeypatch, tmp_path, _plex_with(monkeypatch), [{**KIDS, "width": 60}])
    api.load_config().border_replacerr.border_colors = []

    response = api.generate_preview(4, "default", _samples(tmp_path), StubLogger(), rule=0, rule_name="Kids")

    data = json.loads(response.body)["data"]
    assert [data[k] for k in ("mode", "border_width", "palette_size", "border_count")] == [
        "color",
        60,
        1,
        0,
    ]


@pytest.mark.parametrize(
    "rules, index, status, code, message",
    [
        ([KIDS], 1, 404, "BORDER_RULE_NOT_FOUND", "That rule is no longer saved: reload the page."),
        (
            [{**KIDS, "name": "Wide"}, KIDS],
            0,
            404,
            "BORDER_RULE_NOT_FOUND",
            "That rule is no longer saved: reload the page.",
        ),
        (
            [{**KIDS, "mode": "skip"}],
            0,
            400,
            "BORDER_RULE_SKIP",
            "A skip rule draws no border, so it has no preview.",
        ),
    ],
    ids=["gone", "moved", "skip"],
)
def test_a_rule_the_preview_cannot_draw_is_refused(tmp_path, monkeypatch, rules, index, status, code, message):
    api = _api(monkeypatch, tmp_path, _plex_with(monkeypatch), rules)

    response = api.generate_preview(
        4, "default", _samples(tmp_path), StubLogger(), rule=index, rule_name="Kids"
    )

    body = json.loads(response.body)
    assert (response.status_code, body["error_code"], body["message"]) == (status, code, message)
    assert not (tmp_path / "previews").exists()


def test_the_preview_of_a_rule_keeps_a_season_with_its_own_mode(tmp_path, monkeypatch):
    api = _api(monkeypatch, tmp_path, _plex_with(monkeypatch), [KIDS])
    api.load_config().border_replacerr.season_border_mode = "remove"

    response = api.generate_preview(4, "default", _samples(tmp_path), StubLogger(), rule=0, rule_name="Kids")

    cards = json.loads(response.body)["data"]["previews"]
    assert [(c["title"], c["color"]) for c in cards] == [
        ("Bluey Film", "#00ff00"),
        ("Bluey", None),
        ("Mann Collection", "#ff0000"),
        ("Heat", "#00ff00"),
    ]
