"""A webhook for a second copy (Radarr 4K beside Radarr HD) puts the poster on that copy, not only on the one Plex had."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests
from defusedxml import ElementTree
from plexapi.exceptions import NotFound
from plexapi.video import Episode, Movie, Season, Show

from backend.util.arr import ARRPermanentError
from backend.util.config import InstanceDetail, PlexScope
from backend.util.database import ChubDB
from backend.util.job_processor import process_job
from backend.util.poster_jobs import _process_webhook_job
from tests.conftest import StubLogger
from tests.test_poster_renamerr import _poster_run_with_chained_assets

HD, UHD = "Dune (2021) Bluray-1080p.mkv", "Dune (2021) Bluray-2160p.mkv"
HD_SIZE, UHD_SIZE = 8_000, 40_000
NEW_FILM = {"movieFile": {"relativePath": UHD, "size": UHD_SIZE}, "isUpgrade": False}
DONE = "Webhook processed successfully: Dune"
OWED = f"{DONE} (new copy not found in Plex yet; retry queued)"


class _Art:
    """What plexapi would ask the server for: an item's posters, and the upload of one."""

    uploads = 0

    def posters(self):
        key = "upload://posters/1" if self.uploads else "metadata://posters/tmdb"
        return [SimpleNamespace(ratingKey=key, selected=True)]

    def uploadPoster(self, url=None, filepath=None):
        self.uploads += 1


class _Movie(_Art, Movie):
    pass


class _Season(_Art, Season):
    def episodes(self, **_kwargs):
        return self._listed


class _Show(_Art, Show):
    def seasons(self, **_kwargs):
        return self._listed


def _xml(kind, key, title, guid, inner="", **attrs):
    extra = "".join(f' {name}="{value}"' for name, value in attrs.items())
    return ElementTree.fromstring(
        f'<{kind} ratingKey="{key}" key="/library/metadata/{key}" guid="{guid}" '
        f'title="{title}"{extra}>{inner}</{kind}>'
    )


def _media(path, size):
    return f'<Media id="1"><Part id="1" file="{path}" size="{size}"/></Media>'


def _film(key, path, size, title="Dune"):
    inner = _media(path, size) + '<Guid id="tmdb://438631"/>'
    return _Movie(None, _xml("Video", key, title, "plex://movie/dune", inner, type="movie", year=2021))


def _show(key, folder, **seasons):
    """A show in ``folder``; ``s1=["a.mkv"]`` is season 1 with that file, of 1000 bytes."""
    inner = f'<Location path="{folder}"/><Guid id="tvdb://121361"/>'
    data = _xml("Directory", key, "Dune", "plex://show/dune", inner, type="show", year=2021, childCount=1)
    show = _Show(None, data)
    show._listed = []
    for name, files in seasons.items():
        number = int(name[1:])
        data = _xml("Directory", key * 10 + number, name, f"plex://season/{number}", type="season",
                    index=number, parentGuid=show.guid)
        season = _Season(None, data)
        season._listed = [
            Episode(None, _xml("Video", 9000, "ep", "plex://episode/1", _media(f"{folder}/{file}", 1000),
                               type="episode", parentRatingKey=key * 10 + number, grandparentRatingKey=key))
            for file in files
        ]
        show._listed.append(season)
    return show


