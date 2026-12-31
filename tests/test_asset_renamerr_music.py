"""Backgrounds of Lidarr's artists and albums from the user's own files, through real runs and plexapi; Plex answers at requests' transport."""

import json
from types import SimpleNamespace

import pytest

from backend.api.posters.matching import apply_artwork, get_artwork_candidates
from backend.modules.asset_renamerr import AssetRenamerr
from backend.modules.unmatched_assets import UnmatchedAssets
from backend.util.config import InstanceDetail
from tests import test_music_uploader as music
from tests.conftest import StubLogger, discord_text
from tests.test_music_uploader import NIRVANA, MusicPlex, lib  # noqa: F401
from tests.test_webhook_music import lidarr  # noqa: F401

ARTIST, ALBUM = "11", "21"


@pytest.fixture
def art(lib, tmp_path, monkeypatch):  # noqa: F811
    """``lib`` with Asset Renamerr on for its Lidarr, and a folder of music art."""
    options = lib.cfg.asset_renamerr
    options.instances = ["lidarr1"]
    options.sources = ["local"]
    options.asset_types = ["logo", "background", "squareart"]
    options.apply_method = "plex"
    options.plex_scope = lib.options.plex_scope
    options.music_source_dirs = [str(tmp_path / "music")]
    lib.art = tmp_path / "music"
    lib.art.mkdir()
    synced = SimpleNamespace(update_arr_database=lambda: None, update_collections_database=lambda: None)
    told = SimpleNamespace(send_notification=lib.sent.append)
    monkeypatch.setattr("backend.modules.asset_renamerr.ChubDB", lambda *a, **k: lib.db())
    monkeypatch.setattr("backend.modules.asset_renamerr.Connector", lambda **k: synced)
    monkeypatch.setattr("backend.modules.asset_renamerr.NotificationManager", lambda *a, **k: told)
    return lib


def _save(rig, path, data=b"mine"):
    file = rig.art / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)


def _add_film(db):
    film = {"title": "Heat", "normalized_title": "heat", "alternate_titles": "[]", "year": 1995, "folder": "Heat (1995)"}
    db.media.upsert({**film, "status": "released", "has_content": 1}, "movie", "radarr", "radarr1")


def _run(rig):
    logger = StubLogger()
    AssetRenamerr(logger=logger).run()
    return logger


def _rows(rig):
    """(title, image type) -> its state, of every row Asset Renamerr recorded."""
    with rig.db() as db:
        titles = {row["id"]: row["title"] for row in db.media.get_all()}
        return {
            (titles[r["target_id"]], r["image_type"]): r["match_status"]
            for r in db.media_asset_matches.get_all()
        }


def _coverage(rig):
    """What Unmatched Assets shows: the artists that lack a background, and the background totals."""
    with rig.db() as db:
        stats = UnmatchedAssets(logger=StubLogger()).get_artwork_stats(db)
    background = stats["types"]["background"]
    lacking = [(row["title"], row["asset_type"], row["missing"]) for row in stats["media"]["unmatched"]]
    return lacking, background["applied"], background["missing"]


@pytest.mark.parametrize("path", ["Nirvana/background.jpg", "Nirvana_background.jpg", "Nirvana - Background.png"])
def test_an_artists_own_background_goes_to_plex(art, path):
    _save(art, path)
    _run(art)
    assert art.plex.items[ARTIST].art == b"mine"
    assert art.plex.items[ALBUM].art is None
    assert _rows(art) == {("Nirvana", "background"): "applied"}
    assert _coverage(art) == ([], 1, 0)


def test_an_albums_own_background_goes_to_that_album(art):
    art.plex.items[ARTIST].art = "agent"
    _save(art, "Nirvana - Nevermind - Background.jpg")
    _run(art)
    assert (art.plex.items[ARTIST].art, art.plex.items[ALBUM].art) == ("agent", b"mine")
    assert _rows(art) == {("Nevermind", "background"): "applied"}
    assert _coverage(art) == ([], 1, 0)


