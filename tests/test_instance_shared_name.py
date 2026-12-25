"""Two *arr apps that already share one name: the sync takes the first and says what to do about the other."""

import contextlib

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.api import instances as inst  # noqa: E402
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


@pytest.fixture
def sync(db, monkeypatch):
    """Sync apps of these types, all named Main: the titles cached, and the warnings."""

    def run(*kinds, off=()):
        config = ChubConfig()
        for kind in kinds:
            getattr(config.instances, kind)["Main"] = InstanceDetail(
                url=f"http://{kind}", api="k", enabled=kind not in off
            )
        config.poster_renamerr.instances = ["Main"]  # else the cache leaves a Lidarr out
        for module in ("backend.util.config", "backend.util.connector", "backend.api.instances"):
            monkeypatch.setattr(f"{module}.load_config", lambda *_a: config)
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


@pytest.mark.parametrize("kind, why", [("radarr", None), ("sonarr", WHY.format("Radarr"))], ids=["first", "second"])
def test_the_instances_page_gets_the_reason_for_the_second_app_only(db, sync, kind, why):
    sync("radarr", "sonarr")
    db.sync_state.mark_synced("sonarr", "Main")  # from before the Radarr took the name
    app = FastAPI()
    app.state.logger, app.state.db = StubLogger(), db
    app.include_router(inst.router)

    stats = TestClient(app).get("/api/instances/Main/stats", params={"service_type": kind})

    data = stats.json()["data"]
    assert data["not_cached"] == why
    assert (data["snapshot_age_seconds"] is None) == bool(why)
