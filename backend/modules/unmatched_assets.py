# modules/unmatched_assets.py

import json
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Sequence, Set

from backend.modules.card_placer import cards_there
from backend.modules.episode_cards import Episode
from backend.modules.music_gaps import music_gaps
from backend.util.base_module import ChubModule
from backend.util.database import ChubDB
from backend.util.database.media_cache import MediaCache
from backend.util.lidarr_cache_scope import art_matched_lidarr, poster_matched_lidarr
from backend.util.logger import Logger
from backend.util.music_art import SOURCE_NAMES
from backend.util.normalization import title_listed
from backend.util.notification import NotificationManager
from backend.util.release_readiness import is_release_ready
from backend.util.tmdb import collection_links

MUSIC_TYPES = ("artist", "album")
MUSIC_KEYS = ("artists", "albums")
# Each type a user can hide, in the order the report lists them.
TYPE_KEYS = ("movies", "series", "seasons", *MUSIC_KEYS, "collections", "episode_cards")
# Reported only when there are any.
OPTIONAL_KEYS = (*MUSIC_KEYS, "episode_cards")
# What the page shows or acts on; a big Lidarr has tens of thousands of rows.
MUSIC_FIELDS = (
    "id",
    "title",
    "parent_title",
    "year",
    "asset_type",
    "instance_name",
    "musicbrainz_id",
    "match_reason",
)


CARD_FIELDS = ("title", "year", "instance_name", "tmdb_id", "tvdb_id", "imdb_id")


def _type_key(row: Dict[str, Any]) -> Optional[str]:
    """The TYPE_KEYS entry a media row counts under."""
    if row.get("asset_type") in ("show", "series"):
        return "series" if row.get("season_number") is None else "seasons"
    singular = {"movie": "movies", "artist": "artists", "album": "albums"}
    return singular.get(row.get("asset_type"))


def _is_unmonitored(asset: Dict[str, Any]) -> bool:
    """True when the row, or an album's artist, is known to be unmonitored."""
    flags = (asset.get("monitored"), asset.get("artist_monitored"))
    return any(flag is not None and not flag for flag in flags)


def _coverage(total: int, unmatched: int) -> Dict[str, Any]:
    """One summary row."""
    return {
        "total": total,
        "unmatched": unmatched,
        "percent_complete": (total - unmatched) / total * 100 if total else 0,
    }


def _percent_text(row: Dict[str, Any]) -> str:
    """A summary row's percentage; "n/a" when it has no items. Below 100 it never rounds up to 100."""
    if not row["total"]:
        return "n/a"
    percent = row["percent_complete"]
    return f"{min(percent, 99.99) if percent < 100 else percent:.2f}%"


def _summary_table(summary: Dict[str, Any]) -> List[List[Any]]:
    """The summary as a table: the types shown, an optional one only when there are any."""
    keys = [
        key
        for key in (*TYPE_KEYS, "grand_total")
        if key in summary and (key not in OPTIONAL_KEYS or summary[key]["total"])
    ]
    return [["Type", "Total", "Unmatched", "Percent Complete"]] + [
        [
            key.replace("_", " ").title(),
            summary[key]["total"],
            summary[key]["unmatched"],
            _percent_text(summary[key]),
        ]
        for key in keys
    ]


def _log_line(asset_type: str, item: Dict[str, Any]) -> str:
    """One unmatched item, and what it lacks, for the log."""
    title = item.get("title", "Unknown")
    if asset_type == "series":
        parts = ["main"] if item.get("missing_main_poster") else []
        seasons = sorted(item.get("missing_seasons", []))
        parts += [", ".join(f"S{season}" for season in seasons)] if seasons else []
        return f"{title} ({item.get('year', '')}) — missing: {' + '.join(parts)}"
    if asset_type == "episode_cards":
        counts = f"{item['placed']} of {item['total']} episodes have a card"
        return f"{title} ({item['year']}) — {counts}"
    artist = f"{item['parent_title']} - " if item.get("parent_title") else ""
    year = f" ({item['year']})" if item.get("year") else ""
    return f"{artist}{title}{year}"


def _card_gaps(cards: Set[Episode], seasons: Dict[int, int]) -> List[Dict[str, int]]:
    """The seasons with more episode files than ``cards``, and how many lack one."""
    counts = Counter(season for season, _ in cards)
    return [
        {"season_number": season, "missing": files - counts[season], "total": files}
        for season, files in sorted(seasons.items())
        if counts[season] < files
    ]


