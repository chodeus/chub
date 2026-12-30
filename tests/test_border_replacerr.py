"""Unit tests for BorderReplacerr's image-border helpers."""

import errno
import json
import os
import subprocess
import sys
from datetime import datetime

import pytest
from PIL import Image
from pathlib import Path
from types import SimpleNamespace

from backend.modules.border_replacerr import (
    _BUNDLED_BORDERS_DIR,
    BorderReplacerr,
    NoPosterWritten,
    pick_variant,
)
from backend.util.config import BorderHoliday, BorderReplacerrConfig
from backend.util.database import ChubDB
from backend.util.public_error import failure_text

from tests.conftest import StubLogger


def _make_br():
    """Build a BorderReplacerr without invoking the full ChubModule init."""
    br = BorderReplacerr.__new__(BorderReplacerr)
    br.logger = StubLogger()
    return br


@pytest.mark.parametrize(
    "display_name,expected",
    [
        ("🎄 Christmas", "christmas"),
        ("🎃 Halloween", "halloween"),
        ("🧧 Lunar New Year", "lunarnewyear"),
        ("🏳️‍🌈 Pride", "pride"),
        ("🍀 St. Patrick's Day", "stpatricks"),
        ("👨‍👧‍👦 Father's Day", "fathersday"),
        # Unknown holidays fall back to alphanumeric slug
        ("🦅 Eagle Scout Day", "eaglescoutday"),
        # Empty / falsy
        ("", None),
        (None, None),
    ],
)
def test_holiday_folder_mapping(display_name, expected):
    br = _make_br()
    assert br._holiday_folder(display_name) == expected


def test_resolve_border_paths_prefers_user_dir(tmp_path, monkeypatch):
    """When both user and bundled files exist, user dir wins."""
    user_root = tmp_path / "config"
    monkeypatch.setenv("CONFIG_DIR", str(user_root))
    monkeypatch.setenv("DOCKER_ENV", "true")

    user_dir = user_root / "borders" / "christmas"
    user_dir.mkdir(parents=True)
    user_file = user_dir / "v1.png"
    Image.new("RGBA", (1000, 1500), (0, 0, 0, 0)).save(user_file)

    br = _make_br()
    resolved = br._resolve_border_paths("🎄 Christmas", ["v1"])
    assert resolved == [str(user_file)]


def test_resolve_border_paths_drops_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("DOCKER_ENV", "true")

    br = _make_br()
    resolved = br._resolve_border_paths("🎄 Christmas", ["does-not-exist"])
    assert resolved == []
    # A warning should have been logged so the user can debug.
    assert any("does-not-exist" in msg for msg in br.logger.messages["warning"])


