"""Tests for backend/modules/labelarr.py — tag/label parsing and instance map building."""

from types import SimpleNamespace

import pytest


import backend.modules.labelarr as labelarr_mod
from backend.util.config import (
    ChubConfig,
    InstanceDetail,
    InstancesConfig,
    LabelarrMapping,
    LabelarrPlexInstance,
)
from tests.conftest import discord_text


def make_module(config=None, full_config=None):
    m = object.__new__(labelarr_mod.Labelarr)
    m._cancel_event = None
    m.config = config or SimpleNamespace(mappings=[], dry_run=False)
    m.full_config = full_config or ChubConfig()
    return m


# --- _parse_tags / _parse_labels ---


def test_parse_tags_list_form():
    m = make_module()
    assert m._parse_tags(["a", "b"]) == ["a", "b"]


def test_parse_tags_filters_non_strings():
    m = make_module()
    assert m._parse_tags(["a", 1, "b", None]) == ["a", "b"]


def test_parse_tags_json_string():
    m = make_module()
    assert m._parse_tags('["x", "y"]') == ["x", "y"]


# --- LabelarrMapping.labels coercion (str | list -> list) + enabled default ---


def test_mapping_labels_coerces_comma_string():
    # Legacy configs stored labels as a comma-separated string.
    m = LabelarrMapping(app_instance="radarr", labels="4k, remux")
    assert m.labels == ["4k", "remux"]


def test_mapping_labels_keeps_list_and_strips_blanks():
    m = LabelarrMapping(labels=["a", " b ", "", "c"])
    assert m.labels == ["a", "b", "c"]


def test_mapping_labels_empty_string_is_empty_list():
    assert LabelarrMapping(labels="").labels == []


def test_mapping_enabled_defaults_true():
    assert LabelarrMapping().enabled is True


def test_parse_tags_invalid_json_returns_empty():
    m = make_module()
    assert m._parse_tags("not-json") == []


def test_parse_tags_other_types_return_empty():
    m = make_module()
    assert m._parse_tags(None) == []
    assert m._parse_tags(123) == []


def test_parse_tags_json_not_a_list_returns_empty():
    m = make_module()
    assert m._parse_tags('{"x": "y"}') == []


def test_parse_labels_delegates_to_tags():
    m = make_module()
    assert m._parse_labels(["a", "b"]) == ["a", "b"]


# --- _build_instance_map ---


def test_build_instance_map_arr_plus_plex():
    mappings = [
        LabelarrMapping(
            app_instance="radarr_main",
            plex_instances=[
                LabelarrPlexInstance(
                    instance="plex_main", library_names=["Movies", "Anime"]
                )
            ],
        )
    ]
    m = make_module(config=SimpleNamespace(mappings=mappings))
    result = m._build_instance_map()
    assert result["arrs"] == ["radarr_main"]
    assert result["plex"] == {"plex_main": ["Anime", "Movies"]}  # sorted


def test_build_instance_map_deduplicates_libraries():
    mappings = [
        LabelarrMapping(
            app_instance="radarr_main",
            plex_instances=[
                LabelarrPlexInstance(instance="plex_main", library_names=["X"]),
                LabelarrPlexInstance(instance="plex_main", library_names=["X", "Y"]),
            ],
        )
    ]
    m = make_module(config=SimpleNamespace(mappings=mappings))
    result = m._build_instance_map()
    assert result["plex"]["plex_main"] == ["X", "Y"]


def test_build_instance_map_empty_when_no_mappings():
    m = make_module(config=SimpleNamespace(mappings=[]))
    assert m._build_instance_map() == {}


def test_build_instance_map_skips_empty_plex_instance_name():
    mappings = [
        LabelarrMapping(
            app_instance="radarr_main",
            plex_instances=[LabelarrPlexInstance(instance="", library_names=["X"])],
        )
    ]
    m = make_module(config=SimpleNamespace(mappings=mappings))
    result = m._build_instance_map()
    assert "plex" not in result
    assert result["arrs"] == ["radarr_main"]


