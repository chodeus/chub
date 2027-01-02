"""Poster Cleanarr re-syncs the media it compares against before deciding what to delete."""

import contextlib
import os
import threading

from types import SimpleNamespace

import pytest

from backend.modules.asset_passes import (
    AssetPasses,
    delete_orphan_asset,
    invalidate_kometa_assets_cache,
    run_orphan_assets_pass,
    scan_kometa_assets,
)
from backend.modules.poster_cleanarr import (
    AssetsLeft,
    FilesAndAssetsLeft,
    PlexUnreadableAssetsLeft,
    PosterCleanarr,
)
from backend.util.config import ChubConfig, ConfigError, InstanceDetail
from backend.util.connector import Connector, SyncResult
from backend.util.database import ChubDB
from backend.util.job_processor import _process_kometa_assets_scan_job
from backend.util.normalization import normalize_titles
from backend.util.plex import PlexClient
from backend.util.run_summary import _orphans_text
from tests.conftest import StubLogger
from tests.test_plex_collections import plex_server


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
    """Real DB + assets; `sync`/`ok` play Radarr, `sections` is plex_main's server."""
    invalidate_kometa_assets_cache()
    assets = tmp_path / "assets"
    assets.mkdir()
    cfg = ChubConfig()
    cfg.poster_renamerr.source_dirs = [str(tmp_path)]
    cfg.instances.radarr["radarr_main"] = InstanceDetail(
        url="http://radarr:7878", api="key"
    )
    cfg.instances.plex["plex_main"] = InstanceDetail(
        url="http://plex:32400", api="token"
    )
    cfg.poster_cleanarr.instances = ["plex_main"]
    cfg.poster_cleanarr.asset_dirs = [str(assets)]
    cfg.poster_cleanarr.orphan_instances = ["radarr_main"]
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    state = SimpleNamespace(
        cfg=cfg,
        assets=assets,
        maps=[],
        ok=True,
        broken=False,
        sync=lambda db: None,
        sections={"Movies": []},
        on_read=lambda: None,
    )

    @contextlib.contextmanager
    def connect(instance_config):
        state.on_read()
        client = object.__new__(PlexClient)
        client.logger = _logger()
        client.plex = plex_server(state.sections)
        yield client

    class _Connector:
        def __init__(self, db, logger, instance_map):
            if state.broken:
                raise RuntimeError("ARR instance 'radarr_main' missing URL or API key")
            self.db = db
            plex = [SimpleNamespace(name=name) for name in instance_map["plex"]]
            self.parsed_instances = {"plex": plex}
            self.connection_manager = SimpleNamespace(get_plex_client=connect)
            state.maps.append(instance_map)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def update_arr_database(self):
            if state.ok:
                state.sync(self.db)
            return [SyncResult("radarr_main", "radarr", success=state.ok)]

        whole_server_collections = Connector.whole_server_collections

    monkeypatch.setattr("backend.util.connector.Connector", _Connector)

    class _SameDB:
        """run() opens its own ChubDB; hand it the test DB, never the default config/chub.db."""

        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return state.db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("backend.modules.asset_passes.ChubDB", _SameDB)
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
    assert env.maps == [
        {"arrs": ["radarr_main"], "plex": {}},
        {"arrs": [], "plex": {"plex_main": []}},
    ]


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
        orphan_pass = AssetPasses._run_orphan_pass

        def then_cancel(self, **kwargs):
            stats = orphan_pass(self, **kwargs)
            m._cancel_event.set()
            return stats

        monkeypatch.setattr(AssetPasses, "_run_orphan_pass", then_cancel)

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
    """No Library Instance: only Plex Bloat's Plex one, which holds a collection."""
    env.cfg.poster_cleanarr.orphan_instances = []
    env.sections = {"Movies": ["Star Wars Collection"]}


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
    assert env.maps[0] == {"arrs": ["radarr_main"], "plex": {}}