def test_an_artist_that_shows_no_background_is_missing_one_until_plex_has_it(art):
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}
    assert _coverage(art) == ([("Nirvana", "artist", ["background"])], 0, 1)
    art.plex.items[ARTIST].art = "agent"
    _run(art)
    assert (_rows(art), _coverage(art)) == ({}, ([], 0, 0))


def _lose_the_background(rig):
    """CHUB's background, then neither its file nor Plex has it any more."""
    _save(rig, "Nirvana/background.jpg")
    _run(rig)
    assert _coverage(rig) == ([], 1, 0)
    (rig.art / "Nirvana/background.jpg").unlink()
    rig.plex.items[ARTIST].art = None


def test_a_background_plex_no_longer_has_is_missing_again(art):
    _lose_the_background(art)
    _run(art)
    assert _coverage(art) == ([("Nirvana", "artist", ["background"])], 0, 1)


def test_a_background_stays_counted_while_plex_shows_it_or_does_not_answer(art):
    _lose_the_background(art)
    art.plex.items[ARTIST].art = b"mine"
    _run(art)
    assert _coverage(art) == ([], 1, 0)
    art.plex.items[ARTIST].art = None
    art.plex.broken["GET", "/library/sections/5/all"] = 500
    _run(art)
    assert _coverage(art) == ([], 1, 0)


def test_a_film_without_a_file_stays_counted_in_a_run_with_music(art):
    art.cfg.asset_renamerr.instances = ["radarr1", "lidarr1"]
    with art.db() as db:
        _add_film(db)
        [film] = [row["id"] for row in db.media.get_all() if row["title"] == "Heat"]
        db.media_asset_matches.upsert(
            target_kind="media", target_id=film, image_type="background", match_status="applied"
        )
    _run(art)
    rows = _rows(art)
    assert (rows["Heat", "background"], rows["Nirvana", "background"]) == ("applied", "missing")


def test_a_kometa_run_keeps_the_count_of_an_artist_whose_files_went(art, tmp_path):
    options = art.cfg.asset_renamerr
    options.apply_method, options.destination_dir = "kometa", str(tmp_path / "out")
    options.asset_folders = True
    _save(art, "Nirvana/background.jpg")
    _run(art)
    for file in (art.art / "Nirvana/background.jpg", tmp_path / "out/Nirvana/background.jpg"):
        file.unlink()
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "applied"}


def test_a_background_an_import_places_during_the_run_stays_counted(art, monkeypatch):
    _lose_the_background(art)
    listed = AssetRenamerr._backgrounds_shown

    def then_an_import(self, artists):
        shown = listed(self, artists)
        with art.db() as db:
            row = db.media_asset_matches.get_all()[0]
            db.media_asset_matches.upsert(
                target_kind="media", target_id=row["target_id"], image_type="background", match_status="applied"
            )
        return shown

    monkeypatch.setattr(AssetRenamerr, "_backgrounds_shown", then_an_import)
    _run(art)
    assert _coverage(art) == ([], 1, 0)


def test_a_picked_background_stays_recorded_when_plex_loses_it(art):
    _lose_the_background(art)
    with art.db() as db:
        row = db.media_asset_matches.get_all()[0]
        db.media_asset_matches.set_user_confirmed("media", row["target_id"], "background", True)
    _run(art)
    with art.db() as db:
        kept = db.media_asset_matches.get_all()[0]
    assert (kept["matched_file"], kept["match_status"]) == (row["matched_file"], "applied")


def _second_server(rig):
    """A second Plex server that has the artist too."""
    second = rig.servers["127.0.0.2"] = MusicPlex()
    second.add("91", "Nirvana", mbid=NIRVANA)
    rig.cfg.instances.plex["plex2"] = InstanceDetail(url="http://127.0.0.2:32400", api="x")
    scope = rig.options.plex_scope[0]
    rig.cfg.asset_renamerr.plex_scope = [scope, scope.model_copy(update={"instance": "plex2"})]
    return second