def test_resolve_border_paths_handles_unknown_holiday(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("DOCKER_ENV", "true")

    br = _make_br()
    # Unknown holiday has no bundled folder — should silently return []
    # rather than blow up.
    assert br._resolve_border_paths("🦅 Eagle Scout Day", ["v1"]) == []


def test_replace_borders_with_image_composites(tmp_path):
    """Smoke-test the alpha-composite path with a synthetic border."""
    # Fake poster: solid red 2000×3000 (will get resized to 1000×1500)
    poster_path = tmp_path / "poster.jpg"
    Image.new("RGB", (2000, 3000), (255, 0, 0)).save(poster_path, "JPEG")

    # Fake border: 1000×1500, opaque blue ring with transparent center
    border_path = tmp_path / "border.png"
    border = Image.new("RGBA", (1000, 1500), (0, 0, 255, 255))
    # Punch out the inner (60, 60)→(940, 1440) rectangle to transparent
    for y in range(60, 1440):
        for x in range(60, 940):
            border.putpixel((x, y), (0, 0, 0, 0))
    border.save(border_path, "PNG")

    out_path = tmp_path / "out.jpg"
    br = _make_br()
    assert br.replace_borders_with_image(
        str(poster_path), str(out_path), str(border_path)
    )
    assert out_path.exists()

    # Verify a corner pixel is blue (border opacity) and the center is red
    # (poster shows through). JPEG is lossy so allow a small per-channel
    # tolerance.
    def _close(actual, expected, tol=5):
        return all(abs(a - e) <= tol for a, e in zip(actual, expected))

    with Image.open(out_path) as result:
        result = result.convert("RGB")
        assert result.size == (1000, 1500)
        assert _close(result.getpixel((10, 10)), (0, 0, 255))
        assert _close(result.getpixel((500, 750)), (255, 0, 0))


def test_replace_borders_with_image_square_target(tmp_path):
    """Album covers are 1:1 — passing target_size=(1000,1000) yields a square
    output rather than the portrait default."""
    poster_path = tmp_path / "cover.jpg"
    Image.new("RGB", (1500, 1500), (0, 255, 0)).save(poster_path, "JPEG")
    border_path = tmp_path / "border.png"
    Image.new("RGBA", (1000, 1000), (0, 0, 0, 0)).save(border_path, "PNG")

    out_path = tmp_path / "out.jpg"
    br = _make_br()
    assert br.replace_borders_with_image(
        str(poster_path), str(out_path), str(border_path), (1000, 1000)
    )
    with Image.open(out_path) as result:
        assert result.size == (1000, 1000)


def test_remove_borders_square_target(tmp_path):
    """remove_borders honours a square target_size for album covers."""
    src = tmp_path / "cover.jpg"
    Image.new("RGB", (1100, 1100), (10, 20, 30)).save(src, "JPEG")
    out_path = tmp_path / "out.jpg"
    br = _make_br()
    assert br.remove_borders(str(src), str(out_path), 25, (1000, 1000))
    with Image.open(out_path) as result:
        assert result.size == (1000, 1000)


def _edged_poster(path) -> None:
    """A dark 1000x1500 poster inside a 26 px white edge."""
    image = Image.new("RGB", (1000, 1500), (255, 255, 255))
    image.paste((10, 20, 30), (26, 26, 974, 1474))
    image.save(path, "PNG")


def _shade(rgb) -> str:
    r, g, b = rgb
    if min(rgb) > 200:
        return "white"
    if r > 200 and max(g, b) < 80:
        return "red"
    if g > 200 and max(r, b) < 80:
        return "green"
    return "poster" if max(rgb) < 80 else "blend"


@pytest.mark.parametrize(
    "width, shades",
    [
        (10, ["red", "poster", "poster"]),
        (26, ["red", "red", "poster"]),
        (0, ["white", "white", "poster"]),
    ],
    ids=["thin", "edge-wide", "zero"],
)
def test_a_colour_border_replaces_the_whole_white_edge(tmp_path, width, shades):
    src, out = tmp_path / "src.png", tmp_path / "out.png"
    _edged_poster(src)
    wrote = _make_br().replace_borders(str(src), str(out), (255, 0, 0), width)
    edges = {
        "left": [(d, 750) for d in (4, 18, 40)],
        "right": [(999 - d, 750) for d in (4, 18, 40)],
        "top": [(500, d) for d in (4, 18, 40)],
        "bottom": [(500, 1499 - d) for d in (4, 18, 40)],
    }
    seen = {e: [_shade(_pixel(out, p)) for p in points] for e, points in edges.items()}
    assert (wrote, seen) == (True, dict.fromkeys(edges, shades))


@pytest.mark.parametrize(
    "width, shades",
    [(10, ["poster", "poster"]), (0, ["white", "poster"])],
    ids=["thin", "zero"],
)
def test_removing_a_border_crops_the_whole_white_edge(tmp_path, width, shades):
    src, out = tmp_path / "src.png", tmp_path / "out.png"
    _edged_poster(src)
    wrote = _make_br().remove_borders(str(src), str(out), width)
    assert (wrote, [_shade(_pixel(out, (x, 750))) for x in (4, 40)]) == (True, shades)


def test_a_thin_colour_border_keeps_the_artwork_in_proportion(tmp_path):
    src, out = tmp_path / "src.png", tmp_path / "out.png"
    _edged_poster(src)
    with Image.open(src) as img:
        img.paste((250, 250, 250), (200, 450, 800, 1050))
        img.save(src)
    wrote = _make_br().replace_borders(str(src), str(out), (255, 0, 0), 10)
    assert wrote
    with Image.open(out) as img:
        rgb = img.convert("RGB")
        across = sum(min(rgb.getpixel((x, 750))) > 200 for x in range(rgb.width))
        down = sum(min(rgb.getpixel((500, y))) > 200 for y in range(rgb.height))
    assert abs(across - down) <= 1, (across, down)


def test_bundled_borders_dir_exists():
    """Sanity-check that the bundled asset tree shipped with the module."""
    assert _BUNDLED_BORDERS_DIR.is_dir()
    holidays = {p.name for p in _BUNDLED_BORDERS_DIR.iterdir() if p.is_dir()}
    # Spot-check a handful — full inventory is enforced by the rasterize
    # script + Dockerfile, not the test.
    assert {"christmas", "halloween", "pride"}.issubset(holidays)


# ---- skip-gate primitives (#12) ------------------------------------------


def test_save_if_changed_writes_then_skips_identical(tmp_path):
    """First save writes; an identical re-save is skipped via content compare
    (shallow=False), and no temp files are left behind in the dest dir."""
    br = _make_br()
    dest = tmp_path / "media" / "poster.jpg"
    img = Image.new("RGB", (10, 15), (1, 2, 3))

    assert br._save_if_changed(img, str(dest)) is True
    assert dest.exists()
    # Identical output -> deterministic JPEG bytes -> skip.
    assert br._save_if_changed(img, str(dest)) is False
    # Different output -> rewrite.
    assert br._save_if_changed(Image.new("RGB", (10, 15), (9, 9, 9)), str(dest)) is True

    leftovers = [p.name for p in dest.parent.iterdir() if p.name.startswith(".border-")]
    assert leftovers == []


def test_file_digest_and_safe_stat(tmp_path):
    a = tmp_path / "a.png"
    Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(a)
    d1 = BorderReplacerr._file_digest(str(a))
    assert d1 and BorderReplacerr._file_digest(str(a)) == d1  # stable
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(a)
    assert BorderReplacerr._file_digest(str(a)) != d1  # content-sensitive
    assert BorderReplacerr._file_digest(str(tmp_path / "missing.png")) == ""
    assert BorderReplacerr._safe_stat(str(a)) is not None
    assert BorderReplacerr._safe_stat(str(tmp_path / "missing.png")) is None


def test_border_state_roundtrip_and_upsert(tmp_path):
    from backend.util.database.border_state import BorderState

    bs = BorderState(logger=StubLogger(), db_path=str(tmp_path / "t.db"))
    n = bs.bulk_record(
        [
            {
                "renamed_file": "/m/a.jpg",
                "source_mtime": 1.5,
                "source_size": 10,
                "output_mtime": 3.5,
                "output_size": 30,
                "variant_sig": "color:8:(255, 0, 0)",
                "updated_at": "t0",
            },
            {
                "renamed_file": "/m/b.jpg",
                "source_mtime": 2.0,
                "source_size": 20,
                "output_mtime": 4.0,
                "output_size": 40,
                "variant_sig": "remove:8",
                "updated_at": "t0",
            },
        ]
    )
    assert n == 2
    m = bs.get_all_map()
    assert set(m) == {"/m/a.jpg", "/m/b.jpg"}
    assert m["/m/a.jpg"] == {
        "source_mtime": 1.5,
        "source_size": 10,
        "output_mtime": 3.5,
        "output_size": 30,
        "variant_sig": "color:8:(255, 0, 0)",
    }

    # PK conflict updates in place.
    bs.bulk_record(
        [
            {
                "renamed_file": "/m/a.jpg",
                "source_mtime": 9.0,
                "source_size": 99,
                "output_mtime": 8.0,
                "output_size": 88,
                "variant_sig": "x",
                "updated_at": "t1",
            }
        ]
    )
    m2 = bs.get_all_map()
    assert m2["/m/a.jpg"] == {
        "source_mtime": 9.0,
        "source_size": 99,
        "output_mtime": 8.0,
        "output_size": 88,
        "variant_sig": "x",
    }

    bs.clear()
    assert bs.get_all_map() == {}


# ---- full-library asset collection -----------------------------------------


class _StubTable:
    """Stands in for db.media / db.collection with get_all() and get_by_id()."""

    def __init__(self, rows):
        self._rows = rows

    def get_all(self):
        return self._rows

    def get_by_id(self, row_id):
        return next((r for r in self._rows if r.get("id") == row_id), None)


class _StubDB:
    def __init__(self, media=None, collections=None):
        self.media = _StubTable(media or [])
        self.collection = _StubTable(collections or [])


def _make_br_with_config(exclusion_list=None, ignore_folders=None):
    br = _make_br()
    br.config = SimpleNamespace(
        exclusion_list=exclusion_list or [],
        ignore_folders=ignore_folders or [],
    )
    return br


def test_collect_matched_assets_includes_moved_and_collections(tmp_path):
    """The full pass must include matched posters that are ALREADY MOVED
    (renamed_file exists on disk) and matched collections — the exact set
    get_matched_assets() drops. This is the core regression guard."""
    moved_dest = tmp_path / "Movie (2020)" / "poster.jpg"
    moved_dest.parent.mkdir(parents=True)
    moved_dest.write_bytes(b"already-moved")

    media = [
        {
            "title": "Moved Movie",
            "folder": "Movie (2020)",
            "matched": 1,
            "original_file": str(tmp_path / "src" / "movie.jpg"),
            "renamed_file": str(moved_dest),  # exists on disk == "moved"
        },
        {"title": "Unmatched", "folder": "x", "matched": 0},
    ]
    collections = [
        {
            "title": "My Collection",
            "folder": "",
            "matched": 1,
            "original_file": str(tmp_path / "src" / "coll.jpg"),
            "renamed_file": str(tmp_path / "dest" / "My Collection.jpg"),
        }
    ]

    br = _make_br_with_config()
    assets, excluded = br._collect_matched_assets(_StubDB(media, collections))

    titles = {a["title"] for a in assets}
    assert titles == {
        "Moved Movie",
        "My Collection",
    }  # moved + collection in; unmatched out
    assert excluded == []


def test_collect_matched_assets_applies_exclusion_and_ignore_filters():
    media = [
        {"title": "Keep", "folder": "keepdir", "matched": 1},
        {"title": "ByTitle", "folder": "okdir", "matched": 1},
        {"title": "ByFolder", "folder": "skipdir", "matched": 1},
    ]
    br = _make_br_with_config(exclusion_list=["Bytítle"], ignore_folders=["skipdir"])
    assets, excluded = br._collect_matched_assets(_StubDB(media, []))
    assert [a["title"] for a in assets] == ["Keep"]
    assert [a["title"] for a in excluded] == ["ByTitle", "ByFolder"]


# ---- selection rule: full-library vs manifest subset -----------------------


@pytest.mark.parametrize(
    "manifest,process_all,reset_all,expected",
    [
        ({"media_cache": [1]}, False, False, False),  # webhook/adhoc subset
        ({"media_cache": [1]}, True, False, True),  # renamerr full run
        ({"media_cache": [1]}, False, True, True),  # holiday transition
        (None, False, False, True),  # standalone run (no manifest)
    ],
)
def test_should_process_all(manifest, process_all, reset_all, expected):
    assert (
        BorderReplacerr._should_process_all(manifest, process_all, reset_all)
        is expected
    )


# ---- poster_renamerr wiring ------------------------------------------------


def test_renamerr_run_border_replacerr_forwards_process_all(monkeypatch):
    """poster_renamerr.run_border_replacerr must forward process_all into
    BorderReplacerr.run so a full renamerr run sweeps the whole library."""
    from backend.modules import border_replacerr as border_mod
    from backend.modules.poster_renamerr import PosterRenamerr

    captured = {}

    class _FakeBorder:
        def __init__(self, logger=None):
            pass

        def set_job_context(self, *a, **k):
            pass

        def set_progress_window(self, *a, **k):
            pass

        def run(self, manifest=None, process_all=False, manifest_only=False):
            captured["manifest"] = manifest
            captured["process_all"] = process_all
            captured["manifest_only"] = manifest_only

    monkeypatch.setattr(border_mod, "BorderReplacerr", _FakeBorder)

    renamer = PosterRenamerr.__new__(PosterRenamerr)
    renamer.logger = StubLogger()

    manifest = {"media_cache": [1, 2], "collections_cache": []}
    renamer.run_border_replacerr(manifest, process_all=True)

    assert captured["process_all"] is True
    assert captured["manifest"] == manifest
    assert captured["manifest_only"] is False

    # plex apply path: manifest_only forwards too (hard-restricts the sweep).
    renamer.run_border_replacerr(manifest, process_all=False, manifest_only=True)
    assert captured["process_all"] is False
    assert captured["manifest_only"] is True


# ---- end-to-end: full pass borders all, second pass re-encodes nothing -----


def test_full_pass_borders_all_then_skips_unchanged(tmp_path, monkeypatch):
    from backend.modules import border_replacerr as border_mod
    from backend.util.database.border_state import BorderState

    # Real source posters on disk (1000x1500 so border ops are cheap/no-resize).
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()

    rows = []
    for name in ("alpha", "beta"):
        src = src_dir / f"{name}.jpg"
        Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
        rows.append(
            {
                "title": name,
                "folder": name,
                "matched": 1,
                "original_file": str(src),
                "renamed_file": str(dest_dir / f"{name}.jpg"),
            }
        )

    border_state = BorderState(logger=StubLogger(), db_path=str(tmp_path / "b.db"))

    class _FakeDB:
        def __init__(self):
            self.media = _StubTable(rows)
            self.collection = _StubTable([])
            self.holiday = SimpleNamespace(
                get_status=lambda: {"last_active_holiday": None},
                set_status=lambda *a, **k: None,
            )
            self.border = border_state

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(border_mod, "ChubDB", lambda *a, **k: _FakeDB())
    # Notifications are irrelevant here; stub them so the run never touches one.
    monkeypatch.setattr(
        border_mod,
        "NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=lambda *a, **k: None),
    )

    br = _make_br()
    br.full_config = SimpleNamespace()
    br.config = BorderReplacerrConfig(
        log_level="info",
        holidays=[],
        border_colors=["#FF0000"],  # color mode
        exclusion_list=[],
        ignore_folders=[],
        dry_run=False,
        border_width=26,
        border_workers=1,  # deterministic, single-threaded
    )

    # Count actual border encodes so we can prove the gate skips the 2nd pass.
    real_replace = BorderReplacerr.replace_borders.__get__(br, BorderReplacerr)
    calls = {"n": 0}

    def _counting_replace(*a, **k):
        calls["n"] += 1
        return real_replace(*a, **k)

    br.replace_borders = _counting_replace

    # First full pass: every asset is bordered and written.
    br.run(process_all=True)
    assert calls["n"] == 2
    dest_alpha = dest_dir / "alpha.jpg"
    dest_beta = dest_dir / "beta.jpg"
    assert dest_alpha.exists() and dest_beta.exists()
    first_bytes = (dest_alpha.read_bytes(), dest_beta.read_bytes())

    # Second identical full pass: gate skips both -> no re-encode, no rewrite.
    calls["n"] = 0
    br.run(process_all=True)
    assert calls["n"] == 0  # the skip-gate prevented any encode
    assert (dest_alpha.read_bytes(), dest_beta.read_bytes()) == first_bytes


def test_full_pass_skips_poster_with_missing_source(tmp_path, monkeypatch):
    """A matched poster whose source file is gone from disk must be counted
    as 'skipped' (no encode attempt, no dest written), not run through the
    encoder and tallied as 'failed'."""
    from backend.modules import border_replacerr as border_mod
    from backend.util.database.border_state import BorderState

    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()
    row = {
        "title": "ghost",
        "folder": "ghost",
        "matched": 1,
        "original_file": str(tmp_path / "src" / "ghost.jpg"),  # never created
        "renamed_file": str(dest_dir / "ghost.jpg"),
    }
    border_state = BorderState(logger=StubLogger(), db_path=str(tmp_path / "b.db"))

    class _FakeDB:
        def __init__(self):
            self.media = _StubTable([row])
            self.collection = _StubTable([])
            self.holiday = SimpleNamespace(
                get_status=lambda: {"last_active_holiday": None},
                set_status=lambda *a, **k: None,
            )
            self.border = border_state

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(border_mod, "ChubDB", lambda *a, **k: _FakeDB())
    monkeypatch.setattr(
        border_mod,
        "NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=lambda *a, **k: None),
    )

    br = _make_br()
    br.full_config = SimpleNamespace()
    br.config = BorderReplacerrConfig(
        log_level="info",
        holidays=[],
        border_colors=["#FF0000"],
        exclusion_list=[],
        ignore_folders=[],
        dry_run=False,
        border_width=26,
        border_workers=1,
    )

    calls = {"n": 0}
    real_replace = BorderReplacerr.replace_borders.__get__(br, BorderReplacerr)

    def _counting(*a, **k):
        calls["n"] += 1
        return real_replace(*a, **k)

    br.replace_borders = _counting

    br.run(process_all=True)
    assert calls["n"] == 0  # missing source -> skipped before any encode
    assert not (dest_dir / "ghost.jpg").exists()


def test_subset_pass_only_borders_manifest_items(tmp_path, monkeypatch):
    """With process_all=False and a manifest, only manifest items are
    bordered; a matched, already-moved poster NOT in the manifest is left
    untouched (webhook/adhoc stays subset-only)."""
    from backend.modules import border_replacerr as border_mod
    from backend.util.database.border_state import BorderState

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()

    def _mkrow(id_, name):
        src = src_dir / f"{name}.jpg"
        Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
        return {
            "id": id_,
            "title": name,
            "folder": name,
            "matched": 1,
            "original_file": str(src),
            "renamed_file": str(dest_dir / f"{name}.jpg"),
        }

    in_manifest = _mkrow(1, "inman")
    out_manifest = _mkrow(2, "outman")
    by_id = {1: in_manifest, 2: out_manifest}
    border_state = BorderState(logger=StubLogger(), db_path=str(tmp_path / "b.db"))

    class _MediaTable:
        def get_by_id(self, i):
            return by_id.get(i)

        def get_all(self):
            return [in_manifest, out_manifest]

    class _CollTable:
        def get_by_id(self, i):
            return None

        def get_all(self):
            return []

    class _FakeDB:
        def __init__(self):
            self.media = _MediaTable()
            self.collection = _CollTable()
            self.holiday = SimpleNamespace(
                get_status=lambda: {"last_active_holiday": None},
                set_status=lambda *a, **k: None,
            )
            self.border = border_state

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(border_mod, "ChubDB", lambda *a, **k: _FakeDB())
    monkeypatch.setattr(
        border_mod,
        "NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=lambda *a, **k: None),
    )

    br = _make_br()
    br.full_config = SimpleNamespace()
    br.config = BorderReplacerrConfig(
        log_level="info",
        holidays=[],
        border_colors=["#FF0000"],
        exclusion_list=[],
        ignore_folders=[],
        dry_run=False,
        border_width=26,
        border_workers=1,
    )

    manifest = {"media_cache": [1], "collections_cache": []}
    br.run(manifest, process_all=False)

    assert (dest_dir / "inman.jpg").exists()  # manifest item bordered
    assert not (dest_dir / "outman.jpg").exists()  # non-manifest item untouched


def _subset_harness(tmp_path, monkeypatch, exclusion_list=None):
    """Shared setup for manifest-mode runs: two real source posters (ids 1/2),
    a fake DB, notifications stubbed. Returns (br, dest_dir, rows_by_id)."""
    from backend.modules import border_replacerr as border_mod
    from backend.util.database.border_state import BorderState

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()

    def _mkrow(id_, name):
        src = src_dir / f"{name}.jpg"
        Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
        return {
            "id": id_,
            "title": name,
            "folder": name,
            "matched": 1,
            "original_file": str(src),
            "renamed_file": str(dest_dir / f"{name}.jpg"),
        }

    by_id = {1: _mkrow(1, "inman"), 2: _mkrow(2, "outman")}
    border_state = BorderState(logger=StubLogger(), db_path=str(tmp_path / "b.db"))

    class _MediaTable:
        def get_by_id(self, i):
            return by_id.get(i)

        def get_all(self):
            return list(by_id.values())

    class _CollTable:
        def get_by_id(self, i):
            return None

        def get_all(self):
            return []

    class _FakeDB:
        def __init__(self):
            self.media = _MediaTable()
            self.collection = _CollTable()
            self.holiday = SimpleNamespace(
                get_status=lambda: {"last_active_holiday": None},
                set_status=lambda *a, **k: None,
            )
            self.border = border_state

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(border_mod, "ChubDB", lambda *a, **k: _FakeDB())
    monkeypatch.setattr(
        border_mod,
        "NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=lambda *a, **k: None),
    )

    br = _make_br()
    br.full_config = SimpleNamespace()
    br.config = BorderReplacerrConfig(
        log_level="info",
        holidays=[],
        border_colors=["#FF0000"],
        exclusion_list=exclusion_list or [],
        ignore_folders=[],
        dry_run=False,
        border_width=26,
        border_workers=1,
    )
    return br, dest_dir, by_id


def test_manifest_only_overrides_full_library_triggers(tmp_path, monkeypatch):
    """manifest_only must beat process_all (and any full-library trigger): on
    the plex apply path staged files are transient, so a full sweep would
    re-encode skipped posters into dead temp paths from prior runs. Only the
    manifest item may be written."""
    br, dest_dir, _ = _subset_harness(tmp_path, monkeypatch)

    manifest = {"media_cache": [1], "collections_cache": []}
    br.run(manifest, process_all=True, manifest_only=True)

    assert (dest_dir / "inman.jpg").exists()  # manifest item bordered
    assert not (dest_dir / "outman.jpg").exists()  # full sweep suppressed


def test_excluded_manifest_asset_staged_unbordered(tmp_path, monkeypatch, umask_022):
    """A border-EXCLUDED manifest asset must still get its raw source staged
    at renamed_file (exclusion means no border, not no poster) — otherwise the
    plex uploader finds nothing to read and fails it on every run."""
    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman"]
    )

    os.chmod(by_id[1]["original_file"], 0o600)
    manifest = {"media_cache": [1], "collections_cache": []}
    br.run(manifest, process_all=False)

    dest = dest_dir / "inman.jpg"
    assert dest.exists()
    # Exact source bytes — copied, not bordered.
    with open(by_id[1]["original_file"], "rb") as f:
        src_bytes = f.read()
    assert dest.read_bytes() == src_bytes
    assert oct(dest.stat().st_mode & 0o777) == oct(0o644), "a new file's mode, not the source's"