def test_run_resolves_a_case_variant_before_refreshing_and_comparing(env):
    env.cfg.poster_cleanarr.orphan_instances = ["RADARR_MAIN"]
    gone = _asset(env, "Gone Movie (2019).jpg")
    new = _asset(env, "New Movie (2024).jpg")
    env.sync = _new_title_added
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")

    orphan_stats, _ = m._run_asset_passes()

    assert env.maps[0]["arrs"] == ["radarr_main"]
    assert (orphan_stats["count"], gone.exists(), new.exists()) == (1, False, True)


def test_run_keeps_a_collection_poster_and_removes_the_orphan(env):
    kept = _asset(env, "Star Wars Collection.jpg")
    gone = _asset(env, "Gone Movie (2019).jpg")
    env.sections = {"Movies": ["Star Wars Collection"]}
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")

    orphan_stats, _ = m._run_asset_passes()

    assert (orphan_stats["count"], kept.exists(), gone.exists()) == (1, True, False)


def test_scan_does_not_list_a_collection_poster(env):
    _asset(env, "Star Wars Collection.jpg")
    gone = _asset(env, "Gone Movie (2019).jpg")
    env.sections = {"Movies": ["Star Wars Collection"]}

    result = scan_kometa_assets(env.db, _logger(), force=True)

    assert [o["path"] for o in result["orphans"]] == [str(gone)]


def test_delete_keeps_a_collection_poster(env):
    kept = _asset(env, "Star Wars Collection.jpg")
    env.sections = {"Movies": ["Star Wars Collection"]}

    outcome, _ = delete_orphan_asset(env.db, str(kept), env.cfg, _logger())

    assert (outcome, kept.exists()) == ("not_orphan", True)


def _no_plex_selected(env):
    env.cfg.poster_cleanarr.instances = []


def _plex_read_fails(env):
    env.sections = {"Movies": RuntimeError("timed out")}


def _deleted_plex_still_selected(env):
    env.cfg.poster_cleanarr.instances = ["plex_main", "plex_old"]


def _plex_in_library_instances(env):
    """plex_main typed into Library Instances too; its collections fail to load."""
    env.cfg.poster_cleanarr.orphan_instances = ["radarr_main", "plex_main"]
    env.sections = {"Movies": RuntimeError("timed out")}


_NO_FRESH_COLLECTIONS = pytest.mark.parametrize(
    "setup, why",
    [
        (_no_plex_selected, "no Plex instance is selected"),
        (_plex_read_fails, "collections of plex_main"),
        (_plex_in_library_instances, "collections of plex_main"),
        (_deleted_plex_still_selected, "plex_old in the instance list"),
    ],
    ids=[
        "no-plex-selected",
        "plex-read-fails",
        "plex-in-library-instances",
        "deleted-plex-still-selected",
    ],
)


@_NO_FRESH_COLLECTIONS
def test_a_run_without_fresh_collections_skips_only_the_orphan_pass(env, setup, why):
    gone = _asset(env, "Gone Movie (2019).jpg")
    stale, _ = _stuck_stale(env)
    setup(env)
    m = _module(
        env,
        orphan_assets_enabled=True,
        orphan_assets_mode="remove",
        stale_duplicates_enabled=True,
        stale_duplicates_mode="remove",
    )

    orphan_stats, stale_stats = m._run_asset_passes()

    assert (gone.exists(), stale.exists()) == (True, False)
    assert (orphan_stats["incomplete"], stale_stats["incomplete"]) == (True, False)


@_NO_FRESH_COLLECTIONS
def test_the_page_scan_without_fresh_collections_lists_only_the_stale(env, setup, why):
    _asset(env, "Gone Movie (2019).jpg")
    _stuck_stale(env)
    setup(env)

    result = scan_kometa_assets(env.db, _logger(), force=True)

    assert [s["name"] for s in result["stale"]] == ["Old (2024) {tmdb-500}"]
    assert (result["orphans"], result["stats"]["orphan_count"]) == (None, None)
    assert why in result["orphan_error"]


