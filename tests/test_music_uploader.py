"""Online pictures of artists and albums in Plex, through real runs and plexapi; Plex and the sources answer at requests' transport."""

import json
import sqlite3
from hashlib import sha1
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import quoteattr

import pytest
import requests

from backend.modules import music_uploader
from backend.modules.border_replacerr import BorderReplacerr
from backend.modules.outranked_files import withdraw
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util import music_art
from backend.util.config import InstanceDetail, PlexScope, PosterRenamerrConfig
from backend.util.database import ChubDB
from backend.util.database.episode_cards import EpisodeCards
from backend.util.database.music_art import MusicArtRecords
from backend.util.database.music_images_cache import MusicImagesCache
from backend.util.run_summary import _music_text
from tests.conftest import StubLogger, discord_text, rename_instance
from tests.test_episode_cards import _show_run, _solid_jpeg

NIRVANA = "5b11f4ce-a62d-471e-81fc-a69a8278c7da"
NEVERMIND = "1b022e01-4da6-387b-8658-8678046e4cef"
FANART = "https://webservice.fanart.tv/v3/music/"
AUDIODB = "https://www.theaudiodb.com/api/v1/json/k3y"
COVERART = "https://coverartarchive.org/release-group/"
ARTIST_FILE = f"Nirvana {{mbid-{NIRVANA}}}.jpg"
ALBUM_FILE = f"Nirvana - Nevermind {{mbid-{NEVERMIND}}}.jpg"
AGENT = "metadata://posters/agent"


def _tag(tag, inner="", /, **attrs):
    given = " ".join(f"{k}={quoteattr(str(v))}" for k, v in attrs.items())
    return f"<{tag} {given}>{inner}</{tag}>"


def _key(data):
    return f"upload://posters/{sha1(data, usedforsecurity=False).hexdigest()}"


class MusicPlex:
    """One Plex server with a music library: its artists and albums, each with its pictures."""

    def __init__(self):
        self.up = True
        self.items = {}
        self.asked = []
        self.broken = {}  # (method, path) -> its status, None for no answer

    def add(self, key, title, artist=None, mbid=None, year=None, provider="lastfm"):
        """An artist, or an album of ``artist``; ``provider`` is that of its picture, None for no picture."""
        own = {AGENT: provider} if provider else {}
        self.items[key] = SimpleNamespace(
            key=key,
            title=title,
            artist=artist,
            mbid=mbid,
            year=year,
            pictures=own,
            shown=next(iter(own), None),
            changed=1,
            art=None,  # its background: the agent's, or what was uploaded
            locked=set(),
            labels=[],
        )
        return self.items[key]

    def show(self, item, key):
        """What a pick in Plex, or an upload, does."""
        item.pictures.setdefault(key, None)
        item.shown, item.changed = key, item.changed + 1
        item.locked.add("thumb")

    def shown(self):
        return {key: item.shown for key, item in self.items.items()}

    def count(self, method, end):
        return sum(m == method and path.endswith(end) for m, path in self.asked)

    def answer(self, request):
        parts = urlparse(request.url)
        method, path = request.method, parts.path
        self.asked.append((method, path))
        status = self.broken.get((method, path), 200)
        if not self.up or status is None:
            raise requests.ConnectionError("Connection refused")
        asked = parse_qs(parts.query, keep_blank_values=True)
        page = self._page(method, path, asked, request) if status == 200 else ""
        return (404 if page is None else status), (page or "").encode(), {}

    def _page(self, method, path, asked, request):
        if path in ("/", "/library"):
            return _tag("MediaContainer", version="1.41", machineIdentifier="m")
        if path == "/library/sections":
            music = _tag("Directory", key=5, type="artist", title="Music")
            return _tag("MediaContainer", music)
        if path == "/library/sections/5/all":
            if method == "PUT":
                return self._edit(asked)
            if "includeMeta" in asked:  # what a search by artist asks first
                name = _tag("Field", key="artist.title", type="string")
                kind = _tag("Type", name, type="artist")
                text = _tag("FieldType", _tag("Operator", key="="), type="string")
                return _tag("MediaContainer", _tag("Meta", kind + text))
            albums = asked["type"] == ["9"]
            # From a name's start or a space, each sign for itself: ’ is not '.
            title, artist = (
                f" {asked.get(field, [''])[0]}".lower()
                for field in ("title", "artist.title")
            )
            found = [
                i
                for i in self.items.values()
                if bool(i.artist) == albums
                and title in f" {i.title}".lower()
                and artist in f" {i.artist}".lower()
            ]
            return self._list(found, request.headers)
        if path.startswith("/library/sections/5/"):
            return _tag("MediaContainer", size=0, totalSize=0)
        item = self.items.get(path.split("/")[3])
        part = path.split("/")[4:]
        if item is None:
            return None
        if not part:
            return _tag("MediaContainer", self._xml(item, whole=True), size=1)
        if part == ["children"]:
            found = [i for i in self.items.values() if i.artist == item.title]
            return self._list(found, request.headers)
        if (method, part) == ("POST", ["arts"]):
            item.art = request.body
            return ""
        assert part == ["posters"], (method, path)
        if method == "POST":
            self.show(item, _key(request.body))
            return ""
        photos = [
            _tag(
                "Photo",
                key=f"/file/{key}",
                ratingKey=key,
                selected=int(key == item.shown),
                **({"provider": provider} if provider else {}),
            )
            for key, provider in item.pictures.items()
        ]
        return _tag("MediaContainer", "".join(photos), size=len(photos))

    def _list(self, found, headers):
        start = int(headers.get("X-Plex-Container-Start", 0))
        page = found[start : start + int(headers.get("X-Plex-Container-Size", 100))]
        xml = "".join(self._xml(item) for item in page)
        return _tag("MediaContainer", xml, size=len(page), totalSize=len(found))

    def _edit(self, asked):
        item = self.items[asked["id"][0]]
        for field in ("thumb", "art"):
            if asked.get(f"{field}.locked") == ["1"]:
                item.locked.add(field)
        gone = asked.get("label[].tag.tag-", [])
        item.labels = [label for label in item.labels if label not in gone]
        return ""

    @staticmethod
    def _xml(item, whole=False):
        about = {
            "ratingKey": item.key,
            "key": f"/library/metadata/{item.key}",
            "title": item.title,
            "type": "album" if item.artist else "artist",
            "librarySectionID": 5,
            "librarySectionTitle": "Music",
        }
        if item.shown:
            about["thumb"] = f"/library/metadata/{item.key}/thumb/{item.changed}"
        if item.art:
            about["art"] = f"/library/metadata/{item.key}/art/1"
        if item.artist:
            about["parentTitle"] = item.artist
        if item.year:
            about["year"] = item.year
        inner = _tag("Guid", id=f"mbid://{item.mbid}") if item.mbid else ""
        if whole:
            inner += "".join(_tag("Label", tag=label) for label in item.labels)
            inner += "".join(_tag("Field", name=f, locked=1) for f in item.locked)
        return _tag("Directory", inner, **about)


