import json
import sqlite3
from datetime import datetime
from typing import Any, Iterable, List, Optional, Set, Tuple

from backend.util.helper import parse_search_id
from backend.util.normalization import normalize_titles

from .db_base import DatabaseBase, escape_like
from .media_edit_history import EditHistoryMixin
from .media_metadata import MetadataCompletenessMixin
from .media_stats import StatsMixin

# The id each *arr keys its items by, so every instance's row has it
_ARR_OWN_ID = {"movie": "tmdb_id", "show": "tvdb_id"}

# Rows the user neither ignored (dismissed) nor locked (user_confirmed).
_NOT_CURATED = (
    "(ignored IS NULL OR ignored = 0) "
    "AND (user_confirmed IS NULL OR user_confirmed = 0)"
)


def _stored_tags(raw: Any) -> List[str]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return [t for t in value if isinstance(t, str)] if isinstance(value, list) else []


def _changed_tags(current: List[str], add: List[str], remove: List[str]) -> List[str]:
    """``current`` minus ``remove``, then plus ``add``, ignoring case; added tags stored lowercase."""
    # *arr tag labels are lowercase while Plex-style labels are not ("Kids" is "kids").
    gone = {t.lower() for t in remove}
    tags = [t for t in current if t.lower() not in gone]
    have = {t.lower() for t in tags}
    for tag in (t.lower() for t in add):
        if tag not in have:
            tags.append(tag)
            have.add(tag)
    return tags


