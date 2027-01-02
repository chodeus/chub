# modules/tagarr.py

import os
from functools import cached_property
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from backend.util.arr import BaseARRClient, create_arr_client
from backend.util.arr_instances import wrong_client
from backend.util.base_module import ChubModule
from backend.util.constants import counted, plural
from backend.util.database import ChubDB
from backend.util.dovi import (
    FEL,
    MEL,
    NOT_DOLBY_VISION,
    DolbyVision,
    DoviError,
    DoviToolMissing,
    read_dolby_vision,
)
from backend.util.file_values import (
    DOLBY_VISION_VALUES,
    dolby_vision_values,
    file_values,
    group_value,
    possible_values,
    shared_values,
    tag_label,
)
from backend.util.helper import create_table, print_settings
from backend.util.import_runs import AFTER_TAGARR
from backend.util.movie_list import ListUnreadable, read_tmdb_ids
from backend.util.notification import NotificationManager
from backend.util.path_map import translate_path
from backend.util.public_error import PublicError, log_failure

# Per tag change: done, planned in a dry run, or unconfirmed, as an edit that timed out may have worked
_ADDED = ("tagged {}", "would be tagged {}", "may not be tagged {}: {} didn't confirm it")
_REMOVED = ("no longer tagged {}", "would no longer be tagged {}", "may still be tagged {}: {} didn't confirm it")
_MOVED = (
    "moved to quality profile {}",
    "would be moved to quality profile {}",
    "may not be in quality profile {}: {} didn't confirm it",
)


class TagarrIncomplete(PublicError):
    """An instance was not fully tagged, so the job must not report success."""

    public = "an instance could not be fully tagged"
    retryable = False  # a retry would send the notification again
    already_logged = True  # the instance's own failure is logged as an ERROR


class _Rule(NamedTuple):
    """One tag, the items that should carry it, and the items it may be taken off."""

    tag: str
    wanted: Set[int]
    removable: Set[int]


class _Moves(NamedTuple):
    """Movies by the profile id they go to, the (own, current) profile ids to record, and the rows to forget."""

    moves: Dict[int, List[Dict[str, Any]]]
    old_profiles: Dict[int, Tuple[int, int]]
    settled: List[int]


class _Target(NamedTuple):
    """One instance's client, and the names its rows are stored under."""

    app: BaseARRClient
    db: ChubDB
    kind: str
    name: str