class Rig(requests.adapters.BaseAdapter):
    """A Lidarr with Nirvana and Nevermind, a Plex that has both, and the online sources."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__()
        self.root, self.drive = tmp_path, tmp_path / "CL2K"
        self.cfg = _show_run(tmp_path, monkeypatch, {"CL2K": {}})[2]
        self.options = self.cfg.poster_renamerr
        self.options.instances = ["lidarr1"]
        self.options.run_asset_renamerr = False
        self.options.apply_method = "plex"
        self.options.upload_delay_ms = 0
        self.options.plex_scope = [
            PlexScope(instance="plex1", library_names=["Music"], add_posters=True)
        ]
        self.options.artist_sources = ["fanart", "audiodb", "local"]
        self.options.album_sources = ["fanart", "coverart", "audiodb", "local"]
        self.cfg.instances.lidarr["lidarr1"] = InstanceDetail(
            url="http://lidarr.test", api="k"
        )
        self.cfg.instances.plex["plex1"] = InstanceDetail(
            url="http://127.0.0.1:32400", api="x"
        )
        self.cfg.fanart.client_key = "fan"
        self.cfg.audiodb.client_key = "k3y"
        self.plex = MusicPlex()
        self.servers = {"127.0.0.1": self.plex}
        self.pages, self.online, self.sent, self.now = {}, [], [], 0.0
        self.plex.add("11", "Nirvana", mbid=NIRVANA)
        self.plex.add("21", "Nevermind", "Nirvana", year=1991, provider=None)
        with self.db() as db:
            db.media.execute_query("DELETE FROM media_cache")
        self.add_row("Nirvana", NIRVANA)
        self.add_row("Nevermind", NEVERMIND, "Nirvana", "1991-09-24")

        manager = SimpleNamespace(send_notification=self.sent.append)
        for place in ("backend.modules.poster_renamerr", "backend.util.notification"):
            monkeypatch.setattr(f"{place}.NotificationManager", lambda *a, **k: manager)
        for place in ("upload_posters", "connector"):
            monkeypatch.setattr(f"backend.util.{place}.load_config", lambda: self.cfg)
        monkeypatch.setattr(requests.Session, "get_adapter", lambda _s, url: self)
        monkeypatch.setattr(music_art.time, "sleep", self.sleep)
        monkeypatch.setattr(music_art.time, "monotonic", lambda: self.now)

    def sleep(self, seconds):
        self.now += seconds

    def close(self):
        pass

    def send(self, request, **_kwargs):
        host = urlparse(request.url).hostname
        if host in self.servers:
            status, body, headers = self.servers[host].answer(request)
        else:
            url = request.url.split("?client_key=")[0]
            self.online.append(url)
            # TheAudioDB answers 200 for an item it does not know.
            unknown = (200, b'{"artists": null, "album": null}', {})
            page = self.pages.get(url, unknown if AUDIODB in url else (404, b"", {}))
            if isinstance(page, Exception):
                raise page
            status, body, headers = page
        response = requests.Response()
        response.status_code, response._content = status, body
        response.headers.update(headers)
        response.request, response.url, response.raw = request, request.url, None
        return response

    def db(self):
        return ChubDB(StubLogger(), db_path=str(self.root / "chub.db"))

    def add_row(self, title, mbid, artist=None, released=None, lidarr="lidarr1", **own):
        """A Lidarr artist, or an album of ``artist``, as the sync stores it."""
        row = {
            "title": title,
            "normalized_title": title.lower().replace(" ", ""),
            "alternate_titles": "[]",
            "year": None,
            "folder": artist or title,
            "musicbrainz_id": mbid,
            "parent_title": artist,
            "parent_musicbrainz_id": NIRVANA if artist else None,
            "release_date": released,
            "status": "continuing",
            "has_content": 1,
            **own,
        }
        with self.db() as db:
            db.media.upsert(row, "album" if artist else "artist", "lidarr", lidarr)

    def serves(self, lookup, body, **pictures):
        """``lookup`` answers ``body``, and each of ``pictures`` {name: bytes} is on fanart.tv's host."""
        self.pages[lookup] = (200, json.dumps(body).encode(), {})
        for name, data in pictures.items():
            self.pages[self.url(name)] = (200, data, {"Content-Type": "image/jpeg"})

    @staticmethod
    def url(name):
        return f"https://assets.fanart.tv/{name}.jpg"

    def fanart(self, artist=None, album=None):
        """What fanart.tv has of Nirvana and of Nevermind."""
        named = {"artist": artist, "album": album}
        body = {}
        if artist:
            body["artistthumb"] = [{"url": self.url("artist"), "likes": "1"}]
        if album:
            cover = {"url": self.url("album"), "likes": "1"}
            body["albums"] = {NEVERMIND: {"albumcover": [cover]}}
        self.serves(FANART + NIRVANA, body, **{k: v for k, v in named.items() if v})

    def audiodb(self, data):
        """What TheAudioDB has of Nirvana."""
        found = [{"strArtistThumb": self.url("adb")}]
        self.serves(
            f"{AUDIODB}/artist-mb.php?i={NIRVANA}", {"artists": found}, adb=data
        )

    def file(self, name, data):
        (self.drive / name).write_bytes(data)

    def run(self, logger=None):
        """One full run; its Run Summary line for the online pictures, None without one."""
        self.now += 100 * 3600
        for server in self.servers.values():
            server.asked.clear()
        self.online.clear()
        self.sent.clear()
        self.logger = logger or StubLogger()
        PosterRenamerr(logger=self.logger).run()
        lines = [
            m for m in self.logger.messages["info"] if "Online music art" in str(m)
        ]
        lines = [line for line in lines if " : " in str(line) or "✅" in str(line)]
        return lines[-1].split("Online music art")[1].strip(" :") if lines else None

    def states(self):
        with self.db() as db:
            return {
                r["plex_id"]: (r["state"], r["source"]) for r in db.music_art.rows()
            }


