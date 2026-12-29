"""Tests for the posters.py query methods that moved into the DB interfaces.

Two layers: the new PosterCache / MediaCache / CollectionCache methods against a
real temp database, then the poster handlers whose contract nothing else pinned.
"""

import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.util.config import ChubConfig, ConfigError  # noqa: E402
from backend.util.database import ChubDB  # noqa: E402
from backend.util.path_safety import is_path_allowed  # noqa: E402


class _StubLog:
    """Swallows every log call; get_adapter returns itself."""

    def __getattr__(self, _):
        """Any log method is a no-op."""
        return lambda *a, **k: None

    def get_adapter(self, *_a, **_kw):
        """Adapters are the same sink."""
        return self


@pytest.fixture
def db(tmp_path):
    """A ChubDB backed by a real (temporary) sqlite file."""
    with ChubDB(_StubLog(), db_path=str(tmp_path / "chub.db")) as database:
        yield database


def _client(db):
    """Mount the posters router on a bare app carrying main.py's ConfigError handler."""
    import backend.api.main as apimain
    import backend.api.posters as posters

    app = FastAPI()
    app.state.logger = _StubLog()
    app.state.db = db
    app.add_exception_handler(ConfigError, apimain.handle_config_error)
    app.include_router(posters.router)
    return TestClient(app, raise_server_exceptions=False)


def _seed_poster(db, title, file=None, folder="/src", **fields):
    """Upsert one poster_cache row and return its integer id."""
    path = file or f"/src/{title}.jpg"
    db.poster.upsert(
        {
            "title": title,
            "normalized_title": title.lower(),
            "year": 2021,
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "season_number": None,
            "folder": folder,
            "file": path,
            "asset_type": "movie",
            **fields,
        }
    )
    row = db.poster.execute_query(
        "SELECT id FROM poster_cache WHERE file=?", (path,), fetch_one=True
    )
    return row["id"]


def _seed_media(db, title, instance_name="radarr", original_file=None, **fields):
    """Upsert one media row (optionally matched to a poster file) and return its id."""
    item = {"title": title, "normalized_title": title.lower(), "year": 2021, **fields}
    db.media.upsert(item, "movie", "radarr", instance_name)
    row = db.media.execute_query(
        "SELECT id FROM media_cache WHERE title=? AND instance_name=?",
        (title, instance_name),
        fetch_one=True,
    )
    if original_file:
        db.media.update(
            asset_type="movie",
            title=title,
            year=2021,
            instance_name=instance_name,
            matched_value=1,
            original_file=original_file,
            id=row["id"],
        )
    return row["id"]


# --- PosterCache.get_collections / get_collection ---------------------------


def test_get_collections_orders_by_name_not_insertion(db):
    """The list is name-ascending, so insertion order must not leak through."""
    db.poster.create_collection("Zebra", None, "2026-01-01T00:00:00")
    db.poster.create_collection("Alpha", None, "2026-01-02T00:00:00")

    assert [c["name"] for c in db.poster.get_collections()] == ["Alpha", "Zebra"]


def test_get_collection_returns_the_row_or_none(db):
    """A known id resolves its own row; an unknown id is None, never a stray row."""
    first = db.poster.create_collection("Halloween", "spooky", "2026-01-01T00:00:00")
    db.poster.create_collection("Xmas", "merry", "2026-01-02T00:00:00")

    row = db.poster.get_collection(first)
    assert row["name"] == "Halloween" and row["description"] == "spooky"
    assert db.poster.get_collection(999999) is None


# --- PosterCache.get_collection_posters ------------------------------------


def test_get_collection_posters_is_scoped_and_title_ordered(db):
    """Only this collection's posters come back, title-ascending."""
    zebra = _seed_poster(db, "Zebra")
    alpha = _seed_poster(db, "Alpha")
    other = _seed_poster(db, "Other")
    mine = db.poster.create_collection("Mine", None, "2026-01-01T00:00:00")
    theirs = db.poster.create_collection("Theirs", None, "2026-01-01T00:00:00")
    db.poster.add_collection_item(mine, zebra)
    db.poster.add_collection_item(mine, alpha)
    db.poster.add_collection_item(theirs, other)

    rows = db.poster.get_collection_posters(mine)
    assert [r["title"] for r in rows] == ["Alpha", "Zebra"]
    assert set(rows[0]) == {
        "id",
        "asset_type",
        "title",
        "year",
        "season_number",
        "folder",
        "file",
        "style",
    }


def test_get_collection_posters_drops_membership_rows_with_no_poster(db):
    """The JOIN is the filter: an item pointing at a deleted poster isn't returned."""
    kept = _seed_poster(db, "Kept")
    coll = db.poster.create_collection("Mine", None, "2026-01-01T00:00:00")
    db.poster.add_collection_item(coll, kept)
    db.poster.add_collection_item(coll, 999999)

    assert [r["id"] for r in db.poster.get_collection_posters(coll)] == [kept]


# --- PosterCache.remove_collection_item / delete_collection -----------------


def test_remove_collection_item_reports_the_rows_it_deleted(db):
    """The count is the DB's rowcount, so a repeat removal reports zero."""
    poster = _seed_poster(db, "Dune")
    coll = db.poster.create_collection("Mine", None, "2026-01-01T00:00:00")
    db.poster.add_collection_item(coll, poster)

    assert db.poster.remove_collection_item(coll, poster) == 1
    assert db.poster.remove_collection_item(coll, poster) == 0


def test_remove_collection_item_leaves_the_poster_in_other_collections(db):
    """(collection_id, poster_id) is the unique key — both must be in the WHERE."""
    poster = _seed_poster(db, "Dune")
    mine = db.poster.create_collection("Mine", None, "2026-01-01T00:00:00")
    theirs = db.poster.create_collection("Theirs", None, "2026-01-01T00:00:00")
    db.poster.add_collection_item(mine, poster)
    db.poster.add_collection_item(theirs, poster)

    db.poster.remove_collection_item(mine, poster)
    assert db.poster.get_collection_posters(mine) == []
    assert [r["id"] for r in db.poster.get_collection_posters(theirs)] == [poster]


def test_delete_collection_takes_its_membership_rows_with_it(db):
    """The collection and its items go; a sibling collection is untouched."""
    poster = _seed_poster(db, "Dune")
    doomed = db.poster.create_collection("Doomed", None, "2026-01-01T00:00:00")
    keeper = db.poster.create_collection("Keeper", None, "2026-01-01T00:00:00")
    db.poster.add_collection_item(doomed, poster)
    db.poster.add_collection_item(keeper, poster)

    db.poster.delete_collection(doomed)
    assert db.poster.get_collection(doomed) is None
    assert db.poster.get_collection_posters(doomed) == []
    assert [r["id"] for r in db.poster.get_collection_posters(keeper)] == [poster]


