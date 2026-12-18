"""Tests for backend/util/plex_metadata.py — variant classification & DB helpers."""

import errno
import os
import sqlite3

import pytest

from backend.util.plex_metadata import (
    PLEX_DB_NAME,
    _classify_variant_kind,
    bloat_flat_from_scan,
    build_bundle_section_map,
    copy_plex_db,
    get_in_use_hashes,
    get_plex_metadata_dir,
    invalidate_cache,
    is_uploaded_theme,
    resolve_in_metadata_dir,
    scan_bundles,
    walk_metadata,
)


# --- _classify_variant_kind ---


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/data/.../Uploads/posters/abc.jpg", "poster"),
        ("/data/.../Contents/Posters/x.jpg", "poster"),
        ("/data/.../Uploads/art/x.jpg", "art"),
        ("/data/.../Uploads/banners/x.jpg", "banner"),
        ("/data/banner/x.jpg", "banner"),
        ("/data/Thumbnails/x.jpg", "thumb"),
        ("/data/Thumbs/x.jpg", "thumb"),
        ("/data/ChapterImages/x.jpg", "chapter"),
        ("/data/themes/x.mp3", "theme"),
        ("/data/random/x.jpg", "other"),
    ],
)
def test_classify_variant_kind(path, expected):
    assert _classify_variant_kind(path) == expected


def test_classify_variant_kind_case_insensitive():
    assert _classify_variant_kind("/PATH/Uploads/POSTERS/x.jpg") == "poster"


# --- get_plex_metadata_dir ---


def test_get_plex_metadata_dir_joins():
    assert get_plex_metadata_dir("/plex") == "/plex/Metadata"


def test_resolve_in_metadata_dir_confines_to_the_metadata_tree(tmp_path):
    """The one confinement check behind delete_variant, set-active and thumbnails."""
    inside = tmp_path / "Metadata" / "Movies" / "x"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(b"x")

    assert resolve_in_metadata_dir(str(inside), str(tmp_path)) == str(inside)
    assert resolve_in_metadata_dir(str(tmp_path / "Metadata"), str(tmp_path)) is None
    assert (
        resolve_in_metadata_dir(str(tmp_path / "Metadata" / ".." / "etc"), str(tmp_path))
        is None
    )


# --- copy_plex_db ---


def test_copy_plex_db_returns_none_when_missing(tmp_path):
    """Missing source DB returns None instead of raising."""
    assert copy_plex_db(str(tmp_path / "nope"), str(tmp_path / "dest.db")) is None


def test_copy_plex_db_succeeds(tmp_path):
    src_dir = tmp_path / "Plug-in Support" / "Databases"
    src_dir.mkdir(parents=True)
    src = src_dir / PLEX_DB_NAME
    src.write_bytes(b"sqlite-stub")
    dest = tmp_path / "out" / "copy.db"

    result = copy_plex_db(str(tmp_path), str(dest))
    assert result == str(dest)
    assert dest.exists()


# --- get_in_use_hashes ---


def _make_plex_db(path):
    """Create a stub Plex DB with metadata_items table and a few rows."""
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, "
        "user_thumb_url TEXT, user_art_url TEXT, user_banner_url TEXT)"
    )
    conn.executemany(
        "INSERT INTO metadata_items (user_thumb_url, user_art_url, user_banner_url) "
        "VALUES (?, ?, ?)",
        [
            ("upload://posters/abc123", None, None),
            (None, "metadata://art/zzz999", None),
            (
                "http://external.example/x.jpg",
                None,
                None,
            ),  # not upload:// or metadata://
            (None, None, "upload://banners/banner1"),
        ],
    )
    conn.commit()
    conn.close()


def test_get_in_use_hashes_extracts_filenames(tmp_path):
    db = tmp_path / "lib.db"
    _make_plex_db(str(db))
    hashes = get_in_use_hashes(str(db))
    assert "abc123" in hashes
    assert "zzz999" in hashes
    assert "banner1" in hashes
    # External URLs are filtered by the LIKE clause
    assert "x.jpg" not in hashes