@pytest.fixture
def plex(tmp_path, monkeypatch):
    """Radarr "hd" and "uhd", Sonarr "tv-hd" and "tv-uhd"; each sleep of the wait runs the next of ``scans``.

    ``notices`` are the notifications sent, ``earlier`` is what Sonarr lists beside the import, ``other`` the libraries of the Plex server at http://other."""
    m, *_ = _poster_run_with_chained_assets(tmp_path, monkeypatch)
    cfg = m.full_config
    env = SimpleNamespace(cfg=cfg, drive=tmp_path / "src", libraries={}, other={}, slept=[], scans=[], earlier=[], notices=[],
                          broken=lambda *_a: False)

    class Server:
        version = "1.43"

        def __init__(self, url, *_a, **_k):
            self._shown = env.other if url == "http://other" else env.libraries
            sections = lambda: [self._section(name) for name in self._shown]  # noqa: E731
            self.library = SimpleNamespace(sections=sections, section=self._section)

        def _section(self, name):
            def search(title="", guid=None, year=(), **_kwargs):
                if env.broken(name, guid):
                    raise TimeoutError(name)
                named = [i for i in self._shown[name] if title.lower() in i.title.lower()]
                return [i for i in named if guid in (None, i.guid) and (not year or i.year in year)]

            kind = {"TV": "show", "TV 4K": "show", "Music": "artist"}.get(name, "movie")
            return SimpleNamespace(title=name, type=kind, search=search)

        def fetchItem(self, key):
            shown = [item for items in self._shown.values() for item in items]
            shown += [season for item in shown for season in getattr(item, "_listed", ())]
            if env.broken(key, None):
                raise TimeoutError(key)
            found = next((item for item in shown if item.ratingKey == key), None)
            if found is None:
                raise NotFound(key)
            return found

    def open_db(*_a, **_k):
        return ChubDB(StubLogger(), db_path=str(tmp_path / "chub.db"))

    def sleep(seconds):
        env.slept.append(seconds)
        if env.scans:
            env.scans.pop(0)()

    def media(instance, season=1):
        row = {"title": "Dune", "normalized_title": "dune", "alternate_titles": "[]", "year": 2021,
               "folder": "Dune (2021)", "root_folder": "/movies", "status": "released", "has_content": 1}
        if not instance.startswith("tv-"):
            return {**row, "tmdb_id": 438631}
        return {**row, "tvdb_id": 121361, "seasons": [{"season_number": season, "season_has_episodes": 1}]}

    def webhook(instance="uhd", event="Download", **payload):
        season = payload.get("episodes", [{"seasonNumber": 1}])[0]["seasonNumber"]

        def get(_id):
            return media(instance, season)

        def episode_files(_id):
            if isinstance(env.earlier, Exception):
                raise env.earlier
            files = [payload.get("episodeFile"), *payload.get("episodeFiles", []), *env.earlier]
            return [{"seasonNumber": season, **f} for f in files if f]

        arr = SimpleNamespace(is_connected=lambda: True, get_movie=get, get_show=get, get_episode_data=episode_files,
                              add_profile_names=lambda _items: None, session=requests.Session())
        monkeypatch.setattr("backend.util.arr.create_arr_client", lambda *_a: arr)
        kind = "series" if instance.startswith("tv-") else "movie"
        data = {"eventType": event, kind: {"id": 7}, **payload}
        client = {"client_host": "x", "instance_override": instance}
        return _process_webhook_job({"webhook_data": data, "client_info": client}, StubLogger(), 1)

    def cache(library, item, **row):
        kind, guids = ("show", {"tvdb": "121361"}) if library == "TV" else ("movie", {"tmdb": "438631"})
        with open_db() as db:
            db.plex.upsert({"instance_name": "plex", "plex_id": str(item.ratingKey), "plex_guid": item.guid,
                            "library_name": library, "asset_type": kind, "title": "Dune",
                            "normalized_title": "dune", "year": 2021, "season_number": None,
                            "labels": [], "guids": guids, **row})

    env.db, env.webhook, env.cache = open_db, webhook, cache
    cfg.poster_renamerr.apply_method = "plex"
    cfg.poster_renamerr.run_asset_renamerr = False
    cfg.poster_renamerr.plex_scope.append(PlexScope(instance="plex", library_names=[], add_posters=True))
    cfg.instances.plex["plex"] = InstanceDetail(url="http://plex", api="x")
    cfg.general.webhook_max_retries = 2
    for name in ("hd", "uhd"):
        cfg.instances.radarr[name] = InstanceDetail(url=f"http://{name}", api="x")
        cfg.instances.sonarr[f"tv-{name}"] = InstanceDetail(url=f"http://tv-{name}", api="x")
    with open_db() as db:
        db.media.clear()
        db.media.upsert(media("hd"), "movie", "radarr", "hd")
        db.media.upsert(media("tv-hd"), "show", "sonarr", "tv-hd")
    for module in ("webhook_processor", "upload_posters", "config"):
        monkeypatch.setattr(f"backend.util.{module}.load_config", lambda: cfg)
    for place in ("backend.util.plex", "plexapi.server"):
        monkeypatch.setattr(f"{place}.PlexServer", Server)
    for module in ("plex", "ssrf_guard"):
        monkeypatch.setattr(f"backend.util.{module}.is_safe_url", lambda _url: (True, ""))
    monkeypatch.setattr("backend.util.webhook_processor.time.sleep", sleep)
    monkeypatch.setattr("backend.util.poster_jobs.ChubDB", open_db)
    monkeypatch.setattr("backend.util.notification.NotificationManager",
                        lambda *_a, **_k: SimpleNamespace(send_notification=env.notices.append))
    return env


