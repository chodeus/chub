"""Tagarr keeps a movie's fel / mel tag equal to the layer in its file, and leaves unread movies alone."""

import copy
import json
import logging
import os
import socket
import sqlite3
import threading
from types import SimpleNamespace

import pytest
import requests

from backend.modules import tagarr as module_file
from backend.modules.tagarr import Tagarr, TagarrIncomplete
from backend.util.config import ChubConfig, InstanceDetail, InstancesConfig, LabelarrConfig, TagarrConfig
from backend.util.database import ChubDB
from backend.util.file_values import DOLBY_VISION_VALUES
from backend.util.run_report import told
from tests.conftest import StubLogger, discord_text
from tests.test_poster_cleanarr_run_fails import _run_job_once

API = "http://r:7878/api/v3"
API_4K = "http://r4k:7878/api/v3"  # a second instance, with its own copies of the films


class Radarr:
    """Radarr's HTTP side: films with tags that the bulk editor really changes."""

    def __init__(self, folder):
        self.folder = folder
        self.films = []
        self.films_4k = []  # the second instance's copy of each film, as film() made it
        self.tags = [{"id": 1, "label": "keep"}]
        self.edits = []
        self.profiles = [
            {"id": 1, "name": "Main", "upgradeAllowed": True},
            {"id": 2, "name": "FEL ", "upgradeAllowed": False},  # Radarr keeps a space at the end
            {"id": 3, "name": "Other", "upgradeAllowed": True},
        ]
        self.down = set()
        self.answers_late = False
        self.outside = None  # answers an address that is not Radarr's
        self.lacking = ()  # names of the profiles that the first instance does not have

    def film(self, title, content, tags=(), dynamic_range="DV HDR10", **fields):
        """A film whose file holds ``content``, the profile the tools will name (None: no file on disk)."""
        film_id = len(self.films) + 1
        path = self.folder / f"{title}.mkv"
        if content is not None:
            path.write_text(content)
        film = {
            "id": film_id,
            "title": title,
            "year": 2000 + film_id,
            "hasFile": True,
            "tags": [self.tag(t) for t in tags],
            "qualityProfileId": 1,
            "movieFile": {
                "id": film_id * 10,
                "path": str(path),
                "size": 100,
                "mediaInfo": {"videoDynamicRangeType": dynamic_range},
            },
        }
        film.update(fields)
        self.films.append(film)
        self.films_4k.append(copy.deepcopy(film))
        return film

    def tag(self, label):
        for tag in self.tags:
            if tag["label"] == label:
                return tag["id"]
        self.tags.append({"id": len(self.tags) + 1, "label": label})
        return len(self.tags)

    def tags_of(self, film):
        labels = {t["id"]: t["label"] for t in self.tags}
        return sorted(labels[t] for t in film["tags"])

    def request(self, method, url, json=None, **_kw):
        base = next((b for b in (API, API_4K) if url.startswith(b)), None)
        if base is None:
            return self.outside(url)
        films = self.films if base == API else self.films_4k
        path = url.removeprefix(f"{base}/").split("?")[0]
        if (method, path) in self.down:
            return _response(500, {})
        if path == "system/status":
            return _response(200, {"appName": "Radarr", "instanceName": "Radarr", "version": "6"})
        if path == "movie":
            return _response(200, films)
        if path == "qualityprofile":
            hidden = self.lacking if base == API else ()
            return _response(200, [p for p in self.profiles if p["name"] not in hidden])
        if path == "tag" and method == "GET":
            return _response(200, self.tags)
        if path == "tag":
            return _response(201, {"id": self.tag(json["label"]), "label": json["label"]})
        assert (method, path) == ("PUT", "movie/editor")
        if not {film["id"] for film in films} >= set(json["movieIds"]):
            return _response(500, {"message": "Expected query to return more rows"})  # as Radarr does
        self.edits.append(json)
        for film in films:
            if film["id"] in json["movieIds"] and "qualityProfileId" in json:
                film["qualityProfileId"] = json["qualityProfileId"]
            elif film["id"] in json["movieIds"]:
                tags = set(film["tags"])
                film["tags"] = sorted(tags | set(json["tags"]) if json["applyTags"] == "add" else tags - set(json["tags"]))
        if self.answers_late:
            return _response(500, {})
        return _response(202, [f for f in films if f["id"] in json["movieIds"]])