class UnmatchedAssets(ChubModule):
    # The Lidarrs whose music counts, of those in allowed_instances.
    music_instances: Sequence[str] = ()

    def __init__(self, logger: Optional[Logger] = None) -> None:
        """
        Standard constructor using dependency injection.

        Args:
            logger: Logger instance
        """
        super().__init__(logger=logger)

        self.allowed_instances: set = set()
        self.plex_libraries: Dict[str, set] = {}

        self.unmatched_media: List[Dict] = []
        self.unmatched_collections: List[Dict] = []
        self.all_media: List[Dict] = []
        self.all_collections: List[Dict] = []

    def fetch_data(self, db: ChubDB) -> None:
        self.unmatched_media = db.media.get_unmatched()
        links = collection_links(db, self.full_config.tmdb)
        self.unmatched_collections = [
            {**row, "tmdb_collection_id": links.get(row["id"])}
            for row in db.collection.get_unmatched()
        ]
        self.all_media = db.media.get_all()
        self.all_collections = db.collection.get_all()

    def _judge_online_music(self, db: ChubDB) -> None:
        """Count music that has an online source by what a run saw in Plex, not by the user's files."""
        gaps = music_gaps(self.full_config, self.all_media, db.music_art.rows())
        self.unmatched_media = [
            row for row in self.unmatched_media if row["id"] not in gaps
        ] + [
            {**row, "match_reason": gaps[row["id"]]}
            for row in self.all_media
            if gaps.get(row["id"])
        ]

    def compute_instance_filters(self) -> None:
        for name in getattr(self.config, "instances", []):
            if isinstance(name, str):
                self.allowed_instances.add(name)
        for scope in getattr(self.config, "plex_scope", []) or []:
            self.allowed_instances.add(scope.instance)
            libs = set(scope.library_names or [])
            if libs:  # empty == all libraries -> no narrowing
                self.plex_libraries[scope.instance] = libs

    def allowed_media(self, asset: Dict[str, Any]) -> bool:
        inst = asset.get("instance_name")
        if not inst or inst not in self.allowed_instances:
            return False
        return asset.get("asset_type") not in MUSIC_TYPES or inst in self.music_instances

    def allowed_collection(self, asset: Dict[str, Any]) -> bool:
        inst = asset.get("instance_name")
        lib = asset.get("library_name")
        if inst not in self.allowed_instances:
            return False
        if inst in self.plex_libraries:
            if lib not in self.plex_libraries[inst]:
                return False
        return not title_listed(asset.get("title"), getattr(self.config, "ignore_collections", []))

    def filter_by_instance(self) -> None:
        self.unmatched_media = [
            a for a in self.unmatched_media if self.allowed_media(a)
        ]
        self.unmatched_collections = [
            a for a in self.unmatched_collections if self.allowed_collection(a)
        ]
        self.all_media = [a for a in self.all_media if self.allowed_media(a)]
        self.all_collections = [
            a for a in self.all_collections if self.allowed_collection(a)
        ]

    def should_include(self, asset: Dict[str, Any]) -> bool:
        cfg = self.config
        # User-dismissed rows never appear in unmatched/review reports.
        if asset.get("ignored"):
            return False
        # Release-readiness gate (unreleased status / undownloaded): items with
        # nothing in Plex to attach a poster to. Shared with Asset Renamerr's
        # apply gate via release_readiness so the two can't drift.
        if not is_release_ready(asset):
            return False
        if getattr(cfg, "ignore_unmonitored", False) and _is_unmonitored(asset):
            return False
        if (
            getattr(cfg, "ignore_folders", [])
            and asset.get("folder") in cfg.ignore_folders
        ):
            return False
        if asset.get("quality_profile_name") in getattr(cfg, "ignore_profiles", []):
            return False
        tags = asset.get("tags", [])
        if isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except Exception:
                tags = [t.strip() for t in tags.split(",") if t.strip()]
        ignore_tags = {tag.lower() for tag in getattr(cfg, "ignore_tags", [])}
        if any(tag.lower() in ignore_tags for tag in tags or []):
            return False
        # An ignored artist takes the albums along
        titles = (asset.get("title"), asset.get("parent_title"))
        return not any(title_listed(title, getattr(cfg, "ignore_titles", [])) for title in titles)

    def _hides(self, key: Optional[str]) -> bool:
        return key in getattr(self.config, "hidden_types", [])

    def _library_types(self) -> Set[str]:
        """The types of the rows read; before filter_by_config, ignored ones count too."""
        collections = {"collections"} if self.all_collections else set()
        return collections | {_type_key(row) for row in self.all_media}

    def filter_by_type(self) -> None:
        """List no row of a type the user hides; calculate_stats leaves it out of the counts."""
        self.unmatched_media = [
            a for a in self.unmatched_media if not self._hides(_type_key(a))
        ]
        if self._hides("collections"):
            self.unmatched_collections = []

    def card_coverage(self, db: ChubDB) -> List[Dict[str, Any]]:
        """Per show CHUB placed a card for, how many of its downloaded episodes have one."""
        config = self.full_config.poster_renamerr
        if not config.episode_cards:
            return []
        plex = config.apply_method == "plex"
        placed: Dict[str, Set[Episode]] = defaultdict(set)
        for row in (db.card_uploads if plex else db.episode_cards).rows():
            placed[row["identity_key"]].add((row["season_number"], row["episode_number"]))
        files: Dict[tuple, Dict[int, int]] = defaultdict(dict)
        for row in self.all_media:
            if row["season_number"] is not None:
                show = files[row["instance_name"], row["arr_id"]]
                show[row["season_number"]] = row["episode_files"] or 0
        own = cards_there(config)
        coverage = []
        for row in self.all_media:
            seasons = files.get((row["instance_name"], row["arr_id"]), {})
            total = sum(seasons.values())
            key = MediaCache.media_identity(row) if plex else row["identity_key"]
            if (
                key not in placed  # a season's row never is
                or row["instance_name"] not in config.instances
                or not total
            ):
                continue
            cards = placed[key]
            gaps = _card_gaps(cards, seasons)
            if gaps and not plex:  # a downloaded episode's own card from the user fills it too
                known = json.loads(row["downloaded_episodes"] or "[]")
                downloaded = {tuple(episode) for episode in known}
                gaps = _card_gaps(cards | own(row["folder"]) & downloaded, seasons)
            coverage.append(
                {
                    **{field: row[field] for field in CARD_FIELDS},
                    "asset_type": "episode_cards",
                    "placed": total - sum(gap["missing"] for gap in gaps),
                    "total": total,
                    "missing_cards": gaps,
                }
            )
        return coverage

    def filter_by_config(self) -> None:
        self.unmatched_media = [
            a for a in self.unmatched_media if self.should_include(a)
        ]
        self.unmatched_collections = [
            a for a in self.unmatched_collections if self.should_include(a)
        ]
        self.all_media = [a for a in self.all_media if self.should_include(a)]
        self.all_collections = [
            a for a in self.all_collections if self.should_include(a)
        ]

    def group_assets(self) -> tuple:
        group_map = {
            "movie": "movies",
            "show": "series",
            "series": "series",
            "artist": "artists",
            "album": "albums",
        }
        all_media_grouped = {key: [] for key in ("movies", "series", *MUSIC_KEYS)}
        unmatched = {key: [] for key in (*all_media_grouped, "collections")}
        all_collections_grouped = []

        # (title, year) -> grouped series entry, so we group in O(1) instead of
        # rescanning the accumulating list per row (was O(n²)). These index the
        # SAME dict objects stored in the lists, so mutating via the index
        # mutates the list entry. At most one entry exists per (title, year)
        # because new entries are only appended on a miss — identical to the
        # previous next()-based lookups.
        unmatched_series_index: Dict[tuple, Dict[str, Any]] = {}
        all_series_index: Dict[tuple, Dict[str, Any]] = {}

        for row in self.unmatched_media:
            key = group_map.get(row.get("asset_type"))
            if not key:
                continue
            entry = dict(row)
            if key == "series":
                # instance_name keeps media_cache rows per-instance — without it
                # Ignore fans across a 1080p/4K *arr split.
                skey = (entry["title"], entry.get("year"), entry.get("instance_name"))
                found = unmatched_series_index.get(skey)
                season = entry.get("season_number")
                if found is None:
                    found = {
                        "title": entry["title"],
                        "year": entry.get("year"),
                        "missing_seasons": [],
                        "missing_main_poster": False,
                        "tmdb_id": entry.get("tmdb_id"),
                        "tvdb_id": entry.get("tvdb_id"),
                        "imdb_id": entry.get("imdb_id"),
                        "instance_name": entry.get("instance_name"),
                        "asset_type": entry.get("asset_type"),
                        # One display row aggregates N media_cache rows; ignore
                        # and match address each target individually.
                        "targets": [],
                    }
                    unmatched["series"].append(found)
                    unmatched_series_index[skey] = found
                if season is not None:
                    found["missing_seasons"].append(season)
                else:
                    found["missing_main_poster"] = True
                found["targets"].append(
                    {
                        "id": entry.get("id"),
                        "season_number": season,
                        "match_reason": entry.get("match_reason"),
                    }
                )
            elif key in MUSIC_KEYS:
                unmatched[key].append({f: row.get(f) for f in MUSIC_FIELDS})
            else:
                unmatched[key].append(entry)

        for row in self.unmatched_collections:
            unmatched["collections"].append(dict(row))

        for row in self.all_media:
            key = group_map.get(row.get("asset_type"))
            if not key:
                continue
            entry = dict(row)
            if key == "series":
                # Must match the unmatched key above — calculate_stats divides
                # one grouped count by the other.
                skey = (entry["title"], entry.get("year"), entry.get("instance_name"))
                found = all_series_index.get(skey)
                if found:
                    if entry.get("season_number") is not None:
                        found.setdefault("seasons", []).append(entry["season_number"])
                else:
                    seasons = []
                    if entry.get("season_number") is not None:
                        seasons = [entry["season_number"]]
                    new_entry = {
                        "title": entry["title"],
                        "year": entry.get("year"),
                        "seasons": seasons,
                    }
                    all_media_grouped["series"].append(new_entry)
                    all_series_index[skey] = new_entry
            else:
                all_media_grouped[key].append(entry)

        for row in self.all_collections:
            all_collections_grouped.append(dict(row))

        return unmatched, all_media_grouped, all_collections_grouped

    def calculate_stats(
        self,
        unmatched: Dict[str, List],
        all_media_grouped: Dict[str, List],
        all_collections_grouped: List[Dict],
    ) -> Dict[str, Any]:
        """Calculate completion statistics"""
        series, all_series = unmatched["series"], all_media_grouped["series"]
        summary = {
            "movies": _coverage(
                len(all_media_grouped["movies"]), len(unmatched["movies"])
            ),
            "series": _coverage(
                len(all_series), sum(bool(i.get("missing_main_poster")) for i in series)
            ),
            "seasons": _coverage(
                sum(len(i.get("seasons", [])) for i in all_series),
                sum(len(i.get("missing_seasons", [])) for i in series),
            ),
            "collections": _coverage(
                len(all_collections_grouped), len(unmatched["collections"])
            ),
        }
        for key in MUSIC_KEYS:
            summary[key] = _coverage(
                len(all_media_grouped.get(key, [])), len(unmatched.get(key, []))
            )
        cards = all_media_grouped.get("episode_cards", [])
        summary["episode_cards"] = _coverage(
            sum(card["total"] for card in cards),
            sum(card["total"] - card["placed"] for card in cards),
        )
        summary = {key: row for key, row in summary.items() if not self._hides(key)}
        summary["grand_total"] = _coverage(
            sum(row["total"] for row in summary.values()),
            sum(row["unmatched"] for row in summary.values()),
        )
        return summary

    def get_stats_adhoc(self) -> Dict[str, Any]:
        with ChubDB(logger=self.logger) as db:
            return self.get_stats(db)

    def get_stats(self, db: ChubDB) -> Dict[str, Any]:
        self.fetch_data(db)

        self.compute_instance_filters()
        # Poster Renamerr places no cover matched for another Lidarr's music
        self.music_instances = poster_matched_lidarr(self.full_config)
        if not self.allowed_instances:
            all_instance_names = {
                asset.get("instance_name")
                for asset in self.unmatched_collections
                + self.all_collections
                + self.unmatched_media
                + self.all_media
            }
            self.allowed_instances = all_instance_names
            self.logger.debug(
                f"Allowed_instances defaulted to: {self.allowed_instances}"
            )

        # Backfill any missing tmdb_id values before grouping so unmatched
        # entries surface a real TMDB link. Sync-time backfill (in
        # Connector.update_arr_database) covers most rows; this catches the
        # case where stats are viewed without a recent sync.
        try:
            from backend.util.tmdb import backfill_missing_tmdb_ids

            backfill_missing_tmdb_ids(
                db,
                self.full_config.tmdb,
                self.logger,
                instance_names=self.allowed_instances or None,
            )
            # Re-fetch so in-memory rows reflect newly resolved IDs.
            self.fetch_data(db)
        except Exception as exc:
            self.logger.warning(f"TMDB backfill skipped in stats: {exc}")

        self._judge_online_music(db)
        self.filter_by_instance()
        present = self._library_types()
        self.filter_by_config()
        cards = self.card_coverage(db)
        present |= {"episode_cards"} if cards else set()
        self.filter_by_type()
        unmatched, all_media_grouped, all_collections_grouped = self.group_assets()
        all_media_grouped["episode_cards"] = cards
        unmatched["episode_cards"] = [
            card
            for card in cards
            if card["missing_cards"] and not self._hides("episode_cards")
        ]
        summary = self.calculate_stats(
            unmatched, all_media_grouped, all_collections_grouped
        )
        needs_review, ignored, locked = self.get_review_and_ignored(db)
        summary["needs_review"] = len(needs_review)
        summary["ignored"] = len(ignored)
        summary["locked"] = len(locked)
        return {
            "unmatched": unmatched,
            "all_media": all_media_grouped,
            "all_collections": all_collections_grouped,
            "needs_review": needs_review,
            "ignored": ignored,
            "locked": locked,
            "summary": summary,
            "types": [key for key in TYPE_KEYS if key in present],
            "hidden_types": list(self.config.hidden_types),
        }

    # Additional (non-poster) artwork types surfaced on the Unmatched →
    # "Additional artwork" view. Banner is intentionally absent (no Plex/Kometa
    # apply path — see asset_renamerr.ALL_ASSET_TYPES). Artists count
    # for background only, albums for none.
    ARTWORK_TYPES = ["logo", "background", "squareart"]

    def _active_artwork_types(self) -> List[str]:
        """Artwork types the Unmatched view should surface: the module's
        configured ``asset_types`` intersected with the supported set (banner is
        never included). Mirrors asset_renamerr._active_asset_types so the view
        and the matcher agree on which types exist — a deselected type (e.g.
        squareart) gets no rows written and is dropped here too."""
        # asset_types lives on the asset_renamerr config (the matcher that
        # writes the rows), NOT on this module's UnmatchedAssetsConfig — reading
        # self.config here always missed and silently fell back to all types.
        asset_renamerr_cfg = getattr(self.full_config, "asset_renamerr", None)
        configured = (
            getattr(asset_renamerr_cfg, "asset_types", None) or self.ARTWORK_TYPES
        )
        return [t for t in self.ARTWORK_TYPES if t in configured]

    def get_artwork_stats_adhoc(self) -> Dict[str, Any]:
        try:
            with ChubDB(logger=self.logger) as db:
                return self.get_artwork_stats(db)
        except Exception as exc:
            self.logger.error(f"\n\nAn error occurred: {exc}\n", exc_info=True)
            return {}

    def get_artwork_stats(self, db: ChubDB) -> Dict[str, Any]:
        """Per-image-type coverage for the additional artwork (logo / background
        / squareart), derived from media_asset_matches.

        Reuses the same instance + config filtering as the poster view to get
        the eligible media universe, then for each (media, image_type) classifies
        it from its media_asset_matches row:
          - applied      → match_status == "applied" and not ignored
          - needs_review → row exists, status != applied, not ignored
          - ignored      → ignored flag set (user dismissed)
          - missing      → no row (or status failed) and not ignored
        Returns per-type {total, applied, missing, needs_review, ignored,
        percent_complete} plus flat per-type lists for the table, mirroring the
        shape the poster view returns so the frontend can reuse its rendering.
        """
        self.fetch_data(db)
        self.compute_instance_filters()
        self.music_instances = art_matched_lidarr(self.full_config)
        if not self.allowed_instances:
            self.allowed_instances = {
                a.get("instance_name") for a in self.all_media + self.all_collections
            }
        self.filter_by_instance()
        self.filter_by_config()

        # Eligible media universe: only released/has-content items that pass the
        # ignore gates (same predicate the poster unmatched list uses). Banner is
        # excluded entirely.
        eligible = [a for a in self.all_media if self.should_include(a)]

        # Only surface the configured artwork types — a deselected type has no
        # rows written by asset_renamerr, so it must not appear here either.
        active_types = self._active_artwork_types()

        # Presence index: (target_id, image_type) -> match row (media only).
        index: Dict[tuple, Dict[str, Any]] = {}
        for image_type in active_types:
            for row in db.media_asset_matches.get_by_type(image_type):
                if row.get("target_kind") == "media":
                    index[(row.get("target_id"), image_type)] = row

        # Coverage is derived PURELY from media_asset_matches rows (provenance):
        # an item with no row for a type is "not yet evaluated" and is NOT counted
        # (not as missing, not in the total). This is what lets a reset — which
        # empties the table — return every count to 0 until the next run writes
        # rows back (applied / failed / missing). "missing" rows are the genuine
        # no-source-artwork gaps asset_renamerr records.
        per_type: Dict[str, Dict[str, Any]] = {}
        for image_type in active_types:
            applied = missing = needs_review = ignored = locked = 0
            missing_items: List[Dict[str, Any]] = []
            review_items: List[Dict[str, Any]] = []
            ignored_items: List[Dict[str, Any]] = []
            locked_items: List[Dict[str, Any]] = []
            for media in eligible:
                # Seasons have no clear logos (providers are show-level only);
                # asset_renamerr neither evaluates nor records season+logo, so
                # never count one here either (guards against stale rows).
                if (
                    image_type == "logo"
                    and media.get("asset_type") == "show"
                    and media.get("season_number") is not None
                ):
                    continue
                row = index.get((media.get("id"), image_type))
                if not row:
                    continue  # not evaluated → not counted
                item = self._serialize_artwork_item(media, image_type, row)
                # Locked is orthogonal to the status buckets — a manual pick is
                # usually applied AND locked. Surface it separately so the user
                # can unlock / re-pick it (it shows in no other tab once applied).
                if row.get("user_confirmed"):
                    locked += 1
                    locked_items.append(item)
                if row.get("ignored"):
                    ignored += 1
                    ignored_items.append(item)
                elif row.get("match_status") == "applied":
                    applied += 1
                elif row.get("match_status") == "missing":
                    missing += 1
                    missing_items.append(item)
                elif not row.get("match_status"):
                    # Row exists but carries no status (e.g. a restored/un-ignored
                    # row) → treat as a genuine gap, not a failed attempt.
                    missing += 1
                    missing_items.append(item)
                else:
                    # Any other recorded status (e.g. "failed") is an attempted
                    # match that didn't land → actionable in Needs Review.
                    needs_review += 1
                    review_items.append(item)
            total = applied + missing + needs_review + ignored
            per_type[image_type] = {
                "total": total,
                "applied": applied,
                "missing": missing,
                "needs_review": needs_review,
                "ignored": ignored,
                "locked": locked,
                "percent_complete": (applied / total * 100) if total else 0,
                "missing_items": missing_items,
                "needs_review_items": review_items,
                "ignored_items": ignored_items,
                "locked_items": locked_items,
            }

        grand_missing = sum(t["missing"] for t in per_type.values())
        grand_review = sum(t["needs_review"] for t in per_type.values())
        grand_ignored = sum(t["ignored"] for t in per_type.values())
        grand_locked = sum(t["locked"] for t in per_type.values())

        # Per-MEDIA rows: one entry per item, with the artwork types it's missing
        # / failed / ignored as arrays. This is what the per-media table renders
        # (one line per movie/show, chips showing which artwork it lacks) —
        # aligned with the poster Unmatched list. An item appears in:
        #   unmatched      → missing[] non-empty
        #   needs_review   → failed[] non-empty
        #   ignored        → ignored_types[] non-empty
        media_rows: Dict[Any, Dict[str, Any]] = {}
        for media in eligible:
            mid = media.get("id")
            entry = {
                "id": mid,
                "title": media.get("title"),
                "parent_title": media.get("parent_title"),
                "year": media.get("year"),
                "type": media.get("asset_type"),
                "asset_type": media.get("asset_type"),
                "season_number": media.get("season_number"),
                "instance_name": media.get("instance_name"),
                "tmdb_id": media.get("tmdb_id"),
                "tvdb_id": media.get("tvdb_id"),
                "imdb_id": media.get("imdb_id"),
                "missing": [],
                "failed": [],
                "ignored_types": [],
                "locked": [],
                "reasons": {},
            }
            for image_type in active_types:
                # Same season+logo guard as the per-type counts above.
                if (
                    image_type == "logo"
                    and media.get("asset_type") == "show"
                    and media.get("season_number") is not None
                ):
                    continue
                row = index.get((mid, image_type))
                if not row:
                    continue  # not evaluated → contributes nothing
                # Locked is orthogonal — record it alongside whatever status the
                # row carries so the Locked tab can offer unlock / re-pick.
                if row.get("user_confirmed"):
                    entry["locked"].append(image_type)
                if row.get("ignored"):
                    entry["ignored_types"].append(image_type)
                elif row.get("match_status") == "applied":
                    pass  # covered — nothing to show
                elif row.get("match_status") == "missing":
                    entry["missing"].append(image_type)
                elif not row.get("match_status"):
                    # Status-less (e.g. restored/un-ignored) row → genuine gap.
                    entry["missing"].append(image_type)
                else:
                    entry["failed"].append(image_type)
                    if row.get("detail"):
                        entry["reasons"][image_type] = row.get("detail")
            media_rows[mid] = entry

        rows = list(media_rows.values())
        unmatched_media = [r for r in rows if r["missing"]]
        review_media = [r for r in rows if r["failed"]]
        ignored_media = [r for r in rows if r["ignored_types"]]
        locked_media = [r for r in rows if r["locked"]]

        return {
            "types": per_type,
            "media": {
                "unmatched": unmatched_media,
                "needs_review": review_media,
                "ignored": ignored_media,
                "locked": locked_media,
            },
            "summary": {
                "missing": len(unmatched_media),
                "needs_review": len(review_media),
                "ignored": len(ignored_media),
                "locked": len(locked_media),
                # keep the per-type grand totals too (cards still show them)
                "missing_types": grand_missing,
                "needs_review_types": grand_review,
                "ignored_types": grand_ignored,
                "locked_types": grand_locked,
            },
        }

    @staticmethod
    def _serialize_artwork_item(
        media: Dict[str, Any], image_type: str, row: Optional[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Flatten a (media, image_type) pair to the fields the artwork table
        renders. ``row`` is the media_asset_matches row if one exists."""
        return {
            "id": media.get("id"),
            "title": media.get("title"),
            "parent_title": media.get("parent_title"),
            "year": media.get("year"),
            "type": media.get("asset_type"),
            "asset_type": media.get("asset_type"),
            "season_number": media.get("season_number"),
            "instance_name": media.get("instance_name"),
            "tmdb_id": media.get("tmdb_id"),
            "tvdb_id": media.get("tvdb_id"),
            "imdb_id": media.get("imdb_id"),
            "image_type": image_type,
            "match_status": (row or {}).get("match_status"),
            "source": (row or {}).get("source"),
            "reason": (row or {}).get("detail"),
            "ignored": bool((row or {}).get("ignored")),
        }

    @staticmethod
    def _serialize_match_row(
        row: Dict[str, Any], is_collection: bool
    ) -> Dict[str, Any]:
        """Flatten a media/collection row to the fields the Needs-Review /
        Ignored tabs render (status, confidence, reason, conflicts)."""
        import json as _json

        conflicts = []
        raw = row.get("conflict_ids")
        if raw:
            try:
                parsed = _json.loads(raw)
                if isinstance(parsed, list):
                    conflicts = parsed
            except (ValueError, TypeError):
                conflicts = []
        confidence, reason = row.get("match_confidence"), row.get("match_reason")
        if row.get("picked_url"):  # they are of the file it had before
            confidence, reason = None, f"Picked from {SOURCE_NAMES[row['picked_source']]}"
        return {
            "id": row.get("id"),
            "title": row.get("title"),
            "year": row.get("year"),
            "type": "collection" if is_collection else row.get("asset_type"),
            "asset_type": "collection" if is_collection else row.get("asset_type"),
            "season_number": row.get("season_number"),
            "instance_name": row.get("instance_name"),
            "tmdb_id": row.get("tmdb_id"),
            "tvdb_id": row.get("tvdb_id"),
            "imdb_id": row.get("imdb_id"),
            "musicbrainz_id": row.get("musicbrainz_id"),
            "parent_title": row.get("parent_title"),
            "match_status": row.get("match_status"),
            "match_confidence": confidence,
            "match_reason": reason,
            "conflicts": conflicts,
        }

    @staticmethod
    def _group_match_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Collapse a series' per-season rows into one entry, mirroring
        group_assets so the Ignored tab reads like Unmatched. Movies and
        collections pass through — they are already one row per item."""
        out: List[Dict[str, Any]] = []
        index: Dict[tuple, Dict[str, Any]] = {}
        for row in rows:
            if row.get("type") not in ("show", "series"):
                out.append(row)
                continue
            # instance_name is part of the key for the same reason group_assets
            # needs it — a 1080p/4K split is two independent items.
            key = (row.get("title"), row.get("year"), row.get("instance_name"))
            season = row.get("season_number")
            entry = index.get(key)
            if entry is None:
                entry = {
                    **row,
                    "season_number": None,
                    "missing_seasons": [],
                    "missing_main_poster": False,
                    "targets": [],
                }
                out.append(entry)
                index[key] = entry
            if season is not None:
                entry["missing_seasons"].append(season)
            else:
                entry["missing_main_poster"] = True
            entry["targets"].append({"id": row.get("id"), "season_number": season})
        return out

    def get_review_and_ignored(self, db: ChubDB) -> tuple:
        """The rows of the Needs Review, Ignored and Locked tabs; none of a type the user hides."""

        def media_listed(row: Dict[str, Any]) -> bool:
            return self.allowed_media(row) and not self._hides(_type_key(row))

        def collection_listed(row: Dict[str, Any]) -> bool:
            return self.allowed_collection(row) and not self._hides("collections")

        review_rows = [
            self._serialize_match_row(r, False)
            for r in db.media.get_needs_review()
            if media_listed(r) and self.should_include(r)
        ] + [
            self._serialize_match_row(r, True)
            for r in db.collection.get_needs_review()
            if collection_listed(r) and self.should_include(r)
        ]
        ignored_rows = self._group_match_rows(
            [
                self._serialize_match_row(r, False)
                for r in db.media.get_ignored()
                if media_listed(r)
            ]
            + [
                self._serialize_match_row(r, True)
                for r in db.collection.get_ignored()
                if collection_listed(r)
            ]
        )
        locked_rows = [
            self._serialize_match_row(r, False)
            for r in db.media.get_user_confirmed()
            if media_listed(r)
        ] + [
            self._serialize_match_row(r, True)
            for r in db.collection.get_user_confirmed()
            if collection_listed(r)
        ]
        return review_rows, ignored_rows, locked_rows

    def print_stats(self, db: ChubDB) -> None:
        try:
            from backend.util.helper import create_table

            stats = self.get_stats(db)
            unmatched = stats["unmatched"]
            summary = stats["summary"]
            asset_types = ["movies", "series", *MUSIC_KEYS, "collections", "episode_cards"]

            for asset_type in asset_types:
                data_set = unmatched.get(asset_type, [])
                if not data_set:
                    continue
                self.logger.info(
                    create_table([[f"Unmatched {asset_type.replace('_', ' ').title()}"]])
                )
                for item in data_set:
                    self.logger.info(_log_line(asset_type, item))

            self.logger.info(create_table([["Statistics"]]))
            self.logger.info(create_table(_summary_table(summary)))
        except Exception as exc:
            self.logger.error(f"\n\nAn error occurred: {exc}\n", exc_info=True)

    def build_output(self, db: ChubDB) -> Dict[str, Any]:
        stats = self.get_stats(db)
        unmatched_dict = stats["unmatched"]
        summary = stats["summary"]

        renamerr = db.run_state.get_run_state("poster_renamerr") or {}
        return {
            "unmatched_dict": unmatched_dict,
            "summary": _summary_table(summary),
            "last_match": renamerr.get("last_run"),
        }

    def send_notification(self, db: ChubDB) -> None:
        manager = NotificationManager(
            self.full_config, self.logger, module_name="unmatched_assets"
        )
        output = self.build_output(db)
        manager.send_notification(output)

    def run(self) -> None:
        try:
            if self.is_cancelled():
                self.logger.info("Cancellation requested, stopping unmatched_assets.")
                return

            with ChubDB(logger=self.logger) as db:
                self.print_stats(db)
                if self.is_cancelled():
                    self.logger.info("Cancelled before notifications.")
                    return
                self.send_notification(db)

        except KeyboardInterrupt:
            self.logger.info("Keyboard Interrupt detected. Exiting...")
            return
        except Exception:
            self.logger.error("\n\nAn error occurred:\n", exc_info=True)
        finally:
            self.logger.log_outro()