def test_excluded_asset_staged_as_a_link_becomes_a_file(tmp_path, monkeypatch):
    br, dest_dir, by_id = _subset_harness(tmp_path, monkeypatch, exclusion_list=["inman"])
    src = Path(by_id[1]["original_file"])
    dest = dest_dir / "inman.jpg"
    dest.symlink_to(src)
    src_bytes = src.read_bytes()
    br.run({"media_cache": [1], "collections_cache": []}, process_all=False)
    assert (dest.is_symlink(), dest.read_bytes(), src.read_bytes()) == (
        False,
        src_bytes,
        src_bytes,
    )


def test_a_bordered_poster_a_link_replaced_is_bordered_again(tmp_path, monkeypatch):
    br, dest_dir, by_id = _subset_harness(tmp_path, monkeypatch)
    manifest = {"media_cache": [1], "collections_cache": []}
    br.run(manifest, process_all=False)
    dest = dest_dir / "inman.jpg"
    bordered = dest.read_bytes()
    dest.unlink()
    dest.symlink_to(by_id[1]["original_file"])
    br.run(manifest, process_all=False)
    assert (dest.is_symlink(), dest.read_bytes() == bordered) == (False, True)


@pytest.mark.parametrize("moved", [False, True], ids=["copied", "moved"])
def test_a_link_to_the_bordered_bytes_is_replaced_by_a_file(tmp_path, monkeypatch, moved):
    br, dest_dir, by_id = _subset_harness(tmp_path, monkeypatch)
    manifest = {"media_cache": [1], "collections_cache": []}
    br.run(manifest, process_all=False)
    dest = dest_dir / "inman.jpg"
    twin = tmp_path / "twin.jpg"
    bordered = dest.read_bytes()
    if moved:
        dest.rename(twin)
    else:
        twin.write_bytes(bordered)
        dest.unlink()
    dest.symlink_to(twin)
    br.run(manifest, process_all=False)
    assert (dest.is_symlink(), dest.read_bytes(), twin.read_bytes()) == (
        False,
        bordered,
        bordered,
    )