@pytest.fixture
def lib(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


def test_an_artist_and_an_album_get_the_picture_of_their_first_source(lib):
    lib.fanart(artist=b"fan artist", album=b"fan album")

    line = lib.run()

    assert lib.plex.shown() == {"11": _key(b"fan artist"), "21": _key(b"fan album")}
    assert line == "2 uploaded, 0 already in Plex"
    assert lib.states() == {"11": ("placed", "fanart"), "21": ("placed", "fanart")}


def test_the_next_source_is_asked_when_one_has_none(lib):
    lib.fanart()
    lib.audiodb(b"adb artist")

    line = lib.run()

    assert lib.plex.shown() == {"11": _key(b"adb artist"), "21": None}
    assert line == "1 uploaded, 0 already in Plex, 1 with no picture online"


def test_a_picture_that_is_gone_makes_way_for_the_next(lib):
    pictures = [{"url": lib.url(n), "likes": n[1:]} for n in ("p9", "p5")]
    lib.serves(FANART + NIRVANA, {"artistthumb": pictures}, p5=b"second best")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"second best")


@pytest.mark.parametrize(
    "provider,replaces,shown",
    [
        ("lastfm", "missing", _key(b"fan artist")),
        ("fanarttv", "missing", AGENT),
        (None, "missing", _key(b"fan artist")),
        ("fanarttv", "all", _key(b"fan artist")),
    ],
)
def test_which_pictures_of_plexs_own_are_replaced(lib, provider, replaces, shown):
    lib.plex.add("11", "Nirvana", mbid=NIRVANA, provider=provider)
    lib.options.music_online_replaces = replaces
    lib.fanart(artist=b"fan artist")
    lib.run()
    assert lib.plex.shown()["11"] == shown


def test_a_locked_picture_is_someones_choice(lib):
    lib.plex.items["11"].locked.add("thumb")  # Last.fm's, picked by hand
    lib.fanart(artist=b"fan artist")
    lib.run()
    assert lib.plex.shown()["11"] == AGENT


def test_a_second_run_leaves_it_all_as_it_is(lib):
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.run()
    line = lib.run()
    assert line == "0 uploaded, 2 already in Plex"
    assert lib.plex.count("GET", "/posters") == 2  # what the uploads became

    line = lib.run()
    assert line == "0 uploaded, 2 already in Plex"
    assert lib.plex.count("GET", "/posters") == 0
    assert lib.plex.count("POST", "/posters") == 0


@pytest.mark.parametrize("replaces", ["missing", "all"])
@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_a_picture_picked_over_chubs_stays(lib, replaces, apply_method):
    lib.options.apply_method = apply_method
    lib.options.music_online_replaces = replaces
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart(artist=b"fan artist")
    lib.run()
    lib.plex.show(lib.plex.items["11"], "upload://posters/picked")
    for _ in range(2):
        lib.run()
        assert lib.plex.shown()["11"] == "upload://posters/picked"
        assert not list((lib.root / "assets").rglob("*.jpg"))


def test_a_better_source_takes_over_and_a_worse_one_does_not(lib):
    lib.fanart()
    lib.audiodb(b"adb artist")
    lib.run()
    lib.options.artist_sources = ["fanart"]  # which has none
    line = lib.run()
    assert line == "0 uploaded, 1 already in Plex, 1 with no picture online"
    assert lib.plex.shown()["11"] == _key(b"adb artist")

    lib.options.artist_sources = ["fanart", "audiodb"]
    lib.fanart(artist=b"fan artist")
    with lib.db() as db:
        db.music_images.execute_query("DELETE FROM music_images_cache")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
@pytest.mark.parametrize(
    "order,online",
    [
        (["local", "fanart"], False),
        (["fanart", "local"], True),
        (["fanart"], True),
        (["local"], False),
    ],
)
def test_the_order_decides_between_a_file_and_an_online_picture(
    lib, order, online, apply_method
):
    lib.options.artist_sources, lib.options.apply_method = order, apply_method
    lib.plex.add("11", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    if order == ["fanart"]:
        lib.options.music_online_replaces = "all"
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart(artist=b"fan artist")

    for _ in range(2):
        lib.run()

    placed = [p.read_bytes() for p in (lib.root / "assets").rglob("*.jpg")]
    if online:
        assert lib.plex.shown()["11"] == _key(b"fan artist")
        assert placed == []
    elif apply_method == "plex":
        assert lib.plex.shown()["11"] == _key(b"my file")
    else:
        assert placed == [b"my file"] and lib.plex.shown()["11"] == AGENT


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_a_file_fills_in_where_no_source_has_a_picture(lib, apply_method):
    lib.options.apply_method = apply_method
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart()
    lib.run()
    if apply_method == "plex":
        assert lib.plex.shown()["11"] == _key(b"my file")
    else:
        [placed] = (lib.root / "assets").rglob("*.jpg")
        assert placed.read_bytes() == b"my file"


def test_without_their_own_files_in_the_order_none_is_used(lib):
    lib.options.artist_sources = ["fanart"]
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart()
    lib.run()
    assert lib.plex.shown()["11"] == AGENT


def test_a_file_the_user_picked_goes_before_every_source(lib):
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart(artist=b"fan artist")
    lib.options.artist_sources = ["local"]
    lib.run()
    lib.options.artist_sources = ["fanart", "local"]
    with lib.db() as db:
        db.media.execute_query(
            "UPDATE media_cache SET user_confirmed=1 WHERE matched=1"
        )
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"my file")


def test_a_file_goes_back_over_an_online_picture_when_the_order_changes(lib):
    lib.options.artist_sources = ["local"]
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart(artist=b"fan artist")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"my file")

    lib.options.artist_sources = ["fanart", "local"]
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")

    lib.options.artist_sources = ["local"]
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"my file")

    lib.options.artist_sources = ["fanart", "local"]
    lib.run()  # the file is CHUB's, not a pick of theirs in Plex
    assert lib.plex.shown()["11"] == _key(b"fan artist")


def test_a_file_moved_away_still_goes_before_online_pictures(lib):
    lib.options.apply_method, lib.options.action_type = "kometa", "move"
    lib.options.artist_sources = ["local", "fanart"]
    lib.options.music_online_replaces = "all"
    lib.fanart(artist=b"fan artist")
    lib.file(ARTIST_FILE, b"my file")
    lib.file("Someone Else.jpg", b"another file")
    lib.run()
    assert not (lib.drive / ARTIST_FILE).exists()
    lib.run()
    assert lib.plex.shown()["11"] == AGENT
    [staged] = (lib.root / "assets").rglob("*.jpg")
    assert staged.read_bytes() == b"my file"