def test_get_in_use_hashes_handles_missing_db():
    assert get_in_use_hashes("/no/such/db") == set()


# --- invalidate_cache ---


def test_invalidate_cache_does_not_raise():
    # No-op assertion; just verify it doesn't crash on empty cache
    invalidate_cache()
    invalidate_cache()


def test_get_in_use_hashes_includes_clear_logo_and_square_art(tmp_path):
    """Regression: the in-use scan must protect clear logos + square art (the
    'new experience' columns) so the bloat cleaner can't delete custom ones."""
    from backend.util.plex_metadata import IN_USE_IMAGE_COLUMNS

    assert "user_clear_logo_url" in IN_USE_IMAGE_COLUMNS
    assert "user_square_art_url" in IN_USE_IMAGE_COLUMNS

    db = tmp_path / "lib5.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, "
        "user_thumb_url TEXT, user_art_url TEXT, user_banner_url TEXT, "
        "user_clear_logo_url TEXT, user_square_art_url TEXT)"
    )
    conn.execute(
        "INSERT INTO metadata_items (user_clear_logo_url, user_square_art_url) "
        "VALUES ('upload://logos/logo1', 'upload://squareart/sq1')"
    )
    conn.commit()
    conn.close()

    hashes = get_in_use_hashes(str(db))
    assert "logo1" in hashes
    assert "sq1" in hashes


# --- collection / people / genre artwork (the `tags` table) ---


def _make_tags_db(path, tag_cols=("user_thumb_url", "user_art_url", "user_music_url")):
    """metadata_items + a `tags` table carrying collection/people artwork."""
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, user_thumb_url TEXT, user_art_url TEXT)"
    )
    conn.execute("INSERT INTO metadata_items (user_thumb_url) VALUES ('upload://posters/item1')")
    conn.execute(
        "CREATE TABLE tags (id INTEGER PRIMARY KEY, tag TEXT, tag_type INTEGER, "
        + ", ".join(f"{c} TEXT" for c in tag_cols)
        + ")"
    )
    return conn


def test_get_in_use_hashes_protects_tag_artwork(tmp_path):
    """Regression: custom collection/actor artwork is referenced only from the
    `tags` table. Before this was protected the bloat scan classified it as
    deletable and a remove run destroyed it."""
    from backend.util.plex_metadata import TAG_IN_USE_IMAGE_COLUMNS

    assert TAG_IN_USE_IMAGE_COLUMNS == (
        "user_thumb_url",
        "user_art_url",
        "user_music_url",
    )

    db = tmp_path / "tags.db"
    conn = _make_tags_db(db)
    conn.execute(
        "INSERT INTO tags (tag, tag_type, user_thumb_url, user_art_url, user_music_url) "
        "VALUES ('Marvel', 2, 'upload://posters/coll_thumb', "
        "'upload://art/coll_art', 'upload://themes/coll_theme')"
    )
    conn.commit()
    conn.close()

    hashes = get_in_use_hashes(str(db))
    assert {"coll_thumb", "coll_art", "coll_theme"} <= hashes
    # metadata_items coverage is unaffected
    assert "item1" in hashes


def test_get_in_use_hashes_survives_db_without_tags_table(tmp_path):
    """Legacy/stub schemas have no `tags` table — the metadata_items half of the
    scan must still return in full rather than aborting."""
    db = tmp_path / "notags.db"
    _make_plex_db(str(db))  # creates metadata_items only
    hashes = get_in_use_hashes(str(db))
    assert {"abc123", "zzz999", "banner1"} <= hashes


