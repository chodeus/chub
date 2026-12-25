"""Two *arr apps that already share one name: the sync takes the first and says what to do about the other."""

import contextlib

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.api import instances as inst  # noqa: E402
from backend.util import job_processor  # noqa: E402
from backend.util.config import ChubConfig, InstanceDetail  # noqa: E402
from backend.util.connector import Connector, build_sync_instance_map  # noqa: E402
from backend.util.database import ChubDB  # noqa: E402
from tests.conftest import StubLogger  # noqa: E402

TITLES = {"radarr": "Dune", "sonarr": "Severance", "lidarr": "Prince"}
WHY = (
    "The {} instance is also named 'Main', so CHUB does not sync this one and its media is "
    "missing. Rename one of the two."
)


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


class _App:
    """An app with one item in its library."""

    def __init__(self, instance):
        self.instance_type = instance.type.capitalize()

    def is_connected(self):
        return True

    def get_all_media(self, include_episode=False):
        title = TITLES[self.instance_type.lower()]
        return [
            {
                "title": title,
                "normalized_title": title.lower(),
                "alternate_titles": [],
                "normalized_alternate_titles": [],
                "year": 2021,
                "tmdb_id": 1,
                "folder": title,
                "status": "released",
                "seasons": [],
            }
        ]

    def add_profile_names(self, items):
        pass


@pytest.fixture
def configure(monkeypatch):
    """Configure apps of these types, all named Main; a save changes this config."""

    def run(*kinds, off=()):
        config = ChubConfig()
        for kind in kinds:
            getattr(config.instances, kind)["Main"] = InstanceDetail(
                url=f"http://{kind}", api="k", enabled=kind not in off
            )
        config.poster_renamerr.instances = ["Main"]  # else the cache leaves a Lidarr out
        for module in ("backend.util.config", "backend.util.connector", "backend.api.instances"):
            monkeypatch.setattr(f"{module}.load_config", lambda *_a: config)
        monkeypatch.setattr(inst, "save_config", lambda _config: None)
        return config

    return run


@pytest.fixture
def sync(db, configure, monkeypatch):
    """Sync apps of these types, all named Main: the titles cached, and the warnings."""

    def run(*kinds, off=()):
        config = configure(*kinds, off=off)
        log = StubLogger()
        instance_map = build_sync_instance_map(config, log)
        connector = Connector(db=db, logger=StubLogger(), instance_map=instance_map)
        monkeypatch.setattr(
            connector.connection_manager,
            "get_arr_client",
            lambda instance: contextlib.nullcontext(_App(instance)),
        )
        results = connector.update_arr_database()
        assert [r.success for r in results] == [True] * len(results)
        return [row["title"] for row in db.media.get_all()], log.messages["warning"], len(results)

    return run


@pytest.mark.parametrize(
    "kinds, skipped",
    [
        (("radarr", "sonarr"), {"sonarr": "Radarr"}),
        (("sonarr", "lidarr"), {"lidarr": "Sonarr"}),
        (("radarr", "sonarr", "lidarr"), {"sonarr": "Radarr", "lidarr": "Radarr"}),
        (("radarr", "plex"), {}),
        (("lidarr",), {}),
    ],
    ids=lambda value: "+".join(value) or "none",
)
def test_the_first_app_is_synced_once_and_the_log_names_each_other_one(sync, kinds, skipped):
    titles, warnings, syncs = sync(*kinds)

    assert (titles, syncs) == ([TITLES[kinds[0]]], 1)
    assert warnings == [f"Skipping {kind} 'Main': {WHY.format(app)}" for kind, app in skipped.items()]


def test_an_app_switched_off_still_holds_its_name(sync):
    titles, warnings, syncs = sync("radarr", "sonarr", off=["radarr"])

    assert (titles, syncs) == ([], 0)
    assert warnings == [f"Skipping sonarr 'Main': {WHY.format('Radarr')}"]