def test_a_second_refresh_does_not_delete_the_first_runs_previews(
    tmp_path, monkeypatch
):
    """Two concurrent /preview POSTs: neither may remove the other's composites."""
    from backend.api import border_replacerr as api

    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path)
    first_run = tmp_path / "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6.jpg"
    first_run.write_bytes(b"composite")

    # Run B starts while run A's client still holds its tokens.
    api._prune_previews()

    assert first_run.exists(), "a concurrent refresh deleted the other run's preview"


def test_stale_previews_are_still_pruned(tmp_path, monkeypatch):
    """Pruning must still bound the directory, or /tmp grows without limit."""
    import os
    import time

    from backend.api import border_replacerr as api

    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path)
    stale = tmp_path / "ffffffffffffffffffffffffffffffff.jpg"
    stale.write_bytes(b"old")
    old = time.time() - api.PREVIEW_TTL_SECONDS - 60
    os.utime(stale, (old, old))

    fresh = tmp_path / "00000000000000000000000000000000.jpg"
    fresh.write_bytes(b"new")

    api._prune_previews()

    assert not stale.exists(), "a preview past the TTL was not pruned"
    assert fresh.exists(), "a fresh preview was pruned"


def test_prune_refuses_a_symlinked_preview_dir(tmp_path, monkeypatch):
    """A symlinked PREVIEW_DIR must not send the deletes outside it."""
    from backend.api import border_replacerr as api

    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.jpg"
    victim.write_bytes(b"do not delete")
    import os
    import time

    old = time.time() - api.PREVIEW_TTL_SECONDS - 60
    os.utime(victim, (old, old))

    link = tmp_path / "preview_link"
    link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(api, "PREVIEW_DIR", link)

    api._prune_previews()

    assert victim.exists(), "a symlinked PREVIEW_DIR let the prune delete outside it"


def test_prune_survives_a_directory_swap_after_validation(tmp_path, monkeypatch):
    """Swapping PREVIEW_DIR mid-prune must not redirect the unlinks."""
    import os
    import time

    from backend.api import border_replacerr as api

    real_dir = tmp_path / "previews"
    real_dir.mkdir()
    stale = real_dir / "cccccccccccccccccccccccccccccccc.jpg"
    stale.write_bytes(b"old")
    old = time.time() - api.PREVIEW_TTL_SECONDS - 60
    os.utime(stale, (old, old))

    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "cccccccccccccccccccccccccccccccc.jpg"
    victim.write_bytes(b"do not delete")
    os.utime(victim, (old, old))

    monkeypatch.setattr(api, "PREVIEW_DIR", real_dir)
    real_listdir = os.listdir

    def swapping(target):
        names = real_listdir(target)
        # The fd is already open; repoint the path underneath it.
        real_dir.rename(tmp_path / "moved")
        real_dir.symlink_to(outside, target_is_directory=True)
        return names

    monkeypatch.setattr(os, "listdir", swapping)
    api._prune_previews()
    monkeypatch.undo()

    moved_dir = tmp_path / "moved"
    assert moved_dir.exists(), "the swap never ran, so this proves nothing"
    assert not (moved_dir / stale.name).exists(), "the stale preview was not pruned"
    assert victim.exists(), (
        "a post-validation swap redirected the unlink outside the dir"
    )


# --- a destination CHUB cannot write ---

_SKIP_AS_ROOT = pytest.mark.skipif(os.getuid() == 0, reason="root writes to a 0o555 folder")


def _colour_run(tmp_path, monkeypatch, renamed_files, source_bytes=None, extra=()):
    """A real colour-mode full pass: one source poster per renamed_file; ``extra`` fields by position."""
    from backend.modules import border_replacerr as border_mod
    from backend.util.database.border_state import BorderState

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    rows = []
    for i, renamed in enumerate(renamed_files):
        src = src_dir / f"{i}.jpg"
        if source_bytes is None:
            Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
        else:
            src.write_bytes(source_bytes)
        rows.append(
            {
                "id": i + 1,
                "title": f"t{i}",
                "folder": f"t{i}",
                "matched": 1,
                "original_file": str(src),
                "renamed_file": str(renamed),
            }
        )
    for row, fields in zip(rows, extra):
        row.update(fields)
    holiday_saves = []

    class _FakeDB:
        def __init__(self):
            self.media = _StubTable(rows)
            self.collection = _StubTable([])
            self.holiday = SimpleNamespace(
                get_status=lambda: {"last_active_holiday": None},
                set_status=lambda *a, **k: holiday_saves.append(a),
            )
            self.border = BorderState(
                logger=StubLogger(), db_path=str(tmp_path / "b.db")
            )

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(border_mod, "ChubDB", lambda *a, **k: _FakeDB())
    monkeypatch.setattr(
        border_mod,
        "NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=lambda *a, **k: None),
    )
    br = _make_br()
    br.full_config = SimpleNamespace()
    br.config = BorderReplacerrConfig(
        log_level="info",
        holidays=[],
        border_colors=["#FF0000"],
        exclusion_list=[],
        ignore_folders=[],
        dry_run=False,
        border_width=26,
        border_workers=1,
    )
    real_replace = BorderReplacerr.replace_borders.__get__(br, BorderReplacerr)
    encodes = []
    br.replace_borders = lambda *a, **k: encodes.append(a) or real_replace(*a, **k)
    return br, encodes, holiday_saves


def _refusal(folder) -> str:
    st = os.stat(folder)
    return (
        f"Cannot create files in {folder}: Permission denied (CHUB runs as "
        f"{os.getuid()}:{os.getgid()}; the folder is owned by {st.st_uid}:{st.st_gid}, "
        "dr-xr-xr-x). Check the volume's host path, and that the folder's owner "
        "matches PUID/PGID."
    )


@_SKIP_AS_ROOT
def test_unwritable_destination_is_named_once_and_fails_the_job(tmp_path, monkeypatch):
    kometa = tmp_path / "kometa"
    kometa.mkdir()
    renamed = [
        kometa / "Hannibal (2013)" / "poster.jpg",
        kometa / "Hannibal (2013)" / "Season01.jpg",
        kometa / "Lisey's Story (2021)" / "poster.jpg",
    ]
    br, encodes, holiday_saves = _colour_run(tmp_path, monkeypatch, renamed)
    kometa.chmod(0o555)
    try:
        with pytest.raises(NoPosterWritten) as raised:
            br.run(process_all=True)
        refusal = _refusal(kometa)
    finally:
        kometa.chmod(0o755)

    assert br.logger.messages["error"] == [
        f"{refusal} Skipped 3 poster(s) that go there.",
        "Border replacerr failed: all 3 poster(s) it tried failed, 0 skipped — "
        "see the ERROR lines above.",
    ]
    assert "   → 3 processed, 0 replaced, 0 removed, 0 skipped, 3 failed" in (
        br.logger.messages["info"]
    )
    assert encodes == [], "a poster was decoded for a folder that cannot take it"
    assert failure_text("Module border_replacerr", raised.value) == (
        "Module border_replacerr failed: permission denied — see the server log"
    )
    assert holiday_saves == [], "a run that wrote nothing recorded the holiday"
    assert list(kometa.iterdir()) == []


