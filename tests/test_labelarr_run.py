"""Full Labelarr runs on a real database; the refreshes and PlexClient are faked."""

import contextlib
from types import SimpleNamespace

import pytest

import backend.modules.labelarr as labelarr_mod
from backend.util.config import ChubConfig, InstanceDetail
from backend.util.connector import Connector
from backend.util.database import ChubDB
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
    """run(kind, library) runs one mapping; written: (title, type, added, removed)."""
    state = SimpleNamespace(written=[], sent=[], logger=StubLogger())

    class _Plex:
        def __init__(self, *_args):
            pass

        def is_connected(self):
            return True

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

        def run(kind, library, instance=None):
            module = object.__new__(labelarr_mod.Labelarr)
            module._cancel_event = None
            module.logger = state.logger
            target = SimpleNamespace(instance="plex_main", library_names=[library])
            mapping = SimpleNamespace(
                app_instance=instance or f"{kind}_main",
                labels=["kids"],
                plex_instances=[target],
            )
            module.config = SimpleNamespace(
                mappings=[mapping], dry_run=False, log_level="info"
            )
            module.full_config = _config()
            module.run()
            # run() logs what it catches.
            assert state.logger.messages["error"] == []

        state.db, state.run = db, run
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
