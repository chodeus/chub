"""Full Labelarr runs on a real database; the refreshes and PlexClient are faked."""

import contextlib
import json
from types import SimpleNamespace

import pytest
import requests

import backend.modules.labelarr as labelarr_mod
import backend.util.job_processor as jp
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector
from backend.util.database import ChubDB
from backend.util.plex_refresh import refresh_plex_cache_if_stale as _walk_plex_unless_fresh
from tests.conftest import StubLogger, discord_text


def _config():
    """One instance of each kind, named "<kind>_main"; a Radarr and a Sonarr "main"."""
    config = ChubConfig()
    for kind in ("radarr", "sonarr", "lidarr", "plex"):
        detail = InstanceDetail(url=f"http://{kind}", api="k")
        getattr(config.instances, kind)[f"{kind}_main"] = detail
        if kind in ("radarr", "sonarr"):
            getattr(config.instances, kind)["main"] = detail
    return config


@pytest.fixture
def labelarr(tmp_path, monkeypatch):
    """run(kind, library) runs one mapping and one more per name in ``also``; written: (title, type, added, removed)."""
    state = SimpleNamespace(written=[], sent=[], logger=StubLogger())

    class _Plex:
        def __init__(self, *_args):
            pass

        def is_connected(self):
            return True

        def current_labels(self, item):
            return json.loads(item["labels"])

        def batch_update_labels(self, item, add, remove, _dry_run):
            state.written.append((item["title"], item["asset_type"], add, remove))

    monkeypatch.setattr(labelarr_mod, "PlexClient", _Plex)
    monkeypatch.setattr("backend.util.connector.load_config", _config)
    monkeypatch.setattr(Connector, "update_arr_database", lambda self: [])
    monkeypatch.setattr(
        "backend.util.plex_refresh.refresh_plex_cache_if_stale", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        labelarr_mod, "NotificationManager",
        lambda *_a, **_k: SimpleNamespace(send_notification=state.sent.append),
    )
    with ChubDB(state.logger, db_path=str(tmp_path / "chub.db"), quiet=True) as db:
        monkeypatch.setattr(
            labelarr_mod, "ChubDB", lambda logger=None: contextlib.nullcontext(db)
        )

        def module(names, library="Films", paused=(), off=(), label="kids"):
            module = object.__new__(labelarr_mod.Labelarr)
            module._cancel_event = None
            module.logger = state.logger
            target = SimpleNamespace(instance="plex_main", library_names=[library])
            mappings = [
                SimpleNamespace(
                    app_instance=name, labels=[label], plex_instances=[target], enabled=name not in paused
                )
                for name in names
            ]
            module.config = SimpleNamespace(
                mappings=mappings, dry_run=False, log_level="info"
            )
            module.full_config = _config()
            for name in off:
                radarr = module.full_config.instances.radarr
                radarr[name] = radarr[name].model_copy(update={"enabled": False})
            return module

        def run(kind, library, instance=None, also=(), **settings):
            module((instance or f"{kind}_main", *also), library, **settings).run()
            # run() logs what it catches.
            assert state.logger.messages["error"] == []

        state.db, state.run, state.module = db, run, module
        yield state


def _plex(db, title, asset_type, library, labels=(), artist=None):
    """Add one Plex row with its labels."""
    db.plex.upsert(
        {
            "plex_id": f"{asset_type}-{title}",
            "instance_name": "plex_main",
            "asset_type": asset_type,
            "library_name": library,
            "title": title,
            "normalized_title": title.lower(),
            "parent_title": artist,
            "parent_normalized_title": artist and artist.lower(),
            "season_number": None,
            "year": "",
            "guids": {},
            "labels": list(labels),
        }
    )


def _arr(db, title, asset_type, kind, tags=(), instance=None, **fields):
    """Add one row as ``kind``'s sync writes it."""
    item = {"title": title, "normalized_title": title.lower(), "tags": list(tags)}
    db.media.upsert({**item, **fields}, asset_type, kind, instance or f"{kind}_main")


def test_an_artists_tag_labels_the_artist_and_not_the_albums(labelarr):
    """A Lidarr sync copies the artist's tags to each album row."""
    db = labelarr.db
    _plex(db, "Raffi", "artist", "Music")
    _plex(db, "Bananaphone", "album", "Music", artist="Raffi")
    _arr(db, "Raffi", "artist", "lidarr", tags=["kids"])
    _arr(db, "Bananaphone", "album", "lidarr", tags=["kids"], parent_title="Raffi")

    labelarr.run("lidarr", "Music")

    assert labelarr.written == [("Raffi", "artist", ["kids"], [])]
    [output] = labelarr.sent
    assert discord_text("labelarr", output) == {"kids: added to 1 item": "• Raffi"}