@_SKIP_AS_ROOT
def test_one_unwritable_folder_fails_only_its_posters(tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    locked = dest / "locked"
    locked.mkdir(parents=True)
    renamed = [dest / "open" / "poster.jpg", locked / "poster.jpg"]
    br, encodes, holiday_saves = _colour_run(tmp_path, monkeypatch, renamed)
    locked.chmod(0o555)
    try:
        counts = br.run(process_all=True)
        refusal = _refusal(locked)
    finally:
        locked.chmod(0o755)

    assert br.logger.messages["error"] == [
        f"{refusal} Skipped 1 poster(s) that go there."
    ]
    assert br.logger.messages["warning"] == [
        "Border replacerr finished with errors: 1 of 2 poster(s) it tried failed, "
        "1 replaced, 0 skipped — see the ERROR lines above."
    ]
    assert len(encodes) == 1
    assert (dest / "open" / "poster.jpg").exists()
    assert not (locked / "poster.jpg").exists()
    assert counts["failed_files"] == [str(locked / "poster.jpg")]
    assert len(holiday_saves) == 1


def test_every_composite_failing_is_an_error_but_not_a_failed_job(tmp_path, monkeypatch):
    """Bad images are the posters' fault, not the destination's: report them, keep the job."""
    dest = tmp_path / "dest"
    renamed = [dest / "a" / "poster.jpg", dest / "b" / "poster.jpg"]
    br, encodes, holiday_saves = _colour_run(
        tmp_path, monkeypatch, renamed, source_bytes=b"not a jpeg"
    )

    br.run(process_all=True)

    assert len(encodes) == 2
    assert br.logger.messages["error"][-1] == (
        "Border replacerr failed: all 2 poster(s) it tried failed, 0 skipped — "
        "see the ERROR lines above."
    )
    assert len(holiday_saves) == 1


def test_a_destination_refusing_every_write_fails_the_job(tmp_path, monkeypatch):
    """A destination that passes the folder check, then refuses each poster (a disk filling mid-run)."""
    dest = tmp_path / "dest"
    renamed = [dest / f / "poster.jpg" for f in ("a", "b", "c")]
    br, encodes, holiday_saves = _colour_run(tmp_path, monkeypatch, renamed)

    def _refuse(self, fp, *a, **k):
        if os.path.basename(os.path.dirname(fp)) == "c":
            raise OSError(errno.EROFS, "Read-only file system")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Image.Image, "save", _refuse)
    with pytest.raises(NoPosterWritten) as raised:
        br.run(process_all=True)

    assert br.logger.messages["error"] == [
        f"Cannot write {renamed[0]}: No space left on device. The disk is full; free "
        "some space on it. 2 poster(s) failed this way.",
        f"Cannot write {renamed[2]}: Read-only file system. The folder is on a read-only "
        "mount: set the volume to read/write, or check the disk if it went read-only on "
        "errors. 1 poster(s) failed this way.",
        "Border replacerr failed: all 3 poster(s) it tried failed, 0 skipped — "
        "see the ERROR lines above.",
    ]
    assert len(encodes) == 3
    assert failure_text("Module border_replacerr", raised.value) == (
        "Module border_replacerr failed: disk full — see the server log"
    )
    assert holiday_saves == [], "a run that wrote nothing recorded the holiday"
    assert [p for p in dest.rglob("*") if p.is_file()] == [], "a temp file was left"


_OWNER = "Check the volume's host path, and that the folder's owner matches PUID/PGID."


@_SKIP_AS_ROOT
def test_an_excluded_poster_its_destination_refuses_fails_the_job(
    tmp_path, monkeypatch
):
    br, dest_dir, _ = _subset_harness(tmp_path, monkeypatch, exclusion_list=["inman"])
    dest_dir.chmod(0o555)
    try:
        with pytest.raises(NoPosterWritten) as raised:
            br.run({"media_cache": [1], "collections_cache": []}, process_all=False)
    finally:
        dest_dir.chmod(0o755)
    assert br.logger.messages["error"] == [
        f"Cannot write {dest_dir / 'inman.jpg'}: Permission denied. {_OWNER} "
        "1 poster(s) failed this way.",
        "Border replacerr failed: all 1 poster(s) it tried failed, 0 skipped — "
        "see the ERROR lines above.",
    ]
    assert failure_text("Module border_replacerr", raised.value) == (
        "Module border_replacerr failed: permission denied — see the server log"
    )
    assert list(dest_dir.iterdir()) == []


def test_an_excluded_poster_with_a_file_where_its_folder_goes_fails_the_job(
    tmp_path, monkeypatch
):
    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman"]
    )
    blocker = dest_dir / "Collections"
    blocker.write_bytes(b"not a folder")
    by_id[1]["renamed_file"] = str(blocker / "inman.jpg")
    with pytest.raises(NoPosterWritten):
        br.run({"media_cache": [1], "collections_cache": []}, process_all=False)
    assert br.logger.messages["error"] == [
        f"Cannot write {blocker / 'inman.jpg'}: File exists. Check the volume's host "
        "path, and that its disk or mount is working. 1 poster(s) failed this way.",
        "Border replacerr failed: all 1 poster(s) it tried failed, 0 skipped — "
        "see the ERROR lines above.",
    ]
    assert blocker.read_bytes() == b"not a folder"


@_SKIP_AS_ROOT
@pytest.mark.parametrize("full", [False, True], ids=["manifest", "full-library"])
def test_an_excluded_poster_refused_beside_a_bordered_one_is_counted(
    tmp_path, monkeypatch, full
):
    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman"]
    )
    locked = dest_dir / "locked"
    locked.mkdir()
    by_id[1]["renamed_file"] = str(locked / "inman.jpg")
    manifest = {"media_cache": [1, 2], "collections_cache": []}
    locked.chmod(0o555)
    try:
        counts = br.run(None if full else manifest, process_all=full)
    finally:
        locked.chmod(0o755)
    assert br.logger.messages["error"] == [
        f"Cannot write {locked / 'inman.jpg'}: Permission denied. {_OWNER} "
        "1 poster(s) failed this way."
    ]
    assert br.logger.messages["warning"] == [
        "Border replacerr finished with errors: 1 of 2 poster(s) it tried failed, "
        "1 replaced, 0 skipped — see the ERROR lines above."
    ]
    assert (counts["failed"], counts["replaced"]) == (1, 1)
    assert counts["failed_files"] == [str(locked / "inman.jpg")]
    assert [p.name for p in dest_dir.rglob("*.jpg")] == ["outman.jpg"]


@_SKIP_AS_ROOT
def test_an_excluded_poster_whose_source_cannot_be_read_is_an_error_not_a_failed_job(
    tmp_path, monkeypatch
):
    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman"]
    )
    src = by_id[1]["original_file"]
    mode = os.stat(src).st_mode
    os.chmod(src, 0)
    try:
        counts = br.run({"media_cache": [1], "collections_cache": []})
    finally:
        os.chmod(src, mode)
    assert br.logger.messages["error"] == [
        "Could not stage excluded asset 'inman': "
        f"[Errno 13] Permission denied: '{src}'",
        "Border replacerr failed: all 1 poster(s) it tried failed, 0 skipped — "
        "see the ERROR lines above.",
    ]
    assert counts["failed"] == 1
    info = br.logger.messages["info"]
    assert "   → 1 processed, 0 replaced, 0 removed, 0 skipped, 1 failed" in info
    assert [m for m in info if m.startswith("Processing")] == []
    assert list(dest_dir.iterdir()) == []


@pytest.mark.parametrize(
    "breakage",
    ["corrupt source", pytest.param("locked folder", marks=_SKIP_AS_ROOT)],
)
def test_one_failure_among_unchanged_posters_keeps_the_job(tmp_path, monkeypatch, breakage):
    """The gate skips unchanged posters, so the one changed poster is all the run tries."""
    dest = tmp_path / "dest"
    renamed = [dest / "a" / "poster.jpg", dest / "b" / "poster.jpg"]
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, renamed)
    br.run(process_all=True)
    assert len(encodes) == 2 and br.logger.messages["error"] == []

    (tmp_path / "src" / "1.jpg").write_bytes(b"not a jpeg, and a new size")
    if breakage == "locked folder":
        (dest / "b").chmod(0o555)
    br.logger = StubLogger()
    try:
        br.run(process_all=True)
    finally:
        (dest / "b").chmod(0o755)

    assert br.logger.messages["warning"] == [
        "Border replacerr finished with errors: 1 of 1 poster(s) it tried failed, "
        "no borders changed, 0 skipped — see the ERROR lines above."
    ]


@_SKIP_AS_ROOT
def test_dry_run_ignores_a_destination_it_cannot_write(tmp_path, monkeypatch):
    """A dry run against a read-only mount is a safe way to try CHUB; it must still pass."""
    kometa = tmp_path / "kometa"
    kometa.mkdir()
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [kometa / "t" / "poster.jpg"])
    br.config.dry_run = True
    kometa.chmod(0o555)
    try:
        br.run(process_all=True)
    finally:
        kometa.chmod(0o755)

    assert br.logger.messages["error"] == []
    assert (
        "Border replacerr completed: 1 processed, 1 replaced, 0 skipped."
        in br.logger.messages["info"]
    )


@pytest.mark.parametrize("restage", ["copy_into_place", "link_into_place"])
def test_a_poster_restaged_unbordered_is_bordered_again(tmp_path, monkeypatch, restage):
    """Borders off restages the raw source over the output; back on, it is bordered again."""
    from backend.util import file_ops

    dest = tmp_path / "kometa" / "poster.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [dest])
    br.run(process_all=True)
    bordered = dest.read_bytes()
    getattr(file_ops, restage)(str(tmp_path / "src" / "0.jpg"), str(dest))
    encodes.clear()
    br.run(process_all=True)
    assert (len(encodes), dest.read_bytes() == bordered) == (1, True)
    br.run(process_all=True)
    assert len(encodes) == 1, "the re-bordered poster was encoded again"


