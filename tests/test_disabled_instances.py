"""No run or webhook contacts an instance turned off in Settings → Instances."""

import contextlib
import json
import os
from types import SimpleNamespace

import pytest

import backend.modules.labelarr as labelarr_mod
import backend.modules.renameinatorr as renameinatorr_mod
import backend.modules.upgradinatorr as upgradinatorr_mod
from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.plex_maintenance import PlexMaintenance
from backend.modules.poster_cleanarr import (
    PlexTurnedOff,
    PlexTurnedOffAssetsLeft,
    PosterCleanarr,
)
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util import upload_posters
from backend.util.config import ChubConfig, InstanceDetail, PlexScope
from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.scheduler import ChubScheduler
from backend.util.webhook_processor import WebhookProcessor
from tests.conftest import StubLogger
from tests.test_poster_plex_identity import _dune, _items, _Plex, _plex_row, _refresh


def _config(off=(), **named):
    """ChubConfig holding ``named`` instances ({kind: names}); those in ``off`` are turned off."""
    cfg = ChubConfig()
    for kind, names in named.items():
        for name in names:
            getattr(cfg.instances, kind)[name] = InstanceDetail(
                url=f"http://{name}", api="k", enabled=name not in off
            )
    return cfg


def _module(cls, cfg):
    """``cls`` on ``cfg``, without the config load of its constructor."""
    m = object.__new__(cls)
    m._cancel_event = None
    m.logger = StubLogger()
    m.full_config = cfg
    m.config = getattr(cfg, cls.__module__.rsplit(".", 1)[1])
    return m


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"), quiet=True) as database:
        yield database


@pytest.fixture
def contacted(monkeypatch):
    """The URL of every *arr or Plex a module opened; none of them answers."""
    urls = []

    def open_client(url, *_a, **_k):
        urls.append(url)
        return SimpleNamespace(connect_status=False, is_connected=lambda: False)

    monkeypatch.setattr(renameinatorr_mod, "create_arr_client", open_client)
    monkeypatch.setattr(upgradinatorr_mod, "create_arr_client", open_client)
    monkeypatch.setattr(labelarr_mod, "PlexClient", open_client)
    monkeypatch.setattr(
        "backend.util.plex.connect_plex_with_retry",
        lambda url, *_a, **_k: urls.append(url),
    )
    return urls


def test_renameinatorr_skips_an_instance_turned_off(contacted):
    cfg = _config(off=["radarr_off"], radarr=["radarr_on", "radarr_off"])
    cfg.renameinatorr.instances = ["radarr_on", "radarr_off"]
    m = _module(renameinatorr_mod.Renameinatorr, cfg)

    m.run()

    assert contacted == ["http://radarr_on"]
    assert "radarr_off: disabled; skipping." in m.logger.messages["info"]


def test_upgradinatorr_skips_an_instance_turned_off(contacted):
    cfg = _config(off=["sonarr_off"], sonarr=["sonarr_on", "sonarr_off"])
    cfg.upgradinatorr.instances_list = [
        SimpleNamespace(instance=name, enabled=True) for name in ("sonarr_on", "sonarr_off")
    ]
    m = _module(upgradinatorr_mod.Upgradinatorr, cfg)

    m.run()

    assert contacted == ["http://sonarr_on"]
    assert "sonarr_off: disabled; skipping." in m.logger.messages["info"]


def _labelarr(db, monkeypatch, cfg, app_instance, *plex_instances):
    """A Labelarr run labelling "kids" from ``app_instance``; the cached film has the tag."""
    monkeypatch.setattr("backend.util.connector.load_config", lambda: cfg)
    monkeypatch.setattr(Connector, "update_arr_database", lambda self: [])
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: None
    )
    monkeypatch.setattr(labelarr_mod, "ChubDB", lambda logger=None: contextlib.nullcontext(db))
    film = {"title": "Dune", "normalized_title": "dune", "tags": ["kids"]}
    db.media.upsert(film, "movie", "radarr", app_instance)
    cfg.labelarr.mappings = [
        SimpleNamespace(
            app_instance=app_instance,
            labels=["kids"],
            plex_instances=[
                SimpleNamespace(instance=name, library_names=["Movies"])
                for name in plex_instances
            ],
        )
    ]
    m = _module(labelarr_mod.Labelarr, cfg)
    m.run()
    return m.logger.messages["info"]