def test_build_instance_map_handles_dict_plex_entry():
    """plex_instances entries can also be dicts (unhydrated config)."""
    mappings = [
        SimpleNamespace(
            app_instance="radarr_main",
            plex_instances=[{"instance": "plex_main", "library_names": ["Movies"]}],
        )
    ]
    m = make_module(config=SimpleNamespace(mappings=mappings))
    result = m._build_instance_map()
    assert result["plex"]["plex_main"] == ["Movies"]


# --- run() / labelarr_sync_adhoc() instance validation and managed tag set ---


class _RecordingLogger:
    def __init__(self):
        self.warnings = []
        self.errors = []

    def info(self, *args, **kwargs):
        pass

    def debug(self, *args, **kwargs):
        pass

    def warning(self, msg, *args, **kwargs):
        self.warnings.append(str(msg))

    def error(self, msg, *args, **kwargs):
        self.errors.append(str(msg))

    def log_outro(self):
        pass

    def get_adapter(self, name):
        return self


class _FakeTable:
    def __init__(self, rows=None):
        self._rows = {r["id"]: r for r in (rows or [])}

    def get_by_id(self, row_id):
        return self._rows.get(row_id)

    def get_all(self):
        return list(self._rows.values())

    def get_by_instance(self, name):
        return [r for r in self._rows.values() if r.get("instance_name") == name]

    def get_by_instance_and_library(self, instance, library):
        return []

    def upsert(self, *args, **kwargs):
        pass


def _film_row(**fields):
    """A Radarr film's media_cache row."""
    row = {"id": 1, "asset_type": "movie", "source": "radarr", "tags": ["kids"]}
    return {**row, "instance_name": "radarr_main", "season_number": None, **fields}


class _FakeDB:
    def __init__(self, media_rows=None, plex_rows=None):
        self.media = _FakeTable(media_rows)
        self.plex = _FakeTable(plex_rows)

    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeConnector:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def update_arr_database(self):
        pass

    def update_media_plex_mappings(self):
        pass


def test_run_skips_unconfigured_plex_instance(monkeypatch):
    """A mapping referencing a missing Plex instance is skipped with a warning,
    not a KeyError that aborts the whole run."""
    import backend.util.plex_refresh as plex_refresh_mod

    mappings = [
        LabelarrMapping(
            app_instance="radarr_main",
            labels=["kids"],
            plex_instances=[
                LabelarrPlexInstance(instance="ghost", library_names=["Movies"])
            ],
        )
    ]
    m = make_module(
        config=SimpleNamespace(mappings=mappings, dry_run=False, log_level="info"),
        full_config=ChubConfig(
            instances=InstancesConfig(
                radarr={"radarr_main": InstanceDetail(url="http://r", api="k")}, plex={}
            )
        ),
    )
    m.logger = _RecordingLogger()

    monkeypatch.setattr(labelarr_mod, "ChubDB", _FakeDB(media_rows=[_film_row()]))
    monkeypatch.setattr(labelarr_mod, "Connector", _FakeConnector)
    monkeypatch.setattr(
        plex_refresh_mod, "refresh_plex_cache_if_stale", lambda *a, **k: None
    )

    m.run()

    assert any("ghost" in w for w in m.logger.warnings)
    assert m.logger.errors == []


def test_a_failed_label_write_raises_and_leaves_the_cache_alone():
    m = make_module(config=SimpleNamespace(mappings=[], dry_run=False, log_level="info"))
    m.logger = _RecordingLogger()
    db = _FakeDB(
        media_rows=[_film_row(plex_mapping_id=7)],
        plex_rows=[{"id": 7, "title": "Movie", "asset_type": "movie", "labels": []}],
    )
    db.plex.upsert = lambda *a, **k: pytest.fail("a failed write must not be cached")

    class _FailingClient:
        def batch_update_labels(self, *a, **k):
            raise LookupError("gone")

    with pytest.raises(LookupError):
        m.sync_to_plex(
            plex_client=_FailingClient(),
            plex_item=db.plex.get_by_id(7),
            labels_lower={"kids": "kids"},
            db=db,
            sources={},
        )