def _with_hd_film(plex, title="Dune"):
    hd = _film(1, f"/data/hd/movies/Dune (2021)/{HD}", HD_SIZE, title)
    plex.libraries.update({"Movies": [hd], "Movies 4K": []})
    plex.cache("Movies", hd, title=title, normalized_title=title.lower())
    return hd


def _uhd_film(title="Dune"):
    return _film(2, f"/data/uhd/movies/Dune (2021)/{UHD}", UHD_SIZE, title)


def _queued(plex):
    with plex.db() as db:
        return [dict(row) for row in db.media.execute_query("SELECT * FROM jobs", fetch_all=True) or []]


def _retry(plex):
    """Its time has come: a worker claims the one queued job and runs it."""
    assert len(_queued(plex)) == 1
    with plex.db() as db:
        db.worker.execute_query("UPDATE jobs SET scheduled_at = NULL, status = 'pending'")
        job = db.worker.claim_next_job("jobs")
    return process_job(job, StubLogger())


@pytest.mark.parametrize(
    "titles",
    [("Dune", "Dune"), ("Duna", "Duna"), ("Dune", "Duna")],
    ids=["one-title", "both-in-another-language", "new-one-in-another-language"],
)
def test_the_new_copy_gets_the_poster_once_plex_has_scanned_it(plex, titles):
    hd, uhd = _with_hd_film(plex, titles[0]), _uhd_film(titles[1])
    plex.scans += [lambda: None, lambda: plex.libraries["Movies 4K"].append(uhd)]

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads, result["message"]) == (1, 1, DONE)
    assert (len(plex.slept), _queued(plex)) == (2, [])


def _cache_lacks_the_film(plex):
    with plex.db() as db:
        db.plex.execute_query("UPDATE plex_media_cache SET title = 'Arrival', normalized_title = 'arrival', guids = '{}'")


def test_the_new_copy_of_a_film_the_cache_lacks_gets_the_poster(plex):
    hd, uhd = _with_hd_film(plex), _uhd_film()
    _cache_lacks_the_film(plex)
    plex.scans.append(lambda: plex.libraries["Movies 4K"].append(uhd))

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads, result["message"], len(plex.slept)) == (1, 1, DONE, 1)


def test_a_new_copy_plex_never_lists_is_named_and_retried(plex):
    hd = _with_hd_film(plex)
    before = datetime.now(timezone.utc)

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, result["success"]) == (1, True)
    assert result["message"] == OWED
    [job] = _queued(plex)
    assert datetime.fromisoformat(job["scheduled_at"]) >= before + timedelta(minutes=10)


def test_the_retry_reaches_the_copy_scanned_since(plex):
    hd, uhd = _with_hd_film(plex), _uhd_film()
    plex.webhook(**NEW_FILM)
    plex.libraries["Movies 4K"].append(uhd)

    result = _retry(plex)

    assert (result["success"], hd.uploads, uhd.uploads) == (True, 1, 1)


def test_a_poster_picked_before_the_retry_is_kept(plex):
    _hd, uhd, picked = _with_hd_film(plex), _uhd_film(), plex.drive.parent / "picked.jpg"
    picked.write_bytes(b"my pick")
    plex.webhook(**NEW_FILM)
    with plex.db() as db:
        row = db.media.get_by_title_year_instance("Dune", 2021, "uhd")[0]
        db.media.execute_query(
            "UPDATE media_cache SET original_file = ?, user_confirmed = 1 WHERE id = ?", (str(picked), row["id"])
        )
    plex.libraries["Movies 4K"].append(uhd)

    result = _retry(plex)

    with plex.db() as db:
        row = db.media.get_by_id(row["id"])
    assert (result["success"], uhd.uploads, row["original_file"], row["user_confirmed"]) == (True, 1, str(picked), 1)