def test_one_copy_without_a_background_is_enough_to_miss_it(art):
    art.plex.items[ARTIST].art = "agent"
    _second_server(art)
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}


def test_a_listing_that_fails_changes_no_count(art):
    _run(art)
    art.plex.items[ARTIST].art = "agent"
    art.plex.broken["GET", "/library/sections/5/all"] = 500
    logger = _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}
    assert any("did not list its artists" in str(m) for m in logger.messages["warning"])


@pytest.mark.parametrize("picked, warned", [(["Films"], True), (["Films", "Music"], False), ([], False)])
def test_a_run_says_when_no_music_library_is_picked(art, picked, warned):
    scope = art.options.plex_scope[0]
    art.cfg.asset_renamerr.plex_scope = [scope.model_copy(update={"library_names": picked})]
    _save(art, "Nirvana/background.jpg")
    logger = _run(art)
    assert any("pick your music library" in str(m) for m in logger.messages["warning"]) is warned
    assert art.plex.items[ARTIST].art == (None if warned else b"mine")


def test_a_run_with_no_server_to_upload_to_changes_no_count(art):
    _run(art)
    scope = art.options.plex_scope[0]
    art.cfg.asset_renamerr.plex_scope = [scope.model_copy(update={"add_posters": False})]
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}


@pytest.mark.parametrize("column", ["ignored", "user_confirmed"])
def test_an_entry_the_user_ignored_or_locked_stays(art, column):
    _run(art)
    with art.db() as db:
        db.media_asset_matches.execute_query(f"UPDATE media_asset_matches SET {column} = 1")
    del art.plex.items[ARTIST]
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}


@pytest.mark.parametrize("films", ["", "Films"])
def test_a_film_folder_that_is_or_is_in_the_music_folder_still_serves_films(art, tmp_path, films):
    options = art.cfg.asset_renamerr
    options.apply_method, options.asset_folders = "kometa", True
    options.instances, options.destination_dir = ["radarr1", "lidarr1"], str(tmp_path / "out")
    options.source_dirs = [str(art.art / films)]
    with art.db() as db:
        _add_film(db)
    _save(art, f"{films}/Heat (1995)/background.jpg".lstrip("/"))
    _save(art, "Nirvana/background.jpg")
    _run(art)
    placed = sorted(str(f.relative_to(tmp_path / "out")) for f in (tmp_path / "out").rglob("*.jpg"))
    assert placed == ["Heat (1995)/background.jpg", "Nirvana/background.jpg"]


def test_an_artist_plex_does_not_have_is_not_missing_a_background(art):
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}
    del art.plex.items[ARTIST]
    _run(art)
    assert _rows(art) == {}


def test_a_failure_goes_with_the_file_that_caused_it(art):
    art.plex.broken["POST", f"/library/metadata/{ALBUM}/arts"] = 500
    art.plex.items[ARTIST].art = "agent"
    _save(art, "Nirvana - Nevermind - Background.jpg")
    _run(art)
    assert _rows(art) == {("Nevermind", "background"): "failed"}
    with art.db() as db:
        [row] = UnmatchedAssets(logger=StubLogger()).get_artwork_stats(db)["media"]["needs_review"]
    assert (row["title"], row["parent_title"]) == ("Nevermind", "Nirvana")
    (art.art / "Nirvana - Nevermind - Background.jpg").unlink()
    _run(art)
    assert _rows(art) == {}


def test_the_picker_names_the_artist_of_each_file(art):
    for artist in ("Nirvana", "ABBA"):
        _save(art, f"{artist} - Nevermind - Background.jpg")
    _run(art)
    with art.db() as db:
        [row] = [r for r in db.media.get_all() if r["title"] == "Nevermind"]
        listed = get_artwork_candidates(
            row["id"], "background", kind="media", limit=24, logger=StubLogger(), db=db
        )
    offered = json.loads(listed.body)["data"]["candidates"]
    assert {(c["title"], c["parent_title"]) for c in offered} == {("Nevermind", "Nirvana"), ("Nevermind", "ABBA")}


