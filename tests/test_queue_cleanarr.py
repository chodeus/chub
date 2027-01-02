"""Queue Cleanarr moves a stuck torrent only when the library has as good a file for all of it."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

from backend.modules import queue_cleanarr as module_file
from backend.modules.queue_cleanarr import QueueCleanarr, QueueUnread
from backend.util.config import ChubConfig, InstanceDetail, InstancesConfig, QueueCleanarrConfig
from backend.util.notification_embeds import RED
from backend.util.run_report import told
from tests.conftest import StubLogger, discord_text, message_parts
from tests.test_poster_cleanarr_run_fails import _run_job_once

MOVE_FLAGS = {
    "removeFromClient": "false",
    "changeCategory": "true",
    "blocklist": "false",
    "skipRedownload": "true",
}
UNKNOWN, SD, WEB_1080P, WEBRIP_1080P, REMUX_1080P = 0, 1, 3, 15, 30
FLAC, MP3 = 6, 4
FORMAT, OTHER_FORMAT = 21, 22
APPS = {
    "radarr": ("http://r:7878", "Radarr", "v3"),
    "sonarr": ("http://s:8989", "Sonarr", "v3"),
    "lidarr": ("http://l:8686", "Lidarr", "v1"),
}


def _quality(quality_id, version=1, real=0):
    return {
        "quality": {"id": quality_id, "name": f"Q{quality_id}"},
        "revision": {"version": version, "real": real, "isRepack": version > 1},
    }


def _single(quality_id):
    return {"quality": {"id": quality_id, "name": f"Q{quality_id}"}, "items": [], "allowed": True}


# Worst first, as the *arrs send it; the two WEB qualities share a group
PROFILE = {
    "id": 7,
    "name": "HD",
    "items": [
        _single(UNKNOWN),
        _single(SD),
        _single(MP3),
        {"name": "WEB 1080p", "id": 1000, "allowed": True, "items": [_single(WEBRIP_1080P), _single(WEB_1080P)]},
        _single(REMUX_1080P),
        _single(FLAC),
    ],
    "formatItems": [{"format": FORMAT, "score": 100}, {"format": OTHER_FORMAT, "score": 7}],
}


def _scoring(score, **changes):
    """The profile when it gives a download's one format ``score``."""
    items = [{"format": FORMAT, "score": score}, {"format": OTHER_FORMAT, "score": 7}]
    return {**PROFILE, "formatItems": items, **changes}


