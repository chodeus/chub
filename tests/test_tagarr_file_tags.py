"""Tagarr's video, audio and release group tags: only picked ones, and only CHUB's own come off again."""

import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from backend.modules import tagarr as module_file
from backend.modules.tagarr import Tagarr, TagarrIncomplete
from backend.util.config import ChubConfig, InstanceDetail, InstancesConfig, TagarrConfig
from backend.util.file_values import AUDIO_VALUES, DOLBY_VISION_VALUES, VIDEO_VALUES
from backend.util.notification_embeds import RED
from tests.conftest import StubLogger, discord_text, message_parts

# Per kind: address, item list, its bulk editor's id field, file list and its filter
APPS = {
    "radarr": ("http://r:7878/api/v3", "movie", "movieIds", None, None),
    "sonarr": ("http://s:8989/api/v3", "series", "seriesIds", "episodefile", "seriesId"),
    "lidarr": ("http://l:8686/api/v1", "artist", "artistIds", "trackfile", "artistId"),
}


def file(audio="EAC3", video="h265", dynamic_range="", group="GRP", analysed=True):
    info = {"audioCodec": audio, "videoCodec": video, "videoDynamicRangeType": dynamic_range}
    return {"id": 1, "path": "/x.mkv", "size": 1, "releaseGroup": group, "mediaInfo": info if analysed else None}


def track(audio):
    """As Lidarr sends one: no video fields, and a word for a release group."""
    return {"id": 1, "path": "/x.flac", "size": 1, "releaseGroup": "WEB", "mediaInfo": {"audioCodec": audio}}


