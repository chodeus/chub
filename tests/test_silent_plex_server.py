"""One Plex server of two does not answer: the run, the webhook job and a Match say which."""

from types import SimpleNamespace

import pytest
from PIL import Image

from backend.util.config import ChubConfig, InstanceDetail, PlexScope
from backend.util.database import ChubDB
from backend.util.poster_jobs import _process_poster_rename_job, _process_webhook_job
from tests.conftest import StubLogger, discord_text
from tests.test_poster_renamerr import _apply_dune_pick, _poster_run_with_chained_assets

SILENT = "Instance plex2 failed: could not connect to Plex — see the server log"
NEW_POSTER = "Movies: 1 got a new poster in Plex"


def _plex_movie(server, plex_id, title, year, tmdb):
    return {"instance_name": server, "plex_id": plex_id, "library_name": "Movies", "asset_type": "movie",
            "title": title, "normalized_title": title.lower(), "year": year, "season_number": None,
            "labels": [], "guids": {"tmdb": tmdb}}


@pytest.fixture
def two_servers(tmp_path, monkeypatch):
    """Poster Renamerr uploading Dune to plex1 and plex2; the hosts in ``down`` do not answer."""
    m, *_ = _poster_run_with_chained_assets(tmp_path, monkeypatch)
    down, sent = {"plex2"}, []

    class FakePlex:
        def __init__(self, url, *_a):
            self.host = url.removeprefix("http://")

        def is_connected(self):
            return self.host not in down

        def get_libraries(self):
            return ["Movies"]

        def section_type(self, _library):
            return "movie"

        def find_live(self, libraries, row, _known=()):
            return [{"library_name": lib, "plex_id": "501", "title": row["title"]} for lib in libraries], []

        def upload_poster(self, **_kw):
            return True

        def remove_label(self, *_a, **_k):
            return True

        def copies_without_upload(self, *_a, **_k):
            return []

    def open_db(*_a, **_k):
        return ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"))

    cfg = m.full_config
    cfg.poster_renamerr.apply_method = "plex"
    cfg.poster_renamerr.run_asset_renamerr = False
    for name in ("plex1", "plex2"):
        cfg.instances.plex[name] = InstanceDetail(url=f"http://{name}", api="x")
        cfg.poster_renamerr.plex_scope.append(
            PlexScope(instance=name, library_names=["Movies"], add_posters=True)
        )
    with open_db() as db:
        for name in ("plex1", "plex2"):
            db.plex.upsert(_plex_movie(name, "501", "Dune", 2021, "438631"))
        dune = dict(db.media.get_by_id(1))

    def manager(_cfg, _log, module_name):
        def send(output):
            sent.append(discord_text(module_name, output))

        return SimpleNamespace(send_notification=send)

    monkeypatch.setattr("backend.util.upload_posters.load_config", lambda: cfg)
    monkeypatch.setattr("backend.util.upload_posters.PlexClient", FakePlex)
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: None
    )
    monkeypatch.setattr("backend.util.poster_jobs.ChubDB", open_db)
    monkeypatch.setattr("backend.modules.poster_renamerr.NotificationManager", manager)
    monkeypatch.setattr("backend.util.notification.NotificationManager", manager)
    return SimpleNamespace(run=m.run, down=down, sent=sent, dune=dune, db=open_db, cfg=cfg)


def test_a_run_names_the_silent_server_beside_what_the_other_one_got(two_servers):
    two_servers.run()

    [note] = two_servers.sent
    assert note == {NEW_POSTER: "• Dune (2021)", "Not uploaded": SILENT}


def test_a_run_with_nothing_new_does_not_say_nothing_changed_for_a_silent_server(two_servers):
    two_servers.run()
    two_servers.sent.clear()

    two_servers.run()

    assert two_servers.sent == [{"": "No posters were uploaded.", "Not uploaded": SILENT}]


def test_a_run_that_reached_every_server_says_nothing_changed(two_servers):
    two_servers.down.clear()
    two_servers.run()
    two_servers.sent.clear()

    two_servers.run()

    assert two_servers.sent == [{"": "No posters were uploaded (nothing changed)."}]


def test_a_run_whose_uploads_failed_counts_them(two_servers, monkeypatch):
    two_servers.down.clear()
    monkeypatch.setattr("backend.util.upload_posters.PlexClient.upload_poster", lambda *_a, **_k: False)

    two_servers.run()

    assert two_servers.sent == [
        {"": "No posters were uploaded.\n1 poster could not be placed: see the server log"}
    ]