def test_a_kometa_run_counts_the_artist_without_a_file(art, tmp_path):
    options = art.cfg.asset_renamerr
    options.apply_method, options.destination_dir = "kometa", str(tmp_path / "out")
    options.asset_folders = True
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}
    _save(art, "Nirvana/background.jpg")
    _run(art)
    assert (tmp_path / "out/Nirvana/background.jpg").read_bytes() == b"mine"
    assert _rows(art) == {("Nirvana", "background"): "applied"}


def test_missing_rows_of_an_older_version_go(art):
    with art.db() as db:
        ids = {row["title"]: row["id"] for row in db.media.get_all()}
        for title, kind in (("Nevermind", "background"), ("Nirvana", "squareart"), ("Nirvana", "background")):
            db.media_asset_matches.upsert(
                target_kind="media", target_id=ids[title], image_type=kind, match_status="missing"
            )
    _run(art)
    assert _rows(art) == {("Nirvana", "background"): "missing"}


def test_a_picked_background_reaches_plex_and_stays(art):
    _save(art, "Nirvana/background.jpg", b"first")
    _run(art)
    _save(art, "Nirvana - Live - Background.jpg", b"picked")
    _run(art)
    with art.db() as db:
        [row] = [r for r in db.media.get_all() if r["title"] == "Nirvana"]
        listed = get_artwork_candidates(row["id"], "background", kind="media", limit=24, logger=StubLogger(), db=db)
        offered = json.loads(listed.body)["data"]["candidates"]
        [live] = [r for r in db.poster.get_all() if r["file"].endswith("Live - Background.jpg")]
        assert row["title"] in {c["title"] for c in offered}
        apply_artwork(row["id"], "background", poster_id=live["id"], kind="media", logger=StubLogger(), db=db)
    assert art.plex.items[ARTIST].art == b"picked"
    _run(art)
    assert art.plex.items[ARTIST].art == b"picked"


def test_an_import_gets_the_artists_own_background(art, lidarr):  # noqa: F811
    art.options.run_asset_renamerr = True
    (art.drive / "Nirvana").mkdir()
    (art.drive / "Nirvana/background.jpg").write_bytes(b"mine")
    art.options.music_source_dirs = [str(art.drive)]
    handled = lidarr.handle()
    assert handled["success"]
    assert art.plex.items[ARTIST].art == b"mine"


FAN = "https://assets.fanart.tv/background.jpg"
FEW = "https://assets.fanart.tv/fewer-likes.jpg"
ADB = "https://r2.theaudiodb.com/fanart.jpg"
BLUR = "0ce8ec5e-7a10-4b0f-8ae1-5cd4d2c0a1f1"


@pytest.fixture
def online(art):
    """``art`` with both sources on; ``has`` says which of them have a background of an artist."""
    art.cfg.asset_renamerr.sources = ["local", "fanart"]

    def has(fanart=(), audiodb=(), mbid=NIRVANA):
        images = [{"url": url, "likes": str(likes)} for url, likes in fanart]
        art.serves(music.FANART + mbid, {"artistbackground": images})
        fields = dict(zip(("strArtistFanart", "strArtistFanart2"), audiodb))
        body = {"artists": [{"strArtistThumb": "https://r2.theaudiodb.com/t.jpg", **fields}]}
        art.serves(f"{music.AUDIODB}/artist-mb.php?i={mbid}", body)

    for url in (FAN, FEW, ADB):
        art.pages[url] = (200, url.encode(), {"Content-Type": "image/jpeg"})
    art.has = has
    has()
    return art


def _online_run(rig):
    """A run 100 hours later on the monotonic clock; ``rig.online`` then holds its requests alone."""
    rig.now += 100 * 3600
    rig.online.clear()
    return _run(rig)


def _summary(logger):
    """What a run's log says of its online backgrounds."""
    [line] = [str(m) for m in logger.messages["info"] if str(m).startswith("Online backgrounds:")]
    return line