def test_labelarr_writes_no_labels_from_an_arr_turned_off(db, monkeypatch, contacted):
    cfg = _config(off=["radarr_off"], radarr=["radarr_off"], plex=["plex_on"])

    said = _labelarr(db, monkeypatch, cfg, "radarr_off", "plex_on")

    assert contacted == []
    assert "radarr_off: disabled; skipping." in said


def test_labelarr_writes_no_labels_to_a_plex_turned_off(db, monkeypatch, contacted):
    cfg = _config(off=["plex_off"], radarr=["radarr_on"], plex=["plex_on", "plex_off"])

    said = _labelarr(db, monkeypatch, cfg, "radarr_on", "plex_off", "plex_on")

    assert contacted == ["http://plex_on"]
    assert "plex_off: disabled; skipping." in said


@pytest.fixture
def plexes(db, tmp_path, monkeypatch):
    """Dune on plex1 and plex2, both uploaded to: its row id, the config, each server's calls."""
    cfg = _config(plex=["plex1", "plex2"], radarr=["radarr_main"])
    scopes = [
        PlexScope(instance=name, library_names=["Movies"], add_posters=True)
        for name in ("plex1", "plex2")
    ]
    cfg.poster_renamerr.plex_scope = cfg.asset_renamerr.plex_scope = scopes
    cfg.poster_renamerr.instances = ["radarr_main"]
    cfg.poster_renamerr.apply_method = cfg.asset_renamerr.apply_method = "plex"
    for name in ("plex1", "plex2"):
        _refresh(db, "Movies", _plex_row(instance_name=name), server=name)
    servers = {"http://plex1": _Plex(), "http://plex2": _Plex()}
    monkeypatch.setattr(upload_posters, "load_config", lambda: cfg)
    monkeypatch.setattr(upload_posters, "PlexClient", lambda url, *_a: servers[url])
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: None
    )
    return SimpleNamespace(
        dune=_dune(db, tmp_path),
        cfg=cfg,
        calls=lambda: [len(server.calls) for server in servers.values()],
        turn=lambda name, on: setattr(cfg.instances.plex[name], "enabled", on),
    )


def _upload(db, row_id):
    logger = StubLogger()
    up = upload_posters.PosterUploader(db, logger=logger, manifest={"media_cache": [row_id]})
    return up.run(), logger.messages["info"]


def test_a_poster_waits_for_a_plex_turned_off_until_it_is_on_again(db, plexes):
    plexes.turn("plex2", False)
    first, said = _upload(db, plexes.dune)
    while_off, on_record = plexes.calls(), _items(db, plexes.dune)
    plexes.turn("plex2", True)

    _upload(db, plexes.dune)

    assert first["success"] is True
    assert "plex2: disabled; skipping." in said
    assert (while_off, list(on_record)) == ([1, 0], ["plex1/Movies"])
    assert plexes.calls() == [1, 1]


def test_a_plex_turned_off_and_on_again_keeps_the_poster_it_has(db, plexes):
    _upload(db, plexes.dune)
    plexes.turn("plex2", False)
    _upload(db, plexes.dune)
    plexes.turn("plex2", True)

    _upload(db, plexes.dune)

    assert plexes.calls() == [1, 1]