def test_get_in_use_hashes_tolerates_partial_tags_schema(tmp_path):
    """An older `tags` table missing user_music_url must not drop the columns
    that DO exist — a per-column skip, not a per-table abort."""
    db = tmp_path / "partial.db"
    conn = _make_tags_db(db, tag_cols=("user_thumb_url",))
    conn.execute(
        "INSERT INTO tags (tag, tag_type, user_thumb_url) "
        "VALUES ('Actor', 6, 'upload://posters/actor_thumb')"
    )
    conn.commit()
    conn.close()

    hashes = get_in_use_hashes(str(db))
    assert "actor_thumb" in hashes
    assert "item1" in hashes


def test_get_in_use_hashes_is_union_only(tmp_path):
    """Adding tag sources may only ever GROW the protected set. If this ever
    shrinks, the bloat scanner starts deleting live artwork."""
    db = tmp_path / "union.db"
    conn = _make_tags_db(db)
    conn.execute(
        "INSERT INTO tags (tag, tag_type, user_thumb_url) "
        "VALUES ('Genre', 5, 'upload://posters/genre_thumb')"
    )
    conn.commit()
    conn.close()

    from backend.util.plex_metadata import IN_USE_IMAGE_COLUMNS

    baseline = set()
    c = sqlite3.connect(str(db))
    for col in IN_USE_IMAGE_COLUMNS:
        try:
            for (v,) in c.execute(f"SELECT {col} FROM metadata_items WHERE {col} LIKE 'upload://%'"):
                if v:
                    baseline.add(v.rsplit("/", 1)[-1])
        except sqlite3.OperationalError:
            # Stub schema defines only user_thumb_url and user_art_url; the rest
            # are absent by design and contribute nothing to the baseline.
            continue
    c.close()

    assert baseline < get_in_use_hashes(str(db))


def test_get_in_use_hashes_fails_closed_on_read_error(tmp_path, monkeypatch):
    """A lock/IO error on an EXISTING column must not degrade into 'column
    absent'. Returning just the metadata_items half is non-empty, so
    poster_cleanarr's 0-in-use guard waves it through and deletes the tag
    artwork that was never read."""
    db = tmp_path / "locked.db"
    conn = _make_tags_db(db)
    conn.execute(
        "INSERT INTO tags (tag, tag_type, user_thumb_url) "
        "VALUES ('Marvel', 2, 'upload://posters/coll_thumb')"
    )
    conn.commit()
    conn.close()

    # plex_metadata resolves sqlite3.connect at call time, so patching the
    # module attribute is enough — no second import of the module under test.
    real_connect = sqlite3.connect

    class _FlakyCursor:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, *args):
            # sqlite_master probe says 'FROM sqlite_master', so only the real
            # tags read trips this.
            if "FROM tags" in sql:
                raise sqlite3.OperationalError("database is locked")
            return self._inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    class _FlakyConn:
        def __init__(self, inner):
            self._inner = inner

        def cursor(self):
            return _FlakyCursor(self._inner.cursor())

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **k: _FlakyConn(real_connect(*a, **k))
    )

    result = get_in_use_hashes(str(db))
    assert result == set(), f"must fail closed, got partial set: {result}"


# --- library scoping: in-use set is GLOBAL, opt-out only labels candidates ---


