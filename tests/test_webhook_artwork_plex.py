"""A webhook's artwork sent straight to Plex: the servers it asks, and what a silent one costs."""

import threading
from types import SimpleNamespace

import pytest

from backend.modules import asset_direct_apply
from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.poster_renamerr import _POSTER_CACHE_REBUILD_LOCK
from backend.util.config import InstanceDetail, PlexScope
from tests.conftest import StubLogger
from tests.test_silent_plex_server import SILENT
from tests.test_webhook_artwork import hook  # noqa: F401

LOGO, SQUARE, BACKGROUND = "logo", "squareart", "background"


def _snapshot(hook, server, title="Dune", tmdb="438631"):  # noqa: F811
    with hook.db() as db:
        db.plex.upsert(
            {"instance_name": server, "plex_id": "501", "library_name": "Movies",
             "asset_type": "movie", "title": title, "normalized_title": title.lower(), "year": 2021,
             "season_number": None, "labels": [], "guids": {"tmdb": tmdb}}
        )


@pytest.fixture
def plex(hook, monkeypatch):  # noqa: F811
    """Posters go to Kometa, a logo, square art and background to the servers added. Plex stubbed at its client."""
    state = SimpleNamespace(down=set(), tries=[], sent=[], on_upload=lambda: None)

    class FakePlex:
        def __init__(self, url, *_a, **_k):
            self.server = url.removeprefix("http://")
            state.tries.append((self.server, _POSTER_CACHE_REBUILD_LOCK.locked()))

        def is_connected(self):
            return self.server not in state.down

        def section_type(self, _library):
            return "movie"

        def find_live(self, libraries, _row):
            return [{"library_name": lib, "plex_id": "501"} for lib in libraries], []

        def _upload(self, kind):
            state.sent.append((self.server, kind, _POSTER_CACHE_REBUILD_LOCK.locked()))
            state.on_upload()
            return True

        def upload_logo(self, *_a, **_k):
            return self._upload(LOGO)

        def upload_square_art(self, *_a, **_k):
            return self._upload(SQUARE)

        def upload_art(self, *_a, **_k):
            return self._upload(BACKGROUND)

    for kind in ("Square Art", "Background"):
        (hook.src / f"Dune (2021) {{tmdb-438631}} - {kind}.png").write_bytes(b"art")
    hook.cfg.asset_renamerr.apply_method = "plex"
    hook.cfg.asset_renamerr.asset_types = [LOGO, SQUARE, BACKGROUND]
    hook.cfg.asset_renamerr.plex_scope = []

    def add(server):
        hook.cfg.instances.plex[server] = InstanceDetail(url=f"http://{server}", api="x")
        hook.cfg.asset_renamerr.plex_scope.append(
            PlexScope(instance=server, library_names=["Movies"], add_posters=True)
        )

    monkeypatch.setattr(asset_direct_apply, "PlexClient", FakePlex)
    state.add = add
    return state


@pytest.mark.parametrize("cached, walks", [(True, 0), (False, 1)], ids=["cached", "empty-cache"])
def test_the_library_is_walked_only_when_none_is_cached(hook, plex, monkeypatch, cached, walks):  # noqa: F811
    """The poster cache stays free for other jobs while the art goes up."""
    walked = []
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale",
        lambda *_a, **_k: walked.append(1),
    )
    plex.add("plex1")
    if cached:
        _snapshot(hook, "plex1")

    result = hook.run()

    assert len(walked) == walks
    assert plex.sent == [("plex1", kind, False) for kind in (LOGO, SQUARE, BACKGROUND)]
    assert result["message"] == "Successfully processed 1/1 items"


@pytest.mark.parametrize("known", ["Dune", "Other"], ids=["in-snapshot", "new-import"])
def test_a_silent_server_is_tried_once_and_holds_up_no_other_job(hook, plex, known):  # noqa: F811
    plex.add("plex2")
    plex.down.add("plex2")
    _snapshot(hook, "plex2", known, "438631" if known == "Dune" else "1")

    result = hook.run()

    assert plex.tries == [("plex2", False)]
    assert result["message"] == (
        f"Successfully processed 1/1 items ({SILENT}) (3 artwork images not applied)"
    )


def test_a_silent_server_is_named_beside_the_one_that_got_the_art(hook, plex):  # noqa: F811
    for server in ("plex1", "plex2"):
        plex.add(server)
        _snapshot(hook, server)
    plex.down.add("plex2")

    first = hook.run()

    assert first["message"] == f"Successfully processed 1/1 items ({SILENT})"
    assert "asset_renamerr" in hook.sent

    again = hook.run()

    assert "asset_renamerr" not in hook.sent  # plex1 had it all; plex2 still gets nothing
    assert again["message"] == (
        f"Successfully processed 1/1 items ({SILENT}) (3 artwork images not applied)"
    )
    assert {server for server, *_ in plex.sent} == {"plex1"} and len(plex.sent) == 3

    plex.down.clear()
    back = hook.run()

    assert back["message"] == "Successfully processed 1/1 items"
    assert [server for server, *_ in plex.sent[3:]] == ["plex2"] * 3


def test_two_webhooks_of_one_title_upload_its_art_once(hook, plex):  # noqa: F811
    hook.cfg.asset_renamerr.asset_types = [LOGO]
    plex.add("plex1")
    _snapshot(hook, "plex1")
    started, second = threading.Event(), threading.Event()

    def on_upload():
        if started.is_set():
            second.set()
        started.set()
        second.wait(0.5)

    plex.on_upload = on_upload
    first = threading.Thread(target=hook.run)
    first.start()
    uploading = started.wait(5)
    assert uploading
    hook.run()
    first.join()

    assert len(plex.sent) == 1


def test_a_server_that_comes_back_is_used_in_the_same_run(hook, plex, monkeypatch):  # noqa: F811
    module = AssetRenamerr(logger=StubLogger())
    plex.add("plex1")
    plex.down.add("plex1")

    assert (module._plex_client_for("plex1"), module.servers_down()) == (
        None, [SILENT.replace("plex2", "plex1")]
    )
    plex.down.clear()
    assert module._plex_client_for("plex1") is None  # within the minute: not asked again
    assert len(plex.tries) == 1

    monkeypatch.setattr(asset_direct_apply, "PLEX_RETRY_SECONDS", 0)

    assert module._plex_client_for("plex1") is not None
    assert module.servers_down() == []
