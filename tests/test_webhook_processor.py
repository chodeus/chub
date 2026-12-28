"""Tests for backend/util/webhook_processor.py — webhook parsing & instance routing."""

from types import SimpleNamespace

import pytest

from backend.util.config import ChubConfig, InstanceDetail, InstancesConfig
from backend.util.database import ChubDB
from backend.util.poster_jobs import _process_webhook_job
from backend.util.webhook_processor import (
    WebhookProcessor,
    _Lookup,
    _peer_is_trusted,
    resolve_client_host,
)


class StubLogger:
    def debug(self, *a, **kw):
        pass

    def info(self, *a, **kw):
        pass

    def warning(self, *a, **kw):
        pass

    def error(self, *a, **kw):
        pass

    def get_adapter(self, *_a, **_kw):
        return self


@pytest.fixture
def wp(monkeypatch):
    """A processor with a known instance config."""
    cfg = ChubConfig(
        instances=InstancesConfig(
            radarr={"main": InstanceDetail(url="http://192.168.1.10:7878", api="x")},
            sonarr={"main": InstanceDetail(url="http://192.168.1.11:8989", api="y")},
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    return WebhookProcessor(logger=StubLogger())


# --- _extract_media_block ---


def test_extract_media_block_series(wp):
    payload = {"series": {"id": 42, "title": "Show"}}
    block, type_, id_ = wp._extract_media_block(payload)
    assert type_ == "series"
    assert id_ == 42


def test_processor_fallback_retry_defaults_match_general_config(monkeypatch):
    cfg = SimpleNamespace(instances=InstancesConfig())
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)

    processor = WebhookProcessor(logger=StubLogger())

    assert processor.initial_delay == 30
    assert processor.retry_delay == 30
    assert processor.max_retries == 10


def test_extract_media_block_movie(wp):
    payload = {"movie": {"id": 99, "title": "Movie"}}
    block, type_, id_ = wp._extract_media_block(payload)
    assert type_ == "movie"
    assert id_ == 99


def test_extract_media_block_unknown_returns_none(wp):
    block, type_, id_ = wp._extract_media_block({"foo": "bar"})
    assert (block, type_, id_) == (None, None, None)


# --- _extract_season_number ---


def test_extract_season_number_from_episodes():
    assert (
        WebhookProcessor._extract_season_number({"episodes": [{"seasonNumber": 3}]})
        == 3
    )


def test_extract_season_number_no_episodes():
    assert WebhookProcessor._extract_season_number({}) is None
    assert WebhookProcessor._extract_season_number({"episodes": []}) is None


def test_extract_season_number_invalid_value():
    assert (
        WebhookProcessor._extract_season_number(
            {"episodes": [{"seasonNumber": "not-a-number"}]}
        )
        is None
    )


def test_extract_season_number_zero_valid():
    # Specials = 0; valid integer
    assert (
        WebhookProcessor._extract_season_number({"episodes": [{"seasonNumber": 0}]})
        == 0
    )


# --- _find_arr_instance ---


def test_find_arr_instance_matches_radarr(wp):
    result = wp._find_arr_instance(
        {"client_host": "192.168.1.10", "scheme": "http"}, "movie"
    )
    assert result["found"] is True
    assert result["type"] == "radarr"
    assert result["name"] == "main"


def test_find_arr_instance_matches_sonarr(wp):
    result = wp._find_arr_instance({"client_host": "192.168.1.11"}, "series")
    assert result["found"] is True
    assert result["type"] == "sonarr"


def test_find_arr_instance_ignores_source_port(wp):
    # The connection's source port is never the arr's listen port, so a
    # non-8989 port must NOT block a peer-IP match (the old host+port check did).
    result = wp._find_arr_instance(
        {"client_host": "192.168.1.11", "client_port": 51234}, "series"
    )
    assert result["found"] is True
    assert result["type"] == "sonarr"


def test_find_arr_instance_normalizes_localhost(monkeypatch):
    cfg = ChubConfig(
        instances=InstancesConfig(
            radarr={
                "main": InstanceDetail(url="http://localhost:7878", api="x"),
            }
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    wp = WebhookProcessor(logger=StubLogger())

    # 127.0.0.1 normalizes to localhost -> matches
    result = wp._find_arr_instance({"client_host": "127.0.0.1"}, "movie")
    assert result["found"] is True


def test_find_arr_instance_no_client_info_returns_not_found(wp):
    result = wp._find_arr_instance(None)
    assert result["found"] is False


def test_find_arr_instance_unknown_host_no_match(wp):
    # Two candidate buckets, a peer IP matching neither -> fail closed rather
    # than guess (the single-instance fallback only applies when exactly one
    # instance of the media type exists).
    result = wp._find_arr_instance({"client_host": "10.0.0.99"}, media_type=None)
    assert result["found"] is False


def _two_sonarr_wp(monkeypatch, resolver):
    cfg = ChubConfig(
        instances=InstancesConfig(
            sonarr={
                "Shows": InstanceDetail(url="http://sonarr:8989", api="a"),
                "Anime": InstanceDetail(url="http://sonarr-anime:8989", api="b"),
            }
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    monkeypatch.setattr(
        "backend.util.webhook_processor._resolve_ips",
        lambda host: frozenset(resolver.get(host, set())),
    )
    return WebhookProcessor(logger=StubLogger())


def test_find_arr_instance_resolves_docker_service_name(monkeypatch):
    # The reported case: instances configured by Docker service name, webhook
    # arrives from the container's IP with no usable port. DNS resolution of the
    # service name disambiguates the two Sonarr instances by IP.
    wp = _two_sonarr_wp(
        monkeypatch,
        {"sonarr": {"10.200.10.26"}, "sonarr-anime": {"10.200.10.27"}},
    )
    result = wp._find_arr_instance({"client_host": "10.200.10.26"}, "series")
    assert result["found"] is True
    assert result["name"] == "Shows"


def test_find_arr_instance_ambiguous_shared_ip_fails_closed(monkeypatch):
    # Host networking: both service names resolve to the same IP -> can't tell
    # them apart -> must fail closed rather than mis-route.
    wp = _two_sonarr_wp(
        monkeypatch,
        {"sonarr": {"10.200.10.26"}, "sonarr-anime": {"10.200.10.26"}},
    )
    result = wp._find_arr_instance({"client_host": "10.200.10.26"}, "series")
    assert result["found"] is False


def _same_host_two_sonarr_wp(monkeypatch, labels=("Shows", "Anime")):
    # Two Sonarr instances on the SAME host IP, different listen ports.
    a, b = labels
    cfg = ChubConfig(
        instances=InstancesConfig(
            sonarr={
                a: InstanceDetail(url="http://192.168.2.206:8989", api="a"),
                b: InstanceDetail(url="http://192.168.2.206:8990", api="b"),
            }
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    return WebhookProcessor(logger=StubLogger())


def test_find_arr_instance_same_ip_diff_port_by_label(monkeypatch):
    # Same host IP, different ports: the listen port is unrecoverable, so the
    # payload instanceName (== the CHUB label here) breaks the tie with no
    # network call.
    wp = _same_host_two_sonarr_wp(monkeypatch)
    result = wp._find_arr_instance(
        {"client_host": "192.168.2.206"},
        "series",
        instance_name="Anime",
    )
    assert result["found"] is True
    assert result["name"] == "Anime"


def test_find_arr_instance_same_ip_diff_port_by_live_name(monkeypatch):
    # The CHUB labels differ from the arr instance names, so the tie is broken by
    # each candidate's live /system/status instanceName.
    wp = _same_host_two_sonarr_wp(monkeypatch, labels=("A", "B"))

    def fake_client(url, api, logger):
        name = "ShowsArr" if url.endswith(":8989") else "AnimeArr"
        return SimpleNamespace(
            instance_name=name,
            get_instance_name=lambda: name,
            session=SimpleNamespace(close=lambda: None),
        )

    monkeypatch.setattr("backend.util.arr.create_arr_client", fake_client)
    result = wp._find_arr_instance(
        {"client_host": "192.168.2.206"}, "series", instance_name="AnimeArr"
    )
    assert result["found"] is True
    assert result["name"] == "B"


def test_find_arr_instance_same_ip_same_name_fails_closed(monkeypatch):
    # Same IP and both report the same instanceName -> genuinely ambiguous ->
    # fail closed (the explicit ?instance= override is the remedy).
    wp = _same_host_two_sonarr_wp(monkeypatch, labels=("A", "B"))

    def fake_client(url, api, logger):
        return SimpleNamespace(
            instance_name="Sonarr",
            get_instance_name=lambda: "Sonarr",
            session=SimpleNamespace(close=lambda: None),
        )

    monkeypatch.setattr("backend.util.arr.create_arr_client", fake_client)
    result = wp._find_arr_instance(
        {"client_host": "192.168.2.206"}, "series", instance_name="Sonarr"
    )
    assert result["found"] is False


def test_find_arr_instance_same_ip_no_name_fails_closed(monkeypatch):
    # Same IP, no instanceName in the payload -> nothing to disambiguate on.
    wp = _same_host_two_sonarr_wp(monkeypatch)
    result = wp._find_arr_instance({"client_host": "192.168.2.206"}, "series")
    assert result["found"] is False


def test_find_arr_instance_override_wins(monkeypatch):
    # Explicit ?instance= selector routes deterministically, even when the peer
    # IP would auto-match a different instance.
    wp = _two_sonarr_wp(
        monkeypatch,
        {"sonarr": {"10.200.10.26"}, "sonarr-anime": {"10.200.10.27"}},
    )
    result = wp._find_arr_instance(
        {"client_host": "10.200.10.26", "instance_override": "Anime"}, "series"
    )
    assert result["found"] is True
    assert result["name"] == "Anime"


def test_find_arr_instance_override_unknown_fails_closed(monkeypatch):
    wp = _two_sonarr_wp(
        monkeypatch,
        {"sonarr": {"10.200.10.26"}, "sonarr-anime": {"10.200.10.27"}},
    )
    result = wp._find_arr_instance(
        {"client_host": "10.200.10.26", "instance_override": "Nope"}, "series"
    )
    assert result["found"] is False


def test_find_arr_instance_single_instance_fallback(monkeypatch):
    # One Sonarr behind a reverse proxy: peer IP is the proxy (matches nothing),
    # but a series webhook can only be the one configured Sonarr.
    cfg = ChubConfig(
        instances=InstancesConfig(
            sonarr={"Shows": InstanceDetail(url="http://sonarr:8989", api="a")},
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    monkeypatch.setattr(
        "backend.util.webhook_processor._resolve_ips",
        lambda host: frozenset({"10.200.10.26"}),
    )
    wp = WebhookProcessor(logger=StubLogger())
    result = wp._find_arr_instance({"client_host": "172.20.0.5"}, "series")
    assert result["found"] is True
    assert result["name"] == "Shows"


def test_find_arr_instance_disabled_instance_skipped(monkeypatch):
    cfg = ChubConfig(
        instances=InstancesConfig(
            sonarr={
                "Shows": InstanceDetail(
                    url="http://sonarr:8989", api="a", enabled=False
                ),
            },
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    monkeypatch.setattr(
        "backend.util.webhook_processor._resolve_ips",
        lambda host: frozenset({"10.200.10.26"}),
    )
    wp = WebhookProcessor(logger=StubLogger())
    result = wp._find_arr_instance({"client_host": "10.200.10.26"}, "series")
    assert result["found"] is False


OFF = (
    "Webhook ignored: the instance that sent it is turned off"
    " in Settings → Instances, or not set up there"
)
NAT = {"client_host": "172.18.0.1"}
HOST = {"client_host": "192.168.2.206"}
ONE_HOST = ("http://192.168.2.206:7878", "http://192.168.2.206:7879")
LOCALHOST = {"client_host": "127.0.0.1"}
OFF_AT_LOCALHOST = ("http://192.168.2.206:7878", "http://localhost:7879")
TWO_HOSTS = ("http://10.200.10.26:7878", "http://10.200.10.27:7878")


def _radarr_webhook(monkeypatch, off_url, on, client, also_off=None, names_read=None, **payload):
    """Validate a movie webhook with ``4K`` off; ``on`` holds each running one's label, URL and own name."""
    cfg = ChubConfig(
        instances=InstancesConfig(
            radarr={"4K": InstanceDetail(url=off_url, api="k", enabled=False)}
            | {label: InstanceDetail(url=url, api="k") for label, url, _own in on}
            | ({"Old": InstanceDetail(url=also_off, api="k", enabled=False)} if also_off else {})
        ),
    )
    own_names = {url: own for _label, url, own in on}
    asked = []

    def client_for(url, _api, _logger):
        asked.append(url)
        return SimpleNamespace(
            instance_name=own_names.get(url),
            get_instance_name=lambda: None,
            session=SimpleNamespace(close=lambda: None),
        )

    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    cache = {url: (float("inf"), name) for url, name in (names_read or {}).items()}
    monkeypatch.setattr("backend.util.webhook_processor._NAME_CACHE", cache)
    monkeypatch.setattr("backend.util.arr.create_arr_client", client_for)
    result = WebhookProcessor(logger=StubLogger())._validate_webhook(
        {"movie": {"id": 7}, **payload}, client
    )
    assert off_url not in asked
    return result


@pytest.mark.parametrize(
    "urls, client, payload",
    [
        (ONE_HOST, HOST, {"applicationUrl": ONE_HOST[1], "instanceName": "Radarr"}),
        (ONE_HOST, HOST, {"instanceName": "Radarr 4K"}),
        (ONE_HOST, NAT, {"instanceName": "Radarr 4K"}),
        (TWO_HOSTS, {"client_host": "10.200.10.27"}, {"instanceName": "Radarr"}),
        (ONE_HOST, {**NAT, "instance_override": "4k"}, {}),
        (
            OFF_AT_LOCALHOST,
            LOCALHOST,
            {"applicationUrl": OFF_AT_LOCALHOST[1], "instanceName": "Radarr"},
        ),
    ],
    ids=[
        "app-url",
        "name-same-address",
        "name-behind-nat",
        "address",
        "override",
        "app-url-and-address",
    ],
)
def test_a_webhook_from_an_instance_turned_off_is_not_taken_for_another(
    monkeypatch, urls, client, payload
):
    on_url, off_url = urls
    result = _radarr_webhook(
        monkeypatch, off_url, [("HD", on_url, "Radarr")], client, **payload
    )

    assert (result["success"], result["message"]) == (False, OFF)


@pytest.mark.parametrize(
    "urls, client, own_name, payload",
    [
        (ONE_HOST, HOST, "Radarr", {"applicationUrl": ONE_HOST[0], "instanceName": "Renamed"}),
        (ONE_HOST, HOST, "4K", {"instanceName": "4K"}),
        (ONE_HOST, HOST, None, {"instanceName": "Radarr"}),
        (ONE_HOST, HOST, "Radarr", {}),
        (TWO_HOSTS, {"client_host": "10.200.10.26"}, "Radarr", {"instanceName": "X"}),
        (ONE_HOST, NAT, "Radarr", {"instanceName": "radarr"}),
        (OFF_AT_LOCALHOST, LOCALHOST, "Radarr HD", {"instanceName": "Radarr HD"}),
        (
            OFF_AT_LOCALHOST,
            LOCALHOST,
            "Radarr",
            {"applicationUrl": OFF_AT_LOCALHOST[0], "instanceName": "Radarr"},
        ),
        (
            ("http://10.200.10.26:7878", "http://192.168.2.206:7879"),
            {"client_host": "10.200.10.26"},
            "Radarr",
            {"applicationUrl": "https://192.168.2.206", "instanceName": "Radarr"},
        ),
    ],
    ids=[
        "app-url",
        "named-like-the-off-one",
        "name-not-readable",
        "no-name-sent",
        "address",
        "name-behind-nat",
        "own-name-from-the-off-ones-address",
        "app-url-from-the-off-ones-address",
        "app-url-of-a-proxy-beside-the-off-one",
    ],
)
def test_an_instance_turned_off_does_not_hide_the_one_that_is_on(
    monkeypatch, urls, client, own_name, payload
):
    on_url, off_url = urls
    result = _radarr_webhook(
        monkeypatch, off_url, [("HD", on_url, own_name)], client, **payload
    )

    assert result["success"] is True
    assert result["instance_info"]["name"] == "HD"


@pytest.mark.parametrize(
    "sent, kids_name, picked, message",
    [
        ("Radarr Kids", "Radarr Kids", "Kids", "Webhook validated successfully"),
        ("Radarr 4K", "Radarr Kids", None, OFF),
        ("Radarr 4K", None, None, "No matching ARR instance found"),
    ],
    ids=["one that is on", "the off one", "one name not readable"],
)
def test_one_turned_off_beside_two_that_are_on(
    monkeypatch, sent, kids_name, picked, message
):
    host = "http://192.168.2.206"
    on = [("HD", f"{host}:7878", "Radarr HD"), ("Kids", f"{host}:7880", kids_name)]

    result = _radarr_webhook(monkeypatch, f"{host}:7879", on, HOST, instanceName=sent)

    assert result["message"] == message
    assert result.get("instance_info", {}).get("name") == picked


@pytest.mark.parametrize(
    "payload",
    [
        {"applicationUrl": "http://192.168.2.206:7880", "instanceName": "Radarr"},
        {"instanceName": "Radarr Kids"},
    ],
    ids=["app-url", "own-name"],
)
def test_one_that_is_on_sends_from_an_address_that_two_others_use(monkeypatch, payload):
    on = [
        ("HD", "http://localhost:7878", "Radarr HD"),
        ("Kids", "http://192.168.2.206:7880", "Radarr Kids"),
    ]

    result = _radarr_webhook(monkeypatch, "http://localhost:7879", on, LOCALHOST, **payload)

    assert result["instance_info"]["name"] == "Kids"


def test_two_turned_off_at_one_address_do_not_hide_the_one_that_is_on(monkeypatch):
    on_url, off_url = OFF_AT_LOCALHOST
    result = _radarr_webhook(
        monkeypatch,
        off_url,
        [("HD", on_url, "Radarr")],
        LOCALHOST,
        also_off="http://localhost:7880",
        applicationUrl=on_url,
        instanceName="Radarr",
    )

    assert result["instance_info"]["name"] == "HD"


def _dns(monkeypatch, address, *names):
    """Let ``names`` resolve to ``address``, and nothing else."""

    def lookup(host, _port):
        if host not in names:
            raise OSError(host)
        return [(None, None, None, None, (address, 0))]

    monkeypatch.setattr("backend.util.webhook_processor._DNS_CACHE", {})
    monkeypatch.setattr("backend.util.webhook_processor.socket.getaddrinfo", lookup)


@pytest.mark.parametrize("client", [NAT, HOST], ids=["behind-nat", "same-address"])
@pytest.mark.parametrize(
    "old_url",
    ["http://192.168.2.206:7878/", "http://radarr:7878"],
    ids=["same-url", "by-name"],
)
def test_an_old_entry_turned_off_does_not_hide_the_one_on_for_the_same_app(
    monkeypatch, old_url, client
):
    _dns(monkeypatch, "192.168.2.206", "radarr")
    host = "http://192.168.2.206"
    on = [("HD", f"{host}:7878", "Radarr"), ("Kids", f"{host}:7880", "Radarr")]

    result = _radarr_webhook(
        monkeypatch,
        old_url,
        on,
        client,
        applicationUrl=f"{host}:7878",
        instanceName="Radarr",
    )

    assert result["instance_info"]["name"] == "HD"


def test_a_webhook_url_that_names_an_old_entry_reaches_the_one_on_for_the_same_app(monkeypatch):
    """Its URL keeps ``?instance=4K`` until the webhook is set up again."""
    url = ONE_HOST[0]

    result = _radarr_webhook(
        monkeypatch, f"{url}/", [("HD", url, "Radarr")], {**NAT, "instance_override": "4K"}
    )

    assert result["instance_info"]["name"] == "HD"


@pytest.mark.parametrize(
    "kids_url, message",
    [
        (f"{ONE_HOST[0]}/radarr/", "Webhook validated successfully"),
        (f"{ONE_HOST[1]}/radarr", OFF),
    ],
    ids=["one-app", "two-apps"],
)
def test_an_old_entry_that_fits_two_that_are_on_reaches_them_only_as_one_app(
    monkeypatch, kids_url, message
):
    on = [("HD", f"{ONE_HOST[0]}/radarr", "Radarr"), ("Kids", kids_url, "Radarr")]

    result = _radarr_webhook(
        monkeypatch, "http://192.168.2.206/radarr", on, {**NAT, "instance_override": "4K"}
    )

    assert result["message"] == message


def test_an_app_renamed_since_its_name_was_read_is_not_taken_for_the_one_turned_off(monkeypatch):
    on_url, off_url = ONE_HOST

    result = _radarr_webhook(
        monkeypatch,
        off_url,
        [("HD", on_url, "Movies")],
        NAT,
        names_read={on_url: "Radarr"},
        instanceName="Movies",
    )

    assert result["instance_info"]["name"] == "HD"


@pytest.mark.parametrize(
    "off_url",
    ["http://radarr4k.lan", "http://radarr.lan/4k", "http://radarr.lan:7879"],
    ids=["other-name", "other-path", "other-port"],
)
def test_one_turned_off_beside_another_app_on_the_same_proxy_is_not_taken_for_it(
    monkeypatch, off_url
):
    _dns(monkeypatch, "192.168.2.206", "radarr.lan", "radarr4k.lan")
    on = [("HD", "http://radarr.lan", "Radarr HD")]

    result = _radarr_webhook(
        monkeypatch, off_url, on, NAT, applicationUrl=off_url, instanceName="Radarr 4K"
    )

    assert result["message"] == OFF


PROXY = "http://192.168.2.206"


@pytest.mark.parametrize(
    "on_url, off_url, sent, picked",
    [
        (f"{PROXY}/radarr", f"{PROXY}/4k", f"{PROXY}/radarr", "HD"),
        (f"{PROXY}/radarr", f"{PROXY}/4k", f"{PROXY}/4K/", None),
        (f"{PROXY}:7878/radarr", f"{PROXY}/radarr", f"{PROXY}/radarr", "HD"),
        (f"{PROXY}:7878", f"{PROXY}/4k", f"{PROXY}:7878", "HD"),
        (f"{PROXY}:7878/radarr", f"{PROXY}:7879", f"{PROXY}/radarr", "HD"),
        ("http://10.200.10.25:7878/radarr", f"{PROXY}/4k", f"{PROXY}/radarr", None),
        ("http://10.200.10.25:7878", f"{PROXY}:7879", f"{PROXY}:7880", None),
        (f"{PROXY}:7878", f"{PROXY}:7879", PROXY, None),
    ],
    ids=[
        "the-one-on",
        "the-one-off",
        "one-app-twice",
        "no-path",
        "one-has-no-path",
        "other-path",
        "other-port",
        "no-port",
    ],
)
def test_the_application_url_tells_two_apps_on_one_host_apart(
    monkeypatch, on_url, off_url, sent, picked
):
    on = [("HD", on_url, "Radarr"), ("Kids", "http://10.200.10.26:7878", "Radarr")]

    result = _radarr_webhook(
        monkeypatch, off_url, on, NAT, applicationUrl=sent, instanceName="Radarr"
    )

    assert result.get("instance_info", {}).get("name") == picked
    assert (result["message"] == OFF) == (sent == f"{PROXY}/4K/")


@pytest.mark.parametrize("off_url", ["http://[", "http://radarr..lan:7878", "http://radarr:port"])
@pytest.mark.parametrize("payload", [{"applicationUrl": ONE_HOST[0]}, {}], ids=["app-url", "none"])
def test_one_turned_off_with_an_unreadable_url_does_not_stop_the_others(
    monkeypatch, off_url, payload
):
    on = [("HD", ONE_HOST[0], "Radarr")]

    result = _radarr_webhook(monkeypatch, off_url, on, NAT, instanceName="Radarr", **payload)

    assert result["instance_info"]["name"] == "HD"


def test_a_webhook_with_every_instance_turned_off(monkeypatch):
    result = _radarr_webhook(monkeypatch, ONE_HOST[1], [], NAT)

    assert result["message"] == OFF


def test_an_ignored_webhook_is_no_failed_job(monkeypatch, tmp_path):
    """Its instance may stay off for months: each import would leave a failed job, after two retries."""
    monkeypatch.setattr(
        "backend.util.webhook_processor.load_config",
        lambda: ChubConfig(
            instances=InstancesConfig(
                radarr={"4K": InstanceDetail(url=ONE_HOST[1], api="k", enabled=False)}
            )
        ),
    )
    job = {"webhook_data": {"movie": {"id": 7}}, "client_info": HOST}

    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        result = _process_webhook_job(job, StubLogger(), 1, db)

    assert (result["success"], result["message"]) == (True, OFF)


# --- reverse proxy: trusted proxies + X-Forwarded-For ---


def test_peer_is_trusted_private_token():
    assert _peer_is_trusted("192.168.1.5", ["private"]) is True
    assert _peer_is_trusted("10.20.30.40", ["private"]) is True
    assert _peer_is_trusted("127.0.0.1", ["private"]) is True
    # Public IP is NOT private -> not trusted by the token.
    assert _peer_is_trusted("8.8.8.8", ["private"]) is False


def test_peer_is_trusted_cidr_and_exact():
    assert _peer_is_trusted("172.20.0.9", ["172.20.0.0/16"]) is True
    assert _peer_is_trusted("172.21.0.9", ["172.20.0.0/16"]) is False
    assert _peer_is_trusted("10.0.0.5", ["10.0.0.5"]) is True


def test_peer_is_trusted_empty_never_trusts():
    assert _peer_is_trusted("192.168.1.5", []) is False
    assert _peer_is_trusted("192.168.1.5", None) is False
    assert _peer_is_trusted(None, ["private"]) is False


def test_resolve_client_host_no_forwarded_returns_peer():
    assert resolve_client_host("172.20.0.2", None, ["private"]) == "172.20.0.2"
    assert resolve_client_host("172.20.0.2", "", ["private"]) == "172.20.0.2"


def test_resolve_client_host_trusted_proxy_uses_xff():
    # Traefik (private peer) forwards the arr's real IP.
    assert (
        resolve_client_host("172.20.0.2", "10.200.10.26", ["private"]) == "10.200.10.26"
    )
    # Chain: left-most is the original client.
    assert (
        resolve_client_host("172.20.0.2", "10.200.10.26, 172.20.0.5", ["private"])
        == "10.200.10.26"
    )


def test_resolve_client_host_untrusted_peer_ignores_xff():
    # A forged XFF from a public (untrusted) caller must be ignored.
    assert resolve_client_host("8.8.8.8", "10.200.10.26", ["private"]) == "8.8.8.8"
    # Empty trusted list -> never honor XFF.
    assert resolve_client_host("172.20.0.2", "10.200.10.26", []) == "172.20.0.2"


def test_find_arr_instance_via_reverse_proxy(monkeypatch):
    # End to end: proxy peer IP + XFF(real arr IP) -> effective host resolves
    # to the arr, so peer-IP matching picks the right instance behind Traefik.
    wp = _two_sonarr_wp(
        monkeypatch,
        {"sonarr": {"10.200.10.26"}, "sonarr-anime": {"10.200.10.27"}},
    )
    effective = resolve_client_host("172.20.0.2", "10.200.10.27", ["private"])
    result = wp._find_arr_instance({"client_host": effective}, "series")
    assert result["found"] is True
    assert result["name"] == "Anime"


# --- _validate_webhook ---


def test_validate_webhook_no_media_block(wp):
    result = wp._validate_webhook({"eventType": "Test"}, client_info={})
    assert result["success"] is False
    assert result["error_code"] == "INVALID_WEBHOOK_DATA"


def test_validate_webhook_no_instance(monkeypatch):
    # Two Sonarr instances, a peer IP matching neither -> ambiguous -> the
    # single-instance fallback does not apply, so validation fails closed.
    cfg = ChubConfig(
        instances=InstancesConfig(
            sonarr={
                "Shows": InstanceDetail(url="http://192.168.1.11:8989", api="a"),
                "Anime": InstanceDetail(url="http://192.168.1.12:8989", api="b"),
            }
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    wp = WebhookProcessor(logger=StubLogger())

    payload = {"series": {"id": 1, "title": "Show"}}
    result = wp._validate_webhook(payload, client_info={"client_host": "10.0.0.50"})
    assert result["success"] is False
    assert result["error_code"] == "NO_INSTANCE"


def test_validate_webhook_success(wp):
    payload = {
        "series": {"id": 1, "title": "Show"},
        "episodes": [{"seasonNumber": 2}],
    }
    client = {"client_host": "192.168.1.11", "scheme": "http"}
    result = wp._validate_webhook(payload, client_info=client)
    assert result["success"] is True
    assert result["media_type"] == "series"
    assert result["media_id"] == 1
    assert result["season_number"] == 2
    assert result["instance_info"]["type"] == "sonarr"


# --- season-aware wait_for_plex_availability (consolidated season retry) ---


def _plex_with(season_index, episodes, show_title="The Show", show_year=2020):
    season = SimpleNamespace(index=season_index, episodes=lambda: episodes)
    show = SimpleNamespace(title=show_title, year=show_year, seasons=lambda: [season])
    section = SimpleNamespace(type="show", search=lambda **k: [show])
    return SimpleNamespace(library=SimpleNamespace(sections=lambda: [section]))


def test_season_present_true_when_scanned():
    plex = _plex_with(2, [object()])
    found = WebhookProcessor._season_present(plex, _Lookup("The Show", 2020), 2)
    assert found is True


def test_season_present_false_when_other_season_only():
    plex = _plex_with(1, [object()])  # season 1 present, asked for 2
    found = WebhookProcessor._season_present(plex, _Lookup("The Show", 2020), 2)
    assert found is False


def test_season_present_false_when_season_has_no_episodes():
    plex = _plex_with(2, [])  # folder seen but not scanned yet
    found = WebhookProcessor._season_present(plex, _Lookup("The Show", 2020), 2)
    assert found is False


def test_season_present_false_when_show_absent():
    section = SimpleNamespace(type="show", search=lambda **k: [])
    plex = SimpleNamespace(library=SimpleNamespace(sections=lambda: [section]))
    found = WebhookProcessor._season_present(plex, _Lookup("Missing Show", None), 1)
    assert found is False


# --- application_url instance resolution ---


def test_find_arr_instance_application_url_same_ip_diff_port(monkeypatch):
    # Two Sonarr on one host, different ports. The peer IP matches both, but the
    # payload applicationUrl carries the listen port, so it disambiguates.
    wp = _same_host_two_sonarr_wp(monkeypatch, labels=("Shows", "Anime"))
    result = wp._find_arr_instance(
        {"client_host": "192.168.2.206"},
        "series",
        application_url="http://192.168.2.206:8990",
    )
    assert result["found"] is True
    assert result["name"] == "Anime"


def test_find_arr_instance_application_url_behind_proxy(monkeypatch):
    # Peer IP is a proxy that matches no instance; applicationUrl (service name)
    # still identifies the sender.
    wp = _two_sonarr_wp(
        monkeypatch,
        {"sonarr": {"10.200.10.26"}, "sonarr-anime": {"10.200.10.27"}},
    )
    result = wp._find_arr_instance(
        {"client_host": "172.20.0.2"},
        "series",
        application_url="http://sonarr-anime:8989",
    )
    assert result["found"] is True
    assert result["name"] == "Anime"


# --- Docker published-port NAT: no peer-IP match, route by payload identity ---


def _nat_two_radarr_wp(monkeypatch, labels=("Radarr", "Radarr4k")):
    # Two Radarr instances reachable at the HOST IP on different ports. Inbound
    # webhooks arrive from the Docker bridge gateway, which matches NEITHER
    # configured URL host — the published-port NAT case that collapses every
    # container to one source IP.
    a, b = labels
    cfg = ChubConfig(
        instances=InstancesConfig(
            radarr={
                a: InstanceDetail(url="http://192.168.2.206:7878", api="a"),
                b: InstanceDetail(url="http://192.168.2.206:7879", api="b"),
            }
        ),
    )
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    return WebhookProcessor(logger=StubLogger())


def test_find_arr_instance_nat_gateway_routes_by_payload_name(monkeypatch):
    # The reported bug: peer IP is the bridge gateway (matches no configured
    # instance URL), two same-type instances, applicationUrl empty. The payload's
    # instanceName still self-identifies the sender, so CHUB must route by it
    # (case-insensitive against the CHUB label) instead of failing closed.
    wp = _nat_two_radarr_wp(monkeypatch)
    result = wp._find_arr_instance(
        {"client_host": "172.18.0.1"}, "movie", instance_name="radarr4k"
    )
    assert result["found"] is True
    assert result["name"] == "Radarr4k"


def test_find_arr_instance_nat_gateway_unknown_name_fails_closed(monkeypatch):
    # Same NAT topology, but the payload instanceName matches no configured label
    # and no live lookup succeeds -> genuinely unattributable -> fail closed.
    wp = _nat_two_radarr_wp(monkeypatch)
    monkeypatch.setattr(
        "backend.util.arr.create_arr_client", lambda url, api, logger: None
    )
    result = wp._find_arr_instance(
        {"client_host": "172.18.0.1"}, "movie", instance_name="Nope"
    )
    assert result["found"] is False


def test_find_arr_instance_ip_match_wins_over_payload_name(monkeypatch):
    # Regression guard: when the peer IP uniquely matches an instance, that match
    # wins even if a conflicting payload instanceName is present. The new
    # payload-name fallback must run ONLY when the IP match found nothing, so
    # distinct-IP (service-name) setups are unaffected.
    wp = _two_sonarr_wp(
        monkeypatch,
        {"sonarr": {"10.200.10.26"}, "sonarr-anime": {"10.200.10.27"}},
    )
    result = wp._find_arr_instance(
        {"client_host": "10.200.10.26"}, "series", instance_name="Anime"
    )
    assert result["found"] is True
    assert result["name"] == "Shows"


# --- wait_for_plex_availability: early-exit + pre-download skip ---


def _wp_with_plex(monkeypatch, *others):
    plex = {"main": InstanceDetail(url="http://plex:32400", api="tok")}
    plex.update({n: InstanceDetail(url=f"http://{n}:32400", api="tok") for n in others})
    cfg = ChubConfig(instances=InstancesConfig(plex=plex))
    monkeypatch.setattr("backend.util.webhook_processor.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.ssrf_guard.is_safe_url", lambda url: (True, "ok"))
    return WebhookProcessor(logger=StubLogger())


def _fake_plex_with_items(items):
    # items: list of (title, year)
    def sections():
        section = SimpleNamespace(
            type="movie",
            search=lambda title=None, **k: [
                SimpleNamespace(title=t, year=y)
                for (t, y) in items
                if title is None or t.lower() == title.lower()
            ],
        )
        return [section]

    return SimpleNamespace(library=SimpleNamespace(sections=sections))


def _patch_plex(monkeypatch, items, slept):
    monkeypatch.setattr(
        "plexapi.server.PlexServer",
        lambda url, token, timeout=10: _fake_plex_with_items(items),
    )
    import time as _time

    monkeypatch.setattr(_time, "sleep", lambda s: slept.append(s))


def test_wait_returns_immediately_when_already_present(monkeypatch):
    wp = _wp_with_plex(monkeypatch)
    slept = []
    _patch_plex(monkeypatch, [("The Movie", 2020)], slept)
    assert wp.wait_for_plex_availability("The Movie", year=2020) is True
    assert slept == []  # no initial delay, no retries — item was already there


def test_wait_skips_for_pre_download_added_event(monkeypatch):
    wp = _wp_with_plex(monkeypatch)
    slept = []
    _patch_plex(monkeypatch, [], slept)  # item NOT in Plex
    result = wp.wait_for_plex_availability("New Show", year=2024, is_added_event=True)
    assert result is False
    assert slept == []  # a pre-download add doesn't wait for a scan


def test_wait_retries_for_genuine_import_not_yet_scanned(monkeypatch):
    wp = _wp_with_plex(monkeypatch)
    wp.max_retries = 2
    slept = []
    _patch_plex(monkeypatch, [], slept)  # never appears
    result = wp.wait_for_plex_availability("Imported Movie", year=2021)
    assert result is False
    # initial delay + 2 retries (all mocked, so instant)
    assert len(slept) >= 1


def test_a_scan_that_outlasts_the_wait_is_a_warning_naming_the_settings(monkeypatch):
    from tests.conftest import StubLogger as RecordingLogger

    wp = _wp_with_plex(monkeypatch)
    wp.logger = RecordingLogger()
    wp.initial_delay, wp.retry_delay, wp.max_retries = 30, 20, 2
    slept = []
    _patch_plex(monkeypatch, [], slept)

    found = wp.wait_for_plex_availability("Imported Movie", year=2021)

    assert found is False
    assert slept == [30, 20, 20]
    assert wp.logger.messages["warning"] == [
        "'Imported Movie' not found in Plex after 70s of webhook delays. If Plex "
        "scans take longer, raise 'Webhook max retries' or 'Webhook retry delay' "
        "in Settings → General."
    ]


def test_a_plex_that_never_answers_is_a_warning_naming_the_error(monkeypatch):
    from tests.conftest import StubLogger as RecordingLogger

    wp = _wp_with_plex(monkeypatch)
    wp.logger = RecordingLogger()
    wp.initial_delay, wp.retry_delay, wp.max_retries = 30, 20, 2
    slept = []
    _patch_plex(monkeypatch, [], slept)

    def refused(url, token, timeout=10):
        raise ConnectionError("Connection refused")

    monkeypatch.setattr("plexapi.server.PlexServer", refused)

    found = wp.wait_for_plex_availability("Imported Movie", year=2021)

    assert found is False
    assert slept == [30, 20, 20]
    assert wp.logger.messages["warning"] == [
        "Could not check Plex for 'Imported Movie' through 70s of webhook delays "
        "(main: Connection refused). If Plex is unreachable, check its URL and "
        "token in Settings → Instances."
    ]


def _failing_section(kind="movie"):
    def search(**_kwargs):
        raise RuntimeError("search failed")

    return SimpleNamespace(type=kind, search=search)


def _plex_of(*sections):
    return SimpleNamespace(library=SimpleNamespace(sections=lambda: list(sections)))


def _wait_on(monkeypatch, plex, **kwargs):
    """Run the webhook wait (30 + 2 x 20 s) against one Plex: (found, warnings)."""
    return _wait_connecting(monkeypatch, lambda _url: plex, **kwargs)


def _wait_connecting(monkeypatch, connect, others=(), **kwargs):
    """Run the webhook wait with each Plex connect answered by connect(url)."""
    from tests.conftest import StubLogger as RecordingLogger

    wp = _wp_with_plex(monkeypatch, *others)
    wp.logger = RecordingLogger()
    wp.initial_delay, wp.retry_delay, wp.max_retries = 30, 20, 2
    _patch_plex(monkeypatch, [], [])
    monkeypatch.setattr(
        "plexapi.server.PlexServer", lambda url, token, timeout=10: connect(url)
    )
    found = wp.wait_for_plex_availability("Imported Movie", year=2021, **kwargs)
    return found, wp.logger.messages["warning"]


def _in_turn(*answers):
    """A Plex connect giving each answer in turn; an exception is raised."""
    queue = list(answers)

    def connect(_url):
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return connect


_SLOW_SCAN = (
    "'Imported Movie' not found in Plex after 70s of webhook delays. If Plex "
    "scans take longer, raise 'Webhook max retries' or 'Webhook retry delay' "
    "in Settings → General."
)
_UNREACHABLE = (
    "If Plex is unreachable, check its URL and token in Settings → Instances."
)


def test_a_plex_that_went_down_during_the_wait_is_a_failed_check(monkeypatch):
    refused = ConnectionError("Connection refused")
    connect = _in_turn(_plex_of(), refused, refused, refused)

    found, warnings = _wait_connecting(monkeypatch, connect)

    assert found is False
    assert warnings == [
        "Could not check Plex for 'Imported Movie' through 70s of webhook delays "
        f"(main: Connection refused). {_UNREACHABLE}"
    ]


def test_a_plex_that_came_back_during_the_wait_is_a_slow_scan(monkeypatch):
    refused = ConnectionError("Connection refused")
    connect = _in_turn(refused, _plex_of(), _plex_of(), _plex_of())

    found, warnings = _wait_connecting(monkeypatch, connect)

    assert found is False
    assert warnings == [_SLOW_SCAN]


def test_a_second_plex_that_never_answers_is_named_beside_the_slow_scan(
    monkeypatch,
):
    def connect(url):
        if "backup" in url:
            raise ConnectionError("Connection refused")
        return _plex_of()

    found, warnings = _wait_connecting(monkeypatch, connect, others=("backup",))

    assert found is False
    assert warnings == [
        f"{_SLOW_SCAN} Could not check backup: Connection refused. {_UNREACHABLE}"
    ]


def test_a_search_that_fails_is_a_failed_check_not_a_slow_scan(monkeypatch):
    found, warnings = _wait_on(monkeypatch, _plex_of(_failing_section()))

    assert found is False
    assert warnings == [
        "Could not check Plex for 'Imported Movie' through 70s of webhook delays "
        "(main: search failed). If Plex is unreachable, check its URL and "
        "token in Settings → Instances."
    ]


def test_a_season_that_cannot_be_read_is_a_failed_check(monkeypatch):
    def seasons():
        raise RuntimeError("seasons failed")

    show = SimpleNamespace(title="Imported Movie", year=2021, seasons=seasons)
    section = SimpleNamespace(type="show", search=lambda **k: [show])

    found, warnings = _wait_on(monkeypatch, _plex_of(section), season_number=1)

    assert found is False
    assert warnings == [
        "Could not check Plex for 'Imported Movie' Season 1 through 70s of webhook "
        "delays (main: seasons failed). If Plex is unreachable, check its URL and "
        "token in Settings → Instances."
    ]


def test_a_failed_section_still_lets_another_section_find_the_item(monkeypatch):
    holding = _fake_plex_with_items([("Imported Movie", 2021)]).library.sections()[0]

    found, warnings = _wait_on(monkeypatch, _plex_of(_failing_section(), holding))

    assert found is True
    assert warnings == []


@pytest.mark.parametrize(
    "title, year, there",
    [("The Movie", 2020, True), ("The Movie", None, True), ("Other", 2020, False), ("The Movie", 1999, False)],
)
def test_item_present_direct_match(title, year, there):
    plex = _fake_plex_with_items([("The Movie", 2020)])
    found = WebhookProcessor._item_present(plex, _Lookup(title, year))
    assert found is there


def test_wait_finds_a_season_under_plex_title_when_sonarr_names_it_differently(
    monkeypatch,
):
    wp = _wp_with_plex(monkeypatch)
    slept = []
    plex = _plex_with(2, [object()], show_title="Daredevil", show_year=2015)
    monkeypatch.setattr(
        "plexapi.server.PlexServer", lambda url, token, timeout=10: plex
    )
    import time as _time

    monkeypatch.setattr(_time, "sleep", lambda s: slept.append(s))

    found = wp.wait_for_plex_availability(
        "Marvel's Daredevil",
        year=2015,
        season_number=2,
        plex_matches=[("Daredevil", 2015, "plex://show/1")],
    )

    assert (found, slept) == (True, [])


def test_wait_checks_a_plex_title_against_plex_own_year(monkeypatch):
    wp = _wp_with_plex(monkeypatch)
    slept = []
    _patch_plex(monkeypatch, [("AVPR: Aliens vs Predator - Requiem", 2007)], slept)

    found = wp.wait_for_plex_availability(
        "Aliens vs Predator: Requiem",
        year=2008,
        plex_matches=[("AVPR: Aliens vs Predator - Requiem", 2007, "plex://movie/1")],
    )

    assert (found, slept) == (True, [])


def test_a_same_titled_show_from_another_year_does_not_end_the_wait(monkeypatch):
    wp = _wp_with_plex(monkeypatch)
    wp.max_retries = 1
    slept = []
    plex = _plex_with(3, [object()], show_title="The Office", show_year=2001)
    monkeypatch.setattr(
        "plexapi.server.PlexServer", lambda url, token, timeout=10: plex
    )
    import time as _time

    monkeypatch.setattr(_time, "sleep", lambda s: slept.append(s))

    found = wp.wait_for_plex_availability(
        "The Office (US)",
        year=2005,
        season_number=3,
        plex_matches=[("The Office", 2005, "plex://show/1")],
    )

    assert found is False
    assert slept
