from types import SimpleNamespace

import pytest

from backend.modules.nohl import ExcludedProfileMissing, Nohl
from backend.util.arr import RadarrClient
from backend.util.config import (
    ChubConfig,
    InstanceDetail,
    InstancesConfig,
    NohlConfig,
    NohlSourceDir,
    TagarrConfig,
)
from backend.util.database import ChubDB
from backend.util.dovi import DolbyVision
from backend.util.helper import normalize_titles
from backend.util.notification_embeds import RED
from backend.util.notification_formatting import message_parts
from tests.conftest import discord_text


class CapturingLogger:
    def __init__(self):
        self.records = []

    def get_adapter(self, _name):
        return self

    def log_outro(self):
        pass

    def debug(self, message, *args, **kwargs):
        self.records.append(("debug", str(message)))

    def info(self, message, *args, **kwargs):
        self.records.append(("info", str(message)))

    def warning(self, message, *args, **kwargs):
        self.records.append(("warning", str(message)))

    def error(self, message, *args, **kwargs):
        self.records.append(("error", str(message)))


class FakeArrApp:
    def __init__(self, quality_profiles=None):
        self.quality_profiles = quality_profiles or {}

    def get_quality_profile_names(self):
        return self.quality_profiles


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("video")
    return path


def media_item(title, year=2024, root_folder="/media/tv", seasons=None):
    return {
        "media_id": 10,
        "title": title,
        "year": year,
        "secondary_year": None,
        "normalized_title": normalize_titles(title),
        "normalized_folder": normalize_titles(title),
        "normalized_alternate_titles": [],
        "root_folder": root_folder,
        "monitored": True,
        "quality_profile": 1,
        "seasons": seasons or [],
    }


def test_parse_source_entries_defaults_blank_modes_to_resolve():
    config = NohlConfig(
        source_dirs=[
            "/media/legacy",
            NohlSourceDir(path="/media/blank", mode=""),
            {"path": "/media/scan", "mode": "scan"},
        ]
    )

    scan_entries, resolve_entries = Nohl.parse_source_entries(config)

    assert scan_entries == [{"path": "/media/scan", "mode": "scan"}]
    assert resolve_entries == [
        {"path": "/media/legacy", "mode": "resolve"},
        {"path": "/media/blank", "mode": "resolve"},
    ]


def test_parse_source_entries_rejects_invalid_modes():
    config = NohlConfig(source_dirs=[{"path": "/media", "mode": "both"}])

    with pytest.raises(ValueError, match="Invalid Nohl source directory mode"):
        Nohl.parse_source_entries(config)


def test_find_nohl_files_keeps_movie_with_extra_subfolders_as_movie(tmp_path):
    logger = CapturingLogger()
    root = tmp_path / "movies"
    movie_dir = root / "Example Movie (2024)"
    touch(movie_dir / "Example Movie (2024).mkv")
    (movie_dir / "Featurettes").mkdir(parents=True)

    results = Nohl.find_nohl_files(str(root), logger)

    assert [item["title"] for item in results["movies"]] == ["Example Movie"]
    assert results["movies"][0]["year"] == 2024
    assert results["movies"][0]["nohl"] == [str(movie_dir / "Example Movie (2024).mkv")]
    assert results["series"] == []


def test_find_nohl_files_groups_flat_episode_files_as_series(tmp_path):
    logger = CapturingLogger()
    root = tmp_path / "tv"
    show_dir = root / "Example Show"
    touch(show_dir / "Example.Show.S01E02.mkv")

    results = Nohl.find_nohl_files(str(root), logger)

    assert results["movies"] == []
    assert [item["title"] for item in results["series"]] == ["Example Show"]
    assert results["series"][0]["season_info"] == [
        {
            "season_number": 1,
            "episodes": [2],
            "season_pack": False,
            "nohl": [str(show_dir / "Example.Show.S01E02.mkv")],
        }
    ]


