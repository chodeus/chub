"""A webhook with two Plex servers, or with the title imported by another instance meanwhile."""

from datetime import datetime, timedelta, timezone

import pytest

from backend.util import poster_jobs
from backend.util.config import InstanceDetail, PlexScope
from backend.util.upload_posters import PosterUploader
from tests.conftest import StubLogger
from tests.test_webhook_second_copy import (
    DONE,
    HD_SIZE,
    NEW_FILM,
    OWED,
    SEASON_1,
    UHD_SIZE,
    _cache_lacks_the_film,
    _episode,
    _film,
    _forget_hd,
    _logos_to_plex,
    _no_poster,
    _queued,
    _retry,
    _show,
    _uhd_film,
    _with_hd_film,
    _with_hd_show,
)
from tests.test_webhook_second_copy import plex as plex  # noqa: PLC0414


def _other_server(plex, images=True):
    """A second Plex server with its own HD copy of the film."""
    hd = _film(8, "/data/other/movies/Dune (2021)/Dune (2021) Bluray-1080p.mkv", 8_000)
    plex.other["Films"] = [hd]
    plex.cache("Films", hd, instance_name="other")
    plex.cfg.instances.plex["other"] = InstanceDetail(url="http://other", api="x")
    if images:
        scope = PlexScope(instance="other", library_names=[], add_posters=True)
        plex.cfg.poster_renamerr.plex_scope.append(scope)
    return hd


def test_a_server_that_gets_no_images_does_not_end_the_wait(plex):
    hd, uhd = _with_hd_film(plex), _uhd_film()
    _other_server(plex, images=False)
    plex.other["Films"].append(_uhd_film())
    plex.scans.append(lambda: plex.libraries["Movies 4K"].append(uhd))

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads, len(plex.slept), result["message"]) == (1, 1, 1, DONE)


def test_a_server_that_lists_the_new_copy_later_gets_the_poster_then(plex):
    _with_hd_film(plex)
    _other_server(plex)
    here, there = _uhd_film(), _uhd_film()
    plex.libraries["Movies 4K"].append(here)
    before = datetime.now(timezone.utc)

    result = plex.webhook(**NEW_FILM)

    assert (result["message"], here.uploads) == (DONE, 1)
    [job] = _queued(plex)
    assert datetime.fromisoformat(job["scheduled_at"]) >= before + timedelta(minutes=10)
    plex.other["Films"].append(there)
    retried = _retry(plex)
    assert (retried["success"], here.uploads, there.uploads) == (True, 1, 1)


def test_a_server_that_never_lists_the_new_copy_is_no_failure(plex):
    _with_hd_film(plex)
    _other_server(plex)
    plex.libraries["Movies 4K"].append(_uhd_film())
    plex.webhook(**NEW_FILM)

    result = _retry(plex)

    assert (result["success"], len(_queued(plex))) == (True, 1)


def test_servers_that_all_list_the_new_copy_need_no_second_upload(plex):
    _with_hd_film(plex)
    _other_server(plex)
    for library in (plex.libraries["Movies 4K"], plex.other["Films"]):
        library.append(_uhd_film())

    result = plex.webhook(**NEW_FILM)

    assert (result["message"], plex.slept, _queued(plex)) == (DONE, [], [])


def test_servers_that_all_list_the_film_under_another_title_need_no_second_upload(plex):
    here, there = _with_hd_film(plex), _other_server(plex)
    _cache_lacks_the_film(plex)
    here.title = there.title = "Dune: Part One"

    result = plex.webhook("hd")

    assert (result["message"], here.uploads, there.uploads, _queued(plex)) == (DONE, 1, 1, [])


def _other_lacks_the_film(plex):
    _other_server(plex)
    plex.other["Films"].clear()
    with plex.db() as db:
        db.plex.execute_query(
            "UPDATE plex_media_cache SET title = 'Arrival', normalized_title = 'arrival', guids = '{}'"
            " WHERE instance_name = 'other'"
        )


def test_a_show_with_the_films_name_is_not_the_film_the_slower_server_lacks(plex):
    here = _with_hd_film(plex)
    _other_lacks_the_film(plex)
    plex.other["TV"] = [_show(9, "/data/other/tv/Dune (2021)", s1=["S01E01.mkv"])]

    result = plex.webhook("hd")

    assert (result["message"], here.uploads, len(_queued(plex))) == (DONE, 1, 1)


