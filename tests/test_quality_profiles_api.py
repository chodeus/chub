"""The profile pickers' endpoint: each *arr's quality profiles, None for one that is disabled or can't be read."""

import json

import pytest
import requests

from backend.api import instances as instances_mod
from backend.util.config import ChubConfig, InstanceDetail

PROFILES = [
    {"id": 1, "name": "Main", "upgradeAllowed": True, "items": []},
    {"id": 2, "name": "FEL ", "upgradeAllowed": False, "items": []},
]


class _Log:
    def __init__(self):
        self.lines = []

    def warning(self, message, *args):
        self.lines.append(message % args)


def _answer(status=200, body=PROFILES):
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


@pytest.fixture
def ask(monkeypatch):
    """The endpoint's answer for these instances, with ``get`` standing in for the network."""

    def go(get, **instances):
        asked = []

        def fetch(url, headers=None, **_kw):
            asked.append((url, headers["X-Api-Key"]))
            return get(url)

        monkeypatch.setattr(instances_mod.requests, "get", fetch)
        log = _Log()
        config = ChubConfig(instances=instances)
        response = instances_mod.get_quality_profiles(config, log)
        return json.loads(response.body)["data"]["profiles"], asked, log.lines

    return go


def test_each_instance_lists_its_profiles_under_its_type_and_a_disabled_one_is_not_asked(ask):
    profiles, asked, _log = ask(
        lambda _url: _answer(),
        radarr={
            "Main": InstanceDetail(url="http://10.0.0.1:7878/", api="k1"),
            "Old": InstanceDetail(url="http://10.0.0.2:7878", api="k2", enabled=False),
        },
        sonarr={"Main": InstanceDetail(url="http://10.0.0.3:8989", api="k3")},
        lidarr={"Music": InstanceDetail(url="http://10.0.0.4:8686", api="k4")},
    )

    listed = [
        {"name": "Main", "upgrades_allowed": True},
        {"name": "FEL", "upgrades_allowed": False},
    ]
    assert profiles == {"radarr": {"Main": listed, "Old": None}, "sonarr": {"Main": listed}, "lidarr": {"Music": listed}}
    assert sorted(asked) == [
        ("http://10.0.0.1:7878/api/v3/qualityprofile", "k1"),
        ("http://10.0.0.3:8989/api/v3/qualityprofile", "k3"),
        ("http://10.0.0.4:8686/api/v1/qualityprofile", "k4"),
    ]


def _unreachable(_url):
    raise requests.ConnectionError("no route")


@pytest.mark.parametrize(
    "get",
    [
        _unreachable,
        lambda _url: _answer(401, {"error": "Unauthorized"}),
        lambda _url: _answer(302, b""),
        lambda _url: _answer(200, b"<html>login</html>"),
        lambda _url: _answer(200, {"error": "no"}),
        lambda _url: _answer(200, [{"name": None, "upgradeAllowed": True}]),
    ],
    ids=["unreachable", "wrong key", "redirect", "a proxy's page", "not a list", "no name"],
)
def test_an_instance_that_cannot_be_read_is_none_and_the_others_still_answer(ask, get):
    profiles, _asked, log = ask(
        lambda url: get(url) if "10.0.0.1" in url else _answer(),
        radarr={
            "Down": InstanceDetail(url="http://10.0.0.1:7878", api="k1"),
            "Up": InstanceDetail(url="http://10.0.0.2:7878", api="k2"),
        },
    )

    assert profiles["radarr"]["Down"] is None
    assert [p["name"] for p in profiles["radarr"]["Up"]] == ["Main", "FEL"]
    assert len(log) == 1 and "radarr 'Down'" in log[0]


@pytest.mark.parametrize("url", ["http://169.254.169.254", "", None])
def test_a_refused_or_missing_url_is_never_asked(ask, url):
    profiles, asked, log = ask(
        lambda _url: _answer(), radarr={"Radarr": InstanceDetail(url=url, api="k")}
    )

    assert (profiles["radarr"], asked) == ({"Radarr": None}, [])
    assert "URL refused" in log[0]