def _response(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


class ArrServer:
    """The three *arrs' HTTP side: GET answers by path, and every write is recorded."""

    def __init__(self):
        self.answers = {}
        self.writes = []
        self.delete_status = 200
        for url, name, version in APPS.values():
            self.answers[f"{url}/api/{version}/system/status"] = {"appName": name, "instanceName": name, "version": "5"}
            self.answers[f"{url}/api/{version}/qualityprofile/7"] = PROFILE
            self.answers[f"{url}/api/{version}/queue"] = {"records": []}

    def base(self, kind):
        url, _name, version = APPS[kind]
        return f"{url}/api/{version}"

    def answer(self, kind, path, body):
        self.answers[f"{self.base(kind)}/{path}"] = body

    def request(self, method, url, params=None, **_kw):
        if method != "GET":
            self.writes.append((method, url, params))
            return _response(self.delete_status, {})
        if "/queue?" in url:
            url = url.split("?")[0]
        if url.endswith("/manualimport"):
            assert params["filterExistingFiles"] == "false"
            url = f"{url}/{params['downloadId']}"
        body = self.answers.get(url)
        if isinstance(body, int):
            return _response(body, {})
        return _response(404, {}) if body is None else _response(200, body)


@pytest.fixture
def arr(monkeypatch):
    server = ArrServer()
    monkeypatch.setattr(requests.Session, "request", lambda _s, method, url, **kw: server.request(method, url, **kw))
    monkeypatch.setattr("backend.util.arr.time.sleep", lambda *_a: None)
    return server


def _hours_ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(row_id, download_id, title, **fields):
    row = {
        "id": row_id,
        "downloadId": download_id,
        "title": title,
        "status": "completed",
        "trackedDownloadStatus": "warning",
        "trackedDownloadState": "importBlocked",
        "statusMessages": [{"title": title, "messages": ["Not an upgrade for existing file(s)"]}],
        "protocol": "torrent",
        "downloadClient": "qBittorrent",
        "downloadClientHasPostImportCategory": True,
        "customFormatScore": 100,
        "added": _hours_ago(48),
    }
    row.update(fields)
    return row


def _movie(arr, have, offer, have_score=100, offer_score=100, **row):
    """One stuck movie whose library file is ``have`` (None: no file) and whose download holds ``offer``."""
    arr.answer("radarr", "queue", {"records": [
        _row(850431386, "HASH1", "Some Movie 1990", movieId=5, movie={"id": 5, "qualityProfileId": 7}, **row)
    ]})
    arr.answer("radarr", "movie/5", {"id": 5, "movieFileId": 9 if have else 0, "qualityProfileId": 7})
    arr.answer("radarr", "qualityprofile/7", _scoring(offer_score))
    files = [{"id": 9, "movieId": 5, "quality": have, "customFormatScore": have_score}] if have else []
    arr.answer("radarr", "moviefile?movieId=5", files)
    arr.answer("radarr", "manualimport/HASH1", [
        {"relativePath": "movie.mkv", "movie": {"id": 5}, "quality": offer,
         "customFormats": [{"id": FORMAT}], "customFormatScore": offer_score}
    ])


def _season(arr, files, rows=(1, 2, 3), offered=(1, 2, 3)):
    """A season pack: ``files`` maps an episode id to its library file id (0: none)."""
    arr.answer("sonarr", "queue", {"records": [
        _row(101 + i, "PACK", "Show S05", seriesId=3, episodeId=ep, series={"id": 3, "qualityProfileId": 7})
        for i, ep in enumerate(rows)
    ]})
    arr.answer("sonarr", "series/3", {"id": 3, "qualityProfileId": 7})
    arr.answer("sonarr", "episode?seriesId=3", [{"id": ep, "episodeFileId": f} for ep, f in files.items()])
    arr.answer("sonarr", "episodefile?seriesId=3", [
        {"id": f, "seriesId": 3, "quality": _quality(WEB_1080P), "customFormatScore": 100}
        for f in sorted(set(files.values()) - {0})
    ])
    arr.answer("sonarr", "manualimport/PACK", [
        {"relativePath": f"e{ep}.mkv", "episodes": [{"id": ep}], "quality": _quality(WEB_1080P),
         "customFormats": [{"id": FORMAT}], "customFormatScore": 100}
        for ep in offered
    ])


def _album(arr, track_files, offered_quality=MP3, have_quality=FLAC, row_score=0, **row):
    """A stuck album: ``track_files`` maps a track id to its library file id (0: none)."""
    row = {"protocol": "TorrentDownloadProtocol", "customFormats": [{"id": FORMAT}], "customFormatScore": row_score, **row}
    arr.answer("lidarr", "queue", {"records": [
        _row(77, "ALBUM", "Artist - Album", albumId=4, artistId=2, artist={"id": 2, "qualityProfileId": 7}, **row)
    ]})
    arr.answer("lidarr", "artist/2", {"id": 2, "qualityProfileId": 7})
    arr.answer("lidarr", "qualityprofile/7", _scoring(row_score))
    arr.answer("lidarr", "track?albumId=4", [{"id": t, "trackFileId": f} for t, f in track_files.items()])
    arr.answer("lidarr", "trackfile?albumId=4", [
        {"id": f, "albumId": 4, "quality": _quality(have_quality), "customFormatScore": 0}
        for f in sorted(set(track_files.values()) - {0})
    ])
    # Lidarr's preview has no customFormats and no customFormatScore
    arr.answer("lidarr", "manualimport/ALBUM", [
        {"name": f"track {t}", "tracks": [{"id": t}], "quality": _quality(offered_quality)} for t in track_files
    ])


@pytest.fixture
def run(monkeypatch):
    """Run the shipped module over the given instances; returns its log and what it sent."""

    def _run(*kinds, dry_run=False, min_age_hours=24, error=None, enabled=True, instances=None):
        module = object.__new__(QueueCleanarr)
        module._cancel_event = None
        module.logger = StubLogger()
        names = {kind: f"My {kind}" for kind in kinds}
        module.config = QueueCleanarrConfig(
            dry_run=dry_run,
            min_age_hours=min_age_hours,
            instances=list(names.values()) if instances is None else instances,
        )
        module.full_config = ChubConfig(instances=InstancesConfig(**{
            kind: {name: InstanceDetail(url=APPS[kind][0], api="key", enabled=enabled)}
            for kind, name in names.items()
        }))
        sent = []
        monkeypatch.setattr(
            module_file,
            "NotificationManager",
            lambda *_a, module_name: SimpleNamespace(
                send_notification=lambda output: sent.append((module_name, output))
            ),
        )
        if error:
            with pytest.raises(error):
                module.run()
        else:
            module.run()
        return SimpleNamespace(log="\n".join(str(m) for m in module.logger.messages["info"]), sent=sent, told=told(module))

    return _run


def _moved(arr, kind, queue_id):
    return [("DELETE", f"{arr.base(kind)}/queue/{queue_id}", MOVE_FLAGS)]


def test_a_redundant_movie_torrent_is_moved_and_stays_in_the_client(arr, run):
    _movie(arr, _quality(REMUX_1080P, version=2), _quality(REMUX_1080P), have_score=4458, offer_score=4400,
           customFormatScore=4500)

    out = run("radarr")

    assert arr.writes == _moved(arr, "radarr", 850431386)
    assert "[MOVED] Some Movie 1990: the library already has as good a file for all of it" in out.log
    assert "My radarr says: Not an upgrade for existing file(s)" in out.log
    assert out.told == {"report": [
        {"heading": "My radarr (Radarr): 1 stuck torrent moved to the post-import category", "lines": ["Some Movie 1990"]},
    ]}


def test_the_jobs_page_is_told_when_no_download_is_stuck_or_an_instance_was_left_out(arr, run):
    arr.answer("radarr", "queue", {"records": []})

    assert run("radarr", dry_run=True).told == {"dry_run": True, "notes": ["No stuck downloads to move."]}
    assert run("radarr", enabled=False).told == {"notes": ["My radarr: disabled; skipping."]}


def test_dry_run_is_the_default_and_changes_nothing(arr, run):
    assert ChubConfig().queue_cleanarr.dry_run is True
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))

    out = run("radarr", dry_run=True)

    assert arr.writes == []
    assert "[WOULD MOVE] Some Movie 1990" in out.log