def _response(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


class Arrs:
    """The HTTP side of three *arrs, whose bulk editors really change the tags."""

    def __init__(self):
        self.items = {kind: [] for kind in APPS}
        self.files = {kind: {} for kind in APPS}
        self.tags = {kind: [{"id": 1, "label": "keep"}] for kind in APPS}
        self.down = set()
        self.reads = []
        self.on_read = lambda: None
        self.on_edit = lambda: None
        self.unreadable = set()

    def add(self, kind, title, *files, tags=()):
        item = {"id": len(self.items[kind]) + 1, "tags": [self.tag(kind, t) for t in tags]}
        item.update({"artistName": title} if kind == "lidarr" else {"title": title, "year": 2020})
        if kind == "radarr":
            item.update(hasFile=bool(files), **({"movieFile": files[0]} if files else {}))
        self.files[kind][item["id"]] = list(files)
        self.items[kind].append(item)
        return item

    def tag(self, kind, label):
        for tag in self.tags[kind]:
            if tag["label"] == label:
                return tag["id"]
        self.tags[kind].append({"id": len(self.tags[kind]) + 1, "label": label})
        return len(self.tags[kind])

    def tags_of(self, kind, item):
        labels = {t["id"]: t["label"] for t in self.tags[kind]}
        return sorted(labels[t] for t in item["tags"])

    def request(self, method, url, json=None, params=None, **_kw):
        kind = next(k for k, app in APPS.items() if url.startswith(app[0]))
        base, listing, id_field, file_list, owner = APPS[kind]
        path = url.removeprefix(f"{base}/").split("?")[0]
        if path == file_list:
            self.reads.append(params[owner])
            self.on_read()
            if params[owner] in self.unreadable:
                return _response(500, {})
        if (method, path) in self.down:
            return _response(500, {})
        if path == "system/status":
            name = kind.capitalize()
            return _response(200, {"appName": name, "instanceName": name, "version": "6"})
        if path == listing:
            return _response(200, self.items[kind])
        if path == file_list:
            return _response(200, self.files[kind][params[owner]])
        if path == "tag" and method == "GET":
            return _response(200, self.tags[kind])
        if path == "tag":
            assert re.fullmatch("[a-z0-9-]+", json["label"])  # Radarr and Sonarr refuse any other
            return _response(201, {"id": self.tag(kind, json["label"]), "label": json["label"]})
        assert (method, path) == ("PUT", f"{listing}/editor")
        self.on_edit()
        for item in self.items[kind]:
            if item["id"] in json[id_field]:
                old, sent = set(item["tags"]), set(json["tags"])
                item["tags"] = sorted(old | sent if json["applyTags"] == "add" else old - sent)
        return _response(202, [])


@pytest.fixture
def arrs(monkeypatch):
    server = Arrs()
    monkeypatch.setattr(requests.Session, "request", lambda _s, method, url, **kw: server.request(method, url, **kw))
    monkeypatch.setattr(requests.Session, "get", lambda _s, url, **kw: server.request("GET", url))
    monkeypatch.setattr("backend.util.arr.time.sleep", lambda *_a: None)
    return server


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.util.database.get_db_path", lambda: str(tmp_path / "chub.db"))
    sent = []
    monkeypatch.setattr(
        module_file, "NotificationManager", lambda *_a, **_k: SimpleNamespace(send_notification=sent.append)
    )

    def _run(*kinds, dry_run=False, dolby_vision=False, error=None, name="Main", cancel=None, url=None, **config):
        address = {kind: APPS[kind][0].split("/api")[0] for kind in kinds}
        full = ChubConfig(
            instances=InstancesConfig(**{
                kind: {name: InstanceDetail(url=url or home, api="key", enabled=True)} for kind, home in address.items()
            }),
            tagarr=TagarrConfig(dry_run=dry_run, dolby_vision=dolby_vision, instances=[name], **config),
        )
        monkeypatch.setattr("backend.util.base_module.load_config", lambda *_a, **_k: full)
        sent.clear()
        module = Tagarr(logger=StubLogger())
        if cancel:
            module.set_cancel_event(cancel)
        if error:
            with pytest.raises(error):
                module.run()
        else:
            module.run()
        return SimpleNamespace(
            sent=list(sent), **{level: "\n".join(map(str, lines)) for level, lines in module.logger.messages.items()}
        )

    return _run


# Codec names as the live *arrs send them
@pytest.mark.parametrize(
    "audio, values",
    [
        ("TrueHD Atmos", ["atmos", "lossless", "truehd"]),
        ("TrueHD", ["lossless", "truehd"]),
        ("DTS-X", ["dts-x", "lossless"]),
        ("DTS-HD MA", ["dts-hd-ma", "lossless"]),
        ("DTS-HD HRA", ["dts", "lossy"]),
        ("DTS", ["dts", "lossy"]),
        ("EAC3 Atmos", ["atmos", "dd-plus", "lossy"]),
        ("EAC3", ["dd-plus", "lossy"]),
        ("AC3", ["dd", "lossy"]),
        ("HE-AAC", ["aac", "lossy"]),
        ("FLAC", ["flac", "lossless"]),
        ("PCM", ["lossless"]),
        ("MP3", ["lossy"]),
        ("DTS 96/24", ["dts", "lossy"]),
        ("xHE-AAC", ["aac", "lossy"]),
        ("OPUS", ["lossy"]),
        ("", []),
    ],
)
def test_audio_tags_by_codec(arrs, run, audio, values):
    movie = arrs.add("radarr", "Movie", file(audio=audio))

    run("radarr", audio_tags=AUDIO_VALUES)

    assert arrs.tags_of("radarr", movie) == values


@pytest.mark.parametrize(
    "video, dynamic_range, values",
    [
        ("h265", "DV HDR10", ["dolby-vision", "hdr10", "hevc"]),
        ("HEVC", "DV HDR10Plus", ["dolby-vision", "hdr10plus", "hevc"]),
        ("x265", "DV", ["dolby-vision", "hevc"]),
        ("AV1", "HLG", ["av1", "hlg"]),
        ("x264", "", ["avc", "sdr"]),
        ("VC1", "", ["sdr"]),
        ("", "", ["sdr"]),
    ],
)
def test_video_tags_by_codec_and_dynamic_range(arrs, run, video, dynamic_range, values):
    movie = arrs.add("radarr", "Movie", file(video=video, dynamic_range=dynamic_range))

    run("radarr", video_tags=VIDEO_VALUES)

    assert arrs.tags_of("radarr", movie) == values


def test_nothing_is_tagged_until_something_is_picked(arrs, run):
    assert TagarrConfig().video_tags == TagarrConfig().audio_tags == TagarrConfig().release_groups == []
    arrs.add("sonarr", "Show", file())

    out = run("sonarr", dolby_vision=True)

    assert (out.sent, len(arrs.tags["sonarr"])) == ([], 1)
    assert "Main: no tag is picked for Sonarr in the settings" in out.info


def test_a_series_gets_a_tag_only_when_all_its_files_have_it(arrs, run):
    same = arrs.add("sonarr", "Same", file("EAC3 Atmos", group="FLUX"), file("EAC3 Atmos", group="FLUX"))
    mixed = arrs.add("sonarr", "Mixed", file("FLAC", group="FLUX"), file("EAC3 Atmos", group="NTb"))
    empty = arrs.add("sonarr", "Empty")

    run("sonarr", audio_tags=["atmos", "lossless", "lossy"], release_groups=["flux", "NTb"])

    assert [arrs.tags_of("sonarr", s) for s in (same, mixed, empty)] == [["atmos", "flux", "lossy"], ["lossy"], []]


def test_an_artist_is_lossless_or_lossy_and_gets_no_other_kind_of_tag(arrs, run):
    lossless = arrs.add("lidarr", "Clean", track("FLAC"), track("ALAC"))
    lossy = arrs.add("lidarr", "Mixed", track("FLAC"), track("MP3"))

    out = run("lidarr", audio_tags=["lossless", "lossy"], video_tags=VIDEO_VALUES, release_groups=["WEB"])

    assert [arrs.tags_of("lidarr", a) for a in (lossless, lossy)] == [["lossless"], ["lossy"]]
    assert out.sent == [{"Main (Lidarr)": {"changes": [
        {"tally": "1 artist tagged lossless", "titles": ["Clean"]},
        {"tally": "1 artist tagged lossy", "titles": ["Mixed"]},
    ], "unread": 0, "incomplete": False}}]


def test_video_tags_alone_give_an_artist_nothing(arrs, run):
    arrs.add("lidarr", "Artist", track("FLAC"))

    out = run("lidarr", video_tags=VIDEO_VALUES)

    assert "Main: no tag is picked for Lidarr in the settings" in out.info


def test_a_dolby_vision_profile_is_for_movies_only(arrs, run):
    arrs.add("sonarr", "Show", file(dynamic_range="DV", analysed=False))

    out = run("sonarr", video_tags=DOLBY_VISION_VALUES)

    assert "Main: no tag is picked for Sonarr in the settings" in out.info
    assert "could not be fully checked" not in out.info


def test_a_release_group_is_not_taken_for_a_codec_of_its_name(arrs, run):
    movie = arrs.add("radarr", "Movie", file("AC3", group="DTS"))

    run("radarr", audio_tags=["dts"])

    assert arrs.tags_of("radarr", movie) == []


def test_the_layer_tags_stay_when_their_setting_is_off(arrs, run):
    movie = arrs.add("radarr", "Movie", file("AC3"), tags=["fel"])

    run("radarr", dolby_vision=False, audio_tags=["dd"])

    assert arrs.tags_of("radarr", movie) == ["dd", "fel"]


def test_only_a_tag_chub_added_is_taken_off(arrs, run):
    ours = arrs.add("radarr", "Ours", file("TrueHD Atmos"))
    by_hand = arrs.add("radarr", "By Hand", file("AC3"), tags=["atmos", "keep"])
    run("radarr", audio_tags=["atmos"])
    assert arrs.tags_of("radarr", ours) == ["atmos"]

    ours["movieFile"] = file("AC3")
    out = run("radarr", audio_tags=["atmos"])

    assert [arrs.tags_of("radarr", m) for m in (ours, by_hand)] == [[], ["atmos", "keep"]]
    assert out.sent[0]["Main (Radarr)"]["changes"] == [
        {"tally": "1 movie no longer tagged atmos", "titles": ["Ours (2020)"]}
    ]


@pytest.mark.parametrize(
    "later, tags",
    [
        ({"audio_tags": []}, []),
        ({"audio_tags": ["atmos"], "tag_prefix": "chub-"}, ["chub-atmos"]),
    ],
    ids=["no longer picked", "new prefix"],
)
def test_a_tag_no_longer_in_the_settings_comes_off(arrs, run, later, tags):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))
    run("radarr", audio_tags=["atmos"])

    run("radarr", **later)

    assert arrs.tags_of("radarr", movie) == tags