def test_find_nohl_files_skips_files_that_already_have_hardlinks(tmp_path):
    logger = CapturingLogger()
    root = tmp_path / "movies"
    movie_dir = root / "Already Linked (2024)"
    source = touch(movie_dir / "Already Linked (2024).mkv")
    # hardlink_to, not the removed-in-3.12 link_to (whose argument order it flips).
    (movie_dir / "Already Linked (2024).copy.mkv").hardlink_to(source)

    results = Nohl.find_nohl_files(str(root), logger)

    assert results == {"movies": [], "series": []}


def test_filter_media_searches_only_matching_sonarr_episodes():
    logger = CapturingLogger()
    config = SimpleNamespace(
        searches=10,
        exclude_profiles=[],
        exclude_movies=[],
        exclude_series=[],
    )
    seasons = [
        {
            "season_number": 1,
            "monitored": True,
            "episode_data": [
                {
                    "episode_number": 1,
                    "episode_id": 101,
                    "episode_file_id": 201,
                    "monitored": True,
                },
                {
                    "episode_number": 2,
                    "episode_id": 102,
                    "episode_file_id": 202,
                    "monitored": True,
                },
            ],
        }
    ]
    nohl_data = [
        {
            "title": "Example Show",
            "year": 2024,
            "normalized_title": normalize_titles("Example Show"),
            "root_path": "media/tv",
            "path": "/media/tv/Example Show",
            "season_info": [
                {
                    "season_number": 1,
                    "episodes": [2],
                    "season_pack": False,
                    "nohl": ["/media/tv/Example Show/Example.Show.S01E02.mkv"],
                }
            ],
        }
    ]

    filtered = Nohl.filter_media(
        FakeArrApp(),
        [media_item("Example Show", seasons=seasons)],
        nohl_data,
        "sonarr",
        config,
        logger,
    )

    assert filtered["filtered_media"] == []
    assert filtered["search_media"][0]["seasons"] == [
        {
            "season_number": 1,
            "season_pack": False,
            "episode_data": [
                {
                    "episode_number": 2,
                    "episode_id": 102,
                    "episode_file_id": 202,
                    "monitored": True,
                }
            ],
        }
    ]


def test_filter_media_skips_missing_movie_file_ids():
    logger = CapturingLogger()
    config = SimpleNamespace(
        searches=10,
        exclude_profiles=[],
        exclude_movies=[],
        exclude_series=[],
    )
    media = {
        "media_id": 7,
        "title": "Example Movie",
        "year": 2024,
        "secondary_year": None,
        "normalized_title": normalize_titles("Example Movie"),
        "normalized_folder": normalize_titles("Example Movie"),
        "normalized_alternate_titles": [],
        "root_folder": "/media/movies",
        "monitored": True,
        "quality_profile": 1,
        "file_id": None,
    }
    nohl_data = [
        {
            "title": "Example Movie",
            "year": 2024,
            "normalized_title": normalize_titles("Example Movie"),
            "root_path": "media/movies",
            "path": "/media/movies/Example Movie",
            "nohl": ["/media/movies/Example Movie/Example Movie.mkv"],
        }
    ]

    filtered = Nohl.filter_media(
        FakeArrApp(), [media], nohl_data, "radarr", config, logger
    )

    assert filtered["search_media"] == []
    assert filtered["filtered_media"] == [
        {
            "title": "Example Movie",
            "year": 2024,
            "monitored": True,
            "excluded": False,
            "quality_profile": None,
            "missing_file_id": True,
        }
    ]


def test_sonarr_search_limit_counts_seasons_not_series():
    logger = CapturingLogger()
    data_list = {
        "search_media": [
            {
                "title": "Show One",
                "seasons": [
                    {"season_number": 1},
                    {"season_number": 2},
                ],
            },
            {
                "title": "Show Two",
                "seasons": [
                    {"season_number": 1},
                ],
            },
        ]
    }

    Nohl._apply_search_limit(data_list, 2, "sonarr", logger)

    assert data_list["search_media"] == [
        {
            "title": "Show One",
            "seasons": [
                {"season_number": 1},
                {"season_number": 2},
            ],
        }
    ]