# --- PosterCache.added_since -----------------------------------------------


def test_added_since_reads_the_cutoff_as_an_instant_not_a_string(db):
    """created_at is stored in UTC; a cutoff in another offset must be converted first."""
    _seed_poster(db, "Later", created_at="2026-01-05T10:00:00+00:00")
    _seed_poster(db, "Earlier", created_at="2026-01-05T08:00:00+00:00")

    # 17:00+08:00 is 09:00 UTC, but a TEXT compare reads "17" as after both rows.
    rows = db.poster.added_since("2026-01-05T17:00:00+08:00")
    assert [r["title"] for r in rows] == ["Later"]


# --- MediaCache / CollectionCache approve_match + reopen_for_review ---------


def test_approve_match_promotes_the_row_and_clears_conflicts(db):
    """Approval writes matched/1.0 and empties the conflict list."""
    mid = _seed_media(db, "Dune")
    db.media.update(
        asset_type="movie",
        title="Dune",
        year=2021,
        instance_name="radarr",
        match_status="needs_review",
        match_confidence=0.4,
        conflict_ids='[{"tmdb_id": 1}]',
        id=mid,
    )

    db.media.approve_match(mid)

    row = db.media.get_by_id(mid)
    assert row["match_status"] == "matched"
    assert row["match_confidence"] == 1.0
    assert row["conflict_ids"] == "[]"


def test_approve_match_touches_only_the_requested_media_row(db):
    """The WHERE carries the row id — a sibling keeps its review state."""
    target = _seed_media(db, "Dune")
    bystander = _seed_media(db, "Sicario")
    for mid in (target, bystander):
        db.media.reopen_for_review(mid)

    db.media.approve_match(target)

    assert db.media.get_by_id(bystander)["match_status"] == "needs_review"


def test_reopen_for_review_sends_a_media_row_back(db):
    """Unlocking flips match_status back to needs_review."""
    mid = _seed_media(db, "Dune")
    db.media.approve_match(mid)

    db.media.reopen_for_review(mid)

    assert db.media.get_by_id(mid)["match_status"] == "needs_review"


def test_collection_approve_and_reopen_round_trip(db):
    """CollectionCache carries the same pair against collections_cache."""
    db.collection.upsert({"title": "Marvel", "library_name": "Movies"}, "plex1")
    cid = db.collection.get_by_title_and_instance("Marvel", "plex1", "Movies")["id"]

    db.collection.approve_match(cid)
    row = db.collection.get_by_id(cid)
    assert row["match_status"] == "matched" and row["match_confidence"] == 1.0
    assert row["conflict_ids"] == "[]"

    db.collection.reopen_for_review(cid)
    assert db.collection.get_by_id(cid)["match_status"] == "needs_review"


def test_approve_and_reopen_move_the_lock_in_the_same_statement(db):
    """Each transition writes match_status and user_confirmed together, not in two."""
    mid = _seed_media(db, "Dune")

    calls = []
    real = db.media.execute_query
    db.media.execute_query = lambda q, *a, **k: (calls.append(q), real(q, *a, **k))[1]
    try:
        db.media.approve_match(mid)
        approve_writes = [q for q in calls if q.strip().upper().startswith("UPDATE")]
        calls.clear()
        db.media.reopen_for_review(mid)
        reopen_writes = [q for q in calls if q.strip().upper().startswith("UPDATE")]
    finally:
        db.media.execute_query = real

    assert len(approve_writes) == 1, "approve must not split state and lock"
    assert len(reopen_writes) == 1, "reopen must not split state and lock"


def test_approve_locks_the_row_and_reopen_releases_it(db):
    """Approval sets user_confirmed; reopening clears it."""
    mid = _seed_media(db, "Dune")

    db.media.approve_match(mid)
    assert db.media.get_by_id(mid)["user_confirmed"] == 1

    db.media.reopen_for_review(mid)
    assert db.media.get_by_id(mid)["user_confirmed"] == 0


def test_ignoring_releases_the_lock_but_restoring_leaves_it_alone(db):
    """set_ignored(True) drops the lock; set_ignored(False) must not re-grant it."""
    mid = _seed_media(db, "Dune")
    db.media.approve_match(mid)

    db.media.set_ignored(mid, True)
    row = db.media.get_by_id(mid)
    assert row["ignored"] == 1 and row["user_confirmed"] == 0

    db.media.approve_match(mid)  # re-lock, then restore from ignored
    db.media.set_ignored(mid, False)
    row = db.media.get_by_id(mid)
    assert row["ignored"] == 0
    assert row["user_confirmed"] == 1, "restoring must not clear an existing lock"


def test_collection_transitions_carry_the_lock_too(db):
    """CollectionCache mirrors the media behaviour against collections_cache."""
    db.collection.upsert({"title": "Marvel", "library_name": "Movies"}, "plex1")
    cid = db.collection.get_by_title_and_instance("Marvel", "plex1", "Movies")["id"]

    db.collection.approve_match(cid)
    assert db.collection.get_by_id(cid)["user_confirmed"] == 1

    db.collection.set_ignored(cid, True)
    assert db.collection.get_by_id(cid)["user_confirmed"] == 0

    db.collection.reopen_for_review(cid)
    assert db.collection.get_by_id(cid)["user_confirmed"] == 0


# --- MediaCache.find_by_original_file ---------------------------------------


def test_find_by_original_file_matches_the_whole_path(db):
    """A same-named copy elsewhere, or a name containing it, is another poster."""
    _seed_media(db, "Dune", original_file="/src/Dune (2021).jpg")
    _seed_media(db, "Sicario", original_file="/drive2/Dune (2021).jpg")
    _seed_media(db, "Arrival", original_file="/src/Old Dune (2021).jpg")

    rows = db.media.find_by_original_file("/src/Dune (2021).jpg")
    assert [r["title"] for r in rows] == ["Dune"]


def test_find_by_original_file_returns_the_unmatch_fields(db):
    """The caller re-keys media_cache.update from these columns."""
    _seed_media(db, "Dune", original_file="/src/Dune (2021).jpg")

    rows = db.media.find_by_original_file("/src/Dune (2021).jpg")
    assert set(rows[0]) == {
        "id",
        "title",
        "instance_name",
        "asset_type",
        "year",
        "season_number",
        "picked_url",
    }


# --- Route contracts not covered elsewhere ---------------------------------


