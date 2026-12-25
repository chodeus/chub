"""Pins the 2026-08-28 Serum investigation.

Two Serum downloads failed to import on 27 Aug and parked in Lidarr's queue.
Upgradinatorr merged the whole queue into its grab report with no time bound, so
those two dead rows were re-announced as "[GRABBED] ... CF Score: 50" on every
run for the next 30 hours, and the albums kept being searched — which grabbed a
second copy of Jupiter and orphaned the first queue row.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.modules.upgradinatorr import Upgradinatorr
from backend.util.arr import classify_queue_row
from backend.util.arr_queue import (
    QUEUE_MAX_PAGES,
    queue_row_age_hours,
    queue_status_messages,
    read_queue,
)
from backend.util.notification_formatting import format_for_discord

from tests.conftest import StubLogger
from tests.test_config import FakeARR, make_upgradinatorr, upgradinatorr_media_item

NOW = datetime(2026, 8, 28, 15, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _queue_row(**overrides):
    row = {
        "downloadId": "abc123",
        "artistId": 1066,
        "albumId": 263398,
        "title": "Serum - Jupiter [WEB] [FLAC Lossless]",
        "customFormatScore": 50,
        "status": "completed",
        "trackedDownloadState": "importFailed",
        "trackedDownloadStatus": "warning",
        "added": _iso(NOW - timedelta(hours=30)),
        "statusMessages": [
            {"title": "One or more tracks were not imported", "messages": []},
            {
                "title": "01 - 01 - Jupiter.flac",
                "messages": [
                    "Album match is not close enough: 75.1% vs 80%",
                    "Has missing tracks",
                ],
            },
        ],
    }
    row.update(overrides)
    return row


def test_import_failed_row_classifies_as_stuck():
    assert classify_queue_row(_queue_row()) == "stuck"


def test_in_flight_row_classifies_as_pending():
    row = _queue_row(
        status="downloading", trackedDownloadState="downloading",
        trackedDownloadStatus="ok",
    )
    assert classify_queue_row(row) == "pending"


def test_finished_row_classifies_as_done():
    row = _queue_row(trackedDownloadState="imported", trackedDownloadStatus="ok")
    assert classify_queue_row(row) == "done"


def test_unknown_state_with_warning_still_classifies_as_stuck():
    """Enum-drift guard: the three *arrs don't share a TrackedDownloadState
    vocabulary, so a completed row flagged warning must not read as pending."""
    row = _queue_row(trackedDownloadState="somethingNewInV6")
    assert classify_queue_row(row) == "stuck"


def test_status_messages_flatten_and_dedupe():
    row = _queue_row(
        statusMessages=[
            {"title": "a.flac", "messages": ["Has missing tracks"]},
            {"title": "b.flac", "messages": ["Has missing tracks"]},
            {"title": "Bare title", "messages": []},
        ]
    )
    assert queue_status_messages(row) == [
        "Has missing tracks",
        "Bare title",
    ]


@pytest.mark.parametrize("what", ["Episode file", "Movie file", "Album"])
def test_already_imported_shows_once_for_files_imported_seconds_apart(what):
    row = _queue_row(
        statusMessages=[
            {"title": "e1.mkv", "messages": [f"{what} already imported at 12/12/2026 4:47:02 AM"]},
            {"title": "e2.mkv", "messages": [f"{what} already imported at 12/12/2026 4:47:03 AM"]},
            {"title": "e3.mkv", "messages": ["Not an upgrade for existing file(s)"]},
        ]
    )
    assert queue_status_messages(row) == [
        f"{what} already imported",
        "Not an upgrade for existing file(s)",
    ]


def test_unparseable_added_is_unknown_not_old():
    assert queue_row_age_hours({"added": "not-a-date"}, NOW) is None
    assert queue_row_age_hours({}, NOW) is None


def test_age_is_computed_from_added():
    age = queue_row_age_hours(_queue_row(), NOW)
    assert age == 30.0


def test_blocked_keys_cover_each_arr_id_shape():
    lidarr = Upgradinatorr._queue_record_keys(_queue_row(), "lidarr")
    assert lidarr == [("album", 263398)]

    radarr = Upgradinatorr._queue_record_keys({"movieId": 7}, "radarr")
    assert radarr == [("movie", 7)]

    # Sonarr v5 returns a list; v3/v4 return the scalar. Both must work.
    assert Upgradinatorr._queue_record_keys(
        {"seriesId": 12, "seasonNumbers": [3, 4]}, "sonarr"
    ) == [("season", 12, 3), ("season", 12, 4)]
    assert Upgradinatorr._queue_record_keys(
        {"seriesId": 12, "seasonNumber": 3}, "sonarr"
    ) == [("season", 12, 3)]


def test_blocked_keys_fail_open_when_season_is_unknown():
    """Blocking on incomplete data would stall the rotation silently — worse
    than the duplicate grab the guard exists to prevent."""
    assert Upgradinatorr._queue_record_keys({"seriesId": 12}, "sonarr") == []
    assert Upgradinatorr._queue_record_keys({}, "lidarr") == []


class _StaleQueueARR(FakeARR):
    """A Radarr whose queue holds one import that failed 30 hours ago — the
    shape that produced the phantom '[GRABBED]' lines."""

    def __init__(self, media_batches, added_hours_ago=30):
        super().__init__(media_batches)
        self.added_hours_ago = added_hours_ago
        self.queue_reads = 0

    def get_queue(self, page=1, page_size=200):
        self.queue_reads += 1
        # Relative to the real clock: process_instance stamps its run start with
        # datetime.now(), so a fixed date here would drift as the day passes.
        added = datetime.now(timezone.utc) - timedelta(hours=self.added_hours_ago)
        return {
            "records": [
                _queue_row(
                    downloadId="download-7",
                    movieId=7,
                    albumId=None,
                    title="Movie.2024.1080p.WEB-DL",
                    customFormatScore=7777,
                    added=_iso(added),
                )
            ]
        }


def _settings(**overrides):
    base = dict(
        count=10,
        tag_name="checked",
        ignore_tag="ignore",
        unattended=False,
        season_monitored_threshold=0,
        search_mode="upgrade",
        queue_block_hours=0,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_stale_queue_row_is_not_reported_as_a_grab():
    module = make_upgradinatorr(dry_run=False)
    app = _StaleQueueARR([[upgradinatorr_media_item([])]])

    result = module.process_instance("radarr", _settings(), app)

    item = result["data"][0]
    assert item["grabs"] == [], "a 30h-old queue row is not a grab from this run"
    stuck = [e for e in item["queue_imports"] if e["state"] == "stuck"]
    assert [e["download"] for e in stuck] == ["Movie.2024.1080p.WEB-DL"]
    assert stuck[0]["age_hours"] == pytest.approx(30, abs=0.1)
    assert "Has missing tracks" in stuck[0]["messages"]


def test_queue_row_added_during_the_run_still_counts_as_a_grab():
    module = make_upgradinatorr(dry_run=False)
    # Negative age = queued a moment ago, i.e. by this very run.
    app = _StaleQueueARR([[upgradinatorr_media_item([])]], added_hours_ago=-1)

    result = module.process_instance("radarr", _settings(), app)

    assert [(g["download"], g["score"]) for g in result["data"][0]["grabs"]] == [
        ("Movie.2024.1080p.WEB-DL", 7777)
    ]
    assert result["data"][0]["queue_imports"] == []


def test_queue_block_skips_the_search_but_still_reports_the_download():
    """The skipped item must stay visible — silently dropping it from the report
    defeats the point of surfacing downloads that never imported."""
    module = make_upgradinatorr(dry_run=False)
    app = _StaleQueueARR([[upgradinatorr_media_item([])]], added_hours_ago=5)

    result = module.process_instance("radarr", _settings(queue_block_hours=72), app)

    assert app.search_calls == [], "already downloaded — must not grab a second copy"
    assert result is not None, "a blocked-only run still has something to report"
    entry = result["data"][0]
    assert entry["grabs"] == []
    assert [q["download"] for q in entry["queue_imports"]] == [
        "Movie.2024.1080p.WEB-DL"
    ]


def test_blocked_media_does_not_trigger_the_unattended_tag_reset():
    """An empty candidate list caused by the queue guard is deferred work, not a
    finished rotation — the unattended reset would strip every checked tag."""
    module = make_upgradinatorr(dry_run=False)
    app = _StaleQueueARR([[upgradinatorr_media_item([])]], added_hours_ago=5)

    module.process_instance(
        "radarr", _settings(queue_block_hours=72, unattended=True), app
    )

    assert app.remove_calls == [], "blocked != rotation complete"
    assert app.search_calls == []


class _BadQueueARR(FakeARR):
    """An *arr whose queue endpoint returns something that is not a dict."""

    def __init__(self, media_batches, payload):
        super().__init__(media_batches)
        self.payload = payload

    def get_queue(self, page=1, page_size=200):
        return self.payload


@pytest.mark.parametrize("payload", ["<html>error</html>", [{"a": 1}], 42])
def test_non_dict_queue_response_fails_open_instead_of_crashing(payload):
    module = make_upgradinatorr(dry_run=False)
    app = _BadQueueARR([[upgradinatorr_media_item([])]], payload)

    result = module.process_instance("radarr", _settings(queue_block_hours=72), app)

    assert app.search_calls == [7], "unreadable queue must not block searching"
    assert result is not None


def test_queue_block_expires_so_a_dead_row_cannot_block_forever():
    module = make_upgradinatorr(dry_run=False)
    app = _StaleQueueARR([[upgradinatorr_media_item([])]], added_hours_ago=100)

    module.process_instance("radarr", _settings(queue_block_hours=72), app)

    assert app.search_calls == [7]


def test_notification_splits_upgraded_and_acquired_from_stuck():
    output = {
        "radarr": {
            "server_name": "Radarr",
            "instance_type": "radarr",
            "completed": [
                {
                    "media_id": 7,
                    "title": "Serum",
                    "year": None,
                    "download": "Serum - Jupiter (2019) [single]",
                    "score": 50,
                    "previous_score": 25,
                    "replaced": True,
                },
                {
                    "media_id": 9,
                    "title": "ShockOne",
                    "year": 2016,
                    "download": "ShockOne - In This Light EP (2016) [FLAC] [WEB]",
                    "score": 50,
                    "previous_score": None,
                    "quality": "FLAC",
                    "previous_quality": None,
                    "replaced": False,
                },
            ],
            "data": [
                {
                    "title": "Serum",
                    "year": None,
                    "grabs": [
                        {
                            "download_id": "dl-1",
                            "download": "Serum - Jupiter (2019) [single]",
                            "score": 50,
                        }
                    ],
                    "queue_imports": [
                        {
                            "state": "stuck",
                            "download": "Serum - Jupiter [WEB] [FLAC Lossless]",
                            "torrent_custom_format_score": 50,
                            "age_hours": 30.0,
                            "messages": ["Album match is not close enough: 75.1% vs 80%"],
                        }
                    ],
                }
            ],
        }
    }

    parts, ok = format_for_discord(
        SimpleNamespace(module_name="upgradinatorr"), output
    )
    assert ok is True
    rendered = [(f["name"], f["value"]) for part in parts for f in part["fields"]]
    names = [name for name, _ in rendered]
    body = "\n".join(value for _, value in rendered)

    assert names[0] == "Import stuck (1 movie)"
    # A completed import is what the run has to show for itself — it stays,
    # whether it replaced a file or filled an empty slot.
    assert "Serum — upgraded" in names
    assert "ShockOne (2016) — acquired" in names
    assert r"Release: Serum - Jupiter (2019) \[single\]" in body
    assert "- Score: 25\n+ Score: 50" in body
    # A first acquisition replaced nothing: no outgoing side at all.
    assert "```diff\n+ FLAC\n+ Score: 50\n```" in body
    assert "None" not in body
    # A stuck row names the item and the *arr's reason, never the queued release.
    assert "• Serum: Album match is not close enough: 75.1% vs 80%" in body
    # Escaping can't hide a leak: the bracket-free words are checked.
    assert "FLAC Lossless" not in body


@pytest.mark.parametrize("bad", [1, "oops", {"a": 1}])
def test_malformed_status_messages_do_not_raise(bad):
    """read_queue validates only the top-level records, so a junk
    statusMessages value would otherwise abort the whole instance run."""
    assert queue_status_messages(_queue_row(statusMessages=bad)) == []


@pytest.mark.parametrize("bad", [1, "oops"])
def test_malformed_inner_messages_do_not_raise(bad):
    row = _queue_row(statusMessages=[{"title": "a.flac", "messages": bad}])
    assert queue_status_messages(row) == ["a.flac"]


def test_blocked_rows_are_deduplicated_by_download_title():
    """Two queue rows can share a title (a re-grab, or two files of one track);
    the report must not list it twice."""
    out = {"data": []}
    row = {"state": "stuck", "download": "Dupe", "torrent_custom_format_score": 1,
           "age_hours": 5.0, "messages": []}
    Upgradinatorr._append_blocked_rows(
        out, {7: [dict(row), dict(row)]}, [{"media_id": 7, "title": "M", "year": 2024}]
    )
    assert [q["download"] for q in out["data"][0]["queue_imports"]] == ["Dupe"]


def test_dry_run_still_reports_blocked_downloads():
    """A dry run previews what would happen; silently omitting the items the
    queue guard skips makes the preview lie about the run."""
    module = make_upgradinatorr(dry_run=True)
    app = _StaleQueueARR([[upgradinatorr_media_item([])]], added_hours_ago=5)

    result = module.process_instance("radarr", _settings(queue_block_hours=72), app)

    assert app.search_calls == []
    assert [q["download"] for q in result["data"][0]["queue_imports"]] == [
        "Movie.2024.1080p.WEB-DL"
    ]


@pytest.mark.parametrize("bad", [1, "oops", {"a": 1}, None])
def test_as_list_guards_truthy_scalars(bad):
    """`x or []` raises TypeError on a truthy scalar; as_list is the one owner
    of that guard across every *arr response parser."""
    from backend.util.helper import as_list

    assert as_list(bad) == []
    assert as_list([1, 2]) == [1, 2]


@pytest.mark.parametrize("scalar", [3, "3"])
def test_scalar_season_numbers_fails_open(scalar):
    """A scalar seasonNumbers must not raise — that would abort Sonarr queue
    processing rather than leave the series searchable."""
    row = {"seriesId": 12, "seasonNumbers": scalar}
    assert Upgradinatorr._queue_record_keys(row, "sonarr") == []


class _PagedQueueARR(FakeARR):
    """A queue larger than one page. Rows past the first page must still
    suppress, or they get a duplicate search."""

    PAGE = 200

    def __init__(self, media_batches, total):
        super().__init__(media_batches)
        self.total = total
        self.pages_requested = []

    def get_queue(self, page=1, page_size=200):
        self.pages_requested.append(page)
        start = (page - 1) * page_size
        end = min(start + page_size, self.total)
        added = _iso(datetime.now(timezone.utc) - timedelta(hours=5))
        return {
            "records": [
                _queue_row(downloadId=f"d{i}", movieId=7, albumId=None,
                           title=f"Movie.{i}", added=added)
                for i in range(start, max(start, end))
            ]
        }


def test_queue_pagination_covers_rows_past_the_first_page():
    module = make_upgradinatorr(dry_run=False)
    app = _PagedQueueARR([[upgradinatorr_media_item([])]], total=250)

    records = read_queue(app, module.logger)

    assert len(records) == 250
    assert app.pages_requested[:2] == [1, 2]
    assert records[249]["title"] == "Movie.249"


class _FlakyPagedQueueARR(FakeARR):
    """Page 1 is full, page 2 fails. A partial read must not be used for
    suppression — rows past it would be searched again."""

    def __init__(self, media_batches, page2):
        super().__init__(media_batches)
        self.page2 = page2

    def get_queue(self, page=1, page_size=200):
        if page == 1:
            added = _iso(datetime.now(timezone.utc) - timedelta(hours=5))
            return {
                "records": [
                    _queue_row(downloadId=f"d{i}", movieId=7, albumId=None,
                               title=f"Movie.{i}", added=added)
                    for i in range(page_size)
                ]
            }
        return self.page2


@pytest.mark.parametrize("page2", [None, [], "", 0])
def test_failed_later_page_discards_the_partial_queue_read(page2):
    module = make_upgradinatorr(dry_run=False)
    app = _FlakyPagedQueueARR([[upgradinatorr_media_item([])]], page2)

    records = read_queue(app, module.logger)

    assert records is None


def test_genuine_empty_later_page_ends_pagination():
    """A real *arr returns {"records": []} past the end — that is the terminator,
    unlike a failed page."""
    module = make_upgradinatorr(dry_run=False)
    app = _FlakyPagedQueueARR([[upgradinatorr_media_item([])]], {"records": []})

    records = read_queue(app, module.logger)
    assert records is not None and len(records) == 200


@pytest.mark.parametrize("total", [0, 199, 200, 201, 400])
def test_a_queue_that_fills_its_last_page_is_read_once(total):
    """Asked for a page past the end, the *arrs answer with the last one and its number."""
    rows = [{"id": i} for i in range(total)]

    def get_queue(page, page_size):
        records = rows[(page - 1) * page_size : page * page_size]
        if not records and page > 1:
            page = max(total // page_size, 1)
            records = rows[(page - 1) * page_size : page * page_size]
        return {"page": page, "pageSize": page_size, "totalRecords": total, "records": records}

    app = SimpleNamespace(instance_name="Radarr", get_queue=get_queue)

    records = read_queue(app, StubLogger())

    assert records == rows


@pytest.mark.parametrize(
    "state", ["failedPending", "downloadFailedPending"]
)
def test_failed_pending_states_classify_as_stuck(state):
    """These are failures en route to Failed, not work in progress — labelling
    them 'awaiting import' tells the user it is still progressing."""
    row = _queue_row(trackedDownloadState=state, trackedDownloadStatus="ok",
                     status="downloading")
    assert classify_queue_row(row) == "stuck"


@pytest.mark.parametrize(
    "stored,expected",
    [
        # unusable -> default, never 0 (0 would silently disable the guard)
        (None, 72), ("", 72), ("   ", 72), ("abc", 72), ({}, 72),
        (-1, 72), ("-5", 72), (0.5, 72), (False, 72), (True, 72),
        # explicit opt-out and real values survive
        (0, 0), ("0", 0), (24, 24), ("24", 24), (24.0, 24),
    ],
)
def test_queue_block_hours_falls_back_without_disabling_the_guard(stored, expected):
    """Only an explicit 0 opts out. A null or blank value reaching `or 0` would
    silently disable queue blocking."""
    module = make_upgradinatorr(dry_run=False)
    assert module._queue_block_hours(SimpleNamespace(queue_block_hours=stored)) == expected


def test_queue_block_hours_defaults_when_absent():
    module = make_upgradinatorr(dry_run=False)
    assert module._queue_block_hours(SimpleNamespace()) == 72


def test_page_cap_discards_the_partial_queue_read():
    """Hitting the page cap is the same situation as a failed page — a partial
    snapshot suppresses only what was read and re-searches the rest."""
    module = make_upgradinatorr(dry_run=False)

    class _EndlessQueueARR(FakeARR):
        def __init__(self):
            super().__init__([[upgradinatorr_media_item([])]])
            self.pages = 0

        def get_queue(self, page=1, page_size=200):
            self.pages += 1
            added = _iso(datetime.now(timezone.utc) - timedelta(hours=5))
            return {
                "records": [
                    _queue_row(downloadId=f"p{page}-{i}", movieId=7, albumId=None,
                               title=f"M.{page}.{i}", added=added)
                    for i in range(page_size)
                ]
            }

    app = _EndlessQueueARR()
    records = read_queue(app, module.logger)

    assert records is None
    assert app.pages == QUEUE_MAX_PAGES


class _UnreadSonarr(FakeARR):
    """A Sonarr that connects but cannot read its library (None)."""

    instance_name = "sonarr_unread"
    instance_type = "Sonarr"


def test_an_unread_library_is_not_a_finished_rotation():
    """An unread library keeps its recorded season progress."""
    from backend.util.database import ChubDB

    with ChubDB(logger=StubLogger()) as db:
        db.upgradinatorr_progress.record_processed_child("sonarr_unread", 11, "1")
    module = make_upgradinatorr(dry_run=False)
    module.logger = StubLogger()
    app = _UnreadSonarr([None])

    module.process_instance("sonarr", _settings(unattended=True), app)

    with ChubDB(logger=StubLogger()) as db:
        kept = db.upgradinatorr_progress.get_processed_children("sonarr_unread", 11)
    assert (app.remove_calls, app.search_calls, kept) == ([], [], {"1"})
    assert (
        "Could not read sonarr_unread's library; aborting this Upgradinatorr profile."
        in module.logger.messages["warning"]
    )


def test_a_wanted_series_whose_episodes_cannot_be_read_is_an_unread_library(
    monkeypatch,
):
    """A wanted series whose episodes fail to load makes the library unread."""
    from backend.util.arr import SonarrClient
    from tests.test_arr_library_read import SERIES, library_client

    wanted = {"records": [{"seasonNumber": 1, "series": dict(SERIES)}]}
    app = library_client(
        monkeypatch,
        SonarrClient,
        {"wanted/missing": (200, wanted), "tag": (200, []), "episode": (500, {})},
    )
    app.instance_name = "sonarr_main"
    module = make_upgradinatorr(dry_run=False)
    module.logger = StubLogger()

    gathered = module._gather_media(app, "sonarr", "missing", 0)

    assert gathered is None
    assert (
        "Could not read sonarr_main's library; aborting this Upgradinatorr profile."
        in module.logger.messages["warning"]
    )


@pytest.mark.parametrize(
    "client_name, record",
    [
        ("RadarrClient", {"id": 5, "title": "Arrival", "path": "/m/Arrival"}),
        ("SonarrClient", {"seasonNumber": 1, "series": {"id": 5, "title": "Bluey"}}),
        ("LidarrClient", {"id": 9, "artist": {"id": 5, "artistName": "Low"}}),
    ],
)
def test_wanted_items_whose_tags_cannot_be_read_are_an_unread_library(
    monkeypatch, client_name, record
):
    """Without tag names, the ignore tag would not hold an item back from a search."""
    from backend.util import arr
    from tests.test_arr_library_read import library_client

    answers = {
        "wanted/missing": (200, {"records": [record]}),
        "tag": (500, {"message": "database is locked"}),
        "episode": (200, []),
    }
    app = library_client(monkeypatch, getattr(arr, client_name), answers)
    kind = app.instance_name = client_name.removesuffix("Client").lower()
    module = make_upgradinatorr(dry_run=False)
    module.logger = StubLogger()

    gathered = module._gather_media(app, kind, "missing", 0)

    assert gathered is None
    assert (
        f"Could not read {kind}'s library; aborting this Upgradinatorr profile."
        in module.logger.messages["warning"]
    )


def test_wanted_episodes_become_their_series_with_only_wanted_seasons_monitored(
    monkeypatch,
):
    from backend.util.arr import SonarrClient
    from tests.test_arr_library_read import SERIES, library_client

    seasons = [{"seasonNumber": n, "monitored": True} for n in (1, 2)]
    series = dict(SERIES, seasons=seasons)
    wanted = {
        "records": [
            {"seasonNumber": 1, "series": series},
            {"seasonNumber": 1, "series": {"title": "No id"}},
        ]
    }
    episodes = [{"id": 1, "seasonNumber": 1}, {"id": 2, "seasonNumber": 2}]
    app = library_client(
        monkeypatch,
        SonarrClient,
        {"wanted/missing": (200, wanted), "tag": (200, []), "episode": (200, episodes)},
    )
    module = make_upgradinatorr(dry_run=False)

    [show] = module._gather_media(app, "sonarr", "missing", 0)[0]

    assert [
        (s["season_number"], s["monitored"], len(s["episode_data"]))
        for s in show["seasons"]
    ] == [(1, True, 1), (2, False, 1)]