@pytest.mark.parametrize("drive", ["missing", "empty", "unreadable"])
def test_a_folder_out_of_reach_hands_no_picture_over(lib, drive):
    lib.options.artist_sources = ["local", "fanart"]
    lib.options.music_online_replaces = "all"
    lib.options.album_sources = ["local"]
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    lib.options.album_sources = ["fanart"]
    if drive == "unreadable":
        lib.drive.chmod(0)
    else:
        lib.drive.rename(lib.root / "offline")
    if drive == "empty":
        lib.drive.mkdir()
    lib.run()
    if drive == "unreadable":
        lib.drive.chmod(0o755)
    assert lib.plex.shown() == {"11": _key(b"my file"), "21": _key(b"fan album")}


def test_a_deleted_file_makes_way_for_an_online_picture(lib):
    lib.options.artist_sources = ["local", "fanart"]
    lib.options.music_online_replaces = "all"
    lib.fanart(artist=b"fan artist")
    lib.file(ARTIST_FILE, b"my file")
    lib.file(ALBUM_FILE, b"my album")
    lib.run()
    (lib.drive / ARTIST_FILE).unlink()
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")


@pytest.mark.parametrize("alone", [False, True])
def test_the_border_pass_leaves_a_file_an_online_picture_replaced(
    lib, monkeypatch, alone
):
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: lib.cfg)
    lib.options.apply_method, lib.options.run_border_replacerr = "kometa", True
    lib.cfg.border_replacerr.border_workers = 1
    lib.cfg.border_replacerr.border_colors = ["#ff0000"]
    lib.options.artist_sources = ["local"]
    lib.file(ARTIST_FILE, _solid_jpeg((0, 0, 255)))
    lib.fanart(artist=b"fan artist")
    lib.run()
    [placed] = (lib.root / "assets").rglob("*.jpg")
    red = placed.read_bytes()

    def recolour(colour):
        lib.cfg.border_replacerr.border_colors = [colour]
        if alone:
            lib.logger = StubLogger()
            BorderReplacerr(logger=lib.logger).run()
        else:
            lib.run()

    lib.options.artist_sources = ["fanart", "local"]
    lib.run()
    recolour("#00ff00")
    assert not placed.exists()
    assert not [m for m in lib.logger.messages["warning"] if "missing file" in m]

    lib.options.artist_sources = ["local"]  # then the file is used again
    lib.run()
    assert placed.read_bytes() not in (red, b"")


@pytest.mark.parametrize(
    "came_from,action,stays",
    [
        ("drive/kept.jpg", "copy", False),
        (None, "copy", False),  # staged by an old version
        (None, "move", True),
        ("drive/gone.jpg", "copy", True),
        ("drive/gone.jpg", "move", False),  # it goes back there
        ("unmounted/gone.jpg", "move", True),
        ("offline/gone.jpg", "move", True),
        ("assets/nirvana.jpg", "copy", True),  # the asset folder is a source too
    ],
)
def test_only_a_file_with_another_copy_leaves_the_asset_folder(
    lib, came_from, action, stays
):
    files = {name: lib.root / name for name in ("drive/kept.jpg", "assets/nirvana.jpg")}
    for name, file in files.items():
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(name.encode())
    kept, staged = files.values()
    (lib.root / "unmounted").mkdir()
    drives = [(str(lib.root / name), False) for name in ("drive", "unmounted")]
    lib.options.apply_method, lib.options.action_type = "kometa", action
    lib.options.destination_dir = str(staged.parent)
    source = came_from and str(lib.root / came_from)
    row = {
        "original_file": source or str(kept),
        "staged_source": source,
        "renamed_file": str(staged),
    }
    logger = StubLogger()
    with lib.db() as db:
        for column, value in row.items():
            db.media.execute_query(f"UPDATE media_cache SET {column}=?", (value,))
        ids = [row["id"] for row in db.media.get_all()]
        withdraw(ids, db, lib.options, logger, drives if action == "move" else None)
        on_record = {row["renamed_file"] for row in db.media.get_all()}

    assert (staged.exists(), on_record) == (stays, {str(staged) if stays else None})
    assert (str(staged) in str(logger.messages["warning"])) == stays
    went_back = came_from == "drive/gone.jpg" and not stays
    assert (lib.root / "drive/gone.jpg").exists() == went_back


def _staged(lib, db, **rows):
    """Make each title's row one that a move staged: (where the file came from, where it is now)."""
    (lib.drive / "other.jpg").write_bytes(b"other")  # an empty one may not be mounted
    for title, (home, placed) in rows.items():
        placed.parent.mkdir(parents=True, exist_ok=True)
        placed.write_bytes(b"my file")
        db.media.execute_query(
            "UPDATE media_cache SET staged_source=?, renamed_file=? WHERE title=?",
            (str(home), str(placed), title),
        )
    lib.options.apply_method, lib.options.action_type = "kometa", "move"
    lib.options.destination_dir = str(lib.root / "assets")
    return [row["id"] for row in db.media.get_all()]


def test_a_drive_that_goes_during_the_clean_up_does_not_cost_the_only_copy(
    lib, monkeypatch
):
    home, away = lib.drive / "mine.jpg", lib.root / "away"
    placed = lib.root / "assets/Nirvana/poster.jpg"
    drives, logger = [(str(lib.drive), False)], StubLogger()

    def unplugged(_self, _path):
        lib.drive.rename(away)
        return False

    with lib.db() as db:
        ids = _staged(lib, db, Nirvana=(home, placed))
        with monkeypatch.context() as gone:
            gone.setattr(EpisodeCards, "holds", unplugged)
            withdraw(ids, db, lib.options, logger, drives)
        assert placed.read_bytes() == b"my file"
        assert f"{home} is taken or out of reach" in str(logger.messages["warning"])

        away.rename(lib.drive)
        withdraw(ids, db, lib.options, logger, drives)
        assert (home.read_bytes(), placed.exists()) == (b"my file", False)
        assert {row["renamed_file"] for row in db.media.get_all()} == {None}


def test_two_placed_copies_of_one_moved_file_leave_together(lib):
    home = lib.drive / "mine.jpg"
    placed = [lib.root / f"assets/{name}/poster.jpg" for name in ("A", "B")]
    with lib.db() as db:
        both = dict(zip(("Nirvana", "Nevermind"), [(home, path) for path in placed]))
        ids = _staged(lib, db, **both)
        withdraw(ids, db, lib.options, StubLogger(), [(str(lib.drive), False)])
        assert {row["renamed_file"] for row in db.media.get_all()} == {None}
    assert home.read_bytes() == b"my file"
    assert not any(path.exists() for path in placed)