@pytest.mark.parametrize(
    "have, offer, scores, moved",
    [
        (_quality(REMUX_1080P), _quality(WEB_1080P), (0, 5000), True),
        (_quality(WEB_1080P), _quality(REMUX_1080P), (5000, 0), False),
        (_quality(WEBRIP_1080P), _quality(WEB_1080P), (100, 100), True),
        (_quality(WEB_1080P), _quality(WEB_1080P), (99, 100), False),
        (_quality(WEB_1080P), _quality(WEB_1080P, version=2), (100, 100), False),
        (_quality(WEB_1080P, version=2), _quality(WEB_1080P, real=1), (100, 100), False),
        (_quality(WEB_1080P, version=0), _quality(WEB_1080P), (100, 100), False),
        (_quality(99), _quality(WEB_1080P), (100, 100), False),
        (_quality(WEB_1080P), _quality(99), (100, 100), False),
        (_quality(WEB_1080P), _quality(UNKNOWN), (100, 0), False),
    ],
    ids=["better quality", "worse quality", "same group", "lower score", "older revision",
         "real beats version", "v0 is below v1", "library quality unlisted", "offered quality unlisted", "offered quality unknown"],
)
def test_the_library_file_must_be_as_good(arr, run, have, offer, scores, moved):
    _movie(arr, have, offer, have_score=scores[0], offer_score=scores[1])

    out = run("radarr")

    assert arr.writes == (_moved(arr, "radarr", 850431386) if moved else [])
    assert ("may beat your file" in out.log) is not moved


@pytest.mark.parametrize(
    "row, reason",
    [
        ({"protocol": "usenet"}, "not a torrent"),
        ({"downloadClientHasPostImportCategory": False}, "qBittorrent has no post-import category set in My radarr"),
        ({"added": None}, "My radarr doesn't say when it was grabbed"),
    ],
)
def test_a_download_chub_must_not_move_needs_you(arr, run, row, reason):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P), **row)

    out = run("radarr")

    assert arr.writes == []
    assert f"[NEEDS YOU] Some Movie 1990: {reason}" in out.log
    assert out.sent == []


def test_a_new_download_waits_for_the_minimum_age(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P), added=_hours_ago(5))

    out = run("radarr")
    assert arr.writes == []
    assert "[WAITING] Some Movie 1990: grabbed less than 24 hours ago" in out.log

    run("radarr", min_age_hours=0)
    assert arr.writes == _moved(arr, "radarr", 850431386)


def test_no_minimum_age_needs_no_date(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P), added=None)

    run("radarr", min_age_hours=0)

    assert arr.writes == _moved(arr, "radarr", 850431386)