def test_run_skips_an_item_whose_label_write_fails(monkeypatch):
    import backend.util.plex_refresh as plex_refresh_mod

    mappings = [
        LabelarrMapping(
            app_instance="radarr_main",
            labels=["kids"],
            plex_instances=[
                LabelarrPlexInstance(instance="plex_main", library_names=["Films"])
            ],
        )
    ]
    m = make_module(
        config=SimpleNamespace(mappings=mappings, dry_run=False, log_level="info"),
        full_config=ChubConfig(
            instances=InstancesConfig(
                radarr={"radarr_main": InstanceDetail(url="http://r", api="k")},
                plex={"plex_main": InstanceDetail(url="http://p", api="k")},
            )
        ),
    )
    m.logger = _RecordingLogger()
    db = _FakeDB(media_rows=[_film_row()])
    rows = [
        {"id": 1, "plex_id": "1", "title": "First", "asset_type": "movie"},
        {"id": 2, "plex_id": "2", "title": "Second", "asset_type": "movie"},
    ]
    db.plex.get_by_instance_and_library = lambda instance, library: rows
    monkeypatch.setattr(labelarr_mod, "ChubDB", db)
    monkeypatch.setattr(labelarr_mod, "Connector", _FakeConnector)
    monkeypatch.setattr(labelarr_mod, "PlexClient", _LivePlexClient)
    monkeypatch.setattr(
        plex_refresh_mod, "refresh_plex_cache_if_stale", lambda *a, **k: None
    )
    sent = []
    monkeypatch.setattr(
        labelarr_mod,
        "NotificationManager",
        lambda *a, **k: SimpleNamespace(send_notification=sent.append),
    )
    m.handle_messages = lambda output: None

    def fake_sync(plex_item, **kwargs):
        if plex_item["id"] == 1:
            raise LookupError("'First' is no longer in Plex")
        return {"title": plex_item["title"], "year": None, "add_remove": {"kids": "add"}}

    m.sync_to_plex = fake_sync

    m.run()

    assert sent == [[
        {"add_remove": {}, "failed": True},
        {"title": "Second", "year": None, "add_remove": {"kids": "add"}},
    ]]
    assert any("First" in e for e in m.logger.errors)


def _adhoc_module(plex_instances):
    media_row = {
        "id": 1,
        "title": "Movie",
        "tags": ["existing", "unrelated"],
        "arr_id": None,
        "asset_type": "movie",
        "instance_name": "radarr_main",
        "source": "radarr",
        "plex_mapping_id": 7,
    }
    plex_row = {"id": 7, "instance_name": "plex_main", "asset_type": "movie"}
    m = make_module(
        config=SimpleNamespace(mappings=[], dry_run=False, log_level="info"),
        full_config=ChubConfig(instances=InstancesConfig(plex=plex_instances)),
    )
    m.logger = _RecordingLogger()
    return m, _FakeDB(media_rows=[media_row], plex_rows=[plex_row])


def test_adhoc_sync_unknown_plex_instance_returns_error(monkeypatch):

    m, db = _adhoc_module(plex_instances={})
    monkeypatch.setattr(labelarr_mod, "ChubDB", db)

    result = m.labelarr_sync_adhoc(
        source_instance="radarr_main",
        media_cache_id=1,
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="ghost",
        plex_mapping_id=7,
    )

    assert result["success"] is False
    assert result["error_code"] == "PLEX_INSTANCE_NOT_FOUND"