def test_a_tag_taken_off_and_set_again_by_hand_stays(arrs, run):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))
    run("radarr", audio_tags=["atmos"])
    run("radarr")
    movie["tags"] = [arrs.tag("radarr", "atmos")]

    run("radarr")

    assert arrs.tags_of("radarr", movie) == ["atmos"]


def test_a_tag_chub_puts_back_is_still_chubs(arrs, run):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))
    run("radarr", audio_tags=["atmos"])
    movie["tags"] = []
    run("radarr", audio_tags=["atmos"])
    assert arrs.tags_of("radarr", movie) == ["atmos"]

    run("radarr")

    assert arrs.tags_of("radarr", movie) == []


def test_a_tag_the_user_took_off_is_no_longer_chubs(arrs, run):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))
    run("radarr", audio_tags=["atmos"])
    movie.update(tags=[], movieFile=file("AC3"))
    run("radarr", audio_tags=["atmos"])
    movie["tags"] = [arrs.tag("radarr", "atmos")]

    run("radarr", audio_tags=["atmos"])

    assert arrs.tags_of("radarr", movie) == ["atmos"]


def test_a_dry_run_changes_no_tag_and_claims_none(arrs, run):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))

    out = run("radarr", dry_run=True, audio_tags=["atmos"])
    assert out.sent[0]["Main (Radarr)"]["changes"][0]["tally"] == "1 movie would be tagged atmos"
    assert arrs.tags_of("radarr", movie) == []

    movie["tags"] = [arrs.tag("radarr", "atmos")]
    run("radarr")
    assert arrs.tags_of("radarr", movie) == ["atmos"]