class _SearchingRadarr(RadarrClient):
    """A RadarrClient with only its HTTP calls faked; build it with `_searching_radarr`."""

    def make_post_request(self, endpoint, headers=None, json=None):
        self.calls.append((json["name"], json.get("movieIds")))
        return {"id": 5}

    def make_get_request(self, endpoint, headers=None, params=None):
        return {"id": 5, "status": self._status}

    def delete_movie_file(self, file_ids):
        self.calls.append(("delete", file_ids))
        return True

    def search_media(self, media_ids):
        self.calls.append(("search", media_ids))
        return True


def _searching_radarr(refresh_status):
    # Skips RadarrClient.__init__, which connects to a live Radarr
    app = _SearchingRadarr.__new__(_SearchingRadarr)
    app.url = "http://radarr.test"
    app.headers = {}
    app.logger = CapturingLogger()
    app.instance_name = "radarr"
    app.calls = []
    app._status = refresh_status
    return app


@pytest.mark.parametrize("status, warned", [("completed", False), ("failed", True)])
def test_a_movie_is_refreshed_then_searched_even_when_the_refresh_fails(status, warned):
    app = _searching_radarr(status)
    logger = CapturingLogger()
    item = {"title": "Movie", "year": 2024, "media_id": 7, "file_ids": [3]}

    searched = Nohl.handle_searches(
        app, [item], "radarr", logger, SimpleNamespace(dry_run=False)
    )

    warnings = [m for level, m in logger.records if level == "warning"]
    assert app.calls == [("delete", [3]), ("RefreshMovie", [7]), ("search", 7)]
    assert searched == [item]
    assert any("not confirmed" in m for m in warnings) is warned


def test_an_arr_whose_library_cannot_be_read_is_skipped_and_said_so(monkeypatch):
    from tests.test_arr_library_read import library_client

    client = library_client(
        monkeypatch,
        RadarrClient,
        {
            "system/status": (200, {"instanceName": "Radarr 4K"}),
            "movie": (500, {"message": "database is locked"}),
        },
    )
    client.connect_status = True
    monkeypatch.setattr("backend.modules.nohl.create_arr_client", lambda *_a: client)
    logger = CapturingLogger()
    radarr = {"radarr_4k": InstanceDetail(url="http://radarr-4k", api="k")}

    out = Nohl.process_arr_instances(
        SimpleNamespace(instances=["radarr_4k"]),
        {"movies": [{"title": "Arrival"}], "series": []},
        logger,
        SimpleNamespace(radarr=radarr, sonarr={}),
    )

    assert out == {}
    assert ("warning", "Skipped Radarr 4K: its library couldn't be read") in (
        logger.records
    )
    assert not [m for _, m in logger.records if m.startswith("No media found")]


