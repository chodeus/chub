"""Webhooks from Lidarr, posted to CHUB and their due jobs run by the test; Lidarr, Plex and the online sources answer at requests' transport."""

import json
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import webhooks
from backend.modules import poster_renamerr
from backend.modules.music_uploader import MusicUploader
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import InstanceDetail
from backend.util.poster_jobs import _process_poster_rename_job, _process_webhook_job
from tests.conftest import StubLogger
from tests.test_music_uploader import (  # noqa: F401
    ALBUM_FILE,
    ARTIST_FILE,
    FANART,
    NEVERMIND,
    NIRVANA,
    MusicPlex,
    _key,
    lib,
)

BLEACH = "f1afec0b-26dd-3db5-9aa1-c91229a74a24"
SOMEBODY = "0b6e4a3c-3e8a-4c4b-9f0e-0c8f0f5a1d11"
THEIRS = "7c3a7f52-7c1d-4b53-8f43-0f5a3a1b2c22"
ON_DISK = {"trackFileCount": 12, "sizeOnDisk": 1}
RUN = {"webhook": _process_webhook_job, "poster_rename": _process_poster_rename_job}


class Lidarr:
    """Its API: Nirvana with Nevermind on disk, and Bleach not yet."""

    def __init__(self):
        self.broken = set()
        self.artist = {
            "id": 7,
            "artistName": "Nirvana",
            "foreignArtistId": NIRVANA,
            "path": "/music/Nirvana",
            "monitored": True,
            "qualityProfileId": 1,
            "tags": [],
            "statistics": ON_DISK,
        }
        self.albums = [
            self.album(31, "Nevermind", NEVERMIND, "1991-09-24", ON_DISK),
            self.album(32, "Bleach", BLEACH, "1989-06-15", {"trackFileCount": 0}),
        ]

    @staticmethod
    def album(number, title, mbid, released, statistics):
        return {
            "id": number,
            "title": title,
            "foreignAlbumId": mbid,
            "releaseDate": f"{released}T00:00:00Z",
            "monitored": True,
            "statistics": statistics,
        }

    def answer(self, request):
        parts = urlparse(request.url)
        page = parts.path.removeprefix("/api/v1/")
        if page == "album":
            assert parse_qs(parts.query) == {"artistId": ["7"]}
        pages = {
            "system/status": {"appName": "Lidarr", "version": "3.0.0"},
            "artist/7": self.artist,
            "album": self.albums,
            "tag": [],
            "qualityprofile": [{"id": 1, "name": "Lossless"}],
        }
        status = 500 if page in self.broken else 200 if page in pages else 404
        return status, json.dumps(pages.get(page)).encode(), {}


class Imports:
    """Lidarr tells CHUB what it imported."""

    def __init__(self, library, monkeypatch):
        self.lib, self.logger, self.lidarr = library, StubLogger(), Lidarr()
        library.servers["lidarr.test"] = self.lidarr
        library.cfg.general.webhook_secret = ""
        for place in ("api.webhooks", "util.webhook_processor"):
            monkeypatch.setattr(f"backend.{place}.load_config", lambda: library.cfg)
        opens = "backend.util.poster_jobs.ChubDB"
        monkeypatch.setattr(opens, lambda *_a, **_k: library.db())
        self.waited = 0
        monkeypatch.setattr(
            "backend.util.webhook_processor.time.sleep",
            lambda seconds: self.pause() if seconds >= 10 else library.sleep(seconds),
        )
        monkeypatch.setattr(webhooks.webhook_limiter, "_buckets", {})
        with library.db() as db:  # as before the first sync
            db.media.execute_query("DELETE FROM media_cache")
        self.app = FastAPI()
        self.app.state.logger = StubLogger()
        self.app.include_router(webhooks.router)

    def pause(self):
        """One wait for Plex's scan; the pauses between the sources' requests are shorter."""
        self.waited += 1

    def post(self, album=31, event="Download", **more):
        """The status CHUB answers a webhook with; Lidarr names one album in each."""
        body = {
            "eventType": event,
            "instanceName": "Lidarr",
            "artist": {"id": 7, "name": "Nirvana", "mbId": NIRVANA},
            **more,
        }
        if album:
            [title] = [a["title"] for a in self.lidarr.albums if a["id"] == album]
            body["album"] = {"id": album, "title": title}
        with self.lib.db() as db:
            self.app.state.db = db
            url = "/api/webhooks/poster/add?instance=lidarr1"
            answer = TestClient(self.app).post(url, json=body)
        return answer.json()["data"]["status"]

    def work(self, minutes=0):
        """Run the jobs due in ``minutes``; their results."""
        now = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        due = "status='pending' AND (scheduled_at IS NULL OR scheduled_at <= ?)"
        with self.lib.db() as db:
            jobs = db.media.execute_query(
                f"SELECT id, type, payload FROM jobs WHERE {due}",
                (now.isoformat(),),
                fetch_all=True,
            )
            results = []
            for job in jobs:
                db.media.execute_query(
                    "UPDATE jobs SET status='success' WHERE id=?", (job["id"],)
                )
                results.append(
                    RUN[job["type"]](
                        json.loads(job["payload"]), self.logger, job["id"], db
                    )
                )
        return results

    def handle(self, *args, **kwargs):
        """The result of the one job a webhook makes."""
        status = self.post(*args, **kwargs)
        assert status == "enqueued"
        [result] = self.work()
        return result

    def stored(self):
        with self.lib.db() as db:
            return {(row["asset_type"], row["title"]) for row in db.media.get_all()}