def _pick(rig):
    """The user picks a file for Nirvana's background."""
    with rig.db() as db:
        [artist] = [row for row in db.media.get_all() if row["title"] == "Nirvana"]
        db.media_asset_matches.set_user_confirmed("media", artist["id"], "background", True, matched_file="/x.jpg")


def _meanwhile(monkeypatch, happens):
    """``happens`` while CHUB downloads a background."""
    download = music.music_art.MusicArt.download

    def slow(*args, **kwargs):
        found = download(*args, **kwargs)
        happens()
        return found

    monkeypatch.setattr(music.music_art.MusicArt, "download", slow)


def _shows(rig, key=ARTIST):
    """The online picture an artist shows, by its URL."""
    shown = rig.plex.items[key].art
    return shown.decode() if isinstance(shown, bytes) else shown


@pytest.mark.parametrize(
    "found, url, source",
    [
        ({"fanart": [(FEW, 1), (FAN, 9)], "audiodb": [ADB]}, FAN, "fanart"),
        ({"audiodb": [ADB]}, ADB, "audiodb"),
        ({"audiodb": [None, ADB]}, ADB, "audiodb"),
    ],
)
def test_an_artist_without_a_background_gets_an_online_one(online, found, url, source):
    online.has(**found)
    _run(online)
    assert _shows(online) == url
    assert online.plex.items[ALBUM].art is None
    assert _rows(online) == {("Nirvana", "background"): "applied"}
    with online.db() as db:
        [row] = db.media_asset_matches.get_all()
    assert (row["source"], row["matched_url"], row["applied_libraries"]) == (source, url, '["plex1/Music"]')
    [sent] = online.sent
    name = {"fanart": "fanart.tv", "audiodb": "TheAudioDB"}[source]
    assert discord_text("asset_renamerr", sent) == {"Backgrounds: 1 applied": f"1 from {name}\n• Nirvana"}


def test_a_background_plex_shows_is_never_replaced(online):
    online.has(fanart=[(FAN, 1)])
    online.plex.items[ARTIST].art = "agent"
    _run(online)
    assert (_shows(online), online.online) == ("agent", [])


def test_only_the_copy_without_a_background_gets_one(online):
    online.has(fanart=[(FAN, 1)])
    second = _second_server(online)
    online.plex.items[ARTIST].art = "agent"
    _run(online)
    assert (_shows(online), second.items["91"].art) == ("agent", FAN.encode())
    assert online.online.count(FAN) == 1


def test_a_background_somebody_sets_during_the_download_stays(online, monkeypatch):
    online.has(fanart=[(FAN, 1)])
    _meanwhile(monkeypatch, lambda: setattr(online.plex.items[ARTIST], "art", "theirs"))
    _run(online)
    assert (_shows(online), online.sent[0]["background"]) == ("theirs", [])


def _picked_file(rig):
    with rig.db() as db:
        [row] = db.media_asset_matches.get_all()
    return row["matched_file"]


def test_a_pick_made_during_the_download_stays(online, monkeypatch):
    online.has(fanart=[(FAN, 1)])
    _meanwhile(monkeypatch, lambda: _pick(online))
    _run(online)
    assert (_shows(online), _picked_file(online)) == (None, "/x.jpg")


def test_a_pick_made_during_the_upload_stays(online, monkeypatch):
    online.has(fanart=[(FAN, 1)])
    answer = online.plex.answer

    def slow(request):
        if request.method == "POST":
            _pick(online)
        return answer(request)

    monkeypatch.setattr(online.plex, "answer", slow)
    _run(online)
    assert _picked_file(online) == "/x.jpg"


def test_a_background_marked_as_not_needed_is_not_fetched(online):
    online.has(fanart=[(FAN, 1)])
    with online.db() as db:
        [artist] = [row for row in db.media.get_all() if row["title"] == "Nirvana"]
        db.media_asset_matches.upsert(
            target_kind="media", target_id=artist["id"], image_type="background", match_status="missing"
        )
        db.media_asset_matches.execute_query("UPDATE media_asset_matches SET ignored=1")
    _run(online)
    assert (_shows(online), online.online) == (None, [])