def test_adhoc_sync_manages_only_tag_action_tags(monkeypatch):
    """labels_lower passed to sync_to_plex must contain only the tags named in
    tag_actions — never the item's other tags (which run() would not manage)."""

    m, db = _adhoc_module(
        plex_instances={"plex_main": InstanceDetail(url="http://p", api="k")}
    )
    monkeypatch.setattr(labelarr_mod, "ChubDB", db)

    class _FakePlexClient:
        def __init__(self, *args, **kwargs):
            pass

        def is_connected(self):
            return True

        def current_labels(self, entry):
            return []

    monkeypatch.setattr(labelarr_mod, "PlexClient", _FakePlexClient)

    captured = {}

    def fake_sync_to_plex(**kwargs):
        captured["labels_lower"] = kwargs["labels_lower"]
        return None

    m.sync_to_plex = fake_sync_to_plex

    result = m.labelarr_sync_adhoc(
        source_instance="radarr_main",
        media_cache_id=1,
        tag_actions={"add": ["new-tag"], "remove": ["existing"]},
        plex_instance="plex_main",
        plex_mapping_id=7,
        dry_run=True,
    )

    assert result["success"] is True
    assert captured["labels_lower"] == {
        "new-tag": "new-tag",
        "existing": "existing",
    }
    # The item's unmanaged tag must not be synced.
    assert "unrelated" not in captured["labels_lower"]


class _LivePlexClient:
    """PlexClient double whose live labels differ from the cached row's."""

    live = ["from-plex-now"]

    def __init__(self, *args, **kwargs):
        pass

    def is_connected(self):
        return True

    def current_labels(self, entry):
        return self.live


def test_adhoc_sync_compares_against_the_labels_plex_has_now(monkeypatch):
    m, db = _adhoc_module(
        plex_instances={"plex_main": InstanceDetail(url="http://p", api="k")}
    )
    db.plex._rows[7]["labels"] = ["removed-in-plex-since"]
    monkeypatch.setattr(labelarr_mod, "ChubDB", db)
    monkeypatch.setattr(labelarr_mod, "PlexClient", _LivePlexClient)
    seen = {}

    def fake_sync_to_plex(**kwargs):
        seen["labels"] = kwargs["plex_item"]["labels"]
        return None

    m.sync_to_plex = fake_sync_to_plex

    result = m.labelarr_sync_adhoc(
        source_instance="radarr_main",
        media_cache_id=1,
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
        plex_mapping_id=7,
        dry_run=True,
    )

    assert result["success"] is True
    assert seen["labels"] == ["from-plex-now"]


def test_adhoc_sync_fails_when_plex_no_longer_has_the_item(monkeypatch):
    m, db = _adhoc_module(
        plex_instances={"plex_main": InstanceDetail(url="http://p", api="k")}
    )
    monkeypatch.setattr(labelarr_mod, "ChubDB", db)

    class _GoneClient(_LivePlexClient):
        live = None

    monkeypatch.setattr(labelarr_mod, "PlexClient", _GoneClient)
    m.sync_to_plex = lambda **kwargs: pytest.fail("must not sync a missing item")
    db.media.upsert = lambda *a, **k: pytest.fail("must not retag a missing item")

    result = m.labelarr_sync_adhoc(
        source_instance="radarr_main",
        media_cache_id=1,
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
        plex_mapping_id=7,
    )

    assert (result["success"], result["error_code"]) == (False, "PLEX_ITEM_NOT_FOUND")


def test_adhoc_sync_reports_a_failed_plex_read_as_a_failure_not_a_missing_item(
    monkeypatch,
):
    m, db = _adhoc_module(
        plex_instances={"plex_main": InstanceDetail(url="http://p", api="k")}
    )
    monkeypatch.setattr(labelarr_mod, "ChubDB", db)

    class _BrokenClient(_LivePlexClient):
        def current_labels(self, entry):
            raise RuntimeError("Plex timed out")

    monkeypatch.setattr(labelarr_mod, "PlexClient", _BrokenClient)
    m.sync_to_plex = lambda **kwargs: pytest.fail("must not sync without live labels")
    db.media.upsert = lambda *a, **k: pytest.fail("must not retag before Plex is read")

    result = m.labelarr_sync_adhoc(
        source_instance="radarr_main",
        media_cache_id=1,
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
        plex_mapping_id=7,
    )

    assert (result["success"], result["error_code"]) == (False, "LABELARR_SYNC_FAILED")
    assert result["message"] == (
        "Labelarr sync failed: unexpected error — see the server log"
    )