@pytest.fixture
def lidarr(lib, monkeypatch):  # noqa: F811
    return Imports(lib, monkeypatch)


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_an_import_gets_its_online_pictures(lidarr, apply_method):
    lidarr.lib.options.apply_method = apply_method
    lidarr.lib.fanart(artist=b"fan artist", album=b"fan album")
    result = lidarr.handle()
    assert result["message"] == "Webhook processed successfully: Nevermind"
    assert lidarr.lib.plex.shown() == {
        "11": _key(b"fan artist"),
        "21": _key(b"fan album"),
    }
    assert lidarr.stored() == {("artist", "Nirvana"), ("album", "Nevermind")}
    [sent] = lidarr.lib.sent
    assert [a["title"] for a in sent["album"]] == ["Nevermind"]
    waited, later = lidarr.waited, lidarr.work(minutes=60)
    assert (waited, later) == (0, [])


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_an_import_gets_the_users_own_files(lidarr, apply_method):
    options = lidarr.lib.options
    options.apply_method = apply_method
    options.artist_sources = options.album_sources = ["local"]
    lidarr.lib.file(ARTIST_FILE, b"my artist")
    lidarr.lib.file(ALBUM_FILE, b"my album")
    result = lidarr.handle()
    assert result["success"]
    if apply_method == "plex":
        mine = {"11": _key(b"my artist"), "21": _key(b"my album")}
        assert lidarr.lib.plex.shown() == mine
    else:
        placed = (lidarr.lib.root / "assets").rglob("*.jpg")
        assert {p.read_bytes() for p in placed} == {b"my artist", b"my album"}


def test_an_online_picture_goes_before_the_imports_file(lidarr):
    lidarr.lib.options.apply_method = "kometa"
    lidarr.lib.file(ALBUM_FILE, b"my album")
    lidarr.lib.fanart(album=b"fan album")
    lidarr.handle()
    assert lidarr.lib.plex.shown()["21"] == _key(b"fan album")
    assert not list((lidarr.lib.root / "assets").rglob("*.jpg"))


def test_an_import_leaves_another_albums_file_to_the_next_run(lidarr):
    """With the user's own files just switched off, which takes them all out."""
    options, assets = lidarr.lib.options, lidarr.lib.root / "assets"
    options.apply_method, options.album_sources = "kometa", ["local"]
    lidarr.lidarr.albums[1]["statistics"] = ON_DISK
    lidarr.lib.plex.add("22", "Bleach", "Nirvana", year=1989, provider=None)
    lidarr.lib.file(f"Nirvana - Bleach {{mbid-{BLEACH}}}.jpg", b"my bleach")
    lidarr.lib.fanart(album=b"fan album")
    lidarr.handle(album=32)
    assert [p.read_bytes() for p in assets.rglob("*.jpg")] == [b"my bleach"]

    options.album_sources = ["fanart"]
    lidarr.handle(album=31)
    assert lidarr.lib.plex.shown()["21"] == _key(b"fan album")
    assert [p.read_bytes() for p in assets.rglob("*.jpg")] == [b"my bleach"]

    PosterRenamerr(logger=StubLogger()).run()
    assert not list(assets.rglob("*.jpg"))


