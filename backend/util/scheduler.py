# util/scheduler.py

import re
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from logging import Logger
from typing import Any, Dict, Iterable, List, Optional, Tuple

from croniter import croniter
from dateutil import tz

from backend.util.helper import create_table
from backend.util.arr import arr_api_version
from backend.util.public_error import public_reason

# Scheduler configuration constants
SCHEDULER_POLL_INTERVAL_SECONDS = 5
SCHEDULER_UPTIME_LOG_INTERVAL_SECONDS = 600
SCHEDULER_HEALTH_CHECK_INTERVAL_SECONDS = 6 * 3600  # every 6h
SCHEDULER_HEALTH_RECHECK_SECONDS = 5 * 60  # after a check that found an instance down
SCHEDULER_HEALTH_RETENTION_DAYS = 30
SCHEDULER_DUE_RETRY_SECONDS = 60  # until a run an event asked for is tried again

# Last minute each module (and media_sync) was queued; check_schedule is a pure
# per-minute match, so this stops the 5s tick queueing one twice in a minute.
_last_fired: Dict[str, datetime] = {}


def _fired_this_minute(key: str, minute: datetime) -> bool:
    """Whether `key` already fired in this matched minute."""
    return _last_fired.get(key) == minute


def _mark_fired(keys: Iterable[str], minute: datetime) -> None:
    for key in keys:
        _last_fired[key] = minute

_WEEKDAY_ALIASES = {
    "0": "sunday",
    "7": "sunday",
    "sun": "sunday",
    "sunday": "sunday",
    "1": "monday",
    "mon": "monday",
    "monday": "monday",
    "2": "tuesday",
    "tue": "tuesday",
    "tues": "tuesday",
    "tuesday": "tuesday",
    "3": "wednesday",
    "wed": "wednesday",
    "wednesday": "wednesday",
    "4": "thursday",
    "thu": "thursday",
    "thur": "thursday",
    "thurs": "thursday",
    "thursday": "thursday",
    "5": "friday",
    "fri": "friday",
    "friday": "friday",
    "6": "saturday",
    "sat": "saturday",
    "saturday": "saturday",
}


def _safe_md_date(year: int, month: int, day: int) -> datetime:
    """datetime for a month/day range boundary, clamping Feb 29 to Feb 28 on
    non-leap years so a leap-day range doesn't silently never fire."""
    try:
        return datetime(year, month, day)
    except ValueError:
        if month == 2 and day == 29:
            return datetime(year, 2, 28)
        raise


def md_range_window(span: str, now: datetime) -> Optional[timedelta]:
    """Length of the "MM/DD-MM/DD" span holding `now`, or None; end < start wraps."""
    start, end = span.split("-")
    sm, sd = map(int, start.split("/"))
    em, ed = map(int, end.split("/"))
    start_date = _safe_md_date(now.year, sm, sd)
    end_date = _safe_md_date(now.year, em, ed)
    if end_date < start_date:
        if now < start_date:
            start_date = _safe_md_date(now.year - 1, sm, sd)
        else:
            end_date = _safe_md_date(now.year + 1, em, ed)
    stop = end_date + timedelta(days=1)  # end day included
    return stop - start_date if start_date <= now < stop else None


def md_range_contains(span: str, now: datetime) -> bool:
    """Whether `now` is in an "MM/DD-MM/DD" span, end day included."""
    return md_range_window(span, now) is not None


def _normalize_weekday(day: str) -> str:
    return _WEEKDAY_ALIASES.get(day.strip().lower(), day.strip().lower())


def _iter_weekly_entries(data: str):
    """Yield (weekday, time) from both `mon@09|fri@09` and `Mon,Fri@09`."""
    for part in data.split("|"):
        if "@" not in part:
            continue
        raw_days, time_ = part.split("@", 1)
        for day in raw_days.split(","):
            normalized = _normalize_weekday(day)
            if normalized:
                yield normalized, time_


def _iter_monthly_entries(data: str):
    """Yield (monthday, time) from both `1@09|15@09` and `1,15@09`."""
    for part in data.split("|"):
        if "@" not in part:
            continue
        raw_days, time_ = part.split("@", 1)
        for day in raw_days.split(","):
            yield day.strip(), time_