def test_a_movie_without_a_file_needs_you(arr, run):
    _movie(arr, None, _quality(SD))

    out = run("radarr")

    assert arr.writes == []
    assert "the library has no file for 1 movie of it" in out.log


@pytest.mark.parametrize(
    "path, answer, label, reason",
    [
        ("manualimport/HASH1", 500, "FAILED", "My radarr couldn't read its files"),
        ("manualimport/HASH1", [], "NEEDS YOU", "My radarr finds no files in it"),
        ("movie/5", 500, "FAILED", "the My radarr library couldn't be read"),
        ("moviefile?movieId=5", 500, "FAILED", "the My radarr library couldn't be read"),
        ("qualityprofile/7", 500, "FAILED", "its My radarr quality profile couldn't be read"),
        ("manualimport/HASH1", [{"relativePath": "x.mkv", "movie": {"id": 5}, "quality": _quality(REMUX_1080P)}],
         "NEEDS YOU", "x.mkv (Q30, score None) may beat your file (Q30, score 100)"),
        ("manualimport/HASH1", [{"relativePath": "x.mkv", "quality": _quality(SD)}], "NEEDS YOU", "x.mkv matches no movie in the library"),
    ],
)
def test_a_download_chub_cannot_judge_stays(arr, run, path, answer, label, reason):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))
    arr.answer("radarr", path, answer)

    out = run("radarr")

    assert arr.writes == []
    assert f"[{label}] Some Movie 1990: {reason}" in out.log


def test_a_row_still_downloading_is_left_out(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(SD), status="downloading",
           trackedDownloadState="downloading", trackedDownloadStatus="ok")

    out = run("radarr")

    assert arr.writes == []
    assert "My radarr: 0 stuck downloads" in out.log


def test_a_season_pack_is_one_download_and_one_move(arr, run):
    _season(arr, {1: 11, 2: 12, 3: 12})

    out = run("sonarr")

    assert arr.writes == _moved(arr, "sonarr", 101)
    assert out.log.count("[MOVED] Show S05") == 1


@pytest.mark.parametrize(
    "case",
    [
        {"files": {1: 11, 2: 12, 3: 0}},
        {"files": {1: 11, 2: 12, 3: 0}, "offered": (1, 2)},
        {"files": {1: 11, 2: 12, 3: 0}, "rows": (1, 2)},
    ],
    ids=["one episode missing", "missing episode not in the pack", "missing episode not in the queue"],
)
def test_a_pack_with_an_episode_the_library_lacks_needs_you(arr, run, case):
    _season(arr, **case)

    out = run("sonarr")

    assert arr.writes == []
    assert "the library has no file for 1 episode of it" in out.log


def test_a_row_that_names_no_episode_needs_you(arr, run):
    _season(arr, {1: 11}, rows=(1, None), offered=(1,))

    out = run("sonarr")

    assert arr.writes == []
    assert "My sonarr doesn't say which episode it is for" in out.log


def test_a_redundant_album_torrent_is_moved(arr, run):
    _album(arr, {1: 21, 2: 22})

    run("lidarr")

    assert arr.writes == _moved(arr, "lidarr", 77)


@pytest.mark.parametrize(
    "case, reason",
    [
        ({"track_files": {1: 21, 2: 0}}, "the library has no file for 1 track of it"),
        ({"track_files": {1: 21}, "have_quality": MP3, "offered_quality": FLAC}, "may beat your file"),
        ({"track_files": {1: 21}, "offered_quality": FLAC, "row_score": 5}, "may beat your file"),
        ({"track_files": {1: 21}, "protocol": "SoulseekDownloadProtocol"}, "not a torrent"),
    ],
    ids=["missing track", "worse quality", "the row's score counts", "soulseek"],
)
def test_an_album_the_library_does_not_cover_needs_you(arr, run, case, reason):
    _album(arr, **case)

    out = run("lidarr")

    assert arr.writes == []
    assert reason in out.log


def test_an_album_track_missing_from_the_download_still_counts(arr, run):
    _album(arr, {1: 21, 2: 0})
    arr.answer("lidarr", "manualimport/ALBUM", [
        {"name": "track 1", "tracks": [{"id": 1}], "quality": _quality(MP3)}
    ])

    out = run("lidarr")

    assert arr.writes == []
    assert "the library has no file for 1 track of it" in out.log