def test_only_the_import_is_looked_up(lidarr):
    """Not the artist's other album, nor another artist's of the same name."""
    lidarr.lib.add_row("Bleach", BLEACH, "Nirvana", "1989-06-15")
    lidarr.lib.plex.add("22", "Bleach", "Nirvana", year=1989, provider=None)
    theirs = {"parent_musicbrainz_id": SOMEBODY}
    lidarr.lib.add_row("Nevermind", THEIRS, "Somebody Else", "2001-01-01", **theirs)
    lidarr.lib.plex.add("23", "Nevermind", "Somebody Else", year=2001, provider=None)
    lidarr.lib.options.album_sources = ["coverart"]
    lidarr.handle()
    asked = [url for url in lidarr.lib.online if "coverartarchive" in url]
    assert [url.rsplit("/", 1)[1] for url in asked] == [NEVERMIND]


def test_an_import_waits_for_its_album_as_plex_lists_it(lidarr, monkeypatch):
    """The artist is in Plex already, and so is an album of this name by another."""
    lidarr.lib.fanart(album=b"fan album")
    new = lidarr.lib.plex.items.pop("21")
    lidarr.lib.plex.add("12", "Somebody Else")
    lidarr.lib.plex.add("29", "Nevermind", "Somebody Else", year=2001, provider=None)

    def pause():
        lidarr.waited += 1
        if lidarr.waited == 2:
            lidarr.lib.plex.items["21"] = new

    monkeypatch.setattr(lidarr, "pause", pause)
    lidarr.handle()
    waited, later = lidarr.waited, lidarr.work(minutes=60)
    assert (waited, later) == (2, [])
    assert lidarr.lib.plex.shown()["21"] == _key(b"fan album")
    assert lidarr.lib.plex.shown()["29"] is None


def test_an_import_waits_for_the_server_its_pictures_go_to(lidarr, monkeypatch):
    """The other server has the album already, and gets no pictures."""
    library = lidarr.lib
    library.options.apply_method = "kometa"
    library.fanart(album=b"fan album")
    library.servers["127.0.0.2"] = other = MusicPlex()
    other.add("51", "Nirvana", mbid=NIRVANA)
    other.add("61", "Nevermind", "Nirvana", year=1991)
    library.cfg.instances.plex["plex2"] = InstanceDetail(
        url="http://127.0.0.2:32400", api="y"
    )
    new = library.plex.items.pop("21")
    monkeypatch.setattr(
        lidarr, "pause", lambda: library.plex.items.setdefault("21", new)
    )
    lidarr.handle()
    later = lidarr.work(minutes=60)
    assert later == []
    assert library.plex.shown()["21"] == _key(b"fan album")


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_an_album_plex_lists_late_gets_its_picture_10_minutes_later(
    lidarr, apply_method
):
    lidarr.lib.options.apply_method = apply_method
    lidarr.lib.fanart(album=b"fan album")
    new = lidarr.lib.plex.items.pop("21")
    lidarr.handle()
    lidarr.lib.plex.items["21"] = new
    later = [len(lidarr.work(minutes=wait)) for wait in (9, 10, 60)]
    assert later == [0, 1, 0]
    assert lidarr.lib.plex.shown()["21"] == _key(b"fan album")


def test_an_album_plex_never_lists_is_looked_for_once_more(lidarr):
    lidarr.lib.fanart(album=b"fan album")
    del lidarr.lib.plex.items["21"]
    lidarr.handle()
    jobs = [len(lidarr.work(minutes=wait)) for wait in (10, 60)]
    assert jobs == [1, 0]