def test_a_row_recorded_before_output_tracking_borders_its_poster_again(
    tmp_path, monkeypatch
):
    """A border_state row from before the output columns cannot vouch for the output."""
    import sqlite3

    from backend.util.file_ops import copy_into_place

    dest = tmp_path / "kometa" / "poster.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [dest])
    source = tmp_path / "src" / "0.jpg"
    dest.parent.mkdir()
    copy_into_place(str(source), str(dest))
    st = source.stat()
    with sqlite3.connect(tmp_path / "b.db") as conn:
        conn.execute(
            "CREATE TABLE border_state (renamed_file TEXT PRIMARY KEY NOT NULL, "
            "source_mtime REAL, source_size INTEGER, variant_sig TEXT, updated_at TEXT)"
        )
        conn.execute(
            "INSERT INTO border_state VALUES (?, ?, ?, ?, ?)",
            (str(dest), st.st_mtime, st.st_size, "color:26:(255, 0, 0)", "t0"),
        )
    conn.close()
    br.run(process_all=True)
    assert (len(encodes), dest.read_bytes() == source.read_bytes()) == (1, False)


def _pixel(path, xy) -> tuple:
    with Image.open(path) as im:
        return im.convert("RGB").getpixel(xy)


def test_a_border_colour_change_borders_the_poster_again(tmp_path, monkeypatch):
    dest = tmp_path / "kometa" / "poster.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [dest])
    br.run(process_all=True)
    br.config.border_colors = ["#00FF00"]
    br.run(process_all=True)
    r, g, _b = _pixel(dest, (5, 750))
    assert (len(encodes), g > 200 and r < 60) == (2, True)


def _band(paths) -> dict:
    return {str(p): _shade(_pixel(p, (5, 750))) for p in paths}


def test_a_new_poster_leaves_the_other_posters_colours_alone(tmp_path, monkeypatch):
    renamed = [tmp_path / "kometa" / t / "poster.jpg" for t in ("a", "b", "c")]
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, renamed)
    br.config.border_colors = ["#FF0000", "#00FF00"]
    new_source, held = tmp_path / "src" / "0.jpg", tmp_path / "held.jpg"
    new_source.rename(held)
    br.run(process_all=True)
    before = _band(renamed[1:])
    held.rename(new_source)
    encodes.clear()
    br.run(process_all=True)
    assert ([a[1] for a in encodes], _band(renamed[1:])) == ([str(renamed[0])], before)


def test_a_poster_a_manifest_run_bordered_keeps_its_colour_in_a_full_pass(
    tmp_path, monkeypatch
):
    renamed = [tmp_path / "kometa" / t / "poster.jpg" for t in ("a", "b")]
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, renamed)
    br.config.border_colors = ["#FF0000", "#00FF00"]
    br.run({"media_cache": [2], "collections_cache": []}, process_all=False)
    before = _band(renamed[1:])
    encodes.clear()
    br.run(process_all=True)
    assert ([a[1] for a in encodes], _band(renamed[1:])) == ([str(renamed[0])], before)


def test_a_poster_staged_to_a_new_folder_keeps_its_colour(tmp_path, monkeypatch):
    """Plex mode stages each run's posters into a new temp folder."""
    from backend.modules import border_replacerr as border_mod

    first = [tmp_path / "stage1" / f"{t}.jpg" for t in "abcdef"]
    br, _encodes, _ = _colour_run(tmp_path, monkeypatch, first)
    br.config.border_colors = ["#FF0000", "#00FF00"]
    manifest = {"media_cache": list(range(1, 7)), "collections_cache": []}
    br.run(manifest, process_all=False, manifest_only=True)
    second = [tmp_path / "stage2" / p.name for p in first]
    rows = border_mod.ChubDB(logger=br.logger).media.get_all()  # _colour_run's fake
    for row, path in zip(rows, second):
        row["renamed_file"] = str(path)
    br.run(manifest, process_all=False, manifest_only=True)
    assert list(_band(second).values()) == list(_band(first).values())


@pytest.mark.parametrize(
    "colours, width, recorded, redone",
    [
        (["#FF0000"], 26, "color:26:(255, 0, 0)", 0),
        ([], 26, "remove:26", 0),
        (["#FF0000"], 10, "color:10:(255, 0, 0)", 1),
        ([], 10, "remove:10", 1),
    ],
    ids=["colour-26", "remove-26", "colour-10", "remove-10"],
)
def test_only_a_border_thinner_than_the_edge_is_redone_after_the_crop_change(
    tmp_path, monkeypatch, colours, width, recorded, redone
):
    """A poster bordered before the 26 px crop is encoded again only below 26."""
    import sqlite3

    dest = tmp_path / "kometa" / "poster.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [dest])
    real_remove = BorderReplacerr.remove_borders.__get__(br, BorderReplacerr)
    br.remove_borders = lambda *a, **k: encodes.append(a) or real_remove(*a, **k)
    br.config.border_colors, br.config.border_width = colours, width
    br.run(process_all=True)
    with sqlite3.connect(tmp_path / "b.db") as conn:
        conn.execute("UPDATE border_state SET variant_sig = ?", (recorded,))
    conn.close()
    encodes.clear()
    br.run(process_all=True)
    assert len(encodes) == redone


def test_the_preview_picks_the_colour_a_run_borders_each_poster_with(
    tmp_path, monkeypatch
):
    from backend.api import border_replacerr as api
    from backend.util.config import load_config

    renamed = [tmp_path / "kometa" / f"t{i}" / "poster.jpg" for i in range(6)]
    br, _encodes, _ = _colour_run(tmp_path, monkeypatch, renamed)
    br.config.border_colors = ["#FF0000", "#00FF00"]
    br.run(process_all=True)
    config = load_config()
    config.border_replacerr.border_colors = ["#FF0000", "#00FF00"]
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")
    rows = [
        {
            "title": f"t{i}",
            "original_file": str(tmp_path / "src" / f"{i}.jpg"),
            "renamed_file": str(p),
        }
        for i, p in enumerate(renamed)
    ]
    sampled = {"movie": rows}
    db = SimpleNamespace(
        media=SimpleNamespace(
            get_matched_with_files=lambda limit, asset_type: sampled.get(asset_type, [])
        ),
        collection=SimpleNamespace(get_matched_with_files=lambda limit: []),
    )

    response = api.generate_preview(6, "default", db, StubLogger())

    previews = json.loads(response.body)["data"]["previews"]
    names = {"#ff0000": "red", "#00ff00": "green"}
    shown = {str(renamed[int(p["title"][1:])]): names[p["color"]] for p in previews}
    assert shown == _band(renamed)


def test_a_poster_gets_the_same_variant_in_every_process():
    """The pick survives a restart: no per-process string hash."""
    keys = [f"/kometa/Movie {i} (2020)/poster.jpg" for i in range(12)]
    variants = ["red", "green", "blue"]
    code = (
        "import sys\n"
        "from backend.modules.border_replacerr import pick_variant\n"
        f"print([pick_variant(k, {variants!r}) for k in sys.argv[1:]])"
    )
    printed = {
        subprocess.run(
            [sys.executable, "-c", code, *keys],
            env={**os.environ, "PYTHONHASHSEED": seed},
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    }
    here = [pick_variant(k, variants) for k in keys]
    assert (printed, set(here)) == ({f"{here}\n"}, set(variants))


@pytest.mark.parametrize("colours, seasons", [(2, 7), (4, 16)])
def test_the_season_posters_of_one_show_use_every_colour(colours, seasons):
    """Paths one digit apart get unrelated picks (crc32 gave Seasons 1-7 one colour)."""
    keys = [f"/posters/Show (2020)/Season{i:02d}.jpg" for i in range(1, seasons + 1)]
    palette = [f"colour {n}" for n in range(colours)]

    assert {pick_variant(k, palette) for k in keys} == set(palette)


@pytest.mark.parametrize(
    "size, keep_mtime",
    [((1000, 1500), False), ((900, 1350), True)],
    ids=["same-size", "same-mtime"],
)
def test_a_replaced_source_is_bordered_again(tmp_path, monkeypatch, size, keep_mtime):
    """A new source is bordered again when only its size or only its mtime differs."""
    dest = tmp_path / "kometa" / "poster.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [dest])
    source = tmp_path / "src" / "0.jpg"
    Image.new("RGB", (1000, 1500), (200, 0, 0)).save(source, "BMP")
    br.run(process_all=True)
    old = source.stat()
    Image.new("RGB", size, (0, 0, 200)).save(source, "BMP")
    mtime = old.st_mtime_ns if keep_mtime else old.st_mtime_ns + 10**10
    os.utime(source, ns=(old.st_atime_ns, mtime))
    assert (source.stat().st_size == old.st_size) == (not keep_mtime)
    br.run(process_all=True)
    r, _g, b = _pixel(dest, (500, 750))
    assert (len(encodes), b > 150 and r < 60) == (2, True)


@pytest.mark.parametrize("same_size", [True, False], ids=["same-size", "same-mtime"])
def test_an_output_changed_since_is_bordered_again(tmp_path, monkeypatch, same_size):
    """A changed output is bordered again when only its size or only its mtime differs."""
    dest = tmp_path / "kometa" / "poster.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [dest])
    br.run(process_all=True)
    bordered, old = dest.read_bytes(), dest.stat()
    dest.write_bytes(bordered[:-1] + b"\0" if same_size else bordered + b"\0")
    mtime = old.st_mtime_ns + 10**10 if same_size else old.st_mtime_ns
    os.utime(dest, ns=(old.st_atime_ns, mtime))
    br.run(process_all=True)
    assert (len(encodes), dest.read_bytes() == bordered) == (2, True)


def test_a_source_replaced_during_the_pass_is_bordered_again(tmp_path, monkeypatch):
    """A source synced in while its poster was being bordered is bordered next run."""
    dest = tmp_path / "kometa" / "poster.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [dest])
    source = tmp_path / "src" / "0.jpg"
    Image.new("RGB", (1000, 1500), (200, 0, 0)).save(source, "BMP")
    encode = br.replace_borders

    def _encode_then_sync(*a, **k):
        result = encode(*a, **k)
        Image.new("RGB", (900, 1350), (0, 0, 200)).save(source, "BMP")
        return result

    br.replace_borders = _encode_then_sync
    br.run(process_all=True)
    br.replace_borders = encode
    br.run(process_all=True)
    r, _g, b = _pixel(dest, (500, 750))
    assert (len(encodes), b > 150 and r < 60) == (2, True)


class _RanAheadPool:
    """A pool whose workers all finish before the loop reads the first result."""

    def __init__(self, max_workers):
        self.max_workers = max_workers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def map(self, fn, items):
        return [fn(item) for item in items]


def test_an_output_replaced_before_its_result_is_read_is_bordered_again(
    tmp_path, monkeypatch
):
    """A restage between a border write and the read of its result is caught next run."""
    from backend.modules import border_replacerr as border_mod
    from backend.util.file_ops import copy_into_place

    first, second = tmp_path / "kometa" / "a.jpg", tmp_path / "kometa" / "b.jpg"
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, [first, second])
    monkeypatch.setattr(border_mod, "ThreadPoolExecutor", _RanAheadPool)
    source = tmp_path / "src" / "0.jpg"
    encode = br.replace_borders

    def _encode_then_restage_first(*a, **k):
        result = encode(*a, **k)
        if a[1] == str(second):
            copy_into_place(str(source), str(first))
        return result

    br.replace_borders = _encode_then_restage_first
    br.run(process_all=True)
    br.replace_borders = encode
    br.run(process_all=True)
    assert (len(encodes), first.read_bytes() == source.read_bytes()) == (3, False)