def test_the_page_scan_with_no_titles_to_compare_lists_no_orphans_and_says_why(env):
    _asset(env, "Gone Movie (2019).jpg")
    env.sync = lambda db: db.media.execute_query("DELETE FROM media_cache")

    result = scan_kometa_assets(env.db, _logger(), force=True)

    assert (result["orphans"], result["stats"]["orphan_count"]) == (None, None)
    assert "no titles to compare against" in result["orphan_error"]


@pytest.mark.parametrize(
    "plex, orphans, warned",
    [(["plex_main"], "1 orphan", []), ([], "orphans not scanned", [True])],
    ids=["scanned", "not-scanned"],
)
def test_the_scan_job_counts_the_orphans_it_could_scan_or_says_why_not(
    env, monkeypatch, plex, orphans, warned
):
    _asset(env, "Gone Movie (2019).jpg")
    env.cfg.poster_cleanarr.instances = plex
    lines = []
    logger = _logger()
    logger.get_adapter = lambda *a, **k: SimpleNamespace(info=lines.append)
    monkeypatch.setattr(
        "backend.util.job_processor.ChubDB", lambda **k: contextlib.nullcontext(env.db)
    )

    warnings = _process_kometa_assets_scan_job({}, logger, 7)["data"]["warnings"]

    assert lines[-1] == f"[JOB:7] Kometa scan complete: 0 stale, {orphans}"
    assert ["pick one under Plex Instance(s)" in text for text in warnings] == warned


@pytest.mark.parametrize(
    "flags",
    [{"asset_dirs": []}, {"orphan_assets_mode": "purge"}],
    ids=["no-asset-dir", "invalid-mode"],
)
def test_an_orphan_pass_that_cannot_run_is_skipped_before_the_plex_check(env, flags):
    _no_plex_selected(env)
    gone = _asset(env, "Gone Movie (2019).jpg")
    m = _module(
        env, **{"orphan_assets_enabled": True, "orphan_assets_mode": "remove", **flags}
    )

    orphan_stats, _ = m._run_asset_passes()

    assert gone.exists()
    assert orphan_stats == {
        "count": 0,
        "total_size": 0,
        "mode": m.config.orphan_assets_mode,
        "skipped": True,
    }


@_NO_FRESH_COLLECTIONS
def test_the_page_delete_without_fresh_collections_keeps_the_file(env, setup, why):
    gone = _asset(env, "Gone Movie (2019).jpg")
    setup(env)

    outcome, _ = delete_orphan_asset(env.db, str(gone), env.cfg, _logger())

    assert (outcome, gone.exists()) == ("unavailable", True)


@pytest.mark.parametrize(
    "setup", [_no_plex_selected, _plex_in_library_instances], ids=["none", "typed-in"]
)
def test_with_include_collections_off_no_plex_instance_is_needed(env, setup):
    gone = _asset(env, "Gone Movie (2019).jpg")
    setup(env)
    m = _module(
        env,
        orphan_assets_enabled=True,
        orphan_assets_mode="remove",
        include_collections=False,
    )

    orphan_stats, _ = m._run_asset_passes()

    assert (orphan_stats["count"], gone.exists()) == (1, False)
    assert env.maps == [{"arrs": ["radarr_main"], "plex": {}}]