@pytest.mark.parametrize("used,looks", [(None, 1), (["Films"], 0)])
def test_the_first_music_of_a_server_is_looked_for_again_too(lidarr, used, looks):
    """``used`` are the libraries CHUB may use, None for all."""
    lidarr.lib.options.apply_method = "kometa"
    lidarr.lib.cfg.instances.plex["plex1"].enabled_libraries = used
    lidarr.lib.fanart(album=b"fan album")
    lidarr.lib.plex.items.clear()
    lidarr.handle()
    jobs = lidarr.work(minutes=60)
    assert len(jobs) == looks


@pytest.mark.parametrize("posters", ["plex", "kometa"])
def test_the_retry_of_an_upload_looks_for_a_late_album_as_well(lidarr, posters):
    """``posters`` is where the retry's settings put them: online pictures go to Plex either way."""
    library = lidarr.lib
    library.options.album_sources = ["fanart"]
    library.fanart(album=b"fan album")
    library.file(ARTIST_FILE, b"my artist")
    new = library.plex.items.pop("21")
    library.plex.broken["POST", "/library/metadata/11/posters"] = 500
    lidarr.handle()

    library.plex.broken.clear()
    library.options.apply_method = posters
    first = lidarr.work(minutes=10)
    library.plex.items["21"] = new
    second = lidarr.work(minutes=60)
    assert (len(first), len(second)) == (1, 1)
    assert library.plex.shown()["21"] == _key(b"fan album")


def test_two_imports_of_an_artist_at_once_leave_its_picture_chubs(lidarr, monkeypatch):
    lidarr.lib.fanart(artist=b"fan artist")
    lidarr.lidarr.albums[1]["statistics"] = ON_DISK
    lidarr.lib.plex.add("22", "Bleach", "Nirvana", year=1989)
    listing, others = MusicUploader._read_copies, []

    def list_after_the_other(self, client):
        if not others:
            others.append(lidarr.post(album=32))
            job = threading.Thread(
                target=lambda: others.extend(lidarr.work()), daemon=True
            )
            job.start()
            job.join(20)
            assert not job.is_alive(), "the two jobs wait for each other"
        return listing(self, client)

    monkeypatch.setattr(MusicUploader, "_read_copies", list_after_the_other)
    lidarr.handle()
    assert (others[0], others[1]["success"]) == ("enqueued", True)
    assert lidarr.lib.states()["11"] == ("placed", "fanart")


def test_a_dry_run_looks_once(lidarr):
    lidarr.lib.options.dry_run = True
    lidarr.lib.fanart(album=b"fan album")
    del lidarr.lib.plex.items["21"]
    lidarr.handle()
    later = lidarr.work(minutes=60)
    assert later == []


def test_an_added_artist_is_stored_with_the_albums_on_disk(lidarr):
    lidarr.lib.fanart(artist=b"fan artist", album=b"fan album")
    result = lidarr.handle(album=None, event="ArtistAdd")
    assert result["success"]
    assert lidarr.stored() == {("artist", "Nirvana"), ("album", "Nevermind")}
    assert lidarr.lib.plex.shown()["21"] == _key(b"fan album")


@pytest.mark.parametrize("sources", [["fanart"], ["local"]])
@pytest.mark.parametrize(
    "theirs,ours",
    [
        ("Don’t Stop", "Don't Stop"),
        ("Anti‐Hero", "Anti-Hero"),
        ("Nevermind… (Live)", "Nevermind... [Live]"),
        ('"Nevermind"', "“Nevermind”"),
    ],
)
def test_an_album_new_to_plex_is_found_whatever_its_punctuation(
    lidarr, sources, theirs, ours
):
    """``theirs`` is the title in Plex, whose search takes each sign for itself."""
    lidarr.lib.plex.items["21"].title = theirs
    lidarr.lidarr.albums[0]["title"] = ours
    lidarr.lib.options.album_sources = sources
    lidarr.lib.fanart(album=b"a cover")
    lidarr.lib.file(f"Nirvana - {ours} {{mbid-{NEVERMIND}}}.jpg", b"a cover")
    with lidarr.lib.db() as db:  # the last scan's, from before the import
        db.plex.upsert(
            {
                "instance_name": "plex1",
                "plex_id": "12",
                "plex_guid": "plex://artist/12",
                "library_name": "Music",
                "asset_type": "artist",
                "title": "Somebody Else",
                "normalized_title": "somebodyelse",
                "year": None,
                "season_number": None,
                "labels": [],
                "guids": {},
            }
        )
    lidarr.handle()
    assert lidarr.waited == 0 and lidarr.lib.plex.shown()["21"] == _key(b"a cover")