@pytest.mark.parametrize("payload", [{}, NEW_FILM], ids=["any-copy", "new-copy"])
def test_a_film_one_server_lacks_is_no_failure_and_reaches_it_later(plex, payload):
    _with_hd_film(plex)
    plex.libraries["Movies 4K"].append(_uhd_film())
    _other_lacks_the_film(plex)

    result = plex.webhook(**payload)

    assert (result["message"], len(plex.notices), len(_queued(plex))) == (DONE, 1, 1)
    there = _film(8, "/data/other/movies/Dune (2021)/Dune.mkv", 1)
    plex.other["Films"].append(there)
    retried = _retry(plex)
    assert (retried["success"], there.uploads) == (True, 1)


def test_a_server_that_never_gets_the_film_fails_no_job(plex):
    _with_hd_film(plex)
    _other_lacks_the_film(plex)
    plex.webhook("hd")

    result = _retry(plex)

    assert (result["success"], len(_queued(plex)), len(plex.notices)) == (True, 1, 1)


@pytest.mark.parametrize("payload", [{}, NEW_FILM], ids=["any-copy", "new-copy"])
def test_a_server_that_lists_the_import_while_the_other_gets_the_poster_is_reached_later(plex, monkeypatch, payload):
    hd, uhd, there = _with_hd_film(plex), _uhd_film(), _uhd_film()
    plex.libraries["Movies 4K"].append(uhd)
    _other_lacks_the_film(plex)
    plex.cfg.poster_renamerr.plex_scope.reverse()  # the other server's turn comes first
    upload = type(hd).uploadPoster

    def upload_and_scan(item, **kwargs):
        upload(item, **kwargs)
        plex.other["Films"][:] = [there]

    monkeypatch.setattr(type(hd), "uploadPoster", upload_and_scan)

    result = plex.webhook(**payload)

    assert (result["message"], uhd.uploads, there.uploads) == (DONE, 1, 0)
    retried = _retry(plex)
    assert (retried["success"], there.uploads) == (True, 1)


def _finish(plex):
    """The worker is done with the job it ran."""
    with plex.db() as db:
        db.worker.execute_query("DELETE FROM jobs WHERE status = 'running'")


def test_a_copy_one_server_lists_only_after_the_retry_reaches_it_too(plex):
    _with_hd_film(plex)
    _other_server(plex)
    plex.webhook(**NEW_FILM)
    plex.libraries["Movies 4K"].append(_uhd_film())
    _retry(plex)
    _finish(plex)
    there = _uhd_film()
    plex.other["Films"].append(there)

    result = _retry(plex)

    assert (result["success"], there.uploads, len(_queued(plex))) == (True, 1, 1)


def test_a_film_both_servers_list_after_the_wait_reaches_the_slower_one_too(plex):
    hd = _with_hd_film(plex)
    _forget_hd(plex)
    _other_lacks_the_film(plex)
    plex.libraries["Movies"].clear()
    _cache_lacks_the_film(plex)
    plex.webhook("hd")
    plex.libraries["Movies"].append(hd)
    first = _retry(plex)
    _finish(plex)
    there = _film(8, "/data/other/movies/Dune (2021)/Dune.mkv", 1)
    plex.other["Films"].append(there)

    second = _retry(plex)

    assert (first["success"], second["success"], hd.uploads, there.uploads) == (True, True, 1, 1)


def _busy_until_the_upload(plex, monkeypatch, *libraries):
    """Searches of ``libraries`` time out until CHUB starts to place the images."""
    plex.broken = lambda name, _guid: name in libraries
    place = poster_jobs._adhoc_rename_and_post

    def answer_and_place(*args, **kwargs):
        plex.broken = lambda *_a: False
        return place(*args, **kwargs)

    monkeypatch.setattr(poster_jobs, "_adhoc_rename_and_post", answer_and_place)


def test_a_film_plex_was_too_busy_to_show_reaches_the_slower_server_too(plex, monkeypatch):
    hd = _with_hd_film(plex)
    _other_lacks_the_film(plex)
    _busy_until_the_upload(plex, monkeypatch, "Movies", "Movies 4K", "Films")

    result = plex.webhook("hd")

    assert (result["message"], len(plex.slept), hd.uploads, len(_queued(plex))) == (DONE, 3, 1, 1)
    there = _film(8, "/data/other/movies/Dune (2021)/Dune.mkv", 1)
    plex.other["Films"].append(there)
    retried = _retry(plex)
    assert (retried["success"], hd.uploads, there.uploads) == (True, 1, 1)