def test_an_upload_with_every_plex_turned_off_says_so(db, plexes):
    plexes.turn("plex1", False)
    plexes.turn("plex2", False)

    result, _said = _upload(db, plexes.dune)

    assert plexes.calls() == [0, 0]
    assert (result["success"], result["error_code"]) == (False, "NO_ENABLED_INSTANCES")
    assert result["message"] == (
        "Every Plex server to upload to is turned off in Settings → Instances"
    )


def test_poster_renamerr_stages_a_poster_again_only_once_that_plex_is_on(db, plexes, tmp_path):
    source = tmp_path / "source.jpg"
    source.write_bytes(b"poster-bytes")
    db.media.execute_query(
        "UPDATE media_cache SET original_file=?, source_file_hash=?, uploaded_items=? WHERE id=?",
        (
            str(source),
            upload_posters.file_sha256(str(source)),
            json.dumps({"plex1/Movies": "7:plex://movie/a"}),
            plexes.dune,
        ),
    )
    m = _module(PosterRenamerr, plexes.cfg)
    m._needs_staging = lambda _row, _db: True

    plexes.turn("plex2", False)
    while_off = m.get_matched_assets(db)
    plexes.turn("plex2", True)
    on_again = m.get_matched_assets(db)

    assert ([row["id"] for row in while_off], [row["id"] for row in on_again]) == (
        [],
        [plexes.dune],
    )


def test_a_library_name_two_servers_share_stays_unclaimed_with_one_turned_off(db, plexes):
    """A record from before servers were named cannot say which one its "Movies" is."""
    db.media.execute_query(
        "UPDATE media_cache SET uploaded_libraries='[\"Movies\"]', file_hash='h', file_mtime=? WHERE id=?",
        (
            os.stat(db.media.get_by_id(plexes.dune)["renamed_file"]).st_mtime,
            plexes.dune,
        ),
    )
    plexes.turn("plex2", False)

    _upload(db, plexes.dune)

    assert plexes.calls() == [1, 0]


@pytest.fixture
def art(db, plexes, monkeypatch):
    """run() applies Dune's logo to Plex; ``.sent`` names each server that got it."""
    sent = []

    def client(url, *_a):
        return SimpleNamespace(
            is_connected=lambda: True,
            section_type=lambda _library: "movie",
            find_live=lambda *_a: ([], []),
            upload_logo=lambda *_a, **_k: sent.append(url.removeprefix("http://")) or True,
        )

    monkeypatch.setattr("backend.modules.asset_direct_apply.PlexClient", client)
    plexes.cfg.asset_renamerr.asset_types = ["logo"]
    plexes.cfg.asset_renamerr.sources = ["local"]
    media = [{**db.media.get_by_id(plexes.dune), "status": "released", "has_content": 1}]

    def module():
        m = _module(AssetRenamerr, plexes.cfg)
        m._plex_clients = {}
        monkeypatch.setattr(m, "_gather_media", lambda _db: media)
        monkeypatch.setattr(
            m, "_resolve_source", lambda *_a, **_k: ("fanart", None, "http://x/logo.png")
        )
        return m

    def run():
        m = module()
        m.match_and_apply_assets(db)
        return m.logger.messages["info"]

    row = lambda kind="media": db.media_asset_matches.get_one(  # noqa: E731
        kind, media[0]["id"], "logo"
    )
    return SimpleNamespace(run=run, sent=sent, media=media, row=row, module=module)


def test_art_waits_for_a_plex_turned_off_until_it_is_on_again(plexes, art):
    plexes.turn("plex2", False)
    said = art.run()
    while_off = list(art.sent)
    plexes.turn("plex2", True)

    art.run()

    assert "plex2: disabled; skipping." in said
    assert (while_off, art.sent) == (["plex1"], ["plex1", "plex2"])
    assert json.loads(art.row()["applied_libraries"]) == ["plex1/Movies", "plex2/Movies"]