def test_a_pack_with_a_double_episode_file_is_one_move(arr, run):
    _season(arr, {1: 11, 2: 11, 3: 12})
    arr.answer("sonarr", "manualimport/PACK", [
        {"relativePath": f"e{ids}.mkv", "episodes": [{"id": i} for i in ids],
         "quality": _quality(WEB_1080P), "customFormats": [{"id": FORMAT}], "customFormatScore": 100}
        for ids in ([1, 2], [3])
    ])

    run("sonarr")

    assert arr.writes == _moved(arr, "sonarr", 101)


@pytest.mark.parametrize("second_album_file, moved", [(31, True), (0, False)])
def test_a_download_of_two_albums_needs_a_file_for_both(arr, run, second_album_file, moved):
    _album(arr, {1: 21})
    rows = arr.answers[f"{arr.base('lidarr')}/queue"]["records"]
    rows.append({**rows[0], "id": 78, "albumId": 5})
    arr.answer("lidarr", "track?albumId=5", [{"id": 9, "trackFileId": second_album_file}])
    files = [{"id": 31, "albumId": 5, "quality": _quality(FLAC), "customFormatScore": 0}]
    arr.answer("lidarr", "trackfile?albumId=5", files if second_album_file else [])
    arr.answer("lidarr", "manualimport/ALBUM", [
        {"name": f"track {t}", "tracks": [{"id": t}], "quality": _quality(MP3)} for t in (1, 9)
    ])

    run("lidarr")

    assert arr.writes == (_moved(arr, "lidarr", 77) if moved else [])


def _new_profile(arr, kind, owner, profile):
    """Give the owner profile 8 while the *arr's queue row still carries profile 7."""
    owner_id = owner.split("/")[1]
    was = arr.answers.get(f"{arr.base(kind)}/{owner}", {})
    arr.answer(kind, owner, {**was, "id": int(owner_id), "qualityProfileId": 8})
    arr.answer(kind, "qualityprofile/8", {**profile, "id": 8})


@pytest.mark.parametrize("kind, owner", [("radarr", "movie/5"), ("sonarr", "series/3"), ("lidarr", "artist/2")])
@pytest.mark.parametrize("score, moved", [(100, True), (101, False)])
def test_the_score_is_the_one_the_current_profile_gives(arr, run, kind, owner, score, moved):
    """Sonarr and Lidarr don't refresh a stuck download's profile, or its scores, when the profile changes."""
    if kind == "radarr":
        _movie(arr, _quality(WEB_1080P), _quality(WEB_1080P))
        queue_id = 850431386
    elif kind == "sonarr":
        _season(arr, {1: 11, 2: 12, 3: 13})
        queue_id = 101
    else:
        _album(arr, {1: 21}, offered_quality=FLAC)
        arr.answers[f"{arr.base(kind)}/trackfile?albumId=4"][0]["customFormatScore"] = 100
        queue_id = 77
    _new_profile(arr, kind, owner, _scoring(score))

    run(kind)

    assert arr.writes == (_moved(arr, kind, queue_id) if moved else [])


@pytest.mark.parametrize(
    "path, answer",
    [
        ("series/3", 500),
        ("series/3", {"id": 3}),
        ("qualityprofile/7", {k: v for k, v in PROFILE.items() if k != "formatItems"}),
    ],
    ids=["series unread", "series without a profile", "profile without scores"],
)
def test_a_pack_whose_current_profile_is_not_readable_is_failed(arr, run, path, answer):
    _season(arr, {1: 11, 2: 12, 3: 13})
    arr.answer("sonarr", path, answer)

    out = run("sonarr")

    assert arr.writes == []
    assert "[FAILED] Show S05" in out.log


def test_the_quality_order_is_the_current_profile_s(arr, run):
    _season(arr, {1: 11, 2: 12, 3: 13})
    for offer in arr.answers[f"{arr.base('sonarr')}/manualimport/PACK"]:
        offer["quality"] = _quality(SD)
    sd_above_web = [PROFILE["items"][i] for i in (0, 2, 3, 1, 4, 5)]
    _new_profile(arr, "sonarr", "series/3", _scoring(100, items=sd_above_web))

    out = run("sonarr")

    assert arr.writes == []
    assert "may beat your file" in out.log


@pytest.mark.parametrize("path", ["manualimport/HASH1", "movie/5", "moviefile?movieId=5", "qualityprofile/7"])
@pytest.mark.parametrize("answer", [401, 404, 500, {}, [None], [{}], "text"])
def test_an_odd_answer_never_moves_a_download(arr, run, path, answer):
    _movie(arr, _quality(REMUX_1080P), _quality(WEB_1080P))
    arr.answer("radarr", path, answer)

    run("radarr")

    assert arr.writes == []


