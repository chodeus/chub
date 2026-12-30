"""Online music pictures, with the three services answering over HTTP at requests' transport."""

import json

import pytest
import requests

from backend.util import fanart, music_art
from backend.util.config import MUSIC_SOURCES, ChubConfig
from backend.util.database import ChubDB
from backend.util.log_redaction import redact
from backend.util.music_art import MusicArt
from tests.conftest import StubLogger

NIRVANA = "5b11f4ce-a62d-471e-81fc-a69a8278c7da"
NEVERMIND = "1b022e01-4da6-387b-8658-8678046e4cef"
IN_UTERO = "2a0981fb-9593-3019-864b-ce934d97a16e"
ARTIST = {"asset_type": "artist", "musicbrainz_id": NIRVANA}
ALBUM = {
    "asset_type": "album",
    "musicbrainz_id": NEVERMIND,
    "parent_musicbrainz_id": NIRVANA,
}
SECOND = {**ALBUM, "musicbrainz_id": IN_UTERO}

FANART = f"https://webservice.fanart.tv/v3/music/{NIRVANA}"
AUDIODB = "https://www.theaudiodb.com/api/v1/json/k3y"
COVERART = f"https://coverartarchive.org/release-group/{NEVERMIND}"
FRONT = "http://coverartarchive.org/release/c771f7fc/30501372565"


class Web(requests.adapters.BaseAdapter):
    """Each URL's (status, body, headers), or an exception; a URL not in ``pages`` is a 404."""

    def __init__(self):
        super().__init__()
        self.pages, self.asked, self.now = {}, [], 0.0

    def send(self, request, **_kwargs):
        url = request.url.replace("?client_key=fan", "")
        self.asked.append((url, self.now))
        page = self.pages.get(url, (404, b"", {}))
        if isinstance(page, Exception):
            raise page
        resp = requests.Response()
        resp.status_code, body, headers = page
        resp._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        resp.headers.update(headers)
        resp.request, resp.url, resp.raw = request, request.url, None
        return resp

    def close(self):
        pass

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def web(monkeypatch):
    web = Web()
    monkeypatch.setattr(requests.Session, "get_adapter", lambda _self, url: web)
    monkeypatch.setattr(music_art.time, "sleep", web.sleep)
    monkeypatch.setattr(music_art.time, "monotonic", lambda: web.now)
    monkeypatch.setattr(fanart.time, "sleep", web.sleep)
    return web


@pytest.fixture
def db(tmp_path):
    with ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


@pytest.fixture
def new(db):
    """A run's MusicArt, with both keys set."""

    def build(logger=None, **keys):
        keys = {"fanart": "fan", "audiodb": "k3y", **keys}
        config = ChubConfig(**{name: {"client_key": key} for name, key in keys.items()})
        return MusicArt(config, db, logger or StubLogger())

    return build


def _page(body, status=200, **headers):
    return status, body, headers


def _fanart():
    def cover(name, likes):
        return {"url": f"https://assets.fanart.tv/{name}.jpg", "likes": likes}

    albums = {
        NEVERMIND.upper(): {
            "albumcover": [cover("nm", "1")],
            "cdart": [cover("cd", "9")],
        }
    }
    thumbs = [cover("few", "2"), cover("most", "11"), cover("none", "0")]
    return _page({"name": "Nirvana", "artistthumb": thumbs, "albums": albums})


def test_fanart_gives_an_artist_and_their_albums_in_one_request(web, new):
    web.pages[FANART] = _fanart()
    art = new()
    found = [art.pictures("fanart", row) for row in (ARTIST, ALBUM, SECOND)]
    names = [[url.rsplit("/", 1)[1] for url in urls] for urls in found]
    assert names == [["most.jpg", "few.jpg", "none.jpg"], ["nm.jpg"], []]
    assert [url for url, _ in web.asked] == [FANART]


def test_an_artist_without_albums_on_fanart(web, new):
    web.pages[FANART] = _page({"name": "Nirvana", "albums": []})
    found = [new().pictures("fanart", row) for row in (ARTIST, ALBUM)]
    assert found == [[], []]


@pytest.mark.parametrize(
    "row,page,body,urls",
    [
        (
            ARTIST,
            f"artist-mb.php?i={NIRVANA}",
            {"artists": [{"strArtistThumb": "t.jpg"}]},
            ["t.jpg"],
        ),
        (
            ARTIST,
            f"artist-mb.php?i={NIRVANA}",
            {"artists": [{"strArtistThumb": None}]},
            [],
        ),
        (ARTIST, f"artist-mb.php?i={NIRVANA}", {"artists": None}, []),
        (
            ALBUM,
            f"album-mb.php?i={NEVERMIND}",
            {"album": [{"strAlbumThumb": "a.jpg"}]},
            ["a.jpg"],
        ),
        (ALBUM, f"album-mb.php?i={NEVERMIND}", {"album": None}, []),
    ],
)
def test_theaudiodb(web, new, row, page, body, urls):
    web.pages[f"{AUDIODB}/{page}"] = _page(body)
    found = new().pictures("audiodb", row)
    assert found == urls