@pytest.mark.parametrize("kept_by", ["Nirvana", "Nevermind"])
def test_a_shared_file_goes_back_to_the_row_that_has_no_other_copy(lib, kept_by):
    placed = lib.root / "assets/Nirvana/poster.jpg"
    homes = {title: lib.drive / f"{title}.jpg" for title in ("Nirvana", "Nevermind")}
    homes[kept_by].write_bytes(b"another copy")
    with lib.db() as db:
        shared = {title: (home, placed) for title, home in homes.items()}
        ids = _staged(lib, db, **shared)
        withdraw(ids, db, lib.options, StubLogger(), [(str(lib.drive), False)])
    assert not placed.exists()
    left = {title: home.read_bytes() for title, home in homes.items()}
    expected = dict.fromkeys(homes, b"my file")
    expected[kept_by] = b"another copy"
    assert left == expected


@pytest.mark.parametrize("action", ["copy", "hardlink", "symlink", "move"])
def test_a_file_leaves_the_asset_folder_for_an_online_picture(lib, action):
    lib.options.apply_method, lib.options.action_type = "kometa", action
    lib.options.artist_sources = ["local"]
    lib.fanart(artist=b"fan artist")
    lib.file(ARTIST_FILE, b"my file")
    lib.file("Someone Else.jpg", b"another file")
    lib.add_row("Nirvana", NIRVANA, lidarr="lidarr2")  # at the same path
    lib.cfg.instances.lidarr["lidarr2"] = lib.cfg.instances.lidarr["lidarr1"]
    lib.options.instances = ["lidarr1", "lidarr2"]
    lib.run()
    [placed] = (lib.root / "assets").rglob("*.jpg")

    for _ in range(2):
        lib.options.artist_sources = ["fanart", "local"]
        lib.run()
        assert lib.plex.shown()["11"] == _key(b"fan artist")
        assert not placed.parent.exists()
        assert (lib.drive / ARTIST_FILE).read_bytes() == b"my file"

        lib.options.artist_sources = ["local"]  # then the file is used again
        lib.run()
        assert placed.read_bytes() == b"my file"


@pytest.mark.parametrize(
    "since", [{"apply_method": "plex"}, {"destination_dir": "/another"}]
)
def test_an_asset_folder_no_longer_in_use_is_left_alone(lib, since):
    lib.options.apply_method = "kometa"
    lib.options.artist_sources = ["local"]
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    for option, value in since.items():
        setattr(lib.options, option, value)
    with lib.db() as db:
        ids = [row["id"] for row in db.media.get_all()]
        withdraw(ids, db, lib.options, StubLogger())
        assert {row["renamed_file"] for row in db.media.get_all()} == {None}
    [placed] = (lib.root / "assets").rglob("*.jpg")
    assert placed.read_bytes() == b"my file"


@pytest.mark.parametrize("fault", ["folder", "database"])
def test_a_file_that_cannot_be_taken_out_is_tried_again(lib, monkeypatch, fault):
    lib.options.apply_method = "kometa"
    lib.options.artist_sources = ["local"]
    lib.fanart(artist=b"fan artist")
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    [placed] = (lib.root / "assets").rglob("*.jpg")
    lib.options.artist_sources = ["fanart", "local"]

    def locked(*_args):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as broken:
        if fault == "folder":
            placed.parent.chmod(0o555)
        else:  # whether another row has the file is not known then
            broken.setattr(EpisodeCards, "holds", locked)
        lib.run()
    placed.parent.chmod(0o755)
    assert lib.plex.shown()["11"] == _key(b"fan artist")
    assert placed.exists()
    lib.run()
    assert not placed.exists()


@pytest.mark.parametrize("fails_at", ["artist", "album"])
def test_a_database_that_fails_during_the_clean_up_loses_no_file(lib, fails_at):
    lib.options.apply_method = "kometa"
    lib.options.artist_sources = lib.options.album_sources = ["local"]
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.file(ARTIST_FILE, b"my file")
    lib.file(ALBUM_FILE, b"my album")
    lib.run()
    assert len(list((lib.root / "assets").rglob("*.jpg"))) == 2
    lib.options.artist_sources = lib.options.album_sources = ["fanart", "local"]
    with lib.db() as db:
        db.media.execute_query(
            "CREATE TRIGGER full BEFORE UPDATE OF renamed_file ON media_cache"
            f" WHEN NEW.renamed_file IS NULL AND NEW.asset_type='{fails_at}'"
            " BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )

    line = lib.run()
    assert line == (
        "❌ 2 uploaded, 0 already in Plex, stopped by an error (disk full), see the log"
    )
    assert "fanart.tv picture uploaded to Music" in str(lib.sent[-1]["album"])

    with lib.db() as db:
        db.media.execute_query("DROP TRIGGER full")
    lib.run()
    assert not list((lib.root / "assets").rglob("*.jpg"))
    with lib.db() as db:
        assert {row["renamed_file"] for row in db.media.get_all()} == {None}


def test_a_file_deleted_during_the_run_keeps_its_staged_copy_on_record(lib):
    lib.options.apply_method = "kometa"
    lib.options.artist_sources = ["local"]
    lib.fanart(artist=b"fan artist")
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    [staged] = (lib.root / "assets").rglob("*.jpg")
    lib.options.artist_sources = ["fanart"]
    plain = lib.plex.answer

    def answer(request):
        if request.method == "POST":
            (lib.drive / ARTIST_FILE).unlink()
        return plain(request)

    lib.plex.answer = answer
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")
    with lib.db() as db:
        rows = {row["title"]: row["renamed_file"] for row in db.media.get_all()}
    assert rows["Nirvana"] == str(staged)


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_a_source_that_is_down_keeps_the_file_back_for_one_run(lib, apply_method):
    lib.options.apply_method = apply_method
    lib.file(ARTIST_FILE, b"my file")
    lib.pages[FANART + NIRVANA] = requests.ConnectionError("down")

    line = lib.run()

    assert lib.plex.shown()["11"] == AGENT
    assert not list((lib.root / "assets").rglob("*.jpg"))
    assert "2 waiting for an answer, see the log" in line
    [said] = [m for m in lib.logger.messages["warning"] if "picture of Nirvana w" in m]
    assert said.endswith("waits for the next run: fanart.tv did not answer")

    lib.fanart(artist=b"fan artist")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")


@pytest.mark.parametrize("source", ["coverart", "fanart"])
@pytest.mark.parametrize("dead", ["answers", "pictures"])
def test_albums_a_source_never_answers_for_do_not_keep_it_from_the_rest(
    lib, source, dead
):
    lib.options.artist_sources, lib.options.album_sources = ["local"], [source]
    for n in range(4):
        mbid = f"0000000{n}-4da6-387b-8658-8678046e4cef"
        owner = f"0000000{n}-a62d-471e-81fc-a69a8278c7da"
        released = {"released": "1991-01-01", "parent_musicbrainz_id": owner}
        lib.add_row(f"Album {n}", mbid, "Nirvana", **released)
        lib.plex.add(f"3{n}", f"Album {n}", "Nirvana", year=1991, provider=None)
        art, lookup = lib.url(f"cover{n}"), FANART + owner
        body = {"albums": {mbid: {"albumcover": [{"url": art, "likes": "1"}]}}}
        if source == "coverart":
            art, lookup = f"https://coverartarchive.org/{n}.jpg", COVERART + mbid
            body = {"images": [{"front": True, "thumbnails": {"large": art}}]}
        lib.pages[lookup] = (200, json.dumps(body).encode(), {})
        lib.pages[art] = (200, b"cover", {"Content-Type": "image/jpeg"})
        if n < 3:
            lib.pages[lookup if dead == "answers" else art] = (503, b"", {})

    lib.run()
    assert lib.plex.shown()["33"] is None
    lib.run()
    assert lib.plex.shown()["33"] == _key(b"cover")


def test_an_album_that_got_its_cover_late_is_no_longer_asked_last(lib):
    lib.fanart(album=b"fan album")
    cover = lib.pages[lib.url("album")]
    lib.pages[lib.url("album")] = (503, b"", {})
    lib.run()
    with lib.db() as db:
        assert db.music_images.missed()
    lib.pages[lib.url("album")] = cover
    lib.run()
    assert lib.plex.shown()["21"] == _key(b"fan album")
    with lib.db() as db:
        assert db.music_images.missed() == {}


@pytest.mark.parametrize("source,status", [("fanart", 401), ("audiodb", 404)])
def test_a_key_a_source_refuses_counts_as_none(lib, source, status):
    pages = {
        "fanart": FANART + NIRVANA,
        "audiodb": f"{AUDIODB}/artist-mb.php?i={NIRVANA}",
    }
    lib.options.artist_sources = [source, "local"]
    lib.pages[pages[source]] = (status, b"", {})
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"my file")