def test_tracks_of_another_edition_are_not_called_missing(arr, run):
    """Lidarr's track list holds the monitored edition only; its preview can match another one."""
    _album(arr, {1: 21, 2: 22})
    arr.answer("lidarr", "manualimport/ALBUM", [
        {"name": f"track {t}", "tracks": [{"id": t}], "quality": _quality(MP3)} for t in (901, 902)
    ])

    out = run("lidarr")

    assert arr.writes == []
    assert "[NEEDS YOU] Artist - Album: My lidarr matches 2 tracks of it to another edition or title" in out.log


def test_an_unread_queue_fails_the_run_after_the_other_instances(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))
    arr.answer("sonarr", "queue", 500)

    out = run("sonarr", "radarr", error=QueueUnread)

    assert arr.writes == _moved(arr, "radarr", 850431386)
    [(name, output)] = out.sent
    [part] = message_parts(name, output)
    assert part["description"] == "The queue of My sonarr (Sonarr) could not be read: see the server log"
    assert [field["name"] for field in part["fields"]] == [
        "My radarr (Radarr): 1 stuck torrent moved to the post-import category"
    ]
    assert part["color"] == RED


def test_an_unreachable_instance_fails_the_run(arr, run):
    arr.answer("radarr", "system/status", 500)

    run("radarr", error=QueueUnread)


def test_one_odd_download_does_not_stop_the_rest(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))
    rows = arr.answers[f"{arr.base('radarr')}/queue"]["records"]
    rows.insert(0, _row(1, "GONE", "Deleted Movie", movieId=6, movie={"id": 6, "qualityProfileId": 7}))
    arr.answer("radarr", "manualimport/GONE", [{"relativePath": "a.mkv", "movie": {"id": 6}, "quality": _quality(SD)}])

    out = run("radarr")

    assert "[FAILED] Deleted Movie: the instance rejected the request" in out.log
    assert arr.writes == _moved(arr, "radarr", 850431386)


def test_a_move_the_arr_does_not_confirm_is_reported_as_failed(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))
    arr.delete_status = 500

    out = run("radarr")

    assert "[FAILED] Some Movie 1990: My radarr didn't confirm the move" in out.log
    assert "[MOVED]" not in out.log


def test_a_disabled_or_unselected_instance_is_left_alone(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))

    run("radarr", enabled=False)
    run("radarr", instances=["Another"])
    run("radarr", instances=[])

    assert arr.writes == []


def _message(output):
    return "\n".join(f"{name}\n{text}" for name, text in discord_text("queue_cleanarr", output).items())


def test_the_notification_lists_moves_and_counts_the_rest(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))
    _season(arr, {1: 0, 2: 0, 3: 0})

    live = run("radarr", "sonarr")
    dry = run("radarr", "sonarr", dry_run=True)

    [(name, output)] = live.sent
    assert name == "queue_cleanarr"
    text = _message(output)
    assert "My radarr (Radarr): 1 stuck torrent moved to the post-import category" in text
    assert "Some Movie 1990" in text
    assert "1 stuck download needs you: see the server log" in text
    assert "Show S05" not in text
    assert "1 stuck torrent would be moved to the post-import category" in _message(dry.sent[0][1])


def test_a_failed_move_is_in_the_notification(arr, run):
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))
    arr.delete_status = 500

    text = _message(run("radarr").sent[0][1])

    assert "1 stuck torrent could not be checked or moved" in text


def test_a_failed_run_is_not_repeated_by_the_job_queue(arr, monkeypatch, tmp_path):
    """A repeat would send the same notification again."""
    _movie(arr, _quality(REMUX_1080P), _quality(REMUX_1080P))
    arr.answer("sonarr", "queue", 500)
    config = ChubConfig(
        instances=InstancesConfig(**{
            kind: {f"My {kind}": InstanceDetail(url=APPS[kind][0], api="key")} for kind in ("radarr", "sonarr")
        }),
        queue_cleanarr=QueueCleanarrConfig(instances=["My radarr", "My sonarr"]),
    )
    monkeypatch.setattr("backend.util.config.load_config", lambda: config)
    monkeypatch.setattr("backend.util.base_module.load_config", lambda: config)
    logger = StubLogger()

    row = _run_job_once(tmp_path, {"module_name": "queue_cleanarr"}, logger)

    assert (row["status"], row["attempts"]) == ("error", 1)
    assert logger.messages["error"] == []  # the module's own log has the ERROR
