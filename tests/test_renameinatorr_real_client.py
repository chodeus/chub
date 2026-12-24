"""Renameinatorr through the real SonarrClient, with only the HTTP session faked."""

import posixpath
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from backend.modules.renameinatorr import Renameinatorr
from backend.util import arr as arr_mod
from backend.util.arr import RetryHandler, SonarrClient
from tests.test_rename_checks import _episode

ROOT = "/tv"


class _Silent:
    def _noop(self, *_a, **_k):
        return None

    debug = info = warning = error = exception = _noop


class _Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self.headers = {}
        self.text = body if isinstance(body, str) else ""
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not JSON")
        return self._body


class _FakeSonarr:
    """An in-memory Sonarr behind `session.request`: series, folders, files, commands, tags."""

    def __init__(self):
        self.series = {}
        self.expected = {}
        self.disk = {}
        self.records = {}
        self.previews = {}
        self.parses = {}
        self.tags = []
        self.commands = []
        self.down = set()
        self.gone = set()
        self.log = []
        self.timeout = 5

    def add(self, sid, folder, expected=None, files=("Season 01/a.mkv",), renames=None):
        path = f"{ROOT}/{folder}"
        self.series[sid] = {
            "id": sid,
            "title": f"Show {sid}",
            "year": 2011,
            "path": path,
            "rootFolderPath": ROOT,
            "tags": [],
        }
        self.expected[sid] = expected or folder
        self.disk[path] = set(files)
        self.records[sid] = {i + 1000 * sid: f for i, f in enumerate(sorted(files))}
        self.previews[sid] = dict(renames or {})

    def _command(self, name, **extra):
        cmd = {
            "id": len(self.commands) + 1,
            "name": name,
            "status": "completed",
            **extra,
        }
        self.commands.append(cmd)
        return cmd

    def request(
        self, method, endpoint, headers=None, json=None, params=None, timeout=None
    ):
        url = urlparse(endpoint)
        path = url.path.removeprefix("/api/v3")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        query.update(params or {})
        self.log.append((method, path, json if json is not None else query))
        for prefix in self.down:
            if path.startswith(prefix):
                return _Response(503)
        if (path, str(query.get("seriesId"))) in self.gone:
            return _Response(404)
        if method == "GET":
            return _Response(200, self._get(path, query))
        if method == "POST" and path == "/command":
            return _Response(201, self._post_command(json))
        if method == "POST" and path == "/tag":
            tag = {"id": len(self.tags) + 1, "label": json["label"]}
            self.tags.append(tag)
            return _Response(201, tag)
        if method == "PUT" and path == "/series/editor":
            return _Response(202, self._editor(json))
        return _Response(404)

    def _get(self, path, q):
        if path == "/series":
            return [dict(s) for s in self.series.values()]
        if path == "/tag":
            return list(self.tags)
        if path == "/rename":
            sid = int(q["seriesId"])
            ids = {r: i for i, r in self.records[sid].items()}
            return [
                {
                    "seriesId": sid,
                    "episodeFileId": ids[o],
                    "existingPath": o,
                    "newPath": n,
                }
                for o, n in self.previews[sid].items()
            ]
        if path.startswith("/series/") and path.endswith("/folder"):
            return {"folder": self.expected[int(path.split("/")[2])]}
        if path == "/filesystem":
            parent = q["path"].rstrip("/")
            names = {
                posixpath.basename(p)
                for p in self.disk
                if posixpath.dirname(p) == parent
            }
            return {
                "directories": [{"name": n, "type": "folder"} for n in sorted(names)],
                "files": [],
            }
        if path == "/filesystem/mediafiles":
            folder = q["path"]
            return [
                {
                    "path": f"{folder}/{f}",
                    "relativePath": f,
                    "name": posixpath.basename(f),
                }
                for f in sorted(self.disk.get(folder, ()))
            ]
        if path == "/episodefile":
            sid = int(q["seriesId"])
            return [
                {"id": i, "seriesId": sid, "relativePath": r}
                for i, r in self.records[sid].items()
            ]
        if path == "/command":
            return list(self.commands)
        if path.startswith("/command/"):
            return self.commands[int(path.split("/")[2]) - 1]
        if path == "/parse":
            # Sonarr leaves parsedEpisodeInfo out for a name it can't parse
            info = self.parses.get(q["title"])
            return {"title": q["title"], **({"parsedEpisodeInfo": info} if info else {})}
        raise AssertionError(f"unexpected GET {path}")

    def _post_command(self, body):
        name = body["name"]
        if name == "RenameFiles":
            sid = body["seriesId"]
            # Sonarr loads every listed file first and fails the whole command if one is gone
            if not set(body["files"]) <= set(self.records[sid]):
                return self._command(name, status="failed")
            files = self.disk[self.series[sid]["path"]]
            for file_id in body["files"]:
                old = self.records[sid][file_id]
                new = self.previews[sid].pop(old, None)
                if new is not None:
                    files.discard(old)
                    files.add(new)
                    self.records[sid][file_id] = new
        return self._command(name)

    def _editor(self, body):
        ids = body["seriesIds"]
        if "applyTags" in body:
            for sid in ids:
                tags = self.series[sid]["tags"]
                if body["applyTags"] == "add":
                    tags.extend(t for t in body["tags"] if t not in tags)
                else:
                    self.series[sid]["tags"] = [
                        t for t in tags if t not in body["tags"]
                    ]
            return [self.series[s] for s in ids]
        if body.get("moveFiles"):
            for sid in ids:
                old = self.series[sid]["path"]
                new = f"{body['rootFolderPath'].rstrip('/')}/{self.expected[sid]}"
                self.disk[new] = self.disk.pop(old)
                self.series[sid]["path"] = new
            self._command("BulkMoveSeries")
        return [self.series[s] for s in ids]


