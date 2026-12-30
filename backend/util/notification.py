import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, Union

import requests

from backend.util.log_redaction import redact
from backend.util.notification_embeds import GREEN
from backend.util.public_error import PublicError, failure_text
from backend.util.rate_limiter import Throttle

# Mirror of config.ALL_MODULES_SENTINEL — a destination whose `modules` list
# contains this reports on every module.
ALL_MODULES_SENTINEL = "__ALL__"

# The colour Settings offers a new destination: notifications_schema.js.
DEFAULT_COLOR = 0xFF7300

# A failing run logs one line at each retry, and a broken service logs many.
ALERT_WINDOW_SECONDS = 3600
ALERTS_PER_MODULE = 5

# Discord takes 10 embeds and 6000 characters a message; the rest is a margin.
MESSAGE_EMBED_LIMIT = 10
MESSAGE_CHAR_LIMIT = 5800

# Shared by every webhook POST: calls start at most once per second, counted on entry as the old decorator did.
_WEBHOOK_THROTTLE = Throttle(rate=1, burst=1)


class NotificationURLBlocked(ValueError, PublicError):
    public = "the URL was refused (private or unresolvable host)"


def _part_color(part: Dict[str, Any], default: Any, dry_run: bool) -> Any:
    """The formatter's own colour for this part, else the destination's; a dry run changed nothing."""
    color = part.get("color")
    return default if color is None or (dry_run and color == GREEN) else color


def _part_title(module_title: str, part: Dict[str, Any]) -> str:
    """The formatter's own embed title, else the module's name, plus any part suffix."""
    return f"{part.get('title') or module_title}{part.get('part', '')}"


def _embed_size(embed: Dict[str, Any]) -> int:
    """The characters Discord counts toward a message's limit."""
    texts = [embed["title"], embed["description"], embed["footer"]["text"]]
    texts += [text for f in embed["fields"] for text in (f.get("name"), f.get("value"))]
    return sum(len(str(text)) for text in texts if text)


def _fits(sent: List[Dict[str, Any]], embed: Dict[str, Any]) -> bool:
    """Whether an embed fits in the message before it, which saves the user a ping."""
    together = [*sent, embed]
    return len(together) <= MESSAGE_EMBED_LIMIT and (
        sum(map(_embed_size, together)) <= MESSAGE_CHAR_LIMIT
    )


@dataclass
class NotifiarrConfig:
    webhook: str
    channel_id: int
    color: Optional[str] = None


@dataclass
class DiscordConfig:
    webhook: str
    bot_name: Optional[str] = None
    color: Optional[str] = None