def _make_indexed_db(path, rows, sections):
    """metadata_items keyed by an in-use user_thumb_url anchor + library_sections.

    rows: list of (id, title, year, metadata_type, library_section_id, thumb_url)
    sections: list of (id, name, section_type)
    """
    os.makedirs(os.path.dirname(str(path)) or ".", exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE metadata_items (id INTEGER PRIMARY KEY, title TEXT, "
        "year INTEGER, metadata_type INTEGER, library_section_id INTEGER, "
        "user_thumb_url TEXT, user_art_url TEXT)"
    )
    conn.executemany(
        "INSERT INTO metadata_items "
        "(id, title, year, metadata_type, library_section_id, user_thumb_url) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.execute(
        "CREATE TABLE library_sections (id INTEGER PRIMARY KEY, name TEXT, section_type INTEGER)"
    )
    conn.executemany(
        "INSERT INTO library_sections (id, name, section_type) VALUES (?, ?, ?)",
        sections,
    )
    conn.commit()
    conn.close()


def _touch(path, content=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def test_get_in_use_hashes_is_global_across_libraries(tmp_path):
    """The in-use set must span EVERY library — no library_section_id predicate.

    A library opt-out that narrowed this would drop excluded libraries' live
    artwork from the protected set and delete it. This pins it global."""
    db = tmp_path / "multi.db"
    _make_indexed_db(
        db,
        rows=[
            (1, "Film A", 1999, 1, 1, "upload://posters/films_hash"),
            (2, "Album B", 2001, 9, 2, "upload://posters/music_hash"),
        ],
        sections=[(1, "Films", 1), (2, "Music", 8)],
    )
    hashes = get_in_use_hashes(str(db))
    # Both libraries' in-use images are protected regardless of library.
    assert hashes == {"films_hash", "music_hash"}


def test_build_bundle_section_map_labels_bundles_by_library(tmp_path):
    """Each .bundle resolves to its owning library NAME via an anchored file."""
    db = tmp_path / "map.db"
    _make_indexed_db(
        db,
        rows=[
            (1, "Film A", 1999, 1, 1, "upload://posters/films_anchor"),
            (2, "Album B", 2001, 9, 2, "upload://posters/music_anchor"),
        ],
        sections=[(1, "Films", 1), (2, "Music", 8)],
    )
    md = tmp_path / "Metadata"
    films_bundle = md / "Movies" / "a" / "film.bundle"
    music_bundle = md / "Albums" / "b" / "album.bundle"
    # anchor file (matches the DB thumb) + a bloat file in each bundle
    _touch(films_bundle / "Uploads" / "posters" / "films_anchor")
    _touch(films_bundle / "Uploads" / "posters" / "films_bloat")
    _touch(music_bundle / "Uploads" / "posters" / "music_anchor")
    _touch(music_bundle / "Uploads" / "posters" / "music_bloat")

    section_map = build_bundle_section_map(str(db), str(md))

    assert section_map.get(os.path.realpath(str(films_bundle))) == "Films"
    assert section_map.get(os.path.realpath(str(music_bundle))) == "Music"


def test_build_bundle_section_map_skips_unanchored(tmp_path):
    """A bundle with no anchored (in-use) file is absent from the map — the
    caller then treats it as library-unknown and fails OPEN (not excluded)."""
    db = tmp_path / "map2.db"
    _make_indexed_db(
        db,
        rows=[(1, "Film A", 1999, 1, 1, "upload://posters/films_anchor")],
        sections=[(1, "Films", 1)],
    )
    md = tmp_path / "Metadata"
    orphan_bundle = md / "Albums" / "z" / "orphan.bundle"
    _touch(orphan_bundle / "Uploads" / "posters" / "no_anchor_here")

    section_map = build_bundle_section_map(str(db), str(md))

    assert os.path.realpath(str(orphan_bundle)) not in section_map


def test_scan_bundles_hides_unanchored_contents_clutter_keeps_upload_bloat(
    tmp_path, monkeypatch
):
    """Issue 1: unanchored Contents-only bundles (Music '(unknown)' clutter) are
    dropped, but an unanchored bundle that still holds a deletable upload is
    kept, and anchored titled bundles are unaffected."""
    plex = tmp_path / "plex"
    db_src = plex / "Plug-in Support" / "Databases" / PLEX_DB_NAME
    _make_indexed_db(
        db_src,
        rows=[(1, "The Matrix", 1999, 1, 1, "upload://posters/matrix_thumb")],
        sections=[(1, "Films", 1)],
    )
    md = plex / "Metadata"
    # (a) anchored movie: active thumb + an upload bloat variant → kept, titled
    movie = md / "Movies" / "a" / "matrix.bundle"
    _touch(movie / "Uploads" / "posters" / "matrix_thumb")
    _touch(movie / "Uploads" / "posters" / "matrix_old")
    # (b) unanchored Contents-only music default → "(unknown)" clutter → dropped
    clutter = md / "Albums" / "b" / "music.bundle"
    _touch(clutter / "Contents" / "_combined" / "Posters" / "default.jpg")
    # (c) unanchored but with a deletable upload → real orphan bloat → kept
    orphan = md / "Movies" / "c" / "ghost.bundle"
    _touch(orphan / "Uploads" / "posters" / "ghost_bloat")

    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    invalidate_cache()
    scan = scan_bundles(str(plex), force=True)
    bundles = scan["bundles"]

    titles = {b["title"] for b in bundles}
    assert "The Matrix" in titles
    # The Contents-only music clutter bundle is gone entirely.
    paths = {b["bundle_path"] for b in bundles}
    assert not any(p.endswith("music.bundle") for p in paths)
    # The unanchored-but-has-upload bundle survives (rating_key None, kept).
    ghost = [b for b in bundles if b["bundle_path"].endswith("ghost.bundle")]
    assert len(ghost) == 1
    assert ghost[0]["rating_key"] is None
    assert any("ghost_bloat" in v["filename"] for v in ghost[0]["variants"])


def test_multiple_unanchored_bundles_stay_distinct(tmp_path, monkeypatch):
    """Every unanchored bundle carries rating_key None and title "", so anything
    keying them by those collapses them onto one identity — which cross-wires
    the Cleanarr detail pane's deletes. bundle_path must stay unique per bundle."""
    plex = tmp_path / "plex"
    # A populated metadata_items is load-bearing here — the scan returns zero
    # bundles against an empty one, which a real Plex DB never is.
    _make_indexed_db(
        plex / "Plug-in Support" / "Databases" / PLEX_DB_NAME,
        rows=[(1, "The Matrix", 1999, 1, 1, "upload://posters/matrix_thumb")],
        sections=[(1, "Films", 1)],
    )
    md = plex / "Metadata"
    for name in ("ghost_a", "ghost_b"):
        _touch(
            md / "Movies" / name[-1] / f"{name}.bundle" / "Uploads" / "posters" / f"{name}_bloat"
        )

    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    invalidate_cache()
    ghosts = [
        b for b in scan_bundles(str(plex), force=True)["bundles"] if b["rating_key"] is None
    ]

    assert len(ghosts) == 2
    assert len({b["bundle_path"] for b in ghosts}) == 2
    # Each keeps only its OWN variant — the pairing the UI relies on.
    for b in ghosts:
        stem = b["bundle_path"].rsplit("/", 1)[-1].removesuffix(".bundle")
        assert [v["filename"] for v in b["variants"]] == [f"{stem}_bloat"]


def test_library_optout_decision_excludes_only_matching_library(tmp_path):
    """The poster_cleanarr deletion-side opt-out decision (using the real
    helpers) excludes a bloat file whose bundle is in an opted-out library,
    keeps one in an included library, and fails OPEN on an unresolved bundle."""
    from backend.modules.poster_cleanarr import _bundle_root, _normalize_lib

    db = tmp_path / "optout.db"
    _make_indexed_db(
        db,
        rows=[
            (1, "Film A", 1999, 1, 1, "upload://posters/films_anchor"),
            (2, "Album B", 2001, 9, 2, "upload://posters/music_anchor"),
        ],
        sections=[(1, "Films", 1), (2, "Music", 8)],
    )
    md = tmp_path / "Metadata"
    films_bundle = md / "Movies" / "a" / "film.bundle"
    music_bundle = md / "Albums" / "b" / "album.bundle"
    orphan_bundle = md / "Movies" / "c" / "ghost.bundle"  # no anchor -> unresolved
    _touch(films_bundle / "Uploads" / "posters" / "films_anchor")
    films_bloat = films_bundle / "Uploads" / "posters" / "films_bloat"
    _touch(films_bloat)
    _touch(music_bundle / "Uploads" / "posters" / "music_anchor")
    music_bloat = music_bundle / "Uploads" / "posters" / "music_bloat"
    _touch(music_bloat)
    orphan_bloat = orphan_bundle / "Uploads" / "posters" / "orphan_bloat"
    _touch(orphan_bloat)

    section_map = build_bundle_section_map(str(db), str(md))
    excluded = {_normalize_lib("Music")}

    def is_excluded(path):
        root = _bundle_root(str(path))
        lib = section_map.get(root) if root else None
        return lib is not None and _normalize_lib(lib) in excluded

    assert is_excluded(music_bloat) is True  # opted-out library -> dropped
    assert is_excluded(films_bloat) is False  # included library -> kept
    assert is_excluded(orphan_bloat) is False  # unresolved bundle -> fail-open keep


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/plex/Metadata/TV Shows/a/x.bundle/Uploads/themes", True),
        ("/plex/Metadata/TV Shows/a/x.bundle/Uploads/themes/abc", True),
        ("/plex/Metadata/TV Shows/a/x.bundle/Uploads/themes/n/abc", True),
        ("/plex/Metadata/TV Shows/a/x.bundle/Uploads/themesX/abc", False),
        ("/plex/Metadata/TV Shows/a/x.bundle/Uploads/posters/abc", False),
        ("/plex/Metadata/TV Shows/a/x.bundle/Contents/themes/abc", False),
    ],
)
def test_is_uploaded_theme(path, expected):
    assert is_uploaded_theme(path.replace("/", os.sep)) is expected