def test_collections_route_hydrates_each_collection_with_its_posters(db):
    """GET /collections returns the join result and its count per collection."""
    poster = _seed_poster(db, "Dune")
    filled = db.poster.create_collection("Filled", None, "2026-01-01T00:00:00")
    db.poster.create_collection("Empty", None, "2026-01-02T00:00:00")
    db.poster.add_collection_item(filled, poster)

    body = _client(db).get("/api/posters/collections").json()
    collections = body["data"]["collections"]
    assert [c["name"] for c in collections] == ["Empty", "Filled"]
    assert collections[0]["poster_count"] == 0
    assert collections[1]["poster_count"] == 1
    assert [p["title"] for p in collections[1]["posters"]] == ["Dune"]


def test_create_collection_route_returns_the_row_it_just_inserted(db):
    """The read-back is by the new id, so an older same-named row can't win."""
    db.poster.create_collection("Halloween", "older", "2026-01-01T00:00:00")

    resp = _client(db).post(
        "/api/posters/collections", json={"name": "Halloween", "description": "newer"}
    )
    assert resp.status_code == 200
    created = resp.json()["data"]["collection"]
    assert created["description"] == "newer"
    assert created["id"] == db.poster.get_collection_id_by_name("Halloween")


def test_create_collection_route_requires_a_name(db):
    """A nameless collection is a 400, not an unnamed row."""
    resp = _client(db).post("/api/posters/collections", json={"description": "x"})
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "MISSING_NAME"
    assert db.poster.get_collections() == []


def test_add_to_collection_route_404s_for_an_unknown_collection(db):
    """The existence check runs before the insert, so no orphan item is written."""
    poster = _seed_poster(db, "Dune")

    resp = _client(db).post(
        "/api/posters/collections/999999/add", json={"poster_id": poster}
    )
    assert resp.status_code == 404
    assert resp.json()["error_code"] == "COLLECTION_NOT_FOUND"


def test_add_to_collection_route_is_idempotent(db):
    """Re-adding the same poster keeps one membership row, not two."""
    poster = _seed_poster(db, "Dune")
    coll = db.poster.create_collection("Mine", None, "2026-01-01T00:00:00")
    client = _client(db)

    for _ in range(2):
        resp = client.post(
            f"/api/posters/collections/{coll}/add", json={"poster_id": poster}
        )
        assert resp.status_code == 200
    assert len(db.poster.get_collection_posters(coll)) == 1


def test_remove_from_collection_route_404s_when_the_pair_is_absent(db):
    """The 404 is driven by the deleted rowcount, not by a separate lookup."""
    poster = _seed_poster(db, "Dune")
    coll = db.poster.create_collection("Mine", None, "2026-01-01T00:00:00")
    db.poster.add_collection_item(coll, poster)
    client = _client(db)

    first = client.delete(f"/api/posters/collections/{coll}/remove/{poster}")
    second = client.delete(f"/api/posters/collections/{coll}/remove/{poster}")
    assert first.status_code == 200
    assert second.status_code == 404
    assert second.json()["error_code"] == "ITEM_NOT_FOUND"


def test_delete_collection_route_404s_then_deletes_everything(db):
    """An unknown id is a 404; a known one takes its membership rows with it."""
    poster = _seed_poster(db, "Dune")
    coll = db.poster.create_collection("Mine", None, "2026-01-01T00:00:00")
    db.poster.add_collection_item(coll, poster)
    client = _client(db)

    missing = client.delete("/api/posters/collections/999999")
    assert missing.status_code == 404
    deleted = client.delete(f"/api/posters/collections/{coll}")
    assert deleted.status_code == 200
    assert db.poster.get_collection(coll) is None
    assert db.poster.get_collection_posters(coll) == []


def test_approve_then_unlock_route_round_trips_a_media_row(db):
    """Approve locks the row; unlock reopens it and drops the lock."""
    mid = _seed_media(db, "Dune")
    client = _client(db)

    approved = client.post(f"/api/posters/match/{mid}/approve")
    assert approved.status_code == 200
    row = db.media.get_by_id(mid)
    assert row["match_status"] == "matched" and row["user_confirmed"] == 1

    unlocked = client.post(f"/api/posters/match/{mid}/unlock")
    assert unlocked.status_code == 200
    row = db.media.get_by_id(mid)
    assert row["match_status"] == "needs_review" and row["user_confirmed"] == 0


def test_approve_route_writes_to_collections_when_kind_is_collection(db):
    """kind=collection must reach CollectionCache, not the media table."""
    db.collection.upsert({"title": "Marvel", "library_name": "Movies"}, "plex1")
    cid = db.collection.get_by_title_and_instance("Marvel", "plex1", "Movies")["id"]
    decoy = _seed_media(db, "Dune")

    resp = _client(db).post(f"/api/posters/match/{cid}/approve?kind=collection")
    assert resp.status_code == 200
    assert db.collection.get_by_id(cid)["match_status"] == "matched"
    assert db.media.get_by_id(decoy)["match_status"] is None


def test_delete_poster_route_unmatches_the_media_it_was_applied_to(db):
    """Deleting the poster row clears the media rows pointing at that file."""
    poster = _seed_poster(db, "Dune", file="/src/Dune (2021).jpg", folder="/src")
    mid = _seed_media(db, "Dune", original_file="/src/Dune (2021).jpg")
    db.media.update(
        asset_type="movie",
        title="Dune",
        year=2021,
        instance_name="radarr",
        match_status="needs_review",
        match_confidence=0.55,
        match_reason="Titles match under loose string comparison",
        conflict_ids='[{"title": "Dune"}]',
        id=mid,
    )

    body = _client(db).delete(f"/api/posters/{poster}").json()
    assert body["data"]["media_unmatched"] == 1
    row = db.media.get_by_id(mid)
    assert (row["matched"], row["original_file"]) == (0, "")
    assert (
        row["match_status"],
        row["match_confidence"],
        row["match_reason"],
        row["conflict_ids"],
    ) == ("unmatched", 0.0, "Its poster Dune (2021).jpg was deleted", "[]")


def test_delete_poster_route_keeps_a_same_named_copy_in_another_folder_matched(db):
    """Two drives carry Dune (2021).jpg; deleting one leaves the item on the other."""
    poster = _seed_poster(db, "Dune", file="/src/Dune (2021).jpg", folder="/src")
    gone = _seed_media(db, "Dune", original_file="/src/Dune (2021).jpg")
    kept = _seed_media(
        db, "Dune", instance_name="radarr4k", original_file="/drive2/Dune (2021).jpg"
    )

    body = _client(db).delete(f"/api/posters/{poster}").json()

    assert body["data"]["media_unmatched"] == 1
    gone_row, kept_row = db.media.get_by_id(gone), db.media.get_by_id(kept)
    assert (gone_row["matched"], kept_row["matched"]) == (0, 1)
    assert kept_row["original_file"] == "/drive2/Dune (2021).jpg"