@_SKIP_AS_ROOT
def test_an_excluded_poster_refused_beside_one_copied_keeps_the_job(
    tmp_path, monkeypatch
):
    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman", "outman"]
    )
    locked = dest_dir / "locked"
    locked.mkdir()
    by_id[1]["renamed_file"] = str(locked / "inman.jpg")
    manifest = {"media_cache": [1, 2], "collections_cache": []}
    locked.chmod(0o555)
    try:
        counts = br.run(manifest)
    finally:
        locked.chmod(0o755)
    assert br.logger.messages["warning"] == [
        "Border replacerr finished with errors: 1 of 2 poster(s) it tried failed, "
        "no borders changed, 0 skipped — see the ERROR lines above."
    ]
    assert (counts["processed"], counts["failed"]) == (2, 1)
    assert [p.name for p in dest_dir.rglob("*.jpg")] == ["outman.jpg"]


@_SKIP_AS_ROOT
def test_an_excluded_poster_refused_beside_one_already_in_place_keeps_the_job(
    tmp_path, monkeypatch
):
    from backend.util.file_ops import copy_into_place

    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman", "outman"]
    )
    locked = dest_dir / "locked"
    locked.mkdir()
    by_id[1]["renamed_file"] = str(locked / "inman.jpg")
    copy_into_place(by_id[2]["original_file"], by_id[2]["renamed_file"])
    locked.chmod(0o555)
    try:
        counts = br.run({"media_cache": [1, 2], "collections_cache": []})
    finally:
        locked.chmod(0o755)
    assert br.logger.messages["warning"] == [
        "Border replacerr finished with errors: 1 of 1 poster(s) it tried failed, "
        "no borders changed, 0 skipped — see the ERROR lines above."
    ]
    assert counts["failed"] == 1


@_SKIP_AS_ROOT
def test_an_excluded_poster_replaces_a_file_chub_cannot_read(tmp_path, monkeypatch):
    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman"]
    )
    src = Path(by_id[1]["original_file"])
    dest = dest_dir / "inman.jpg"
    dest.write_bytes(b"x" * src.stat().st_size)
    dest.chmod(0)
    br.run({"media_cache": [1], "collections_cache": []})
    assert (br.logger.messages["error"], dest.read_bytes() == src.read_bytes()) == (
        [],
        True,
    )


def test_an_excluded_poster_whose_source_goes_mid_copy_is_skipped(
    tmp_path, monkeypatch
):
    from backend.modules import border_replacerr as border_mod

    br, dest_dir, by_id = _subset_harness(
        tmp_path, monkeypatch, exclusion_list=["inman"]
    )
    real_copy = border_mod.copy_into_place

    def _source_synced_away(src, dest, **kw):
        os.remove(src)
        return real_copy(src, dest, **kw)

    monkeypatch.setattr(border_mod, "copy_into_place", _source_synced_away)
    counts = br.run({"media_cache": [1], "collections_cache": []})
    assert (br.logger.messages["error"], counts, list(dest_dir.iterdir())) == (
        [],
        None,
        [],
    )


class _At(datetime):
    target = (2025, 2, 14, 12, 0)

    @classmethod
    def now(cls, tz=None):
        return cls(*cls.target, tzinfo=tz)


_HOLIDAYS = [
    BorderHoliday(name="Frame", schedule="range(01/01-12/31)", colors=["#010101"]),
    BorderHoliday(name="Lunar", schedule="range(01/20-02/20)", colors=["#020202"]),
    BorderHoliday(name="Valentine", schedule="range(02/13-02/15)", colors=["#030303"]),
    BorderHoliday(name="Hearts", schedule="range(02/13-02/15)", colors=["#040404"]),
    BorderHoliday(name="Broken", schedule="range(02/30-oops)", colors=["#050505"]),
    BorderHoliday(name="Christmas", schedule="range(12/01-12/31)", colors=["#060606"]),
    BorderHoliday(name="New Year", schedule="range(12/31-01/01)", colors=["#070707"]),
]


@pytest.mark.parametrize(
    "target, active, colour",
    [
        ((2025, 2, 14, 12, 0), "Valentine", (3, 3, 3)),  # inside Lunar and Frame
        ((2025, 2, 1, 12, 0), "Lunar", (2, 2, 2)),
        ((2025, 7, 1, 12, 0), "Frame", (1, 1, 1)),  # a year-round frame
        ((2025, 12, 31, 12, 0), "New Year", (7, 7, 7)),  # wraps; Christmas is wider
        ((2026, 1, 1, 12, 0), "New Year", (7, 7, 7)),
    ],
)
def test_the_narrowest_active_holiday_window_wins(monkeypatch, target, active, colour):
    from backend.modules import border_replacerr as border_mod

    monkeypatch.setattr(border_mod, "datetime", _At)
    monkeypatch.setattr(_At, "target", target)
    br = _make_br()
    br.config = SimpleNamespace(holidays=_HOLIDAYS, border_colors=["#FFFFFF"])
    db = SimpleNamespace(
        holiday=SimpleNamespace(get_status=lambda: {"last_active_holiday": None})
    )

    status = br.get_holiday_status(db)

    assert (status["active_holiday"], status["border_colors"]) == (active, [colour])
    assert br.logger.messages["warning"] == [
        "Skipping holiday 'Broken': invalid schedule 'range(02/30-oops)' "
        "(invalid literal for int() with base 10: 'oops')"
    ]


def _season_run(tmp_path, monkeypatch, seasons, mode, colours=(), width=None):
    """A real full pass over posters named by season (None = a show poster)."""
    renamed = [
        tmp_path / "kometa" / ("poster.jpg" if s is None else f"Season{s:02d}.jpg")
        for s in seasons
    ]
    seasons_by_row = [{"season_number": s} for s in seasons]
    br, encodes, _ = _colour_run(tmp_path, monkeypatch, renamed, extra=seasons_by_row)
    br.config.season_border_mode = mode
    br.config.season_border_colors = list(colours)
    br.config.season_border_width = width
    return br, encodes, renamed


@pytest.mark.parametrize(
    "mode, colours, season_shade",
    [
        ("inherit", ["#00FF00"], "red"),
        ("remove", ["#00FF00"], "poster"),
        ("colors", ["#00FF00"], "green"),
        ("colors", [], "poster"),
    ],
    ids=["same-as-posters", "no-border", "own-colours", "own-colours-empty"],
)
def test_season_posters_and_specials_get_the_season_border(
    tmp_path, monkeypatch, mode, colours, season_shade
):
    br, _, renamed = _season_run(tmp_path, monkeypatch, [None, 1, 0], mode, colours)
    br.run(process_all=True)
    shades = [_shade(_pixel(p, (5, 750))) for p in renamed]
    assert shades == ["red", season_shade, season_shade]


def test_a_holiday_leaves_season_posters_with_their_own_colours_alone(
    tmp_path, monkeypatch
):
    br, _, renamed = _season_run(tmp_path, monkeypatch, [None, 1], "colors", ["#FF0000"])
    br.config.holidays = [
        BorderHoliday(name="Frame", schedule="range(01/01-12/31)", colors=["#00FF00"])
    ]
    br.run(process_all=True)
    assert [_shade(_pixel(p, (5, 750))) for p in renamed] == ["green", "red"]