class _SilentLogger:
    """Stand-in when no logger is supplied — check_schedule logs
    opportunistically and must not crash on logger=None."""

    def debug(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


_SILENT_LOGGER = _SilentLogger()


def check_schedule(
    script_name: str,
    schedule: str,
    logger: Optional[Logger],
    now: Optional[datetime] = None,
) -> bool:
    """Check if `now` (default: the current time) matches the script's schedule."""
    logger = logger or _SILENT_LOGGER
    try:
        now = now or datetime.now()
        try:
            frequency, data = schedule.split("(")
        except ValueError:
            logger.error(
                f"Invalid schedule format: {schedule} for script: {script_name}"
            )
            return False
        data = data[:-1]

        if frequency == "hourly":
            return int(data) == now.minute

        if frequency == "daily":
            # Empty segments are skipped, as validate_schedule does.
            times = [t for t in data.split("|") if t]
            for time_ in times:
                hour, minute = map(int, time_.split(":"))
                if now.hour == hour and now.minute == minute:
                    return True

        if frequency == "weekly":
            current_day = now.strftime("%A").lower()
            for day, time_ in _iter_weekly_entries(data):
                hour, minute = map(int, time_.split(":"))
                if current_day == day:
                    if now.hour == hour and now.minute == minute:
                        return True

        if frequency == "monthly":
            for day_str, time_str in _iter_monthly_entries(data):
                day = int(day_str)
                hour, minute = map(int, time_str.split(":"))
                if now.day == day and now.hour == hour and now.minute == minute:
                    return True

        if frequency == "range":
            if any(md_range_contains(span, now) for span in data.split("|") if span):
                return True

        if frequency == "cron":
            # Minute-granular on purpose; `nxt <= now` skips fires after the last
            # tick of a minute (e.g. second :58), so seconds-crons run at its start.
            start = now.astimezone(tz.tzlocal()).replace(second=0, microsecond=0)
            nxt = croniter(data, start - timedelta(seconds=1)).get_next(datetime)
            return nxt < start + timedelta(minutes=1)

        return False

    except ValueError as e:
        logger.error(f"Invalid schedule: {schedule} for script: {script_name}")
        logger.error(f"Error: {e}", exc_info=True)
        return False


def cron_next_run(
    schedule: Optional[str], now: Optional[datetime] = None
) -> Optional[datetime]:
    """Next fire time of a ``cron(...)`` schedule, or None if not a valid cron."""
    if not schedule or not schedule.startswith("cron(") or not schedule.endswith(")"):
        return None
    expr = schedule[len("cron(") : -1].strip()
    if not expr:
        return None
    try:
        base = now or datetime.now(tz.tzlocal())
        return croniter(expr, base).get_next(datetime)
    except (ValueError, KeyError):
        return None


def validate_schedule(schedule: str) -> None:
    """Raise ValueError if `schedule` is not a parseable schedule string.

    Structural check only (independent of the current time). Empty means 'no
    schedule' and is allowed. Mirrors the formats check_schedule parses, so a
    malformed schedule is rejected at the API instead of being persisted and
    then silently never firing.
    """
    if schedule is None:
        raise ValueError("schedule must be a string")
    s = schedule.strip()
    if not s:
        return
    if "(" not in s or not s.endswith(")"):
        raise ValueError(f"invalid schedule format: {schedule!r}")
    frequency, data = s.split("(", 1)
    data = data[:-1]

    def _hhmm(t: str) -> None:
        hour, minute = map(int, t.split(":"))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"time out of range: {t!r}")

    if frequency == "cron":
        expr = data.strip()
        if not expr:
            raise ValueError("empty cron expression")
        try:
            croniter(expr)
        except Exception as exc:
            raise ValueError(f"invalid cron expression: {expr!r}") from exc
        return
    if frequency == "hourly":
        minute = int(data)
        if not 0 <= minute <= 59:
            raise ValueError(f"hourly minute out of range: {minute}")
        return
    if frequency == "daily":
        times = [t for t in data.split("|") if t]
        if not times:
            raise ValueError("daily schedule has no times")
        for t in times:
            _hhmm(t)
        return
    if frequency == "weekly":
        entries = list(_iter_weekly_entries(data))
        if not entries:
            raise ValueError("weekly schedule has no valid entries")
        valid_days = set(_WEEKDAY_ALIASES.values())
        for day, t in entries:
            if day not in valid_days:
                raise ValueError(f"unknown weekday: {day!r}")
            _hhmm(t)
        return
    if frequency == "monthly":
        entries = list(_iter_monthly_entries(data))
        if not entries:
            raise ValueError("monthly schedule has no valid entries")
        for day_str, t in entries:
            day = int(day_str)
            if not 1 <= day <= 31:
                raise ValueError(f"month day out of range: {day}")
            _hhmm(t)
        return
    if frequency == "range":
        ranges = [r for r in data.split("|") if r]
        if not ranges:
            raise ValueError("range schedule has no entries")
        for start_end in ranges:
            start, end = start_end.split("-")
            sm, sd = map(int, start.split("/"))
            em, ed = map(int, end.split("/"))
            _safe_md_date(2000, sm, sd)
            _safe_md_date(2000, em, ed)
        return
    raise ValueError(f"unknown schedule frequency: {frequency!r}")