def test_a_refresh_with_nothing_else_to_sync_says_why(db, configure, monkeypatch):
    configure("radarr", "sonarr", off=["radarr"])
    monkeypatch.setattr(job_processor, "ChubDB", lambda **_kw: contextlib.nullcontext(db))

    result = job_processor._process_cache_refresh_job({}, StubLogger(), 1)

    why = f"Sonarr 'Main': {WHY.format('Radarr')}"
    assert result["message"] == f"Cache refresh: no instance to sync. {why}"


@pytest.fixture
def client(db):
    app = FastAPI()
    app.state.logger, app.state.db = StubLogger(), db
    app.include_router(inst.router)
    return TestClient(app)


def _rename(client, kind, name):
    body = {"service": kind, "name": name, "url": f"http://{kind}", "api": "k"}
    return client.put("/api/instances/Main", json=body).json()


@pytest.mark.parametrize(
    "renamed, left, listed",
    [
        ("sonarr", "radarr", ["Main", "New"]),
        ("radarr", "sonarr", ["Main", "New"]),
        ("lidarr", "plex", ["Main", "New"]),
        ("plex", "radarr", ["Main"]),  # these lists hold no Plex server
    ],
)
def test_renaming_one_of_the_two_keeps_it_in_each_module_that_used_it(client, configure, renamed, left, listed):
    config = configure(renamed, left)
    config.poster_cleanarr.orphan_instances = ["Main"]

    saved = _rename(client, renamed, "New")

    assert list(getattr(config.instances, renamed)) == ["New"]
    assert list(getattr(config.instances, left)) == ["Main"]
    assert config.poster_renamerr.instances == listed
    assert config.poster_cleanarr.orphan_instances == listed
    assert saved["data"]["refs_kept"] == 2
    assert saved["message"] == (
        "Instance 'New' updated successfully. Another instance is still named 'Main', so the "
        "modules that list 'Main' keep it. Check that each one lists 'New' where you want it."
    )


def test_a_rename_with_no_setting_left_on_the_old_name_gives_no_warning(client, configure):
    config = configure("radarr", "sonarr")
    config.poster_renamerr.instances = []
    unlisted = _rename(client, "sonarr", "TV")
    config.poster_renamerr.instances = ["Main"]
    only_one = _rename(client, "radarr", "Movies")

    for saved, name in ((unlisted, "TV"), (only_one, "Movies")):
        assert saved["message"] == f"Instance '{name}' updated successfully"
        assert saved["data"]["refs_kept"] == 0
    assert config.poster_renamerr.instances == ["Movies"]


@pytest.mark.parametrize("renamed, holder", [("lidarr", "Main"), ("sonarr", "New")], ids=["second", "first"])
def test_a_rename_moves_upgradinatorrs_records_only_with_the_app_they_are_of(
    client, configure, db, renamed, holder
):
    configure("sonarr", "lidarr")  # Upgradinatorr reads the name as the Sonarr
    db.upgradinatorr_progress.record_processed_child("Main", 7, "2")
    db.upgradinatorr_inflight.stage("Main", 7, "3", 5, "Severance S3")
    db.upgradinatorr_grabs.record("Main", [{"download_id": "abc", "media_id": 7}])

    saved = _rename(client, renamed, "New")

    assert saved["data"]["name"] == "New"
    held = {
        name: (
            db.upgradinatorr_progress.get_processed_children(name, 7),
            db.upgradinatorr_inflight.get(name) is not None,
            [grab["download_id"] for grab in db.upgradinatorr_grabs.pending(name)],
        )
        for name in ("Main", "New")
    }
    other = "New" if holder == "Main" else "Main"
    assert held == {holder: ({"2"}, True, ["abc"]), other: (set(), False, [])}


@pytest.mark.parametrize("kind, why", [("radarr", None), ("sonarr", WHY.format("Radarr"))], ids=["first", "second"])
def test_the_instances_page_gets_the_reason_for_the_second_app_only(db, client, sync, kind, why):
    sync("radarr", "sonarr")
    db.sync_state.mark_synced("sonarr", "Main")  # from before the Radarr took the name

    stats = client.get("/api/instances/Main/stats", params={"service_type": kind})

    data = stats.json()["data"]
    assert data["not_cached"] == why
    assert (data["snapshot_age_seconds"] is None) == bool(why)
