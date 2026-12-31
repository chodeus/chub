"""Online pictures of Lidarr's artists and albums, looked up by MusicBrainz id."""

import time
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Set
from urllib.parse import quote, urljoin, urlparse

import requests

from backend.util.config import MUSIC_SOURCES, ChubConfig
from backend.util.database import ChubDB
from backend.util.fanart import FanartClient

SOURCE_NAMES = {
    "fanart": "fanart.tv",
    "audiodb": "TheAudioDB",
    "coverart": "Cover Art Archive",
}

_AUDIODB_BACKGROUNDS = ("strArtistFanart", *(f"strArtistFanart{n}" for n in (2, 3, 4)))
# The hosts the sources keep their pictures on, subdomains included.
_IMAGE_HOSTS = ("fanart.tv", "theaudiodb.com", "coverartarchive.org", "archive.org")
_GAP = {"audiodb": 2.1}  # seconds between requests: a free key has 30 a minute
_KEEP_DAYS = 14
_WAITS = (2, 5)  # seconds before the second and third try
_LIMITED = 60  # seconds instead, after "too many requests"
_SILENT = 3  # requests in a row without an answer, then the source is left alone
_BUDGET = 30 * 60  # seconds a run may ask for; CHUB's other jobs wait behind it

Pictures = Dict[
    str, List[str]
]  # URLs, best first, by the MusicBrainz id they belong to


def key_is_set(config: ChubConfig, source: str) -> bool:
    """Whether the settings hold the key ``source`` needs; the Cover Art Archive needs none."""
    keys = {
        "fanart": config.fanart.client_key,
        "audiodb": config.audiodb.client_key.strip(),
    }
    return bool(keys.get(source, True))