def test_a_retry_that_plex_was_too_busy_to_check_is_done_when_its_upload_lands(plex, monkeypatch):
    hd = _with_hd_film(plex)
    _forget_hd(plex)
    _other_lacks_the_film(plex)
    plex.libraries["Movies"].clear()
    _cache_lacks_the_film(plex)
    plex.webhook("hd")
    plex.libraries["Movies"].append(hd)
    _busy_until_the_upload(plex, monkeypatch, "Movies", "Movies 4K", "Films")

    retried = _retry(plex)

    assert (retried["success"], hd.uploads) == (True, 1)
    _finish(plex)
    there = _film(8, "/data/other/movies/Dune (2021)/Dune.mkv", 1)
    plex.other["Films"].append(there)
    later = _retry(plex)
    assert (later["success"], there.uploads) == (True, 1)


def test_a_retry_for_a_server_that_was_down_still_looks_for_the_new_copy_there(plex):
    _with_hd_film(plex)
    old = _other_server(plex)
    plex.libraries["Movies 4K"].append(_uhd_film())
    plex.broken = lambda name, _guid: name in ("Films", 8)
    plex.webhook(**NEW_FILM)
    plex.broken = lambda *_a: False

    retried = _retry(plex)
    assert (retried["success"], old.uploads) == (True, 1)
    _finish(plex)
    there = _uhd_film()
    plex.other["Films"].append(there)
    retried = _retry(plex)
    assert (retried["success"], there.uploads) == (True, 1)


def test_a_server_too_busy_to_say_whether_it_has_the_film_is_reached_later(plex, monkeypatch):
    hd = _with_hd_film(plex)
    _other_lacks_the_film(plex)
    _busy_until_the_upload(plex, monkeypatch, "Films")

    result = plex.webhook("hd")

    assert (result["message"], hd.uploads) == (DONE, 1)
    there = _film(8, "/data/other/movies/Dune (2021)/Dune.mkv", 1)
    plex.other["Films"].append(there)
    retried = _retry(plex)
    assert (retried["success"], there.uploads) == (True, 1)


def test_a_changed_episode_file_is_found_on_a_server_that_had_only_the_show(plex):
    _with_hd_show(plex)
    _other_lacks_the_film(plex)
    shown, new = (_show(key, "/data/other/tv/Dune (2021)", s1=["uhd1.mkv"]) for key in (8, 9))
    plex.cache("TV", shown, instance_name="other")
    plex.other["TV"] = [new]

    result = plex.webhook("tv-uhd", **SEASON_1, episodeFile={**_episode("uhd1.mkv"), "size": 7})

    assert (result["message"], plex.slept, new._listed[0].uploads) == (DONE, [], 1)


def test_a_server_that_does_not_answer_is_named_and_gets_one_retry(plex):
    hd = _with_hd_film(plex)
    _other_server(plex)
    plex.broken = lambda name, _guid: name == "Films"

    result = plex.webhook("hd")

    [job] = _queued(plex)
    soon = datetime.now(timezone.utc) + timedelta(minutes=2)
    assert (hd.uploads, "retry queued" in result["message"]) == (1, True)
    assert datetime.fromisoformat(job["scheduled_at"]) < soon


def test_one_server_is_not_asked_again_after_the_wait(plex, monkeypatch):
    _with_hd_film(plex)
    asked = []
    plex.broken = lambda name, _guid: asked.append(name)
    monkeypatch.setattr("backend.util.poster_jobs._adhoc_rename_and_post", lambda *_a, **_k: {"success": False})

    plex.webhook("hd")

    assert asked == ["Movies"]


def _kometa(plex):
    plex.cfg.asset_renamerr.apply_method = "kometa"


def _artwork_on_its_own(plex):
    plex.cfg.poster_renamerr.run_asset_renamerr = False


@pytest.mark.parametrize("change", [_kometa, _artwork_on_its_own])
def test_images_that_all_go_to_kometa_wait_for_no_file_and_no_server(plex, monkeypatch, change):
    _with_hd_film(plex)
    _other_lacks_the_film(plex)
    _logos_to_plex(plex, monkeypatch)
    plex.cfg.poster_renamerr.apply_method = "kometa"
    change(plex)
    asked = []
    plex.broken = lambda name, _guid: asked.append(name)

    result = plex.webhook(**NEW_FILM)

    assert (result["message"], plex.slept, _queued(plex), asked) == (DONE, [], [], ["Movies"])