def test_a_pick_whose_file_is_gone_stays_a_pick(online, tmp_path):
    online.has(fanart=[(FAN, 1)])
    with online.db() as db:
        [artist] = [row for row in db.media.get_all() if row["title"] == "Nirvana"]
        db.media_asset_matches.upsert(
            target_kind="media",
            target_id=artist["id"],
            image_type="background",
            source="local",
            matched_file=str(tmp_path / "unmounted/background.jpg"),
            match_status="applied",
        )
        db.media_asset_matches.execute_query("UPDATE media_asset_matches SET user_confirmed=1")
    _run(online)
    assert (_shows(online), online.online) == (None, [])


def test_a_pick_in_one_lidarr_holds_for_the_artist_in_another(online, tmp_path):
    online.has(fanart=[(FAN, 1)])
    online.cfg.instances.lidarr["lidarr2"] = online.cfg.instances.lidarr["lidarr1"]
    online.cfg.asset_renamerr.instances = ["lidarr1", "lidarr2"]
    online.add_row("Nirvana", NIRVANA, lidarr="lidarr2")
    with online.db() as db:
        artist = next(row for row in db.media.get_all() if (row["title"], row["instance_name"]) == ("Nirvana", "lidarr1"))
        db.media_asset_matches.upsert(
            target_kind="media",
            target_id=artist["id"],
            image_type="background",
            matched_file=str(tmp_path / "unmounted/background.jpg"),
            match_status="failed",
        )
        db.media_asset_matches.execute_query("UPDATE media_asset_matches SET user_confirmed=1")
    _run(online)
    assert (_shows(online), online.online) == (None, [])


def test_two_artists_of_one_name_leave_their_plex_item_alone(online):
    online.plex.items[ARTIST].mbid = None
    online.add_row("Nirvana", BLUR)
    online.has(fanart=[(FAN, 1)])
    online.has(fanart=[(FEW, 1)], mbid=BLUR)
    logger = _run(online)
    assert (_shows(online), online.online) == (None, [])
    assert "2 skipped, another has the same name" in _summary(logger)


def test_a_namesake_without_music_does_not_count(online):
    online.plex.items[ARTIST].mbid = None
    online.add_row("Nirvana", BLUR, has_content=0)
    online.has(fanart=[(FAN, 1)])
    _run(online)
    assert _shows(online) == FAN


def test_a_source_that_refuses_its_key_makes_way_for_the_next(online):
    online.has(fanart=[(FAN, 1)], audiodb=[ADB])
    online.pages[music.FANART + NIRVANA] = (401, b"", {})
    _run(online)
    assert _shows(online) == ADB


def test_no_answer_is_not_reported_as_no_background(online):
    online.cfg.audiodb.client_key = ""
    online.pages[music.FANART + NIRVANA] = (401, b"", {})
    logger = _run(online)
    assert "no source has one of 0 artists" in _summary(logger)
    assert "1 artist left for the next run" in _summary(logger)


def test_without_a_fanart_key_the_log_does_not_say_local_only(online):
    online.cfg.fanart.client_key = ""
    online.has(audiodb=[ADB])
    logger = _run(online)
    assert _shows(online) == ADB
    assert any("This run gets nothing from fanart.tv" in str(m) for m in logger.messages["info"])


def test_an_artist_a_source_was_not_asked_about_keeps_no_miss(online):
    artists = [NIRVANA, *(f"0000000{n}-7a10-4b0f-8ae1-5cd4d2c0a1f1" for n in range(4))]
    for n, mbid in enumerate(artists[1:]):
        online.plex.add(f"4{n}", f"Artist {n}", mbid=mbid)
        online.add_row(f"Artist {n}", mbid)
    for mbid in artists:
        online.pages[music.FANART + mbid] = (503, b"", {})
    logger = _run(online)
    with online.db() as db:
        assert len(db.music_images.missed()) == 3
    assert "5 artists left for the next run" in _summary(logger)