def test_the_label_goes_when_the_last_artist_loses_the_tag(labelarr):
    _plex(labelarr.db, "Raffi", "artist", "Music", labels=["kids"])
    _arr(labelarr.db, "Raffi", "artist", "lidarr")

    labelarr.run("lidarr", "Music")

    assert labelarr.written == [("Raffi", "artist", [], ["kids"])]


@pytest.mark.parametrize(
    "tags, written",
    [(["kids"], []), ([], [("Bananaphone", "album", [], ["kids"])])],
    ids=["artist-tagged", "artist-untagged"],
)
def test_an_album_loses_its_label_with_its_artists_tag(labelarr, tags, written):
    """Older versions labelled albums; nothing else takes those labels off."""
    _plex(labelarr.db, "Bananaphone", "album", "Music", labels=["kids"], artist="Raffi")
    _arr(labelarr.db, "Raffi", "artist", "lidarr", tags=tags)
    _arr(
        labelarr.db, "Bananaphone", "album", "lidarr", tags=tags, parent_title="Raffi"
    )

    labelarr.run("lidarr", "Music")

    assert labelarr.written == written


def test_a_show_with_specials_is_not_reported_as_two_copies(labelarr):
    """The Specials row maps to the show's own Plex row when Plex has no Specials."""
    _plex(labelarr.db, "Bluey", "show", "TV")
    _arr(labelarr.db, "Bluey", "show", "sonarr", tags=["kids"])
    _arr(labelarr.db, "Bluey", "show", "sonarr", tags=["kids"], season_number=0)

    labelarr.run("sonarr", "TV")

    assert labelarr.written == [("Bluey", "show", ["kids"], [])]
    assert labelarr.logger.messages["warning"] == []


def test_an_instance_with_nothing_cached_leaves_the_labels_alone(labelarr):
    """A Radarr that never answered owns no rows: Plex keeps its labels."""
    _plex(labelarr.db, "Paddington", "movie", "Films", labels=["kids"])

    labelarr.run("radarr", "Films")

    assert labelarr.written == []
    assert labelarr.logger.messages["warning"] == [
        "Skipping 'radarr_main': nothing is cached for it, so its labels in Plex "
        "stay as they are"
    ]


def test_a_film_mapping_leaves_a_show_in_the_same_library_alone(labelarr):
    _plex(labelarr.db, "Paddington", "movie", "Mixed", labels=["kids"])
    _plex(labelarr.db, "Bluey", "show", "Mixed", labels=["kids"])
    _arr(labelarr.db, "Paddington", "movie", "radarr")

    labelarr.run("radarr", "Mixed")

    assert labelarr.written == [("Paddington", "movie", [], ["kids"])]


@pytest.mark.parametrize(
    "radarr_answered, written",
    [(True, [("Paddington", "movie", [], ["kids"])]), (False, [])],
)
def test_a_film_mapping_leaves_a_same_named_sonarrs_shows_alone(
    labelarr, radarr_answered, written
):
    """A name is unique only within a type: "main" can be a Radarr and a Sonarr."""
    db = labelarr.db
    _plex(db, "Paddington", "movie", "Mixed", labels=["kids"])
    _plex(db, "Bluey", "show", "Mixed", labels=["kids"])
    _arr(db, "Bluey", "show", "sonarr", instance="main")
    if radarr_answered:
        _arr(db, "Paddington", "movie", "radarr", instance="main")

    labelarr.run("radarr", "Mixed", instance="main")

    assert labelarr.written == written


@pytest.mark.parametrize(
    "mapped_tags, other_tags, labels, written",
    [
        (["kids"], [], [], [("Heat", "movie", ["kids"], [])]),
        ([], ["kids"], ["kids"], [("Heat", "movie", [], ["kids"])]),
        ([], ["kids"], [], []),
    ],
)
def test_a_film_that_two_instances_hold_follows_the_one_with_the_mapping(
    labelarr, mapped_tags, other_tags, labels, written
):
    """Plex shows a film's two copies as one item; the copy without a mapping is the older row."""
    db = labelarr.db
    _plex(db, "Heat", "movie", "Films", labels=labels)
    _arr(db, "Heat", "movie", "radarr", tags=other_tags, instance="main")
    _arr(db, "Heat", "movie", "radarr", tags=mapped_tags)

    labelarr.run("radarr", "Films")

    assert labelarr.written == written
    assert labelarr.logger.messages["warning"] == []