def test_scan_bundles_never_lists_uploaded_themes(tmp_path, monkeypatch):
    """Uploaded theme audio, the selected theme included, is never listed."""
    plex = tmp_path / "plex"
    _make_indexed_db(
        plex / "Plug-in Support" / "Databases" / PLEX_DB_NAME,
        rows=[(1, "Show", 2020, 2, 1, "upload://posters/show_thumb")],
        sections=[(1, "TV", 2)],
    )
    bundle = plex / "Metadata" / "TV Shows" / "a" / "show.bundle"
    for rel in ("posters/show_thumb", "posters/show_old", "themes/selected", "themes/n/other"):
        _touch(bundle / "Uploads" / rel)

    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    invalidate_cache()
    scan = scan_bundles(str(plex), force=True)

    listed = {v["filename"] for b in scan["bundles"] for v in b["variants"]}
    assert listed == {"show_thumb", "show_old"}
    assert [e["filename"] for e in bloat_flat_from_scan(scan)] == ["show_old"]


def _unlistable(monkeypatch, folder):
    """``folder`` refuses to be listed, as a folder Plex's user cannot read does."""
    real = os.scandir

    def scandir(path="."):
        if os.fspath(path) == str(folder):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def _skipped(folder):
    return (
        f"Could not list 1 folder(s) in Plex's Metadata, such as {folder} "
        "(Permission denied); their images were skipped."
    )


