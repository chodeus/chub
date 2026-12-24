# modules/tagarr.py

import os
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.util.arr import BaseARRClient, create_arr_client
from backend.util.base_module import ChubModule
from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.dovi import FEL, MEL, NONE, DoviError, DoviToolMissing, read_layer
from backend.util.helper import create_table, print_settings
from backend.util.notification import NotificationManager
from backend.util.path_map import translate_path
from backend.util.public_error import PublicError, log_failure

# Per tag change: done, planned in a dry run, or unconfirmed, as an edit that timed out may have worked
_ADDED = ("tagged {}", "would be tagged {}", "may not be tagged {}: Radarr didn't confirm it")
_REMOVED = ("no longer tagged {}", "would no longer be tagged {}", "may still be tagged {}: Radarr didn't confirm it")


class TagarrIncomplete(PublicError):
    """An instance was not fully tagged, so the job must not report success."""

    public = "an instance could not be fully tagged"
    retryable = False  # a retry would send the notification again
    already_logged = True  # the instance's own failure is logged as an ERROR


def _title(movie: Dict[str, Any]) -> str:
    return f"{movie.get('title') or 'Untitled'} ({movie.get('year') or 'no year'})"


class Tagarr(ChubModule):
    """Tags Radarr movies with the Dolby Vision enhancement layer their file carries."""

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

    def _edit(
        self, edit: Callable[..., Any], movies: List[Dict[str, Any]], tag: str, phrases: Tuple[str, ...]
    ) -> Tuple[Dict[str, Any], bool]:
        """Make one tag change for ``movies``: what to report, and whether it went well."""
        done, planned, failed = phrases
        outcome = planned
        if not self.config.dry_run:
            try:
                outcome = done if edit([m["id"] for m in movies], tag) is not None else failed
            except Exception as e:  # the other tag changes must still run
                log_failure(self.logger, f"The {tag} tag was not changed: {e}", e)
                outcome = failed
        tally = f"{plural(len(movies), 'movie')} {outcome.format(tag)}"
        titles = [_title(m) for m in movies]
        self.logger.info(f"{tally}: {', '.join(titles)}")
        return {"tally": tally, "titles": titles}, outcome is not failed

    def _tag_instance(self, db: ChubDB, name: str, info: Any) -> Tuple[Dict[str, Any], bool]:
        """One instance's tag changes and unread count, and whether all of it went well."""
        result: Dict[str, Any] = {"changes": [], "unread": 0}
        app: Optional[BaseARRClient] = create_arr_client(info.url, info.api, self.logger)
        if not app or not app.is_connected():
            self.logger.warning(f"{name}: connection failed.")
            return result, False
        try:
            movies = app.get_media()
            if movies is None:
                return result, False
            complete = True
            layers, to_read = self._known_layers(db, name, movies)
            if to_read:
                complete = self._read_layers(db, name, to_read)
                if self.is_cancelled():
                    return result, True
                # Reading can take hours, and Radarr refuses a whole edit over one deleted movie
                movies = app.get_media()
                if movies is None:
                    return result, False
                layers, _ = self._known_layers(db, name, movies)
            tags = app.get_all_tags()
            if tags is None:
                return result, False
            known = [m for m in movies if m["id"] in layers]
            result["unread"] = len(movies) - len(known)
            ids = {t["label"]: t["id"] for t in tags}
            for tag in (FEL, MEL):
                tagged = [m for m in known if ids.get(tag) in (m.get("tags") or [])]
                add = [m for m in known if layers[m["id"]] == tag and m not in tagged]
                remove = [m for m in tagged if layers[m["id"]] != tag]
                for edit, group, phrases in (
                    (app.add_tags_by_name, add, _ADDED),
                    (app.remove_tags_by_name, remove, _REMOVED),
                ):
                    if group:
                        change, went_well = self._edit(edit, group, tag, phrases)
                        result["changes"].append(change)
                        complete = complete and went_well
            if result["unread"]:
                self.logger.info(
                    f"{name}: {plural(result['unread'], 'movie')} not read; tags left as they were"
                )
            return result, complete
        finally:
            app.session.close()

    def run(self) -> None:
        """Tag the movies of each selected Radarr instance ``fel`` or ``mel``."""
        try:
            if self.config.log_level.lower() == "debug":
                print_settings(self.logger, self.config)
            if self.config.dry_run:
                self.logger.info(create_table([["Dry Run"], ["NO CHANGES WILL BE MADE"]]))
            picked = self.config.instances or []
            if not picked:
                self.logger.warning("No Tagarr instances configured. Skipping run.")
                return

            results: Dict[str, Dict[str, Any]] = {}
            incomplete: List[str] = []
            with ChubDB(logger=self.logger) as db:
                for index, name in enumerate(picked):
                    if self.is_cancelled():
                        break
                    info = self.full_config.instances.radarr.get(name)
                    if info is None or not info.enabled:
                        self.logger.warning(f"{name} is not an enabled Radarr instance; skipping.")
                        continue
                    self.set_progress_window(100 * index // len(picked), 100 * (index + 1) // len(picked))
                    try:
                        results[name], complete = self._tag_instance(db, name, info)
                    except Exception as e:  # one broken instance must not stop the rest
                        log_failure(self.logger, f"{name} was not tagged: {e}", e)
                        complete = False
                    if not complete:
                        incomplete.append(name)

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