def test_a_film_without_a_poster_queues_no_later_upload(plex):
    _with_hd_film(plex)
    _other_lacks_the_film(plex)
    _no_poster(plex)

    result = plex.webhook("hd")

    assert (result["success"], _queued(plex)) == (True, [])


def test_a_poster_server_that_is_off_queues_no_later_upload(plex):
    _with_hd_film(plex)
    _other_lacks_the_film(plex)
    plex.cfg.instances.plex["old"] = InstanceDetail(url="http://old", api="x", enabled=False)
    plex.cfg.poster_renamerr.plex_scope[:] = [PlexScope(instance="old", library_names=[], add_posters=True)]

    result = plex.webhook("hd")

    assert (result["message"], _queued(plex)) == (DONE, [])


def test_a_copy_named_alike_is_told_apart_when_only_the_other_server_is_cached(plex):
    name = "Dune (2021).mkv"
    hd = _film(1, f"/data/hd/movies/Dune (2021)/{name}", HD_SIZE)
    uhd = _film(2, f"/data/uhd/movies/Dune (2021)/{name}", UHD_SIZE)
    _with_hd_film(plex)
    plex.libraries["Movies"] = [hd]
    _cache_lacks_the_film(plex)
    _other_server(plex)
    plex.scans.append(lambda: plex.libraries["Movies 4K"].append(uhd))

    result = plex.webhook(movieFile={"relativePath": name, "size": UHD_SIZE}, isUpgrade=False)

    assert (result["message"], hd.uploads, uhd.uploads) == (DONE, 1, 1)


def _upload(plex, instance, live):
    """The uploader over ``instance``'s rows, with one poster file: ``live`` as for a webhook, else as for a schedule."""
    with plex.db() as db:
        poster = str(plex.drive / "Dune (2021) {tmdb-438631}.jpg")
        db.media.execute_query("UPDATE media_cache SET renamed_file = ?, matched = 1", (poster,))
        ids = [row["id"] for row in db.media.get_by_instance(instance)]
        return PosterUploader(db=db, logger=StubLogger(), manifest={"media_cache": ids}, refresh_plex=False,
                              verify_skips=live).run()


@pytest.mark.parametrize("live", [True, False], ids=["webhook", "scheduled"])
def test_a_season_the_other_server_lacks_fails_no_upload(plex, live):
    hd = _with_hd_show(plex)
    _other_lacks_the_film(plex)
    there = _show(8, "/data/other/tv/Dune (2021)", s2=["ep.mkv"])
    plex.other["TV"] = [there]
    plex.cache("TV", there, instance_name="other")
    plex.webhook("tv-hd", **SEASON_1, episodeFile=_episode("hd1.mkv"))
    with plex.db() as db:
        db.media.execute_query("UPDATE media_cache SET uploaded_items = NULL, file_hash = NULL, file_mtime = NULL")

    result = _upload(plex, "tv-hd", live)

    assert (result["success"], result["payload"]["failed"], hd._listed[0].uploads) == (True, 0, 2)


def test_a_film_no_server_has_fails_beside_one_that_is_there(plex):
    hd = _with_hd_film(plex)
    _other_lacks_the_film(plex)
    with plex.db() as db:
        dune = dict(db.media.get_by_title_year_instance("Dune", 2021, "hd")[0])
        heat = {"title": "Heat", "normalized_title": "heat", "year": 1995, "tmdb_id": 949, "folder": "Heat (1995)"}
        db.media.upsert({**dune, **heat, "alternate_titles": "[]"}, "movie", "radarr", "hd")

    result = _upload(plex, "hd", live=False)

    assert (hd.uploads, result["success"], result["payload"]["failed"]) == (1, False, 2)


def test_a_film_in_a_hidden_library_of_one_server_is_no_failure_on_the_other(plex):
    _with_hd_film(plex)
    _cache_lacks_the_film(plex)
    _other_lacks_the_film(plex)
    plex.cfg.instances.plex["plex"].enabled_libraries = ["Movies 4K"]

    result = _upload(plex, "hd", live=False)

    assert (result["success"], result["payload"]["failed"], result["payload"]["hidden"]) == (True, 0, {"Movies": 1})


def test_a_film_no_server_has_is_still_a_failure(plex):
    _with_hd_film(plex)
    _other_lacks_the_film(plex)
    plex.libraries["Movies"].clear()
    _cache_lacks_the_film(plex)

    result = plex.webhook("hd")

    assert result["message"] == f"{DONE} (Plex upload failed; retry queued)"
    retried = _retry(plex)
    assert (retried["success"], plex.notices) == (False, [])