def _config_schedules(config: Any) -> Iterable[Tuple[str, Any, str]]:
    """Yield (path, value, required prefix) for every schedule string in config."""
    for name, value in (config.schedule or {}).items():
        yield f"schedule.{name}", value, ""
    for module, blocks in (config.schedule_blocks or {}).items():
        for i, block in enumerate(blocks):
            yield f"schedule_blocks.{module}[{i}].schedule", block.schedule, ""
    for i, profile in enumerate(config.upgradinatorr.instances_list):
        yield f"upgradinatorr.instances_list[{i}].schedule", profile.schedule, ""
    # border_replacerr silently skips a holiday whose schedule isn't range(...).
    for i, holiday in enumerate(config.border_replacerr.holidays):
        yield f"border_replacerr.holidays[{i}].schedule", holiday.schedule, "range("
    yield "instances.sync_schedule", config.instances.sync_schedule, ""


def _invalid_schedules(config: Any) -> Dict[Tuple[str, str], List[Tuple[str, str]]]:
    """(field, repr(value)) -> [(path, value)] for each schedule in config that never fires."""
    bad: Dict[Tuple[str, str], List[Tuple[str, str]]] = defaultdict(list)
    for path, value, prefix in _config_schedules(config):
        if value is None or value == "":
            continue
        try:
            validate_schedule(value)
            # check_schedule doesn't strip, so a padded schedule would never fire.
            valid = value == value.strip() and value.startswith(prefix)
        except (ValueError, AttributeError):
            valid = False
        if not valid:
            bad[(re.sub(r"\[\d+\]", "[]", path), repr(value))].append((path, str(value)))
    return bad


def new_invalid_schedule(old: Any, new: Any) -> Optional[Tuple[str, str]]:
    """First (path, value) schedule in `new` that would never fire and isn't already in `old`."""
    # Counted per field and typed value, not per index: reordering or keeping a
    # hand-edited bad schedule never blocks an unrelated save; adding one does.
    before = _invalid_schedules(old)
    added = [
        min(locs)
        for key, locs in _invalid_schedules(new).items()
        if len(locs) > len(before.get(key, ()))
    ]
    return min(added) if added else None


def print_schedule_table(logger: Optional[Any], schedule: Dict[str, str]) -> None:
    """Print scheduled modules in a table and list unscheduled ones on a single line."""
    if logger is None:
        return

    scheduled = [
        (name, value)
        for name, value in schedule.items()
        if value not in (None, "", "None")
    ]
    unscheduled = [
        name for name, value in schedule.items() if value in (None, "", "None")
    ]

    if scheduled:
        table_data = [["Module", "Schedule"]] + [
            [name, value] for name, value in scheduled
        ]
        logger.info(create_table(table_data))
    else:
        logger.info("No modules are currently scheduled.")

    if unscheduled:
        logger.info(f"Unscheduled: {', '.join(unscheduled)}")


def _profile_value(profile: Any, key: str, default: Any = None) -> Any:
    if isinstance(profile, dict):
        return profile.get(key, default)
    return getattr(profile, key, default)


def _profile_to_dict(profile: Any) -> Dict[str, Any]:
    if isinstance(profile, dict):
        return dict(profile)
    if hasattr(profile, "model_dump"):
        return profile.model_dump(mode="python")
    if hasattr(profile, "__dict__"):
        return dict(vars(profile))
    return {}