def test_delete_poster_route_unmatches_users_of_a_poster_with_no_normalized_title(db):
    poster = _seed_poster(db, "!!!", file="/src/!!!.jpg", normalized_title="")
    mid = _seed_media(db, "!!!", original_file="/src/!!!.jpg")

    body = _client(db).delete(f"/api/posters/{poster}").json()

    assert body["data"]["media_unmatched"] == 1
    assert db.media.get_by_id(mid)["matched"] == 0


@pytest.mark.parametrize("kind", ["media", "collection"])
def test_delete_poster_route_frees_a_hand_picked_match(db, kind):
    """Once its hand-picked poster is gone, a run may match the row again."""
    poster = _seed_poster(db, "Marvel", file="/src/Marvel.jpg")
    if kind == "media":
        table, rid = db.media, _seed_media(db, "Marvel")
    else:
        db.collection.upsert({"title": "Marvel", "library_name": "Movies"}, "plex1")
        table = db.collection
        rid = table.get_by_title_and_instance("Marvel", "plex1", "Movies")["id"]
    client = _client(db)
    applied = client.post(
        f"/api/posters/match/{rid}/apply?poster_id={poster}&kind={kind}"
    )
    assert applied.status_code == 200, applied.text
    assert table.get_by_id(rid)["user_confirmed"] == 1

    client.delete(f"/api/posters/{poster}")

    row = table.get_by_id(rid)
    assert (row["user_confirmed"], row["matched_poster_file"], row["matched_at"]) == (
        0,
        None,
        None,
    )


def test_delete_poster_route_leaves_rows_alone_for_a_poster_with_no_path(db):
    """Unmatched rows store original_file "": a pathless poster must not reach them."""
    mid = _seed_media(db, "Dune")
    db.media.update(
        asset_type="movie",
        title="Dune",
        year=2021,
        instance_name="radarr",
        matched_value=0,
        original_file="",
        match_reason="No movie poster with this title or id",
        id=mid,
    )
    db.poster.upsert(
        {
            "title": "Blank",
            "normalized_title": "blank",
            "year": 2021,
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "season_number": None,
            "folder": "/src",
            "file": "",
            "asset_type": "movie",
        }
    )
    pid = db.poster.execute_query(
        "SELECT id FROM poster_cache WHERE file=''", fetch_one=True
    )["id"]

    body = _client(db).delete(f"/api/posters/{pid}").json()

    assert body["data"]["media_unmatched"] == 0
    row = db.media.get_by_id(mid)
    assert row["match_reason"] == "No movie poster with this title or id"


def _matched_collection(db, library, file):
    db.collection.upsert({"title": "Marvel", "library_name": library}, "plex1")
    cid = db.collection.get_by_title_and_instance("Marvel", "plex1", library)["id"]
    db.collection.update(
        title="Marvel",
        year=None,
        library_name=library,
        instance_name="plex1",
        matched_value=1,
        original_file=file,
        match_status="matched",
        match_reason="Asset title equals media title",
        id=cid,
    )
    return cid


def test_delete_poster_route_unmatches_a_collection_using_it(db):
    poster = _seed_poster(
        db, "Marvel", file="/src/Marvel Collection.jpg", asset_type="collection"
    )
    cid = _matched_collection(db, "Movies", "/src/Marvel Collection.jpg")
    # Same file name in another folder: a different poster, so it stays matched
    other = _matched_collection(db, "4K Movies", "/src2/Marvel Collection.jpg")

    body = _client(db).delete(f"/api/posters/{poster}").json()

    row = db.collection.get_by_id(cid)
    kept = db.collection.get_by_id(other)
    assert body["data"]["collections_unmatched"] == 1
    assert (kept["matched"], kept["original_file"]) == (
        1,
        "/src2/Marvel Collection.jpg",
    )
    assert (row["matched"], row["original_file"]) == (0, "")
    assert (row["match_status"], row["match_reason"]) == (
        "unmatched",
        "Its poster Marvel Collection.jpg was deleted",
    )


def test_delete_poster_route_leaves_lookalike_filenames_matched(db):
    """`_` in the deleted poster's name must not wildcard onto another row."""
    poster = _seed_poster(db, "Dune", file="/src/Dune_2021.jpg", folder="/src")
    literal = _seed_media(db, "Dune", original_file="/src/Dune_2021.jpg")
    lookalike = _seed_media(db, "Sicario", original_file="/src/DuneX2021.jpg")

    body = _client(db).delete(f"/api/posters/{poster}").json()
    assert body["data"]["media_unmatched"] == 1
    assert db.media.get_by_id(literal)["matched"] == 0
    assert db.media.get_by_id(lookalike)["matched"] == 1


# --- Stage 2: helpers that moved out of posters.py --------------------------


def test_rank_candidates_ranks_matches_first_and_drops_prefix_noise(db):
    """The picker's shared ranker: real match first, same-prefix strangers dropped."""
    from backend.util.asset_candidates import rank_candidates

    _seed_poster(db, "Dune", file="/src/Dune (2021).jpg")
    _seed_poster(db, "Dungeons and Dragons Honor Among Thieves")
    row = db.media.get_by_id(_seed_media(db, "Dune"))

    ranked = rank_candidates(db, row, "movie")

    assert [c["title"] for c, *_ in ranked] == ["Dune"]
    assert ranked[0][1] is True


def test_match_candidates_route_says_why_a_poster_would_not_match(db):
    """The picker's hover text names the failed check, not a generic line."""
    _seed_poster(db, "Dune", file="/src/Dune (2018).jpg", year=2018)
    media_id = _seed_media(db, "Dune")

    body = _client(db).get(f"/api/posters/match/{media_id}/candidates").json()

    assert [(c["would_match"], c["reason"]) for c in body["data"]["candidates"]] == [
        (False, "Year differs (poster 2018, item 2021)")
    ]


def test_rank_candidates_finds_a_title_among_thousands_that_start_alike(db):
    """Its poster can sit in the lowest drive, under every other "The ..." film's."""
    from backend.util.asset_candidates import rank_candidates

    _seed_poster(db, "The Matrix", file="/src/The Matrix (1999).jpg", year=1999, priority=1)
    for number in range(900):
        _seed_poster(db, f"The Film {number}", file=f"/src/{number}.jpg", priority=2)
    row = db.media.get_by_id(_seed_media(db, "The Matrix", year=1999))

    ranked = rank_candidates(db, row, "movie")

    assert [(c["title"], matched) for c, matched, *_ in ranked] == [("The Matrix", True)]