def test_a_film_added_before_its_download_queues_no_second_upload(plex):
    _with_hd_film(plex)
    _other_lacks_the_film(plex)

    result = plex.webhook(event="MovieAdded")

    assert (result["message"], _queued(plex)) == (DONE, [])


def test_a_server_that_gets_no_images_does_not_end_the_wait_for_a_new_film(plex):
    hd = _with_hd_film(plex)
    _forget_hd(plex)
    _other_server(plex, images=False)
    plex.libraries["Movies"].clear()
    _cache_lacks_the_film(plex)
    plex.scans.append(lambda: plex.libraries["Movies"].append(hd))

    result = plex.webhook("hd")

    assert (hd.uploads, len(plex.slept), result["message"]) == (1, 1, DONE)


def test_a_season_one_server_lacks_is_no_failure(plex):
    hd = _with_hd_show(plex)
    _other_lacks_the_film(plex)
    plex.other["TV"] = [_show(8, "/data/other/tv/Dune (2021)", s2=["ep.mkv"])]

    result = plex.webhook("tv-hd", **SEASON_1, episodeFile=_episode("hd1.mkv"))

    assert (result["message"], hd._listed[0].uploads, len(_queued(plex))) == (DONE, 1, 1)


def _hd_import_during_the_wait(plex):
    """The film is new to both Radarrs; Plex lists the HD file while the 4K webhook waits."""
    _forget_hd(plex)
    hd = _film(1, "/data/hd/movies/Dune (2021)/Dune (2021) Bluray-1080p.mkv", 8_000)
    plex.libraries.update({"Movies": [], "Movies 4K": []})
    plex.cache("Movies", hd)
    _cache_lacks_the_film(plex)

    def scan():
        with plex.db() as db:
            row = dict(db.media.get_by_title_year_instance("Dune", 2021, "uhd")[0])
            db.media.upsert({**row, "alternate_titles": "[]"}, "movie", "radarr", "hd")
        plex.libraries["Movies"].append(hd)

    plex.scans.append(scan)
    return hd


def test_the_copy_of_another_instance_scanned_during_the_wait_does_not_end_it(plex):
    hd, uhd = _hd_import_during_the_wait(plex), _uhd_film()
    plex.scans.append(lambda: plex.libraries["Movies 4K"].append(uhd))

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, uhd.uploads, result["message"], len(plex.slept)) == (1, 1, DONE, 2)


def test_a_copy_still_missing_after_that_scan_is_retried(plex):
    hd = _hd_import_during_the_wait(plex)

    result = plex.webhook(**NEW_FILM)

    assert (hd.uploads, result["message"], len(_queued(plex))) == (1, OWED, 1)


def test_a_season_of_two_sonarrs_is_there_with_any_episode_of_the_import(plex):
    """The HD copy is imported during the wait; of the 4K season Plex lists the earlier episode first."""
    _with_hd_show(plex)
    _cache_lacks_the_film(plex)
    plex.libraries["TV"].clear()
    with plex.db() as db:
        other = dict(db.media.get_by_title_year_instance("Dune", 2021, "tv-hd")[0])
        db.media.clear()
    uhd = _show(2, "/data/uhd/tv/Dune (2021)", s1=["uhd1.mkv"])
    plex.earlier = [_episode("uhd1.mkv")]

    def scan():
        with plex.db() as db:
            db.media.upsert({**other, "alternate_titles": "[]"}, "show", "sonarr", "tv-hd")
        plex.libraries["TV 4K"].append(uhd)

    plex.scans.append(scan)

    result = plex.webhook("tv-uhd", **SEASON_1, episodeFile=_episode("uhd2.mkv"))

    assert (result["message"], len(plex.slept), uhd._listed[0].uploads) == (DONE, 1, 1)


def _server_added(plex):
    _other_server(plex)
    plex.other["Films"].append(_uhd_film())


def _posters_to_kometa(plex):
    plex.cfg.poster_renamerr.apply_method = "kometa"


@pytest.mark.parametrize("change", [_server_added, _posters_to_kometa])
def test_a_retry_looks_on_the_servers_that_get_images_now(plex, change):
    _with_hd_film(plex)
    owed = plex.webhook(**NEW_FILM)
    change(plex)

    retried = _retry(plex)

    assert (owed["message"], retried["success"]) == (OWED, True)