def test_an_added_artist_is_not_waited_for(lidarr):
    """Plex has nothing to scan yet, so no later look either."""
    lidarr.lib.plex.items.clear()
    lidarr.lib.plex.add("12", "Somebody Else", mbid=SOMEBODY)
    lidarr.lib.add_row("Somebody Else", SOMEBODY)
    lidarr.lib.fanart(artist=b"fan artist")
    lidarr.handle(album=None, event="ArtistAdd")
    waited, later = lidarr.waited, lidarr.work(minutes=60)
    assert (waited, later) == (0, [])


def test_an_album_that_shares_its_artists_name_is_the_import(lidarr):
    """Two rows of one title: the wait is for the album."""
    lidarr.lidarr.albums.append(
        lidarr.lidarr.album(33, "Nirvana", BLEACH, "2002-10-29", ON_DISK)
    )
    result = lidarr.handle(album=33)
    assert result["data"]["media"]["asset_type"] == "album"
    assert lidarr.stored() == {("artist", "Nirvana"), ("album", "Nirvana")}
    assert lidarr.waited > 0


def test_each_album_has_a_job_and_a_second_import_of_one_has_none(lidarr):
    told = [lidarr.post(31), lidarr.post(32), lidarr.post(31, isUpgrade=True)]
    assert told == ["enqueued", "enqueued", "debounced"]


def test_a_lidarr_poster_renamerr_leaves_out_is_ignored(lidarr):
    lidarr.lib.options.instances = []
    result = lidarr.handle()
    assert result["success"]
    assert result["message"] == (
        "Webhook ignored: lidarr1 is not selected under Instances in Poster Renamerr"
    )
    assert lidarr.stored() == set()


@pytest.mark.parametrize("page", ["artist/7", "album", "tag"])
def test_a_lidarr_that_cannot_be_read_fails_the_job(lidarr, page):
    lidarr.lidarr.broken.add(page)
    result = lidarr.handle()
    assert not result["success"]
    assert lidarr.stored() == set()


@pytest.mark.parametrize(
    "broken, said",
    [
        ("source", "online music art waits for the next run"),
        ("upload", "1 online music picture failed"),
        ("server", "online music art stopped, see the log"),
    ],
)
def test_an_imports_job_says_what_did_not_work(lidarr, broken, said):
    lidarr.lib.fanart(album=b"fan album")
    if broken == "source":
        lidarr.lib.pages[FANART + NIRVANA] = requests.ConnectionError("down")
    elif broken == "upload":
        lidarr.lib.plex.broken["POST", "/library/metadata/21/posters"] = 500
    else:
        lidarr.lib.options.plex_scope[0].add_posters = False
    result = lidarr.handle()
    assert result["success"]
    assert result["message"].startswith("Webhook processed successfully: Nevermind (")
    assert f"({said})" in result["message"]


def test_an_import_holds_others_up_for_its_files_not_for_its_lookups(
    lidarr, monkeypatch
):
    held, lock = {}, poster_renamerr._POSTER_CACHE_REBUILD_LOCK
    send, copy = lidarr.lib.send, PosterRenamerr.process_file

    def ask(request, **kwargs):
        host = urlparse(request.url).hostname
        if "fanart" in host or request.method == "POST":
            held[host] = lock.locked()
        return send(request, **kwargs)

    def placed(self, *args):
        held["file"] = lock.locked()
        return copy(self, *args)

    monkeypatch.setattr(lidarr.lib, "send", ask)
    monkeypatch.setattr(PosterRenamerr, "process_file", placed)
    lidarr.lib.file(ARTIST_FILE, b"my artist")
    lidarr.lib.fanart(album=b"fan album")
    lidarr.handle()
    assert held == {
        "webservice.fanart.tv": False,
        "assets.fanart.tv": False,
        "127.0.0.1": False,
        "file": True,
    }