def test_the_retry_fails_while_plex_still_lacks_the_copy(plex):
    _with_hd_film(plex)
    plex.webhook(**NEW_FILM)
    plex.slept.clear()

    result = _retry(plex)

    assert (result["success"], plex.slept) == (False, [])
    assert result["message"].startswith("Plex does not list the new copy of Dune yet")


@pytest.mark.parametrize(
    "size, waits", [(UHD_SIZE, True), (HD_SIZE, False), (None, False)], ids=["other-size", "same-file", "no-size-sent"]
)
def test_a_file_with_the_name_of_the_other_copy_is_told_apart_by_its_size(plex, size, waits):
    _with_hd_film(plex)

    plex.webhook(movieFile={"relativePath": HD, "size": size})

    assert bool(plex.slept) is waits


@pytest.mark.parametrize("size, waits", [(7, True), (1000, False)], ids=["other-size", "same-file"])
def test_an_episode_file_with_the_name_of_the_other_copy_is_told_apart_by_its_size(plex, size, waits):
    _with_hd_show(plex)

    plex.webhook("tv-uhd", **SEASON_1, episodeFile={**_episode("hd1.mkv"), "size": size})

    assert bool(plex.slept) is waits


class _Stopped(BaseException):
    """CHUB's container stops."""


def _stop():
    raise _Stopped


def test_a_webhook_run_again_after_a_restart_still_waits_for_its_copy(plex):
    hd, uhd = _with_hd_film(plex), _uhd_film()
    plex.scans += [_stop, lambda: plex.libraries["Movies 4K"].append(uhd)]
    with pytest.raises(_Stopped):
        plex.webhook(**NEW_FILM)

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads, result["message"]) == (1, 1, DONE)


@pytest.mark.parametrize("name", [UHD, UHD.replace(".mkv", ".mp4")], ids=["other-size", "other-container"])
def test_a_file_a_script_changed_after_the_import_is_the_new_copy(plex, name):
    hd, uhd = _with_hd_film(plex), _film(2, f"/data/uhd/movies/Dune (2021)/{name}", UHD_SIZE - 7)
    plex.libraries["Movies 4K"].append(uhd)

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads, result["message"], plex.slept) == (1, 1, DONE, [])


@pytest.mark.parametrize("season, uploads", [(1, [1, 1]), (2, [0, 1])], ids=["known-season", "new-season"])
def test_a_changed_episode_file_is_the_new_copy(plex, season, uploads):
    hd = _with_hd_show(plex)
    (plex.drive / "Dune (2021) {tvdb-121361} - Season 2.jpg").write_bytes(b"poster")
    uhd = _show(2, "/data/uhd/tv/Dune (2021)", **{f"s{season}": ["uhd1.mkv"]})
    plex.libraries["TV 4K"].append(uhd)
    payload = {"episodes": [{"seasonNumber": season}], "episodeFile": {**_episode("uhd1.mkv"), "size": 7}}

    results = [plex.webhook("tv-uhd", **payload) for _ in range(2)]

    assert [result["message"] for result in results] == [DONE, DONE]
    assert ([hd._listed[0].uploads, uhd._listed[0].uploads], plex.slept) == (uploads, [])


def test_a_file_of_a_film_the_cache_lacks_is_still_told_apart_by_its_size(plex):
    _with_hd_film(plex)
    _cache_lacks_the_film(plex)

    plex.webhook(movieFile={"relativePath": HD, "size": UHD_SIZE})

    assert len(plex.slept) == 3


@pytest.mark.parametrize("change", [lambda _plex: None, _cache_lacks_the_film], ids=["cached", "not-cached"])
def test_a_new_copy_plex_titles_with_other_punctuation_is_found(plex, change):
    hd, uhd = _with_hd_film(plex, "Dune!"), _uhd_film("Dune!")
    plex.libraries["Movies 4K"].append(uhd)
    change(plex)

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads, result["message"], plex.slept) == (1, 1, DONE, [])


def _forget_hd(plex):
    with plex.db() as db:
        db.media.execute_query("DELETE FROM media_cache WHERE instance_name = 'hd'")


