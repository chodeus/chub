# modules/plex_maintenance.py

import os
import time
from typing import Any, Dict, List, Optional

from backend.util.base_module import ChubModule
from backend.util.constants import plural
from backend.util.helper import create_table, format_bytes
from backend.util.instance_names import turned_off
from backend.util.logger import Logger
from backend.util.notification import NotificationManager


class PlexMaintenance(ChubModule):
    """Plex server-level maintenance tasks.

    Split out of poster_cleanarr so the UI can run these on their own cron
    (e.g. monthly VACUUM, weekly cache sweep) without touching poster state.

    Tasks:
        - empty_trash:       plex.library.emptyTrash() — purges Plex's internal trash
        - clean_bundles:     plex.library.cleanBundles() — removes orphaned .bundle dirs
        - optimize_db:       plex.library.optimize() — VACUUMs Plex's SQLite DB
        - photo_transcoder:  clears $PLEX/Cache/PhotoTranscoder/ files on disk
    """

    def __init__(self, logger: Optional[Logger] = None) -> None:
        super().__init__(logger=logger)
        # Live per run: job_processor builds a new instance for every job.
        self.plex_path: str = getattr(self.config, "plex_path", "")

    # ------------------------------------------------------------------
    # Main entry
    # ------------------------------------------------------------------

    def run(self) -> None:
        try:
            start_time = time.time()

            tasks_selected = [
                name
                for name, flag in (
                    ("Empty Trash", self.config.empty_trash),
                    ("Clean Bundles", self.config.clean_bundles),
                    ("Optimize DB", self.config.optimize_db),
                    ("PhotoTranscoder", self.config.photo_transcoder),
                )
                if flag
            ]
            if not tasks_selected:
                self.logger.info(
                    "No maintenance tasks enabled. Toggle at least one of "
                    "empty_trash / clean_bundles / optimize_db / photo_transcoder "
                    "in the Plex Maintenance settings."
                )
                return

            self.logger.info(
                create_table(
                    [
                        ["Plex Maintenance"],
                        [f"Tasks: {', '.join(tasks_selected)}"],
                    ]
                )
            )

            if getattr(self.config, "dry_run", False):
                self.logger.info(
                    create_table([["Dry Run"], ["NO CHANGES WILL BE MADE"]])
                )

            # PhotoTranscoder clears a filesystem cache and doesn't need a
            # Plex API connection — run it even if Plex is unreachable.
            transcoder_stats = {"count": 0, "total_size": 0, "failed": 0}
            if self.config.photo_transcoder and self.plex_path:
                transcoder_stats = self._clean_photo_transcoder()
            elif self.config.photo_transcoder:
                # The UI allows the toggle with plex_path unset; never skip silently.
                self.logger.warning(
                    "PhotoTranscoder is enabled but plex_path is not set — skipping."
                )

            # The other three tasks all call Plex's REST API, so we need a
            # PlexServer connection.
            maintenance_results: Dict[str, Any] = {}
            not_run: List[str] = []
            server_tasks = [t for t in tasks_selected if t != "PhotoTranscoder"]
            if server_tasks and self._server_turned_off():
                self.logger.info(
                    f"{self.config.instances[0]}: disabled; skipping {', '.join(server_tasks)}."
                )
            elif server_tasks:
                plex_server = self._get_plex_server()
                if plex_server is None:
                    self.logger.error("Failed to connect to Plex server. Aborting.")
                    not_run = server_tasks
                else:
                    maintenance_results = self._run_plex_maintenance(plex_server)

            elapsed = time.time() - start_time
            output = {
                "photo_transcoder": {
                    "count": transcoder_stats["count"],
                    "size_human": format_bytes(transcoder_stats["total_size"]),
                    "failed": transcoder_stats["failed"],
                },
                "maintenance": maintenance_results,
                "not_run": not_run,
                "elapsed": f"{elapsed:.1f}s",
                "dry_run": bool(getattr(self.config, "dry_run", False)),
            }
            self._print_report(output)

            if transcoder_stats["count"] or maintenance_results:
                try:
                    manager = NotificationManager(
                        self.full_config, self.logger, module_name="plex_maintenance"
                    )
                    manager.send_notification(output)
                except Exception as e:
                    self.logger.error(f"Failed to send notification: {e}")

        except KeyboardInterrupt:
            self.logger.info("Keyboard Interrupt detected. Exiting...")
            return
        except Exception:
            self.logger.error("\n\nAn error occurred:\n", exc_info=True)
        finally:
            self.logger.log_outro()

    # ------------------------------------------------------------------
    # Plex connection
    # ------------------------------------------------------------------

    def _server_turned_off(self) -> bool:
        """Whether the Plex server _get_plex_server would use is turned off."""
        picked = self.config.instances[:1]
        return bool(picked) and turned_off(self.full_config.instances.plex, picked[0])

    def _get_plex_server(self):
        """Select the configured Plex instance and connect (with retry).

        Selection is module-specific (uses the first selected instance); the
        connect+retry loop is the shared plex.connect_plex_with_retry.
        """
        instances = self.config.instances
        plex_instances = self.full_config.instances.plex

        if not instances:
            # Require an explicit instance selection. No auto-pick.
            self.logger.error(
                "No Plex instances selected for plex_maintenance. "
                "Pick one in Settings → Modules → Plex Maintenance → Plex Instances "
                f"(available: {sorted(plex_instances) or 'none'})."
            )
            return None
        instance_name = instances[0]

        if instance_name not in plex_instances:
            self.logger.error(
                f"Plex instance '{instance_name}' not found in CHUB instances config."
            )
            return None

        instance_detail = plex_instances[instance_name]
        url = instance_detail.url
        token = instance_detail.api

        if not url or not token:
            self.logger.error(
                f"Plex instance '{instance_name}' is missing url or api token."
            )
            return None

        from backend.util.plex import connect_plex_with_retry

        return connect_plex_with_retry(
            url,
            token,
            self.logger,
            instance_name=instance_name,
            timeout=self.config.timeout,
        )

    # ------------------------------------------------------------------
    # Server-level maintenance tasks
    # ------------------------------------------------------------------

    def _run_plex_maintenance(self, plex_server) -> Dict[str, Any]:
        """Run the selected Plex library maintenance tasks with sleep between each."""
        results: Dict[str, Any] = {}
        sleep_seconds = self.config.sleep

        tasks = []
        if self.config.empty_trash:
            tasks.append(("Empty Trash", lambda: plex_server.library.emptyTrash()))
        if self.config.clean_bundles:
            tasks.append(("Clean Bundles", lambda: plex_server.library.cleanBundles()))
        if self.config.optimize_db:
            tasks.append(("Optimize DB", lambda: plex_server.library.optimize()))

        dry_run = getattr(self.config, "dry_run", False)
        for i, (name, task_fn) in enumerate(tasks):
            if dry_run:
                self.logger.info(f"[DRY RUN] Would run Plex maintenance: {name}")
                results[name] = "dry run"
                continue
            try:
                self.logger.info(f"Running Plex maintenance: {name}...")
                task_fn()
                results[name] = "success"
                self.logger.info(f"  {name} completed.")
            except Exception as e:
                results[name] = f"failed: {e}"
                self.logger.error(f"  {name} failed: {e}")

            if i < len(tasks) - 1 and sleep_seconds > 0:
                self.logger.info(f"  Sleeping {sleep_seconds}s before next task...")
                time.sleep(sleep_seconds)

        return results

    # ------------------------------------------------------------------
    # PhotoTranscoder cache cleanup (filesystem, not Plex API)
    # ------------------------------------------------------------------

    def _clean_photo_transcoder(self) -> Dict[str, Any]:
        """Delete every PhotoTranscoder cache file plex_metadata.transcoder_files yields."""
        from backend.util.plex_metadata import transcoder_files, transcoder_root

        root = transcoder_root(self.plex_path)
        if root is None:
            self.logger.warning(
                "PhotoTranscoder directory not found, or reached through a symlink: "
                f"{os.path.join(self.plex_path, 'Cache', 'PhotoTranscoder')}"
            )
            return {"count": 0, "total_size": 0, "failed": 0}

        count = 0
        failed = 0
        total_size = 0
        dry_run = getattr(self.config, "dry_run", False)

        self.logger.info("Cleaning PhotoTranscoder cache...")

        for filepath, size in transcoder_files(self.plex_path, self.is_cancelled):
            try:
                if dry_run:
                    self.logger.debug(f"[DRY RUN] would purge {filepath}")
                else:
                    # A folder swapped for a link after the walk listed it.
                    if not os.path.realpath(filepath).startswith(root + os.sep):
                        self.logger.warning(f"Skipped {filepath}: resolves outside {root}")
                        continue
                    os.remove(filepath)
                    self.logger.debug(f"[PURGED_CACHE] {filepath}")
                # Only counted once the remove has succeeded, so the
                # summary never includes files that failed to delete.
                count += 1
                total_size += size
            except FileNotFoundError:
                continue  # Plex pruned it first
            except Exception as e:
                failed += 1
                example = f"{filepath}: {e}"
                self.logger.debug(f"Failed to remove {example}")

        if failed:
            self.logger.error(f"Failed to remove {plural(failed, 'PhotoTranscoder file')}, the last one {example}")
        verb = "would remove" if dry_run else "removed"
        self.logger.info(
            f"PhotoTranscoder: {verb} {count} files ({format_bytes(total_size)})"
        )
        return {"count": count, "total_size": total_size, "failed": failed}

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------

    def _print_report(self, output: Dict[str, Any]) -> None:
        rows = [["Plex Maintenance Summary"]]
        if output["photo_transcoder"]["count"]:
            rows.append(
                [
                    "PhotoTranscoder",
                    f"{output['photo_transcoder']['count']} files · "
                    f"{output['photo_transcoder']['size_human']}",
                ]
            )
        for name, status in (output.get("maintenance") or {}).items():
            rows.append([name, str(status)])
        rows.append(["Elapsed", output["elapsed"]])
        self.logger.info(create_table(rows))