def _client(monkeypatch, fake):
    monkeypatch.setattr(arr_mod.time, "sleep", lambda _s: None)
    client = SonarrClient.__new__(SonarrClient)
    client.url = "http://sonarr.test"
    client.api = "k"
    client.logger = _Silent()
    client.headers = {}
    client.instance_name = "sonarr"
    client.connect_status = True
    client.retry_handler = RetryHandler()
    client.session = fake
    client.timeout = 5
    return client


def _run(client, **overrides):
    cfg = dict(
        count=0,
        radarr_count=0,
        sonarr_count=0,
        tag_name="",
        ignore_tags="",
        enable_batching=False,
        dry_run=False,
        rename_folders=True,
        refresh_before_rename=False,
    )
    cfg.update(overrides)
    m = object.__new__(Renameinatorr)
    m._cancel_event = None
    data, stopped = m.process_instance(
        client, "sonarr", SimpleNamespace(**cfg), _Silent()
    )
    return {item["title"]: item for item in data}, stopped


@pytest.fixture
def sonarr(monkeypatch):
    fake = _FakeSonarr()
    fake.headers = {}
    fake.close = lambda: None
    monkeypatch.setattr(arr_mod.requests, "Session", lambda: fake)
    return fake, _client(monkeypatch, fake)


def test_control_renames_files_and_moves_folder_through_the_real_client(sonarr):
    fake, client = sonarr
    fake.add(
        1,
        "Show",
        "Show (2011)",
        renames={"Season 01/a.mkv": "Season 01/Show - S01E01.mkv"},
    )

    report, stopped = _run(client)

    assert stopped is None
    renames = [
        body
        for method, path, body in fake.log
        if method == "POST" and path == "/command" and body["name"] == "RenameFiles"
    ]
    assert renames == [{"name": "RenameFiles", "seriesId": 1, "files": [1000]}]
    assert fake.series[1]["path"] == "/tv/Show (2011)"
    assert fake.disk["/tv/Show (2011)"] == {"Season 01/Show - S01E01.mkv"}
    assert report["Show 1"]["new_path_name"] == "Show (2011)"
    assert report["Show 1"]["problems"] == []


@pytest.mark.parametrize("down", ["/filesystem", "/series/1/folder"])
def test_a_transient_read_failure_does_not_tag_the_item_as_done(sonarr, down):
    fake, client = sonarr
    fake.add(1, "Show", "Show (2011)")
    fake.down.add(down)

    report, stopped = _run(client, tag_name="renamed")

    assert "this batch wasn't renamed" in stopped
    assert fake.series[1]["path"] == "/tv/Show"
    tagged = fake.series[1]["tags"]
    assert tagged == [], f"stopped by an outage ({stopped}) yet tagged done"