def test_art_for_a_plex_turned_off_is_not_recorded_as_failed(plexes, art):
    plexes.turn("plex1", False)
    plexes.turn("plex2", False)

    said = art.run()

    assert (art.sent, art.row()) == ([], None)
    assert (
        "Did not apply art to 1 item(s): their Plex server is turned off in "
        "Settings → Instances"
    ) in said


@pytest.fixture
def dune_only_on_plex2(db, plexes):
    """Dune's one copy is on plex2, which is turned off; plex1 is on and holds another film."""
    _refresh(db, "Movies", _plex_row("9", title="Alien", guids={"tmdb": "348"}))
    plexes.turn("plex2", False)


def test_art_for_a_film_only_on_a_plex_turned_off_is_not_recorded_as_failed(
    art, dune_only_on_plex2
):
    said = art.run()

    assert (art.sent, art.row()) == ([], None)
    assert (
        "Did not apply art to 1 item(s): their Plex server is turned off in "
        "Settings → Instances"
    ) in said


def test_art_a_plex_turned_off_holds_is_not_sent_to_it_again(db, plexes, art):
    """Its record outlasts an upload to a server that is on meanwhile."""
    for scope in plexes.cfg.asset_renamerr.plex_scope:
        scope.library_names = []
    art.run()
    plexes.turn("plex2", False)
    _refresh(db, "4K", _plex_row("70", library_name="4K"))
    art.run()
    plexes.turn("plex2", True)

    art.run()

    assert art.sent == ["plex1", "plex2", "plex1"]


def test_a_collection_of_a_plex_turned_off_gets_no_art(plexes, art):
    """A collection's art goes to its own server, whatever the others are."""
    art.media[0].update(asset_type="collection", instance_name="plex2", library_name="Movies")
    plexes.turn("plex2", False)

    art.run()

    assert (art.sent, art.row("collection")) == ([], None)


def test_art_picked_for_a_plex_turned_off_says_why_it_did_not_land(
    db, art, dune_only_on_plex2, tmp_path
):
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"logo")

    applied, detail = art.module().apply_chosen_asset(
        db, "media", art.media[0], "logo", str(logo)
    )

    assert (applied, art.sent) == (False, [])
    assert detail == "its Plex server is turned off in Settings → Instances"


def test_art_picked_for_a_collection_of_a_plex_turned_off_says_why(
    db, plexes, art, tmp_path
):
    db.collection.upsert({"title": "Dune", "library_name": "Movies"}, "plex2")
    plexes.turn("plex2", False)
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"logo")

    applied, detail = art.module().apply_chosen_asset(
        db, "collection", db.collection.get_by_instance("plex2")[0], "logo", str(logo)
    )

    assert (applied, art.sent) == (False, [])
    assert detail == "its Plex server is turned off in Settings → Instances"


def test_the_scheduled_health_check_leaves_an_instance_turned_off_alone(
    tmp_path, monkeypatch
):
    cfg = _config(off=["plex1", "sonarr1"], plex=["plex1"], radarr=["radarr1"], sonarr=["sonarr1"])
    asked = []
    monkeypatch.setattr("backend.util.config.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.ssrf_guard.is_safe_url", lambda _url: (True, "ok"))
    monkeypatch.setattr(
        "requests.get",
        lambda url, **_k: asked.append(url) or SimpleNamespace(ok=True, status_code=200),
    )
    real_db = ChubDB(StubLogger(), db_path=str(tmp_path / "health.db"), quiet=True)
    monkeypatch.setattr("backend.util.database.ChubDB", lambda **_k: real_db)
    scheduler = object.__new__(ChubScheduler)
    scheduler.logger = StubLogger()

    scheduler._write_health_snapshot()

    assert asked == ["http://radarr1/api/v3/system/status"]