def test_a_cancelled_run_says_who_is_left(online, monkeypatch):
    online.has(fanart=[(FAN, 1)])
    asked = iter([False, False])
    monkeypatch.setattr(AssetRenamerr, "is_cancelled", lambda self: next(asked, True))
    logger = _run(online)
    assert _shows(online) is None
    assert "1 artist left for the next run" in _summary(logger)


def test_the_progress_bar_leaves_room_for_the_online_backgrounds(online, monkeypatch):
    for n in range(19):
        mbid = f"000000{n:02}-7a10-4b0f-8ae1-5cd4d2c0a1f1"
        online.plex.add(f"4{n}", f"Artist {n}", mbid=mbid)
        online.add_row(f"Artist {n}", mbid)
    told = []
    monkeypatch.setattr(AssetRenamerr, "_report_progress", lambda self, done: told.append((done, bool(online.online))))
    _run(online)
    assert told == [(0, False), (50, False), (75, True), (100, True), (100, True)]


def test_a_run_with_nothing_to_look_up_online_fills_its_bar(online, monkeypatch):
    online.plex.items[ARTIST].art = "agent"
    told = []
    monkeypatch.setattr(AssetRenamerr, "_report_progress", lambda self, done: told.append(done))
    _run(online)
    assert told == [0, 100, 100]


def test_an_import_gets_an_online_background(online, lidarr):  # noqa: F811
    online.options.run_asset_renamerr = True
    online.options.artist_sources = online.options.album_sources = ["local"]
    online.has(fanart=[(FAN, 1)])
    handled = lidarr.handle()
    assert handled["success"]
    assert _shows(online) == FAN


def test_the_next_source_waits_for_one_that_does_not_answer(online):
    online.has(fanart=[(FAN, 1)], audiodb=[ADB])
    answer = online.pages[music.FANART + NIRVANA]
    online.pages[music.FANART + NIRVANA] = (503, b"", {})
    logger = _run(online)
    assert (_shows(online), _rows(online)) == (None, {("Nirvana", "background"): "missing"})
    assert "1 artist left for the next run" in _summary(logger)
    online.pages[music.FANART + NIRVANA] = answer
    _online_run(online)
    assert _shows(online) == FAN


def test_an_artist_no_source_answered_for_comes_last_the_next_day(online):
    online.pages[music.FANART + NIRVANA] = (503, b"", {})
    _run(online)
    online.plex.add("31", "Blur", mbid=BLUR)
    online.add_row("Blur", BLUR)
    online.has(fanart=[(FAN, 1)], mbid=BLUR)
    _online_run(online)
    asked = [url for url in online.online if url.startswith(music.FANART)]
    assert asked[0] == music.FANART + BLUR
    assert _shows(online, "31") == FAN


@pytest.mark.parametrize("page", [(404, b"", {}), (200, b"<html>", {"Content-Type": "text/html"})])
def test_a_background_that_is_gone_makes_way_for_the_next(online, page):
    online.has(fanart=[(FAN, 9), (FEW, 1)])
    online.pages[FAN] = page
    _run(online)
    assert _shows(online) == FEW


def test_a_failed_upload_is_counted_and_tried_again(online):
    online.has(fanart=[(FAN, 1)])
    online.plex.broken["POST", f"/library/metadata/{ARTIST}/arts"] = 500
    _run(online)
    assert _rows(online) == {("Nirvana", "background"): "failed"}
    [entry] = online.sent[0]["background"]
    assert (entry["applied"], entry["failed"], entry["reason"]) == (False, True, "the upload failed (plex1/Music)")
    online.plex.broken.clear()
    _online_run(online)
    assert (_shows(online), _rows(online)) == (FAN, {("Nirvana", "background"): "applied"})


def test_one_failed_copy_of_two_in_a_library_is_not_covered(online):
    online.has(fanart=[(FAN, 1)])
    online.plex.add("12", "Nirvana", mbid=NIRVANA)
    online.plex.broken["POST", f"/library/metadata/{ARTIST}/arts"] = 500
    _run(online)
    assert (_shows(online), _shows(online, "12")) == (None, FAN)
    assert _rows(online) == {("Nirvana", "background"): "failed"}


