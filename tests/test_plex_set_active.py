"""Make active uploads to Poster Cleanarr's Plex instance, not the first configured."""

from types import SimpleNamespace

import pytest

from backend.util.config import ChubConfig

SERVERS = {"a": "http://plex-a:32400", "b": "http://plex-b:32400"}


def _client(monkeypatch, tmp_path, servers, selected):
    """The set-active route over tmp_path; returns (client, uploads, variant)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import backend.api.posters as posters
    from backend.api.posters._shared import get_cleanarr_logger

    folder = tmp_path.joinpath("Metadata", "Movies", "x.bundle", "Uploads", "posters")
    variant = folder / "p1"
    variant.parent.mkdir(parents=True)
    variant.write_bytes(b"x")
    config = ChubConfig.model_validate(
        {
            "instances": {
                "plex": {n: {"url": SERVERS[n], "api": "t"} for n in servers}
            },
            "poster_cleanarr": {"plex_path": str(tmp_path), "instances": selected},
        }
    )
    uploads = []

    class _Server:
        def __init__(self, url, token):
            self.url = url

        def fetchItem(self, key):
            return SimpleNamespace(
                uploadPoster=lambda filepath: uploads.append((self.url, key, filepath))
            )

    monkeypatch.setattr("backend.util.config.load_config", lambda: config)
    monkeypatch.setattr("plexapi.server.PlexServer", _Server)
    monkeypatch.setattr(
        "backend.api.posters.plex_metadata.get_plex_path", lambda: str(tmp_path)
    )
    logger = SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
    )
    app = FastAPI()
    app.include_router(posters.router)
    app.dependency_overrides[get_cleanarr_logger] = lambda: logger
    return TestClient(app), uploads, str(variant)


@pytest.mark.parametrize(
    "servers, selected, used",
    [
        (["a", "b"], ["b"], "http://plex-b:32400"),
        (["a", "b"], ["sonarr", "b"], "http://plex-b:32400"),
        (["a"], [], "http://plex-a:32400"),
    ],
    ids=["the-selected-one", "first-selected-plex-one", "the-only-one"],
)
def test_make_active_uploads_to_poster_cleanarr_s_plex(
    monkeypatch, tmp_path, servers, selected, used
):
    client, uploads, variant = _client(monkeypatch, tmp_path, servers, selected)

    res = client.post(
        "/api/posters/plex-metadata/set-active",
        json={"rating_key": 7, "path": variant},
    )

    assert res.status_code == 200
    assert uploads == [(used, 7, variant)]


@pytest.mark.parametrize(
    "servers, message",
    [
        (
            ["a", "b"],
            "Poster Cleanarr has no Plex instance: pick one in Settings → Modules → "
            "Poster Cleanarr → Plex Instances",
        ),
        ([], "No Plex instance is set up: add one in Settings → Instances"),
    ],
    ids=["two-servers", "no-server"],
)
def test_make_active_with_no_server_to_use_says_where_and_uploads_nothing(
    monkeypatch, tmp_path, servers, message
):
    client, uploads, variant = _client(monkeypatch, tmp_path, servers, [])

    res = client.post(
        "/api/posters/plex-metadata/set-active",
        json={"rating_key": 7, "path": variant},
    )

    assert res.status_code == 400
    assert res.json()["error_code"] == "NO_PLEX_INSTANCE"
    assert res.json()["message"] == message
    assert uploads == []