def _profile_named(profiles: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    """The profile of that name, in any capitals."""
    return next((p for p in profiles if p["name"].lower() == name.lower()), None)


def _label(kind: str, name: str) -> str:
    """How a run names an instance: two kinds can share a name."""
    return f"{name} ({kind.capitalize()})"


def _title(item: Dict[str, Any]) -> str:
    if "artistName" in item:
        return item["artistName"]
    return f"{item.get('title') or 'Untitled'} ({item.get('year') or 'no year'})"


class Tagarr(ChubModule):
    """Tags movies, series and artists with what their files hold."""

    def _known_films(
        self, db: ChubDB, name: str, movies: List[Dict[str, Any]]
    ) -> Tuple[Dict[int, DolbyVision], List[Dict[str, Any]]]:
        """Each movie's Dolby Vision by movie id, as far as it is known, and the movies still to read."""
        stored = db.tagarr_files.for_instance("radarr", name)
        films: Dict[int, DolbyVision] = {}
        to_read = []
        for movie in movies:
            file = movie.get("movieFile") or {}
            media_info = file.get("mediaInfo")
            row = stored.get(movie["id"])
            if not movie.get("hasFile"):
                films[movie["id"]] = NOT_DOLBY_VISION
            elif not media_info:
                self.logger.info(f"{_title(movie)}: Radarr has not analysed the file yet.")
            elif "DV" not in (media_info.get("videoDynamicRangeType") or ""):
                films[movie["id"]] = NOT_DOLBY_VISION
            elif (
                row
                and row["cm_versions"] is not None
                and (row["file_id"], row["file_size"]) == (file["id"], file["size"])
            ):
                films[movie["id"]] = DolbyVision(*(row[field] for field in DolbyVision._fields))
            else:
                to_read.append(movie)
        return films, to_read

    def _read_films(self, db: ChubDB, name: str, movies: List[Dict[str, Any]]) -> bool:
        """Read and store each movie's Dolby Vision; False when CHUB can't see any file of a new instance."""
        self.logger.info(f"{name}: {plural(len(movies), 'Dolby Vision movie')} to read")
        mappings = self.config.path_mapping or []
        paths = [translate_path(movie["movieFile"]["path"], mappings) for movie in movies]
        if not db.tagarr_files.for_instance("radarr", name) and not any(map(os.path.isfile, paths)):
            self.logger.error(
                f"{name}: CHUB can't see any of its Dolby Vision movies, for example {paths[0]}. "
                "If CHUB sees them under another path than Radarr does, set a path mapping."
            )
            return False
        for done, (movie, path) in enumerate(zip(movies, paths)):
            if self.is_cancelled():
                break
            self._report_progress(100 * done // len(movies))
            try:
                film = read_dolby_vision(path)
            except DoviToolMissing:
                raise
            except DoviError as e:
                self.logger.warning(f"{_title(movie)} was not read: {e}")
                continue
            file = movie["movieFile"]
            db.tagarr_files.record("radarr", name, movie["id"], file["id"], file["size"], film)
            self.logger.info(
                f"[{done + 1}/{len(movies)}] {_title(movie)}: "
                f"profile {film.profiles}, layer {film.layer}{' (brighter)' if film.brighter else ''}, "
                f"CM version {film.cm_versions or 'unknown'}"
            )
        return True

    def _picked_tags(self, kind: str) -> Dict[str, Set[str]]:
        """Each video, audio and release group tag to keep, with the file values that earn it."""
        config = self.config
        picked: Dict[str, Set[str]] = {}
        # Lidarr has no video, and its release groups are words like WEB
        video = [] if kind == "lidarr" else config.video_tags
        if kind != "radarr":  # only a movie's file is opened
            video = [value for value in video if value not in DOLBY_VISION_VALUES]
        for value in [*video, *config.audio_tags]:
            picked.setdefault(tag_label(config.tag_prefix + value), set()).add(value)
        for group in [] if kind == "lidarr" else config.release_groups:
            if not tag_label(group):
                self.logger.warning(f"{group} can't be a tag: a tag holds only a-z, 0-9 and dashes.")
                continue
            picked.setdefault(tag_label(config.tag_prefix + group), set()).add(group_value(group))
        return picked

    def _item_values(
        self, target: _Target, items: List[Dict[str, Any]], films: Optional[Dict[int, DolbyVision]]
    ) -> Tuple[Dict[int, Set[str]], Dict[int, Set[str]], bool]:
        """What each item's files share by item id, what they may still share, and whether all were read."""
        if target.kind == "radarr":
            files = {m["id"]: [m.get("movieFile") or {}] if m.get("hasFile") else [] for m in items}
        else:
            files = target.app.get_files_by_item([item["id"] for item in items])
        values: Dict[int, Set[str]] = {}
        possible: Dict[int, Set[str]] = {}
        seen: Set[str] = set()
        for item_id, records in files.items():
            if records is None:
                continue
            found = [file_values(record) for record in records]
            values[item_id] = shared_values(found)
            seen.update(*found)
            possible[item_id] = shared_values([possible_values(record) for record in records])
        if target.kind != "lidarr":
            for group in self.config.release_groups:
                if group_value(group) not in seen:
                    self.logger.info(
                        f"{target.name}: no file CHUB could read is from release group {group}"
                    )
        failed = len(files) - len(values)
        if failed:
            self.logger.error(
                f"{target.name}: the files of {counted(failed, target.kind)} could not be read"
            )
        if films is not None:
            self._add_dolby_vision(films, values, possible)
        return values, possible, not failed

    @staticmethod
    def _add_dolby_vision(
        films: Dict[int, DolbyVision], values: Dict[int, Set[str]], possible: Dict[int, Set[str]]
    ) -> None:
        """Add what each movie's Dolby Vision holds; one that was not read may still hold anything."""
        for movie_id in values:
            if movie_id not in films:
                possible[movie_id].update(DOLBY_VISION_VALUES)
            else:
                values[movie_id].update(dolby_vision_values(films[movie_id]))

    def _rules(
        self, target: _Target, items: List[Dict[str, Any]], films: Optional[Dict[int, DolbyVision]]
    ) -> Tuple[List[_Rule], int, bool]:
        """The tags to keep, how many items could not be judged, and whether every read went well."""
        ids = {item["id"] for item in items}
        rules: List[_Rule] = []
        judged = ids
        complete = True
        if films is not None:
            judged = judged & films.keys()
            for tag in (FEL, MEL) if self.config.dolby_vision else ():
                rules.append(_Rule(tag, {i for i in films if films[i].layer == tag}, set(films)))
        picked = self._picked_tags(target.kind)
        values: Dict[int, Set[str]] = {}
        possible: Dict[int, Set[str]] = {}
        if picked:
            values, possible, complete = self._item_values(target, items, films)
        waiting: Set[int] = set()
        added = target.db.tagarr_tags.for_instance(target.kind, target.name)
        # fel and mel follow the layer alone, whatever a release group is called
        for tag in sorted((picked.keys() | added.keys()) - {FEL, MEL}):
            earned_by = picked.get(tag, set())
            wanted = {i for i in values if values[i] & earned_by}
            open_items = {i for i in possible if possible[i] & earned_by} - wanted
            waiting |= open_items
            # A tag no longer picked comes off every item CHUB put it on
            known = values.keys() - open_items if tag in picked else ids
            judged = judged & known
            rules.append(_Rule(tag, wanted, added.get(tag, set()) & known))
        if waiting and films is None:  # with films, the log already says what was not read
            titles = ", ".join(_title(item) for item in items if item["id"] in waiting)
            self.logger.info(
                f"{target.name}: {target.app.instance_type} has no media info yet for a file of {titles}"
            )
        return rules, len(ids - judged), complete

    def _edit(
        self,
        edit: Callable[..., Any],
        target: _Target,
        items: List[Dict[str, Any]],
        label: str,
        phrases: Tuple[str, ...],
    ) -> Tuple[Dict[str, Any], bool]:
        """Change one tag or profile for ``items``: what to report, and whether it went well."""
        done, planned, failed = phrases
        outcome = planned
        if not self.config.dry_run:
            try:
                outcome = done if edit([item["id"] for item in items], label) is not None else failed
            except Exception as e:  # the other changes must still run
                log_failure(self.logger, f"{target.name}: the change to {label} failed: {e}", e)
                outcome = failed
        tally = f"{counted(len(items), target.kind)} {outcome.format(label, target.app.instance_type)}"
        titles = [_title(item) for item in items]
        self.logger.info(f"{tally}: {', '.join(titles)}")
        return {"tally": tally, "titles": titles}, outcome is not failed

    def _apply(
        self, target: _Target, rule: _Rule, items: List[Dict[str, Any]], tag_id: Optional[int]
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Bring one tag in line with its rule: what changed, and whether it went well."""
        tagged = {item["id"] for item in items if tag_id in (item.get("tags") or [])}
        add = [item for item in items if item["id"] in rule.wanted - tagged]
        remove = [item for item in items if item["id"] in (tagged & rule.removable) - rule.wanted]
        stored = target.db.tagarr_tags
        where = (target.kind, target.name, rule.tag)
        changes = []
        complete = True
        # Taken off by the user: if it comes back, it is theirs
        gone = rule.removable - rule.wanted - tagged
        if add:
            if not self.config.dry_run:
                # Before the edit: a tag CHUB added but didn't record would never come off
                stored.own(*where, [item["id"] for item in add])
            change, complete = self._edit(target.app.add_tags_by_name, target, add, rule.tag, _ADDED)
            changes.append(change)
        if remove:
            change, removed = self._edit(
                target.app.remove_tags_by_name, target, remove, rule.tag, _REMOVED
            )
            changes.append(change)
            if removed:
                gone |= {item["id"] for item in remove}
            complete = complete and removed
        if gone and not self.config.dry_run:
            stored.disown(*where, gone)
        return changes, complete

    def _fel_profile_id(
        self, target: _Target, profiles: List[Dict[str, Any]], needed: bool
    ) -> Optional[int]:
        """The instance's profile for movies with a full layer; None when it has none of that name."""
        chosen = self.config.fel_profile.strip()
        profile = _profile_named(profiles, chosen)
        if needed and not profile:
            why = f"{target.name} has no quality profile named {chosen}"
            if not chosen:
                why = f"No quality profile is picked for {target.name}"
            self.logger.error(
                f"{why}, so its movies with a full Dolby Vision layer are not protected."
            )
        elif needed and profile["upgradeAllowed"]:
            self.logger.warning(
                f"{target.name}: quality profile {chosen} allows upgrades, so Radarr can still "
                "replace a full Dolby Vision layer. Turn off Upgrades Allowed in it."
            )
        return profile["id"] if profile else None

    def _profile_moves(
        self,
        movies: List[Dict[str, Any]],
        layers: Dict[int, str],
        moved: Dict[int, Dict[str, Any]],
        fel_profile_id: Optional[int],
        names: Dict[int, str],
    ) -> _Moves:
        """Which movies go to which profile, given the rows of those CHUB ``moved`` before."""
        protect = self.config.protect_fel
        plan = _Moves({}, {}, [])
        for movie in movies:
            movie_id, current = movie["id"], movie["qualityProfileId"]
            row = moved.get(movie_id)
            # An unconfirmed move leaves it in the profile it came from, which can be CHUB's too
            by_chub = (
                row
                and current != row["old_profile_id"]
                and current in (row["moved_from_id"], row["fel_profile_id"])
            )
            if protect and layers.get(movie_id) == FEL:
                if fel_profile_id not in (None, current):
                    own = row["old_profile_id"] if by_chub else current
                    plan.old_profiles[movie_id] = (own, current)
                    plan.moves.setdefault(fel_profile_id, []).append(movie)
            elif not row or (protect and movie_id not in layers):
                continue
            elif by_chub and row["old_profile_id"] in names:
                plan.moves.setdefault(row["old_profile_id"], []).append(movie)
            else:
                if by_chub:
                    self.logger.warning(
                        f"{_title(movie)} stays in quality profile {names[current]}: "
                        "the one it had before no longer exists."
                    )
                plan.settled.append(movie_id)
        return plan

    def _protect(
        self, target: _Target, movies: List[Dict[str, Any]], layers: Dict[int, str]
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Keep movies with a full layer in the FEL profile, the others out: changes, and success."""
        table = target.db.tagarr_profiles
        where = (target.kind, target.name)
        listed = {movie["id"] for movie in movies}
        moved = {i: row for i, row in table.for_instance(*where).items() if i in listed}
        needed = self.config.protect_fel and FEL in layers.values()
        if not moved and not needed:
            return [], True
        profiles = target.app.get_quality_profiles()
        if profiles is None:
            return [], False
        names = {p["id"]: p["name"] for p in profiles}
        fel_profile_id = self._fel_profile_id(target, profiles, needed)
        plan = self._profile_moves(movies, layers, moved, fel_profile_id, names)
        if not self.config.dry_run:
            # Before the edit: a move CHUB made but didn't record could never be undone
            table.record(*where, plan.old_profiles, fel_profile_id)
            table.forget(*where, plan.settled)
        changes = []
        complete = not needed or fel_profile_id is not None
        for profile_id, group in plan.moves.items():
            change, went_well = self._edit(
                lambda ids, _name, to=profile_id: target.app.set_quality_profile(ids, to),
                target,
                group,
                names[profile_id],
                _MOVED,
            )
            changes.append(change)
            complete = complete and went_well
            if went_well:
                # The upgrade step decides from these; in a dry run, from the planned profile
                for movie in group:
                    movie["qualityProfileId"] = profile_id
            if went_well and not self.config.dry_run:
                table.forget(*where, [m["id"] for m in group if m["id"] not in plan.old_profiles])
        return changes, complete

    @cached_property
    def _listed(self) -> Optional[Set[int]]:
        """The TMDB ids on the list, read once a run; None when it could not be read."""
        try:
            listed = read_tmdb_ids(self.config.upgrade_list_url)
        except ListUnreadable as e:
            self.logger.error(f"The list of movies to upgrade could not be read: {e}. No movie is moved for it.")
            return None
        if not listed:
            self.logger.warning("The list of movies to upgrade holds no TMDB id.")
        return listed

    @cached_property
    def _has_upgrade_profile(self) -> Dict[str, bool]:
        """Per Radarr instance that was asked: whether it has the picked upgrade profile."""
        return {}

    def _fail_where_no_instance_has_the_upgrade_profile(self, results: Dict[str, Dict[str, Any]]) -> None:
        """When none of the instances read has the picked profile, they count as not done."""
        asked = self._has_upgrade_profile
        if not asked or any(asked.values()):
            return
        self.logger.error(
            f"No listed movie is moved: no quality profile named {self.config.upgrade_profile.strip()} "
            f"in {', '.join(asked)}."
        )
        for name in asked:
            results[_label("radarr", name)]["incomplete"] = True

    def _upgrade_profile(self, target: _Target) -> Tuple[Optional[Dict[str, Any]], bool]:
        """The instance's profile that listed movies can go to, or None; and False when it could not be looked for."""
        chosen = self.config.upgrade_profile.strip()
        if not chosen:
            self.logger.error(f"No quality profile is picked for {target.name}, so no listed movie is moved.")
            return None, False
        if self.config.protect_fel and chosen.lower() == self.config.fel_profile.strip().lower():
            self.logger.error(
                f"{target.name}: Keep Full Layers and Upgrade Listed Movies both use quality profile {chosen}, "
                "so no listed movie is moved. Pick another profile for one of them."
            )
            return None, False
        profiles = target.app.get_quality_profiles()
        if profiles is None:
            return None, False
        profile = _profile_named(profiles, chosen)
        self._has_upgrade_profile[target.name] = bool(profile)
        if not profile:
            self.logger.info(
                f"{target.name} has no quality profile named {chosen}: its listed movies stay where they are."
            )
        elif not profile["upgradeAllowed"]:
            self.logger.warning(
                f"{target.name}: quality profile {chosen} does not allow upgrades, so no listed movie is moved "
                "to it. Turn on Upgrades Allowed in it."
            )
            return None, True
        return profile, True

    def _seen_in(self, target: _Target, profile_id: int, movies: List[Dict[str, Any]]) -> Set[int]:
        """The movies that are in the profile now, or that Tagarr last saw in it."""
        table = target.db.tagarr_upgrades
        rows = table.for_instance(target.kind, target.name)
        before = {movie_id for movie_id, row in rows.items() if row["profile_id"] == profile_id}
        there = {movie["id"] for movie in movies if movie["qualityProfileId"] == profile_id}
        if there - before and not self.config.dry_run:
            table.record(target.kind, target.name, profile_id, there - before)
        return there | before

    def _upgrade_listed(
        self, target: _Target, movies: List[Dict[str, Any]], layers: Dict[int, str]
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Move each listed movie that _seen_in() leaves out, whose file is known to hold no fel or mel layer: changes, and success."""
        if not self.config.upgrade_listed:
            return [], True
        profile, looked = self._upgrade_profile(target)
        if not profile:
            return [], looked
        seen = self._seen_in(target, profile["id"], movies)
        listed = self._listed
        if listed is None:
            return [], False
        outside = [
            movie
            for movie in movies
            if movie.get("hasFile")
            and movie.get("tmdbId") in listed
            # A file that was not read may hold the layer already
            and layers.get(movie["id"], FEL) not in (FEL, MEL)
            and movie["qualityProfileId"] != profile["id"]
        ]
        wanted = [movie for movie in outside if movie["id"] not in seen]
        if len(outside) > len(wanted):
            self.logger.info(
                f"{target.name}: {counted(len(outside) - len(wanted), target.kind)} not moved to quality profile "
                f"{profile['name']} again: moved out of it after an earlier run"
            )
        if not wanted:
            return [], True
        change, went_well = self._edit(
            lambda ids, _name: target.app.set_quality_profile(ids, profile["id"]),
            target,
            wanted,
            profile["name"],
            _MOVED,
        )
        if went_well and not self.config.dry_run:
            # Recorded now: the next run can't tell a movie moved out by hand from one CHUB never moved
            target.db.tagarr_upgrades.record(target.kind, target.name, profile["id"], [m["id"] for m in wanted])
        return [change], went_well

    def _needs_films(self) -> bool:
        """Whether a setting needs what only the movie files themselves tell."""
        config = self.config
        picked = set(DOLBY_VISION_VALUES).intersection(config.video_tags)
        return bool(config.dolby_vision or config.protect_fel or config.upgrade_listed or picked)

    def _tag_items(self, target: _Target) -> Tuple[Dict[str, Any], bool]:
        """One instance's tag changes and unread count, and whether all of it went well."""
        result: Dict[str, Any] = {"changes": [], "unread": 0}
        app, name = target.app, target.name
        items = app.get_media()
        if items is None:
            return result, False
        complete = True
        films = None
        if target.kind == "radarr" and self._needs_films():
            films, to_read = self._known_films(target.db, name, items)
            if to_read:
                complete = self._read_films(target.db, name, to_read)
                if self.is_cancelled():
                    return result, True
                # Reading takes a while, and Radarr refuses a whole edit over one deleted movie
                items = app.get_media()
                if items is None:
                    return result, False
                films, _ = self._known_films(target.db, name, items)
        rules, result["unread"], all_read = self._rules(target, items, films)
        tags = app.get_all_tags()
        if tags is None:
            return result, False
        if not rules:
            self.logger.info(f"{name}: no tag is picked for {target.kind.capitalize()} in the settings")
        ids = {t["label"]: t["id"] for t in tags}
        complete = complete and all_read
        for rule in rules:
            if self.is_cancelled():
                break
            changes, went_well = self._apply(target, rule, items, ids.get(rule.tag))
            result["changes"] += changes
            complete = complete and went_well
        if target.kind == "radarr" and not self.is_cancelled():
            layers = {movie_id: film.layer for movie_id, film in (films or {}).items()}
            # In this order: a movie that leaves the FEL profile can go on to the upgrade profile
            for step in (self._protect, self._upgrade_listed):
                changes, went_well = step(target, items, layers)
                result["changes"] += changes
                complete = complete and went_well
        if result["unread"]:
            self.logger.info(
                f"{name}: {counted(result['unread'], target.kind)} could not be fully checked; "
                "the tags in doubt were left as they were"
            )
        return result, complete

    def _tag_instance(
        self, db: ChubDB, kind: str, name: str, info: Any
    ) -> Tuple[Dict[str, Any], bool]:
        """Connect to one instance and tag its items: the outcome, and whether all of it went well."""
        app: Optional[BaseARRClient] = create_arr_client(info.url, info.api, self.logger)
        if not app or not app.is_connected():
            self.warn(f"{name}: connection failed.")
            return {"changes": [], "unread": 0}, False
        mismatch = wrong_client(app, kind, name)
        if mismatch:
            self.logger.error(f"{mismatch}: check its address on the Instances page.")
            return {"changes": [], "unread": 0}, False
        try:
            return self._tag_items(_Target(app, db, kind, name))
        finally:
            app.session.close()

    def _selected(self) -> List[Tuple[str, str, Any]]:
        """The picked instances that can be used, as (kind, name, details)."""
        picked = self.config.instances or []
        found = [
            (kind, name, info)
            for kind in ("radarr", "sonarr", "lidarr")
            for name, info in getattr(self.full_config.instances, kind).items()
            if name in picked and info.enabled
        ]
        for name in set(picked) - {name for _kind, name, _info in found}:
            self.warn(f"{name} is not an enabled instance; skipping.")
        return found

    def _ask_for_labelarr(self, db: ChubDB) -> None:
        """Ask for a Labelarr run; a failure is logged and this run goes on."""
        try:
            db.module_due.mark("labelarr", AFTER_TAGARR)
        except Exception as e:
            self.logger.warning(f"Labelarr was not queued after this run: {e}")

    def run(self) -> None:
        """Tag the items of each selected instance with what their files hold."""
        try:
            if self.config.log_level.lower() == "debug":
                print_settings(self.logger, self.config)
            if self.config.dry_run:
                self.logger.info(create_table([["Dry Run"], ["NO CHANGES WILL BE MADE"]]))
            if not self.config.instances:
                self.warn("No Tagarr instances configured. Skipping run.")
                return

            results: Dict[str, Dict[str, Any]] = {}
            selected = self._selected()
            with ChubDB(logger=self.logger) as db:
                for index, (kind, name, info) in enumerate(selected):
                    if self.is_cancelled():
                        break
                    label = _label(kind, name)
                    self.set_progress_window(
                        100 * index // len(selected), 100 * (index + 1) // len(selected)
                    )
                    try:
                        result, complete = self._tag_instance(db, kind, name, info)
                    except Exception as e:  # one broken instance must not stop the rest
                        log_failure(self.logger, f"{label} was not tagged: {e}", e)
                        result, complete = {"changes": [], "unread": 0}, False
                    results[label] = {**result, "incomplete": not complete}
                changed = any(r["changes"] for r in results.values())
                if changed and not self.config.dry_run and self.full_config.labelarr.run_after_tagarr:
                    self._ask_for_labelarr(db)

            self._fail_where_no_instance_has_the_upgrade_profile(results)
            incomplete = [label for label, result in results.items() if result["incomplete"]]
            self.report("tagarr", results, nothing="No tags were changed.")
            if changed:
                NotificationManager(
                    self.full_config, self.logger, module_name="tagarr"
                ).send_notification(results)
            if incomplete:
                raise TagarrIncomplete(f"Not fully tagged: {', '.join(incomplete)}")
        except KeyboardInterrupt:
            self.logger.info("Keyboard Interrupt detected. Exiting...")
        except TagarrIncomplete:
            raise
        except Exception:
            self.logger.error("\n\nAn error occurred:\n", exc_info=True)
            raise
        finally:
            self.logger.log_outro()