def _upgradinatorr_profile_label(profile: Any, index: int) -> str:
    return (
        _profile_value(profile, "label", "")
        or _profile_value(profile, "instance", "")
        or f"profile_{index + 1}"
    )


def _due_upgradinatorr_profiles(
    profiles: List[Any], log_adapter: Any, now: datetime
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The enabled profiles whose schedule is due at ``now``, as dicts, and labels."""
    due_profiles: List[Dict[str, Any]] = []
    due_labels: List[str] = []
    for index, profile in enumerate(profiles):
        if not _profile_value(profile, "enabled", True):
            continue
        sched = _profile_value(profile, "schedule", "")
        if not sched:
            continue
        label = _upgradinatorr_profile_label(profile, index)
        if check_schedule(f"upgradinatorr:{label}", sched, log_adapter, now):
            due_profiles.append(_profile_to_dict(profile))
            due_labels.append(label)
    return due_profiles, due_labels


class ChubScheduler:
    """Pure scheduling logic - delegates execution to ModuleOrchestrator via job queue"""

    def __init__(
        self, config: Any, logger: Optional[Any], module_orchestrator: Any
    ) -> None:
        self.config = config
        self.logger = logger
        self.module_orchestrator = module_orchestrator
        self.running = False
        self._next_health_check: float = 0.0
        self._health_recheck: int = SCHEDULER_HEALTH_RECHECK_SECONDS

    def start(self) -> None:
        """Start the scheduler loop"""
        if self.logger:
            self.logger.get_adapter("SCHEDULER").info("Starting scheduler loop...")
            log_adapter = self.logger.get_adapter("SCHEDULER")
        else:
            print("[SCHEDULER] Starting scheduler loop...")
            log_adapter = None

        print_schedule_table(log_adapter, self.config.schedule)

        if self.logger:
            self.logger.get_adapter("SCHEDULER").info(
                "Waiting for scheduled modules..."
            )
        else:
            print("[SCHEDULER] Waiting for scheduled modules...")

        self.running = True
        start_time = time.monotonic()

        try:
            while self.running:
                # Live per tick: _tick and main._on_config_changed swap self.config.
                self._tick(self.config.schedule)
                self._system_tick()
                time.sleep(SCHEDULER_POLL_INTERVAL_SECONDS)

                # Periodic uptime log — emit via heartbeat() so the
                # frontend Logs page hides it by default.
                elapsed = int(time.monotonic() - start_time)
                if elapsed % SCHEDULER_UPTIME_LOG_INTERVAL_SECONDS == 0:
                    minutes = elapsed // 60
                    seconds = elapsed % 60
                    if self.logger:
                        self.logger.get_adapter("SCHEDULER").heartbeat(
                            f"Scheduler is alive. Uptime: {minutes}m {seconds}s"
                        )
        except Exception as e:
            import traceback

            if self.logger:
                self.logger.get_adapter("SCHEDULER").error(
                    f"FATAL error in scheduler loop: {e}", exc_info=True
                )
            else:
                print(f"[SCHEDULER] FATAL error: {e}")
            traceback.print_exc()
            raise
        finally:
            if self.logger:
                self.logger.get_adapter("SCHEDULER").info("Scheduler loop ended")
            else:
                print("[SCHEDULER] Scheduler loop ended")

    def stop(self) -> None:
        """Stop the scheduler"""
        self.running = False

    def _tick(self, schedule: Dict[str, str]) -> None:
        """Check for due modules and queue them for execution"""
        now = datetime.now()  # one read per tick; every phase sees the same minute
        minute_now = now.replace(second=0, microsecond=0)
        try:
            # Hard-disabled modules (Modules page) never auto-run.
            from backend.util.config import load_config

            inst_sync_schedule = ""
            try:
                # The watcher that sets self.config starts late, and drops the second of two quick saves.
                self.config = cfg = load_config()
                disabled = set(getattr(cfg.general, "disabled_modules", None) or [])
                inst_sync_schedule = getattr(cfg.instances, "sync_schedule", "") or ""
            except Exception:
                # Fail closed: an empty disabled set would auto-run every module
                # the admin turned off, destructive ones included. Skip the tick.
                if self.logger:
                    self.logger.get_adapter("SCHEDULER").error(
                        "Config unreadable this tick; skipping to avoid running "
                        "disabled modules",
                        exc_info=True,
                    )
                return

            queued_modules = set()
            for name, sched in schedule.items():
                if not sched:
                    continue
                if name in disabled:
                    continue

                # Skip if already running (check via orchestrator)
                status = self.module_orchestrator.get_module_status(name)
                if status["running"]:
                    continue

                # Check if module should run
                log_adapter = (
                    self.logger.get_adapter("scheduler") if self.logger else None
                )
                if check_schedule(name, sched, log_adapter, now):
                    if _fired_this_minute(name, minute_now):
                        continue

                    if self.logger:
                        self.logger.get_adapter("SCHEDULER").info(
                            f"Running scheduled module: {name}"
                        )
                    else:
                        print(f"[SCHEDULER] Running scheduled module: {name}")

                    # Queue module for async execution
                    result = self.module_orchestrator.run_module_async(
                        name, "scheduled"
                    )

                    if not result["success"]:
                        if self.logger:
                            self.logger.get_adapter("SCHEDULER").error(
                                f"Failed to queue module {name}: {result['message']}"
                            )
                        else:
                            print(
                                f"[SCHEDULER] Failed to queue module {name}: {result['message']}"
                            )
                    else:
                        queued_modules.add(name)
                        _mark_fired([name], minute_now)

            self._tick_upgradinatorr_profiles(queued_modules, disabled, now)
            self._tick_schedule_blocks(queued_modules, disabled, now)
            self._tick_media_sync(inst_sync_schedule, now)
            self._tick_due_modules()

        except Exception as e:
            if self.logger:
                self.logger.get_adapter("SCHEDULER").error(
                    f"Exception in tick(): {e}", exc_info=True
                )
            else:
                print(f"[SCHEDULER] Exception in tick(): {e}")
            raise

    def _tick_media_sync(
        self, sync_schedule: str, now: Optional[datetime] = None
    ) -> None:
        """Queue the media_sync job when config.instances.sync_schedule is due."""
        if not sync_schedule:
            return
        now = now or datetime.now()
        minute_now = now.replace(second=0, microsecond=0)
        log_adapter = self.logger.get_adapter("SCHEDULER") if self.logger else None
        try:
            if not check_schedule("media_sync", sync_schedule, log_adapter, now):
                return
            if _fired_this_minute("media_sync", minute_now):
                return
            db = getattr(self.module_orchestrator, "db", None)
            if db is None:
                return
            result = db.worker.enqueue_job(
                "jobs", {"origin": "scheduled"}, job_type="media_sync"
            )
            if result.get("success"):
                _mark_fired(["media_sync"], minute_now)
                if log_adapter:
                    log_adapter.info("Queued media-cache reconciliation (media_sync)")
            elif log_adapter:
                log_adapter.error(
                    f"Failed to queue media_sync: {result.get('message')}"
                )
        except Exception as e:
            if log_adapter:
                log_adapter.error(f"media_sync tick failed: {e}", exc_info=True)

    def _tick_due_modules(self) -> None:
        """Queue each module run an event asked for, once its time has come; it waits for a job of its own."""
        db = getattr(self.module_orchestrator, "db", None)
        if db is None:
            return
        log_adapter = self.logger.get_adapter("SCHEDULER") if self.logger else None
        try:
            for name, origin in db.module_due.due():
                result = self.module_orchestrator.run_module_async(name, origin)
                # A job already there may have other settings, or have read its data before the event
                if result.get("disabled") or (result["success"] and not result.get("deduped")):
                    db.module_due.clear(name)
                else:
                    db.module_due.postpone(name, SCHEDULER_DUE_RETRY_SECONDS)
        except Exception as e:
            if log_adapter:
                log_adapter.error(f"due-module tick failed: {e}", exc_info=True)

    def _tick_upgradinatorr_profiles(
        self,
        queued_modules: set,
        disabled: Optional[set] = None,
        now: Optional[datetime] = None,
    ) -> None:
        """Queue Upgradinatorr profile-specific schedules."""
        if "upgradinatorr" in queued_modules:
            return
        # Same gate as the plain schedule loop: a module hard-disabled on the
        # Modules page must not reach dispatch by any other path.
        if "upgradinatorr" in (disabled or set()):
            return

        upgradinatorr_config = getattr(self.config, "upgradinatorr", None)
        profiles = getattr(upgradinatorr_config, "instances_list", None) or []
        if not profiles:
            return

        log_adapter = self.logger.get_adapter("scheduler") if self.logger else None
        now = now or datetime.now()
        minute_now = now.replace(second=0, microsecond=0)
        # Keyed by module, shared with the plain schedule: index/label keys would
        # change under a mid-minute reorder or rename.
        fired_key = "upgradinatorr"
        if _fired_this_minute(fired_key, minute_now):
            return
        due_profiles, due_labels = _due_upgradinatorr_profiles(
            profiles, log_adapter, now
        )
        if not due_profiles:
            return

        status = self.module_orchestrator.get_module_status("upgradinatorr")
        if status["running"]:
            return

        self._log(
            "info",
            "Running scheduled Upgradinatorr profile(s): " + ", ".join(due_labels),
        )
        result = self.module_orchestrator.run_module_async(
            "upgradinatorr",
            "scheduled:upgradinatorr_profiles",
            overrides={"instances_list": due_profiles},
        )

        if result["success"]:
            _mark_fired([fired_key], minute_now)
        else:
            self._log(
                "error", f"Failed to queue Upgradinatorr profiles: {result['message']}"
            )

    def _log(self, level: str, message: str) -> None:
        """Log ``message`` to SCHEDULER at ``level``, else print it."""
        if self.logger:
            getattr(self.logger.get_adapter("SCHEDULER"), level)(message)
        else:
            print(f"[SCHEDULER] {message}")

    def _tick_schedule_blocks(
        self,
        queued_modules: set,
        disabled: Optional[set] = None,
        now: Optional[datetime] = None,
    ) -> None:
        """Queue module runs from multi-block schedules (config.schedule_blocks).

        Blocks due in the same minute merge their overrides, later wins.
        """
        blocks_by_module = getattr(self.config, "schedule_blocks", None) or {}
        if not blocks_by_module:
            return

        log_adapter = self.logger.get_adapter("scheduler") if self.logger else None
        now = now or datetime.now()
        minute_now = now.replace(second=0, microsecond=0)

        for module_name, blocks in blocks_by_module.items():
            if module_name in queued_modules or not blocks:
                continue
            # Same gate as the plain schedule loop — see _tick.
            if module_name in (disabled or set()):
                continue

            status = self.module_orchestrator.get_module_status(module_name)
            if status["running"]:
                continue
            # Shared with the plain schedule, so either path queues it once a minute.
            fired_key = module_name
            if _fired_this_minute(fired_key, minute_now):
                continue

            merged_overrides: Dict[str, Any] = {}
            due_labels: List[str] = []
            for index, block in enumerate(blocks):
                if not _profile_value(block, "enabled", True):
                    continue
                sched = _profile_value(block, "schedule", "")
                if not sched:
                    continue
                label = _profile_value(block, "label", "") or f"block {index + 1}"
                if check_schedule(f"{module_name}:{label}", sched, log_adapter, now):
                    overrides = _profile_value(block, "overrides", {}) or {}
                    if isinstance(overrides, dict):
                        merged_overrides.update(overrides)
                    due_labels.append(label)

            if not due_labels:
                continue

            if self.logger:
                self.logger.get_adapter("SCHEDULER").info(
                    f"Running scheduled {module_name} block(s): "
                    + ", ".join(due_labels)
                )
            else:
                print(
                    f"[SCHEDULER] Running scheduled {module_name} block(s): "
                    + ", ".join(due_labels)
                )

            result = self.module_orchestrator.run_module_async(
                module_name,
                f"scheduled:blocks:{','.join(due_labels)}",
                overrides=merged_overrides or None,
            )
            if not result["success"]:
                if self.logger:
                    self.logger.get_adapter("SCHEDULER").error(
                        f"Failed to queue {module_name} blocks: {result['message']}"
                    )
                else:
                    print(
                        f"[SCHEDULER] Failed to queue {module_name} blocks: "
                        f"{result['message']}"
                    )
                continue
            _mark_fired([fired_key], minute_now)
            queued_modules.add(module_name)

    def _system_tick(self) -> None:
        """Probe the instances in a thread of its own every 6h, sooner while one is down; its failures are only logged."""
        now = time.monotonic()
        if now < self._next_health_check:
            return
        self._next_health_check = now + SCHEDULER_HEALTH_CHECK_INTERVAL_SECONDS

        def _run() -> None:
            all_healthy = False
            try:
                all_healthy = self._write_health_snapshot()
                self._prune_old_health_snapshots()
            except Exception as e:
                if self.logger:
                    self.logger.get_adapter("SCHEDULER").error(
                        f"System tick error: {e}", exc_info=True
                    )
            self._plan_health_check(all_healthy)

        threading.Thread(target=_run, name="chub-health-snapshot", daemon=True).start()

    def _plan_health_check(self, all_healthy: bool) -> None:
        """While an instance is down, check in 5 min, then after twice as long each time, 6h at most: CHUB can start first."""
        if all_healthy:
            self._health_recheck = SCHEDULER_HEALTH_RECHECK_SECONDS
            return
        self._next_health_check = time.monotonic() + self._health_recheck
        self._health_recheck = min(
            self._health_recheck * 2, SCHEDULER_HEALTH_CHECK_INTERVAL_SECONDS
        )

    def _write_health_snapshot(self) -> bool:
        """Probe every enabled instance and record the answers; whether all are healthy."""
        import time as _t
        from concurrent.futures import ThreadPoolExecutor

        import requests

        from backend.util.config import load_config
        from backend.util.database import ChubDB
        from backend.util.ssrf_guard import is_safe_url

        # Live config, not the __init__ capture — mirrors _tick; a reload
        # otherwise keeps probing removed instances and misses new ones.
        config = load_config()

        now_iso = datetime.now().isoformat()
        rows = []
        probes = []  # (service, name, test_url, headers) for reachable targets
        for service in ("plex", "radarr", "sonarr", "lidarr"):
            instances = getattr(config.instances, service, {})
            for name, details in instances.items():
                url = details.url.rstrip("/") if details.url else ""
                api = details.api or ""
                if not url or not details.enabled:
                    continue
                if service == "plex":
                    test_url = f"{url}/library/sections"
                    headers = {"X-Plex-Token": api} if api else {}
                else:
                    api_ver = arr_api_version(service)
                    test_url = f"{url}/api/{api_ver}/system/status"
                    headers = {"X-Api-Key": api} if api else {}

                safe, reason = is_safe_url(test_url)
                if not safe:
                    rows.append((now_iso, service, name, "blocked", None, None, reason))
                    continue

                probes.append((service, name, test_url, headers))

        # Probe instances concurrently — each requests.get opens its own
        # connection, so this is thread-safe, and one slow/timing-out instance
        # no longer serializes a 3s wait per instance.
        def _probe(probe):
            service, name, test_url, headers = probe
            start = _t.time()
            try:
                resp = requests.get(test_url, headers=headers, timeout=3)
                elapsed = int((_t.time() - start) * 1000)
                return (
                    now_iso,
                    service,
                    name,
                    "healthy" if resp.ok else "unhealthy",
                    resp.status_code,
                    elapsed,
                    None,
                )
            except requests.exceptions.Timeout:
                return (now_iso, service, name, "timeout", None, 3000, None)
            except requests.exceptions.ConnectionError:
                return (now_iso, service, name, "unreachable", None, None, None)
            except Exception as exc:
                # Snapshots reach the dashboard; the log gets the error itself.
                if self.logger:
                    self.logger.get_adapter("SCHEDULER").warning(
                        f"Health probe of {name} raised: {exc}"
                    )
                return (now_iso, service, name, "error", None, None, public_reason(exc))

        if probes:
            with ThreadPoolExecutor(max_workers=min(10, len(probes))) as pool:
                rows.extend(pool.map(_probe, probes))

        if not rows:
            return True
        # Failures propagate to _run's handler, which logs them — a silent
        # drop here left dead instances looking merely un-probed.
        with ChubDB(logger=self.logger, quiet=True) as db:
            db.system_health.record_snapshots(rows)
        return all(status == "healthy" for _at, _service, _name, status, *_rest in rows)

    def _prune_old_health_snapshots(self) -> None:
        from backend.util.database import ChubDB

        cutoff = (
            datetime.now() - timedelta(days=SCHEDULER_HEALTH_RETENTION_DAYS)
        ).isoformat()
        with ChubDB(logger=self.logger, quiet=True) as db:
            db.system_health.prune_snapshots_before(cutoff)