def test_a_cancel_during_the_collections_read_starts_no_orphan_pass(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")
    m._cancel_event = threading.Event()
    env.on_read = m._cancel_event.set

    orphan_stats, _ = m._run_asset_passes()

    assert (orphan_stats, gone.exists()) == ({"count": 0, "total_size": 0}, True)


def test_a_disabled_radarr_named_like_the_plex_instance_does_not_stop_the_pass(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    env.cfg.instances.radarr["plex_main"] = InstanceDetail(
        url="http://radarr4k:7878", api="key", enabled=False
    )
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")

    orphan_stats, _ = m._run_asset_passes()

    assert (orphan_stats["count"], gone.exists()) == (1, False)
    assert env.maps[1] == {"arrs": [], "plex": {"plex_main": []}}


def _no_notifications(monkeypatch):
    monkeypatch.setattr(
        "backend.modules.poster_cleanarr.NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=lambda output: None),
    )


def _stuck_three(env, pass_, mode):
    """Three assets ``pass_`` flags, and the folders whose lock makes ``mode`` fail."""
    if pass_ == "orphan_assets":
        return [_asset(env, f"Gone {c} (2019).jpg") for c in "ABC"], [env.assets]
    _seed(env.db, "k3", "Some Film (2024)", tmdb=500, folder="New (2024) {tmdb-500}")
    (env.assets / "New (2024) {tmdb-500}").mkdir()
    (env.assets / "New (2024) {tmdb-500}" / "poster.jpg").write_bytes(b"n")
    stale = []
    for name in ("Old", "Older", "Oldest"):
        folder = env.assets / f"{name} (2024) {{tmdb-500}}"
        folder.mkdir()
        (folder / "poster.jpg").write_bytes(b"o")
        stale.append(folder / "poster.jpg")
    # Remove empties a folder before a locked asset dir refuses it: lock each folder
    return stale, [p.parent for p in stale] if mode == "remove" else [env.assets]


@contextlib.contextmanager
def _locked(folders, mode=0o555):
    for folder in folders:
        folder.chmod(mode)
    try:
        yield
    finally:
        for folder in folders:
            folder.chmod(0o755)


@_ROOT
@pytest.mark.parametrize("mode", ["remove", "move"])
@pytest.mark.parametrize(
    "pass_, what, flags",
    [
        ("orphan_assets", "Orphan cleanup", [True, None]),
        ("stale_duplicates", "Stale-duplicate cleanup", [None, True]),
    ],
    ids=["orphan", "stale"],
)
def test_a_pass_that_cannot_clean_its_assets_logs_one_error(
    env, pass_, what, flags, mode
):
    left, locked = _stuck_three(env, pass_, mode)
    m = _module(env, **{f"{pass_}_enabled": True, f"{pass_}_mode": mode})
    m.logger = StubLogger()
    with _locked(locked):
        stats = m._run_asset_passes()

    [error] = m.logger.messages["error"]
    assert error.startswith(
        f"{what} left 3 asset(s) in place, such as: Failed to {mode} "
    )
    assert error.endswith("; per-item detail at debug level.")
    debug = m.logger.messages["debug"]
    assert len([d for d in debug if d.startswith(f"Failed to {mode} ")]) == 3
    assert [s.get("incomplete") for s in stats] == flags
    assert all(p.exists() for p in left)


@_ROOT
def test_a_single_delete_that_fails_still_logs_why(env):
    gone = _asset(env, "Gone Movie (2019).jpg")
    logger = StubLogger()
    with _locked([env.assets]):
        outcome, _ = delete_orphan_asset(env.db, str(gone), env.cfg, logger)

    assert outcome == "failed"
    assert [e.split(": [Errno 13]")[0] for e in logger.messages["error"]] == [
        f"Failed to remove {gone}"
    ]


class _CancelAfterFirst(StubLogger):
    """The user cancels right after the first asset is cleaned."""

    def __init__(self, module, tag):
        super().__init__()
        self._module, self._tag = module, tag

    def info(self, *args, **kwargs):
        super().info(*args, **kwargs)
        if args and args[0].startswith(f"  [{self._tag}] "):
            self._module._cancel_event.set()


@pytest.mark.parametrize(
    "pass_, tag",
    [("orphan_assets", "REMOVED"), ("stale_duplicates", "STALE REMOVED")],
    ids=["orphan", "stale"],
)
def test_a_cancel_stops_a_pass_between_assets(env, monkeypatch, pass_, tag):
    flagged, _ = _stuck_three(env, pass_, "remove")
    m = _module(env, **{f"{pass_}_enabled": True, f"{pass_}_mode": "remove"})
    m.mode, m.plex_path = "nothing", ""
    m._cancel_event = threading.Event()
    m.logger = _CancelAfterFirst(m, tag)
    _no_notifications(monkeypatch)

    m.run()  # no failure raised, so the job records the cancel

    assert sorted(p.exists() for p in flagged) == [False, True, True]


@_ROOT
def test_a_folder_inside_an_asset_dir_the_scan_cannot_list_is_a_warning(
    env, monkeypatch
):
    """A locked recycle bin in the asset dir must not fail every run."""
    gone = _asset(env, "Gone Movie (2019).jpg")
    unread = env.assets / "#recycle"
    unread.mkdir()
    (unread / "Other (2001).jpg").write_bytes(b"x")
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")
    m.mode, m.plex_path, m.logger = "nothing", "", StubLogger()
    _no_notifications(monkeypatch)
    with _locked([unread], 0):
        m.run()

    assert m.logger.messages["error"] == []
    assert (
        "The orphan scan could not list 1 folder(s) inside the asset dirs, such as "
        f"{unread} (Permission denied); their assets were not checked."
    ) in m.logger.messages["warning"]
    assert not gone.exists()  # the folders it could read are still cleaned
    assert (unread / "Other (2001).jpg").exists()


@_ROOT
@pytest.mark.parametrize(
    "pass_, scan",
    [("orphan_assets", "orphan"), ("stale_duplicates", "stale-duplicate")],
    ids=["orphan", "stale"],
)
def test_an_asset_dir_a_scan_cannot_list_fails_the_run(env, pass_, scan):
    _seed(env.db, "k3", "Some Film (2024)", tmdb=500, folder="New (2024) {tmdb-500}")
    m = _module(env, **{f"{pass_}_enabled": True, f"{pass_}_mode": "remove"})
    m.mode, m.plex_path, m.logger = "nothing", "", StubLogger()
    with _locked([env.assets], 0), pytest.raises(AssetsLeft):
        m.run()

    assert m.logger.messages["error"] == [
        f"The {scan} scan could not list 1 asset dir(s), such as {env.assets} "
        "(Permission denied); their assets were not checked."
    ]


class _ConfigLostAt(StubLogger):
    """config.yml turns unreadable after the ``n``-th info line starting with ``at``."""

    def __init__(self, at, n):
        super().__init__()
        self._at, self._n = at, n

    @property
    def lost(self):
        return self._n <= 0

    def info(self, *args, **kwargs):
        super().info(*args, **kwargs)
        if args and args[0].startswith(self._at):
            self._n -= 1


_LOST = (
    "Cannot authorize paths against the allowed roots (config.yml: mapping values "
    "are not allowed here); skipping cleanup instead of acting on unverified paths"
)


@pytest.mark.parametrize(
    "cleaned", [0, 1, 3], ids=["once-found", "after-one", "before-the-sweep"]
)
@pytest.mark.parametrize(
    "pass_, what, tag",
    [
        ("orphan_assets", "Orphan cleanup", "REMOVED"),
        ("stale_duplicates", "Stale-duplicate cleanup", "STALE REMOVED"),
    ],
    ids=["orphan", "stale"],
)
def test_a_config_lost_mid_pass_is_one_error_naming_it(
    env, monkeypatch, pass_, what, tag, cleaned
):
    flagged, _ = _stuck_three(env, pass_, "remove")
    m = _module(env, **{f"{pass_}_enabled": True, f"{pass_}_mode": "remove"})
    at = f"  [{tag}] " if cleaned else "Found 3 "
    m.logger = log = _ConfigLostAt(at, max(cleaned, 1))

    def load_config():
        if log.lost:
            raise ConfigError("config.yml: mapping values are not allowed here")
        return env.cfg

    monkeypatch.setattr("backend.util.config.load_config", load_config)

    stats = m._run_asset_passes()

    left = 3 - cleaned
    assert log.messages["error"] == [
        f"{what} left {left} asset(s) in place, such as: {_LOST}; "
        "per-item detail at debug level."
        if left
        else f"{_LOST}."  # only the empty-dir sweep found it
    ]
    assert (True in [s.get("incomplete") for s in stats]) == bool(left)
    kept = sorted(p.exists() for p in flagged)
    assert kept == [False] * cleaned + [True] * left


def test_a_folder_gone_before_the_orphan_scan_reaches_it_is_no_error(env, monkeypatch):
    _asset(env, "Gone Movie (2019).jpg")
    renamed = env.assets / "Old Name (2001)"
    renamed.mkdir()
    walk = os.walk

    def renamed_mid_walk(top, **kwargs):
        for step in walk(top, **kwargs):
            yield step
            if renamed.exists():  # after the asset dir's listing, before the descent
                renamed.rmdir()

    monkeypatch.setattr(os, "walk", renamed_mid_walk)
    m = _module(env, orphan_assets_enabled=True)
    m.mode, m.plex_path, m.logger = "nothing", "", StubLogger()
    _no_notifications(monkeypatch)

    m.run()

    logged = m.logger.messages["error"] + m.logger.messages["warning"]
    assert [line for line in logged if "could not list" in line] == []
    assert not renamed.exists()


@_ROOT
@pytest.mark.parametrize("bloat", ["plex-unreadable", "files-left"])
def test_a_run_whose_bloat_and_asset_passes_both_fall_short_names_both(
    env, monkeypatch, tmp_path, bloat
):
    gone = _asset(env, "Gone Movie (2019).jpg")
    bundle = tmp_path / "plex" / "Metadata" / "Movies" / "a" / "x.bundle"
    posters = bundle / "Uploads" / "posters"
    posters.mkdir(parents=True)
    (posters / "q").write_bytes(b"b")
    m = _module(env, orphan_assets_enabled=True, orphan_assets_mode="remove")
    m.mode, m.plex_path, m.logger = "remove", str(tmp_path / "plex"), StubLogger()
    m.working_dir = str(tmp_path)
    if bloat == "plex-unreadable":
        monkeypatch.setattr(m, "_get_plex_server", lambda: None)
    else:
        monkeypatch.setattr(m, "_plex_db_path", lambda: "plex.db")
        monkeypatch.setattr(m, "_query_in_use_images", lambda db_path: {"x"})
    both, phrase = {
        "plex-unreadable": (PlexUnreadableAssetsLeft, "Plex data could not be read"),
        "files-left": (
            FilesAndAssetsLeft,
            "some files could not be moved, restored or removed",
        ),
    }[bloat]
    with _locked([env.assets, posters]), pytest.raises(both) as raised:
        m.run()

    assert str(raised.value) == (
        f"{phrase}, and the orphan or stale-duplicate pass could not finish"
    )

    assert (gone.exists(), (posters / "q").exists()) == (True, True)


@_ROOT
def test_scan_names_a_folder_it_could_not_list(env):
    """The page warns that its stale and orphan lists skipped that folder."""
    locked = env.assets / "Locked (2020)"
    locked.mkdir()
    locked.chmod(0o000)
    try:
        result = scan_kometa_assets(env.db, _logger(), force=True)
    finally:
        locked.chmod(0o755)

    assert result["unlisted"] == [
        f"The orphan scan could not list 1 folder(s) inside the asset dirs, such as "
        f"{locked} (Permission denied); their assets were not checked."
    ]


@_ROOT
def test_scan_names_an_asset_dir_it_could_not_list(env):
    env.assets.chmod(0o000)
    try:
        result = scan_kometa_assets(env.db, _logger(), force=True)
    finally:
        env.assets.chmod(0o755)

    assert result["unlisted"] == [
        f"The {scan} scan could not list 1 asset dir(s), such as {env.assets} "
        "(Permission denied); their assets were not checked."
        for scan in ("stale-duplicate", "orphan")
    ]