class MediaCache(EditHistoryMixin, MetadataCompletenessMixin, StatsMixin, DatabaseBase):
    """
    Interface for the media_cache table.
    Provides CRUD and sync operations for tracked media assets.
    """

    @classmethod
    def media_identity(cls, row: dict) -> str:
        """A row's identity across instances: by the *arr's own id when it has one."""
        own = _ARR_OWN_ID.get(row.get("asset_type"))
        keyed = own and row.get(own)
        # IMDb first would split an item between instances that differ on IMDb
        row = {**row, "imdb_id": None} if keyed else row
        return cls._identity_key(row, row.get("asset_type"), "")

    @staticmethod
    def _identity_key(item: dict, asset_type: str, instance_name: str) -> str:
        """Build a stable, non-NULL identity string for media items.
        Rules:
          - Prefer imdb; else tmdb (movies); else tvdb (shows); else title+year fallback.
          - Omit the season segment entirely when there is no season; include `|s:0` for specials, `|s:N` for seasons.
        """

        def norm_int(v):
            if v in (None, "", "None"):
                return None
            try:
                return int(v)
            except Exception:
                return None

        def norm_str(v):
            if v in (None, "", "None"):
                return None
            return str(v).strip()

        tmdb = norm_int(item.get("tmdb_id"))
        tvdb = norm_int(item.get("tvdb_id"))
        imdb = norm_str(item.get("imdb_id"))
        title_key = norm_str(item.get("normalized_title") or item.get("title")) or ""
        year_key = norm_int(item.get("year")) or -1

        musicbrainz = norm_str(item.get("musicbrainz_id"))

        # choose stable cross-source id
        if asset_type == "album" and musicbrainz:
            # Album MBID is unique, but scope under the artist MBID when known
            # so the identity is self-describing and collision-proof.
            parent_mb = norm_str(item.get("parent_musicbrainz_id"))
            id_tag = (
                f"mb:{parent_mb}:{musicbrainz}" if parent_mb else f"mb:{musicbrainz}"
            )
        elif asset_type == "artist" and musicbrainz:
            id_tag = f"mb:{musicbrainz}"
        elif imdb:
            id_tag = f"imdb:{imdb.lower()}"
        elif asset_type == "movie" and tmdb:
            id_tag = f"tmdb:{tmdb}"
        elif asset_type != "movie" and tvdb:
            id_tag = f"tvdb:{tvdb}"
        elif asset_type == "album":
            # No album MBID — fall back to a parent-scoped title so two artists'
            # identically-named albums ("Greatest Hits") don't collide.
            parent_norm = norm_str(
                item.get("parent_normalized_title") or item.get("parent_title")
            )
            base = f"{parent_norm}::{title_key}" if parent_norm else title_key
            id_tag = f"title:{base}|y:{year_key}"
        else:
            id_tag = f"title:{title_key}|y:{year_key}"

        # Season segment only when present (0..N). Omit for movies and series-root.
        season_raw = item.get("season_number")
        season_val = norm_int(season_raw)
        has_season = (asset_type != "movie") and (season_val is not None)
        season_seg = f"|s:{season_val}" if has_season else ""

        return f"{instance_name}|{asset_type}|{id_tag}{season_seg}"

    _UPSERT_SQL = """
            INSERT INTO media_cache
                (identity_key, asset_type, title, normalized_title,
                alternate_titles, normalized_alternate_titles,
                year, tmdb_id, tvdb_id, imdb_id, musicbrainz_id,
                parent_musicbrainz_id, parent_title,
                folder, root_folder, media_file, tags,
                season_number, matched, instance_name, source, poster_url, arr_id,
                status, rating, studio, edition, runtime, language, monitored, has_content,
                release_date, episode_files, aired_episodes, total_episodes,
                artist_monitored, genre, quality_profile_name,
                created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                CURRENT_TIMESTAMP)
            ON CONFLICT(identity_key)
            DO UPDATE SET
                title=excluded.title,
                year=excluded.year,
                parent_musicbrainz_id=excluded.parent_musicbrainz_id,
                parent_title=excluded.parent_title,
                -- Ids besides the key's can change on the *arr's side (TVDb
                -- re-issues them); a stale one breaks id matching and links.
                tmdb_id=excluded.tmdb_id,
                tvdb_id=excluded.tvdb_id,
                imdb_id=excluded.imdb_id,
                normalized_title=excluded.normalized_title,
                alternate_titles=excluded.alternate_titles,
                normalized_alternate_titles=excluded.normalized_alternate_titles,
                folder=excluded.folder,
                root_folder=excluded.root_folder,
                media_file=excluded.media_file,
                tags=excluded.tags,
                source=excluded.source,
                poster_url=excluded.poster_url,
                arr_id=excluded.arr_id,
                musicbrainz_id=excluded.musicbrainz_id,
                status=excluded.status,
                rating=excluded.rating,
                studio=excluded.studio,
                edition=excluded.edition,
                runtime=excluded.runtime,
                language=excluded.language,
                monitored=excluded.monitored,
                has_content=excluded.has_content,
                release_date=excluded.release_date,
                episode_files=excluded.episode_files,
                aired_episodes=excluded.aired_episodes,
                total_episodes=excluded.total_episodes,
                artist_monitored=excluded.artist_monitored,
                genre=excluded.genre,
                -- NULL: the profiles couldn't be read, so the last known one stays
                quality_profile_name=COALESCE(excluded.quality_profile_name, quality_profile_name)
                -- Never set here: matched, original_file, renamed_file, file_hash,
                -- plex_mapping_id, and created_at ("recently added" reads it).
            """

    def upsert(
        self,
        item: dict,
        asset_type: str,
        instance_type: str,
        instance_name: str,
    ) -> None:
        """Insert or update a single media record for a given instance/asset_type."""
        self.execute_query(
            self._UPSERT_SQL,
            self._prepare_upsert(item, asset_type, instance_type, instance_name),
        )

    def _prepare_upsert(
        self, item: dict, asset_type: str, instance_type: str, instance_name: str
    ) -> tuple:
        """An *arr item as _UPSERT_SQL's parameters."""
        required_keys = [
            "title",
            "normalized_title",
            "alternate_titles",
            "normalized_alternate_titles",
            "year",
            "tmdb_id",
            "tvdb_id",
            "imdb_id",
            "musicbrainz_id",
            "parent_musicbrainz_id",
            "parent_title",
            "folder",
            "root_folder",
            "media_file",
            "location",
            "tags",
            "season_number",
            "poster_url",
            "arr_id",
            # Advanced search filtering fields
            "status",
            "rating",
            "studio",
            "edition",
            "runtime",
            "language",
            "monitored",
            "has_content",
            "release_date",
            "episode_files",
            "aired_episodes",
            "total_episodes",
            "artist_monitored",
            "genre",
            "quality_profile_name",
        ]
        record = {k: item.get(k) for k in required_keys}
        record["asset_type"] = asset_type
        record["instance_name"] = instance_name
        # source == lowercase service type (must match sync_state.scope and
        # /instances/types). Normalize here so no caller can store it
        # title-cased — the webhook path passed "Sonarr", which nulled the
        # freshness lookup and broke the by-instance type labels/order.
        record["source"] = (
            instance_type.lower() if isinstance(instance_type, str) else instance_type
        )
        if asset_type == "movie":
            record["season_number"] = None

        for field in [
            "year",
            "tmdb_id",
            "tvdb_id",
            "imdb_id",
            "musicbrainz_id",
            "season_number",
            "poster_url",
            "arr_id",
            "runtime",
        ]:
            if record[field] == "" or (
                isinstance(record[field], str) and record[field].strip() == ""
            ):
                record[field] = None

        tags_value = item.get("tags")
        if tags_value is None:
            record["tags"] = json.dumps([])
        elif isinstance(tags_value, str):
            record["tags"] = tags_value
        else:
            record["tags"] = json.dumps(tags_value)

        for key in ("alternate_titles", "normalized_alternate_titles"):
            value = item.get(key)
            if value is None:
                record[key] = json.dumps([])
            elif isinstance(value, str):
                record[key] = value
            else:
                record[key] = json.dumps(value)

        identity_key = self._identity_key(record, asset_type, instance_name)

        return (
            identity_key,
            record["asset_type"],
            record["title"],
            record["normalized_title"],
            record["alternate_titles"],
            record["normalized_alternate_titles"],
            record["year"],
            record["tmdb_id"],
            record["tvdb_id"],
            record["imdb_id"],
            record.get("musicbrainz_id") or None,
            record.get("parent_musicbrainz_id") or None,
            record.get("parent_title") or None,
            record["folder"],
            record.get("root_folder") or None,
            record.get("media_file") or None,
            record["tags"],
            record["season_number"],
            0,
            instance_name,
            record["source"],
            record.get("poster_url") or None,
            record.get("arr_id") or None,
            record.get("status") or None,
            record.get("rating") or None,
            record.get("studio") or None,
            record.get("edition") or None,
            record.get("runtime") or None,
            record.get("language") or None,
            record.get("monitored", True),  # Default to True if not specified
            int(bool(record.get("has_content", True))),
            record.get("release_date") or None,
            record.get("episode_files"),
            record.get("aired_episodes"),
            record.get("total_episodes"),
            record.get("artist_monitored"),
            record.get("genre") or None,
            record.get("quality_profile_name"),
        )

    @staticmethod
    def _canonical_key(item: dict, asset_type: str, instance_name: str) -> tuple:
        """Returns the unique key for media_cache."""
        if asset_type == "movie":
            item["season_number"] = None

        def norm_int(val):
            if val in (None, "", "None"):
                return None
            try:
                return int(val)
            except Exception:
                return None

        def norm_str(val):
            if val in (None, "", "None"):
                return None
            return str(val).strip() if isinstance(val, str) else val

        return (
            asset_type,
            norm_str(item.get("title", "")),
            norm_int(item.get("year")),
            norm_int(item.get("tmdb_id")),
            norm_int(item.get("tvdb_id")),
            norm_str(item.get("imdb_id")),
            norm_int(item.get("season_number")),
            str(instance_name),
        )

    def get_by_instance(self, instance_name: str) -> list:
        """Return all media_cache records for the given instance."""
        return (
            self.execute_query(
                "SELECT * FROM media_cache WHERE instance_name=?",
                (instance_name,),
                fetch_all=True,
            )
            or []
        )

    def instance_names(self) -> List[str]:
        """Every instance_name that has rows cached."""
        rows = self.execute_query(
            "SELECT DISTINCT instance_name FROM media_cache", fetch_all=True
        )
        return [row["instance_name"] for row in rows or []]

    def movie_tmdb_ids(self) -> Set[int]:
        """TMDB ids of every cached movie, across instances."""
        rows = self.execute_query(
            "SELECT DISTINCT tmdb_id FROM media_cache"
            " WHERE asset_type='movie' AND tmdb_id IS NOT NULL",
            fetch_all=True,
        )
        return {row["tmdb_id"] for row in rows or []}

    def count_by_instance(self, instance_name: str) -> int:
        """Count rows for one instance without loading them (libraries are large)."""
        row = self.execute_query(
            "SELECT COUNT(*) AS total FROM media_cache WHERE instance_name=?",
            (instance_name,),
            fetch_one=True,
        )
        return int(row["total"]) if row else 0

    def get_by_id(self, id: int) -> Optional[dict]:
        """Return a single media_cache row by its unique integer ID."""
        return self.execute_query(
            "SELECT * FROM media_cache WHERE id=?", (id,), fetch_one=True
        )

    def set_downloaded(self, show_id: int, episodes: Iterable[Tuple[int, int]]) -> None:
        """Keep which (season, episode)s of a show have a file, as its Sonarr last told the card pass."""
        sql = "UPDATE media_cache SET downloaded_episodes=? WHERE id=?"
        self.execute_query(sql, (json.dumps(sorted(episodes)), show_id))

    def get_all(self) -> list:
        """Return all records from media_cache as a list of dicts."""
        return self.execute_query("SELECT * FROM media_cache", fetch_all=True) or []

    def get_matched_with_files(
        self,
        limit: int,
        asset_type: Optional[str] = None,
    ) -> list:
        """Up to `limit` matched rows that have a poster file, of `asset_type` when given."""
        # The limit is in SQL, so a preview never loads the whole table for a few rows
        where = "matched=1 AND original_file IS NOT NULL AND original_file != ''"
        params: list = []
        if asset_type:
            where += " AND asset_type = ?"
            params.append(asset_type)
        params.append(limit)
        return (
            self.execute_query(
                f"SELECT * FROM media_cache WHERE {where} LIMIT ?",
                tuple(params),
                fetch_all=True,
            )
            or []
        )

    def get_unmatched(self) -> list:
        """Return all media_cache records with neither a match nor a picked online picture."""
        return (
            self.execute_query(
                "SELECT * FROM media_cache WHERE matched=0 AND picked_url IS NULL",
                fetch_all=True,
            )
            or []
        )

    def reset_match_state(self) -> int:
        """Reset poster-match coverage to all-missing for rows the user hasn't
        curated.

        Clears the ``matched`` flag and all match metadata (status/confidence/
        reason + the matched poster file/timestamp) so the next poster_renamerr
        run re-matches from scratch. Preserves user-curated rows — ignored
        (dismissed) and user_confirmed (locked) — and the plex_mapping_id Plex
        identity (not poster-match state). Returns the number of previously
        matched rows that were reset.
        """
        # Scope COUNT and UPDATE identically so the returned count matches the
        # rows actually cleared. Include needs_review rows (match_status set but
        # matched = 0) — they carry match metadata that the reset clears too —
        # while excluding never-evaluated rows (no flag, no status).
        scope = f"(matched = 1 OR match_status IS NOT NULL) AND {_NOT_CURATED}"
        row = self.execute_query(
            f"SELECT COUNT(*) AS n FROM media_cache WHERE {scope}",
            fetch_one=True,
        )
        reset_count = int(row["n"]) if row else 0
        self.execute_query(
            "UPDATE media_cache SET matched = 0, match_status = NULL, "
            "match_confidence = NULL, match_reason = NULL, "
            "matched_poster_file = NULL, matched_at = NULL "
            f"WHERE {scope}"
        )
        return reset_count

    def get_needs_review(self) -> list:
        """Return rows flagged for human review (weak/ambiguous/unverified
        candidate), excluding ones the user has ignored."""
        return (
            self.execute_query(
                "SELECT * FROM media_cache "
                "WHERE match_status='needs_review' "
                "AND (ignored IS NULL OR ignored=0)",
                fetch_all=True,
            )
            or []
        )

    def get_ignored(self) -> list:
        """Return rows the user has dismissed (ignored=1)."""
        return (
            self.execute_query(
                "SELECT * FROM media_cache WHERE ignored=1", fetch_all=True
            )
            or []
        )

    def set_ignored(self, id: int, ignored: bool) -> None:
        """Toggle the user-dismissal flag for one media row; ignoring drops the lock."""
        # One statement, not two: a concurrent approve/unlock must not interleave
        # between the flag and the lock and leave the row in a mixed state.
        unlock = ", user_confirmed=0, picked_url=NULL" if ignored else ""
        self.execute_query(
            f"UPDATE media_cache SET ignored=?{unlock} WHERE id=?",
            (int(bool(ignored)), id),
        )

    def change_tags(
        self, id: int, add: List[str], remove: List[str]
    ) -> Optional[List[str]]:
        """Remove then add tags on one row in one write; its new tags, or None if gone."""
        # Read under the write lock: two syncs on one row must not drop each other's tag.
        with self.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT tags FROM media_cache WHERE id=?", (id,)).fetchone()
            if row is None:
                return None
            tags = _changed_tags(_stored_tags(row["tags"]), add, remove)
            conn.execute("UPDATE media_cache SET tags=? WHERE id=?", (json.dumps(tags), id))
            conn.commit()
        return tags

    def get_user_confirmed(self) -> list:
        """Return rows the user manually locked (user_confirmed=1) — surfaced in
        the Locked tab so they can be re-opened for review."""
        return (
            self.execute_query(
                "SELECT * FROM media_cache WHERE user_confirmed=1", fetch_all=True
            )
            or []
        )

    def set_user_confirmed(self, id: int, confirmed: bool) -> None:
        """Toggle the manual-pick lock for one media row. While set, match_item
        leaves the row's match untouched on re-scans."""
        self.execute_query(
            "UPDATE media_cache SET user_confirmed=?, picked_url=NULL WHERE id=?",
            (int(bool(confirmed)), id),
        )

    def pick_online(self, id: int, source: str, url: str) -> None:
        """Lock an artist or album to an online picture; a file it matched waits for the unlock."""
        self.execute_query(
            "UPDATE media_cache SET picked_source=?, picked_url=?, user_confirmed=1, "
            "ignored=0, match_status='matched', conflict_ids='[]', matched_at=?, "
            "matched_poster_file=NULL WHERE id=?",
            (source, url, datetime.now().isoformat(timespec="seconds"), id),
        )

    def has_online_pick(self) -> bool:
        """Whether any artist or album is locked to an online picture."""
        sql = "SELECT 1 FROM media_cache WHERE picked_url IS NOT NULL LIMIT 1"
        return bool(self.execute_query(sql, fetch_one=True))

    def set_renamed_file(self, id: int, path: Optional[str] = None) -> None:
        """Set where one media row's poster is staged; None un-stages it, so the next run stages it again."""
        self.execute_query(
            "UPDATE media_cache SET renamed_file=? WHERE id=?", (path, id)
        )

    def clear_staged(self, id: int) -> None:
        """Forget an unmatched media row's staged poster and its last match's file."""
        self.execute_query(
            "UPDATE media_cache SET renamed_file=NULL, staged_source=NULL,"
            " staged_source_mtime=NULL, original_file=NULL WHERE id=?",
            (id,),
        )

    def set_staged_source_mtime(self, id: int, mtime: float) -> None:
        """Record the mtime of one media row's staged source while it is current."""
        self.execute_query(
            "UPDATE media_cache SET staged_source_mtime=? WHERE id=?", (mtime, id)
        )

    def set_uploaded_items(self, id: int, items: Optional[str]) -> None:
        """Record which Plex items one media row's uploaded poster reached."""
        self.execute_query(
            "UPDATE media_cache SET uploaded_items=? WHERE id=?", (items, id)
        )

    def forget_uploads(self, ids: Iterable[int]) -> None:
        """Forget that these rows' posters are in Plex: another picture went over them."""
        sql = (
            "UPDATE media_cache SET uploaded_items=NULL, source_file_hash=NULL,"
            " file_hash=NULL, file_mtime=NULL WHERE id=?"
        )
        self._write_in_chunks((sql, (row_id,)) for row_id in ids)

    def approve_match(self, id: int) -> None:
        """Promote one reviewed media row to a full-confidence, user-locked match."""
        # Locking here rather than in a second statement — see set_ignored.
        self.execute_query(
            "UPDATE media_cache SET match_status='matched', match_confidence=1.0, "
            "conflict_ids='[]', user_confirmed=1, picked_url=NULL WHERE id=?",
            (id,),
        )

    def reopen_for_review(self, id: int) -> None:
        """Release one media row's manual lock and send it back to needs-review, or to unmatched when it has no match to review."""
        self.execute_query(
            "UPDATE media_cache SET match_status=CASE WHEN picked_url IS NOT NULL AND "
            "matched=0 THEN 'unmatched' ELSE 'needs_review' END, user_confirmed=0, "
            "picked_url=NULL WHERE id=?",
            (id,),
        )

    def set_match_provenance(
        self, id: int, matched_at: Optional[str], matched_poster_file: Optional[str]
    ) -> None:
        """Record (or clear, with None) when/what poster a media row matched.

        Done via a dedicated setter rather than update() because both fields
        must be settable to NULL on a no-match, which update()'s
        "None = leave untouched" convention can't express.
        """
        self.execute_query(
            "UPDATE media_cache SET matched_at=?, matched_poster_file=? WHERE id=?",
            (matched_at, matched_poster_file, id),
        )

    def get_recently_matched(self, limit: int = 50) -> list:
        """Return the poster_cache rows for the most-recently-matched media and
        collections, newest first.

        Links by file path (not poster_cache.id) so it survives the cache's
        clear-and-reinsert on every scan. UNIONs media + collections so the
        reel covers movies, shows, seasons, and collections.
        """
        return (
            self.execute_query(
                """
                SELECT pc.*, m.matched_at AS matched_at
                FROM poster_cache pc
                JOIN (
                    SELECT matched_poster_file, matched_at
                    FROM media_cache
                    WHERE matched_poster_file IS NOT NULL AND matched_at IS NOT NULL
                    UNION ALL
                    SELECT matched_poster_file, matched_at
                    FROM collections_cache
                    WHERE matched_poster_file IS NOT NULL AND matched_at IS NOT NULL
                ) m ON pc.file = m.matched_poster_file
                ORDER BY m.matched_at DESC
                LIMIT ?
                """,
                (limit,),
                fetch_all=True,
            )
            or []
        )

    def clear(self) -> None:
        """Delete all rows from media_cache."""
        self.execute_query("DELETE FROM media_cache")

    def clear_by_instance_and_type(self, instance_name, asset_type) -> None:
        """Delete all rows from media_cache for a given instance and asset_type."""
        self.execute_query(
            "DELETE FROM media_cache WHERE instance_name=? AND asset_type=?",
            (instance_name, asset_type),
        )

    def rekey_instance(self, instance_name: str, conn: Optional[sqlite3.Connection] = None) -> None:
        """Give rows that a rename left with the old name in their identity key the new one."""
        new_key = (
            "instance_name || "
            "substr(identity_key, instr(identity_key, '|' || asset_type || '|'))"
        )
        left = (
            "WHERE instance_name=? "
            "AND instr(identity_key, instance_name || '|' || asset_type || '|') <> 1 "
            "AND instr(identity_key, '|' || asset_type || '|') > 0"
        )
        # A pick on the row that already has the new key is the later one: it stays.
        self.execute_query(
            f"DELETE FROM media_cache {left} AND {new_key} IN "
            f"(SELECT identity_key FROM media_cache WHERE NOT ({_NOT_CURATED}))",
            (instance_name,),
            conn=conn,
        )
        self.execute_query(
            f"UPDATE OR REPLACE media_cache SET identity_key = {new_key} {left}",
            (instance_name,),
            conn=conn,
        )

    def delete_uncurated(self, kind: str, instance_name: str) -> int:
        """Delete the rows of one instance of *arr type ``kind`` that the user neither ignored nor locked; returns rows deleted."""
        # LOWER: rows written before upsert lowercased it carry "Lidarr".
        return (
            self.execute_query(
                "DELETE FROM media_cache WHERE instance_name=? AND LOWER(source)=? "
                f"AND {_NOT_CURATED}",
                (instance_name, kind),
            )
            or 0
        )

    def get_by_title_year_instance(
        self, title: str, year: int = None, instance_name: str = None
    ):
        """
        Get media records by title, year, and instance name.
        Returns list of records including seasons for shows.
        """
        query = """
            SELECT * FROM media_cache 
            WHERE title = ? AND instance_name = ?
        """
        params = [title, instance_name]

        if year is not None:
            query += " AND year = ?"
            params.append(year)

        query += " ORDER BY season_number ASC NULLS FIRST"

        return self.execute_query(query, tuple(params), fetch_all=True)

    def in_another_instance(self, row: dict) -> bool:
        """Whether another *arr instance has ``row``'s film or series."""
        own = _ARR_OWN_ID.get(row.get("asset_type"))
        if not own or not row.get(own):
            return False
        return bool(
            self.execute_query(
                f"SELECT 1 FROM media_cache WHERE asset_type=? AND {own}=? "
                f"AND instance_name != ? LIMIT 1",
                (row["asset_type"], row[own], row.get("instance_name")),
                fetch_one=True,
            )
        )

    def delete_by_id(self, id: int) -> None:
        """Delete a single record by its unique integer ID."""
        self.execute_query("DELETE FROM media_cache WHERE id=?", (id,))

    def delete_by_ids(self, ids: List[int]) -> int:
        """Delete records by integer ID; returns rows deleted."""
        # No round trip for an empty list (SQLite accepts `IN ()` and deletes
        # nothing) — and the empty case must never fall through to a bare DELETE.
        if not ids:
            return 0
        # Chunked: one placeholder per id would blow SQLITE_MAX_VARIABLE_NUMBER.
        deleted = 0
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            deleted += (
                self.execute_query(
                    f"DELETE FROM media_cache WHERE id IN ({placeholders})",
                    tuple(chunk),
                )
                or 0
            )
        return deleted

    def get_by_keys(
        self,
        asset_type: str,
        title: str,
        year: str,
        tmdb_id: int,
        tvdb_id: int,
        imdb_id: str,
        season_number: int,
        instance_name: str,
    ) -> List[dict]:
        """Get records by specific keys - handles shows with multiple seasons."""
        # If asset_type is 'show' and season_number is None, get all seasons and the show record
        if asset_type == "show" and season_number is None:
            query = """
            SELECT * FROM media_cache
            WHERE asset_type=? AND title=? AND year IS ?
            AND tmdb_id IS ? AND tvdb_id IS ? AND imdb_id IS ?
            AND instance_name=?
            """
            params = (
                asset_type,
                title,
                year if year not in ("", None) else None,
                tmdb_id if tmdb_id not in ("", None) else None,
                tvdb_id if tvdb_id not in ("", None) else None,
                imdb_id if imdb_id not in ("", None) else None,
                instance_name,
            )
            rows = self.execute_query(query, params, fetch_all=True)
            return rows or []
        else:
            # regular case: one record
            query = """
            SELECT * FROM media_cache
            WHERE asset_type=? AND title=? AND year IS ?
            AND tmdb_id IS ? AND tvdb_id IS ? AND imdb_id IS ?
            AND season_number IS ? AND instance_name=?
            """
            params = (
                asset_type,
                title,
                year if year not in ("", None) else None,
                tmdb_id if tmdb_id not in ("", None) else None,
                tvdb_id if tvdb_id not in ("", None) else None,
                imdb_id if imdb_id not in ("", None) else None,
                season_number if season_number not in ("", None) else None,
                instance_name,
            )
            rows = self.execute_query(query, params, fetch_all=True)
            return rows or []

    def update(
        self,
        asset_type: str,
        title: str,
        year: Optional[Any],
        instance_name: str,
        matched_value: Optional[Any] = None,
        season_number: Optional[Any] = None,
        original_file: Optional[Any] = None,
        renamed_file: Optional[Any] = None,
        file_hash: Optional[Any] = None,
        file_mtime: Optional[Any] = None,
        uploaded_items: Optional[Any] = None,
        source_file_hash: Optional[Any] = None,
        poster_url: Optional[Any] = None,
        arr_id: Optional[Any] = None,
        tmdb_id: Optional[Any] = None,
        # Advanced search fields
        status: Optional[Any] = None,
        rating: Optional[Any] = None,
        studio: Optional[Any] = None,
        edition: Optional[Any] = None,
        runtime: Optional[Any] = None,
        language: Optional[Any] = None,
        monitored: Optional[Any] = None,
        # Match transparency / lifecycle fields. Each is only written when
        # explicitly passed (None = leave untouched), so the rename phase can
        # clear `matched` without wiping match_status/reason.
        match_status: Optional[Any] = None,
        match_confidence: Optional[Any] = None,
        match_reason: Optional[Any] = None,
        ignored: Optional[Any] = None,
        conflict_ids: Optional[Any] = None,
        rename_history: Optional[Any] = None,
        staged_source: Optional[Any] = None,
        staged_source_mtime: Optional[Any] = None,
        id: Optional[Any] = None,
    ) -> None:
        """Update fields for a given media record."""
        set_clauses = []
        params = []

        if matched_value is not None:
            set_clauses.append("matched=?")
            params.append(int(bool(matched_value)))

        if original_file is not None:
            set_clauses.append("original_file=?")
            params.append(original_file)

        staging = (
            ("renamed_file", renamed_file),
            ("staged_source", staged_source),
            ("staged_source_mtime", staged_source_mtime),
        )
        for column, value in staging:
            if value is not None:
                set_clauses.append(f"{column}=?")
                params.append(value)

        if file_hash is not None:
            set_clauses.append("file_hash=?")
            params.append(file_hash)

        if file_mtime is not None:
            set_clauses.append("file_mtime=?")
            params.append(float(file_mtime))

        if uploaded_items is not None:
            set_clauses.append("uploaded_items=?")
            params.append(uploaded_items)

        if source_file_hash is not None:
            set_clauses.append("source_file_hash=?")
            params.append(source_file_hash)

        if poster_url is not None:
            set_clauses.append("poster_url=?")
            params.append(poster_url)

        if arr_id is not None:
            set_clauses.append("arr_id=?")
            params.append(arr_id)

        if tmdb_id is not None:
            set_clauses.append("tmdb_id=?")
            params.append(int(tmdb_id))

        # Advanced search fields
        if status is not None:
            set_clauses.append("status=?")
            params.append(status)

        if rating is not None:
            set_clauses.append("rating=?")
            params.append(rating)

        if studio is not None:
            set_clauses.append("studio=?")
            params.append(studio)

        if edition is not None:
            set_clauses.append("edition=?")
            params.append(edition)

        if runtime is not None:
            set_clauses.append("runtime=?")
            params.append(runtime)

        if language is not None:
            set_clauses.append("language=?")
            params.append(language)

        if monitored is not None:
            set_clauses.append("monitored=?")
            params.append(int(bool(monitored)))

        if match_status is not None:
            set_clauses.append("match_status=?")
            params.append(match_status)

        if match_confidence is not None:
            set_clauses.append("match_confidence=?")
            params.append(float(match_confidence))

        if match_reason is not None:
            set_clauses.append("match_reason=?")
            params.append(match_reason)

        if ignored is not None:
            set_clauses.append("ignored=?")
            params.append(int(bool(ignored)))

        if conflict_ids is not None:
            set_clauses.append("conflict_ids=?")
            params.append(conflict_ids)

        if rename_history is not None:
            set_clauses.append("rename_history=?")
            params.append(rename_history)

        if not set_clauses:
            return

        if id is not None:
            query = f"""
                UPDATE media_cache
                SET {", ".join(set_clauses)}
                WHERE id=?
            """
            params.append(id)
            self.execute_query(query, tuple(params))
            return

        query = f"""
            UPDATE media_cache
            SET {", ".join(set_clauses)}
            WHERE asset_type=? AND title=? AND instance_name=?
        """
        params.extend([asset_type, title, instance_name])

        if year is None:
            query += " AND year IS NULL"
        else:
            query += " AND year=?"
            params.append(year)

        if season_number is None:
            query += " AND season_number IS NULL"
        else:
            query += " AND season_number=?"
            params.append(season_number)

        self.execute_query(query, tuple(params))

    def search(
        self,
        query: Optional[str] = None,
        asset_type: Optional[str] = None,
        genres: Optional[List[str]] = None,
        year_min: Optional[int] = None,
        year_max: Optional[int] = None,
        rating_min: Optional[float] = None,
        rating_max: Optional[float] = None,
        instance_name: Optional[str] = None,
        matched: Optional[int] = None,
        sort: str = "title",
        order: str = "asc",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Search media_cache with filters and pagination.

        Args:
            query: Free-text search matched against title fields, an album's artist too.
            asset_type: Filter by asset type (movie, show, artist, album, all).
            genres: List of genre strings to match (OR logic).
            year_min: Minimum release year (inclusive).
            year_max: Maximum release year (inclusive).
            rating_min: Minimum rating value (inclusive, cast from TEXT).
            rating_max: Maximum rating value (inclusive, cast from TEXT).
            instance_name: Restrict results to a single instance.
            matched: Filter by matched flag (0 or 1).
            sort: Column to sort by (title, year, rating).
            order: Sort direction (asc or desc).
            limit: Maximum rows to return.
            offset: Number of rows to skip.

        Returns:
            Dict with ``items``, ``total``, ``limit``, and ``offset``.
        """
        conditions: List[str] = []
        params: List[Any] = []

        if query:
            # Normalize the query for the normalized_title column so
            # hyphenated / special-char searches ("X-Men:") hit the rows
            # whose normalized form has the punctuation stripped. Raw
            # title LIKE is the case-insensitive fallback for exact
            # stored substrings. Same fix as poster_cache.search.
            # Escape LIKE metacharacters so a query with %/_ matches literally.
            norm_esc = escape_like(normalize_titles(query))
            raw_esc = escape_like(query)
            name = "title LIKE ? ESCAPE '\\'"
            name_params = [f"%{raw_esc}%"]
            if norm_esc:  # can be empty ("!!!", "(1999)"), and "%%" matches every row
                name += " OR normalized_title LIKE ? ESCAPE '\\'"
                name_params.append(f"%{norm_esc}%")
            # An album is found whenever its artist's own row is.
            sub = [
                name,
                "parent_title IN (SELECT title FROM media_cache "
                f"WHERE asset_type = 'artist' AND ({name}))",
            ]
            sub_params: List[Any] = name_params * 2
            # Also match an id pasted from a filename tag ({tmdb-…}/{tvdb-…}/
            # {imdb-tt…}) or a bare IMDb id, so users can search by id.
            tmdb, tvdb, imdb = parse_search_id(query)
            if tmdb is not None:
                sub.append("tmdb_id = ?")
                sub_params.append(tmdb)
            if tvdb is not None:
                sub.append("tvdb_id = ?")
                sub_params.append(tvdb)
            if imdb:
                sub.append("LOWER(imdb_id) = ?")
                sub_params.append(imdb.lower())
            conditions.append("(" + " OR ".join(sub) + ")")
            params.extend(sub_params)

        if asset_type and asset_type != "all":
            conditions.append("asset_type = ?")
            params.append(asset_type)

        if genres:
            genre_conditions = ["genre LIKE ? ESCAPE '\\'" for _ in genres]
            conditions.append(f"({' OR '.join(genre_conditions)})")
            params.extend(f"%{escape_like(g)}%" for g in genres)

        if year_min is not None:
            conditions.append("CAST(year AS INTEGER) >= ?")
            params.append(year_min)
        if year_max is not None:
            conditions.append("CAST(year AS INTEGER) <= ?")
            params.append(year_max)

        # `rating` stores a TEXT content certification (PG, TV-MA, …), not a
        # numeric score: CAST(rating AS REAL) is always 0.0, so a numeric range
        # would silently drop every certified row. No numeric column exists to
        # filter on, so the range is intentionally not applied.
        _ = (rating_min, rating_max)

        if instance_name:
            conditions.append("instance_name = ?")
            params.append(instance_name)

        if matched is not None:
            conditions.append("matched = ?")
            params.append(matched)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        count_result = self.execute_query(
            f"SELECT COUNT(*) as total FROM media_cache {where}",
            tuple(params),
            fetch_one=True,
        )
        total = count_result["total"] if count_result else 0

        sort_col = {
            "title": "normalized_title",
            "year": "CAST(year AS INTEGER)",
            "rating": "rating",
            "runtime": "CAST(runtime AS INTEGER)",
        }.get(sort, "normalized_title")
        order_dir = "DESC" if order == "desc" else "ASC"

        data_params = list(params) + [limit, offset]
        items = (
            self.execute_query(
                f"SELECT * FROM media_cache {where} ORDER BY {sort_col} {order_dir} LIMIT ? OFFSET ?",
                tuple(data_params),
                fetch_all=True,
            )
            or []
        )

        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def get_distinct_genres(self, asset_type: Optional[str] = None) -> List[str]:
        """Extract unique genres from all media_cache entries."""
        where = ""
        params: tuple = ()
        if asset_type and asset_type != "all":
            where = "AND asset_type = ?"
            params = (asset_type,)

        rows = (
            self.execute_query(
                f"SELECT DISTINCT genre FROM media_cache WHERE genre IS NOT NULL AND genre != '' {where}",
                params,
                fetch_all=True,
            )
            or []
        )

        genres: set = set()
        for row in rows:
            raw = row.get("genre", "")
            if not raw:
                continue
            # Handle JSON array format
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    genres.update(str(g).strip() for g in parsed if g)
                    continue
            except (json.JSONDecodeError, TypeError):
                pass
            # Handle comma-separated or plain text
            for g in raw.split(","):
                g = g.strip()
                if g:
                    genres.add(g)

        return sorted(genres)

    def find_duplicates(self, asset_type: Optional[str] = None) -> list:
        """Find genuine duplicate media entries WITHIN a single instance.

        Identity-based detection: two or more media_cache rows from the
        same ARR instance that share the same external ID (musicbrainz
        for artists, otherwise tvdb_id / tmdb_id / imdb_id). Rows
        without any external ID are excluded — they can't be matched
        safely.

        Season rows are excluded so a multi-season show isn't reported
        as duplicates of itself. Cross-instance overlap (Radarr +
        Radarr4K) is intentional quality coverage and is NOT reported.
        """
        where = ""
        params: tuple = ()
        if asset_type and asset_type != "all":
            where = "AND asset_type = ?"
            params = (asset_type,)

        return (
            self.execute_query(
                f"""
                SELECT MIN(normalized_title) as normalized_title,
                       MIN(title) as title,
                       MIN(year) as year,
                       GROUP_CONCAT(DISTINCT asset_type) as asset_types,
                       instance_name,
                       COUNT(*) as count,
                       GROUP_CONCAT(id) as ids,
                       GROUP_CONCAT(instance_name) as instances,
                       json_group_array(folder) as folders,
                       COALESCE(
                           'mb:' || musicbrainz_id,
                           'tvdb:' || tvdb_id,
                           'tmdb:' || tmdb_id,
                           'imdb:' || imdb_id
                       ) as identity
                FROM media_cache
                WHERE season_number IS NULL
                  AND (musicbrainz_id IS NOT NULL
                       OR tvdb_id IS NOT NULL
                       OR tmdb_id IS NOT NULL
                       OR imdb_id IS NOT NULL)
                  {where}
                GROUP BY instance_name, identity
                HAVING COUNT(*) > 1
                ORDER BY count DESC
                """,
                params,
                fetch_all=True,
            )
            or []
        )

    def find_folder_collisions(self, asset_type: Optional[str] = None) -> list:
        """Find rows whose folders look like the same item but have
        ambiguous external IDs.

        Two rows within the same instance share a normalized title but
        differ in external IDs (tvdb / tmdb / imdb / musicbrainz). We
        only surface a collision when at least one row is missing an
        external ID — that's when the user genuinely can't tell the
        rows apart from metadata alone.

        When every row has a distinct external ID of its own, the items
        are unambiguously different (e.g. ``Destination X (US)`` vs
        ``Destination X (UK)``, or REZZ the EDM producer vs REZZ the
        pop artist). Those are suppressed; the user has already
        organized them.
        """
        where = ""
        params: tuple = ()
        if asset_type and asset_type != "all":
            where = "AND asset_type = ?"
            params = (asset_type,)

        rows = (
            self.execute_query(
                f"""
                SELECT id, title, normalized_title, year, instance_name,
                       folder, tvdb_id, tmdb_id, imdb_id, musicbrainz_id,
                       asset_type
                FROM media_cache
                WHERE season_number IS NULL
                  AND normalized_title IS NOT NULL
                  AND normalized_title != ''
                  {where}
                """,
                params,
                fetch_all=True,
            )
            or []
        )

        # Group by (instance, normalized_title, year) and only keep
        # groups whose external IDs are not all the same — i.e. the
        # title looks duplicated but the items are different shows.
        groups: dict = {}
        for r in rows:
            key = (r.get("instance_name"), r.get("normalized_title"), r.get("year"))
            groups.setdefault(key, []).append(r)

        collisions = []
        for (instance, norm_title, year), members in groups.items():
            if len(members) < 2:
                continue

            # Best external ID per row, in priority order. None means
            # the row has no external ID at all.
            per_row_ids: list = []
            for m in members:
                mbid = m.get("musicbrainz_id")
                tvdb = m.get("tvdb_id")
                tmdb = m.get("tmdb_id")
                imdb = m.get("imdb_id")
                if mbid:
                    per_row_ids.append(f"mb:{mbid}")
                elif tvdb is not None:
                    per_row_ids.append(f"tvdb:{tvdb}")
                elif tmdb is not None:
                    per_row_ids.append(f"tmdb:{tmdb}")
                elif imdb is not None:
                    per_row_ids.append(f"imdb:{imdb}")
                else:
                    per_row_ids.append(None)

            # Every row has a real external ID and they're all distinct
            # → unambiguously different items the user has already
            # organized (Destination X US/UK, REZZ EDM/pop, etc.).
            if all(per_row_ids) and len(set(per_row_ids)) == len(per_row_ids):
                continue

            # One per member, in member order: the page pairs it with titles and folders by position.
            identities = [
                per_row_ids[i] or f"row:{m.get('id')}" for i, m in enumerate(members)
            ]

            # All members share the same external ID → it's a genuine
            # duplicate, handled by find_duplicates(). Skip here.
            if len(set(identities)) < 2:
                continue

            collisions.append(
                {
                    "normalized_title": norm_title,
                    "title": members[0].get("title"),
                    "year": year,
                    "instance_name": instance,
                    "count": len(members),
                    # A collision groups by title, so members can be a movie AND
                    # a show — one type can't represent the group.
                    "asset_types": ",".join(
                        sorted({m.get("asset_type") or "" for m in members} - {""})
                    ),
                    "ids": ",".join(str(m.get("id", "")) for m in members),
                    "instances": ",".join(m.get("instance_name", "") for m in members),
                    "folders": json.dumps([m.get("folder") or "" for m in members]),
                    "identities": ",".join(identities),
                    "titles": json.dumps([m.get("title") or "" for m in members]),
                }
            )

        collisions.sort(key=lambda c: c["count"], reverse=True)
        return collisions

    def find_low_rated(
        self,
        max_rating: float,
        limit: int = 100,
        offset: int = 0,
        asset_type: Optional[str] = None,
    ) -> list:
        """Return rows whose rating casts numerically below `max_rating`, lowest first."""
        clauses = ["rating IS NOT NULL", "rating != ''", "CAST(rating AS REAL) < ?"]
        params: list = [float(max_rating)]
        if asset_type:
            clauses.append("asset_type=?")
            params.append(asset_type)
        where = "WHERE " + " AND ".join(clauses)
        return (
            self.execute_query(
                f"SELECT * FROM media_cache {where} "
                "ORDER BY CAST(rating AS REAL) ASC, id ASC LIMIT ? OFFSET ?",
                tuple(params) + (limit, offset),
                fetch_all=True,
            )
            or []
        )

    def get_arr_linked(self) -> list:
        """Return the identity/location fields of every row sourced from an *arr."""
        return (
            self.execute_query(
                "SELECT id, title, asset_type, instance_name, arr_id, folder, "
                "root_folder, parent_musicbrainz_id FROM media_cache "
                "WHERE arr_id IS NOT NULL AND instance_name IS NOT NULL",
                fetch_all=True,
            )
            or []
        )

    def find_by_tag(self, tag: str) -> list:
        """Return the identifier fields of every row whose tags contain `tag`."""
        # tags is written with json.dumps, so match the quoted element — a bare
        # substring would also hit tags that merely start with `tag`.
        return (
            self.execute_query(
                "SELECT id, tmdb_id, tvdb_id, imdb_id, season_number, title, year "
                "FROM media_cache WHERE tags LIKE ? ESCAPE '\\'",
                (f'%"{escape_like(tag)}"%',),
                fetch_all=True,
            )
            or []
        )

    def find_by_original_file(self, file: str) -> list:
        """Identity fields and online pick of the rows whose poster is ``file``, the path stored."""
        return (
            self.execute_query(
                "SELECT id, title, instance_name, asset_type, year, season_number, "
                "picked_url FROM media_cache WHERE original_file = ?",
                (file,),
                fetch_all=True,
            )
            or []
        )

    def sync_for_instance(
        self,
        instance_name: str,
        instance_type: str,
        asset_type: str,
        fresh_media: list,
        logger: Optional[Any] = None,
    ) -> None:
        """Make one instance's rows of ``asset_type`` match ``fresh_media``."""
        # A rename by an older CHUB left the old keys: the sync would delete the fresh rows.
        self.rekey_instance(instance_name)
        db_rows = (
            self.execute_query(
                "SELECT * FROM media_cache WHERE instance_name=? AND asset_type=?",
                (instance_name, asset_type),
                fetch_all=True,
            )
            or []
        )

        db_map = {row["identity_key"]: row for row in db_rows}
        fresh_map = {
            self._identity_key(item, asset_type, instance_name): item
            for item in fresh_media
        }

        # In chunks: a commit per row takes minutes on a library of many albums.
        self._write_in_chunks(
            (
                self._UPSERT_SQL,
                self._prepare_upsert(item, asset_type, instance_type, instance_name),
            )
            for item in fresh_map.values()
        )
        gone = [row for key, row in db_map.items() if key not in fresh_map]
        self._write_in_chunks(
            ("DELETE FROM media_cache WHERE identity_key = ?", (row["identity_key"],))
            for row in gone
        )

        if logger:
            added = [item for key, item in fresh_map.items() if key not in db_map]
            for verb, items in (("ADD", added), ("DELETE", gone)):
                for item in items:
                    season = item.get("season_number")
                    season_str = f" Season: {season}," if season is not None else ""
                    logger.debug(
                        f"[{verb}] Title: {item.get('title')} ({item.get('year')}) "
                        f"({asset_type}),{season_str} from {instance_name}"
                    )

        if logger:
            logger.info(
                f"[SYNC] Media cache for {instance_name} ({asset_type}) synchronized. {len(fresh_media)} items present."
            )
