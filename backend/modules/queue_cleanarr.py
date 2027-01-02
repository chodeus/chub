# modules/queue_cleanarr.py

from typing import Any, Dict, List, Optional, Tuple

from backend.util.arr import BaseARRClient, create_arr_client
from backend.util.arr_queue import (
    FAILED,
    NEEDS_YOU,
    REDUNDANT,
    WAITING,
    queue_status_messages,
    read_queue,
    review_download,
    stuck_downloads,
)
from backend.util.base_module import ChubModule
from backend.util.constants import plural
from backend.util.helper import create_table, print_settings
from backend.util.notification import NotificationManager
from backend.util.public_error import PublicError, log_failure, public_reason

# What a run did with a download it found redundant
MOVED = "moved"
WOULD_MOVE = "would_move"

_LOG_LABELS = {
    MOVED: "[MOVED]",
    WOULD_MOVE: "[WOULD MOVE]",
    FAILED: "[FAILED]",
    WAITING: "[WAITING]",
    NEEDS_YOU: "[NEEDS YOU]",
}


class QueueUnread(PublicError):
    """An instance's queue went unread, so the job must not report success."""

    public = "an instance's queue could not be read"
    retryable = False  # a retry would send the notification again
    already_logged = True  # run() logs it as an ERROR


class QueueCleanarr(ChubModule):
    """Moves stuck torrents the library doesn't need to their post-import category."""

    def _clean(
        self, app: BaseARRClient, rows: List[Dict[str, Any]], dry_run: bool
    ) -> Dict[str, Any]:
        """Judge one stuck download and move it when it is redundant."""
        title = rows[0].get("title") or "Untitled"
        try:
            status, reason = review_download(app, rows, self.config.min_age_hours)
            if status == REDUNDANT:
                status = WOULD_MOVE
                if not dry_run:
                    moved = app.move_queue_item_to_category(rows[0]["id"])
                    status = MOVED if moved else FAILED
                    reason = reason if moved else f"{app.instance_name} didn't confirm the move"
        except Exception as e:  # one odd download must not stop the rest
            log_failure(self.logger, f"{title} was not moved: {e}", e)
            status, reason = FAILED, public_reason(e)
        self.logger.info(f"{_LOG_LABELS[status]} {title}: {reason}")
        messages = queue_status_messages(rows[0])
        for message in messages:
            self.logger.info(f"    {app.instance_name} says: {message}")
        return {
            "id": rows[0]["id"],
            "title": title,
            "status": status,
            "reason": reason,
            "messages": messages,
        }

    def _clean_instance(
        self, name: str, info: Any, dry_run: bool
    ) -> Optional[List[Dict[str, Any]]]:
        """Every stuck download of one instance with its outcome; None when its queue can't be read."""
        app = create_arr_client(info.url, info.api, self.logger)
        if not app or not app.is_connected():
            self.warn(f"{name}: connection failed.")
            return None
        app.instance_name = name  # CHUB's name for it, not the one it gives itself
        try:
            records = read_queue(app, self.logger)
            if records is None:
                return None
            downloads = stuck_downloads(records)
            self.logger.info(f"{name}: {plural(len(downloads), 'stuck download')}")
            results = []
            for rows in downloads:
                if self.is_cancelled():
                    break
                results.append(self._clean(app, rows, dry_run))
            return results
        finally:
            app.session.close()

    def clean(self, dry_run: bool) -> Tuple[Dict[str, Any], List[str]]:
        """Outcomes per selected instance, and the names of those whose queue went unread."""
        selected = set(self.config.instances or [])
        results: Dict[str, List[Dict[str, Any]]] = {}
        unread: List[str] = []
        for kind in ("radarr", "sonarr", "lidarr"):
            for name, info in getattr(self.full_config.instances, kind).items():
                if name not in selected or self.is_cancelled():
                    continue
                if not info.enabled:
                    self.note(f"{name}: disabled; skipping.")
                    continue
                label = f"{name} ({kind.capitalize()})"  # two kinds can share a name
                found = self._clean_instance(name, info, dry_run)
                if found is None:
                    unread.append(label)
                else:
                    results[label] = found
        return results, unread

    def unusable_instances(self) -> List[str]:
        """The picked instances that are disabled or no longer configured."""
        usable = {
            name
            for kind in ("radarr", "sonarr", "lidarr")
            for name, info in getattr(self.full_config.instances, kind).items()
            if info.enabled
        }
        return [name for name in self.config.instances or [] if name not in usable]

    def run(self) -> None:
        """Move redundant stuck torrents in each selected instance, and list the rest."""
        try:
            if self.config.log_level.lower() == "debug":
                print_settings(self.logger, self.config)
            if self.config.dry_run:
                self.logger.info(create_table([["Dry Run"], ["NO CHANGES WILL BE MADE"]]))
            if not self.config.instances:
                self.warn("No Queue Cleanarr instances configured. Skipping run.")
                return

            self._warn_of_unknown_picks("radarr", "sonarr", "lidarr")
            results, unread = self.clean(self.config.dry_run)
            told = {**results, **dict.fromkeys(unread)}
            nothing = "No stuck downloads to move." if told else ""
            self.report("queue_cleanarr", told, nothing=nothing)
            acted = {MOVED, WOULD_MOVE, FAILED}
            if any(r["status"] in acted for found in results.values() for r in found):
                NotificationManager(
                    self.full_config, self.logger, module_name="queue_cleanarr"
                ).send_notification(told)
            if unread:
                raise QueueUnread(f"Queue not read: {', '.join(unread)}")
        except KeyboardInterrupt:
            self.logger.info("Keyboard Interrupt detected. Exiting...")
        except Exception:
            self.logger.error("\n\nAn error occurred:\n", exc_info=True)
            raise
        finally:
            self.logger.log_outro()