def test_two_instances_with_a_mapping_that_hold_one_film_do_not_undo_each_other(labelarr):
    db = labelarr.db
    _plex(db, "Heat", "movie", "Films")
    _arr(db, "Heat", "movie", "radarr")
    _arr(db, "Heat", "movie", "radarr", tags=["kids"], instance="main")

    labelarr.run("radarr", "Films", also=["main"])
    labelarr.run("radarr", "Films", also=["main"])

    assert labelarr.written == [("Heat", "movie", ["kids"], [])]


def test_a_film_that_only_an_instance_without_a_mapping_holds_follows_that_instance(labelarr):
    db = labelarr.db
    _plex(db, "Solo", "movie", "Films")
    _plex(db, "Heat", "movie", "Films")
    _arr(db, "Solo", "movie", "radarr", tags=["kids"], instance="main")
    _arr(db, "Heat", "movie", "radarr")

    labelarr.run("radarr", "Films")

    assert labelarr.written == [("Solo", "movie", ["kids"], [])]


@pytest.mark.parametrize("skipped", [{"paused": ["main"]}, {"off": ["main"]}])
def test_a_film_keeps_the_label_of_a_copy_whose_mapping_is_paused_or_whose_instance_is_off(labelarr, skipped):
    db = labelarr.db
    _plex(db, "Heat", "movie", "Films", labels=["kids"])
    _arr(db, "Heat", "movie", "radarr")
    _arr(db, "Heat", "movie", "radarr", tags=["kids"], instance="main")

    labelarr.run("radarr", "Films", also=["main"], **skipped)

    assert labelarr.written == []


def test_a_label_with_a_capital_still_follows_the_instance_with_the_mapping(labelarr):
    db = labelarr.db
    _plex(db, "Heat", "movie", "Films")
    _arr(db, "Heat", "movie", "radarr", tags=["kids"], instance="main")
    _arr(db, "Heat", "movie", "radarr")

    labelarr.run("radarr", "Films", label="Kids")

    assert labelarr.written == []


@pytest.mark.parametrize(
    "tagged, change, mapped, written",
    [
        ([], "add", (), [("Heat", "movie", ["kids"], [])]),
        (["kids"], "remove", (), [("Heat", "movie", [], ["kids"])]),
        ([], "add", ("main",), []),
    ],
)
def test_a_tag_changed_on_one_copy_of_a_film_that_two_instances_hold(
    labelarr, monkeypatch, tagged, change, mapped, written
):
    """The label of no mapping follows the copy that was changed; a mapping's label follows its instance."""
    db = labelarr.db
    _plex(db, "Heat", "movie", "Films", labels=tagged)
    for instance in ("main", "radarr_main"):
        _arr(db, "Heat", "movie", "radarr", tags=tagged, instance=instance, arr_id=5)
    changed = next(row for row in db.media.get_all() if row["instance_name"] == "radarr_main")

    def radarr(_session, method, url, **_kw):
        answers = {"system/status": {"appName": "Radarr", "version": "5"}, "tag": [{"id": 1, "label": "kids"}]}
        response = requests.Response()
        response.status_code = 202 if method == "PUT" else 200
        response._content = json.dumps(answers.get(url.split("/api/v3/")[1], [{"id": 5}])).encode()
        return response

    monkeypatch.setattr(requests.Session, "request", radarr)

    result = labelarr.module(mapped).labelarr_sync_adhoc(
        source_instance="radarr_main",
        media_cache_id=changed["id"],
        tag_actions={"add": [], "remove": [], change: ["kids"]},
        plex_instance="plex_main",
    )

    assert (result["success"], labelarr.written) == (True, written)


@pytest.mark.parametrize(
    "origin, written",
    [("tagarr", [("Heat", "movie", ["kids"], [])]), ("scheduled", [])],
    ids=["asked for by Tagarr", "control: a scheduled run reuses the snapshot"],
)
def test_a_run_that_tagarr_asked_for_labels_a_film_that_plex_got_after_the_last_walk(labelarr, monkeypatch, origin, written):
    db = labelarr.db
    _plex(db, "Ronin", "movie", "Films")
    _arr(db, "Heat", "movie", "radarr", tags=["kids"])
    monkeypatch.setattr(Connector, "update_plex_database", lambda self: _plex(db, "Heat", "movie", "Films") or [])
    monkeypatch.setattr("backend.util.plex_refresh.refresh_plex_cache_if_stale", _walk_plex_unless_fresh)
    monkeypatch.setattr("backend.modules.MODULES", {"labelarr": lambda logger: labelarr.module(["radarr_main"])})

    result = jp._process_module_run_job({"module_name": "labelarr", "origin": origin}, labelarr.logger, 0, db)

    assert (result["success"], labelarr.written) == (True, written)