def test_rank_candidates_reads_the_posters_of_a_prefix_once(db, monkeypatch):
    """A film has dozens of alternate titles, and many start alike."""
    from backend.util.asset_candidates import rank_candidates
    from backend.util.normalization import title_prefix

    calls = []
    read = db.poster.get_candidates_by_prefix
    monkeypatch.setattr(
        db.poster, "get_candidates_by_prefix", lambda title, **kw: calls.append(title) or read(title, **kw)
    )
    _seed_poster(db, "Duna", file="/src/Duna (2021).jpg", asset_type="show")
    _seed_poster(db, "Blade", file="/src/Blade (2021).jpg", asset_type="show")
    row = {"title": "Dune", "year": 2021, "alternate_titles": '["Duna", "Dune: Part One", "Blade"]'}

    ranked = rank_candidates(db, row, "show")

    assert sorted(title_prefix(title) for title in calls) == ["bla", "dun"]
    assert sorted(c["title"] for c, matched, *_ in ranked if matched) == ["Blade", "Duna"]


def test_rank_candidates_scopes_to_the_requested_image_type(db):
    """An artwork lookup must not surface the poster row for the same title."""
    from backend.util.asset_candidates import rank_candidates

    _seed_poster(db, "Dune", file="/src/Dune (2021).jpg")
    _seed_poster(db, "Dune", file="/src/Dune (2021) - Logo.png", image_type="logo")
    row = db.media.get_by_id(_seed_media(db, "Dune"))

    ranked = rank_candidates(db, row, "movie", image_type="logo")

    assert [c["file"] for c, *_ in ranked] == ["/src/Dune (2021) - Logo.png"]


def test_resolve_format_maps_aliases_and_falls_back_to_jpeg():
    """Every download/optimize call resolves its target through this one map."""
    from backend.util.poster_images import resolve_format

    assert resolve_format("jpg") == ("JPEG", ".jpg")
    assert resolve_format("WEBP") == ("WEBP", ".webp")
    assert resolve_format(None) == ("JPEG", ".jpg")


def test_thumbnail_and_download_refuse_rows_outside_allowed_roots(
    db, monkeypatch, tmp_path
):
    """A poisoned row pointing outside every configured root is 403, not served."""
    victim = tmp_path / "elsewhere" / "secret.jpg"
    victim.parent.mkdir()
    victim.write_bytes(b"x")
    pid = _seed_poster(db, "Evil", file=str(victim), folder=str(victim.parent))

    monkeypatch.setattr("backend.util.config.load_config", ChubConfig)
    # Precondition: the 403s below must come from confinement, not from a
    # tmp_path that happened to be unreachable.
    assert not is_path_allowed(str(victim), ChubConfig())
    client = _client(db)

    thumb = client.get(f"/api/posters/{pid}/thumbnail")
    dl = client.post(f"/api/posters/{pid}/download")
    assert thumb.status_code == 403, thumb.text
    assert dl.status_code == 403, dl.text


def _config_error():
    """Stand-in load_config for a malformed config file."""
    raise ConfigError("corrupt config")


def test_thumbnail_surfaces_config_error_as_config_invalid(db, monkeypatch):
    """A malformed config reaches main.py's handler, not the generic 500."""
    pid = _seed_poster(db, "Dune")
    monkeypatch.setattr("backend.util.config.load_config", _config_error)

    resp = _client(db).get(f"/api/posters/{pid}/thumbnail")

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "CONFIG_INVALID"


def test_download_surfaces_config_error_as_config_invalid(db, monkeypatch):
    """Same for the download route — CONFIG_INVALID, not POSTER_DOWNLOAD_ERROR."""
    pid = _seed_poster(db, "Dune")
    monkeypatch.setattr("backend.util.config.load_config", _config_error)

    resp = _client(db).post(f"/api/posters/{pid}/download")

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "CONFIG_INVALID"


def test_optimize_surfaces_config_error_as_config_invalid(db, monkeypatch):
    """Optimize loads config to confine its writes; a bad one is CONFIG_INVALID."""
    monkeypatch.setattr("backend.util.config.load_config", _config_error)

    resp = _client(db).post("/api/posters/optimize", json={"mode": "report"})

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "CONFIG_INVALID"


def test_cleanup_route_refuses_asset_dirs_outside_allowed_roots(db, monkeypatch):
    """asset_dirs feed a deleting job — an outside dir is a 400, never enqueued."""
    import backend.api.posters as posters

    monkeypatch.setattr("backend.util.config.load_config", ChubConfig)
    client = _client(db)
    # The real dependency builds a file-backed module logger.
    client.app.dependency_overrides[posters.get_cleanarr_logger] = _StubLog

    resp = client.post(
        "/api/posters/plex-metadata/cleanup",
        json={"mode": "remove", "asset_dirs": ["/etc"]},
    )

    assert resp.status_code == 400, resp.text
    assert resp.json()["error_code"] == "INVALID_MODE"


def test_cleanup_route_rejects_malformed_field_types(db, monkeypatch):
    """A non-string mode or non-bool flag is a 400, not a 500 and not a silent enable."""
    import backend.api.posters as posters

    monkeypatch.setattr("backend.util.config.load_config", ChubConfig)
    client = _client(db)
    client.app.dependency_overrides[posters.get_cleanarr_logger] = _StubLog

    for body in ({"mode": 5}, {"mode": "report", "orphan_assets_enabled": "false"}):
        resp = client.post("/api/posters/plex-metadata/cleanup", json=body)
        assert resp.status_code == 400, resp.text
        assert resp.json()["error_code"] == "INVALID_MODE"


def test_cleanup_route_surfaces_config_error_as_config_invalid(db, monkeypatch):
    """The cleanup route loads config too — malformed must not read as INVALID_MODE."""
    import backend.api.posters as posters

    monkeypatch.setattr("backend.util.config.load_config", _config_error)
    client = _client(db)
    client.app.dependency_overrides[posters.get_cleanarr_logger] = _StubLog

    resp = client.post(
        "/api/posters/plex-metadata/cleanup", json={"mode": "remove"}
    )

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "CONFIG_INVALID"