def test_a_dry_run_forgets_no_tag_it_would_take_off(arrs, run):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))
    run("radarr", audio_tags=["atmos"])

    run("radarr", dry_run=True)
    run("radarr")

    assert arrs.tags_of("radarr", movie) == []


def test_release_groups_become_labels_the_arrs_accept(arrs, run):
    show = arrs.add("sonarr", "Show", file(group="Anime Time"))

    out = run("sonarr", release_groups=["Anime Time", "字幕组", "NoSuch"], tag_prefix="Group ")

    assert arrs.tags_of("sonarr", show) == ["group-anime-time"]
    assert "字幕组 can't be a tag" in out.warning
    assert "Main: no file CHUB could read is from release group NoSuch" in out.info


def test_a_release_group_called_fel_does_not_touch_the_layer_tags(arrs, run):
    movie = arrs.add("radarr", "Movie", file(group="FEL"))

    run("radarr", dolby_vision=True, release_groups=["FEL"])

    assert arrs.tags_of("radarr", movie) == []


def test_an_item_with_an_unanalysed_file_keeps_its_tags(arrs, run):
    show = arrs.add("sonarr", "Show", file("FLAC"))
    run("sonarr", audio_tags=["lossless"])
    arrs.files["sonarr"][show["id"]] = [file("FLAC"), file(analysed=False)]

    out = run("sonarr", audio_tags=["lossless", "lossy"])

    assert arrs.tags_of("sonarr", show) == ["lossless"]
    assert "Main: 1 series could not be fully checked; the tags in doubt were left as they were" in out.info
    assert "Main: Sonarr has no media info yet for a file of Show (2020)" in out.info


def test_a_track_lidarr_could_not_read_leaves_the_artist_as_it_was(arrs, run):
    artist = arrs.add("lidarr", "Artist", track("FLAC"))
    run("lidarr", audio_tags=["lossless"])
    arrs.files["lidarr"][artist["id"]] = [track("FLAC"), track("Unknown")]

    out = run("lidarr", audio_tags=["lossless"])

    assert arrs.tags_of("lidarr", artist) == ["lossless"]
    assert "Main: Lidarr has no media info yet for a file of Artist" in out.info


