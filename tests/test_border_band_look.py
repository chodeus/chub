"""Band looks (gradient, inner glow or fade, rounded corners) through real runs."""

import io
import json
import sqlite3

import pytest
from PIL import Image
from pydantic import ValidationError

from backend.modules.border_replacerr import BorderReplacerr
from backend.util.config import BorderHoliday, BorderReplacerrConfig
from tests.conftest import StubLogger
from tests.test_border_replacerr import (
    _colour_run,
    _pixel,
    _preview_db,
    _season_run,
    _shade,
)

RED, BLUE, GREEN, PURPLE = (255, 0, 0), (0, 0, 255), (0, 255, 0), (128, 0, 128)


def _near(rgb, want, slack=16) -> bool:
    return all(abs(a - b) <= slack for a, b in zip(rgb, want))


def _grey_jpeg(level=200) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1000, 1500), (level,) * 3).save(buf, "JPEG", quality=100)
    return buf.getvalue()


def _run(tmp_path, monkeypatch, n=1, source_bytes=None, **settings):
    """A full pass over ``n`` posters, written as PNG for exact pixels."""
    dests = [tmp_path / "kometa" / f"p{i}.png" for i in range(n)]
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, dests, source_bytes)
    br.config.border_colors = ["#FF0000", "#0000FF"]
    for key, value in settings.items():
        setattr(br.config, key, value)
    br.run(process_all=True)
    return br, encodes, dests


def _recorded_sig(tmp_path) -> str:
    with sqlite3.connect(tmp_path / "b.db") as conn:
        (sig,) = conn.execute("SELECT variant_sig FROM border_state").fetchone()
    conn.close()
    return sig


@pytest.mark.parametrize(
    "direction, red_at, blue_at, purple_at",
    [
        ("vertical", (500, 4), (500, 1495), (4, 750)),
        ("horizontal", (4, 750), (995, 750), (500, 4)),
        ("diagonal", (4, 4), (995, 1495), (995, 4)),
    ],
)
def test_a_gradient_runs_from_the_first_colour_to_the_last_on_every_poster(
    tmp_path, monkeypatch, direction, red_at, blue_at, purple_at
):
    br, _, dests = _run(
        tmp_path, monkeypatch, 3, band_style="gradient", gradient_direction=direction
    )
    wanted = ((red_at, RED), (blue_at, BLUE), (purple_at, PURPLE))
    seen = [[_near(_pixel(d, xy), rgb) for xy, rgb in wanted] for d in dests]
    told = [m for m in br.logger.messages["info"] if "border replaced" in m]
    assert (seen, told) == (
        [[True] * 3] * 3,
        [f"  t{i} — border replaced (gradient)" for i in range(3)],
    )


@pytest.mark.parametrize(
    "settings, colours, recorded",
    [
        ({}, ["#FF0000"], "color:26:(255, 0, 0)"),
        ({"band_style": "gradient"}, ["#FF0000"], "color:26:(255, 0, 0)"),
        ({"inner_edge": "glow", "border_width": 0}, ["#FF0000"], "color:0:(255, 0, 0)"),
        ({"corner_radius": 40, "inner_edge": "fade"}, [], "remove:26"),
    ],
    ids=["plain", "gradient-of-one", "zero-width", "no-colours"],
)
def test_a_band_with_nothing_to_draw_keeps_the_signature_posters_have(
    tmp_path, monkeypatch, settings, colours, recorded
):
    """Rows stored by a previous release still match, so nothing is encoded again."""
    br, encodes, _ = _run(tmp_path, monkeypatch, border_colors=colours, **settings)
    encodes.clear()
    br.run(process_all=True)
    assert (_recorded_sig(tmp_path), encodes) == (recorded, [])


def test_a_glow_shades_the_artwork_beside_the_band_and_fades_out(tmp_path, monkeypatch):
    _, _, (dest,) = _run(
        tmp_path,
        monkeypatch,
        source_bytes=_grey_jpeg(),
        border_colors=["#FF0000"],
        inner_edge="glow",
        inner_edge_width=10,
    )
    row = [_pixel(dest, (x, 750)) for x in (5, 26, 31, 36, 973)]
    # 70% black at the rim, half that 5 px in, none 10 px in.
    assert [
        _near(c, w, 3)
        for c, w in zip(row, (RED, (60,) * 3, (130,) * 3, (200,) * 3, (60,) * 3))
    ] == [True] * 5