def _response(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


@pytest.fixture
def radarr(tmp_path, monkeypatch):
    folder = tmp_path / "films"
    folder.mkdir()
    server = Radarr(folder)
    monkeypatch.setattr(requests.Session, "request", lambda _s, method, url, **kw: server.request(method, url, **kw))
    monkeypatch.setattr(requests.Session, "get", lambda _s, url, **kw: server.request("GET", url))
    monkeypatch.setattr("backend.util.arr.time.sleep", lambda *_a: None)
    return server


@pytest.fixture
def reads(tmp_path, monkeypatch):
    """Stand-ins for both tools, naming the profile written in the film file; returns the films they read."""
    log = tmp_path / "reads"
    folder = tmp_path / "bin"
    folder.mkdir()
    scripts = {
        "hdrprobe": (
            f'basename "$3" .mkv >> "{log}"\n'
            'profile=$(cat "$3")\n'
            'case "$profile" in\n'
            '  bad) echo "error: $3: demux failed" >&2; exit 2 ;;\n'
            '  *FEL*) layer=\'"el_present": true, "el_type": "FEL"\' ;;\n'
            '  *MEL*) layer=\'"el_present": true, "el_type": "MEL"\' ;;\n'
            '  *) layer=\'"el_present": false\' ;;\n'
            "esac\n"
            'case "$profile" in *bright*) layer="$layer, \\"fel_brightness_expansion\\": {}" ;; esac\n'
            'versions=$(printf %s "$profile" | grep -o "CM .*")\n'
            'printf \'{"video_tracks": [{"dolby_vision": {"profile": "%s", "cm_version": "%s", %s}}]}\\n\' '
            '"${profile%% CM *}" "$versions" "$layer"\n'
        ),
        "dovi_tool": (
            '[ "$1" = extract-rpu ] && exec cp "$3" "$7"\n'
            'printf "Summary:\\n  Frames: 10000\\n  Profile: %s\\n" "$(cat "$3")"\n'
        ),
    }
    for name, body in scripts.items():
        (folder / name).write_text(f"#!/bin/sh\n{body}")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return lambda: log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.util.database.get_db_path", lambda: str(tmp_path / "chub.db"))
    sent = []
    monkeypatch.setattr(
        module_file,
        "NotificationManager",
        lambda *_a, module_name: SimpleNamespace(send_notification=lambda out: sent.append((module_name, out))),
    )

    def _run(dry_run=False, instances=("Films",), error=None, enabled=True, cancel=None, labelarr=None, **config):
        radarr = InstanceDetail(url="http://r:7878", api="key", enabled=enabled)
        full = ChubConfig(
            instances=InstancesConfig(radarr={"Films": radarr, "Films4k": radarr.model_copy(update={"url": "http://r4k:7878"})}),
            tagarr=TagarrConfig(dry_run=dry_run, instances=list(instances), **config),
            labelarr=labelarr or LabelarrConfig(),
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
            told=told(module), sent=list(sent), **{level: "\n".join(map(str, lines)) for level, lines in module.logger.messages.items()}
        )

    return _run


def test_each_film_gets_the_tag_of_its_layer_and_keeps_its_others(radarr, reads, run):
    fel = radarr.film("Fel", "7.6 (FEL)", tags=["keep"])
    mel = radarr.film("Mel", "7.6 (MEL)")
    plain = radarr.film("Web", "8.1", tags=["keep"])
    hdr = radarr.film("Hdr", "bad", dynamic_range="HDR10")

    out = run()

    assert [radarr.tags_of(f) for f in (fel, mel, plain, hdr)] == [["fel", "keep"], ["mel"], ["keep"], []]
    assert reads() == ["Fel", "Mel", "Web"]
    assert out.sent == [("tagarr", {"Films (Radarr)": {"changes": [
        {"tally": "1 movie tagged fel", "titles": ["Fel (2001)"]},
        {"tally": "1 movie tagged mel", "titles": ["Mel (2002)"]},
    ], "unread": 0, "incomplete": False}})]
    assert out.told == {"report": [
        {"heading": "Films (Radarr): 1 movie tagged fel", "lines": ["Fel (2001)"]},
        {"heading": "Films (Radarr): 1 movie tagged mel", "lines": ["Mel (2002)"]},
    ]}


def test_the_jobs_page_is_told_when_no_tag_changed_or_an_instance_was_left_out(radarr, reads, run):
    radarr.film("Web", "8.1")

    assert run(dry_run=True).told == {"dry_run": True, "notes": ["No tags were changed."]}
    assert run(enabled=False).told == {"warnings": ["Films is not an enabled instance; skipping."]}


@pytest.mark.parametrize(
    "layer, settings, asked",
    [
        ("7.6 (FEL)", {"labelarr": LabelarrConfig(run_after_tagarr=True)}, [("labelarr", "tagarr")]),
        ("7.6 (FEL)", {}, []),
        ("7.6 (FEL)", {"labelarr": LabelarrConfig(run_after_tagarr=True), "dry_run": True}, []),
        ("8.1", {"labelarr": LabelarrConfig(run_after_tagarr=True)}, []),
    ],
    ids=["set to follow", "not set to follow", "a dry run", "a run that changed nothing"],
)
def test_a_labelarr_run_is_asked_for_after_a_run_that_made_a_change(radarr, reads, run, layer, settings, asked):
    radarr.film("Film", layer)

    run(**settings)

    with ChubDB(logger=StubLogger(), quiet=True) as db:
        due = db.module_due.due()

    assert due == asked


def test_the_run_still_reports_its_changes_when_labelarr_cannot_be_asked_for(radarr, reads, run, monkeypatch):
    def broken(*_a):
        raise OSError("disk full")

    monkeypatch.setattr("backend.util.database.module_due.ModuleDue.mark", broken)
    radarr.film("Film", "7.6 (FEL)")

    out = run(labelarr=LabelarrConfig(run_after_tagarr=True))

    assert [c["tally"] for c in out.sent[0][1]["Films (Radarr)"]["changes"]] == ["1 movie tagged fel"]
    assert out.warning == "Labelarr was not queued after this run: disk full"


def test_dry_run_is_the_default_and_changes_no_tag(radarr, reads, run):
    assert ChubConfig().tagarr.dry_run is True
    radarr.film("Fel", "7.6 (FEL)")
    radarr.film("Old", "8.1", tags=["mel"])

    out = run(dry_run=True)

    assert (radarr.edits, [t["label"] for t in radarr.tags]) == ([], ["keep", "mel"])
    tallies = [c["tally"] for c in out.sent[0][1]["Films (Radarr)"]["changes"]]
    assert tallies == ["1 movie would be tagged fel", "1 movie would no longer be tagged mel"]


def test_a_file_is_read_once_until_it_is_replaced(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run()

    out = run()
    assert reads() == ["Film"]
    assert (len(radarr.edits), out.sent) == (1, [])

    (radarr.folder / "Film.mkv").write_text("7.6 (MEL)")
    film["movieFile"].update(id=99, size=200)
    out = run()

    assert reads() == ["Film", "Film"]
    assert radarr.tags_of(film) == ["mel"]
    assert [c["tally"] for c in out.sent[0][1]["Films (Radarr)"]["changes"]] == [
        "1 movie no longer tagged fel",
        "1 movie tagged mel",
    ]


@pytest.mark.parametrize("change", [{"id": 99}, {"size": 200}])
def test_a_new_file_id_or_size_means_a_new_read(radarr, reads, run, change):
    film = radarr.film("Film", "7.6 (FEL)")
    run()
    film["movieFile"].update(change)

    run()

    assert reads() == ["Film", "Film"]


def test_a_picked_profile_tag_follows_the_film(radarr, reads, run):
    streamed = radarr.film("Streamed", "5.0", dynamic_range="DV")
    web = radarr.film("Web", "8.1", tags=["keep"])
    disc = radarr.film("Disc", "7.6 (FEL)")
    both = radarr.film("Both", "7 + 8 FEL")
    hdr = radarr.film("Hdr", "bad", dynamic_range="HDR10")
    films = (streamed, web, disc, both, hdr)

    out = run(dolby_vision=False, video_tags=["dv-p5", "dv-p7", "dv-p8"])

    assert [radarr.tags_of(f) for f in films] == [
        ["dv-p5"],
        ["dv-p8", "keep"],
        ["dv-p7"],
        ["dv-p7", "dv-p8"],
        [],
    ]
    assert reads() == ["Streamed", "Web", "Disc", "Both"]
    assert "[4/4] Both (2004): profile 7 + 8, layer fel, CM version unknown" in out.info
    assert out.sent[0][1]["Films (Radarr)"]["unread"] == 0

    (radarr.folder / "Web.mkv").write_text("5.0")
    web["movieFile"].update(id=99)
    run(dolby_vision=False, video_tags=["dv-p5"], tag_prefix="chub-")

    assert [radarr.tags_of(f) for f in films] == [["chub-dv-p5"], ["chub-dv-p5", "keep"], [], [], []]


@pytest.mark.parametrize(
    "named, tags",
    [
        ("0.2", ["dv-p0"]),
        ("4.2 (MEL)", ["dv-p4"]),
        ("8.1 CM v4.0", ["dv-cm4-0", "dv-p8", "dv-p8-1"]),
        ("8.2 CM v2.9", ["dv-cm2-9", "dv-p8", "dv-p8-2"]),
        ("9.2", ["dv-p9"]),
        ("10", ["dv-p10"]),
        ("10.4", ["dv-p10", "dv-p10-4"]),
        ("20.0", ["dv-p20", "dv-p20-0"]),
        ("7.6 (FEL) CM v2.9 + v4.0", ["dv-cm2-9", "dv-cm4-0", "dv-p7"]),
        ("7.6 (FEL) bright", ["dv-fel-brighter", "dv-p7"]),
    ],
)
def test_a_film_gets_a_tag_for_all_hdrprobe_tells(radarr, reads, run, named, tags):
    film = radarr.film("Film", named)

    for _again in range(2):  # the second run takes it from the database
        run(dolby_vision=False, video_tags=DOLBY_VISION_VALUES)

        assert radarr.tags_of(film) == tags
    assert reads() == ["Film"]


def test_a_film_that_cannot_be_read_keeps_its_profile_tag(radarr, reads, run):
    film = radarr.film("Film", "8.1")
    radarr.film("Good", "8.1")
    run(video_tags=["dv-p5", "dv-p8", "hdr10"])
    _replace_file(film, "bad")

    out = run(video_tags=["dv-p5", "dv-p8", "hdr10"])

    assert radarr.tags_of(film) == ["dv-p8", "hdr10"]
    assert "1 movie could not be fully checked" in out.info
    assert "no media info yet" not in out.info  # Radarr has it; CHUB could not read the file


@pytest.mark.parametrize("missing", ["cm_versions = NULL, brighter = NULL", "profiles = NULL, cm_versions = NULL"])
def test_a_film_read_before_chub_kept_all_of_it_is_read_again(radarr, reads, run, tmp_path, missing):
    film = radarr.film("Film", "7.6 (FEL) bright CM v2.9")
    picked = ["dv-cm2-9", "dv-fel-brighter", "dv-p7"]
    run(dolby_vision=False, video_tags=["dv-p8"])
    with sqlite3.connect(tmp_path / "chub.db") as db:
        db.execute(f"UPDATE tagarr_files SET {missing}")
    db.close()

    run(dolby_vision=False, video_tags=picked)
    run(dolby_vision=False, video_tags=picked)

    assert reads() == ["Film", "Film"]
    assert radarr.tags_of(film) == picked


def test_a_tag_goes_when_its_file_is_gone_or_no_longer_dolby_vision(radarr, reads, run):
    gone = radarr.film("Gone", None, tags=["fel"], hasFile=False, movieFile=None)
    hdr = radarr.film("Hdr", "x", tags=["fel", "keep"], dynamic_range="HDR10")
    sdr = radarr.film("Sdr", "x", tags=["mel"], dynamic_range="")

    run()

    assert [radarr.tags_of(f) for f in (gone, hdr, sdr)] == [[], ["keep"], []]


def test_a_film_that_cannot_be_read_keeps_its_tag_and_is_tried_again(radarr, reads, run):
    radarr.film("Good", "7.6 (FEL)")
    bad = radarr.film("Bad", "bad", tags=["mel"])
    unseen = radarr.film("Unseen", None, tags=["fel"])
    fresh = radarr.film("Fresh", "8.1", tags=["fel"])
    fresh["movieFile"]["mediaInfo"] = None

    out = run()

    assert [radarr.tags_of(f) for f in (bad, unseen, fresh)] == [["mel"], ["fel"], ["fel"]]
    assert out.sent[0][1]["Films (Radarr)"]["unread"] == 3
    assert "Bad (2002) was not read: error: " in out.warning
    assert "Unseen (2003) was not read: CHUB cannot see a file at" in out.warning
    assert "Fresh (2004): Radarr has not analysed the file yet." in out.info
    assert out.error == ""

    run()
    assert reads() == ["Good", "Bad", "Bad"]


def test_when_chub_sees_no_file_at_all_the_run_fails_and_says_why(radarr, reads, run):
    radarr.film("One", None)
    radarr.film("Two", None)
    old = radarr.film("Old", "x", tags=["fel"], dynamic_range="HDR10")

    out = run(error=TagarrIncomplete)

    assert "CHUB can't see any of its Dolby Vision movies, for example" in out.error
    assert "set a path mapping" in out.error
    assert radarr.tags_of(old) == []


def test_one_missing_file_does_not_fail_an_instance_that_was_read_before(radarr, reads, run):
    radarr.film("Good", "8.1")
    run()
    radarr.film("Missing", None)

    out = run()

    assert out.error == ""
    assert "Missing (2002) was not read: CHUB cannot see a file at" in out.warning


def test_files_the_tool_refuses_do_not_fail_the_run(radarr, reads, run):
    radarr.film("Bad", "bad")
    old = radarr.film("Old", "x", tags=["fel"], dynamic_range="HDR10")

    out = run()

    assert (out.error, radarr.tags_of(old)) == ("", [])
    assert "Bad (2001) was not read" in out.warning


def test_a_movie_deleted_or_replaced_while_others_are_read_is_left_out(radarr, reads, run, monkeypatch):
    kept = radarr.film("Kept", "7.6 (FEL)")
    deleted = radarr.film("Deleted", "7.6 (FEL)")
    replaced = radarr.film("Replaced", "7.6 (FEL)")
    real = module_file.read_dolby_vision

    def read_then_change(path):
        layer = real(path)
        if path.endswith("Replaced.mkv"):
            radarr.films.remove(deleted)
            replaced["movieFile"].update(id=99, size=200)
        return layer

    monkeypatch.setattr(module_file, "read_dolby_vision", read_then_change)
    run()

    assert [edit["movieIds"] for edit in radarr.edits] == [[kept["id"]]]


def test_a_path_mapping_finds_the_film(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    film["movieFile"]["path"] = "/radarr/films/Film.mkv"

    run(path_mapping=[{"arr_path": " /radarr/films ", "local_path": str(radarr.folder)}, {"arr_path": "/x", "local_path": ""}])

    assert radarr.tags_of(film) == ["fel"]


def test_without_the_tool_nothing_is_tagged(radarr, run, monkeypatch, tmp_path):
    radarr.film("Film", "7.6 (FEL)", tags=["mel"])
    monkeypatch.setenv("PATH", str(tmp_path))

    out = run(error=TagarrIncomplete)

    assert radarr.edits == []
    assert "Films (Radarr) was not tagged: hdrprobe did not start" in out.error


@pytest.mark.parametrize("down", [("GET", "movie"), ("GET", "tag"), ("GET", "system/status")])
def test_a_failed_radarr_read_fails_the_run_and_tags_nothing(radarr, reads, run, down):
    radarr.film("Film", "7.6 (FEL)")
    radarr.down.add(down)

    out = run(error=TagarrIncomplete)

    assert (radarr.edits, out.sent) == ([], [])
    assert out.error


def test_a_refused_removal_is_reported_and_fails_the_run(radarr, reads, run):
    radarr.film("Film", "8.1", tags=["fel"])
    radarr.down.add(("PUT", "movie/editor"))

    out = run(error=TagarrIncomplete)

    tally = out.sent[0][1]["Films (Radarr)"]["changes"][0]["tally"]
    assert tally == "1 movie may still be tagged fel: Radarr didn't confirm it"


@pytest.mark.parametrize("down", [("PUT", "movie/editor"), ("POST", "tag")])
def test_a_refused_tag_change_is_reported_and_fails_the_run(radarr, reads, run, down):
    radarr.film("Film", "7.6 (FEL)")
    radarr.down.add(down)

    out = run(error=TagarrIncomplete)

    assert out.sent[0][1]["Films (Radarr)"]["changes"] == [{"tally": "1 movie may not be tagged fel: Radarr didn't confirm it", "titles": ["Film (2001)"]}]
    assert out.sent[0][1]["Films (Radarr)"]["incomplete"] is True


def test_a_cancelled_run_keeps_what_it_read_and_tags_nothing(radarr, reads, run, monkeypatch):
    for title in ("A", "B", "C"):
        radarr.film(title, "7.6 (FEL)")
    stop = threading.Event()
    real = module_file.read_dolby_vision

    def read_then_cancel(path):
        stop.set()
        return real(path)

    monkeypatch.setattr(module_file, "read_dolby_vision", read_then_cancel)
    run(cancel=stop)
    assert (reads(), radarr.edits) == (["A"], [])

    monkeypatch.setattr(module_file, "read_dolby_vision", real)
    run()
    assert reads() == ["A", "B", "C"]
    assert len(radarr.edits[0]["movieIds"]) == 3


@pytest.mark.parametrize("instances, enabled", [(("Films",), False), (("Gone",), True)])
def test_a_picked_instance_that_is_disabled_or_removed_is_named(radarr, reads, run, instances, enabled):
    out = run(instances=instances, enabled=enabled)

    assert f"{instances[0]} is not an enabled instance" in out.warning


def test_a_failed_run_is_one_job_attempt_with_one_alert(radarr, reads, run, tmp_path, caplog):
    radarr.film("Film", None)
    run(error=TagarrIncomplete)  # leaves the config in place
    logger = StubLogger()
    caplog.clear()
    caplog.set_level(logging.ERROR)

    row = _run_job_once(tmp_path, {"module_name": "tagarr"}, logger)

    assert (row["status"], row["attempts"]) == ("error", 1)
    alerts = [r.getMessage() for r in caplog.records] + logger.messages["error"]
    assert [a[:20] for a in alerts] == ["Films: CHUB can't se"]


def test_the_notification_lists_each_change():
    output = {"Films": {"changes": [{"tally": "2 movies tagged fel", "titles": ["A (2001)", "B (2002)"]}],
                        "unread": 3, "incomplete": False}}

    assert discord_text("tagarr", output) == {
        "": "3 items could not be fully checked: see the server log",
        "Films: 2 movies tagged fel": "• A (2001)\n• B (2002)",
    }


def _replace_file(film, content):
    """Radarr swaps the file: same path here, new file id."""
    film["movieFile"]["id"] += 1
    with open(film["movieFile"]["path"], "w") as f:
        f.write(content)


def _profiles(*films):
    return [film["qualityProfileId"] for film in films]


def test_only_movies_with_a_full_layer_go_to_the_chosen_profile(radarr, reads, run):
    fel = radarr.film("Fel", "7.6 (FEL)")
    mel = radarr.film("Mel", "7.6 (MEL)")
    plain = radarr.film("Web", "8.1")

    out = run(fel_profile=" fel ")

    assert _profiles(fel, mel, plain) == [2, 1, 1]
    assert out.sent[0][1]["Films (Radarr)"]["changes"][-1] == {
        "tally": "1 movie moved to quality profile FEL", "titles": ["Fel (2001)"],
    }
    assert "allows upgrades" not in out.warning
    again = run(fel_profile="FEL")
    assert again.sent == []


def test_a_movie_goes_back_to_its_own_profile_when_the_layer_is_gone(radarr, reads, run):
    replaced = radarr.film("Replaced", "7.6 (FEL)")
    deleted = radarr.film("Deleted", "7.6 (FEL)", qualityProfileId=3)
    kept = radarr.film("Kept", "7.6 (FEL)")
    run(fel_profile="FEL")
    assert _profiles(replaced, deleted, kept) == [2, 2, 2]

    _replace_file(replaced, "8.1")
    deleted.update(hasFile=False, movieFile=None)
    out = run(fel_profile="FEL")

    assert _profiles(replaced, deleted, kept) == [1, 3, 2]
    tallies = [c["tally"] for c in out.sent[0][1]["Films (Radarr)"]["changes"]]
    assert {"1 movie moved to quality profile Main", "1 movie moved to quality profile Other"} <= set(tallies)


def test_an_empty_setting_puts_every_movie_back_without_reading_a_file(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    _replace_file(film, "bad")

    run(dolby_vision=False)

    assert (_profiles(film), reads()) == ([1], ["Film"])


def test_a_movie_that_cannot_be_read_stays_protected(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    _replace_file(film, "bad")

    run(fel_profile="FEL")

    assert _profiles(film) == [2]


def test_a_profile_the_user_chose_is_not_undone(radarr, reads, run):
    already_there = radarr.film("Already", "7.6 (FEL)", qualityProfileId=2)
    changed = radarr.film("Changed", "7.6 (FEL)")
    run(fel_profile="FEL")
    changed["qualityProfileId"] = 3

    out = run()

    assert (_profiles(already_there, changed), out.sent) == ([2, 3], [])
    assert "stays in" not in out.warning


@pytest.mark.parametrize("chosen", [1, 3], ids=["put back by CHUB", "moved out by the user"])
def test_a_movie_chub_is_done_with_can_be_put_in_the_profile_by_hand(radarr, reads, run, chosen):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    if chosen == 3:
        film["qualityProfileId"] = 3
    run()
    assert _profiles(film) == [chosen]
    film["qualityProfileId"] = 2

    run()

    assert _profiles(film) == [2]


def test_a_protected_movie_the_user_moves_goes_back_to_that_newer_profile(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    film["qualityProfileId"] = 3

    run(fel_profile="FEL")
    assert _profiles(film) == [2]
    run()

    assert _profiles(film) == [3]


def test_protection_works_with_the_layer_tags_off(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")

    run(fel_profile="FEL", dolby_vision=False)

    assert (_profiles(film), radarr.tags_of(film)) == ([2], [])


def test_a_profile_the_instance_lacks_is_an_error_only_when_a_movie_needs_it(radarr, reads, run):
    film = radarr.film("Film", "8.1")
    unneeded = run(fel_profile="Typo")
    assert "quality profile" not in unneeded.error

    _replace_file(film, "7.6 (FEL)")
    out = run(fel_profile="Typo", error=TagarrIncomplete)

    assert "Films has no quality profile named Typo" in out.error
    assert "was not tagged" not in out.error
    assert (_profiles(film), radarr.tags_of(film)) == ([1], ["fel"])


def test_with_no_profile_picked_the_run_fails_and_moves_no_movie(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    new = radarr.film("New", "7.6 (FEL)")

    out = run(protect_fel=True, fel_profile=" ", error=TagarrIncomplete)

    assert "No quality profile is picked for Films, so its movies with a full Dolby Vision layer are not protected" in out.error
    assert _profiles(film, new) == [2, 1]


def test_the_switch_turned_off_puts_the_movies_back_and_keeps_the_name(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(protect_fel=True, fel_profile="FEL")
    assert _profiles(film) == [2]

    run(protect_fel=False, fel_profile="FEL")

    assert _profiles(film) == [1]


@pytest.mark.parametrize("name, on", [("FEL", True), (" ", False)])
def test_a_config_from_before_the_switch_keeps_its_protection(name, on):
    assert TagarrConfig(fel_profile=name).protect_fel is on


def test_a_profile_that_allows_upgrades_is_named_in_a_warning(radarr, reads, run):
    radarr.film("Film", "7.6 (FEL)")

    out = run(fel_profile="Other")

    assert "quality profile Other allows upgrades" in out.warning


def test_a_dry_run_moves_no_movie_and_remembers_none(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)", tags=["fel"])

    out = run(fel_profile="FEL", dry_run=True)
    assert out.sent[0][1]["Films (Radarr)"]["changes"][0]["tally"] == "1 movie would be moved to quality profile FEL"
    assert _profiles(film) == [1]

    film["qualityProfileId"] = 2
    run()
    assert _profiles(film) == [2]


def test_a_dry_run_forgets_no_movie_it_would_put_back(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")

    run(dry_run=True)
    assert _profiles(film) == [2]
    run()

    assert _profiles(film) == [1]


@pytest.mark.parametrize("applied", [False, True], ids=["refused", "applied but answered late"])
def test_an_unconfirmed_move_is_reported_and_the_old_profile_is_kept(radarr, reads, run, applied):
    film = radarr.film("Film", "7.6 (FEL)", tags=["fel"], qualityProfileId=3)
    radarr.answers_late = applied
    radarr.down = set() if applied else {("PUT", "movie/editor")}

    out = run(fel_profile="FEL", error=TagarrIncomplete)
    assert out.sent[0][1]["Films (Radarr)"]["changes"][0]["tally"] == (
        "1 movie may not be in quality profile FEL: Radarr didn't confirm it"
    )

    radarr.answers_late, radarr.down = False, set()
    run(fel_profile="FEL")
    assert _profiles(film) == [2]
    run()
    assert _profiles(film) == [3]


def test_a_refused_move_back_is_tried_again(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    radarr.down = {("PUT", "movie/editor")}
    run(error=TagarrIncomplete)
    radarr.down = set()

    run()

    assert _profiles(film) == [1]


def test_another_chosen_profile_keeps_the_first_one_as_the_way_back(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")

    run(fel_profile="Other")
    assert _profiles(film) == [3]
    run()

    assert _profiles(film) == [1]


@pytest.mark.parametrize("applied", [False, True], ids=["refused", "applied but answered late"])
@pytest.mark.parametrize("retried", [False, True], ids=["then emptied", "then tried again"])
def test_an_unconfirmed_move_to_another_chosen_profile_keeps_the_way_back(radarr, reads, run, applied, retried):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    radarr.answers_late = applied
    radarr.down = set() if applied else {("PUT", "movie/editor")}
    run(fel_profile="Other", error=TagarrIncomplete)
    radarr.answers_late, radarr.down = False, set()

    if retried:
        run(fel_profile="Other")
        assert _profiles(film) == [3]
    run()

    assert _profiles(film) == [1]


def test_a_movie_the_user_put_back_is_left_there(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    film["qualityProfileId"] = 1

    out = run()

    assert (out.sent, _profiles(film)) == ([], [1])


def test_a_protected_movie_that_left_radarr_is_not_looked_for(radarr, reads, run):
    radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    radarr.films.clear()
    radarr.film("New", "8.1", id=77)
    radarr.down = {("GET", "qualityprofile")}

    run()


def test_a_movie_whose_old_profile_was_deleted_stays_and_is_named_once(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    run(fel_profile="FEL")
    radarr.profiles.pop(0)

    first = run()
    second = run()

    assert "Film (2001) stays in quality profile FEL" in first.warning
    assert "stays in" not in second.warning
    assert _profiles(film) == [2]


def test_a_cancel_while_the_tags_change_moves_no_movie(radarr, reads, run, monkeypatch):
    film = radarr.film("Film", "7.6 (FEL)")
    stop = threading.Event()
    answer = radarr.request

    def cancel_on_edit(method, url, **kw):
        if method == "PUT":
            stop.set()
        return answer(method, url, **kw)

    monkeypatch.setattr(radarr, "request", cancel_on_edit)
    run(fel_profile="FEL", cancel=stop)

    assert (radarr.tags_of(film), _profiles(film)) == (["fel"], [1])


def test_an_unread_profile_list_fails_the_run(radarr, reads, run):
    film = radarr.film("Film", "7.6 (FEL)")
    radarr.down = {("GET", "qualityprofile")}

    out = run(fel_profile="FEL", error=TagarrIncomplete)

    assert _profiles(film) == [1]
    assert "was not tagged" not in out.error


def test_the_profile_list_is_not_read_when_no_movie_needs_it(radarr, reads, run):
    radarr.film("Film", "8.1")
    radarr.down = {("GET", "qualityprofile")}

    run(fel_profile="FEL")


LIST = "https://lists.example/films.json"
UPGRADE = {"upgrade_listed": True, "upgrade_list_url": LIST, "upgrade_profile": "Other"}


def _page(text):
    response = _response(200, None)
    response._content = text.encode()
    return response


def _moved(address):
    response = _response(301, None)
    response.headers["location"] = address
    return response


@pytest.fixture
def listed(radarr, monkeypatch):
    """The list's server: it sends ``answer`` (or raises it), and counts in ``asked`` how often it was asked."""
    public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    def resolve(host, *_a, **_k):
        if host.startswith("down."):
            raise socket.gaierror("no such host")
        return public

    monkeypatch.setattr("backend.util.ssrf_guard.socket.getaddrinfo", resolve)
    state = SimpleNamespace(answer=_response(200, [{"id": 11}]), asked=0)

    def outside(url):
        assert url == LIST
        state.asked += 1
        if isinstance(state.answer, Exception):
            raise state.answer
        return state.answer

    radarr.outside = outside
    return state


def test_a_listed_movie_with_no_disc_layer_in_its_file_goes_to_the_upgrade_profile(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    hdr = radarr.film("Hdr", "bad", dynamic_range="HDR10", tmdbId=12)
    fel = radarr.film("Fel", "7.6 (FEL)", tmdbId=13)
    mel = radarr.film("Mel", "7.6 (MEL)", tmdbId=14)
    unlisted = radarr.film("Unlisted", "8.1", tmdbId=15)
    no_file = radarr.film("No File", None, tmdbId=16, hasFile=False, movieFile=None)
    passed_over = [{"title": "No id"}, {"id": 0}, {"id": -15}, {"id": "15.0"}, {"id": "1" * 5000}, {"id": True}]
    listed.answer = _response(200, [{"id": i, "title": "ignored"} for i in (11, 11, "12", 13, 14, 16)] + passed_over)

    out = run(**UPGRADE, fel_profile="FEL")

    assert _profiles(web, hdr, fel, mel, unlisted, no_file) == [3, 3, 2, 1, 1, 1]
    assert out.sent[0][1]["Films (Radarr)"]["changes"][-1] == {
        "tally": "2 movies moved to quality profile Other", "titles": ["Web (2001)", "Hdr (2002)"],
    }
    assert out.warning == ""
    again = run(**UPGRADE, fel_profile="FEL")
    assert (again.sent, listed.asked) == ([], 2)


def test_the_list_alone_makes_chub_open_the_files_and_an_unread_one_stays(radarr, reads, run, listed):
    unread = radarr.film("Unread", "bad", tmdbId=11)
    web = radarr.film("Web", "8.1", tmdbId=12)
    listed.answer = _response(200, [{"id": 11}, {"id": 12}])

    run(**UPGRADE, dolby_vision=False)

    assert _profiles(unread, web) == [1, 3]


def test_a_movie_that_lost_its_full_layer_goes_on_to_the_upgrade_profile(radarr, reads, run, listed):
    film = radarr.film("Film", "7.6 (FEL)", tmdbId=11)
    run(**UPGRADE, fel_profile="FEL")
    assert _profiles(film) == [2]

    _replace_file(film, "8.1")
    run(**UPGRADE, fel_profile="FEL")

    assert _profiles(film) == [3]


@pytest.mark.parametrize(
    "address, answer, said",
    [
        (LIST, _response(404, {}), "the server answered 404"),
        (LIST, _response(301, [{"id": 11}]), "the server answered 301"),
        (LIST, _moved("https://lists.example/new.json"), "its address redirects to https://lists.example/new.json: set that one"),
        (LIST, _page("<html>"), "it is not JSON"),
        (LIST, _page("[" * 200_000), "it is not JSON"),
        (LIST, _response(200, {"id": 11}), "it is not a list of movies"),
        (LIST, _response(200, [{"id": 11}, 12]), "it is not a list of movies"),
        (LIST, requests.ConnectionError(f"{LIST}?key=secret"), "could not connect"),
        (LIST, requests.exceptions.InvalidURL(f"{LIST}?key=secret"), "request failed"),
        ("http://192.168.1.5/films.json", None, "its address cannot be used (private/loopback address: 192.168.1.5)"),
        ("https://down.example/films.json", None, "its address cannot be used (could not resolve host: down.example)"),
        (" ", None, "no address is set"),
    ],
)
def test_a_list_that_cannot_be_read_moves_no_movie_and_fails_the_run(radarr, reads, run, listed, address, answer, said):
    web = radarr.film("Web", "8.1", tmdbId=11)
    listed.answer = answer

    out = run(**{**UPGRADE, "upgrade_list_url": address}, error=TagarrIncomplete)

    assert _profiles(web) == [1]
    assert f"The list of movies to upgrade could not be read: {said}. No movie is moved for it." in out.error
    assert "secret" not in out.error


def test_no_picked_profile_and_a_profile_that_no_instance_has_each_fail_the_run(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)

    unpicked = run(**{**UPGRADE, "upgrade_profile": " "}, error=TagarrIncomplete)
    assert "No quality profile is picked for Films, so no listed movie is moved." in unpicked.error

    out = run(**{**UPGRADE, "upgrade_profile": "Gone"}, error=TagarrIncomplete)

    assert "No listed movie is moved: no quality profile named Gone in Films." in out.error
    assert (_profiles(web), listed.asked) == ([1], 0)


def test_an_instance_without_the_upgrade_profile_is_left_alone_when_another_has_it(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    radarr.lacking = ("Other",)

    out = run(**UPGRADE, instances=("Films", "Films4k"))

    assert "Films has no quality profile named Other: its listed movies stay where they are." in out.info
    assert (_profiles(web, *radarr.films_4k), out.warning, out.error) == ([1, 3], "", "")


def test_one_profile_for_keeping_and_for_upgrading_fails_the_run_and_moves_no_movie(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)

    out = run(**{**UPGRADE, "upgrade_profile": "fel"}, protect_fel=True, fel_profile="FEL", error=TagarrIncomplete)

    assert "Films: Keep Full Layers and Upgrade Listed Movies both use quality profile fel, so no listed movie" in out.error
    assert (_profiles(web), listed.asked) == ([1], 0)

    run(**UPGRADE, protect_fel=False, fel_profile="other")  # a profile that is picked, but not in use
    assert _profiles(web) == [3]


def test_the_upgrade_profiles_cannot_be_read_so_the_run_fails(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    radarr.down = {("GET", "qualityprofile")}

    run(**UPGRADE, error=TagarrIncomplete)

    assert _profiles(web) == [1]


def test_no_movie_goes_to_an_upgrade_profile_with_upgrades_off(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)

    out = run(**{**UPGRADE, "upgrade_profile": "fel"})

    assert "Films: quality profile fel does not allow upgrades, so no listed movie is moved to it." in out.warning
    assert (_profiles(web), listed.asked) == ([1], 0)


def _chub_moves_it(radarr, run, film):
    run(**UPGRADE)


def _chub_moves_it_and_radarr_answers_late(radarr, run, film):
    radarr.answers_late = True
    run(**UPGRADE, error=TagarrIncomplete)
    radarr.answers_late = False
    run(**UPGRADE)


def _the_user_puts_it_there(radarr, run, film):
    film["qualityProfileId"] = 3
    run(**UPGRADE)


@pytest.mark.parametrize(
    "arrives", [_chub_moves_it, _chub_moves_it_and_radarr_answers_late, _the_user_puts_it_there]
)
def test_a_listed_movie_that_the_user_moves_out_of_the_upgrade_profile_stays_out(radarr, reads, run, listed, arrives):
    web = radarr.film("Web", "8.1", tmdbId=11)
    arrives(radarr, run, web)
    assert _profiles(web) == [3]
    web["qualityProfileId"] = 1

    out = run(**UPGRADE)

    assert (_profiles(web), out.sent) == ([1], [])
    assert "Films: 1 movie not moved to quality profile Other again: moved out of it after an earlier run" in out.info


def test_a_movie_moved_out_of_one_upgrade_profile_still_goes_to_another_that_is_picked(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    radarr.profiles.append({"id": 4, "name": "Fourth", "upgradeAllowed": True})
    run(**UPGRADE)
    web["qualityProfileId"] = 1

    run(**{**UPGRADE, "upgrade_profile": "Fourth"})

    assert _profiles(web) == [4]


def test_a_movie_follows_the_upgrade_profile_to_another_pick_and_back(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    radarr.profiles.append({"id": 4, "name": "Fourth", "upgradeAllowed": True})
    run(**UPGRADE)
    run(**{**UPGRADE, "upgrade_profile": "Fourth"})
    assert _profiles(web) == [4]

    out = run(**UPGRADE)

    assert (_profiles(web), "not moved" in out.info) == ([3], False)


def test_a_movie_moved_out_in_one_instance_is_still_moved_in_the_other(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    run(**UPGRADE)
    web["qualityProfileId"] = 1

    run(**UPGRADE, instances=("Films", "Films4k"))

    assert _profiles(web, *radarr.films_4k) == [1, 3]


def test_a_dry_run_does_not_remember_the_movies_in_the_upgrade_profile(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11, qualityProfileId=3)
    run(**UPGRADE, dry_run=True)
    web["qualityProfileId"] = 1

    run(**UPGRADE)

    assert _profiles(web) == [3]


def test_a_dry_run_names_the_move_to_the_upgrade_profile_and_makes_none(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)

    out = run(**UPGRADE, dry_run=True)

    assert out.sent[0][1]["Films (Radarr)"]["changes"] == [
        {"tally": "1 movie would be moved to quality profile Other", "titles": ["Web (2001)"]},
    ]
    assert _profiles(web) == [1]


def test_a_move_to_the_upgrade_profile_that_radarr_refuses_fails_the_run(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    radarr.down = {("PUT", "movie/editor")}

    out = run(**UPGRADE, dolby_vision=False, error=TagarrIncomplete)

    assert out.sent[0][1]["Films (Radarr)"]["changes"][0]["tally"] == (
        "1 movie may not be in quality profile Other: Radarr didn't confirm it"
    )
    assert _profiles(web) == [1]


@pytest.mark.parametrize("entries", [[], [{"id": 0}, {"id": "eleven"}, {"tmdbId": 11}, {"id": True}]])
def test_a_list_with_no_tmdb_id_is_named_in_a_warning(radarr, reads, run, listed, entries):
    web = radarr.film("Web", "8.1", tmdbId=11)
    listed.answer = _response(200, entries)

    out = run(**UPGRADE)

    assert "The list of movies to upgrade holds no TMDB id." in out.warning
    assert _profiles(web) == [1]


def test_the_list_is_read_once_for_all_the_instances(radarr, reads, run, listed):
    web = radarr.film("Web", "8.1", tmdbId=11)
    both = ("Films", "Films4k")

    run(**UPGRADE, instances=both)
    assert (_profiles(web, *radarr.films_4k), listed.asked) == ([3, 3], 1)

    listed.answer = _response(500, {})
    out = run(**UPGRADE, instances=both, error=TagarrIncomplete)

    assert (listed.asked, out.error.count("could not be read")) == (2, 1)


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_movie_that_protection_moves_to_the_upgrade_profile_is_moved_and_named_once(
    radarr, reads, run, listed, dry_run
):
    film = radarr.film("Film", "7.6 (FEL)", tmdbId=11)
    config = {**UPGRADE, "upgrade_profile": "Main", "fel_profile": "FEL", "dolby_vision": False}
    run(**config)
    assert _profiles(film) == [2]
    _replace_file(film, "8.1")
    radarr.edits.clear()

    out = run(**config, dry_run=dry_run)

    moved = "would be moved" if dry_run else "moved"
    assert [change["tally"] for change in out.sent[0][1]["Films (Radarr)"]["changes"]] == [
        f"1 movie {moved} to quality profile Main"
    ]
    assert len(radarr.edits) == (0 if dry_run else 1)


def test_a_key_in_the_list_address_stays_out_of_the_debug_log(radarr, reads, run, listed):
    radarr.film("Web", "8.1", tmdbId=11)
    radarr.outside = lambda _url: _response(200, [{"id": 11}])

    out = run(**{**UPGRADE, "upgrade_list_url": f"{LIST}?key=s3cretvalue"}, log_level="debug")

    assert "upgrade_list_url" in out.debug
    assert "s3cretvalue" not in out.debug


def test_with_the_setting_off_no_list_is_read_and_no_movie_moves(radarr, reads, run, listed):
    assert TagarrConfig().upgrade_listed is False
    web = radarr.film("Web", "8.1", tmdbId=11)

    run(upgrade_list_url=LIST, upgrade_profile="Other")

    assert (listed.asked, _profiles(web)) == (0, [1])