def test_one_lossy_track_is_enough_while_another_is_not_analysed(arrs, run):
    artist = arrs.add("lidarr", "Artist", track("MP3"), track("Unknown"))

    out = run("lidarr", audio_tags=["lossy"])

    assert arrs.tags_of("lidarr", artist) == ["lossy"]
    assert out.sent[0]["Main (Lidarr)"]["unread"] == 0


def test_a_known_file_that_rules_a_tag_out_takes_it_off_while_another_is_not_analysed(arrs, run):
    artist = arrs.add("lidarr", "Artist", track("FLAC"))
    run("lidarr", audio_tags=["flac", "lossless", "lossy"])
    assert arrs.tags_of("lidarr", artist) == ["flac", "lossless"]
    arrs.files["lidarr"][artist["id"]] = [track("MP3"), track("Unknown")]

    out = run("lidarr", audio_tags=["flac", "lossless", "lossy"])

    assert arrs.tags_of("lidarr", artist) == ["lossy"]
    assert "media info" not in out.info


def test_a_release_group_tag_is_not_held_back_by_a_codec_of_the_same_name(arrs, run):
    movie = arrs.add("radarr", "Movie", file(group="DTS", analysed=False))

    run("radarr", audio_tags=["dts"], release_groups=["DTS"])

    assert arrs.tags_of("radarr", movie) == ["dts"]


def test_a_release_group_needs_no_analysed_file(arrs, run):
    """Radarr and Sonarr can be set not to analyse files at all."""
    movie = arrs.add("radarr", "Movie", file(group="FLUX", analysed=False))

    out = run("radarr", release_groups=["FLUX"])

    assert arrs.tags_of("radarr", movie) == ["flux"]
    assert "fully checked" not in out.info and "media info" not in out.info
    run("radarr", release_groups=["FLUX"], video_tags=["sdr"])
    assert arrs.tags_of("radarr", movie) == ["flux"]


def test_a_cancel_while_the_files_are_read_changes_no_tag(arrs, run):
    show = arrs.add("sonarr", "Show", file("FLAC"))
    cancel = threading.Event()
    arrs.on_read = cancel.set

    run("sonarr", cancel=cancel, audio_tags=["lossless"])

    assert arrs.tags_of("sonarr", show) == []


def test_a_cancel_between_two_tags_leaves_the_rest_unchanged(arrs, run):
    movie = arrs.add("radarr", "Movie", file("FLAC"))
    cancel = threading.Event()
    arrs.on_edit = cancel.set

    out = run("radarr", cancel=cancel, audio_tags=["flac", "lossless"])

    assert arrs.tags_of("radarr", movie) == ["flac"]
    assert [change["tally"] for change in out.sent[0]["Main (Radarr)"]["changes"]] == ["1 movie tagged flac"]


def test_an_app_that_goes_down_is_not_asked_for_every_item(arrs, run):
    for number in range(60):
        arrs.add("sonarr", f"Show {number}", file("FLAC"))
    arrs.down.add(("GET", "episodefile"))

    out = run("sonarr", error=TagarrIncomplete, audio_tags=["lossless"])

    assert len(set(arrs.reads)) < 20
    assert "Main: the files of 60 series could not be read" in out.error


def test_a_failed_file_read_fails_the_run_and_keeps_the_tags(arrs, run):
    show = arrs.add("sonarr", "Show", file("FLAC"))
    run("sonarr", audio_tags=["lossless"])
    arrs.down.add(("GET", "episodefile"))

    out = run("sonarr", error=TagarrIncomplete, audio_tags=["lossless"])

    assert arrs.tags_of("sonarr", show) == ["lossless"]
    assert "Main: the files of 1 series could not be read" in out.error


def test_a_refused_removal_is_tried_again(arrs, run):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))
    run("radarr", audio_tags=["atmos"])
    arrs.down.add(("PUT", "movie/editor"))
    run("radarr", error=TagarrIncomplete)
    arrs.down.clear()

    run("radarr")

    assert arrs.tags_of("radarr", movie) == []


def test_two_kinds_with_one_name_are_kept_apart(arrs, run):
    movie = arrs.add("radarr", "Movie", file("TrueHD Atmos"))
    show = arrs.add("sonarr", "Show", file("AC3"), tags=["atmos"])

    out = run("radarr", "sonarr", audio_tags=["atmos"])

    assert (arrs.tags_of("radarr", movie), arrs.tags_of("sonarr", show)) == (["atmos"], ["atmos"])
    assert list(out.sent[0]) == ["Main (Radarr)", "Main (Sonarr)"]