def test_optimize_poster_files_skips_rows_outside_allowed_roots(db, tmp_path):
    """A poisoned row is skipped and left on disk; the confined poster still runs."""
    from PIL import Image

    from backend.util.poster_images import optimize_poster_files

    allowed = tmp_path / "posters"
    allowed.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    good = allowed / "Dune.jpg"
    evil = outside / "secret.jpg"
    for path in (good, evil):
        Image.new("RGB", (2000, 3000)).save(path)
    untouched = evil.read_bytes()
    _seed_poster(db, "Dune", file=str(good), folder=str(allowed))
    _seed_poster(db, "Evil", file=str(evil), folder=str(outside))

    config = ChubConfig()
    config.poster_renamerr.source_dirs = [str(allowed)]

    _msg, data = optimize_poster_files(
        db, _StubLog(), config, 1000, 1500, "JPEG", ".jpg", 85, "optimize"
    )

    assert (data["processed"], data["skipped"], data["failed"]) == (1, 1, 0)
    assert evil.read_bytes() == untouched
    with Image.open(good) as img:
        assert img.size == (1000, 1500)


# --- Review round 1: guards the split moved ---------------------------------


def _rooted_config(root):
    """Stand-in load_config whose only allowed root is `root`."""

    def _load(*_a, **_kw):
        config = ChubConfig()
        config.poster_renamerr.source_dirs = [str(root)]
        return config

    return _load


def _seed_oversized(db, tmp_path, monkeypatch, title="Dune"):
    """Point load_config at tmp_path and cache one 2000x3000 poster inside it."""
    from PIL import Image

    poster = tmp_path / f"{title}.jpg"
    Image.new("RGB", (2000, 3000)).save(poster)
    _seed_poster(db, title, file=str(poster), folder=str(tmp_path))
    monkeypatch.setattr("backend.util.config.load_config", _rooted_config(tmp_path))
    return poster


def test_optimize_route_refuses_an_unknown_mode(db, tmp_path, monkeypatch):
    """A typo'd mode is a 400 — anything but 'report' rewrites files on disk."""
    poster = _seed_oversized(db, tmp_path, monkeypatch)
    before = poster.read_bytes()

    resp = _client(db).post("/api/posters/optimize", json={"mode": "repot"})

    assert resp.status_code == 400, resp.text
    assert resp.json()["error_code"] == "INVALID_MODE"
    assert poster.read_bytes() == before


def test_optimize_route_still_reports_and_still_optimizes(db, tmp_path, monkeypatch):
    """The two honoured modes keep working: report is a dry run, optimize rewrites."""
    from PIL import Image

    poster = _seed_oversized(db, tmp_path, monkeypatch)
    before = poster.read_bytes()
    client = _client(db)

    report = client.post("/api/posters/optimize", json={"mode": "report"})
    assert report.status_code == 200, report.text
    assert report.json()["data"]["mode"] == "report"
    assert report.json()["data"]["processed"] == 1
    assert poster.read_bytes() == before

    run = client.post("/api/posters/optimize", json={"mode": "optimize"})
    assert run.status_code == 200, run.text
    assert run.json()["data"]["processed"] == 1
    with Image.open(poster) as img:
        assert img.size == (1000, 1500)


def test_apply_route_refuses_a_poster_row_with_no_path(db):
    """An empty file would lock the row as matched with no source; 404 instead."""
    mid = _seed_media(db, "Dune")
    db.poster.upsert(
        {
            "title": "Dune",
            "normalized_title": "dune",
            "year": 2021,
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "season_number": None,
            "folder": "/src",
            "file": "",
            "asset_type": "movie",
        }
    )
    pid = db.poster.execute_query(
        "SELECT id FROM poster_cache WHERE file=''", fetch_one=True
    )["id"]

    resp = _client(db).post(f"/api/posters/match/{mid}/apply?poster_id={pid}")

    assert resp.status_code == 404, resp.text
    row = db.media.get_by_id(mid)
    assert row["match_status"] is None and row["user_confirmed"] == 0


def test_added_since_rejects_a_cutoff_sqlite_would_compare_as_text(db):
    """A lone quote must not sort above every row and return the whole table."""
    _seed_poster(db, "Old", created_at="2020-01-01T00:00:00+00:00")
    _seed_poster(db, "New", created_at="2026-01-01T00:00:00+00:00")
    client = _client(db)

    bad = client.get("/api/posters/added-since", params={"cutoff": "'"})
    assert bad.status_code == 400, bad.text
    assert bad.json()["error_code"] == "INVALID_CUTOFF"

    good = client.get(
        "/api/posters/added-since", params={"cutoff": "2025-01-01T00:00:00+00:00"}
    )
    assert good.status_code == 200, good.text
    assert [row["title"] for row in good.json()["data"]["items"]] == ["New"]


def test_routes_do_not_advertise_parameters_they_ignore(db):
    """`sort` and `force` were accepted and dropped on the floor — both are gone."""
    client = _client(db)
    schema = client.get("/openapi.json").json()

    def _params(path):
        return {p["name"] for p in schema["paths"][path]["get"].get("parameters", [])}

    assert "sort" not in _params("/api/posters/search")
    assert "force" not in _params("/api/posters/plex-metadata/by-media")
    assert "force" not in _params("/api/posters/plex-metadata/bloat")
    # A client that still sends the dropped param is ignored, not rejected.
    assert client.get("/api/posters/search?sort=title").status_code == 200


def test_optimize_updates_the_row_in_place_with_an_absolute_path(
    db, tmp_path, monkeypatch
):
    """A format-converting optimize must move the row, not mint a second one."""
    poster = _seed_oversized(db, tmp_path, monkeypatch, title="Arrival")
    before = db.poster.execute_query(
        "SELECT COUNT(*) AS n FROM poster_cache", fetch_one=True
    )["n"]

    resp = _client(db).post(
        "/api/posters/optimize", json={"mode": "optimize", "format": "png"}
    )
    assert resp.status_code == 200, resp.text

    rows = db.poster.execute_query("SELECT id, file FROM poster_cache", fetch_all=True)
    assert len(rows) == before  # no duplicate row minted
    stored = rows[0]["file"]
    assert os.path.isabs(stored), stored  # not a bare basename
    assert os.path.isfile(stored), stored  # and it still resolves
    assert not poster.exists()  # the converted source was removed


def test_optimize_keeps_the_original_when_the_cache_update_fails(
    db, tmp_path, monkeypatch
):
    """Persist before the destructive step, or a failed row update orphans the file."""
    poster = _seed_oversized(db, tmp_path, monkeypatch, title="Sicario")

    def _boom(*_a, **_kw):
        raise RuntimeError("db gone")

    monkeypatch.setattr(type(db.poster), "record_optimized_file", _boom)
    resp = _client(db).post(
        "/api/posters/optimize", json={"mode": "optimize", "format": "png"}
    )
    assert resp.status_code == 200, resp.text

    assert poster.exists()  # original survived
    assert not (tmp_path / "Sicario.png").exists()  # converted copy rolled back
    assert resp.json()["data"]["processed"] == 0  # and it did not claim success
    stored = db.poster.execute_query(
        "SELECT file FROM poster_cache", fetch_one=True
    )["file"]
    assert stored == str(poster)  # row still points at the surviving file