def _maintenance(tmp_path, off=()):
    cfg = _config(off=off, plex=["plex1", "plex2"])
    cfg.plex_maintenance.instances = ["plex1", "plex2"]
    cfg.plex_maintenance.empty_trash = cfg.plex_maintenance.optimize_db = True
    cfg.plex_maintenance.photo_transcoder = True
    m = _module(PlexMaintenance, cfg)
    m.plex_path = str(tmp_path / "plex")
    cached = tmp_path / "plex" / "Cache" / "PhotoTranscoder" / "a" / "x.jpg"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"x")
    return m, cached


def test_plex_maintenance_asks_nothing_of_a_plex_turned_off(tmp_path, contacted, monkeypatch):
    monkeypatch.setattr(
        "backend.modules.plex_maintenance.NotificationManager",
        lambda *_a, **_k: SimpleNamespace(send_notification=lambda _o: None),
    )
    m, cached = _maintenance(tmp_path, off=["plex1"])

    m.run()

    assert contacted == []
    assert "plex1: disabled; skipping Empty Trash, Optimize DB." in m.logger.messages["info"]
    assert m.logger.messages["error"] == []
    assert not cached.exists()


def _cleanarr(tmp_path, mode="report", assets_left=False):
    """A run whose first Plex, plex1, is turned off; plex2 is on."""
    (tmp_path / "plex" / "Metadata").mkdir(parents=True)
    cfg = _config(off=["plex1"], plex=["plex1", "plex2"])
    cfg.poster_cleanarr.instances = ["plex1", "plex2"]
    m = _module(PosterCleanarr, cfg)
    m.mode, m.plex_path, m.working_dir = mode, str(tmp_path / "plex"), str(tmp_path)
    m.passes = []
    stats = {"count": 0, "total_size": 0, "incomplete": assets_left}
    m._run_asset_passes = lambda: m.passes.append(mode) or (stats, stats)
    return m


@pytest.mark.parametrize("mode", ["report", "move", "remove"])
def test_poster_cleanarr_reads_no_database_of_a_plex_turned_off(
    tmp_path, contacted, monkeypatch, mode
):
    """Nor another server's, against which every image here would be bloat."""
    m = _cleanarr(tmp_path, mode)
    copied = []
    monkeypatch.setattr(m, "_copy_plex_db", lambda *a: copied.append(a) or True)

    with pytest.raises(PlexTurnedOff) as raised:
        m.run()

    assert (contacted, copied, m.passes) == ([], [], [mode])
    assert str(raised.value) == "its Plex server is turned off in Settings → Instances"
    assert m.logger.messages["error"] == [
        "plex1: disabled in Settings → Instances; skipping the bloat image pass."
    ]


def test_poster_cleanarr_names_both_reasons_when_the_asset_passes_fall_short(tmp_path, contacted):
    with pytest.raises(PlexTurnedOffAssetsLeft):
        _cleanarr(tmp_path, assets_left=True).run()


def test_poster_cleanarr_still_restores_with_plex_turned_off(tmp_path):
    m = _cleanarr(tmp_path, "restore")

    m.run()

    assert m.passes == ["restore"]


@pytest.mark.parametrize(
    "off, asked, found, slept",
    [(["plex1", "plex2"], [], True, []), (["plex2"], ["http://plex1"] * 2, False, [30])],
    ids=["every-plex-off", "one-off"],
)
def test_a_webhook_waits_for_no_plex_turned_off(monkeypatch, off, asked, found, slept):
    cfg = _config(off=off, plex=["plex1", "plex2"])
    calls, naps = [], []

    def server(url, _token, **_k):
        calls.append(url)
        return SimpleNamespace(library=SimpleNamespace(sections=lambda: []))

    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.ssrf_guard.is_safe_url", lambda _url: (True, "ok"))
    monkeypatch.setattr("plexapi.server.PlexServer", server)
    monkeypatch.setattr("time.sleep", naps.append)
    wp = WebhookProcessor(logger=StubLogger())
    wp.initial_delay, wp.max_retries = 30, 0

    got = wp.wait_for_plex_availability("Dune", year=2021)

    assert (got, calls, naps) == (found, asked, slept)