def _nohl_on_films(
    monkeypatch, tmp_path, films, profiles, moved=(), layers=None, fel_profile="FEL", radarr=None, logger=None,
    tv=None, disabled=(), sent=None, **settings
):
    """What a run (dry by default) on ``films``, none hardlinked, replaces, and its log; ``tv`` adds a Sonarr, "down" or by its profiles."""
    monkeypatch.setattr("backend.util.database.get_db_path", lambda: str(tmp_path / "chub.db"))
    logger = logger or CapturingLogger()
    with ChubDB(logger=logger) as db:
        db.tagarr_profiles.record("radarr", "films", {i: (1, 1) for i in moved}, 2)
        for media_id, (file_id, layer) in (layers or {}).items():
            db.tagarr_files.record("radarr", "films", media_id, file_id, 1000, DolbyVision("7", layer))
    root = tmp_path / "movies"
    media = []
    for i, title in enumerate(films, 1):
        touch(root / f"{title} (2024)" / f"{title} (2024).mkv")
        media.append({**media_item(title, root_folder=str(root)), "media_id": i, "file_id": i})
    app = SimpleNamespace(
        connect_status=True,
        get_instance_name=lambda: "Films",
        get_all_media=lambda: media,
        get_quality_profile_names=profiles if callable(profiles) else lambda: profiles,
        **(radarr or {}),
    )
    sonarr = SimpleNamespace(connect_status=tv != "down", get_instance_name=lambda: "TV", get_quality_profile_names=lambda: tv)
    clients = {"http://films": app, "http://tv": sonarr}
    monkeypatch.setattr("backend.modules.nohl.create_arr_client", lambda url, *_a: clients[url])

    def details(name):
        return {name: InstanceDetail(url=f"http://{name}", api="k", enabled=name not in disabled)}

    full = ChubConfig(
        instances=InstancesConfig(radarr=details("films"), sonarr=details("tv")),
        nohl=NohlConfig(
            instances=["films"] + ["tv"] * (tv is not None),
            **{"dry_run": True, "source_dirs": [NohlSourceDir(path=str(root), mode="resolve")], **settings},
        ),
        tagarr=TagarrConfig(fel_profile=fel_profile),
    )
    monkeypatch.setattr("backend.util.base_module.load_config", lambda *_a, **_k: full)
    results = []
    monkeypatch.setattr(Nohl, "handle_messages", lambda _self, output, *_a, **_k: results.append(output["resolved"]))
    monkeypatch.setattr(
        "backend.modules.nohl.NotificationManager",
        lambda *_a, **_k: SimpleNamespace(send_notification=[].append if sent is None else sent.append),
    )
    Nohl(logger=logger).run()
    deleted = [item["title"] for result in results[0].values() for item in result["data"]["search_media"]]
    return deleted, logger.records


@pytest.mark.parametrize(
    "settings, text",
    [
        ({}, "Searched: 1 movie"),
        ({"exclude_movies": ["Film"]}, "1 file not hardlinked, none searched"),
        ({"exclude_profiles": ["Main"]}, "1 file not hardlinked, none searched"),
        ({"disabled": ["films"]}, "1 file not hardlinked, none searched"),
    ],
    ids=["searched", "title excluded", "profile excluded", "instance off"],
)
def test_the_message_counts_a_found_file_that_was_not_searched(monkeypatch, tmp_path, settings, text):
    sent = []
    _nohl_on_films(monkeypatch, tmp_path, ["Film"], {"Main": 1}, sent=sent, **settings)
    assert discord_text("nohl", sent[0]) == {"": text}


@pytest.mark.parametrize("refused", ["delete_movie_file", "search_media"])
def test_a_movie_radarr_refused_is_not_told_as_searched(monkeypatch, tmp_path, refused):
    """The client answers None once its retries run out."""
    calls = {"delete_movie_file": True, "refresh_and_wait": True, "search_media": True, refused: None}
    radarr = {name: lambda _ids, answer=answer: answer for name, answer in calls.items()}
    sent = []
    searched, log = _nohl_on_films(
        monkeypatch, tmp_path, ["Film"], {"Main": 1}, radarr=radarr, dry_run=False, sent=sent
    )
    assert searched == []
    assert ("warning", "Films: 1 file of 'Film' (2024) not replaced: the delete or the search failed") in log
    [part] = message_parts("nohl", sent[0])
    assert part["description"] == "1 file could not be replaced: see the server log"
    assert part["color"] == RED


@pytest.mark.parametrize("refused", ["delete_episode_files", "search_season", "search_episodes"])
def test_only_the_seasons_sonarr_took_count_as_searched(refused):
    calls = {"delete_episode_files": True, "search_season": True, "search_episodes": True, refused: None}
    app = SimpleNamespace(
        refresh_and_wait=lambda _ids: True,
        **{name: lambda *_ids, answer=answer: answer for name, answer in calls.items()},
    )
    seasons = [
        {"season_number": n, "season_pack": n == 1,
         "episode_data": [{"episode_id": n, "episode_number": 1, "episode_file_id": 10 + n}]}
        for n in (1, 2)
    ]
    item = {"title": "Lost", "year": 2004, "media_id": 7, "seasons": seasons}

    searched = Nohl.handle_searches(
        app, [item], "sonarr", CapturingLogger(), SimpleNamespace(dry_run=False)
    )

    kept = {"delete_episode_files": [], "search_season": [2], "search_episodes": [1]}[refused]
    assert [season["season_number"] for show in searched for season in show["seasons"]] == kept
    assert item["refused"] == 2 - len(kept)