@pytest.mark.parametrize("stored", ['{"Duna": 1}', '[1, "Duna"]', "not json"])
def test_rank_candidates_ranks_a_row_with_odd_alternate_titles(db, stored):
    """A row whose stored alternate titles are not a list of strings still ranks instead of raising."""
    from backend.util.asset_candidates import rank_candidates

    _seed_poster(db, "Dune", file="/src/Dune (2021).jpg")
    row = {**db.media.get_by_id(_seed_media(db, "Dune")), "alternate_titles": stored}

    ranked = rank_candidates(db, row, "movie")

    assert [c["title"] for c, *_ in ranked] == ["Dune"]


# --- Poster sizes: refresh_poster_dimensions and the low-resolution report ---


def _image(path, size, fmt="JPEG"):
    """Write a real image of `size` at `path` and return the path as str."""
    from PIL import Image

    Image.new("RGB", size).save(path, format=fmt)
    return str(path)


def _refresh(db, cancelled=lambda: False, under=None):
    """Run the shipped size pass; return (files read, its logger)."""
    from backend.util.poster_dimensions import refresh_poster_dimensions
    from tests.conftest import StubLogger

    log = StubLogger()
    return refresh_poster_dimensions(db, log, cancelled, under=under), log


def _low_res(db, min_width=1000):
    """The low-resolution list as Poster Stats receives it: (title, width) pairs."""
    params = {"min_width": min_width}
    resp = _client(db).get("/api/posters/low-resolution", params=params)
    assert resp.status_code == 200, resp.text
    return [(p["title"], p["width"]) for p in resp.json()["data"]["items"]]


def _stored_files(db):
    """Files the size table holds, in file order."""
    rows = db.poster.execute_query(
        "SELECT file FROM poster_dimensions ORDER BY file", fetch_all=True
    )
    return [r["file"] for r in rows]


def test_the_size_pass_lists_a_small_new_poster_in_the_report(db, tmp_path):
    _seed_poster(db, "Small", file=_image(tmp_path / "Small.jpg", (600, 900)))
    _seed_poster(db, "Big", file=_image(tmp_path / "Big.jpg", (1000, 1500)))
    assert _low_res(db) == []

    read, log = _refresh(db)

    assert read == 2
    assert _low_res(db) == [("Small", 600)]
    assert log.messages["info"] == ["Reading sizes of 2 new or changed poster file(s)"]
    assert log.messages["warning"] == []


def test_a_rebuilt_cache_row_keeps_its_size_before_any_pass(db, tmp_path):
    """Every run clears poster_cache; the row written again carries the stored size."""
    small = _image(tmp_path / "Small.jpg", (600, 900))
    _seed_poster(db, "Small", file=small)
    _refresh(db)

    db.poster.clear()
    _seed_poster(db, "Small", file=small)

    assert _low_res(db) == [("Small", 600)]


def test_an_unchanged_file_is_not_read_again(db, tmp_path):
    _seed_poster(db, "Small", file=_image(tmp_path / "Small.jpg", (600, 900)))
    _refresh(db)

    read, log = _refresh(db)

    assert (read, log.messages["info"]) == (0, [])
    rewritten = db.poster.apply_dimensions()
    assert rewritten == 0, "rows with the size are not rewritten"
    assert _low_res(db) == [("Small", 600)]


def test_a_file_changed_at_the_same_byte_size_is_read_again(db, tmp_path):
    """Same byte size, new mtime: the mtime alone marks it changed."""
    path = tmp_path / "Dune.jpg"
    _seed_poster(db, "Dune", file=_image(path, (600, 900), fmt="BMP"))
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    _refresh(db)
    size_before = path.stat().st_size

    _image(path, (900, 600), fmt="BMP")
    os.utime(path, ns=(2_000_000_000, 2_000_000_000))
    assert path.stat().st_size == size_before
    read, _ = _refresh(db)

    assert read == 1
    assert _low_res(db) == [("Dune", 900)]


def test_a_file_changed_with_the_same_mtime_is_read_again(db, tmp_path):
    """New byte size, same mtime: the size alone marks it changed."""
    path = tmp_path / "Dune.jpg"
    _seed_poster(db, "Dune", file=_image(path, (600, 900)))
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    _refresh(db)

    _image(path, (800, 1200))
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    read, _ = _refresh(db)

    assert read == 1
    assert _low_res(db) == [("Dune", 800)]


@pytest.mark.parametrize(
    "content",
    [b"not an image", bytes.fromhex("ffd8ffe00010")],
    ids=["text", "truncated-jpeg"],
)
def test_an_unreadable_file_is_warned_once_and_left_out(db, tmp_path, content):
    """A truncated JPEG raises a plain OSError with no errno: stored, not retried."""
    broken = tmp_path / "Broken.jpg"
    broken.write_bytes(content)
    _seed_poster(db, "Broken", file=str(broken))

    read, log = _refresh(db)

    assert read == 1
    assert log.messages["warning"] == [
        "1 poster file(s) are not readable images and are left out of the "
        f"low-resolution report; first: {broken}"
    ]
    assert _low_res(db) == []
    read, log = _refresh(db)
    assert (read, log.messages["warning"]) == (0, [])