def test_after_a_refused_key_the_next_source_is_asked(lib):
    lib.pages[FANART + NIRVANA] = (401, b"", {})
    lib.audiodb(b"adb artist")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"adb artist")


@pytest.mark.parametrize("picked", [False, True])
def test_a_pass_that_breaks_puts_no_file_over_an_online_picture(
    lib, monkeypatch, picked
):
    lib.options.apply_method = "kometa"
    lib.file(ARTIST_FILE, b"my file")
    lib.file(ALBUM_FILE, b"my album")
    lib.fanart(artist=b"fan artist")
    lib.run()
    if picked:
        lib.plex.show(lib.plex.items["11"], "upload://posters/picked")
        lib.run()
    for placed in (lib.root / "assets").rglob("*.jpg"):
        placed.unlink()

    def breaks(*_args):
        raise RuntimeError("boom")

    with monkeypatch.context() as broken:
        broken.setattr(music_uploader.MusicUploader, "_read_copies", breaks)
        line = lib.run()
    assert line == "❌ skipped (boom), see the log"
    assert not list((lib.root / "assets").rglob("*.jpg"))

    lib.run()  # the album has no picture online
    [placed] = (lib.root / "assets").rglob("*.jpg")
    assert placed.read_bytes() == b"my album"


@pytest.mark.parametrize(
    "step",
    [
        "INSERT ON music_art WHEN NEW.plex_id='21'",
        "UPDATE OF file_hash ON media_cache WHEN NEW.asset_type='album'",
    ],
)
def test_a_pass_that_breaks_half_way_says_what_it_did(lib, step):
    lib.fanart(artist=b"fan artist", album=b"fan album")
    with lib.db() as db:
        db.music_art.execute_query(
            f"CREATE TRIGGER full BEFORE {step}"
            " BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )
    line = lib.run()
    assert lib.plex.shown()["21"] == _key(b"fan album")
    assert line == (
        "❌ 2 uploaded, 0 already in Plex, stopped by an error (disk full), see the log"
    )
    assert "fanart.tv picture uploaded to Music" in str(lib.sent[0]["album"])


@pytest.mark.parametrize(
    "read", [(MusicArtRecords, "rows"), (MusicImagesCache, "missed")]
)
def test_a_first_look_at_the_database_that_fails_keeps_the_files_back(
    lib, monkeypatch, read
):
    lib.options.apply_method = "kometa"
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart(artist=b"fan artist")

    def locked(_self):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as broken:
        broken.setattr(*read, locked)
        line = lib.run()
    assert line == "❌ skipped (database is locked), see the log"
    assert not list((lib.root / "assets").rglob("*.jpg"))


@pytest.mark.parametrize("part", ["", "/posters"])
def test_an_artist_plex_cannot_show_waits(lib, part):
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.plex.broken["GET", f"/library/metadata/11{part}"] = 500
    line = lib.run()
    assert line == (
        "❌ 1 uploaded, 0 already in Plex, 1 waiting for an answer, see the log"
    )
    assert lib.plex.shown() == {"11": AGENT, "21": _key(b"fan album")}


def test_a_cancelled_run_leaves_the_rest_to_the_next(lib):
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.plex.asked.clear()
    module = PosterRenamerr(logger=StubLogger())
    module.is_cancelled = lambda: lib.plex.count("POST", "/posters") > 0
    with lib.db() as db:
        music = module.place_music_art(db)
    text, failed = _music_text((music, False))
    assert text == "1 uploaded, 0 already in Plex, cancelled before the end"
    assert not failed
    assert lib.plex.shown() == {"11": _key(b"fan artist"), "21": None}


def test_a_night_without_plex_puts_no_file_over_an_online_picture(lib):
    lib.options.apply_method = "kometa"
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart(artist=b"fan artist")
    lib.run()

    lib.plex.up = False
    line = lib.run()

    assert not list((lib.root / "assets").rglob("*.jpg"))
    assert "2 waiting for an answer, see the log" in line
    assert any(
        m.startswith("Online music art waits for the next run, Plex server 'plex1'")
        for m in lib.logger.messages["warning"]
    )


def test_a_plex_that_stops_half_way_gets_no_file_over_an_online_picture(lib):
    lib.options.apply_method = "kometa"
    lib.file(ALBUM_FILE, b"my album")
    lib.fanart(album=b"fan album")
    lib.run()
    for number in ("31", "32", "33"):  # artists go first
        lib.add_row(f"Artist {number}", f"id-{number}")
        lib.plex.add(number, f"Artist {number}", mbid=f"id-{number}")
        lib.plex.broken["GET", f"/library/metadata/{number}"] = None
    lib.run()
    assert "stopped answering" in str(lib.logger.messages["warning"])
    assert not list((lib.root / "assets").rglob("*.jpg"))


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_a_night_without_plex_keeps_a_new_artists_file_back(lib, apply_method):
    lib.options.apply_method = apply_method
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart(artist=b"fan artist")
    lib.plex.up = False
    line = lib.run()
    assert "2 waiting for an answer, see the log" in line
    assert not list((lib.root / "assets").rglob("*.jpg"))

    lib.plex.up = True
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")
    assert not list((lib.root / "assets").rglob("*.jpg"))


def test_lookups_end_with_their_time_and_go_on_next_run(lib):
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.file(ALBUM_FILE, b"my album")
    slow = lib.plex.answer

    def answer(request):
        if request.method == "POST":
            lib.now += music_art._BUDGET
        return slow(request)

    lib.plex.answer = answer
    line = lib.run()
    assert line == (
        "1 uploaded, 0 already in Plex, 1 left for the next run,"
        " the time for lookups is up"
    )
    assert lib.plex.shown() == {"11": _key(b"fan artist"), "21": None}

    lib.plex.answer = slow
    line = lib.run()
    assert line == "1 uploaded, 1 already in Plex"
    assert lib.plex.shown()["21"] == _key(b"fan album")


def test_a_failed_upload_is_tried_again(lib):
    lib.fanart(artist=b"fan artist")
    lib.file(ARTIST_FILE, b"my file")
    lib.plex.broken["POST", "/library/metadata/11/posters"] = 500

    line = lib.run()
    assert "1 failed, see the log" in line
    assert lib.plex.shown()["11"] == AGENT and lib.states()["11"] == ("poor", None)
    told = "1 online music picture failed, see the warnings above"
    assert told in lib.logger.messages["error"]

    lib.plex.broken.clear()
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")


@pytest.mark.parametrize("file", [False, True])
def test_a_picture_picked_during_the_run_stays(lib, file):
    lib.fanart(artist=b"fan artist")
    if file:
        lib.file(ARTIST_FILE, b"my file")
    send = lib.send

    def picked_meanwhile(request, **kwargs):
        if request.url == lib.url("artist"):
            lib.plex.show(lib.plex.items["11"], "upload://posters/picked")
        return send(request, **kwargs)

    lib.send = picked_meanwhile
    lib.run()
    assert lib.plex.shown()["11"] == "upload://posters/picked"

    lib.send = send
    if not file:  # a file of the user's goes over any picture in Plex
        lib.run()
        assert lib.plex.shown()["11"] == "upload://posters/picked"


def test_a_picture_is_on_record_though_its_label_stays(lib):
    lib.fanart(artist=b"fan artist")
    lib.plex.items["11"].labels = ["Overlay", "mine"]
    lib.plex.broken["PUT", "/library/sections/5/all"] = 500
    lib.run()
    assert lib.states()["11"] == ("placed", "fanart")


def test_no_plex_server_for_posters_is_said(lib):
    lib.options.plex_scope[0].add_posters = False
    lib.options.apply_method = "kometa"
    line = lib.run()
    assert line == "❌ skipped (no Plex server is on for poster uploads), see the log"
    assert lib.online == []


@pytest.fixture
def second(lib):
    """Another Plex with Nirvana, under the same number."""
    server = lib.servers["127.0.0.2"] = MusicPlex()
    server.add("11", "Nirvana", mbid=NIRVANA)
    lib.cfg.instances.plex["plex2"] = InstanceDetail(
        url="http://127.0.0.2:32400", api="x"
    )
    lib.options.plex_scope.append(
        PlexScope(instance="plex2", library_names=["Music"], add_posters=True)
    )
    return server


def test_each_server_has_records_of_its_own(lib, second):
    second.add("11", "Nirvana", mbid=NIRVANA, provider="fanarttv")
    lib.fanart(artist=b"fan artist")
    lib.run()
    lib.run()
    with lib.db() as db:
        rows = db.music_art.rows()
    states = {r["instance_name"]: r["state"] for r in rows if r["plex_id"] == "11"}
    assert states == {"plex1": "placed", "plex2": "kept"}


def test_one_server_down_does_not_stop_the_other(lib, second):
    lib.plex.up = False
    lib.fanart(artist=b"fan artist")
    lib.run()
    assert second.shown() == {"11": _key(b"fan artist")}


@pytest.mark.parametrize("down", ["127.0.0.1", "127.0.0.2"])
def test_a_server_that_is_down_keeps_back_no_file_the_other_has_a_use_for(
    lib, second, down
):
    lib.options.apply_method = "kometa"
    lib.servers[down].up = False
    lib.file(ARTIST_FILE, b"my file")
    lib.fanart()
    lib.run()
    [placed] = (lib.root / "assets").rglob("*.jpg")
    assert placed.read_bytes() == b"my file"


def test_albums_of_one_name_are_told_apart_by_their_year(lib):
    single = "aaaaaaaa-0000-0000-0000-000000000001"
    lib.add_row("Nevermind", single, "Nirvana", "1990-01-01")
    lib.plex.add("22", "Nevermind", "Nirvana", year=1990, provider=None)
    lib.fanart(album=b"fan album")
    lib.run()
    assert lib.plex.shown()["21"] == _key(b"fan album")
    assert lib.plex.shown()["22"] is None


def test_albums_that_share_name_and_year_are_left_alone(lib):
    single = "aaaaaaaa-0000-0000-0000-000000000001"
    lib.add_row("Nevermind", single, "Nirvana", "1991-01-01")
    lib.fanart(album=b"fan album")
    line = lib.run()
    assert lib.plex.shown()["21"] is None
    assert "1 skipped, another has the same name" in line


def test_artists_of_one_name_are_told_apart_by_their_id(lib):
    other = "aaaaaaaa-0000-0000-0000-000000000002"
    lib.add_row("Nirvana", other)
    lib.serves(FANART + other, {"artistthumb": [{"url": lib.url("uk")}]}, uk=b"uk")
    lib.fanart(artist=b"fan artist")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"fan artist")