class MusicArt:
    """fanart.tv, TheAudioDB and the Cover Art Archive behind one question; one object per run, or per click with ``patient`` off."""

    def __init__(
        self, config: ChubConfig, db: ChubDB, logger: Any, patient: bool = True
    ) -> None:
        self.db = db
        self.logger = logger
        self._config = config
        self._waits = _WAITS if patient else ()
        self._fanart = FanartClient(config.fanart, db, logger)
        self._fanart.MAX_RETRIES = len(self._waits) + 1
        self._audiodb_key = config.audiodb.client_key.strip()
        self._days = {"fanart": config.fanart.cache_expiration}
        self._answers: Dict[str, Dict[str, Pictures]] = {}  # by source, then id asked
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "CHUB/1.0"
        self._asked: Dict[str, float] = {}
        self._unanswered: Counter = Counter()
        self.off: Set[str] = set()  # sources given up in this run
        self._refused: Set[str] = set()  # of those, the ones that do not take their key
        self._until = time.monotonic() + _BUDGET
        self._readers = {
            "fanart": self._read_fanart,
            "audiodb": self._read_audiodb,
            "coverart": self._read_coverart,
        }

    @property
    def time_is_up(self) -> bool:
        """Whether this run may ask for nothing more; what it has kept can still be read."""
        return time.monotonic() >= self._until

    def may_ask(self, source: str) -> bool:
        """Whether ``source`` can still be asked for something new in this run."""
        return source not in self.off and self.has_key(source) and not self.time_is_up

    def has_key(self, source: str) -> bool:
        """Whether ``source`` has a key it takes, or needs none."""
        if source == "fanart":
            return self._fanart.enabled
        return source not in self._refused and key_is_set(self._config, source)

    @staticmethod
    def asked_id(source: str, row: Dict[str, Any]) -> str:
        """The MusicBrainz id ``source`` is asked for an artist or album row."""
        # fanart.tv's answer for an artist holds the covers of all their albums.
        of_artist = source == "fanart" and row["asset_type"] == "album"
        column = "parent_musicbrainz_id" if of_artist else "musicbrainz_id"
        return str(row.get(column) or "").lower()

    def pictures(
        self, source: str, row: Dict[str, Any], background: bool = False
    ) -> Optional[List[str]]:
        """``source``'s pictures of an artist or album row, or an artist's backgrounds, best first; None when it could not be asked."""
        wanted = str(row.get("musicbrainz_id") or "").lower()
        asked = self.asked_id(source, row)
        if not (wanted and asked) or source not in MUSIC_SOURCES[row["asset_type"]]:
            return []
        if background:
            wanted = _background_of(wanted)
        found = self._kept(source).get(asked)
        # An answer an older version kept names no backgrounds.
        if found is None or (background and wanted not in found):
            found = self._ask(source, asked, row["asset_type"])
        return None if found is None else found.get(wanted, [])

    def _kept(self, source: str) -> Dict[str, Pictures]:
        """``source``'s answers this run can use without a request, read once."""
        if source not in self._answers:
            days = self._days.get(source, _KEEP_DAYS)
            self._answers[source] = self.db.music_images.kept(source, days)
        return self._answers[source]

    def _ask(self, source: str, mbid: str, kind: str) -> Optional[Pictures]:
        if not self.may_ask(source):
            return None
        try:
            found = self._readers[source](mbid, kind)
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            self.logger.debug(
                f"{SOURCE_NAMES[source]}: an answer CHUB can't read: {e!r}"
            )
            found = None
        if found is not None:
            self._unanswered[source, "answers"] = 0
            self._kept(source)[mbid] = found
            self.db.music_images.put(source, mbid, found)
            return found
        self._missed(source, "answers")
        return None

    def _missed(self, source: str, what: str) -> None:
        """Count a request in a row for ``what`` that got no answer; enough of them end the source's run."""
        self._unanswered[source, what] += 1
        if self._unanswered[source, what] == _SILENT and source not in self.off:
            self._leave(source, "does not answer")

    def _leave(self, source: str, why: str) -> None:
        self.off.add(source)
        self.logger.warning(
            f"{SOURCE_NAMES[source]} {why}, this run goes on without it"
        )

    def _read_fanart(self, mbid: str, _kind: str) -> Optional[Pictures]:
        raw = self._fanart.music(mbid)
        if raw is None:
            return None
        found = {
            mbid: _most_liked(raw.get("artistthumb")),
            _background_of(mbid): _most_liked(raw.get("artistbackground")),
        }
        for album, art in (raw.get("albums") or {}).items():
            found[album.lower()] = _most_liked(art.get("albumcover"))
        return found

    def _read_audiodb(self, mbid: str, kind: str) -> Optional[Pictures]:
        page, listed, picture = {
            "artist": ("artist-mb.php", "artists", "strArtistThumb"),
            "album": ("album-mb.php", "album", "strAlbumThumb"),
        }[kind]
        key = quote(self._audiodb_key, safe="")
        resp = self._get(
            "audiodb",
            f"https://www.theaudiodb.com/api/v1/json/{key}/{page}?i={quote(mbid, safe='')}",
        )
        if resp is None:
            return None
        if resp.status_code in (401, 403, 404):  # an unknown artist is a 200
            self._refused.add("audiodb")
            self._leave("audiodb", "does not accept the key in Settings")
            return None
        body = _json(resp)
        if listed not in body:
            return None
        rows = body[listed] or []
        found = {mbid: [row[picture] for row in rows if row.get(picture)]}
        if kind == "artist":
            urls = [row.get(field) for row in rows for field in _AUDIODB_BACKGROUNDS]
            found[_background_of(mbid)] = [url for url in urls if url]
        return found

    def _read_coverart(self, mbid: str, _kind: str) -> Optional[Pictures]:
        resp = self._get(
            "coverart",
            f"https://coverartarchive.org/release-group/{quote(mbid, safe='')}",
        )
        if resp is None:
            return None
        if resp.status_code == 404:
            return {mbid: []}
        body = _json(resp)
        if "images" not in body:
            return None
        # The originals can be tens of megabytes; "large" is 500 pixels.
        sizes = [image["thumbnails"] for image in body["images"] if image.get("front")]
        urls = [size.get("1200") or size.get("large") for size in sizes]
        return {mbid: [url.replace("http://", "https://", 1) for url in urls if url]}

    def _get(self, source: str, url: str, **kwargs: Any) -> Optional[requests.Response]:
        """The answer to a GET, tried again after each wait; None when there was none to use."""
        for wait in (*self._waits, None):
            limited = False
            self._pace(source)
            try:
                resp = self._session.get(url, timeout=15, **kwargs)
            except requests.RequestException as e:
                self.logger.debug(f"{SOURCE_NAMES[source]}: {type(e).__name__}")
            else:
                if resp.status_code != 429 and resp.status_code < 500:
                    return resp
                self.logger.debug(f"{SOURCE_NAMES[source]} answered {resp.status_code}")
                limited = resp.status_code == 429
            if wait:
                time.sleep(_LIMITED if limited else wait)
        return None

    def _pace(self, source: str) -> None:
        since = time.monotonic() - self._asked.get(source, float("-inf"))
        if since < _GAP.get(source, 0):
            time.sleep(_GAP[source] - since)
        self._asked[source] = time.monotonic()

    def download(self, source: str, url: str, keyless: bool = False) -> Optional[bytes]:
        """The picture at ``url``, held in memory only; b"" when its host has none, None when it could not be asked; ``keyless`` asks without a key too."""
        if self.time_is_up or not (keyless or self.may_ask(source)):
            return None
        for _hop in range(5):
            if not _is_image_host(url):
                self.logger.warning(
                    f"No picture taken from {urlparse(url).hostname}: not a host of {SOURCE_NAMES[source]}"
                )
                return b""
            resp = self._get(source, url, allow_redirects=False)
            if resp is None:
                # Apart from its answers: they can come while the pictures' host is down.
                self._missed(source, "pictures")
                return None
            if not resp.is_redirect:
                break
            url = urljoin(url, resp.headers["Location"])
        self._unanswered[source, "pictures"] = 0
        is_image = resp.headers.get("Content-Type", "").startswith("image/")
        return resp.content if resp.status_code == 200 and is_image else b""


def _background_of(mbid: str) -> str:
    """The key an artist's backgrounds have in an answer; their pictures have the id itself."""
    return f"{mbid}/background"


def _most_liked(images: Optional[Iterable[Dict[str, Any]]]) -> List[str]:
    """The URLs of fanart.tv's images, most likes first."""
    ranked = sorted(images or (), key=lambda image: -int(image.get("likes") or 0))
    return [image["url"] for image in ranked if image.get("url")]


def _json(resp: requests.Response) -> Dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _is_image_host(url: str) -> bool:
    parsed = urlparse(url)
    host = f".{(parsed.hostname or '').lower()}"
    return parsed.scheme == "https" and host.endswith(
        tuple(f".{h}" for h in _IMAGE_HOSTS)
    )
