# modules/tagarr.py

import os
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from backend.util.arr import BaseARRClient, create_arr_client
from backend.util.arr_instances import wrong_client
from backend.util.base_module import ChubModule
from backend.util.constants import counted, plural
from backend.util.database import ChubDB
from backend.util.dovi import FEL, MEL, NONE, DoviError, DoviToolMissing, read_layer
from backend.util.file_values import (
    file_values,
    group_value,
    possible_values,
    shared_values,
    tag_label,
)
from backend.util.helper import create_table, print_settings
from backend.util.notification import NotificationManager
from backend.util.path_map import translate_path
from backend.util.public_error import PublicError, log_failure

# Per tag change: done, planned in a dry run, or unconfirmed, as an edit that timed out may have worked
_ADDED = ("tagged {}", "would be tagged {}", "may not be tagged {}: {} didn't confirm it")
_REMOVED = ("no longer tagged {}", "would no longer be tagged {}", "may still be tagged {}: {} didn't confirm it")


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


class _Target(NamedTuple):
    """One instance's client, and the names its rows are stored under."""

    app: BaseARRClient
    db: ChubDB
    kind: str
    name: str


def _title(item: Dict[str, Any]) -> str:
    if "artistName" in item:
        return item["artistName"]
    return f"{item.get('title') or 'Untitled'} ({item.get('year') or 'no year'})"


class Tagarr(ChubModule):
    """Tags movies, series and artists with what their files hold."""

    def _known_layers(
        self, db: ChubDB, name: str, movies: List[Dict[str, Any]]
    ) -> Tuple[Dict[int, str], List[Dict[str, Any]]]:
        """Each movie's layer by movie id, as far as it is known, and the movies still to read."""
        stored = db.tagarr_files.for_instance("radarr", name)
        layers: Dict[int, str] = {}
        to_read = []
        for movie in movies:
            file = movie.get("movieFile") or {}
            media_info = file.get("mediaInfo")
            row = stored.get(movie["id"])
            if not movie.get("hasFile"):
                layers[movie["id"]] = NONE
            elif not media_info:
                self.logger.info(f"{_title(movie)}: Radarr has not analysed the file yet.")
            elif "DV" not in (media_info.get("videoDynamicRangeType") or ""):
                layers[movie["id"]] = NONE
            elif row and (row["file_id"], row["file_size"]) == (file["id"], file["size"]):
                layers[movie["id"]] = row["layer"]
            else:
                to_read.append(movie)
        return layers, to_read

    def _read_layers(self, db: ChubDB, name: str, movies: List[Dict[str, Any]]) -> bool:
        """Read and store the layer of each movie; False when CHUB can't see any file of a new instance."""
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
                layer = read_layer(path)
            except DoviToolMissing:
                raise
            except DoviError as e:
                self.logger.warning(f"{_title(movie)} was not read: {e}")
                continue
            file = movie["movieFile"]
            db.tagarr_files.record("radarr", name, movie["id"], file["id"], file["size"], layer)
            self.logger.info(f"[{done + 1}/{len(movies)}] {_title(movie)}: {layer}")
        return True

    def _picked_tags(self, kind: str) -> Dict[str, Set[str]]:
        """Each video, audio and release group tag to keep, with the file values that earn it."""
        config = self.config
        picked: Dict[str, Set[str]] = {}
        # Lidarr has no video, and its release groups are words like WEB
        for value in [*([] if kind == "lidarr" else config.video_tags), *config.audio_tags]:
            picked.setdefault(tag_label(config.tag_prefix + value), set()).add(value)
        for group in [] if kind == "lidarr" else config.release_groups:
            if not tag_label(group):
                self.logger.warning(f"{group} can't be a tag: a tag holds only a-z, 0-9 and dashes.")
                continue
            picked.setdefault(tag_label(config.tag_prefix + group), set()).add(group_value(group))
        return picked

    def _item_values(
        self, target: _Target, items: List[Dict[str, Any]]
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
        return values, possible, not failed

    def _rules(
        self, target: _Target, items: List[Dict[str, Any]]
    ) -> Tuple[List[_Rule], int, bool]:
        """The tags to keep, how many items could not be judged, and whether every read went well."""
        ids = {item["id"] for item in items}
        rules: List[_Rule] = []
        judged = ids
        complete = True
        if target.kind == "radarr" and self.config.dolby_vision:
            layers, _ = self._known_layers(target.db, target.name, items)
            judged = judged & layers.keys()
            for tag in (FEL, MEL):
                rules.append(_Rule(tag, {i for i in layers if layers[i] == tag}, set(layers)))
        picked = self._picked_tags(target.kind)
        values: Dict[int, Set[str]] = {}
        possible: Dict[int, Set[str]] = {}
        if picked:
            values, possible, complete = self._item_values(target, items)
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
        if waiting:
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
        tag: str,
        phrases: Tuple[str, ...],
    ) -> Tuple[Dict[str, Any], bool]:
        """Make one tag change for ``items``: what to report, and whether it went well."""
        done, planned, failed = phrases
        outcome = planned
        if not self.config.dry_run:
            try:
                outcome = done if edit([item["id"] for item in items], tag) is not None else failed
            except Exception as e:  # the other tag changes must still run
                log_failure(self.logger, f"The {tag} tag was not changed: {e}", e)
                outcome = failed
        tally = f"{counted(len(items), target.kind)} {outcome.format(tag, target.app.instance_type)}"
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

    def _tag_items(self, target: _Target) -> Tuple[Dict[str, Any], bool]:
        """One instance's tag changes and unread count, and whether all of it went well."""
        result: Dict[str, Any] = {"changes": [], "unread": 0}
        app, name = target.app, target.name
        items = app.get_media()
        if items is None:
            return result, False
        complete = True
        if target.kind == "radarr" and self.config.dolby_vision:
            _, to_read = self._known_layers(target.db, name, items)
            if to_read:
                complete = self._read_layers(target.db, name, to_read)
                if self.is_cancelled():
                    return result, True
                # Reading can take hours, and Radarr refuses a whole edit over one deleted movie
                items = app.get_media()
                if items is None:
                    return result, False
        rules, result["unread"], all_read = self._rules(target, items)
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
            self.logger.warning(f"{name}: connection failed.")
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
            self.logger.warning(f"{name} is not an enabled instance; skipping.")
        return found

    def run(self) -> None:
        """Tag the items of each selected instance with what their files hold."""
        try:
            if self.config.log_level.lower() == "debug":
                print_settings(self.logger, self.config)
            if self.config.dry_run:
                self.logger.info(create_table([["Dry Run"], ["NO CHANGES WILL BE MADE"]]))
            if not self.config.instances:
                self.logger.warning("No Tagarr instances configured. Skipping run.")
                return

            results: Dict[str, Dict[str, Any]] = {}
            incomplete: List[str] = []
            selected = self._selected()
            with ChubDB(logger=self.logger) as db:
                for index, (kind, name, info) in enumerate(selected):
                    if self.is_cancelled():
                        break
                    label = f"{name} ({kind.capitalize()})"  # two kinds can share a name
                    self.set_progress_window(
                        100 * index // len(selected), 100 * (index + 1) // len(selected)
                    )
                    try:
                        results[label], complete = self._tag_instance(db, kind, name, info)
                    except Exception as e:  # one broken instance must not stop the rest
                        log_failure(self.logger, f"{label} was not tagged: {e}", e)
                        complete = False
                    if not complete:
                        incomplete.append(label)

            if any(r["changes"] for r in results.values()):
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