@pytest.mark.parametrize(
    "scan, resolve, told", [("films", "shows", "2 folders"), ("films", "films", "1 folder")]
)
def test_a_source_folder_that_cannot_be_read_is_not_told_as_hardlinked(
    monkeypatch, tmp_path, scan, resolve, told
):
    sent = []
    _nohl_on_films(
        monkeypatch, tmp_path, [], {"Main": 1}, sent=sent,
        source_dirs=[
            NohlSourceDir(path=str(tmp_path / f"gone {name}"), mode=mode)
            for name, mode in ((scan, "scan"), (resolve, "resolve"))
        ],
    )
    [part] = message_parts("nohl", sent[0])
    assert part["description"] == f"{told} could not be read: see the server log"
    assert part["color"] == RED


FILMS = ["Moved", "Read Not Moved", "New File Since", "Web"]
LAYERS = {2: (2, "fel"), 3: (30, "fel"), 4: (4, "none")}


@pytest.mark.parametrize(
    "fel_profile, spared",
    [("FEL", {"Moved", "Read Not Moved"}), (" ", {"Moved"})],
    ids=["protection on", "just turned off"],
)
def test_a_movie_kept_for_its_full_layer_is_not_deleted(monkeypatch, tmp_path, fel_profile, spared):
    deleted, _log = _nohl_on_films(
        monkeypatch, tmp_path, FILMS, {"Main": 1}, moved=[1], layers=LAYERS, fel_profile=fel_profile
    )

    assert set(deleted) == set(FILMS) - spared


def test_a_full_layer_read_while_nohl_runs_keeps_the_file(monkeypatch, tmp_path):
    """Tagarr can run beside Nohl, which waits minutes for each refresh."""
    deleted = []

    def refresh(_media_ids):
        with ChubDB(logger=CapturingLogger()) as db:
            for i in (1, 2):
                db.tagarr_files.record("radarr", "films", i, i, 1000, DolbyVision("7", "fel"))
        return True

    radarr = {
        "delete_movie_file": lambda file_id: deleted.append(file_id) or True,
        "refresh_and_wait": refresh,
        "search_media": lambda _media_id: True,
    }

    replaced, log = _nohl_on_films(
        monkeypatch, tmp_path, ["One", "Two"], {"Main": 1}, radarr=radarr, dry_run=False
    )

    assert len(deleted) == 1
    kept = ({"One", "Two"} - set(replaced)).pop()
    assert ("info", f" Kept '{kept}' (2024): Tagarr found a full Dolby Vision layer in it during this run.") in log


@pytest.mark.parametrize("exclude_profiles, deleted", [(["Main"], []), ([], ["Film"])])
def test_profiles_that_cannot_be_read_stop_only_a_run_that_excludes_some(
    monkeypatch, tmp_path, exclude_profiles, deleted
):
    def run(profiles):
        return _nohl_on_films(monkeypatch, tmp_path, ["Film"], profiles, exclude_profiles=exclude_profiles)

    run({"Main": 1})  # remembers it, so the next run can go on without that instance
    result, log = run(None)

    assert result == deleted
    error = ("error", "Skipped Films: its quality profiles couldn't be read, so none can be excluded")
    assert (error in log) == (not deleted)


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_excluded_profile_no_instance_has_stops_the_run(monkeypatch, tmp_path, dry_run):
    """Renamed in Radarr, it would exclude nothing, and Nohl would delete those files."""
    deleted = []
    logger = CapturingLogger()

    with pytest.raises(ExcludedProfileMissing):
        _nohl_on_films(
            monkeypatch,
            tmp_path,
            ["Film"],
            {"Renamed": 1},
            radarr={"delete_movie_file": deleted.append},
            logger=logger,
            exclude_profiles=["Main", "Renamed"],
            dry_run=dry_run,
        )

    assert deleted == []
    [error] = [m for level, m in logger.records if level == "error"]
    assert "it found the excluded quality profile 'Main' in no picked instance." in error