def _no_poster(plex):
    for image in plex.drive.iterdir():
        image.unlink()


@pytest.mark.parametrize(
    "change, payload",
    [
        (None, {**NEW_FILM, "isUpgrade": True}),
        (_forget_hd, NEW_FILM),
        (None, {}),
        (lambda plex: setattr(plex.cfg.poster_renamerr, "apply_method", "kometa"), NEW_FILM),
        (lambda plex: plex.libraries["Movies 4K"].append(_uhd_film()), NEW_FILM),
    ],
    ids=["upgrade", "only-instance", "no-file-named", "kometa", "already-scanned"],
)
def test_an_import_that_needs_no_wait_gets_none(plex, change, payload):
    _with_hd_film(plex)
    if change:
        change(plex)

    result = plex.webhook(**payload)

    assert (result["message"], plex.slept, _queued(plex)) == (DONE, [], [])


def _poster_server_off(plex):
    plex.cfg.instances.plex["other"] = InstanceDetail(url="http://other", api="x")
    plex.cfg.instances.plex["plex"].enabled = False


def _no_image_at_all(plex):
    plex.cfg.poster_renamerr.run_asset_renamerr = True
    plex.cfg.asset_renamerr.apply_method = "plex"
    _no_poster(plex)


def _kometa_poster_and_no_logo(plex):
    _no_image_at_all(plex)
    plex.cfg.poster_renamerr.apply_method = "kometa"
    (plex.drive / "Dune (2021).jpg").write_bytes(b"poster")


def _kometa_logo_and_no_poster(plex):
    """The logo of _poster_run_with_chained_assets goes to Kometa's folder."""
    plex.cfg.poster_renamerr.run_asset_renamerr = True
    plex.cfg.asset_renamerr.instances = ["hd", "uhd"]
    (plex.drive / "Dune (2021) {tmdb-438631}.jpg").unlink()


def _dry_run(plex):
    plex.cfg.poster_renamerr.dry_run = True


@pytest.mark.parametrize(
    "change",
    [_no_poster, _no_image_at_all, _kometa_poster_and_no_logo, _kometa_logo_and_no_poster, _poster_server_off, _dry_run],
)
def test_a_missing_copy_with_nothing_to_place_queues_no_retry(plex, change):
    _with_hd_film(plex)
    change(plex)

    result = plex.webhook(**NEW_FILM)

    assert "retry" not in result["message"]
    assert _queued(plex) == []


def _logos_to_plex(plex, monkeypatch):
    """Asset Renamerr puts logos in Plex too; the ratingKeys that got one."""
    sent = []
    monkeypatch.setattr(_Movie, "uploadLogo", lambda self, **_k: sent.append(self.ratingKey), raising=False)
    monkeypatch.setattr(_Movie, "logos", lambda self: [], raising=False)
    plex.cfg.poster_renamerr.run_asset_renamerr = True
    assets = plex.cfg.asset_renamerr
    assets.apply_method, assets.instances = "plex", ["hd", "uhd"]
    assets.plex_scope = [PlexScope(instance="plex", library_names=[], add_posters=True)]
    return sent


@pytest.mark.parametrize("title", ["Dune", "Duna"], ids=["one-title", "in-another-language"])
def test_the_new_copy_gets_the_artwork_after_the_wait(plex, monkeypatch, title):
    _with_hd_film(plex)
    logos = _logos_to_plex(plex, monkeypatch)
    plex.scans.append(lambda: plex.libraries["Movies 4K"].append(_uhd_film(title)))

    result = plex.webhook(**NEW_FILM)

    assert (result["message"], logos) == (DONE, [1, 2])


def test_both_known_copies_of_one_library_keep_getting_images_whatever_their_titles(plex, monkeypatch):
    hd, uhd = _with_hd_film(plex), _uhd_film("Duna")
    plex.libraries["Movies"].append(uhd)
    plex.cache("Movies", uhd, title="Duna", normalized_title="duna")
    logos = _logos_to_plex(plex, monkeypatch)

    result = plex.webhook("hd", movieFile={"relativePath": HD, "size": HD_SIZE})

    assert (hd.uploads, uhd.uploads, logos, result["message"]) == (1, 1, [1, 2], DONE)