def test_a_case_only_move_that_leaves_files_behind_is_reported(sonarr):
    fake, client = sonarr
    fake.add(
        1, "show (2011)", "Show (2011)", files=("Season 01/a.mkv", "Season 01/b.mkv")
    )
    original = fake._editor

    def leave_one_behind(body):
        result = original(body)
        if body.get("moveFiles"):
            fake.disk["/tv/Show (2011)"].discard("Season 01/b.mkv")
            fake.disk["/tv/show (2011)"] = {"Season 01/b.mkv"}
        return result

    fake._editor = leave_one_behind

    report, stopped = _run(client)

    assert fake.disk["/tv/show (2011)"] == {"Season 01/b.mkv"}
    problems = report["Show 1"]["problems"]
    assert any("left behind" in p for p in problems), problems
    assert stopped


def test_two_items_wanting_one_folder_move_only_the_first(sonarr):
    fake, client = sonarr
    fake.add(1, "Show A", "Show (2011)")
    fake.add(2, "Show B", "Show (2011)")

    report, _ = _run(client)

    assert fake.series[1]["path"] == "/tv/Show (2011)"
    assert fake.series[2]["path"] == "/tv/Show B"
    assert report["Show 2"]["blocked"] == "another item already uses that folder"


def test_swapped_folder_names_are_both_blocked(sonarr):
    fake, client = sonarr
    fake.add(1, "X", "Y")
    fake.add(2, "Y", "X")

    report, _ = _run(client)

    assert fake.series[1]["path"] == "/tv/X"
    assert fake.series[2]["path"] == "/tv/Y"
    assert report["Show 1"]["blocked"] and report["Show 2"]["blocked"]


def _chain(fake):
    fake.add(1, "Show (2011)", "Show A (2011)")
    fake.add(2, "Show B", "Show (2011)")


def test_a_folder_left_in_the_same_batch_stays_taken(sonarr):
    fake, client = sonarr
    _chain(fake)

    report, _ = _run(client)

    assert fake.series[1]["path"] == "/tv/Show A (2011)"
    assert fake.series[2]["path"] == "/tv/Show B"
    assert report["Show 2"]["blocked"] == "another item already uses that folder"


def test_a_later_batch_can_use_a_folder_an_earlier_batch_left(sonarr):
    fake, client = sonarr
    _chain(fake)

    report, stopped = _run(client, enable_batching=True, count=1)

    assert fake.series[1]["path"] == "/tv/Show A (2011)"
    assert fake.series[2]["path"] == "/tv/Show (2011)"
    assert report["Show 2"]["blocked"] is None
    assert stopped is None


def test_an_ignored_item_still_holds_its_folder(sonarr):
    fake, client = sonarr
    fake.add(1, "Show (2011)")
    fake.add(2, "Show B", "Show (2011)")
    fake.tags.append({"id": 1, "label": "skip"})
    fake.series[1]["tags"] = [1]
    # Not on disk, so only the arr's record stands in the way
    del fake.disk["/tv/Show (2011)"]

    report, _ = _run(client, ignore_tags="skip")

    assert "Show 1" not in report
    assert fake.series[2]["path"] == "/tv/Show B"
    assert report["Show 2"]["blocked"] == "another item already uses that folder"


def test_a_folder_the_arr_did_not_move_out_of_stays_taken(sonarr):
    fake, client = sonarr
    _chain(fake)
    original = fake._editor

    def leave_show_one(body):
        if body.get("moveFiles"):
            body = {**body, "seriesIds": [s for s in body["seriesIds"] if s != 1]}
        return original(body)

    fake._editor = leave_show_one

    report, _ = _run(client, enable_batching=True, count=1)

    assert fake.series[1]["path"] == "/tv/Show (2011)"
    assert fake.series[2]["path"] == "/tv/Show B"
    assert report["Show 2"]["blocked"] == "another item already uses that folder"


def test_a_batched_dry_run_gives_a_folder_to_one_item_only(sonarr):
    fake, client = sonarr
    fake.add(1, "Show X", "Show (2011)")
    fake.add(2, "Show Y", "Show (2011)")

    report, _ = _run(client, dry_run=True, enable_batching=True, count=1)

    assert report["Show 1"]["new_path_name"] == "Show (2011)"
    assert report["Show 2"]["new_path_name"] is None
    assert report["Show 2"]["blocked"] == "another item already uses that folder"


