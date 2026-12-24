# modules/tagarr.py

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

# Per tag change: what the films did, would do in a dry run, or failed to do
_ADDED = ("tagged {}", "would be tagged {}", "could not be tagged {}")
_REMOVED = ("no longer tagged {}", "would no longer be tagged {}", "still tagged {}: Radarr didn't confirm the removal")


class TagarrIncomplete(PublicError):
    """An instance was not fully tagged, so the job must not report success."""

    public = "an instance could not be fully tagged"
    retryable = False  # a retry would send the notification again
    already_logged = True  # the instance's own failure is logged as an ERROR


def _title(movie: Dict[str, Any]) -> str:
    return f"{movie.get('title') or 'Untitled'} ({movie.get('year') or 'no year'})"


class Tagarr(ChubModule):
    """Tags Radarr films with the Dolby Vision enhancement layer their file carries."""

    def _read(self, movie: Dict[str, Any]) -> Optional[str]:
        """The layer read from the film's file; None when that file can't be read."""
        path = translate_path(movie["movieFile"]["path"], self.config.path_mapping or [])
        try:
            return read_layer(path)
        except DoviToolMissing:
            raise
        except DoviError as e:
            self.logger.warning(f"{_title(movie)} was not read: {e}")
            return None

    def _layers(self, db: ChubDB, name: str, movies: List[Dict[str, Any]]) -> Dict[int, str]:
        """Each film's layer by film id; a film whose layer is not known is left out."""
        stored = db.tagarr_files.for_instance("radarr", name)
        layers: Dict[int, str] = {}
        to_read = []
        known = 0
        for movie in movies:
            file = movie.get("movieFile") or {}
            media_info = file.get("mediaInfo")
            if not movie.get("hasFile"):
                layers[movie["id"]] = NONE
            elif not media_info:
                self.logger.info(f"{_title(movie)}: Radarr has not analysed the file yet.")
            elif "DV" not in (media_info.get("videoDynamicRangeType") or ""):
                layers[movie["id"]] = NONE
            else:
                row = stored.get(movie["id"])
                if row and (row["file_id"], row["file_size"]) == (file["id"], file["size"]):
                    layers[movie["id"]] = row["layer"]
                    known += 1
                else:
                    to_read.append(movie)

        self.logger.info(
            f"{name}: {plural(known + len(to_read), 'Dolby Vision film')}, {len(to_read)} to read"
        )
        for done, movie in enumerate(to_read):
            if self.is_cancelled():
                return layers
            self._report_progress(100 * done // len(to_read))
            layer = self._read(movie)
            if layer:
                file = movie["movieFile"]
                db.tagarr_files.record("radarr", name, movie["id"], file["id"], file["size"], layer)
                layers[movie["id"]] = layer
                known += 1
                self.logger.info(f"[{done + 1}/{len(to_read)}] {_title(movie)}: {layer}")
        if to_read and not known:
            raise DoviError(
                f"no Dolby Vision film could be read ({len(to_read)} tried); "
                "if CHUB sees them under another path than Radarr does, set a path mapping"
            )
        return layers

    def _edit(
        self, edit: Callable[..., Any], films: List[Dict[str, Any]], tag: str, phrases: Tuple[str, ...]
    ) -> Tuple[Dict[str, Any], bool]:
        """Make one tag change for ``films``: what to report, and whether it went well."""
        done, planned, failed = phrases
        outcome = planned
        if not self.config.dry_run:
            try:
                outcome = done if edit([m["id"] for m in films], tag) is not None else failed
            except Exception as e:  # the other tag changes must still run
                log_failure(self.logger, f"The {tag} tag was not changed: {e}", e)
                outcome = failed
        tally = f"{plural(len(films), 'film')} {outcome.format(tag)}"
        titles = [_title(m) for m in films]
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
            tags = app.get_all_tags() if isinstance(movies, list) else None
            if tags is None:
                return result, False
            layers = self._layers(db, name, movies)
            if self.is_cancelled():
                return result, True
            films = [m for m in movies if m["id"] in layers]
            result["unread"] = len(movies) - len(films)
            ids = {t["label"]: t["id"] for t in tags}
            complete = True
            for tag in (FEL, MEL):
                tagged = [m for m in films if ids.get(tag) in (m.get("tags") or [])]
                add = [m for m in films if layers[m["id"]] == tag and m not in tagged]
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
                    f"{name}: {plural(result['unread'], 'film')} not read; tags left as they were"
                )
            return result, complete
        finally:
            app.session.close()

    def run(self) -> None:
        """Tag the films of each selected Radarr instance ``fel`` or ``mel``."""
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