@pytest.mark.parametrize("other", ["Any", "HD-1080p"], ids=["old name gone", "old name taken by a new profile"])
def test_a_profile_renamed_after_a_run_stays_excluded(monkeypatch, tmp_path, other):
    """Sonarr has a profile of the old name, as the apps' own default profiles do."""

    def run(profiles):
        return _nohl_on_films(monkeypatch, tmp_path, ["Film"], profiles, tv={"HD-1080p": 1}, exclude_profiles=["HD-1080p"])

    first, _log = run({"HD-1080p": 1})
    assert first == []

    for _run in range(2):
        replaced, log = run({"Films HD": 1, other: 2})

        assert replaced == []
        [warning] = [m for level, m in log if level == "warning"]
        assert "films renamed the excluded quality profile 'HD-1080p' to 'Films HD'." in warning


def test_a_renamed_profile_stays_excluded_when_the_first_read_of_the_run_fails(monkeypatch, tmp_path):
    def run(profiles):
        return _nohl_on_films(monkeypatch, tmp_path, ["Film"], profiles, exclude_profiles=["Main"])[0]

    run({"Main": 1})
    answers = iter([None, {"Renamed": 1}])
    replaced = run(lambda: next(answers))

    assert replaced == []
    assert not list(answers)


def test_a_renamed_profile_whose_new_name_is_excluded_too_gives_no_warning(monkeypatch, tmp_path):
    def run(profiles, *excluded):
        return _nohl_on_films(monkeypatch, tmp_path, ["Film"], profiles, exclude_profiles=excluded)

    run({"Main": 1}, "Main")
    replaced, log = run({"Renamed": 1}, "Main", "Renamed")

    assert replaced == []
    assert not [m for level, m in log if level == "warning"]


@pytest.mark.parametrize("off", [{"tv": "down"}, {"tv": {}, "disabled": ["tv"]}], ids=["unreachable", "disabled"])
def test_an_excluded_profile_of_an_instance_that_is_off(monkeypatch, tmp_path, off):
    """Known from an earlier run it stops nothing; never seen, it could be one renamed in the other instance."""

    def run(**tv):
        return _nohl_on_films(monkeypatch, tmp_path, ["Film"], {"Main": 1}, exclude_profiles=["Anime"], **tv)[0]

    with pytest.raises(ExcludedProfileMissing):
        run(**off)

    seen = run(tv={"Anime": 5})
    since = run(**off)

    assert seen == since == ["Film"]


def test_a_disabled_instance_is_left_alone(monkeypatch, tmp_path):
    replaced, log = _nohl_on_films(monkeypatch, tmp_path, ["Film"], {"Main": 1}, disabled=["films"])

    assert replaced == []
    assert ("info", "films: disabled; skipping.") in log


@pytest.mark.parametrize("typed", ["Amélie", "amelie", "AMÉLIE"])
@pytest.mark.parametrize("kind, setting", [("radarr", "exclude_movies"), ("sonarr", "exclude_series")])
def test_a_title_is_excluded_in_any_letter_case_with_or_without_its_accent(kind, setting, typed):
    seasons = [{"season_number": 1, "monitored": True, "episode_data": []}]
    media = [{**media_item(title, seasons=seasons), "file_id": 1} for title in ("Amelie", "Up")]  # as a sync stores them
    files = [
        {"normalized_title": m["normalized_title"], "year": 2024, "path": f"/media/tv/{m['title']}", "season_info": []}
        for m in media
    ]
    config = NohlConfig(**{setting: typed})

    out = Nohl.filter_media(FakeArrApp(), media, files, kind, config, CapturingLogger())

    assert [m["title"] for m in out["filtered_media"] if m["excluded"]] == ["Amelie"]
