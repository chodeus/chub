"""Tests for backend/modules/renameinatorr.py — static chunking and config helpers."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.modules.renameinatorr import Renameinatorr
from backend.util.config import InstanceDetail


class StubLogger:
    def __init__(self):
        self.msgs = []

    def debug(self, *a, **kw):
        self.msgs.append(("debug",) + a)

    def info(self, *a, **kw):
        self.msgs.append(("info",) + a)

    def warning(self, *a, **kw):
        self.msgs.append(("warning",) + a)

    def error(self, *a, **kw):
        self.msgs.append(("error",) + a)


# --- get_count_for_instance_type ---


def test_get_count_uses_default_count():
    cfg = SimpleNamespace(count=10, radarr_count=0, sonarr_count=0)
    assert Renameinatorr.get_count_for_instance_type(cfg, "radarr", StubLogger()) == 10


def test_get_count_overridden_by_radarr_count():
    cfg = SimpleNamespace(count=10, radarr_count=50, sonarr_count=0)
    assert Renameinatorr.get_count_for_instance_type(cfg, "radarr", StubLogger()) == 50


def test_get_count_overridden_by_sonarr_count():
    cfg = SimpleNamespace(count=10, radarr_count=0, sonarr_count=25)
    assert Renameinatorr.get_count_for_instance_type(cfg, "sonarr", StubLogger()) == 25


def test_get_count_radarr_override_ignored_for_sonarr():
    cfg = SimpleNamespace(count=10, radarr_count=99, sonarr_count=0)
    assert Renameinatorr.get_count_for_instance_type(cfg, "sonarr", StubLogger()) == 10


# --- get_chunks_for_run ---


def test_get_chunks_evenly_split():
    items = [{"id": i} for i in range(10)]
    chunks = Renameinatorr.get_chunks_for_run(items, 5, StubLogger())
    assert len(chunks) == 2
    assert chunks[0] == items[:5]
    assert chunks[1] == items[5:]


def test_get_chunks_partial_last_chunk():
    items = [{"id": i} for i in range(7)]
    chunks = Renameinatorr.get_chunks_for_run(items, 3, StubLogger())
    assert len(chunks) == 3
    assert len(chunks[-1]) == 1


def test_get_chunks_empty_input():
    chunks = Renameinatorr.get_chunks_for_run([], 5, StubLogger())
    assert chunks == []


def test_get_chunks_size_larger_than_list():
    items = [{"id": 1}, {"id": 2}]
    chunks = Renameinatorr.get_chunks_for_run(items, 100, StubLogger())
    assert len(chunks) == 1
    assert chunks[0] == items


# --- get_untagged_chunks_for_run ---


def test_untagged_chunks_filters_tagged_items():
    items = [
        {"id": 1, "tags": []},
        {"id": 2, "tags": ["renamed"]},
        {"id": 3, "tags": ["other", "more"]},
    ]
    chunks = Renameinatorr.get_untagged_chunks_for_run(
        items, {"renamed"}, 10, False, StubLogger()
    )
    # Only items 1 and 3 are untagged
    assert len(chunks) == 1
    untagged_ids = [item["id"] for item in chunks[0]]
    assert 2 not in untagged_ids
    assert set(untagged_ids) == {1, 3}


def test_untagged_chunks_returns_empty_when_all_tagged():
    items = [
        {"id": 1, "tags": ["Renamed"]},
        {"id": 2, "tags": ["renamed"]},
    ]
    chunks = Renameinatorr.get_untagged_chunks_for_run(
        items, {"renamed"}, 10, False, StubLogger()
    )
    assert chunks == []


def test_untagged_chunks_single_run_mode():
    items = [{"id": i, "tags": []} for i in range(50)]
    # all_in_single_run=True returns a single chunk
    chunks = Renameinatorr.get_untagged_chunks_for_run(
        items, {"renamed"}, 10, True, StubLogger()
    )
    assert len(chunks) == 1
    assert len(chunks[0]) == 50


def test_untagged_chunks_batches_when_size_set():
    items = [{"id": i, "tags": []} for i in range(25)]
    chunks = Renameinatorr.get_untagged_chunks_for_run(
        items, {"renamed"}, 10, False, StubLogger()
    )
    assert len(chunks) == 3
    assert sum(len(c) for c in chunks) == 25


# --- ignore_tags filtering in process_instance ---


class FakeApp:
    instance_name = "radarr_main"
    PREVIEW_FILE_ID = "movieFileId"

    def __init__(self, media, tags):
        self._media = media
        self._tags = tags
        self.created_tags = []
        self.fetched_rename_ids = []

    def get_all_media(self):
        return self._media

    def get_all_tags(self):
        return self._tags

    def create_tag(self, name):
        self.created_tags.append(name)
        return 99

    def get_tag_id_from_name(self, name):
        # The ignore path must never resolve tags through here (it creates
        # missing tags as a side effect).
        self.created_tags.append(name)
        return 99

    def get_rename_list(self, media_id, threadsafe=False):
        self.fetched_rename_ids.append(media_id)
        return []


def _ignore_cfg(ignore_tags):
    return SimpleNamespace(
        count=0,
        radarr_count=0,
        sonarr_count=0,
        tag_name="",
        ignore_tags=ignore_tags,
        enable_batching=False,
        dry_run=True,
        rename_folders=False,
        refresh_before_rename=False,
    )


def _run_process_instance(app, cfg):
    m = object.__new__(Renameinatorr)
    m._cancel_event = None
    m.process_instance(app, "radarr", cfg, StubLogger())


def _item(media_id, tags):
    return {
        "media_id": media_id,
        "tags": tags,
        "title": f"Item {media_id}",
        "year": 2020,
        "path_name": f"Item {media_id}",
    }


def test_ignore_tags_comma_separated_skips_any_match():
    media = [
        _item(1, ["skip-me"]),
        _item(2, ["also-this"]),
        _item(3, ["keep"]),
        _item(4, []),
    ]
    tags = [
        {"id": 1, "label": "skip-me"},
        {"id": 2, "label": "also-this"},
        {"id": 3, "label": "keep"},
    ]
    app = FakeApp(media, tags)
    _run_process_instance(app, _ignore_cfg("skip-me, also-this"))
    # Items 1 and 2 carry an ignore tag; only 3 and 4 are processed.
    assert sorted(app.fetched_rename_ids) == [3, 4]
    assert app.created_tags == []


def test_ignore_tags_single_tag_still_works():
    media = [
        _item(1, ["skip-me"]),
        _item(2, []),
    ]
    tags = [{"id": 1, "label": "skip-me"}]
    app = FakeApp(media, tags)
    _run_process_instance(app, _ignore_cfg("skip-me"))
    assert app.fetched_rename_ids == [2]


def test_ignore_tags_missing_tag_is_not_created():
    media = [_item(1, [])]
    app = FakeApp(media, tags=[])
    _run_process_instance(app, _ignore_cfg("does-not-exist"))
    # Nothing filtered, and crucially the tag was not created in the ARR.
    assert app.fetched_rename_ids == [1]
    assert app.created_tags == []


# --- ignore tags survive the tag-cycle reset ---


class ResetFakeApp:
    """Stub that models the 'all tagged -> clear and re-fetch' reset path:
    remove_tags actually strips the tag from the backing store so the
    subsequent get_all_media() re-fetch reflects the cleared state.
    """

    instance_name = "radarr_main"
    PREVIEW_FILE_ID = "movieFileId"

    def __init__(self, media, tags):
        self._media = media
        self._tags = tags
        self.fetched_rename_ids = []
        self.tagged_ids = []
        self.removed_ids = []

    def get_all_media(self):
        # Fresh copies so the module can't mutate our backing fixtures.
        return deepcopy(self._media)

    def get_all_tags(self):
        return self._tags

    def get_tag_id_from_name(self, name):
        for t in self._tags:
            if t["label"] == name:
                return t["id"]
        return None

    def remove_tags(self, ids, tag_id):
        self.removed_ids.extend(ids)
        label = next(t["label"] for t in self._tags if t["id"] == tag_id)
        for item in self._media:
            if item["media_id"] in ids and label in item["tags"]:
                item["tags"].remove(label)

    def add_tags(self, ids, tag_id):
        self.tagged_ids.extend(ids)

    def rename_files(self, media_id, file_ids):
        return {"id": 1}

    def refresh_items(self, ids):
        return {"id": 1}

    def wait_for_command(self, command_id):
        return True

    def wait_for_command_result(self, command_id, label=""):
        return "completed"

    def get_rename_list(self, media_id, threadsafe=False):
        self.fetched_rename_ids.append(media_id)
        return []


def _reset_cfg(dry_run=False):
    return SimpleNamespace(
        count=0,
        radarr_count=0,
        sonarr_count=0,
        tag_name="renamed",
        ignore_tags="norename",
        enable_batching=False,
        dry_run=dry_run,
        rename_folders=False,
        refresh_before_rename=False,
    )


def test_ignore_tags_survive_tag_cycle_reset():
    # Non-ignored item already tagged 'renamed' (id 50); an ignored item
    # carries 'norename' (id 1) and never the 'renamed' tag. With every
    # non-ignored item tagged, process_instance hits the reset path: it
    # clears tags and re-fetches the whole library. The ignored item must
    # NOT be swept back into processing on that re-fetch.
    tags = [{"id": 50, "label": "renamed"}, {"id": 1, "label": "norename"}]
    media = [_item(1, ["renamed"]), _item(2, ["norename"])]
    app = ResetFakeApp(media, tags)
    _run_process_instance(app, _reset_cfg())
    # The 'norename' item (id 2) is never processed; the cleared item is.
    assert 2 not in app.fetched_rename_ids
    assert app.fetched_rename_ids == [1]
    assert app.removed_ids == [1]


def test_a_dry_run_leaves_the_cycle_tags_alone():
    tags = [{"id": 50, "label": "renamed"}]
    app = ResetFakeApp([_item(1, ["renamed"]), _item(2, ["renamed"])], tags)

    _run_process_instance(app, _reset_cfg(dry_run=True))

    assert app.removed_ids == []
    assert sorted(app.fetched_rename_ids) == [1, 2]


def test_a_dry_run_does_not_create_a_missing_cycle_tag():
    app = FakeApp([_item(1, [])], tags=[])
    cfg = _reset_cfg(dry_run=True)

    _run_process_instance(app, cfg)

    assert app.created_tags == []
    assert app.fetched_rename_ids == [1]


class UnreadFakeApp(ResetFakeApp):
    """Answers each library read in turn: True reads it, False cannot (None)."""

    def __init__(self, media, tags, reads):
        super().__init__(media, tags)
        self.reads = list(reads)

    def get_all_media(self):
        return super().get_all_media() if self.reads.pop(0) else None


@pytest.mark.parametrize(
    "reads, cleared",
    [([False, True], []), ([True, False], [1])],
    ids=["first-read", "re-read-after-the-cycle-reset"],
)
def test_a_library_that_cannot_be_read_stops_the_instance_and_says_why(
    reads, cleared
):
    tags = [{"id": 50, "label": "renamed"}]
    app = UnreadFakeApp([_item(1, ["renamed"])], tags, reads)
    m = object.__new__(Renameinatorr)
    m._cancel_event = None

    result = m.process_instance(app, "radarr", _reset_cfg(), StubLogger())

    assert result == ([], "its library couldn't be read")
    assert (app.removed_ids, app.fetched_rename_ids) == (cleared, [])


@pytest.mark.parametrize(
    "count, batching, sizes",
    [(0, False, [5]), (2, False, [2]), (2, True, [2, 2, 1]), (0, True, [5])],
    ids=["all-at-once", "first-count-only", "every-batch", "default-batch"],
)
def test_a_run_without_a_tag_cycle_chunks_by_count_and_batching(
    count, batching, sizes
):
    items = [_item(i, []) for i in range(5)]

    chunks = Renameinatorr._plain_chunks(items, count, batching, 100, StubLogger())

    assert [len(chunk) for chunk in chunks] == sizes


def test_a_tag_with_id_zero_still_cycles():
    tags = [{"id": 0, "label": "renamed"}]
    app = ResetFakeApp([_item(1, ["renamed"]), _item(2, [])], tags)

    _run_process_instance(app, _reset_cfg())

    assert app.fetched_rename_ids == [2]
    assert app.tagged_ids == [2]


def test_an_item_whose_tag_label_was_not_looked_up_is_still_ignored():
    tags = [{"id": 1, "label": "skip-me"}]
    app = FakeApp([_item(1, ["1"]), _item(2, [])], tags)

    _run_process_instance(app, _ignore_cfg("skip-me"))

    assert app.fetched_rename_ids == [2]


def test_lidarr_count_overrides_count_for_lidarr():
    cfg = SimpleNamespace(count=10, radarr_count=0, sonarr_count=5, lidarr_count=3)

    count = Renameinatorr.get_count_for_instance_type(cfg, "lidarr", StubLogger())

    assert count == 3


def test_an_item_carrying_the_cycle_tag_as_its_id_counts_as_tagged():
    tags = [{"id": 50, "label": "renamed"}]
    app = ResetFakeApp([_item(1, ["50"]), _item(2, [])], tags)

    _run_process_instance(app, _reset_cfg())

    assert app.fetched_rename_ids == [2]


def _reported(title):
    return {
        "title": title,
        "year": 2011,
        "path_name": title,
        "new_path_name": None,
        "file_info": {"a.mkv": "A.mkv"},
        "held": None,
        "blocked": None,
        "problems": [],
    }


class _OutroLogger(StubLogger):
    def log_outro(self):
        self.msgs.append(("outro",))


@pytest.mark.parametrize(
    "data, stopped, reported",
    [
        ([], "its tags couldn't be read", True),
        ([_reported("Show")], None, True),
        ([], None, False),
    ],
)
def test_a_stop_before_any_item_still_reaches_the_report(
    monkeypatch, data, stopped, reported
):
    sent = []

    class _Manager:
        def __init__(self, *_a, **_k):
            pass

        def send_notification(self, output):
            sent.append(output)

    app = SimpleNamespace(connect_status=True, instance_name="Sonarr")
    monkeypatch.setattr(
        "backend.modules.renameinatorr.create_arr_client", lambda *_a: app
    )
    monkeypatch.setattr("backend.modules.renameinatorr.NotificationManager", _Manager)
    monkeypatch.setattr(Renameinatorr, "process_instance", lambda *_a: (data, stopped))
    m = object.__new__(Renameinatorr)
    m._cancel_event = None
    m.logger = _OutroLogger()
    m.config = SimpleNamespace(log_level="info", dry_run=False, instances=["Sonarr"])
    m.full_config = SimpleNamespace(
        instances=SimpleNamespace(
            radarr={}, lidarr={}, sonarr={"Sonarr": InstanceDetail(url="u", api="k")}
        )
    )

    m.run()

    assert bool(sent) is reported
    if reported:
        assert sent[0]["Sonarr"]["stopped"] == stopped


def test_the_log_lists_each_item_and_the_counts():
    logger = StubLogger()
    held = dict(_reported("Held"), file_info={}, held="the new name drops the year")
    quiet = dict(_reported("Quiet"), file_info={})
    output = {
        "sonarr": {
            "server_name": "sonarr",
            "data": [_reported("Show"), held, quiet],
            "stopped": "why",
        }
    }

    Renameinatorr.print_output(output, logger)

    lines = [m[1] for m in logger.msgs]
    assert ("warning", "Stopped on sonarr: why") in [m[:2] for m in logger.msgs]
    assert "Show (2011)" in lines and "Held (2011)" in lines
    assert "Quiet (2011)" not in lines
    assert "\tFolder Held: Held (the new name drops the year)" in lines
    assert "\t\tOriginal: a.mkv\n\t\tNew: A.mkv\n" in lines
    summary = next(line for line in lines if "Rename Summary" in line)
    assert "Total Renamed Items: 1" in summary
    assert "Folder Renames Held: 1" in summary


def test_the_log_lists_held_files_with_what_they_change_and_the_hint():
    logger = StubLogger()
    changes = ["quality HDTV-1080p -> HDTV-720p", "group ASW -> Kitsune"]
    held = dict(
        _reported("Held"),
        file_info={},
        held_files={"a.mkv": {"new": "A.mkv", "changes": changes}},
    )
    output = {"sonarr": {"server_name": "sonarr", "data": [held], "stopped": None}}

    Renameinatorr.print_output(output, logger)

    lines = [m[1] for m in logger.msgs]
    assert "\tFiles Held:" in lines
    assert (
        "\t\tOriginal: a.mkv\n\t\tNew: A.mkv\n"
        "\t\tAlso changes: quality HDTV-1080p -> HDTV-720p; group ASW -> Kitsune\n"
    ) in lines
    summary = next(line for line in lines if "Rename Summary" in line)
    assert "File Renames Held: 1" in summary
    assert (
        "The held file renames change more than the title. If your naming format "
        "changed, they may be fine: turn off Hold Changed Files, and Renameinatorr "
        "renames them when it next reaches them."
    ) in lines


def test_an_error_on_one_instance_still_reports_every_instance(monkeypatch):
    sent = []

    class _Manager:
        def __init__(self, *_a, **_k):
            pass

        def send_notification(self, output):
            sent.append(output)

    apps = {
        "u1": SimpleNamespace(connect_status=True, instance_name="Broken"),
        "u2": SimpleNamespace(connect_status=True, instance_name="Working"),
    }

    def process_instance(_self, app, *_a):
        if app.instance_name == "Broken":
            raise RuntimeError("the API key changed")
        return [_reported("Show")], None

    monkeypatch.setattr(
        "backend.modules.renameinatorr.create_arr_client", lambda url, *_a: apps[url]
    )
    monkeypatch.setattr("backend.modules.renameinatorr.NotificationManager", _Manager)
    monkeypatch.setattr(Renameinatorr, "process_instance", process_instance)
    m = object.__new__(Renameinatorr)
    m._cancel_event = None
    m.logger = _OutroLogger()
    m.config = SimpleNamespace(
        log_level="info", dry_run=False, instances=["Broken", "Working"]
    )
    m.full_config = SimpleNamespace(
        instances=SimpleNamespace(
            radarr={},
            lidarr={},
            sonarr={
                "Broken": InstanceDetail(url="u1", api="k"),
                "Working": InstanceDetail(url="u2", api="k"),
            },
        )
    )

    m.run()

    reason = "an unexpected error (the server log has the details)"
    (output,) = sent
    assert output["Broken"] == {"server_name": "Broken", "data": [], "stopped": reason}
    assert output["Working"]["data"] == [_reported("Show")]
    assert ("warning", f"Stopped on Broken: {reason}") in [
        msg[:2] for msg in m.logger.msgs
    ]