@pytest.mark.skipif(os.getuid() == 0, reason="root stats through a 0o444 folder")
def test_a_poster_it_cannot_stat_is_left_out_until_it_can(db, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    poster = _image(locked / "Dune.jpg", (600, 900))
    _seed_poster(db, "Dune", file=poster)
    _refresh(db)
    locked.chmod(0o444)
    try:
        read, log = _refresh(db)
        listed = _low_res(db)
    finally:
        locked.chmod(0o755)

    assert (read, listed) == (0, [])
    assert log.messages["warning"] == [
        "1 poster file(s) could not be opened and are left out of the "
        "low-resolution report until a run can read them; first: "
        f"{poster} (Permission denied)"
    ]
    read, _ = _refresh(db)
    assert read == 1
    assert _low_res(db) == [("Dune", 600)]


@pytest.mark.skipif(os.getuid() == 0, reason="root opens a 0o000 file")
def test_a_replaced_poster_it_may_not_open_is_left_out_until_it_can(db, tmp_path):
    """The old width is not shown; the new file is read once its permission is fixed."""
    path = tmp_path / "Dune.jpg"
    _seed_poster(db, "Dune", file=_image(path, (600, 900)))
    _refresh(db)
    _image(path, (800, 1200))
    path.chmod(0o000)
    try:
        read, log = _refresh(db)
    finally:
        path.chmod(0o644)
    assert (read, _low_res(db)) == (1, [])
    assert log.messages["warning"] == [
        "1 poster file(s) could not be opened and are left out of the "
        f"low-resolution report until a run can read them; first: {path} "
        "(Permission denied)"
    ]

    read, log = _refresh(db)

    assert (read, log.messages["warning"]) == (1, [])
    assert _low_res(db) == [("Dune", 800)]


def test_an_image_the_decoder_refuses_is_stored_and_not_retried(
    db, tmp_path, monkeypatch
):
    """Pillow's decompression-bomb guard is not an OSError: the file is left out."""
    monkeypatch.setattr("PIL.Image.MAX_IMAGE_PIXELS", 1000)
    _seed_poster(db, "Huge", file=_image(tmp_path / "Huge.jpg", (600, 900)))

    read, log = _refresh(db)

    assert (read, _low_res(db)) == (1, [])
    assert log.messages["warning"] == [
        "1 poster file(s) are not readable images and are left out of the "
        f"low-resolution report; first: {tmp_path / 'Huge.jpg'}"
    ]
    read, _ = _refresh(db)
    assert read == 0


def test_a_pass_scoped_to_a_folder_reads_only_that_folder(db, tmp_path):
    """`_` in the folder name is literal: the sibling aXb stays unread."""
    for folder in ("a_b", "aXb"):
        (tmp_path / folder).mkdir()
        _seed_poster(db, folder, file=_image(tmp_path / folder / "p.jpg", (600, 900)))

    read, _ = _refresh(db, under=str(tmp_path / "a_b"))

    assert read == 1
    assert _stored_files(db) == [str(tmp_path / "a_b" / "p.jpg")]


def test_gone_files_folders_and_non_posters_are_not_read(db, tmp_path):
    _seed_poster(db, "Gone", file=str(tmp_path / "gone.jpg"))
    _seed_poster(db, "Folder", file=str(tmp_path))
    logo = _image(tmp_path / "Dune - Logo.png", (400, 155), fmt="PNG")
    _seed_poster(db, "Dune", file=logo, image_type="logo")

    read, log = _refresh(db)

    assert read == 0
    assert log.messages["warning"] == []
    assert _stored_files(db) == []


def test_a_cancel_stops_the_pass_between_chunks_and_keeps_what_it_read(
    db, tmp_path, monkeypatch
):
    monkeypatch.setattr("backend.util.poster_dimensions._CHUNK", 1)
    _seed_poster(db, "Alpha", file=_image(tmp_path / "Alpha.jpg", (600, 900)))
    _seed_poster(db, "Beta", file=_image(tmp_path / "Beta.jpg", (500, 750)))
    checks = iter([False, True])

    read, log = _refresh(db, cancelled=lambda: next(checks))

    assert read == 1
    assert len(_low_res(db)) == 1
    assert log.messages["info"][-1] == "Poster sizes: cancelled after 1 of 2 file(s)"


def test_prune_drops_sizes_of_files_gone_from_the_cache(db, tmp_path):
    """A row with no file stops neither the pass nor the prune (NOT IN over NULL)."""
    keep = _image(tmp_path / "Keep.jpg", (600, 900))
    gone = _image(tmp_path / "Gone.jpg", (600, 900))
    _seed_poster(db, "Keep", file=keep)
    _seed_poster(db, "Gone", file=gone)
    _refresh(db)

    db.poster.clear()
    _seed_poster(db, "Keep", file=keep)
    db.poster.execute_query("INSERT INTO poster_cache (title) VALUES ('Nameless')")
    read, _ = _refresh(db)
    assert read == 0

    pruned = db.poster.prune_dimensions()
    assert pruned == 1
    assert _stored_files(db) == [keep]


def _optimize(db, **body):
    """POST /api/posters/optimize in optimize mode; return its data."""
    resp = _client(db).post("/api/posters/optimize", json={"mode": "optimize", **body})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_an_optimized_poster_shows_its_new_width_at_once(db, tmp_path, monkeypatch):
    """The report lists the resized width right after Optimize, not a run later."""
    _seed_oversized(db, tmp_path, monkeypatch)
    _refresh(db)
    assert _low_res(db, min_width=1200) == []

    optimized = _optimize(db)

    assert optimized["processed"] == 1
    assert _low_res(db, min_width=1200) == [("Dune", 1000)]

    refreshed = _refresh(db)

    assert refreshed[0] == 0  # the stored size and mtime match the new file


def test_a_converted_poster_shows_its_new_width_at_once(db, tmp_path, monkeypatch):
    """A format change moves the row to the new file; its size comes with it."""
    _seed_oversized(db, tmp_path, monkeypatch, title="Arrival")
    _refresh(db)

    optimized = _optimize(db, format="png")

    assert optimized["processed"] == 1
    assert _low_res(db, min_width=1200) == [("Arrival", 1000)]

    refreshed = _refresh(db)

    assert refreshed[0] == 0


def test_a_poster_cached_through_a_link_shows_its_new_width(db, tmp_path, monkeypatch):
    """The size is stored under the row's own path, not the resolved one."""
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    poster = _image(real / "Dune.jpg", (2000, 3000))
    linked = str(tmp_path / "link" / "Dune.jpg")
    _seed_poster(db, "Dune", file=linked, folder=str(tmp_path / "link"))
    monkeypatch.setattr("backend.util.config.load_config", _rooted_config(tmp_path))
    _refresh(db)

    optimized = _optimize(db)

    assert optimized["processed"] == 1
    assert _low_res(db, min_width=1200) == [("Dune", 1000)]
    assert os.path.isfile(poster)


def test_a_failed_size_write_is_warned_and_the_optimize_still_counts(db, tmp_path):
    """The files are rewritten either way; the warning says the next run catches up."""
    from PIL import Image

    from backend.util.poster_images import optimize_poster_files
    from tests.conftest import StubLogger

    poster = _image(tmp_path / "Dune.jpg", (2000, 3000))
    _seed_poster(db, "Dune", file=poster, folder=str(tmp_path))
    config = ChubConfig()
    config.poster_renamerr.source_dirs = [str(tmp_path)]

    def _boom(*_a, **_kw):
        raise RuntimeError("database is locked")

    db.poster.save_dimensions = _boom
    log = StubLogger()
    _msg, data = optimize_poster_files(
        db, log, config, 1000, 1500, "JPEG", ".jpg", 85, "optimize"
    )

    assert data["processed"] == 1
    with Image.open(poster) as img:
        assert img.size == (1000, 1500)
    assert log.messages["warning"] == [
        "Could not store the new sizes of 1 optimized poster(s); the next Poster "
        "Renamerr run reads them: database is locked"
    ]