def test_verify_read_failure_after_rename_stops_and_flags(sonarr):
    fake, client = sonarr
    fake.add(1, "Show", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    original = fake._post_command

    def then_go_down(body):
        result = original(body)
        if body["name"] == "RenameFiles":
            fake.down.add("/series")
        return result

    fake._post_command = then_go_down

    report, stopped = _run(client)

    assert fake.disk["/tv/Show"] == {"Season 01/b.mkv"}
    assert stopped
    assert report["Show 1"]["problems"] == [
        "its files couldn't be read after the change"
    ]


def test_a_series_deleted_after_its_rename_is_a_problem_not_a_crash(sonarr):
    fake, client = sonarr
    fake.add(1, "One", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    fake.add(2, "Two", renames={"Season 01/a.mkv": "Season 01/c.mkv"})
    original = fake._post_command

    def delete_two(body):
        result = original(body)
        if body["name"] == "RenameFiles":
            fake.gone.add(("/episodefile", "2"))
        return result

    fake._post_command = delete_two

    report, stopped = _run(client)

    assert fake.disk["/tv/One"] == {"Season 01/b.mkv"}
    assert report["Show 1"]["file_info"] == {"Season 01/a.mkv": "Season 01/b.mkv"}
    assert report["Show 2"]["problems"]


def test_a_refresh_that_reverts_a_move_stops_the_run(sonarr):
    fake, client = sonarr
    fake.add(1, "Show", "Show (2011)")
    original = fake._editor

    def stale_refresh_saves_old_path(body):
        result = original(body)
        if body.get("moveFiles"):
            fake.series[1]["path"] = "/tv/Show"
        return result

    fake._editor = stale_refresh_saves_old_path

    report, stopped = _run(client)

    assert fake.disk["/tv/Show (2011)"] == {"Season 01/a.mkv"}
    assert stopped
    assert (
        "its folder wasn't renamed (see the arr's logs)" in report["Show 1"]["problems"]
    )


def test_held_summary_matches_why_a_folder_was_held(sonarr):
    from backend.util.notification_formatting import format_for_discord

    fake, client = sonarr
    fake.add(1, "Show (2011)", "Show (2011) {tvdb-}")

    report, _ = _run(client)
    output = {
        "sonarr": {
            "server_name": "sonarr",
            "data": list(report.values()),
            "stopped": None,
        }
    }
    embeds, _ = format_for_discord(SimpleNamespace(module_name="renameinatorr"), output)
    summary = [f["value"] for e in embeds.values() for f in e if f["name"] == "Summary"]

    assert report["Show 1"]["held"] == "the new name has an empty tvdb id"
    assert "lose" not in summary[0], summary[0]


def test_ignore_tags_keep_an_item_out_of_renames_and_moves(sonarr):
    fake, client = sonarr
    fake.tags.append({"id": 1, "label": "skip"})
    fake.add(1, "Show", "Show (2011)", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    fake.series[1]["tags"] = [1]

    report, _ = _run(client, ignore_tags="skip")

    assert fake.series[1]["path"] == "/tv/Show"
    assert fake.disk["/tv/Show"] == {"Season 01/a.mkv"}
    assert "Show 1" not in report


def test_tag_cycle_reaches_the_next_item_on_the_next_run(sonarr):
    fake, client = sonarr
    fake.add(1, "One", "One (2011)")
    fake.add(2, "Two", "Two (2011)")

    _run(client, tag_name="renamed", count=1)
    report, _ = _run(client, tag_name="renamed", count=1)

    assert list(report) == ["Show 2"]
    assert fake.series[2]["path"] == "/tv/Two (2011)"


def _tags_fail_after_one_read(fake):
    original = fake._get

    def then_down(path, query):
        if path == "/tag":
            fake.down.add("/tag")
        return original(path, query)

    fake._get = then_down


def test_a_rename_is_reported_when_only_the_tags_fail_afterwards(sonarr):
    fake, client = sonarr
    fake.add(1, "Show", "Show (2011)", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    _tags_fail_after_one_read(fake)

    report, stopped = _run(client)

    assert fake.disk["/tv/Show (2011)"] == {"Season 01/b.mkv"}
    assert report["Show 1"]["file_info"] == {"Season 01/a.mkv": "Season 01/b.mkv"}
    assert report["Show 1"]["problems"] == []
    assert stopped is None


def test_a_login_page_after_a_rename_is_reported_as_unread(sonarr):
    fake, client = sonarr
    fake.add(1, "Show", "Show (2011)", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    original = fake._get

    def then_logged_out(path, query):
        if path == "/series" and fake.commands:
            return "<html>login</html>"
        return original(path, query)

    fake._get = then_logged_out

    report, stopped = _run(client)

    assert fake.disk["/tv/Show (2011)"] == {"Season 01/b.mkv"}
    problems = report["Show 1"]["problems"]
    assert problems == ["its files couldn't be read after the change"]
    assert stopped == "some renamed items' files need checking (see their problems)"


@pytest.mark.parametrize(
    "reads_before_it_fails, why",
    [(0, "library couldn't be read"), (1, "ignore tags couldn't be applied")],
)
def test_ignore_tag_holds_when_the_tag_list_is_unreadable(
    sonarr, reads_before_it_fails, why
):
    fake, client = sonarr
    fake.tags.append({"id": 1, "label": "skip"})
    fake.add(1, "Show", "Show (2011)", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    fake.series[1]["tags"] = [1]
    if reads_before_it_fails:
        _tags_fail_after_one_read(fake)
    else:
        fake.down.add("/tag")

    report, stopped = _run(client, ignore_tags="skip")

    assert why in stopped
    path = fake.series[1]["path"]
    files = fake.disk.get("/tv/Show")
    assert path == "/tv/Show", f"ignored item was moved to {path}"
    assert files == {"Season 01/a.mkv"}, f"ignored item's files renamed: {files}"


def test_a_persistently_failing_item_does_not_starve_the_tag_rotation(sonarr):
    fake, client = sonarr
    fake.add(1, "One", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    fake.add(2, "Two", "Two (2011)")
    original = fake._post_command

    def never_rename_one(body):
        if body["name"] == "RenameFiles" and body["seriesId"] == 1:
            body = dict(body, files=[])
        return original(body)

    fake._post_command = never_rename_one

    for _ in range(3):
        report, _ = _run(client, tag_name="renamed", count=1)

    assert report["Show 1"]["problems"]
    path = fake.series[2]["path"]
    assert path == "/tv/Two (2011)", f"after 3 runs item 2 never reached: {path}"


def test_a_cancelled_run_does_not_report_unapplied_renames(sonarr):
    fake, client = sonarr
    fake.add(1, "Show", renames={"Season 01/a.mkv": "Season 01/b.mkv"})
    event = threading.Event()
    original = fake._get

    def cancel_during_prefetch(path, q):
        if path == "/rename":
            event.set()
        return original(path, q)

    fake._get = cancel_during_prefetch

    m = object.__new__(Renameinatorr)
    m._cancel_event = event
    cfg = SimpleNamespace(
        count=0,
        radarr_count=0,
        sonarr_count=0,
        tag_name="",
        ignore_tags="",
        enable_batching=False,
        dry_run=False,
        rename_folders=False,
        refresh_before_rename=False,
    )
    data, _ = m.process_instance(client, "sonarr", cfg, _Silent())

    assert fake.disk["/tv/Show"] == {"Season 01/a.mkv"}
    reported = data[0]["file_info"]
    assert reported == {}, f"report lists renames that never ran: {reported}"


RENAME = {"Season 01/a.mkv": "Season 01/b.mkv"}


def _fail_requests(fake, matches, status, times=None):
    """Answer requests for which `matches(method, path, body)` holds with `status`, `times` times (None: always)."""
    original = fake.request
    left = [times]

    def request(method, endpoint, headers=None, json=None, params=None, timeout=None):
        path = endpoint.split("://", 1)[-1].split("/", 1)[-1]
        path = "/" + path.removeprefix("api/v3/").split("?")[0]
        if matches(method, path, json) and left[0] != 0:
            if left[0] is not None:
                left[0] -= 1
            return _Response(status)
        return original(method, endpoint, headers, json, params, timeout)

    fake.request = request


def test_an_item_the_arr_has_no_folder_name_for_does_not_stall_the_rotation(sonarr):
    fake, client = sonarr
    fake.add(1, "One", "One (2011)", renames=RENAME)
    fake.add(2, "Two", "Two (2011)")
    _fail_requests(fake, lambda m, p, b: p == "/series/1/folder", 404)

    stops = [_run(client, tag_name="renamed", count=1)[1] for _ in range(3)]

    files = fake.disk["/tv/One"]
    two = fake.series[2]["path"]
    assert files == {"Season 01/b.mkv"} and two == "/tv/Two (2011)", (
        f"after 3 runs: item 1 files {files}, item 2 at {two}; stops: {stops}"
    )


@pytest.mark.parametrize(
    "outage",
    [
        lambda m, p, b: p == "/filesystem/mediafiles",
        lambda m, p, b: p == "/episodefile",
    ],
    ids=["mediafiles", "episodefile"],
)
def test_a_transient_snapshot_read_failure_is_retried_next_run(sonarr, outage):
    fake, client = sonarr
    fake.add(1, "One", renames=RENAME)
    fake.add(2, "Two")
    _fail_requests(fake, outage, 503, times=5)

    _, first_stop = _run(client, tag_name="renamed", count=1)
    _run(client, tag_name="renamed", count=1)

    files = fake.disk["/tv/One"]
    assert files == {"Season 01/b.mkv"}, (
        f"a 503 blip (first run stopped={first_stop!r}) left item 1 unrenamed "
        f"and tagged {fake.series[1]['tags']} until the next cycle"
    )


def test_a_failed_rename_request_is_retried_next_run(sonarr):
    fake, client = sonarr
    fake.add(1, "One", renames=RENAME)
    fake.add(2, "Two")
    _fail_requests(
        fake,
        lambda m, p, b: m == "POST" and (b or {}).get("name") == "RenameFiles",
        503,
        times=1,
    )

    _, first_stop = _run(client, tag_name="renamed", count=1)
    _run(client, tag_name="renamed", count=1)

    files = fake.disk["/tv/One"]
    assert files == {"Season 01/b.mkv"}, (
        f"rename POST got 503 (first run stopped={first_stop!r}); item 1 tagged "
        f"{fake.series[1]['tags']} and never retried: {files}"
    )


def test_an_arr_refusing_renames_is_sent_one_rename_request_per_batch(sonarr):
    fake, client = sonarr
    for sid, folder in ((1, "First"), (2, "Second"), (3, "Third")):
        fake.add(sid, folder, renames=RENAME)
    posted = []

    def rename_post(method, path, body):
        if method == "POST" and (body or {}).get("name") == "RenameFiles":
            posted.append(body["seriesId"])
            return True
        return False

    _fail_requests(fake, rename_post, 503)

    report, stopped = _run(client)

    assert posted == [1], f"an arr answering 503 got rename requests for {posted}"
    for title in ("Show 1", "Show 2", "Show 3"):
        assert report[title]["problems"] == [
            "1 file(s) weren't renamed: a rename request to the arr failed"
        ]
    assert stopped == (
        "a rename or move request to the arr failed, so this batch will be tried again"
    )


def test_a_rename_that_failed_before_this_run_does_not_stop_it(sonarr, monkeypatch):
    fake, client = sonarr
    fake.add(1, "One", renames=RENAME)
    fake._command("RenameFiles", status="failed")
    monkeypatch.setattr(arr_mod, "COMMAND_RUN_TIMEOUT_SECONDS", 0)

    report, stopped = _run(client)

    assert stopped is None
    assert fake.disk["/tv/One"] == {"Season 01/b.mkv"}
    assert report["Show 1"]["problems"] == []


def test_a_rename_still_running_from_before_this_run_holds_the_check(
    sonarr, monkeypatch
):
    fake, client = sonarr
    fake.add(1, "One", renames=RENAME)
    fake._command("RenameFiles", status="started")
    monkeypatch.setattr(arr_mod, "COMMAND_RUN_TIMEOUT_SECONDS", 0)

    report, stopped = _run(client)

    assert stopped == "the file renames didn't finish, so this batch wasn't checked"
    assert report["Show 1"]["file_info"] == {}


def test_a_rename_the_arr_fails_is_reported_on_its_own_item(sonarr):
    fake, client = sonarr
    fake.add(1, "One", renames=RENAME)
    fake.add(2, "Two", renames={"Season 01/a.mkv": "Season 01/c.mkv"})
    original = fake._get

    def replace_ones_record_after_its_preview(path, q):
        result = original(path, q)
        if path == "/rename" and str(q.get("seriesId")) == "1":
            fake.records[1] = {1005: "Season 01/a.mkv"}
        return result

    fake._get = replace_ones_record_after_its_preview

    report, stopped = _run(client)

    assert stopped is None
    assert fake.disk["/tv/One"] == {"Season 01/a.mkv"}
    assert fake.disk["/tv/Two"] == {"Season 01/c.mkv"}
    assert report["Show 1"]["problems"] == [
        "1 file(s) weren't renamed (see the arr's logs)"
    ]
    assert report["Show 2"]["file_info"] == {"Season 01/a.mkv": "Season 01/c.mkv"}
    assert report["Show 2"]["problems"] == []


def test_a_transient_folder_name_failure_on_one_item_is_retried_next_run(sonarr):
    fake, client = sonarr
    fake.add(1, "One", "One (2011)")
    fake.add(2, "Two", "Two (2011)")
    fake.add(3, "Three", "Three (2011)")
    _fail_requests(fake, lambda m, p, b: p == "/series/1/folder", 503, times=5)

    _, first_stop = _run(client, tag_name="renamed", count=2)
    _run(client, tag_name="renamed", count=2)

    path = fake.series[1]["path"]
    assert path == "/tv/One (2011)", (
        f"a 503 blip (first run stopped={first_stop!r}) left item 1 at {path}, "
        f"tagged {fake.series[1]['tags']} until the next cycle"
    )


def test_parse_name_reads_the_parser_through_the_real_request_layer(sonarr):
    fake, client = sonarr
    name = "Show 1 - S01E04 - Pilot [HDTV-1080p]-Kitsune.mkv"
    info = {"seasonNumber": 1, "episodeNumbers": [4], "releaseGroup": "Kitsune"}
    fake.parses[name] = info

    parsed = client.parse_name(name, threadsafe=True)
    assert parsed == info
    assert fake.log[-1] == ("GET", "/parse", {"title": name})

    unparsed = client.parse_name("notes.txt")
    assert unparsed == {}

    fake.down.add("/parse")
    failed = client.parse_name(name, threadsafe=True)
    assert failed is None


def test_a_rename_that_changes_the_quality_is_held_through_the_real_client(sonarr):
    fake, client = sonarr
    old = "Season 01/Show 1 - S01E04 - Pilot HDTV-1080p.mkv"
    new = "Season 01/Show 1 - S01E04 - Pilot HDTV-720p.mkv"
    fake.add(1, "Show", files=(old,), renames={old: new})
    # The parser reads file names, so it's asked without the season folder
    fake.parses[posixpath.basename(old)] = _episode("HDTV-1080p")
    fake.parses[posixpath.basename(new)] = _episode("HDTV-720p")

    report, stopped = _run(client, rename_folders=False, hold_changed_files=True)

    assert fake.disk["/tv/Show"] == {old}
    assert report["Show 1"]["held_files"] == {
        old: {"new": new, "changes": ["quality HDTV-1080p -> HDTV-720p"]}
    }
    assert stopped is None


def test_a_parser_that_is_down_stops_the_batch_after_one_check(sonarr):
    fake, client = sonarr
    for sid in (1, 2, 3):
        fake.add(sid, f"Show{sid}", renames={"Season 01/a.mkv": "Season 01/A.mkv"})
    fake.down.add("/parse")

    report, stopped = _run(client, rename_folders=False, hold_changed_files=True)

    assert stopped == "the arr's parser didn't answer, so this batch wasn't renamed"
    asked = {query["title"] for _, path, query in fake.log if path == "/parse"}
    assert asked == {"renameinatorr parser check"}
    assert all(fake.disk[f"/tv/Show{sid}"] == {"Season 01/a.mkv"} for sid in (1, 2, 3))
    assert all(item["file_info"] == {} for item in report.values())