@pytest.mark.parametrize("why", ["time is up", "it went down"])
def test_a_server_whose_turn_comes_too_late_is_not_covered(online, monkeypatch, why):
    online.has(fanart=[(FAN, 1)])
    second = _second_server(online)
    late = (lambda: online.sleep(3600)) if why == "time is up" else (lambda: setattr(second, "up", False))
    _meanwhile(monkeypatch, late)
    _run(online)
    assert (_shows(online), second.items["91"].art) == (FAN, None)
    assert _rows(online) == {("Nirvana", "background"): "failed"}
    [entry] = online.sent[0]["background"]
    assert (entry["applied"], entry["failed"]) == (True, False)
    assert entry["reason"] == "plex1/Music; waits for the next run (another Plex server)"


def test_a_background_that_can_not_be_had_leaves_the_kept_pictures(online):
    thumb = "https://assets.fanart.tv/thumb.jpg"
    with online.db() as db:
        db.music_images.put("fanart", NIRVANA, {NIRVANA: [thumb]})
    online.pages[music.FANART + NIRVANA] = (503, b"", {})
    _run(online)
    with online.db() as db:
        assert db.music_images.kept("fanart", 7) == {NIRVANA: {NIRVANA: [thumb]}}


def test_nothing_goes_online_while_a_server_does_not_list_its_artists(online):
    online.has(fanart=[(FAN, 1)])
    second = _second_server(online)
    second.broken["GET", "/library/sections/5/all"] = 500
    _run(online)
    assert (_shows(online), second.items["91"].art, online.online) == (None, None, [])


@pytest.mark.parametrize("sources", [["local", "fanart"], ["fanart", "local"]])
def test_the_users_own_file_goes_before_an_online_background(online, sources):
    online.cfg.asset_renamerr.sources = sources
    online.has(fanart=[(FAN, 1)])
    _save(online, "Nirvana/background.jpg")
    _run(online)
    assert (online.plex.items[ARTIST].art, online.online) == (b"mine", [])


def test_a_dry_run_shows_the_online_background_and_uploads_nothing(online):
    online.cfg.asset_renamerr.dry_run = True
    online.has(fanart=[(FAN, 1)])
    logger = _run(online)
    assert (_shows(online), FAN in online.online, _rows(online)) == (None, False, {})
    assert any("1/1 background assets would be applied" in str(m) for m in logger.messages["info"])


def test_an_artist_no_source_has_a_background_of_stays_missing(online):
    logger = _run(online)
    assert _rows(online) == {("Nirvana", "background"): "missing"}
    assert "0 uploaded, 0 failed; no source has one of 1 artist, 0 skipped" in _summary(logger)


def test_a_background_plex_lost_goes_there_again(online):
    online.has(fanart=[(FAN, 1)])
    _run(online)
    online.plex.items[ARTIST].art = None
    _online_run(online)
    assert _shows(online) == FAN


def test_an_answer_kept_without_backgrounds_is_asked_again_once(online):
    online.has(fanart=[(FAN, 1)])
    with online.db() as db:
        db.music_images.put("fanart", NIRVANA, {NIRVANA: ["https://assets.fanart.tv/thumb.jpg"]})
    _run(online)
    assert _shows(online) == FAN
    online.plex.items[ARTIST].art = None
    _online_run(online)
    assert online.online == [FAN]


def test_without_fanart_in_the_sources_nothing_goes_online(online):
    online.cfg.asset_renamerr.sources = ["local"]
    online.has(fanart=[(FAN, 1)])
    _run(online)
    assert (_shows(online), online.online) == (None, [])


def test_kometa_gets_no_online_background(online, tmp_path):
    online.cfg.asset_renamerr.apply_method = "kometa"
    online.cfg.asset_renamerr.destination_dir = str(tmp_path / "out")
    online.has(fanart=[(FAN, 1)])
    _run(online)
    assert (_rows(online), online.online) == ({("Nirvana", "background"): "missing"}, [])