def test_a_few_unreadable_series_do_not_stop_the_others(arrs, run):
    shows = [arrs.add("sonarr", f"Show {number}", file("FLAC")) for number in range(100)]
    arrs.unreadable = {10, 35, 60, 85}

    out = run("sonarr", error=TagarrIncomplete, audio_tags=["lossless"])

    assert sum(arrs.tags_of("sonarr", show) == ["lossless"] for show in shows) == 96
    assert "Main: the files of 4 series could not be read" in out.error


def test_a_big_run_is_told_as_counts_of_items_not_of_tag_changes(arrs, run):
    for number in range(400):
        audio = ["TrueHD Atmos", "DTS-X", "EAC3", "AC3", "FLAC"][number % 5]
        video = ["h265", "x264", "AV1"][number % 3]
        for kind in ("radarr", "sonarr"):
            arrs.add(kind, f"The Fellowship of the Ring {number}", file(audio, video, ["DV HDR10", "HLG", ""][number % 3]))

    out = run("radarr", "sonarr", audio_tags=AUDIO_VALUES, video_tags=VIDEO_VALUES)

    shown = discord_text("tagarr", out.sent[0])
    text = "\n".join(shown.values())
    assert next(iter(shown)) == "Titles: see the server log"
    assert "80 movies tagged dts-x" in text and "160 series tagged lossy" in text
    assert "Fellowship" not in text


@pytest.mark.parametrize("raises", [False, True])
def test_an_instance_tagarr_could_not_finish_is_named_in_red(arrs, run, monkeypatch, tmp_path, raises):
    film = tmp_path / "film.mkv"
    film.touch()
    arrs.add("radarr", "Movie", {**file("FLAC", dynamic_range="DV"), "path": str(film)})
    arrs.add("sonarr", "Show", file("FLAC"))
    if raises:
        monkeypatch.setenv("PATH", str(tmp_path))  # hdrprobe is not there to start
    else:
        arrs.down.add(("GET", "movie"))

    out = run("radarr", "sonarr", error=TagarrIncomplete, dolby_vision=raises, audio_tags=["lossless"])

    assert ("was not tagged: hdrprobe did not start" in out.error) is raises
    [part] = message_parts("tagarr", out.sent[0])
    assert part["description"] == "Could not finish Main (Radarr): see the server log"
    assert [field["name"] for field in part["fields"]] == ["Main (Sonarr): 1 series tagged lossless"]
    assert part["color"] == RED


def test_an_address_of_another_app_is_an_error(arrs, run):
    show = arrs.add("sonarr", "Show", file("FLAC"), tags=["fel"])

    out = run("radarr", error=TagarrIncomplete, dolby_vision=True, audio_tags=["lossless"], url="http://s:8989")

    assert arrs.tags_of("sonarr", show) == ["fel"]
    assert "Main is not a Radarr instance" in out.error


def test_a_codec_and_a_release_group_of_one_name_share_their_tag(arrs, run):
    codec = arrs.add("radarr", "Codec", file("DTS", group="X"))
    group = arrs.add("radarr", "Group", file("AC3", group="DTS"))
    neither = arrs.add("radarr", "Neither", file("AC3", group="X"))

    run("radarr", release_groups=["DTS"], audio_tags=["dts"])

    assert [arrs.tags_of("radarr", movie) for movie in (codec, group, neither)] == [["dts"], ["dts"], []]


@pytest.mark.parametrize(
    "key, values", [("video_tags", [*VIDEO_VALUES, *DOLBY_VISION_VALUES]), ("audio_tags", AUDIO_VALUES)]
)
def test_the_settings_page_offers_every_value(key, values):
    schema = Path(__file__).parents[1] / "frontend/src/utils/constants/settings_schema.js"
    found = re.search(rf"key: '{key}'.*?suggestions: \[(.*?)\]", schema.read_text(), re.S)

    assert re.findall(r"'([^']+)'", found.group(1)) == values