def test_an_item_that_took_a_removed_ones_number_has_no_record(lib):
    lib.fanart(artist=b"fan artist")
    lib.run()
    with lib.db() as db:
        db.media.execute_query("DELETE FROM media_cache WHERE asset_type='artist'")
    other = "aaaaaaaa-0000-0000-0000-000000000002"
    lib.add_row("Hole", other)
    lib.plex.add("11", "Hole", mbid=other, provider="fanarttv")
    lib.serves(FANART + other, {"artistthumb": [{"url": lib.url("hole")}]}, hole=b"h")
    lib.run()
    assert lib.plex.shown()["11"] == AGENT
    assert lib.states()["11"] == ("kept", None)


@pytest.mark.parametrize("own", [{"has_content": 0}, {"ignored": 1}])
def test_music_that_is_ignored_or_without_files_is_not_looked_up(lib, own):
    [(column, value)] = own.items()
    with lib.db() as db:
        db.media.execute_query(f"UPDATE media_cache SET {column}=?", (value,))
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.run()
    assert lib.online == []


def test_a_library_left_out_of_chub_is_left_alone(lib):
    lib.cfg.instances.plex["plex1"].enabled_libraries = ["Films"]
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.run()
    assert lib.plex.count("POST", "/posters") == 0


def test_without_an_online_source_nothing_is_asked(lib):
    lib.options.artist_sources = lib.options.album_sources = ["local"]
    lib.fanart(artist=b"fan artist", album=b"fan album")
    line = lib.run()
    assert line is None
    assert lib.online == [] and lib.plex.count("POST", "/posters") == 0