def test_the_retry_puts_the_artwork_on_the_copy_scanned_since(plex, monkeypatch):
    _with_hd_film(plex)
    logos = _logos_to_plex(plex, monkeypatch)
    plex.webhook(**NEW_FILM)
    plex.libraries["Movies 4K"].append(_uhd_film())

    result = _retry(plex)

    assert (result["success"], 2 in logos) == (True, True)


def test_kometa_posters_with_artwork_in_plex_wait_for_the_new_copy(plex, monkeypatch):
    _with_hd_film(plex)
    logos = _logos_to_plex(plex, monkeypatch)
    plex.cfg.poster_renamerr.apply_method = "kometa"

    result = plex.webhook(**NEW_FILM)

    assert (len(plex.slept), logos, result["message"]) == (3, [1], OWED)
    retried = _retry(plex)
    assert retried["message"].endswith("the next Poster Renamerr run places its images")


def test_artwork_the_older_copy_has_is_still_owed_to_the_new_one(plex, monkeypatch):
    """Adding the film to the second Radarr puts the logo on the HD copy, for its own row."""
    _with_hd_film(plex)
    logos = _logos_to_plex(plex, monkeypatch)
    plex.cfg.poster_renamerr.apply_method = "kometa"
    plex.webhook(event="MovieAdded")

    result = plex.webhook(**NEW_FILM)

    assert (result["message"], logos) == (OWED, [1])
    plex.libraries["Movies 4K"].append(_uhd_film())
    retried = _retry(plex)
    assert (retried["success"], 2 in logos) == (True, True)


def test_artwork_is_retried_when_only_the_poster_server_is_off(plex, monkeypatch):
    _with_hd_film(plex)
    logos = _logos_to_plex(plex, monkeypatch)
    plex.cfg.instances.plex["other"] = InstanceDetail(url="http://other", api="x", enabled=False)
    plex.cfg.poster_renamerr.plex_scope = [PlexScope(instance="other", library_names=[], add_posters=True)]

    result = plex.webhook(**NEW_FILM)

    assert (result["message"], logos) == (OWED, [1])


@pytest.mark.parametrize("posters", ["plex", "kometa"])
def test_a_retry_notifies_only_of_what_it_uploads(plex, monkeypatch, posters):
    _with_hd_film(plex)
    _logos_to_plex(plex, monkeypatch)
    plex.cfg.poster_renamerr.apply_method = posters
    plex.webhook(**NEW_FILM)
    sent = len(plex.notices)

    failed = [_retry(plex)["success"] for _ in range(2)]

    assert (sent, failed, len(plex.notices)) == (2, [False, False], 2)
    plex.libraries["Movies 4K"].append(_uhd_film())
    retried = _retry(plex)
    assert (retried["success"], len(plex.notices)) == (True, 4 if posters == "plex" else 3)


def test_a_library_that_stops_answering_after_the_wait_is_retried(plex):
    hd, uhd = _with_hd_film(plex), _uhd_film()
    plex.libraries["Movies 4K"].append(uhd)
    waited = []

    def broken(name, guid):  # the wait asks by title first, and finds the file
        waited.append(name)
        return name == "Movies 4K" and waited.count(name) > 1

    plex.broken = broken

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads) == (1, 0)
    assert result["message"] == f"{DONE} (Plex upload failed; retry queued)"
    plex.broken = lambda *_a: False
    retried = _retry(plex)
    assert (retried["success"], hd.uploads, uhd.uploads) == (True, 1, 1)


@pytest.mark.parametrize("change", [lambda _plex: None, _cache_lacks_the_film], ids=["cached", "not-cached"])
def test_each_webhook_during_a_silent_library_queues_a_retry(plex, change):
    """The first one uploads to the library that answers, the second has nothing to send there."""
    hd = _with_hd_film(plex)
    change(plex)
    plex.broken = lambda name, _guid: name == "Movies 4K"

    results = [plex.webhook(**{**NEW_FILM, "isUpgrade": True}) for _ in range(2)]

    owed = f"{DONE} (Plex upload failed; retry queued)"
    assert ([result["message"] for result in results], hd.uploads) == ([owed, owed], 1)


