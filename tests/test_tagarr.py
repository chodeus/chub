"""Tagarr keeps a movie's fel / mel tag equal to the layer in its file, and leaves unread movies alone."""

import json
import logging
import os
import threading
from types import SimpleNamespace

import pytest
import requests

from backend.modules import tagarr as module_file
from backend.modules.tagarr import Tagarr, TagarrIncomplete
from backend.util.config import ChubConfig, InstanceDetail, InstancesConfig, TagarrConfig
from backend.util.notification_formatting import format_for_discord
from tests.conftest import StubLogger
from tests.test_poster_cleanarr_run_fails import _run_job_once

API = "http://r:7878/api/v3"


class Radarr:
    """Radarr's HTTP side: films with tags that the bulk editor really changes."""

    def __init__(self, folder):
        self.folder = folder
        self.films = []
        self.tags = [{"id": 1, "label": "keep"}]
        self.edits = []
        self.down = set()

    def film(self, title, content, tags=(), dynamic_range="DV HDR10", **fields):
        """A film whose file holds ``content``, the profile dovi_tool will name (None: no file on disk)."""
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
            "movieFile": {
                "id": film_id * 10,
                "path": str(path),
                "size": 100,
                "mediaInfo": {"videoDynamicRangeType": dynamic_range},
            },
        }
        film.update(fields)
        self.films.append(film)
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
        path = url.removeprefix(f"{API}/").split("?")[0]
        if (method, path) in self.down:
            return _response(500, {})
        if path == "system/status":
            return _response(200, {"appName": "Radarr", "instanceName": "Radarr", "version": "6"})
        if path == "movie":
            return _response(200, self.films)
        if path == "tag" and method == "GET":
            return _response(200, self.tags)
        if path == "tag":
            return _response(201, {"id": self.tag(json["label"]), "label": json["label"]})
        assert (method, path) == ("PUT", "movie/editor")
        if not {film["id"] for film in self.films} >= set(json["movieIds"]):
            return _response(500, {"message": "Expected query to return more rows"})  # as Radarr does
        self.edits.append(json)
        for film in self.films:
            if film["id"] in json["movieIds"]:
                tags = set(film["tags"])
                film["tags"] = sorted(tags | set(json["tags"]) if json["applyTags"] == "add" else tags - set(json["tags"]))
        return _response(202, [f for f in self.films if f["id"] in json["movieIds"]])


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
    """A stand-in dovi_tool that names the profile written in the film file; returns the films it read."""
    log = tmp_path / "reads"
    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "dovi_tool"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = extract-rpu ]; then\n'
        f'  [ "$5" = 240 ] && basename "$3" .mkv >> "{log}"\n'
        '  grep -q bad "$3" && { echo "Error: Invalid PPS index" >&2; exit 1; }\n'
        '  cp "$3" "$7"\n'
        "else\n"
        '  printf "Summary:\\n  Frames: 240\\n  Profile: %s\\n" "$(cat "$3")"\n'
        "fi\n"
    )
    script.chmod(0o755)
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

    def _run(dry_run=False, instances=("Films",), error=None, enabled=True, cancel=None, **config):
        full = ChubConfig(
            instances=InstancesConfig(radarr={"Films": InstanceDetail(url="http://r:7878", api="key", enabled=enabled)}),
            tagarr=TagarrConfig(dry_run=dry_run, instances=list(instances), **config),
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


def test_each_film_gets_the_tag_of_its_layer_and_keeps_its_others(radarr, reads, run):
    fel = radarr.film("Fel", "7 (FEL)", tags=["keep"])
    mel = radarr.film("Mel", "7 (MEL)")
    plain = radarr.film("Web", "8", tags=["keep"])
    hdr = radarr.film("Hdr", "bad", dynamic_range="HDR10")

    out = run()

    assert [radarr.tags_of(f) for f in (fel, mel, plain, hdr)] == [["fel", "keep"], ["mel"], ["keep"], []]
    assert reads() == ["Fel", "Mel", "Web"]
    assert out.sent == [("tagarr", {"Films (Radarr)": {"changes": [
        {"tally": "1 movie tagged fel", "titles": ["Fel (2001)"]},
        {"tally": "1 movie tagged mel", "titles": ["Mel (2002)"]},
    ], "unread": 0}})]


def test_dry_run_is_the_default_and_changes_no_tag(radarr, reads, run):
    assert ChubConfig().tagarr.dry_run is True
    radarr.film("Fel", "7 (FEL)")
    radarr.film("Old", "8", tags=["mel"])

    out = run(dry_run=True)

    assert (radarr.edits, [t["label"] for t in radarr.tags]) == ([], ["keep", "mel"])
    tallies = [c["tally"] for c in out.sent[0][1]["Films (Radarr)"]["changes"]]
    assert tallies == ["1 movie would be tagged fel", "1 movie would no longer be tagged mel"]


def test_a_file_is_read_once_until_it_is_replaced(radarr, reads, run):
    film = radarr.film("Film", "7 (FEL)")
    run()

    out = run()
    assert reads() == ["Film"]
    assert (len(radarr.edits), out.sent) == (1, [])

    (radarr.folder / "Film.mkv").write_text("7 (MEL)")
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
    film = radarr.film("Film", "7 (FEL)")
    run()
    film["movieFile"].update(change)

    run()

    assert reads() == ["Film", "Film"]


def test_a_tag_goes_when_its_file_is_gone_or_no_longer_dolby_vision(radarr, reads, run):
    gone = radarr.film("Gone", None, tags=["fel"], hasFile=False, movieFile=None)
    hdr = radarr.film("Hdr", "x", tags=["fel", "keep"], dynamic_range="HDR10")
    sdr = radarr.film("Sdr", "x", tags=["mel"], dynamic_range="")

    run()

    assert [radarr.tags_of(f) for f in (gone, hdr, sdr)] == [[], ["keep"], []]


def test_a_film_that_cannot_be_read_keeps_its_tag_and_is_tried_again(radarr, reads, run):
    radarr.film("Good", "7 (FEL)")
    bad = radarr.film("Bad", "bad", tags=["mel"])
    unseen = radarr.film("Unseen", None, tags=["fel"])
    fresh = radarr.film("Fresh", "8", tags=["fel"])
    fresh["movieFile"]["mediaInfo"] = None

    out = run()

    assert [radarr.tags_of(f) for f in (bad, unseen, fresh)] == [["mel"], ["fel"], ["fel"]]
    assert out.sent[0][1]["Films (Radarr)"]["unread"] == 3
    assert "Bad (2002) was not read: Error: Invalid PPS index" in out.warning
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
    radarr.film("Good", "8")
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
    kept = radarr.film("Kept", "7 (FEL)")
    deleted = radarr.film("Deleted", "7 (FEL)")
    replaced = radarr.film("Replaced", "7 (FEL)")
    real = module_file.read_layer

    def read_then_change(path):
        layer = real(path)
        if path.endswith("Replaced.mkv"):
            radarr.films.remove(deleted)
            replaced["movieFile"].update(id=99, size=200)
        return layer

    monkeypatch.setattr(module_file, "read_layer", read_then_change)
    run()

    assert [edit["movieIds"] for edit in radarr.edits] == [[kept["id"]]]


def test_a_path_mapping_finds_the_film(radarr, reads, run):
    film = radarr.film("Film", "7 (FEL)")
    film["movieFile"]["path"] = "/radarr/films/Film.mkv"

    run(path_mapping=[{"arr_path": " /radarr/films ", "local_path": str(radarr.folder)}, {"arr_path": "/x", "local_path": ""}])

    assert radarr.tags_of(film) == ["fel"]


def test_without_the_tool_nothing_is_tagged(radarr, run, monkeypatch, tmp_path):
    radarr.film("Film", "7 (FEL)", tags=["mel"])
    monkeypatch.setenv("PATH", str(tmp_path))

    out = run(error=TagarrIncomplete)

    assert radarr.edits == []
    assert "Films (Radarr) was not tagged: dovi_tool did not start" in out.error


@pytest.mark.parametrize("down", [("GET", "movie"), ("GET", "tag"), ("GET", "system/status")])
def test_a_failed_radarr_read_fails_the_run_and_tags_nothing(radarr, reads, run, down):
    radarr.film("Film", "7 (FEL)")
    radarr.down.add(down)

    out = run(error=TagarrIncomplete)

    assert (radarr.edits, out.sent) == ([], [])
    assert out.error


def test_a_refused_removal_is_reported_and_fails_the_run(radarr, reads, run):
    radarr.film("Film", "8", tags=["fel"])
    radarr.down.add(("PUT", "movie/editor"))

    out = run(error=TagarrIncomplete)

    tally = out.sent[0][1]["Films (Radarr)"]["changes"][0]["tally"]
    assert tally == "1 movie may still be tagged fel: Radarr didn't confirm it"


@pytest.mark.parametrize("down", [("PUT", "movie/editor"), ("POST", "tag")])
def test_a_refused_tag_change_is_reported_and_fails_the_run(radarr, reads, run, down):
    radarr.film("Film", "7 (FEL)")
    radarr.down.add(down)

    out = run(error=TagarrIncomplete)

    assert out.sent[0][1]["Films (Radarr)"]["changes"] == [{"tally": "1 movie may not be tagged fel: Radarr didn't confirm it", "titles": ["Film (2001)"]}]


def test_a_cancelled_run_keeps_what_it_read_and_tags_nothing(radarr, reads, run, monkeypatch):
    for title in ("A", "B", "C"):
        radarr.film(title, "7 (FEL)")
    stop = threading.Event()
    real = module_file.read_layer

    def read_then_cancel(path):
        stop.set()
        return real(path)

    monkeypatch.setattr(module_file, "read_layer", read_then_cancel)
    run(cancel=stop)
    assert (reads(), radarr.edits) == (["A"], [])

    monkeypatch.setattr(module_file, "read_layer", real)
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
    output = {"Films": {"changes": [{"tally": "2 movies tagged fel", "titles": ["A (2001)", "B (2002)"]}], "unread": 3}}

    parts, ok = format_for_discord(SimpleNamespace(module_name="tagarr"), output)

    assert ok
    assert parts[1][0]["name"] == "Films"
    assert "2 movies tagged fel\nA (2001)\nB (2002)" in parts[1][0]["value"]
    assert "3 items could not be fully checked: see the server log" in parts[1][1]["value"]