def test_the_cover_art_archive_gives_the_front_at_1200_pixels(web, new):
    images = [
        {"front": False, "thumbnails": {"1200": f"{FRONT}1-1200.jpg"}},
        {
            "front": True,
            "thumbnails": {"1200": f"{FRONT}-1200.jpg", "large": f"{FRONT}-500.jpg"},
        },
        {"front": True, "thumbnails": {"large": f"{FRONT}2-500.jpg"}},
    ]
    web.pages[COVERART] = _page({"images": images})
    secure = FRONT.replace("http:", "https:")
    found = new().pictures("coverart", ALBUM)
    assert found == [f"{secure}-1200.jpg", f"{secure}2-500.jpg"]


def test_an_album_the_cover_art_archive_lacks_is_an_answer(web, new):
    logger = StubLogger()
    art = new(logger)
    rows = [{**ALBUM, "musicbrainz_id": f"none-{i}"} for i in range(4)]
    found = [art.pictures("coverart", row) for row in rows]
    assert found == [[]] * 4
    assert logger.messages["warning"] == []


@pytest.mark.parametrize("source", ["fanart", "audiodb", "coverart"])
def test_an_answer_is_kept_for_later_runs(web, new, db, source):
    web.pages[FANART] = _page({"name": "Nirvana"})
    web.pages[f"{AUDIODB}/album-mb.php?i={NEVERMIND}"] = _page({"album": None})
    days = {"fanart": 2}.get(source, 14)
    found, asked = [], []
    for age in (0, days - 1, days):
        db.music_images.execute_query(
            "UPDATE music_images_cache SET cached_at = datetime('now', ?)",
            (f"-{age} days",),
        )
        found.append(new().pictures(source, ALBUM))
        asked.append(len(web.asked))
    found.append(new().pictures(source, ALBUM))
    assert found == [[]] * 4
    assert (asked, len(web.asked)) == ([1, 1, 2], 2)


@pytest.mark.parametrize("source", ["fanart", "audiodb", "coverart"])
@pytest.mark.parametrize(
    "fault",
    [requests.ConnectionError(), _page(b"", 503), _page(b"", 429), _page(b"<html>")],
)
def test_a_source_that_does_not_answer_is_left_alone_and_nothing_is_kept(
    web, new, db, source, fault
):
    pages = {
        "fanart": FANART,
        "audiodb": f"{AUDIODB}/album-mb.php?i={NEVERMIND}",
        "coverart": COVERART,
    }
    web.pages[pages[source]] = fault
    logger = StubLogger()
    art = new(logger)
    found = [art.pictures(source, ALBUM) for _ in range(3)]
    asked = len(web.asked)
    assert asked == (3 if fault == _page(b"<html>") else 9)
    found += [art.pictures(source, ALBUM) for _ in range(3)]
    assert (found, len(web.asked)) == ([None] * 6, asked)
    [told] = [m for m in logger.messages["warning"] if "goes on without it" in m]
    assert told.startswith(music_art.SOURCE_NAMES[source])
    kept = db.music_images.execute_query(
        "SELECT * FROM music_images_cache", fetch_all=True
    )
    assert kept == []


@pytest.mark.parametrize(
    "source,url,body",
    [
        ("fanart", FANART, {"albums": {NEVERMIND: ["a cover"]}}),
        ("audiodb", f"{AUDIODB}/album-mb.php?i={NEVERMIND}", {"album": ["Nevermind"]}),
        ("coverart", COVERART, {"images": [{"front": True}]}),
    ],
)
def test_an_answer_of_another_shape_is_no_answer(web, new, source, url, body):
    web.pages[url] = _page(body)
    found = new().pictures(source, ALBUM)
    assert found is None


def test_an_answer_in_between_keeps_a_source_in_the_run(web, new):
    logger = StubLogger()
    art = new(logger)
    for i in range(6):
        fault = requests.ConnectionError() if i % 3 else _page(b"", 404)
        web.pages[COVERART] = fault
        art.pictures(
            "coverart", {**ALBUM, "musicbrainz_id": NEVERMIND if i % 3 else f"none-{i}"}
        )
    assert logger.messages["warning"] == []


def test_a_second_try_is_enough(web, new, monkeypatch):
    web.pages[COVERART] = requests.ConnectionError()
    monkeypatch.setattr(
        music_art.time,
        "sleep",
        lambda _s: web.pages.update({COVERART: _page({"images": []})}),
    )
    found = new().pictures("coverart", ALBUM)
    assert found == []


def test_a_wrong_audiodb_key_is_said_at_once_not_taken_for_no_picture(web, new):
    logger = StubLogger()
    art = new(logger)
    found = [art.pictures("audiodb", row) for row in (ARTIST, ALBUM)]
    assert found == [None, None]
    assert len(web.asked) == 1 and not art.has_key("audiodb")
    assert logger.messages["warning"] == [
        "TheAudioDB does not accept the key in Settings, this run goes on without it"
    ]