@pytest.mark.parametrize(
    "width, shades",
    [(None, ["green", "poster"]), (60, ["green", "green"]), (0, ["poster", "poster"])],
    ids=["blank-is-border-width", "wider", "zero"],
)
def test_season_posters_take_their_own_border_width(
    tmp_path, monkeypatch, width, shades
):
    br, _, renamed = _season_run(
        tmp_path, monkeypatch, [1], "colors", ["#00FF00"], width
    )
    br.run(process_all=True)
    assert [_shade(_pixel(renamed[0], (x, 750))) for x in (5, 40)] == shades


@pytest.mark.parametrize(
    "setting, value",
    [("season_border_colors", ["#0000FF"]), ("season_border_width", 40)],
    ids=["colours", "width"],
)
def test_changing_the_season_border_redoes_only_season_posters(
    tmp_path, monkeypatch, setting, value
):
    br, encodes, renamed = _season_run(
        tmp_path, monkeypatch, [None, 1], "colors", ["#00FF00"]
    )
    br.run(process_all=True)
    encodes.clear()
    setattr(br.config, setting, value)
    br.run(process_all=True)
    assert [a[1] for a in encodes] == [str(renamed[1])]


def test_a_full_pass_writes_album_covers_square(tmp_path, monkeypatch):
    covers = [tmp_path / "kometa" / n for n in ("cover.jpg", "poster.jpg")]
    kinds = [{"asset_type": "album"}, {"asset_type": "movie"}]
    br, _, _ = _colour_run(tmp_path, monkeypatch, covers, extra=kinds)
    br.run(process_all=True)
    sizes = []
    for cover in covers:
        with Image.open(cover) as written:
            sizes.append(written.size)
    assert sizes == [(1000, 1000), (1000, 1500)]


def test_posters_bordered_before_season_modes_are_not_redone(tmp_path, monkeypatch):
    """The skip-gate rows a previous release stored still match."""
    from backend.modules import border_replacerr as border_mod

    red = (255, 0, 0)
    styles = [
        border_mod.BorderStyle(colors=(red,), width=26),
        border_mod.BorderStyle(width=10),
        border_mod.BorderStyle(art=("/b/x.png",)),
    ]
    sigs = [st.sig(st.variant("/src/a.jpg"), {"/b/x.png": "abc"}) for st in styles]
    assert sigs == ["color:26:(255, 0, 0)", "remove:10/26", "image:abc"]


def test_the_preview_borders_each_poster_as_a_run_writes_it(tmp_path, monkeypatch):
    from backend.api import border_replacerr as api
    from backend.util.config import load_config

    (tmp_path / "src").mkdir()

    def row(title, asset_type, season=None):
        src = tmp_path / "src" / f"{title}.jpg"
        Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
        return {
            "title": title,
            "asset_type": asset_type,
            "season_number": season,
            "original_file": str(src),
        }

    config = load_config()
    cfg = config.border_replacerr
    cfg.border_colors = ["#FF0000"]
    cfg.exclusion_list = ["Skipped"]
    cfg.season_border_mode = "colors"
    cfg.season_border_colors = ["#00FF00"]
    cfg.season_border_width = 60
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")
    movies = [row("Film", "movie"), row("Skipped", "movie")]
    others = [
        row("Show", "show", season=1),
        {**row("Album", "album"), "parent_title": "Queen"},
    ]

    db = _preview_db(movies, others)
    data = json.loads(api.generate_preview(4, "default", db, StubLogger()).body)["data"]

    cards = {c["title"]: c for c in data["previews"]}
    assert (cards["Album"]["artist"], cards["Film"]["artist"]) == ("Queen", None)
    shown = {t: (c["color"], c["excluded"]) for t, c in cards.items()}
    assert (data["season"], shown) == (
        {"mode": "color", "border_width": 60, "crop": 60},
        {
            "Film": ("#ff0000", False),
            "Skipped": (None, True),
            "Show": ("#00ff00", False),
            "Album": ("#ff0000", False),
        },
    )
    composite = {t: tmp_path / "previews" / f"{c['token']}.jpg" for t, c in cards.items()}
    with Image.open(composite["Album"]) as album:
        album_size = album.size
    right_panels = {
        "Show": _shade(_pixel(composite["Show"], (1040, 750))),
        "Skipped": _shade(_pixel(composite["Skipped"], (1005, 750))),
    }
    assert (album_size, right_panels) == ((2000, 1000), {"Show": "green", "Skipped": "poster"})


def _preview_db(movies, others):
    return SimpleNamespace(
        media=SimpleNamespace(
            get_matched_with_files=lambda limit, asset_type: [
                r for r in [*movies, *others] if r["asset_type"] == asset_type
            ]
        ),
        collection=SimpleNamespace(get_matched_with_files=lambda limit: []),
    )


def _matched(db, asset_type, titles):
    for title in titles:
        db.media.execute_query(
            "INSERT INTO media_cache (identity_key, instance_name, title, asset_type, matched, "
            "original_file) VALUES (?, 'x', ?, ?, 1, ?)",
            (title, title, asset_type, f"/art/{title}.jpg"),
        )


def _sampled(db, count):
    from backend.api.border_replacerr import _sample_assets

    return [(row["title"], row["_kind"]) for row in _sample_assets(db, count)]


def test_the_preview_shows_an_album_and_keeps_the_series_their_slots(tmp_path):
    """Albums cached ahead of the shows leave the series its two slots."""
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        _matched(db, "album", [f"Album {i}" for i in range(30)])
        _matched(db, "artist", ["Queen"])
        _matched(db, "show", ["Bluey", "Bluey S01"])
        _matched(db, "movie", ["Heat", "Alien", "Dune"])
        series = [("Bluey", "series"), ("Bluey S01", "series")]

        assert _sampled(db, 6) == [
            ("Heat", "movie"),
            ("Alien", "movie"),
            *series,
            ("Album 0", "album"),
            ("Queen", "artist"),
        ]
        db.collection.execute_query(
            "INSERT INTO collections_cache (instance_name, title, matched, "
            "original_file) VALUES ('x', 'Mann Collection', 1, '/art/c.jpg')"
        )
        assert _sampled(db, 6)[4:] == [("Mann Collection", "collection"), ("Album 0", "album")]


def test_the_preview_fills_the_slots_of_a_kind_the_library_lacks(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as db:
        _matched(db, "movie", [f"Film {i}" for i in range(8)])
        assert _sampled(db, 6) == [(f"Film {i}", "movie") for i in range(6)]
        _matched(db, "show", ["Bluey"])
        assert _sampled(db, 3) == [("Film 0", "movie"), ("Bluey", "series"), ("Film 1", "movie")]


def test_the_preview_shows_holiday_art_and_a_season_border_of_its_own(
    tmp_path, monkeypatch
):
    from backend.api import border_replacerr as api
    from backend.modules import border_replacerr as border_mod
    from backend.util.config import load_config

    art_dir = tmp_path / "cfg" / "borders" / "frame"
    art_dir.mkdir(parents=True)
    ring = Image.new("RGBA", (1000, 1500), (255, 0, 0, 255))
    ring.paste((0, 0, 0, 0), (40, 40, 960, 1460))
    ring.save(art_dir / "edge.png")
    monkeypatch.setattr(border_mod, "get_config_dir", lambda: str(tmp_path / "cfg"))
    (tmp_path / "src").mkdir()

    def row(title, asset_type, season=None):
        src = tmp_path / "src" / f"{title}.jpg"
        Image.new("RGB", (1000, 1500), (10, 20, 30)).save(src, "JPEG")
        return {
            "title": title,
            "asset_type": asset_type,
            "season_number": season,
            "original_file": str(src),
        }

    config = load_config()
    cfg = config.border_replacerr
    cfg.border_colors = ["#00FF00"]
    cfg.holidays = [
        BorderHoliday(name="Frame", schedule="range(01/01-12/31)", borders=["edge"])
    ]
    cfg.season_border_mode = "remove"
    cfg.season_border_width = 10
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")
    db = _preview_db([row("Film", "movie")], [row("Show", "show", season=1)])

    data = json.loads(api.generate_preview(2, "Frame", db, StubLogger()).body)["data"]

    cards = {c["title"]: c for c in data["previews"]}
    shown = {t: (c["border"], c["color"]) for t, c in cards.items()}
    right = {
        t: _shade(_pixel(tmp_path / "previews" / f"{c['token']}.jpg", (1005, 750)))
        for t, c in cards.items()
    }
    assert (data["mode"], data["season"], shown, right) == (
        "image",
        {"mode": "remove", "border_width": 10, "crop": 26},
        {"Film": ("edge", None), "Show": (None, None)},
        {"Film": "red", "Show": "poster"},
    )


def test_the_preview_sends_no_season_summary_when_seasons_follow_posters(
    tmp_path, monkeypatch
):
    from backend.api import border_replacerr as api
    from backend.util.config import load_config

    config = load_config()
    config.border_replacerr.border_colors = ["#FF0000"]
    monkeypatch.setattr(api, "load_config", lambda: config)
    monkeypatch.setattr(api, "PREVIEW_DIR", tmp_path / "previews")

    response = api.generate_preview(2, "default", _preview_db([], []), StubLogger())

    data = json.loads(response.body)["data"]
    assert (data["mode"], data["season"]) == ("color", None)