class NotificationManager:
    def __init__(self, config, logger, module_name="main", format_module_name=None):
        self.config = config
        self.module_config = self._get_module_config(config, module_name)
        self.format_module_name = format_module_name or module_name
        self.logger = logger
        self.module_name = module_name
        self.SEND_HANDLERS = {
            "notifiarr": self.send_notifiarr_notification,
            "discord": self.send_discord_notification,
        }

    @staticmethod
    def _as_dict(value: Any) -> Dict[str, Any]:
        if value is None:
            return {}
        if isinstance(value, dict):
            return value
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="python")
        return {}

    @classmethod
    def _get_module_config(cls, config: Any, module_name: str) -> Any:
        if not isinstance(config, dict) and hasattr(config, module_name):
            return getattr(config, module_name)
        if isinstance(config, dict):
            return config.get(module_name, config)
        return config

    def _iter_destinations(self) -> List[Dict[str, Any]]:
        """All configured destinations as plain dicts."""
        if isinstance(self.config, dict):
            raw_targets = self.config.get("notifications", {})
        else:
            raw_targets = getattr(self.config, "notifications", {})
        targets = self._as_dict(raw_targets)
        dests = targets.get("destinations")
        if isinstance(dests, list):
            return [self._as_dict(d) for d in dests]
        return []

    @staticmethod
    def _dest_matches_module(dest: Dict[str, Any], module_name: str) -> bool:
        mods = dest.get("modules")
        if not isinstance(mods, list):
            return False
        return ALL_MODULES_SENTINEL in mods or module_name in mods

    @staticmethod
    def _event_enabled(dest: Dict[str, Any], event: str) -> bool:
        events = dest.get("events")
        return bool(events.get(event, False)) if isinstance(events, dict) else False

    def _validate_target(
        self, method: str, cfg: Dict[str, Any]
    ) -> Union[str, Dict[str, Any]]:
        """Validate one destination's credentials. Returns a normalized config
        dict, or an ``"Invalid ..."`` string the caller can surface/log."""
        if not isinstance(cfg, dict):
            return f"Invalid config for {method}"
        if method == "discord":
            hook = str(cfg.get("webhook") or "").rstrip("/")
            # Require a real http(s) URL — rejects an empty webhook AND the
            # redacted "********" placeholder (no scheme), so a corrupted config
            # is skipped + logged rather than raising an SSRF error every run.
            if hook.startswith(("http://", "https://")):
                return {
                    "webhook": hook,
                    "bot_name": cfg.get("bot_name") or None,
                    "color": cfg.get("color") or None,
                }
            return "Invalid Discord configuration"
        if method == "notifiarr":
            hook = str(cfg.get("webhook") or "").rstrip("/")
            cid = cfg.get("channel_id")
            # channel_id can arrive as int or str (typed UI input vs hand-edited
            # yaml). Cast defensively — a non-numeric string here would otherwise
            # crash the whole notification dispatch with an unhandled ValueError.
            cid_int: Optional[int] = None
            if cid is not None:
                try:
                    cid_int = int(cid)
                except (TypeError, ValueError):
                    cid_int = None
            if hook.startswith(("http://", "https://")) and cid_int is not None:
                return {
                    "webhook": hook,
                    "channel_id": cid_int,
                    "color": cfg.get("color") or None,
                }
            return "Invalid Notifiarr configuration"
        return f"Invalid - Unknown notification type: {method}"

    def _resolve_targets(
        self, event: str, match_module: str
    ) -> List[Tuple[str, Dict[str, Any]]]:
        """Validated (method, config) pairs for enabled destinations whose
        `events` include ``event`` and whose module list covers
        ``match_module`` (directly or via the ``__ALL__`` sentinel)."""
        resolved: List[Tuple[str, Dict[str, Any]]] = []
        for dest in self._iter_destinations():
            if not dest.get("enabled", True):
                continue
            if not self._event_enabled(dest, event):
                continue
            if not self._dest_matches_module(dest, match_module):
                continue
            method = dest.get("method")
            validated = self._validate_target(method, dest.get("config") or {})
            if isinstance(validated, str):
                self.logger.warning(
                    "[Notification] skipping destination %s: %s",
                    dest.get("id") or dest.get("name") or method,
                    validated,
                )
                continue
            resolved.append((method, validated))
        return resolved

    @staticmethod
    def format_module_title(name: str) -> str:
        return name.replace("_", " ").title()

    @staticmethod
    def extract_error(resp: requests.Response) -> str:
        try:
            data = resp.json()
            return data.get("error", resp.text)
        except ValueError:
            return resp.text

    @staticmethod
    def build_notifiarr_payload(module_title: str, cid: int) -> Dict[str, Any]:
        # Notifiarr Passthrough has no documented field for overriding the
        # Discord bot username — the bot identity is controlled by the user's
        # Custom Bot setup on the Notifiarr side. CHUB's `bot_name` field is
        # therefore a CHUB-side label only for the Notifiarr service.
        return {
            "notification": {"update": False, "name": module_title, "event": "0"},
            "discord": {
                "color": "",
                "ping": {"pingUser": 0, "pingRole": 0},
                "images": {"thumbnail": "", "image": ""},
                "text": {
                    "title": "Test Notification",
                    "icon": "",
                    "content": "This is a test notification.",
                    "description": "This is a test notification.",
                    "fields": [],
                    "footer": "",
                },
                "ids": {"channel": cid},
            },
        }

    @staticmethod
    def build_discord_payload(
        module_title: str,
        data: Any,
        timestamp: str,
        dry_run: bool = False,
        color: Union[int, str] = DEFAULT_COLOR,
        bot_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if isinstance(color, str):
            try:
                color = int(color.lstrip("#"), 16)
            except ValueError:
                color = DEFAULT_COLOR  # malformed colour must not drop the notification
        payloads: List[Dict[str, Any]] = []
        for part in data:
            embed = {
                "title": _part_title(module_title, part),
                "description": part.get("description"),
                "color": _part_color(part, color, dry_run),
                "timestamp": timestamp,
                "fields": part.get("fields", []),
                "footer": {"text": "Powered by: CHUB"},
            }
            if payloads and _fits(payloads[-1]["embeds"], embed):
                payloads[-1]["embeds"].append(embed)
                continue
            payload: Dict[str, Any] = {"embeds": [embed]}
            if dry_run:
                payload["content"] = "__**Dry Run**__"
            payload["username"] = bot_name or "Notification Bot"
            payloads.append(payload)
        return payloads

    @staticmethod
    def safe_post(url: str, payload: Dict[str, Any]) -> requests.Response:
        # Webhook URLs come from admin config, but guard them like every
        # other outbound fetch — a misconfigured URL must not become a probe
        # of link-local/metadata services.
        from backend.util.ssrf_guard import is_safe_url

        # Wait before the SSRF check: a wait after it would widen the DNS-rebinding window before the POST.
        _WEBHOOK_THROTTLE.acquire()
        safe, reason = is_safe_url(url)
        if not safe:
            raise NotificationURLBlocked(
                f"Notification URL blocked by SSRF guard: {reason}"
            )
        # A hung webhook must not stall the whole run: bound every POST.
        return requests.post(url, json=payload, timeout=15)

    # How many times a single message is re-sent after a 429 before giving up.
    _MAX_RATE_LIMIT_RETRIES = 5

    @staticmethod
    def _retry_after_seconds(resp: requests.Response) -> float:
        """Seconds to wait before retrying a 429, taken from Discord's
        authoritative ``retry_after`` JSON field (seconds, float) and falling
        back to the standard ``Retry-After`` header. A small buffer is added and
        the value is clamped so a bogus/global limit can't stall the worker for
        minutes.
        """
        wait: Optional[float] = None
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("retry_after") is not None:
                wait = float(body["retry_after"])
        except Exception:
            wait = None
        if wait is None:
            headers = getattr(resp, "headers", None) or {}
            raw = headers.get("Retry-After") or headers.get("retry-after")
            if raw is not None:
                try:
                    wait = float(raw)
                except (TypeError, ValueError):
                    wait = None
        if wait is None:
            wait = 1.0
        return max(0.0, min(wait, 30.0)) + 0.25

    def send_and_log_response(
        self, label: str, hook: str, payload: Dict[str, Any]
    ) -> Tuple[bool, str]:
        try:
            resp = self.safe_post(hook, payload)
            # Discord/Notifiarr rate-limit (429) responses carry the exact wait
            # in `retry_after`. Honour it and re-send the SAME message instead of
            # dropping it — bulk runs used to lose every rate-limited part and
            # spam the log with 429 errors.
            attempts = 0
            while resp.status_code == 429 and attempts < self._MAX_RATE_LIMIT_RETRIES:
                attempts += 1
                wait = self._retry_after_seconds(resp)
                self.logger.warning(
                    f"[Notification] {label} rate-limited (429); retry "
                    f"{attempts}/{self._MAX_RATE_LIMIT_RETRIES} in {wait:.2f}s"
                )
                time.sleep(wait)
                resp = self.safe_post(hook, payload)
            if resp.status_code not in (200, 204):
                err = self.format_notification_error(resp, label)
                self.logger.error(
                    f"[Notification] ❌ {label} failed ({resp.status_code}): {err}"
                )
                self.logger.debug(f"Failed payload:\n{json.dumps(payload, indent=2)}")
                return False, err
            else:
                self.logger.info(f"[Notification] ✅ {label} notification sent.")
                return True, "Notification sent successfully."
        except Exception as e:
            self.logger.error(
                f"[Notification] {label} send exception: {e}", exc_info=True
            )
            # Callers show this to the browser: never put exc or a traceback in it.
            return False, failure_text(f"{label} send", e)

    def send_notifiarr_notification(
        self,
        auth_data: NotifiarrConfig,
        module_title: str,
        output: Any,
        test: bool = False,
    ) -> Tuple[bool, str]:
        hook = auth_data.webhook.rstrip("/")
        cid = auth_data.channel_id
        payload = self.build_notifiarr_payload(module_title, cid)
        if test:
            resp = self.safe_post(hook, payload)
            success = resp.status_code in (200, 204)
            msg = (
                "Test notification sent via Notifiarr."
                if success
                else f"Notifiarr Test failed ({resp.status_code}): {self.extract_error(resp)}"
            )
            return success, msg

        from backend.util.notification_formatting import message_parts

        dry_run = getattr(self.module_config, "dry_run", False)
        dry = " (dry run)" if dry_run else ""
        parts = message_parts(self.format_module_name, output)
        success = True
        messages: list = []
        for part in parts:
            text = {
                "title": _part_title(module_title, part) + dry,
                "fields": [
                    {"title": f["name"], "text": f["value"], "inline": False}
                    for f in part["fields"]
                ],
            }
            if part.get("description"):
                text["description"] = part["description"]
            pt_payload = {
                "notification": {"update": False, "name": module_title + dry, "event": ""},
                "discord": {
                    "color": "",
                    "ping": {"pingUser": 0, "pingRole": 0},
                    "images": {"thumbnail": "", "image": ""},
                    "text": text,
                    "ids": {"channel": cid},
                },
            }
            color = _part_color(part, auth_data.color or DEFAULT_COLOR, dry_run)
            if isinstance(color, int):
                color = f"{color:06X}"
            elif isinstance(color, str):
                color = color.lstrip("#")
            pt_payload["discord"]["color"] = color
            # Any failed part fails the send, as in send_discord_notification.
            ok, msg = self.send_and_log_response("Notifiarr", hook, pt_payload)
            if not ok:
                success = False
            messages.append(msg)
        if not messages:
            return True, "Notification sent to Notifiarr."
        return success, "; ".join(messages)

    def send_discord_notification(
        self,
        auth_data: DiscordConfig,
        module_title: str,
        output: Any,
        test: bool = False,
    ) -> Tuple[bool, str]:
        from datetime import datetime, timezone

        from backend.util.notification_formatting import message_parts

        hook = auth_data.webhook.rstrip("/")
        bot_name = auth_data.bot_name
        timestamp = datetime.now(timezone.utc).isoformat()
        color = auth_data.color or DEFAULT_COLOR

        if test:
            data = [
                {
                    "fields": [
                        {
                            "name": "Test Notification",
                            "value": "This is a test notification from CHUB.",
                        }
                    ],
                }
            ]
            dry_run = False
        else:
            data = message_parts(self.format_module_name, output)
            dry_run = getattr(self.module_config, "dry_run", False)

        success = True
        messages = []
        for payload in self.build_discord_payload(
            module_title,
            data,
            timestamp,
            dry_run=dry_run,
            color=color,
            bot_name=bot_name,
        ):
            ok, msg = self.send_and_log_response("Discord", hook, payload)
            if not ok:
                success = False
            messages.append(msg)
        return success, "; ".join(messages)

    def _nothing_to_report(self, output: Any) -> bool:
        """Whether the run's whole message only says that nothing happened."""
        from backend.util.notification_formatting import message_parts

        try:
            parts = message_parts(self.format_module_name, output)
        except Exception:
            return False  # the send builds it again, and logs the error
        return bool(parts) and all(part.get("quiet") for part in parts)

    def send_notification(
        self, output: Any, event: str = "success", match_module: Optional[str] = None
    ) -> Dict[str, Any]:
        """Dispatch to every enabled destination that reports on ``match_module``
        (defaults to this manager's module) for the given ``event``
        ("success" | "failure"); a "success" that only says nothing happened goes
        out as "nothing_to_report". Returns a standardized result."""
        results = []
        if event == "success" and self._nothing_to_report(output):
            event = "nothing_to_report"
        module = match_module or self.module_name
        module_title = self.format_module_title(self.module_name)
        for method, data in self._resolve_targets(event, module):
            entry = {"type": method, "ok": False, "message": None, "error": None}
            handler = self.SEND_HANDLERS.get(method)
            try:
                if handler:
                    if method == "notifiarr":
                        cfg = NotifiarrConfig(**data)
                        ok, msg = handler(cfg, module_title, output)
                    elif method == "discord":
                        cfg = DiscordConfig(**data)
                        ok, msg = handler(cfg, module_title, output)
                    else:
                        ok, msg = False, f"Unknown handler for {method}"
                    entry["ok"] = ok
                    entry["message"] = msg
                    if not ok:
                        entry["error"] = msg
                else:
                    entry["error"] = f"Unknown notification target: {method}"
                results.append(entry)
            except Exception as ex:
                entry["error"] = failure_text(f"Sending to {method}", ex)
                results.append(entry)
                self.logger.error(f"Exception for {method}: {ex}", exc_info=True)
        success = any(r.get("ok") for r in results)
        out = {"success": success, "results": results}
        if not success:
            errors = [r.get("error") for r in results if r.get("error")]
            out["error"] = "; ".join(errors)
        return out

    def send_test_to(self, method: str, config: Dict[str, Any]) -> Dict[str, Any]:
        """Send a single test notification for one method + credentials. Used by
        the API test button — bypasses the enabled/event/module filtering."""
        module_title = self.format_module_title(self.module_name)
        entry: Dict[str, Any] = {
            "type": method,
            "ok": False,
            "message": None,
            "error": None,
        }
        validated = self._validate_target(method, config)
        if isinstance(validated, str):
            entry["message"] = validated
            entry["error"] = validated
            return {"success": False, "results": [entry], "error": validated}
        try:
            if method == "notifiarr":
                cfg = NotifiarrConfig(**validated)
                ok, msg = self.send_notifiarr_notification(
                    cfg, module_title, None, test=True
                )
            elif method == "discord":
                cfg = DiscordConfig(**validated)
                ok, msg = self.send_discord_notification(
                    cfg, module_title, None, test=True
                )
            else:
                ok, msg = False, f"Unknown notification target: {method}"
            entry["ok"] = ok
            entry["message"] = msg
            if not ok:
                entry["error"] = msg
        except Exception as ex:
            # method arrives from the request: no line breaks into the log.
            logged = str(method).replace("\r", "").replace("\n", "")
            self.logger.error(
                f"[Notification] testing {logged} raised: {ex}", exc_info=True
            )
            entry["message"] = entry["error"] = failure_text(f"Testing {method}", ex)
        out: Dict[str, Any] = {"success": bool(entry["ok"]), "results": [entry]}
        if not entry["ok"]:
            out["error"] = entry["error"] or entry["message"]
        return out

    def format_notification_error(
        self, source: Any, label: str = "", config: Any = None
    ) -> str:
        if isinstance(source, requests.Response):
            return self.extract_error(source)
        return f"{label} unknown error"


def _record_module(record: logging.LogRecord) -> str:
    """The CHUB module an error belongs to: its file's, else its log's (a helper file logs there)."""
    from backend.modules import MODULES

    return next((name for name in (record.module, record.name) if name in MODULES), record.module)


class _AlertLimit:
    """Lets each error text of a module through once per window, ALERTS_PER_MODULE texts in all."""

    def __init__(self) -> None:
        self._sent: Dict[str, Dict[str, float]] = {}

    @staticmethod
    def _key(text: str) -> str:
        """The text without the object addresses, which differ in a repeat of a library error."""
        return re.sub(r"0x[0-9a-f]+", "", text)

    def forget(self, module: str, text: str) -> None:
        """Take back an admitted alert that reached nobody, so its next repeat is tried."""
        self._sent.get(module, {}).pop(self._key(text), None)

    def admit(self, module: str, text: str) -> int:
        """0 to stay silent, else which of the window's alerts of ``module`` this one is."""
        now, text = time.monotonic(), self._key(text)
        recent = {
            seen: at
            for seen, at in self._sent.get(module, {}).items()
            if now - at < ALERT_WINDOW_SECONDS
        }
        self._sent[module] = recent
        if text in recent or len(recent) >= ALERTS_PER_MODULE:
            return 0
        recent[text] = now
        return len(recent)


class ErrorNotifyHandler(logging.Handler):
    """Sends logged errors as "failure" alerts to the failing module's destinations, within _AlertLimit."""

    # Keeps the log calls of the notification code itself from sending more alerts.
    _reentry = threading.local()

    def __init__(self, config, module_name="main", logger=None):
        super().__init__(level=logging.ERROR)
        self.manager = NotificationManager(
            config, logger, module_name, format_module_name="error_notify"
        )
        self.destinations = self.manager._iter_destinations()
        self.limit = _AlertLimit()

    def emit(self, record):
        """Send an ERROR record to the configured failure destinations."""
        if getattr(ErrorNotifyHandler._reentry, "active", False):
            return
        # The notification dispatch path itself logs at ERROR on failure; ignore
        # records originating from it to avoid feedback loops independent of the
        # thread-local guard (e.g. a different thread reading the same logger).
        if record.name == "chub.notification" or "notification" in (
            getattr(record, "module", "") or ""
        ):
            return
        ErrorNotifyHandler._reentry.active = True
        try:
            msg = record.getMessage().strip()
            if record.exc_info and record.exc_info[1]:
                error = record.exc_info[1]
                if not str(error) or str(error) not in msg:
                    msg += f"\n{type(error).__name__}: {error}"
            if not msg:
                return  # a blank line some modules log after an error
            # The filter that redacts the log's traceback never sees this text.
            msg = redact(msg)
            module = _record_module(record)
            # A failure someone waits for is told each time: see _report_deferred_failure.
            every_time = getattr(record, "alert_every_time", False)
            count = 1 if every_time else self.limit.admit(module, msg)
            if count:
                sent = self.manager.send_notification(
                    {
                        "error_message": msg,
                        "source_module": module,
                        "last": count == ALERTS_PER_MODULE,
                    },
                    event="failure",
                    match_module=module,
                )
                if not sent.get("success"):
                    self.limit.forget(module, msg)
        except Exception as e:
            if self.manager.logger:
                self.manager.logger.error(
                    f"[ErrorNotifyHandler] Failed to send error notification: {e}",
                    exc_info=True,
                )
        finally:
            ErrorNotifyHandler._reentry.active = False


def install_error_notify_handler(config, logger=None) -> Optional[ErrorNotifyHandler]:
    """Attach ErrorNotifyHandler to the root logger if any enabled destination
    reports on failures.

    Returns the handler instance (or None if not installed). Safe to call multiple
    times — subsequent calls are no-ops once a handler is attached.
    """
    root = logging.getLogger()
    for existing in root.handlers:
        if isinstance(existing, ErrorNotifyHandler):
            return existing

    raw = getattr(config, "notifications", None)
    if raw is not None and hasattr(raw, "model_dump"):
        raw = raw.model_dump(mode="python")
    destinations = raw.get("destinations") if isinstance(raw, dict) else None

    has_failure_target = False
    if isinstance(destinations, list):
        for dest in destinations:
            if hasattr(dest, "model_dump"):
                dest = dest.model_dump(mode="python")
            if not isinstance(dest, dict):
                continue
            events = dest.get("events")
            if (
                dest.get("enabled", True)
                and isinstance(events, dict)
                and events.get("failure")
            ):
                has_failure_target = True
                break

    if not has_failure_target:
        return None

    handler = ErrorNotifyHandler(config, module_name="main", logger=logger)
    root.addHandler(handler)
    return handler


def refresh_error_notify_handler(config, logger=None) -> Optional["ErrorNotifyHandler"]:
    """Re-evaluate the handler against current config on reload: drop the old one
    (stale snapshot) and re-install if a failure destination is now configured —
    so changes take effect without a restart."""
    root, old = logging.getLogger(), None
    for existing in list(root.handlers):
        if isinstance(existing, ErrorNotifyHandler):
            root.removeHandler(existing)
            old = existing
    new = install_error_notify_handler(config, logger=logger)
    if old and new and new.destinations == old.destinations:
        new.limit = old.limit  # a changed destination has not had the hour's alerts
    return new