def test_a_library_read_in_part_keeps_the_copies_the_cache_knows(plex):
    first, second = _with_hd_film(plex), _film(3, "/data/hd/movies/Duna/Duna.mkv", 1, "Duna")
    plex.libraries["Movies"].append(second)
    plex.cache("Movies", second, title="Duna", normalized_title="duna")
    plex.broken = lambda _name, guid: guid is not None

    plex.webhook(**{**NEW_FILM, "isUpgrade": True})

    assert (first.uploads, second.uploads) == (1, 1)


def _with_hd_show(plex):
    for season in ("", " - Season 1"):
        (plex.drive / f"Dune (2021) {{tvdb-121361}}{season}.jpg").write_bytes(b"poster")
    hd = _show(1, "/data/hd/tv/Dune (2021)", s1=["hd1.mkv"])
    plex.libraries.update({"TV": [hd], "TV 4K": []})
    plex.cache("TV", hd)
    plex.cache("TV", hd._listed[0], season_number=1, plex_guid=hd.guid)
    return hd


def _episode(name):
    return {"relativePath": f"Season 01/{name}", "size": 1000}


SEASON_1 = {"episodes": [{"seasonNumber": 1}]}


@pytest.mark.parametrize(
    "files",
    [
        {"episodeFile": _episode("uhd1.mkv")},
        {"episodeFiles": [{"relativePath": "Season 01\\uhd9.mkv"}, {"relativePath": "Season 01\\uhd1.mkv"}]},
    ],
    ids=["on-import", "import-complete-on-windows"],
)
def test_the_new_copy_of_a_season_gets_its_posters(plex, files):
    hd, uhd = _with_hd_show(plex), _show(2, "/data/uhd/tv/Dune (2021)", s1=["uhd1.mkv"])
    plex.scans.append(lambda: plex.libraries["TV 4K"].append(uhd))

    result = plex.webhook("tv-uhd", **SEASON_1, **files)

    assert (result["message"], len(plex.slept)) == (DONE, 1)
    assert [item.uploads for item in (hd, hd._listed[0], uhd, uhd._listed[0])] == [1, 1, 1, 1]
    with plex.db() as db:
        season = db.media.get_by_title_year_instance("Dune", 2021, "tv-uhd")[1]
    assert season["uploaded_items"] == '{"plex/TV": "11:plex://show/dune", "plex/TV 4K": "21:plex://show/dune"}'


@pytest.mark.parametrize("season, waits", [(1, 0), (2, 3)], ids=["same-season", "other-season"])
def test_an_import_waits_for_nothing_while_plex_has_an_earlier_episode_of_the_season(plex, season, waits):
    _with_hd_show(plex)
    plex.libraries["TV 4K"].append(_show(2, "/data/uhd/tv/Dune (2021)", s1=["uhd1.mkv"]))
    plex.earlier = [{**_episode("uhd1.mkv"), "seasonNumber": season}]

    plex.webhook("tv-uhd", **SEASON_1, episodeFile=_episode("uhd2.mkv"))

    assert len(plex.slept) == waits


def test_a_season_file_list_sonarr_refuses_leaves_the_import_itself_to_wait_for(plex, monkeypatch):
    _with_hd_show(plex)
    uhd = _show(2, "/data/uhd/tv/Dune (2021)", s1=["uhd1.mkv"])
    plex.scans.append(lambda: plex.libraries["TV 4K"].append(uhd))
    plex.earlier = ARRPermanentError("404")

    result = plex.webhook("tv-uhd", **SEASON_1, episodeFile=_episode("uhd1.mkv"))

    assert (result["message"], len(plex.slept), uhd._listed[0].uploads) == (DONE, 1, 1)


def _cache_lacks_the_show(plex):
    _cache_lacks_the_film(plex)