def test_without_lidarr_in_the_run_there_is_no_music_to_place(lib):
    lib.options.instances = []
    line = lib.run()
    assert line is None


def test_a_source_without_its_key_is_named_and_passed_over(lib):
    lib.cfg.fanart.client_key = ""
    lib.audiodb(b"adb artist")
    lib.run()
    assert lib.plex.shown()["11"] == _key(b"adb artist")
    told = [m for m in lib.logger.messages["warning"] if "no key" in str(m)]
    assert told == ["fanart.tv is not asked for music art: it has no key in Settings"]


def test_without_any_key_plex_is_not_asked(lib):
    lib.options.apply_method = "kometa"
    lib.options.artist_sources = lib.options.album_sources = ["fanart", "local"]
    lib.cfg.fanart.client_key = ""
    lib.file(ARTIST_FILE, b"my file")
    lib.run()
    assert lib.plex.asked == []
    [placed] = (lib.root / "assets").rglob("*.jpg")
    assert placed.read_bytes() == b"my file"


def test_a_dry_run_uploads_and_records_nothing(lib):
    lib.options.dry_run = True
    lib.file(ARTIST_FILE, b"my file")
    lib.file("Someone Else.jpg", b"another file")
    lib.fanart(artist=b"fan artist", album=b"fan album")
    line = lib.run()
    assert line == "[DRY RUN] 2 uploaded, 0 already in Plex"
    assert lib.plex.shown() == {"11": AGENT, "21": None}
    assert lib.states() == {}

    (lib.drive / ARTIST_FILE).unlink()  # then Plex is asked what the artist shows
    lib.run()
    assert lib.plex.count("GET", "/posters") == 1 and lib.states() == {}


@pytest.mark.parametrize("lock", [True, False])
def test_an_artists_picture_is_locked_when_asked_and_kometa_overlays_again(lib, lock):
    lib.options.music_lock_artist_art = lock
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.plex.items["11"].labels = ["Overlay", "mine"]
    lib.run()
    assert lib.plex.items["11"].locked == ({"thumb", "art"} if lock else {"thumb"})
    assert lib.plex.items["21"].locked == {"thumb"}
    assert lib.plex.items["11"].labels == ["mine"]


@pytest.mark.parametrize("apply_method", ["plex", "kometa"])
def test_the_notification_names_what_was_uploaded(lib, apply_method):
    lib.options.apply_method = apply_method
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.run()
    [sent] = lib.sent
    assert discord_text("poster_renamerr", sent) == {
        "Artists: 1 got a new picture in Plex": "1 from fanart.tv\n• Nirvana",
        "Albums: 1 got a new picture in Plex": "1 from fanart.tv\n• Nirvana - Nevermind",
    }


def test_a_run_that_asks_for_artists_only_keeps_what_albums_show(lib):
    lib.fanart()
    lib.run()
    assert lib.states()["21"] == ("none", None)
    with lib.db() as db:  # an artist Plex no longer has, and an album it was not asked for
        gone = {**db.music_art.of("plex1", "21"), "plex_id": "13", "musicbrainz_id": "x"}
        db.music_art.record([gone])
    lib.options.album_sources = ["local"]
    lib.run()
    assert lib.states()["21"] == ("none", None)
    assert "13" not in lib.states()


def test_the_log_calls_unmatched_music_what_it_is(lib):
    lib.run()
    told = [m for m in lib.logger.messages["debug"] if "No match" in str(m)]
    assert sorted(told) == [
        "✗ No match: [album] Nevermind (None)",
        "✗ No match: [artist] Nirvana (None)",
    ]


def test_a_renamed_plex_keeps_its_records(lib):
    lib.fanart(artist=b"fan artist")
    lib.run()
    with lib.db() as db:
        rename_instance(db, "plex1", "home", "plex")
    lib.cfg.instances.plex["home"] = lib.cfg.instances.plex.pop("plex1")
    lib.options.plex_scope[0].instance = "home"
    lib.plex.show(lib.plex.items["11"], "upload://posters/picked")
    lib.run()
    assert lib.states()["11"][0] == "chosen"


def test_a_removed_plex_leaves_no_records(lib):
    lib.fanart(artist=b"fan artist")
    lib.run()
    with lib.db() as db:
        db.drop_instance("plex1", "plex")
    assert lib.states() == {}


def test_artists_come_before_albums_when_time_runs_out(lib):
    with lib.db() as db:  # the album's row comes first
        db.media.execute_query("UPDATE media_cache SET id=99 WHERE asset_type='artist'")
    lib.fanart(artist=b"fan artist", album=b"fan album")
    lib.run()
    uploads = [path for method, path in lib.plex.asked if method == "POST"]
    assert uploads == ["/library/metadata/11/posters", "/library/metadata/21/posters"]


@pytest.mark.parametrize(
    "given,kept",
    [
        (["fanart", "nope", "fanart", "local"], ["fanart", "local"]),
        (["coverart"], ["local"]),
        ([], ["local"]),
    ],
)
def test_a_list_of_sources_holds_each_known_one_once(given, kept):
    config = PosterRenamerrConfig(artist_sources=given)
    assert config.artist_sources == kept
    assert PosterRenamerrConfig().album_sources == ["local"]