@pytest.mark.parametrize("webhook", [False, True])
def test_a_poster_whose_border_failed_is_told_once_beside_the_one_that_went_up(two_servers, tmp_path, webhook):
    """No border, no staged file: the uploader's own count already holds it."""
    two_servers.down.clear()
    two_servers.cfg.poster_renamerr.run_border_replacerr = True
    two_servers.cfg.border_replacerr.border_workers = 1
    two_servers.cfg.border_replacerr.border_colors = ["#00FF00"]
    Image.new("RGB", (1000, 1500)).save(tmp_path / "src" / "Arrival (2016) {tmdb-329865}.jpg")
    with two_servers.db() as db:
        arrival = {"title": "Arrival", "normalized_title": "arrival", "alternate_titles": "[]", "year": 2016,
                   "tmdb_id": 329865, "folder": "Arrival (2016)", "status": "released", "has_content": 1}
        db.media.upsert(arrival, "movie", "radarr", "radarr1")
        for name in ("plex1", "plex2"):
            db.plex.upsert(_plex_movie(name, "502", "Arrival", 2016, "329865"))
        rows = [dict(db.media.get_by_id(n)) for n in (1, 2)]

    if webhook:
        _process_poster_rename_job({"media_items": rows}, StubLogger(), 1)
    else:
        two_servers.run()

    [note] = [n for n in two_servers.sent if NEW_POSTER in n]
    assert note == {
        "": "1 poster could not be placed: see the server log", NEW_POSTER: "• Arrival (2016)",
    }


def test_a_title_plex_does_not_have_is_no_failed_upload(two_servers, monkeypatch):
    two_servers.down.clear()
    monkeypatch.setattr("backend.util.upload_posters.PlexClient.find_live", lambda *_a, **_k: ([], []))
    with two_servers.db() as db:
        db.plex.execute_query("UPDATE plex_media_cache SET title='Arrival', normalized_title='arrival', guids='{}'")

    two_servers.run()

    assert two_servers.sent == [{"": "No posters were uploaded (1 has no match in Plex)."}]


def test_an_upload_that_broke_off_is_told_with_its_reason(two_servers, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("no space")

    monkeypatch.setattr("backend.util.upload_posters.PosterUploader._process_instance", broken)

    two_servers.run()

    [note] = two_servers.sent
    assert note[""] == "No posters were uploaded."
    assert note["Not uploaded"].startswith("Poster upload failed: ")


def test_a_webhook_tells_only_the_posters_it_uploaded(two_servers):
    two_servers.down.clear()
    jobs = {"media_items": [two_servers.dune]}

    first = _process_poster_rename_job(jobs, StubLogger(), 1)
    told = list(two_servers.sent)
    second = _process_poster_rename_job(jobs, StubLogger(), 2)

    assert (first["success"], second["success"]) == (True, True)
    assert told == [{NEW_POSTER: "• Dune (2021)"}]
    assert two_servers.sent == told  # Plex had it: nothing to tell


def test_the_silent_server_gets_the_poster_on_the_run_after_it_is_back(two_servers):
    two_servers.run()
    two_servers.sent.clear()
    two_servers.down.clear()

    two_servers.run()

    [note] = two_servers.sent
    assert list(note) == [NEW_POSTER]


def test_a_webhook_job_and_its_notification_name_the_silent_server(two_servers):
    result = _process_poster_rename_job({"media_items": [two_servers.dune]}, StubLogger(), 1)

    assert result["success"] is True
    assert result["message"] == f"Successfully processed 1/1 items ({SILENT})"
    [note] = two_servers.sent
    assert note["Not uploaded"] == SILENT


def test_a_webhook_names_the_silent_server_in_its_own_job(two_servers, monkeypatch):
    """The *arr stubbed at its client; the film's row is the stored one."""
    film = {"title": "Dune", "year": 2021}
    processor = SimpleNamespace(
        config=ChubConfig(),
        _validate_webhook=lambda *_a: {
            "success": True, "media_id": 1,
            "instance_info": {"type": "radarr", "name": "radarr1", "url": "u", "api": "k"},
        },
        wait_for_plex_availability=lambda *_a, **_k: True,
        servers_behind=lambda **_k: [],
    )
    arr = SimpleNamespace(
        is_connected=lambda: True, get_movie=lambda _id: film,
        add_profile_names=lambda _items: None, session=None,
    )
    monkeypatch.setattr("backend.util.webhook_processor.WebhookProcessor", lambda _log: processor)
    monkeypatch.setattr("backend.util.arr.create_arr_client", lambda *_a: arr)
    monkeypatch.setattr("backend.util.poster_jobs._process_media_record", lambda media, _t: [media])
    monkeypatch.setattr("backend.util.poster_jobs._update_media_record", lambda *_a: None)

    result = _process_webhook_job({"webhook_data": {"eventType": "Download"}}, StubLogger(), 1)

    assert result["message"] == f"Webhook processed successfully: Dune ({SILENT})"


def test_a_webhook_job_no_server_answered_fails_and_names_them(two_servers):
    two_servers.down.add("plex1")

    result = _process_poster_rename_job({"media_items": [two_servers.dune]}, StubLogger(), 1)

    assert result["success"] is False
    assert SILENT in result["message"] and SILENT.replace("plex2", "plex1") in result["message"]
    assert two_servers.sent == []


def test_a_match_names_the_silent_server(two_servers, tmp_path):
    _picked, reply = _apply_dune_pick(tmp_path)

    assert reply["data"]["applied"] is True
    assert reply["message"] == f"Poster applied to Plex. {SILENT}"


def test_a_match_no_server_answered_names_them(two_servers, tmp_path):
    two_servers.down.add("plex1")

    _picked, reply = _apply_dune_pick(tmp_path)

    assert reply["data"]["applied"] is False
    assert reply["message"].startswith("Match saved and locked — it will be applied on the next")
    assert SILENT in reply["message"] and SILENT.replace("plex2", "plex1") in reply["message"]