def test_a_source_without_its_key_is_not_asked(web, new):
    art = new(fanart="", audiodb=" ")
    assert [art.has_key(s) for s in ("fanart", "audiodb", "coverart")] == [
        False,
        False,
        True,
    ]
    found = [art.pictures(s, ARTIST) for s in MUSIC_SOURCES["artist"]]
    assert found == [None, None]
    assert web.asked == []


def test_a_row_without_an_id_has_no_pictures(web, new):
    art = new()
    rows = [{**ARTIST, "musicbrainz_id": None}, {**ALBUM, "parent_musicbrainz_id": ""}]
    found = [art.pictures("fanart", row) for row in rows]
    found.append(art.pictures("coverart", ARTIST))
    assert found == [[], [], []]
    assert web.asked == []


def test_a_free_audiodb_key_is_asked_30_times_a_minute_at_most(web, new):
    art = new()
    for i in range(4):
        web.pages[f"{AUDIODB}/artist-mb.php?i=a{i}"] = _page({"artists": None})
        art.pictures("audiodb", {**ARTIST, "musicbrainz_id": f"a{i}"})
    times = [at for _, at in web.asked]
    gaps = [later - at for at, later in zip(times, times[1:])]
    assert len(gaps) == 3 and all(60 / 30 < gap < 60 / 28 for gap in gaps)


def test_too_many_requests_cost_a_minute_not_the_picture(web, new, monkeypatch):
    page = f"{AUDIODB}/artist-mb.php?i={NIRVANA}"
    web.pages[page] = _page(b"", 429)

    def sleep(seconds):
        web.now += seconds
        if web.now >= 60:
            web.pages[page] = _page({"artists": [{"strArtistThumb": "a picture"}]})

    monkeypatch.setattr(music_art.time, "sleep", sleep)
    found = new().pictures("audiodb", ARTIST)
    assert (found, len(web.asked)) == (["a picture"], 2)


def test_a_picture_is_downloaded_through_its_hosts_redirects(web, new):
    first, second = (
        "https://coverartarchive.org/x-1200.jpg",
        "https://ia801.us.archive.org/x.jpg",
    )
    web.pages[first] = _page(b"", 307, Location=second)
    web.pages[second] = _page(b"picture", **{"Content-Type": "image/jpeg"})
    picture = new().download("coverart", first)
    assert picture == b"picture"


@pytest.mark.parametrize(
    "page",
    [
        _page(b"", 307, Location="http://192.168.1.1/x.jpg"),
        _page(b"", 307, Location="http://archive.org/x.jpg"),
        _page(b"", 307, Location="https://archive.org.example.com/x.jpg"),
        _page(b"", 307, Location="https://my-archive.org/x.jpg"),
        _page(b"", 307, Location="https://coverartarchive.org/x-1200.jpg"),
        _page(b"<html>", **{"Content-Type": "text/html"}),
        _page(b"", **{"Content-Type": "image/jpeg"}),
        _page(b"gone", 403, **{"Content-Type": "image/jpeg"}),
    ],
)
def test_no_picture_comes_from_elsewhere_or_from_an_error_page(web, new, page):
    url = "https://coverartarchive.org/x-1200.jpg"
    web.pages[url] = page
    picture = new().download("coverart", url)
    assert picture == b""
    assert {asked for asked, _ in web.asked} == {url}


def test_a_picture_whose_host_is_down_is_not_said_to_be_missing(web, new):
    url = "https://coverartarchive.org/x-1200.jpg"
    web.pages[url] = requests.ConnectionError()
    picture = new().download("coverart", url)
    assert picture is None


def test_a_source_whose_pictures_do_not_come_is_left_alone(web, new):
    first, second = "https://coverartarchive.org/a.jpg", "https://archive.org/a.jpg"
    web.pages[COVERART] = _page({"images": []})
    web.pages[first] = _page(b"", 307, Location=second)
    web.pages[second] = requests.ConnectionError()
    art, found = new(logger := StubLogger()), []
    for _ in range(3):
        art.pictures("coverart", ALBUM)  # it answers, only its pictures do not come
        found.append(art.download("coverart", first))
    asked = len(web.asked)

    found += [art.download("coverart", first), art.pictures("coverart", SECOND)]
    assert found == [None] * 5
    assert len(web.asked) == asked
    [told] = logger.messages["warning"]
    assert told.startswith("Cover Art Archive does not answer")


def test_a_picture_in_between_keeps_a_source_in_the_run(web, new):
    down, up = "https://assets.fanart.tv/down.jpg", "https://assets.fanart.tv/up.jpg"
    web.pages[down] = requests.ConnectionError("down")
    web.pages[up] = _page(b"jpg", **{"Content-Type": "image/jpeg"})
    art = new()

    for url in (down, down, up, down, down):
        art.download("fanart", url)

    picture = art.download("fanart", up)
    assert picture == b"jpg"


def test_theaudiodbs_key_stays_out_of_the_log():
    line = redact(
        f"HTTPSConnectionPool: GET {AUDIODB}/artist-mb.php?i={NIRVANA} failed"
    )
    assert "k3y" not in line and NIRVANA in line