@pytest.mark.parametrize("change", [lambda _plex: None, _cache_lacks_the_show], ids=["cached", "not-cached"])
@pytest.mark.parametrize("season, poster", [(2, "Season 2"), (0, "Specials")])
def test_a_season_only_the_new_copy_has_is_no_failure(plex, change, season, poster):
    hd = _with_hd_show(plex)
    change(plex)
    (plex.drive / f"Dune (2021) {{tvdb-121361}} - {poster}.jpg").write_bytes(b"poster")
    uhd = _show(2, "/data/uhd/tv/Dune (2021)", **{f"s{season}": ["uhd1.mkv", "uhd2.mkv"]})
    plex.scans.append(lambda: plex.libraries["TV 4K"].append(uhd))

    results = [
        plex.webhook("tv-uhd", episodes=[{"seasonNumber": season}], episodeFile=_episode(name))
        for name in ("uhd1.mkv", "uhd2.mkv")
    ]

    assert [result["message"] for result in results] == [DONE, DONE]
    assert (hd.uploads, uhd.uploads, uhd._listed[0].uploads) == (1, 1, 1)
    assert (len(plex.slept), _queued(plex)) == (1, [])


def test_a_new_season_of_a_show_plex_titles_differently_gets_its_poster(plex):
    hd = _show(1, "/data/hd/tv/Dune (2021)", s2=["hd1.mkv"])
    hd.title = "Duna"
    plex.libraries["TV"] = [hd]
    plex.cache("TV", hd, title="Duna", normalized_title="duna")
    (plex.drive / "Dune (2021) {tvdb-121361} - Season 2.jpg").write_bytes(b"poster")

    result = plex.webhook("tv-hd", episodes=[{"seasonNumber": 2}], episodeFile=_episode("hd1.mkv"))

    assert (result["message"], hd._listed[0].uploads) == (DONE, 1)


def test_a_season_the_cache_lacks_is_still_told_apart_by_its_size(plex):
    plex.libraries.update({"TV": [_show(1, "/data/hd/tv/Dune (2021)", s2=["e.mkv"])], "TV 4K": []})
    plex.cache("TV", plex.libraries["TV"][0])

    plex.webhook("tv-uhd", episodes=[{"seasonNumber": 2}], episodeFile={**_episode("e.mkv"), "size": 7})

    assert len(plex.slept) == 3


def test_a_season_no_library_has_is_retried(plex):
    _with_hd_show(plex)
    (plex.drive / "Dune (2021) {tvdb-121361} - Season 2.jpg").write_bytes(b"poster")

    result = plex.webhook("tv-uhd", episodes=[{"seasonNumber": 2}], episodeFile=_episode("uhd1.mkv"))

    assert result["message"] == f"{DONE} (Plex upload failed; retry queued)"


def test_a_season_the_other_copy_lacks_is_no_failure(plex):
    """The 4K show has season 2 only; the HD one gets a file of season 1, twice."""
    hd = _with_hd_show(plex)
    plex.libraries["TV 4K"].append(_show(2, "/data/uhd/tv/Dune (2021)", s2=["uhd.mkv"]))

    results = [plex.webhook("tv-hd", **SEASON_1, episodeFile=_episode("hd1.mkv")) for _ in range(2)]

    assert [result["message"] for result in results] == [DONE, DONE]
    assert (hd._listed[0].uploads, _queued(plex)) == (1, [])


def test_a_show_whose_seasons_cannot_be_read_is_retried(plex):
    hd, uhd = _with_hd_show(plex), _show(2, "/data/uhd/tv/Dune (2021)", s1=["uhd1.mkv"])
    plex.libraries["TV 4K"].append(uhd)
    uhd.seasons = _seasons_once(uhd)

    result = plex.webhook("tv-uhd", **SEASON_1, episodeFile=_episode("uhd1.mkv"))

    assert result["message"] == f"{DONE} (Plex upload failed; retry queued)"
    assert (hd._listed[0].uploads, uhd._listed[0].uploads) == (1, 0)


def _seasons_once(show):
    """The wait reads the seasons; the upload's read fails."""
    answers = [show._listed]

    def seasons(**_kwargs):
        if not answers:
            raise TimeoutError("seasons")
        return answers.pop()

    return seasons


def test_a_known_copy_still_loses_the_overlay_label_of_kometa(plex, monkeypatch):
    hd, removed = _with_hd_film(plex), []
    plex.cache("Movies", hd, labels=["Overlay"])
    monkeypatch.setattr("backend.util.plex.PlexClient.remove_label",
                        lambda _self, entry, label, *_a: removed.append((entry["plex_id"], label)))

    plex.webhook(**{**NEW_FILM, "isUpgrade": True})

    assert removed == [("1", "Overlay")]
