"""A logged error reaches the failing module's own channel once, in short, through the real handler and send."""

import io
import logging
import zipfile
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import config as config_api, notifications as notifications_api, system as system_api
from backend.util import notification
from backend.util.notification import (
    ALERT_WINDOW_SECONDS,
    ALERTS_PER_MODULE,
    ErrorNotifyHandler,
    NotificationManager,
)
from backend.util.notification_embeds import RED
from backend.util.public_error import log_failure

WEBHOOK = "https://discord.com/api/webhooks/1/tok"


@pytest.fixture
def alerts(monkeypatch):
    """log(module) is that module's logger; posted holds the embeds Discord took, urls where; status is its answer."""
    config = {"notifications": {"destinations": [
        {"id": "d", "method": "discord", "enabled": True, "modules": ["tagarr", "main", "cl2k_maker"],
         "events": {"success": False, "failure": True}, "config": {"webhook": WEBHOOK}},
    ]}}
    state = SimpleNamespace(posted=[], urls=[], clock=1000.0, status=204)

    def post(_manager, url, payload, *_a, **_k):
        if state.status == 204:
            state.posted += payload["embeds"]
            state.urls.append(url)
        return SimpleNamespace(status_code=state.status, text="", json=dict)

    monkeypatch.setattr(NotificationManager, "safe_post", post)
    monkeypatch.setattr(notification.time, "monotonic", lambda: state.clock)
    handler = ErrorNotifyHandler(config, logger=logging.getLogger("chub.notification"))

    def log(module):
        logger = logging.getLogger(module)
        monkeypatch.setattr(logger, "handlers", [handler])
        monkeypatch.setattr(logger, "propagate", False)
        return logger

    state.log = log
    return state


def test_an_error_a_helper_file_logs_alerts_as_its_module(alerts):
    log_failure(alerts.log("tagarr"), "Tagarr failed: Radarr did not answer", OSError())

    [embed] = alerts.posted
    assert (embed["title"], embed["color"]) == ("Tagarr: error", RED)
    assert embed["description"] == (
        "Tagarr failed: Radarr did not answer\nDetails: see the server log"
    )


def test_another_modules_error_stays_out_of_this_channel(alerts):
    log_failure(alerts.log("nohl"), "Nohl failed", OSError())
    assert alerts.posted == []


def test_an_alert_names_the_error_and_leaves_its_traceback_in_the_log(alerts):
    try:
        raise ValueError("no such profile")
    except ValueError:
        alerts.log("tagarr").error("Sync stopped", exc_info=True)

    [embed] = alerts.posted
    text, _, hint = embed["description"].rpartition("\n")
    assert (text, hint) == ("Sync stopped\nValueError: no such profile", "Details: see the server log")


def test_a_key_in_an_error_is_not_sent(alerts):
    alerts.log("tagarr").error("GET http://radarr/api?apikey=0123456789abcdef0123456789abcdef failed")
    assert "0123456789abcdef" not in alerts.posted[0]["description"]


def test_a_repeated_error_alerts_once_an_hour(alerts):
    log = alerts.log("tagarr")
    for address in ("0x10a4f", "0x20b5e"):
        log.error("Cannot reach <Connection object at %s>", address)
    assert len(alerts.posted) == 1

    alerts.clock += ALERT_WINDOW_SECONDS
    log.error("Cannot reach <Connection object at 0x30c6d>")
    assert len(alerts.posted) == 2


def test_the_blank_line_after_an_error_is_no_alert(alerts):
    log = alerts.log("tagarr")
    log.error("\n\nAn error occurred:\n")
    log.error("\n\n")

    [embed] = alerts.posted
    assert embed["description"].startswith("An error occurred:")


def test_an_alert_discord_refused_is_tried_again_and_costs_none_of_the_hours_five(alerts):
    log = alerts.log("tagarr")
    alerts.status = 500
    for number in range(ALERTS_PER_MODULE):
        log.error("File %s could not be written", number)
    assert alerts.posted == []

    alerts.status = 204
    log.error("File 0 could not be written")
    log.error("File 0 could not be written")
    [embed] = alerts.posted
    assert embed["description"].splitlines() == ["File 0 could not be written", "Details: see the server log"]


def test_the_last_alert_of_the_hour_says_so(alerts):
    log = alerts.log("tagarr")
    for number in range(ALERTS_PER_MODULE + 3):
        log.error("File %s could not be written", number)

    assert len(alerts.posted) == ALERTS_PER_MODULE
    hints = [embed["description"].splitlines()[-1] for embed in alerts.posted]
    assert hints[:-1] == ["Details: see the server log"] * (ALERTS_PER_MODULE - 1)
    assert hints[-1] == "Details: see the server log. More errors this hour may only be there."


@pytest.fixture
def api(alerts, tmp_path, monkeypatch):
    """CHUB's own settings API on an empty config, started before any destination was saved."""
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    app = FastAPI()
    app.state.logger, app.state.db = logging.getLogger("chub.notification"), None
    monkeypatch.setattr(app.state.logger, "get_adapter", lambda _source: app.state.logger, raising=False)
    for router in (config_api.router, notifications_api.router, system_api.router):
        app.include_router(router)
    yield TestClient(app)
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, ErrorNotifyHandler)]:
        root.removeHandler(handler)


def _destination(webhook):
    return {"method": "discord", "modules": ["tagarr"], "config": {"webhook": webhook},
            "events": {"success": False, "failure": True}}


def test_a_saved_destination_gets_the_next_alert_without_a_restart(alerts, api):
    log, other = logging.getLogger("tagarr"), WEBHOOK.replace("/1/", "/2/")
    log.error("Before any destination")

    saved = api.post("/api/notifications/destinations", json=_destination(WEBHOOK)).json()
    log.error("After the first")
    path = f"/api/notifications/destinations/{saved['data']['destination']['id']}"
    changed = api.put(path, json=_destination(other))
    log.error("After the change")
    deleted = api.delete(path)
    log.error("After the delete")

    assert (changed.status_code, deleted.status_code) == (200, 200)

    assert alerts.urls == [WEBHOOK, other]
    assert [embed["description"].splitlines()[0] for embed in alerts.posted] == [
        "After the first", "After the change"
    ]


def test_a_save_repeats_an_alert_only_for_a_changed_destination(alerts, api):
    log, other = logging.getLogger("tagarr"), WEBHOOK.replace("/1/", "/2/")
    saved = api.post("/api/notifications/destinations", json=_destination(WEBHOOK)).json()
    log.error("Radarr is down")

    unrelated = api.post("/api/config", json={"general": {"max_logs": 5}})
    log.error("Radarr is down")
    assert (unrelated.status_code, alerts.urls) == (200, [WEBHOOK])

    path = f"/api/notifications/destinations/{saved['data']['destination']['id']}"
    changed = api.put(path, json=_destination(other))
    log.error("Radarr is down")
    assert (changed.status_code, alerts.urls) == (200, [WEBHOOK, other])


def _restore(api, settings):
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as backup:
        backup.writestr("config.yml", yaml.safe_dump(settings))
    return api.post("/api/restore", files={"file": ("backup.zip", held.getvalue())})


def _post_settings(api, settings):
    return api.post("/api/config", json=settings)


@pytest.mark.parametrize("send", [_restore, _post_settings])
def test_a_destination_in_whole_settings_gets_the_next_alert_without_a_restart(alerts, api, send):
    done = send(api, {"notifications": {"destinations": [{"id": "d1", **_destination(WEBHOOK)}]}})
    logging.getLogger("tagarr").error("After the settings arrived")

    assert done.status_code == 200
    assert alerts.urls == [WEBHOOK]