def test_a_glow_follows_rounded_corners(tmp_path, monkeypatch):
    _, _, (dest,) = _run(
        tmp_path,
        monkeypatch,
        source_bytes=_grey_jpeg(),
        border_colors=["#FF0000"],
        inner_edge="glow",
        inner_edge_width=10,
        corner_radius=76,
    )
    # (42, 42) is 2 px inside the 50 px curve but 16 px from the straight edges.
    assert _pixel(dest, (42, 42))[0] < 120


def test_a_fade_blends_each_part_of_a_gradient_into_the_artwork(tmp_path, monkeypatch):
    _, _, (dest,) = _run(
        tmp_path,
        monkeypatch,
        source_bytes=_grey_jpeg(),
        band_style="gradient",
        inner_edge="fade",
        inner_edge_width=10,
    )
    top, bottom, inside = (_pixel(dest, (500, y)) for y in (26, 1473, 36))
    assert (_near(top, RED, 20), _near(bottom, BLUE, 20), inside) == (
        True,
        True,
        (200, 200, 200),
    )


@pytest.mark.parametrize(
    "radius, corners",
    [(76, ["red", "red"]), (26, ["poster", "poster"])],
    ids=["rounded", "no-wider-than-the-band"],
)
def test_rounded_corners_fill_the_artworks_corners_with_the_band(
    tmp_path, monkeypatch, radius, corners
):
    _, _, (dest,) = _run(
        tmp_path, monkeypatch, border_colors=["#FF0000"], corner_radius=radius
    )
    points = [(28, 28), (971, 1471), (86, 27), (500, 750)]
    assert [_shade(_pixel(dest, p)) for p in points] == corners + ["poster", "poster"]


@pytest.mark.parametrize(
    "start, change, redone",
    [
        ({}, {"band_style": "gradient"}, True),
        ({}, {"inner_edge": "fade"}, True),
        ({}, {"corner_radius": 60}, True),
        ({"band_style": "gradient"}, {"gradient_direction": "diagonal"}, True),
        ({"inner_edge": "glow"}, {"glow_opacity": 40}, True),
        ({"inner_edge": "glow"}, {"glow_color": "#FFFFFF"}, True),
        ({"inner_edge": "fade"}, {"inner_edge_width": 20}, True),
        ({}, {"glow_opacity": 40}, False),
    ],
    ids=[
        "gradient",
        "fade",
        "corners",
        "direction",
        "opacity",
        "glow-colour",
        "edge-width",
        "glow-setting-unused",
    ],
)
def test_a_band_look_change_redoes_only_colour_posters(
    tmp_path, monkeypatch, start, change, redone
):
    br, encodes, renamed = _season_run(tmp_path, monkeypatch, [None, 1], "remove")
    real_remove = BorderReplacerr.remove_borders.__get__(br, BorderReplacerr)
    br.remove_borders = lambda *a, **k: encodes.append(a) or real_remove(*a, **k)
    br.config.border_colors = ["#FF0000", "#0000FF"]
    for key, value in start.items():
        setattr(br.config, key, value)
    br.run(process_all=True)
    encodes.clear()
    for key, value in change.items():
        setattr(br.config, key, value)
    br.run(process_all=True)
    assert [a[1] for a in encodes] == ([str(renamed[0])] if redone else [])


def test_season_posters_with_their_own_colours_get_the_band_look(tmp_path, monkeypatch):
    br, _, (season,) = _season_run(
        tmp_path, monkeypatch, [1], "colors", ["#00FF00", "#0000FF"]
    )
    br.config.band_style = "gradient"
    br.run(process_all=True)
    top, bottom = _pixel(season, (500, 4)), _pixel(season, (500, 1495))
    assert (_near(top, GREEN), _near(bottom, BLUE)) == (True, True)