def _bulk_module(monkeypatch, resynced):
    m, db = _adhoc_module(
        plex_instances={"plex_main": InstanceDetail(url="http://p", api="k")}
    )
    monkeypatch.setattr(labelarr_mod, "ChubDB", db)
    monkeypatch.setattr(labelarr_mod, "Connector", _FakeConnector)
    calls = SimpleNamespace(events=[], failing=set(), changes={})

    def fake_resync(_db, _logger, names, **kwargs):
        calls.events.append(("resync", names))
        return resynced

    monkeypatch.setattr(labelarr_mod, "resync_media", fake_resync)

    def fake_item(**kwargs):
        mid = kwargs["media_cache_id"]
        calls.events.append(("item", mid))
        if mid in calls.failing:
            return {"success": False, "message": f"no Plex item for {mid}"}
        return {"success": True, "data": {"title": f"Film {mid}", "changes": calls.changes}}

    m.labelarr_sync_adhoc = fake_item
    return m, calls


def test_bulk_sync_resyncs_the_source_once_before_any_item(monkeypatch):
    m, calls = _bulk_module(monkeypatch, resynced=True)

    result = m.labelarr_bulk_sync_adhoc(
        source_instance="radarr_main",
        media_cache_ids=[1, 2, 3],
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
        notify=False,
    )

    assert result["success"] is True
    assert calls.events == [
        ("resync", ["radarr_main"]),
        ("item", 1),
        ("item", 2),
        ("item", 3),
    ]


def test_bulk_sync_syncs_nothing_when_the_resync_fails(monkeypatch):
    m, calls = _bulk_module(monkeypatch, resynced=False)

    result = m.labelarr_bulk_sync_adhoc(
        source_instance="radarr_main",
        media_cache_ids=[1, 2],
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
        notify=False,
    )

    assert (result["success"], result["error_code"]) == (False, "ARR_REFRESH_FAILED")
    assert calls.events == [("resync", ["radarr_main"])]


def test_bulk_sync_fails_when_any_item_fails(monkeypatch):
    m, calls = _bulk_module(monkeypatch, resynced=True)
    calls.failing = {2}

    result = m.labelarr_bulk_sync_adhoc(
        source_instance="radarr_main",
        media_cache_ids=[1, 2, 3],
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
        notify=False,
    )

    assert (result["success"], result["error_code"]) == (False, "LABELARR_ITEMS_FAILED")
    assert (result["data"]["succeeded"], result["data"]["failed"]) == (2, 1)


def test_a_bulk_sync_tells_how_many_items_failed(monkeypatch):
    m, calls = _bulk_module(monkeypatch, resynced=True)
    calls.failing, calls.changes = {2}, {"new-tag": "add"}
    sent = []
    monkeypatch.setattr(
        labelarr_mod, "NotificationManager",
        lambda *_a, **_k: SimpleNamespace(send_notification=sent.append),
    )

    m.labelarr_bulk_sync_adhoc(
        source_instance="radarr_main",
        media_cache_ids=[1, 2, 3],
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
    )

    assert discord_text("labelarr", sent[0]) == {
        "": "1 item could not be changed: see the server log",
        "new-tag: added to 2 items": "• Film 1\n• Film 3",
    }


@pytest.mark.parametrize(
    "failing, message",
    [
        ({2}, "Bulk labelarr sync complete: 4 succeeded, 1 failed, 0 items with changes. "
              "media 2: no Plex item for 2"),
        ({1, 2, 3, 4, 5}, "Bulk labelarr sync complete: 0 succeeded, 5 failed, 0 items with changes. "
                          "media 1: no Plex item for 1; media 2: no Plex item for 2; "
                          "media 3: no Plex item for 3; 2 more in the server log"),
    ],
    ids=["one-of-five", "all-five"],
)
def test_a_failed_bulk_job_names_its_failed_items(monkeypatch, failing, message):
    m, calls = _bulk_module(monkeypatch, resynced=True)
    calls.failing = failing

    result = m.labelarr_bulk_sync_adhoc(
        source_instance="radarr_main",
        media_cache_ids=[1, 2, 3, 4, 5],
        tag_actions={"add": ["new-tag"], "remove": []},
        plex_instance="plex_main",
        notify=False,
    )

    assert result["message"] == message
