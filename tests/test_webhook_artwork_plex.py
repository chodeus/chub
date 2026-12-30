"""A webhook's artwork sent straight to Plex: the servers it asks, and what a silent one costs."""

import threading
from types import SimpleNamespace

import pytest

from backend.modules import asset_direct_apply
from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.poster_renamerr import _POSTER_CACHE_REBUILD_LOCK
from backend.util.config import InstanceDetail, PlexScope
from backend.util.notification_embeds import RED
from backend.util.poster_notifications import build_asset_renamerr_embeds
from tests.conftest import StubLogger, discord_text
from tests.test_silent_plex_server import SILENT
from tests.test_webhook_artwork import hook  # noqa: F401

LOGO, SQUARE, BACKGROUND = "logo", "squareart", "background"


def _snapshot(hook, server, title="Dune", tmdb="438631", guid=None):  # noqa: F811
    with hook.db() as db:
        db.plex.upsert(
            {"instance_name": server, "plex_id": "501", "plex_guid": guid, "library_name": "Movies",
             "asset_type": "movie", "title": title, "normalized_title": title.lower(), "year": 2021,
             "season_number": None, "labels": [], "guids": {"tmdb": tmdb}}
        )


@pytest.fixture
def plex(hook, monkeypatch):  # noqa: F811
    """Posters go to Kometa, a logo, square art and background to the servers added. Plex stubbed at its client."""
    state = SimpleNamespace(
        down=set(), tries=[], sent=[], landed=[], on_upload=lambda _title: None,
        items={"Movies": {"plex_id": "501"}}, unread=set(), searches=[],
    )

    class FakePlex:
        def __init__(self, url, *_a, **_k):
            self.server = url.removeprefix("http://")
            state.tries.append((self.server, _POSTER_CACHE_REBUILD_LOCK.locked()))

        def is_connected(self):
            return self.server not in state.down

        def section_type(self, _library):
            return "movie"

        def find_live(self, libraries, row, _known=()):
            state.searches.append(row["title"])
            held = [lib for lib in libraries if lib in state.items and lib not in state.unread]
            return [{"library_name": lib, **state.items[lib]} for lib in held], sorted(state.unread)

        def _upload(self, kind, library, title, **art):
            state.sent.append((self.server, kind, _POSTER_CACHE_REBUILD_LOCK.locked()))
            state.landed.append((library, art["plex_id"]))
            state.on_upload(title)
            return True

        def upload_logo(self, *target, **art):
            return self._upload(LOGO, *target, **art)

        def upload_square_art(self, *target, **art):
            return self._upload(SQUARE, *target, **art)

        def upload_art(self, *target, **art):
            return self._upload(BACKGROUND, *target, **art)

    for kind in ("Square Art", "Background"):
        (hook.src / f"Dune (2021) {{tmdb-438631}} - {kind}.png").write_bytes(b"art")
    hook.cfg.asset_renamerr.apply_method = "plex"
    hook.cfg.asset_renamerr.asset_types = [LOGO, SQUARE, BACKGROUND]
    hook.cfg.asset_renamerr.plex_scope = []

    def add(server, *libraries):
        hook.cfg.instances.plex[server] = InstanceDetail(url=f"http://{server}", api="x")
        hook.cfg.asset_renamerr.plex_scope.append(
            PlexScope(instance=server, library_names=["Movies", *libraries], add_posters=True)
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
    assert discord_text("asset_renamerr", hook.notes["asset_renamerr"]) == {
        **{f"{kind}: 1 applied": "• Dune (2021)" for kind in ("Logos", "Square art", "Backgrounds")},
        "Not uploaded": SILENT,
    }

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


@pytest.mark.parametrize("run", ["chained", "on-its-own"])
def test_a_scheduled_run_names_the_silent_server_in_its_artwork_notification(hook, plex, monkeypatch, run):  # noqa: F811
    monkeypatch.setattr("backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: None)
    arr = SimpleNamespace(update_arr_database=lambda: None, update_collections_database=lambda: None)
    monkeypatch.setattr("backend.modules.asset_renamerr.Connector", lambda **_k: arr)
    monkeypatch.setattr("backend.modules.asset_renamerr.ChubDB", hook.db)
    hook.cfg.asset_renamerr.source_dirs = [str(hook.src)]
    for server in ("plex1", "plex2"):
        plex.add(server)
        _snapshot(hook, server)
    plex.down.add("plex2")

    if run == "chained":
        hook.whole_run()
    else:
        AssetRenamerr(logger=StubLogger()).run()

    assert discord_text("asset_renamerr", hook.notes["asset_renamerr"])["Not uploaded"] == SILENT


@pytest.mark.parametrize("why, color", [("refused", RED), ("search failed", RED), ("absent", None)])
def test_only_artwork_plex_failed_to_take_turns_the_message_red(hook, plex, monkeypatch, why, color):  # noqa: F811
    plex.add("plex1")
    if why == "refused":
        _snapshot(hook, "plex1")
        monkeypatch.setattr(asset_direct_apply.PlexClient, "_upload", lambda *_a, **_k: False)
    else:
        _snapshot(hook, "plex1", "Other", "1")
        plex.items.clear()
    if why == "search failed":
        monkeypatch.setattr(
            asset_direct_apply.PlexClient, "find_live", lambda _self, libs, *_a, **_k: ([], list(libs))
        )

    hook.whole_run()

    [part] = build_asset_renamerr_embeds(hook.notes["asset_renamerr"])
    assert part["description"].startswith("No new artwork this run.\nNot applied: ")
    assert part.get("color") == color


@pytest.mark.parametrize(
    "now, landed",
    [
        ({"Movies": "501", "Movies 4K": "777"}, [("Movies 4K", "777")]),
        ({"Movies": "900"}, [("Movies", "900")]),
        ({"Movies": "501"}, []),
    ],
    ids=["second-copy", "added-again", "same"],
)
def test_a_webhook_sends_art_to_what_plex_has_now_not_to_what_the_cache_lists(hook, plex, now, landed):  # noqa: F811
    hook.cfg.asset_renamerr.asset_types = [LOGO]
    plex.add("plex1", "Movies 4K")
    _snapshot(hook, "plex1", guid="plex://movie/dune")
    plex.items = {"Movies": {"plex_id": "501", "plex_guid": "plex://movie/dune"}}
    hook.run()
    first, plex.landed[:] = list(plex.landed), []
    plex.items = {lib: {"plex_id": item, "plex_guid": "plex://movie/dune"} for lib, item in now.items()}

    hook.run()

    assert (first, plex.landed) == ([("Movies", "501")], landed)


def test_a_film_plex_names_differently_gets_its_art_through_the_cached_id(hook, plex):  # noqa: F811
    hook.cfg.asset_renamerr.asset_types = [LOGO]
    plex.add("plex1")
    _snapshot(hook, "plex1")
    plex.items = {}  # a search for the *arr's title finds nothing

    hook.run()

    assert plex.landed == [("Movies", "501")]


@pytest.mark.parametrize("fault, note", [("unread", ""), ("down", f" ({SILENT.replace('plex2', 'plex1')})")])
def test_artwork_in_place_stays_so_when_plex_cannot_be_read(hook, plex, fault, note):  # noqa: F811
    plex.add("plex1", "Movies 4K")
    _snapshot(hook, "plex1")
    hook.run()
    plex.sent.clear()
    getattr(plex, fault).update({"plex1"} if fault == "down" else {"Movies", "Movies 4K"})

    result = hook.run()

    assert (plex.sent, "asset_renamerr" in hook.sent) == ([], False)
    assert result["message"] == f"Successfully processed 1/1 items{note}"


@pytest.mark.parametrize("known", ["Dune", "Other"], ids=["in-snapshot", "new-import"])
def test_a_library_that_does_not_answer_is_searched_once_for_all_three_images(hook, plex, known):  # noqa: F811
    plex.add("plex1")
    _snapshot(hook, "plex1", known, "438631" if known == "Dune" else "1")
    plex.unread = {"Movies"}

    hook.run()

    assert plex.searches == ["Dune"]


def test_a_title_waiting_on_plex_holds_up_no_other_title(hook, plex):  # noqa: F811
    hook.cfg.asset_renamerr.asset_types = [LOGO]
    plex.add("plex1")
    dune_waits, arrival_done = threading.Event(), threading.Event()
    uploads, in_time = [], []

    def on_upload(title):
        uploads.append(title)
        if title == "Dune":
            dune_waits.set()
            in_time.append(arrival_done.wait(5))

    plex.on_upload = on_upload
    dune = threading.Thread(target=hook.run)
    dune.start()
    waiting = dune_waits.wait(5)
    hook.run("Arrival")
    arrival_done.set()
    dune.join()

    assert (waiting, uploads, in_time) == (True, ["Dune", "Arrival"], [True])


def test_two_webhooks_of_one_title_upload_its_art_once(hook, plex):  # noqa: F811
    hook.cfg.asset_renamerr.asset_types = [LOGO]
    plex.add("plex1")
    _snapshot(hook, "plex1")
    started, second = threading.Event(), threading.Event()

    def on_upload(_title):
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

    while_down = module._plex_client_for("plex1"), module.servers_down()
    plex.down.clear()
    within_the_minute = module._plex_client_for("plex1")
    tries = len(plex.tries)
    monkeypatch.setattr(asset_direct_apply, "PLEX_RETRY_SECONDS", 0)
    after_it = module._plex_client_for("plex1")

    assert while_down == (None, [SILENT.replace("plex2", "plex1")])
    assert (within_the_minute, tries) == (None, 1)
    assert after_it is not None
    assert module.servers_down() == []