def test_a_scan_warns_of_folders_it_could_not_list(tmp_path, monkeypatch, local_disk):
    import json

    from backend.api.posters import plex_metadata as api
    from tests.conftest import StubLogger

    plex = tmp_path / "plex"
    _make_indexed_db(
        plex / "Plug-in Support" / "Databases" / PLEX_DB_NAME,
        rows=[(1, "The Matrix", 1999, 1, 1, "upload://posters/matrix_thumb")],
        sections=[(1, "Films", 1)],
    )
    movies = plex / "Metadata" / "Movies"
    _touch(movies / "a" / "matrix.bundle" / "Uploads" / "posters" / "matrix_thumb")
    _touch(movies / "b" / "dune.bundle" / "Uploads" / "posters" / "dune_old")
    _unlistable(monkeypatch, movies / "b")
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    invalidate_cache()

    monkeypatch.setattr(api, "get_plex_path", lambda: str(plex))
    monkeypatch.setattr(api, "get_excluded_libraries", lambda: [])

    scan_bundles(str(plex), force=True)
    page = api.list_plex_metadata_by_media(
        request=None,
        limit=50,
        offset=0,
        only_bloat=False,
        media_type="all",
        library_id=0,
        variant_kind="all",
        logger=StubLogger(),
    )

    shown = json.loads(page.body)["data"]
    titles = [b["title"] for b in shown["bundles"]]
    assert (titles, shown["warnings"]) == (["The Matrix"], [_skipped(movies / "b")])