def test_the_preview_shows_a_gradient_as_a_run_writes_it(tmp_path, monkeypatch):
    from backend.api import border_replacerr as api
    from backend.util.config import load_config

    src = tmp_path / "Film.jpg"
    Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
    film = {"title": "Film", "asset_type": "movie", "original_file": str(src)}
    config = load_config()
    config.border_replacerr.border_colors = ["#FF0000", "#0000FF"]
    config.border_replacerr.band_style = "gradient"
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")

    response = api.generate_preview(1, "default", _preview_db([film], []), StubLogger())

    (card,) = json.loads(response.body)["data"]["previews"]
    composite = tmp_path / "previews" / f"{card['token']}.jpg"
    right = [_pixel(composite, (1500, y)) for y in (4, 1495)]
    assert (
        card["color"],
        card["gradient"],
        card["gradient_direction"],
        _near(right[0], RED),
        _near(right[1], BLUE),
    ) == (
        None,
        ["#ff0000", "#0000ff"],
        "vertical",
        True,
        True,
    )


def test_themed_art_ignores_the_band_look(tmp_path, monkeypatch):
    from backend.modules import border_replacerr as border_mod

    art_dir = tmp_path / "cfg" / "borders" / "frame"
    art_dir.mkdir(parents=True)
    ring = Image.new("RGBA", (1000, 1500), (255, 0, 0, 255))
    ring.paste((0, 0, 0, 0), (40, 40, 960, 1460))
    ring.save(art_dir / "edge.png")
    monkeypatch.setattr(border_mod, "get_config_dir", lambda: str(tmp_path / "cfg"))
    frame = BorderHoliday(
        name="Frame",
        schedule="range(01/01-12/31)",
        borders=["edge"],
        colors=["#00FF00", "#0000FF"],
    )
    _, _, (dest,) = _run(
        tmp_path,
        monkeypatch,
        source_bytes=_grey_jpeg(),
        holidays=[frame],
        band_style="gradient",
        inner_edge="glow",
        corner_radius=200,
    )
    band, inside = _pixel(dest, (5, 750)), _pixel(dest, (45, 750))
    assert (_near(band, RED, 3), inside, _recorded_sig(tmp_path)[:6]) == (
        True,
        (200, 200, 200),
        "image:",
    )


@pytest.mark.parametrize(
    "colour, accepted",
    [("#FFF", True), ("00aa00", True), ("red", False), ("", False), ("#12345", False)],
)
def test_a_glow_colour_must_be_a_hex_colour(colour, accepted):
    try:
        BorderReplacerrConfig(glow_color=colour)
    except ValidationError:
        assert not accepted
    else:
        assert accepted


def test_an_oversized_corner_radius_rounds_to_half_the_artwork(tmp_path, monkeypatch):
    small = io.BytesIO()
    Image.new("RGB", (600, 900), (200, 200, 200)).save(small, "JPEG", quality=100)
    _, _, (dest,) = _run(
        tmp_path,
        monkeypatch,
        source_bytes=small.getvalue(),
        border_colors=["#FF0000"],
        corner_radius=400,
    )
    # Source points: the corner, 150 px along the top (inside only a 274 px curve),
    # and the top middle, where the two halves' curves meet.
    seen = [_pixel(dest, p) for p in ((50, 50), (293, 52), (500, 50))]
    assert [_near(c, w, 8) for c, w in zip(seen, (RED, RED, (200,) * 3))] == [True] * 3


@pytest.mark.parametrize("edge", ["glow", "fade"])
def test_an_edge_wider_than_half_the_artwork_stops_at_its_middle(
    tmp_path, monkeypatch, edge
):
    small = io.BytesIO()
    Image.new("RGB", (400, 600), (200, 200, 200)).save(small, "JPEG", quality=100)
    br, _, (dest,) = _run(
        tmp_path,
        monkeypatch,
        source_bytes=small.getvalue(),
        border_colors=["#FF0000"],
        inner_edge=edge,
        inner_edge_width=200,
    )
    errors = br.logger.messages["error"]
    assert (errors, _near(_pixel(dest, (500, 750)), (200,) * 3, 8)) == ([], True)
