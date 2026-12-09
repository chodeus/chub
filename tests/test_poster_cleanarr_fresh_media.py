"""Poster Cleanarr re-syncs the media it compares against before deciding what to delete."""

import contextlib
import os
import threading

from types import SimpleNamespace

import pytest

from backend.modules.poster_cleanarr import (
    AssetsLeft,
    PosterCleanarr,
    delete_orphan_asset,
    invalidate_kometa_assets_cache,
    run_orphan_assets_pass,
    scan_kometa_assets,
)
from backend.util.config import ChubConfig, ConfigError, InstanceDetail
from backend.util.database import ChubDB
from backend.util.normalization import normalize_titles
from backend.util.run_summary import _orphans_text


def _logger():
    return SimpleNamespace(
        debug=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        get_adapter=lambda *a, **k: _logger(),
        log_outro=lambda *a, **k: None,
    )


def _seed(db, key, title, tmdb=None, folder=None):
    db.media.execute_query(
        "INSERT INTO media_cache (identity_key, instance_name, normalized_title, "
        "tmdb_id, folder, asset_type) VALUES (?, 'radarr_main', ?, ?, ?, 'movie')",
        (key, normalize_titles(title), tmdb, folder),
    )


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Real DB + asset dir; `env.sync(db)` is what Radarr holds now, `env.ok` the sync result."""
    invalidate_kometa_assets_cache()
    assets = tmp_path / "assets"
    assets.mkdir()
    cfg = ChubConfig()
    cfg.poster_renamerr.source_dirs = [str(tmp_path)]
    cfg.instances.radarr["radarr_main"] = InstanceDetail(
        url="http://radarr:7878", api="key"
    )
    cfg.poster_cleanarr.asset_dirs = [str(assets)]
    cfg.poster_cleanarr.orphan_instances = ["radarr_main"]
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    state = SimpleNamespace(
        cfg=cfg, assets=assets, maps=[], ok=True, broken=False, sync=lambda db: None
    )

    class _Connector:
        def __init__(self, db, logger, instance_map):
            if state.broken:
                raise RuntimeError("ARR instance 'radarr_main' missing URL or API key")
            self.db = db
            state.maps.append(instance_map)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def update_arr_database(self):
            if state.ok:
                state.sync(self.db)
            return [SimpleNamespace(instance_name="radarr_main", success=state.ok)]

        def update_collections_database(self):
            return []

    monkeypatch.setattr("backend.util.connector.Connector", _Connector)

    class _SameDB:
        """run() opens its own ChubDB; hand it the test DB, never the default config/chub.db."""

        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return state.db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("backend.modules.poster_cleanarr.ChubDB", _SameDB)
    with ChubDB(_logger(), db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        _seed(db, "k1", "Keeper (2020)")
        state.db = db
        yield state
    invalidate_kometa_assets_cache()


def _asset(env, name):
    path = env.assets / name
    path.write_bytes(b"x")
    return path


def _new_title_added(db):
    _seed(db, "k2", "New Movie (2024)")


def test_delete_spares_an_asset_whose_title_was_added_since_the_last_sync(env):
    new = _asset(env, "New Movie (2024).jpg")
    env.sync = _new_title_added

    outcome, _ = delete_orphan_asset(env.db, str(new), env.cfg, _logger())

    assert outcome == "not_orphan"
    assert new.exists()
    assert env.maps == [{"arrs": ["radarr_main"], "plex": {}}]


def test_delete_refuses_when_the_refresh_fails(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    env.ok = False

    outcome, orphans = delete_orphan_asset(env.db, str(gone), env.cfg, _logger())

    assert (outcome, orphans) == ("unavailable", None)
    assert gone.exists()


def test_delete_refuses_when_the_connector_cannot_start(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    env.broken = True

    outcome, _ = delete_orphan_asset(env.db, str(gone), env.cfg, _logger())

    assert outcome == "unavailable"
    assert gone.exists()


def test_scan_lists_only_true_orphans_after_the_refresh(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    _asset(env, "New Movie (2024).jpg")
    env.sync = _new_title_added

    result = scan_kometa_assets(env.db, _logger(), force=True)

    assert [o["path"] for o in result["orphans"]] == [str(gone)]


def test_scan_fails_when_the_refresh_fails(env):
    _asset(env, "Gone Movie (2019).jpg")
    env.ok = False

    with pytest.raises(RuntimeError):
        scan_kometa_assets(env.db, _logger(), force=True)


def _module(env, **flags):
    m = object.__new__(PosterCleanarr)
    m.logger = _logger()
    m._cancel_event = None
    m.mode = "report"
    # Snapshot from before radarr_main was configured: the run must use the live config
    m.full_config = ChubConfig()
    m.config = env.cfg.poster_cleanarr
    for key, value in flags.items():
        setattr(m.config, key, value)
    return m


def test_run_removes_only_true_orphans_after_the_refresh(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    new = _asset(env, "New Movie (2024).jpg")
    env.sync = _new_title_added
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")

    orphan_stats, _ = m._run_asset_passes()

    assert (orphan_stats["count"], orphan_stats["incomplete"]) == (1, False)
    assert not gone.exists()
    assert new.exists()


_ROOT = pytest.mark.skipif(os.getuid() == 0, reason="root ignores folder permissions")


def _stuck_orphan(env):
    """An orphan poster, and the folder to make read-only so its removal fails."""
    return _asset(env, "Gone Movie (2019).jpg"), env.assets


def _stuck_stale(env):
    """A stale copy beside the current one, and the folder to lock so it stays."""
    _seed(env.db, "k3", "Some Film (2024)", tmdb=500, folder="New (2024) {tmdb-500}")
    (env.assets / "New (2024) {tmdb-500}").mkdir()
    (env.assets / "New (2024) {tmdb-500}" / "poster.jpg").write_bytes(b"n")
    old = env.assets / "Old (2024) {tmdb-500}"
    old.mkdir()
    (old / "poster.jpg").write_bytes(b"o")
    return old / "poster.jpg", old


_STUCK = pytest.mark.parametrize(
    "stuck, pass_, flags",
    [
        (_stuck_orphan, "orphan_assets", [True, None]),
        (_stuck_stale, "stale_duplicates", [None, True]),
    ],
    ids=["orphan", "stale"],
)


@_ROOT
@_STUCK
def test_an_asset_a_pass_cannot_remove_leaves_that_pass_incomplete(
    env, stuck, pass_, flags
):
    left, locked = stuck(env)
    m = _module(env, **{f"{pass_}_enabled": True, f"{pass_}_mode": "remove"})
    locked.chmod(0o555)
    try:
        stats = m._run_asset_passes()
    finally:
        locked.chmod(0o755)

    assert [s.get("incomplete") for s in stats] == flags
    assert [s["count"] for s in stats] == [0, 0]
    assert left.exists()


@_ROOT
@_STUCK
def test_a_run_whose_pass_cannot_remove_an_asset_fails(env, stuck, pass_, flags):
    left, locked = stuck(env)
    m = _module(env, **{f"{pass_}_enabled": True, f"{pass_}_mode": "remove"})
    m.mode, m.plex_path = "nothing", ""
    locked.chmod(0o555)
    try:
        with pytest.raises(AssetsLeft, match="^the orphan or stale-duplicate pass"):
            m.run()
    finally:
        locked.chmod(0o755)

    assert left.exists()


@pytest.mark.parametrize("mode", ["restore", "clear"])
def test_restore_and_clear_run_no_pass_whatever_is_configured(env, mode):
    """A schedule block that sets only the mode runs no orphan or stale pass."""
    gone = _asset(env, "Gone Movie (2019).jpg")
    m = _module(
        env,
        orphan_assets_enabled=True,
        orphan_assets_mode="remove",
        stale_duplicates_enabled=True,
        stale_duplicates_mode="remove",
    )
    m.mode = mode

    orphan_stats, stale_stats = m._run_asset_passes()

    assert (orphan_stats["count"], stale_stats["count"]) == (0, 0)
    assert gone.exists()
    assert env.maps == []


def test_a_run_already_cancelled_does_no_pass(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")
    m.mode, m._cancel_event = "remove", threading.Event()
    m._cancel_event.set()

    orphan_stats, _ = m._run_asset_passes()

    assert orphan_stats == {"count": 0, "total_size": 0}
    assert gone.exists()
    assert env.maps == []


@pytest.mark.parametrize(
    "cancel_after, left",
    [("refresh", (True, True)), ("orphan-pass", (False, True))],
    ids=["refresh", "orphan-pass"],
)
def test_a_cancel_stops_the_passes_not_yet_started(
    env, monkeypatch, cancel_after, left
):
    gone = _asset(env, "Gone Movie (2019).jpg")
    stale, _ = _stuck_stale(env)
    m = _module(
        env,
        orphan_assets_enabled=True,
        orphan_assets_mode="remove",
        stale_duplicates_enabled=True,
        stale_duplicates_mode="remove",
    )
    m._cancel_event = threading.Event()
    if cancel_after == "refresh":
        env.sync = lambda db: m._cancel_event.set()
    else:
        orphan_pass = m._run_orphan_pass

        def then_cancel(**kwargs):
            stats = orphan_pass(**kwargs)
            m._cancel_event.set()
            return stats

        monkeypatch.setattr(m, "_run_orphan_pass", then_cancel)

    _, stale_stats = m._run_asset_passes()

    assert (gone.exists(), stale.exists()) == left
    assert stale_stats == {"count": 0, "total_size": 0}  # cancelled, not failed


def _root_gone(env, monkeypatch):
    """The live config no longer allows the asset dir (a schedule's own dir list)."""
    live = ChubConfig()
    live.instances.radarr["radarr_main"] = env.cfg.instances.radarr["radarr_main"]
    monkeypatch.setattr("backend.util.config.load_config", lambda: live)


def _unreadable_after_the_refresh(env, monkeypatch):
    def broken():
        raise ConfigError("unreadable config")

    env.sync = lambda db: monkeypatch.setattr("backend.util.config.load_config", broken)


def _dir_missing(env, monkeypatch):
    env.cfg.poster_cleanarr.asset_dirs = [str(env.assets / "gone")]


@pytest.mark.parametrize(
    "setup, fails",
    [(_root_gone, True), (_unreadable_after_the_refresh, True), (_dir_missing, False)],
    ids=["refused", "config-unreadable", "missing"],
)
def test_a_run_fails_when_its_asset_dir_is_refused_not_when_missing(
    env, monkeypatch, setup, fails
):
    gone = _asset(env, "Gone Movie (2019).jpg")
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")
    m.mode, m.plex_path = "nothing", ""
    setup(env, monkeypatch)

    with pytest.raises(AssetsLeft) if fails else contextlib.nullcontext():
        m.run()

    assert gone.exists()


def test_run_skips_both_passes_when_the_refresh_fails(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    env.ok = False
    m = _module(
        env,
        orphan_assets_enabled=True,
        orphan_assets_mode="remove",
        stale_duplicates_enabled=True,
        stale_duplicates_mode="remove",
    )

    orphan_stats, stale_stats = m._run_asset_passes()

    assert (orphan_stats["count"], stale_stats["count"]) == (0, 0)
    assert (orphan_stats["incomplete"], stale_stats["incomplete"]) == (True, True)
    assert gone.exists()


@pytest.mark.parametrize(
    "instances, asset_dirs, flags",
    [([], None, (True, True)), (["radarr_main"], [], (None, None))],
    ids=["no-instance-to-compare-against", "no-asset-dir-to-clean"],
)
def test_a_pass_that_cannot_start_is_left_incomplete_only_when_refused(
    env, instances, asset_dirs, flags
):
    gone = _asset(env, "Gone Movie (2019).jpg")
    env.cfg.poster_cleanarr.orphan_instances = instances
    if asset_dirs is not None:
        env.cfg.poster_cleanarr.asset_dirs = asset_dirs
    m = _module(
        env,
        orphan_assets_enabled=True,
        orphan_assets_mode="remove",
        stale_duplicates_enabled=True,
        stale_duplicates_mode="remove",
    )

    orphan_stats, stale_stats = m._run_asset_passes()

    assert (orphan_stats.get("incomplete"), stale_stats.get("incomplete")) == flags
    assert gone.exists()


def test_a_renamerr_orphan_pass_with_no_instance_reads_as_skipped(env):
    result = run_orphan_assets_pass(env.db, [], [str(env.assets)], "remove", _logger())

    assert _orphans_text(result) == ("skipped, see the cleanarr log", True)


def _only_plex_selected(env):
    """No Library Instance: only Plex Bloat's Plex one, with a collection cached."""
    env.cfg.instances.plex["plex_main"] = InstanceDetail(
        url="http://plex:32400", api="token"
    )
    env.cfg.poster_cleanarr.instances = ["plex_main"]
    env.cfg.poster_cleanarr.orphan_instances = []
    title = "Star Wars Collection"
    collection = {"title": title, "normalized_title": normalize_titles(title)}
    env.db.collection.upsert({**collection, "library_name": "Movies"}, "plex_main")


def test_a_run_with_no_library_instance_removes_nothing_and_stops(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    _only_plex_selected(env)
    m = _module(
        env,
        orphan_assets_enabled=True,
        orphan_assets_mode="remove",
        stale_duplicates_enabled=True,
        stale_duplicates_mode="remove",
    )

    orphan_stats, stale_stats = m._run_asset_passes()

    assert gone.exists()
    assert (orphan_stats["incomplete"], stale_stats["incomplete"]) == (True, True)


def test_the_page_scan_with_no_library_instance_stops_with_the_setting_named(env):
    _asset(env, "Gone Movie (2019).jpg")
    _only_plex_selected(env)

    with pytest.raises(RuntimeError, match="No Library Instances"):
        scan_kometa_assets(env.db, _logger(), force=True)


def test_the_page_delete_with_no_library_instance_keeps_the_file(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    _only_plex_selected(env)

    outcome, _ = delete_orphan_asset(env.db, str(gone), env.cfg, _logger())

    assert (outcome, gone.exists()) == ("unavailable", True)


def test_run_skips_both_passes_when_the_live_config_cannot_load(env, monkeypatch):
    gone = _asset(env, "Gone Movie (2019).jpg")

    def broken():
        raise ConfigError("unreadable config")

    monkeypatch.setattr("backend.util.config.load_config", broken)
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")

    orphan_stats, _ = m._run_asset_passes()

    assert (orphan_stats["count"], orphan_stats["incomplete"]) == (0, True)
    assert gone.exists()
    assert env.maps == []


def test_stale_pass_uses_the_folder_name_radarr_has_now(env):
    _seed(env.db, "k3", "Some Film (2024)", tmdb=500, folder="Old Name (2024) {tmdb-500}")
    (env.assets / "New Name (2024) {tmdb-500}").mkdir()

    def renamed(db):
        db.media.execute_query(
            "UPDATE media_cache SET folder = ? WHERE identity_key = 'k3'",
            ("New Name (2024) {tmdb-500}",),
        )

    env.sync = renamed
    m = _module(env, stale_duplicates_enabled=True, stale_duplicates_mode="report")

    _, stale_stats = m._run_asset_passes()

    assert stale_stats["count"] == 0


# The saved list names radarr_main in a different case (RADARR_MAIN)
def test_delete_resolves_a_case_variant_before_refreshing_and_comparing(env):
    env.cfg.poster_cleanarr.orphan_instances = ["RADARR_MAIN"]
    new = _asset(env, "New Movie (2024).jpg")
    env.sync = _new_title_added

    outcome, _ = delete_orphan_asset(env.db, str(new), env.cfg, _logger())

    assert outcome == "not_orphan"
    assert env.maps == [{"arrs": ["radarr_main"], "plex": {}}]


def test_run_resolves_a_case_variant_before_refreshing_and_comparing(env):
    env.cfg.poster_cleanarr.orphan_instances = ["RADARR_MAIN"]
    gone = _asset(env, "Gone Movie (2019).jpg")
    new = _asset(env, "New Movie (2024).jpg")
    env.sync = _new_title_added
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")

    orphan_stats, _ = m._run_asset_passes()

    assert env.maps[0]["arrs"] == ["radarr_main"]
    assert (orphan_stats["count"], gone.exists(), new.exists()) == (1, False, True)