OFF_DISK = (
    "Plex's database is on fuse.shfs, not a local disk: this scan can miss Plex's "
    "latest changes, and variant deletes here are off because CHUB cannot check Plex "
    "safely there. Give CHUB and Plex the same local-disk path to Plex's folder (on "
    "Unraid, a pool path such as /mnt/cache/appdata/plex for both, not /mnt/user) "
    "to turn them on, or remove bloat with a Remove run."
)


@pytest.mark.parametrize(
    "disk, warnings, deletes_off",
    [("zfs cache/appdata", [], False), ("fuse.shfs shfs", [OFF_DISK], True)],
    ids=["local-disk", "unraid-user-share"],
)
def test_the_page_turns_deletes_off_when_plex_s_database_is_off_a_local_disk(
    tmp_path, monkeypatch, disk, warnings, deletes_off
):
    import json

    from backend.api.posters import plex_metadata as api
    from tests.conftest import StubLogger

    plex = tmp_path / "plex"
    _make_indexed_db(
        plex / "Plug-in Support" / "Databases" / PLEX_DB_NAME,
        rows=[(1, "The Matrix", 1999, 1, 1, "upload://posters/matrix_thumb")],
        sections=[(1, "Films", 1)],
    )
    posters = plex.joinpath("Metadata", "Movies", "m.bundle", "Uploads", "posters")
    _touch(posters / "matrix_thumb")
    table = tmp_path / "mountinfo"
    table.write_text(f"1 0 0:1 / {tmp_path} rw - {disk} rw\n")
    monkeypatch.setattr("backend.util.plex_metadata.MOUNTINFO", str(table))
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(api, "get_plex_path", lambda: str(plex))
    monkeypatch.setattr(api, "get_excluded_libraries", lambda: [])
    invalidate_cache()

    scan_bundles(str(plex), force=True)
    page = api.list_plex_metadata_by_media(
        request=None,
        limit=50,
        offset=0,
        only_bloat=False,
        media_type="all",
        library_id=0,
        variant_kind="all",
        logger=StubLogger(),
    )

    shown = json.loads(page.body)["data"]
    assert [b["title"] for b in shown["bundles"]] == ["The Matrix"]
    assert (shown["warnings"], shown["deletes_off"]) == (warnings, deletes_off)


@pytest.mark.parametrize(
    "code, reported",
    [(errno.EACCES, True), (errno.ENOENT, False), (errno.ENOTDIR, False)],
    ids=["refused", "removed-since", "now-a-file"],
)
def test_a_walk_reports_a_folder_that_refused_its_listing_not_one_gone(
    tmp_path, monkeypatch, code, reported
):
    folder = tmp_path / "Metadata" / "Movies" / "b"
    _touch(folder / "x.bundle" / "Uploads" / "posters" / "old")
    real = os.scandir

    def scandir(path="."):
        if os.fspath(path) == str(folder):
            raise OSError(code, os.strerror(code), os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    seen = []

    list(walk_metadata(str(tmp_path / "Metadata"), onerror=seen.append))

    assert [e.filename for e in seen] == ([str(folder)] if reported else [])
