# util/job_processor.py

import inspect
import json
import threading
import time
from typing import Any, Dict, Optional

from backend.util.database import ChubDB
from backend.util.poster_jobs import (
    _process_poster_rename_job,
    _process_webhook_job,
)
from backend.util.public_error import failure_text, log_failure
from backend.util.run_report import told


# Module-level cancel registry: maps job_id -> threading.Event
# Shared between job processor threads and API cancel endpoint
_cancel_registry: Dict[int, threading.Event] = {}
_cancel_registry_lock = threading.Lock()


# Per-module advisory locks. Enqueue-side dedupe in worker.enqueue_job
# already collapses duplicate module_run jobs by module_name, but this
# is a backstop: anything that bypasses enqueue (webhook handlers
# calling _process_module_run_job directly, future paths we haven't
# anticipated) still gets serialized per module.
_MODULE_LOCKS: Dict[str, threading.Lock] = {}
_MODULE_LOCKS_GUARD = threading.Lock()


def _get_module_lock(module_name: str) -> threading.Lock:
    """Return (creating if needed) the advisory lock for `module_name`."""
    with _MODULE_LOCKS_GUARD:
        lock = _MODULE_LOCKS.get(module_name)
        if lock is None:
            lock = threading.Lock()
            _MODULE_LOCKS[module_name] = lock
        return lock


def register_cancel_event(job_id: int) -> threading.Event:
    """Create and register a cancel event for a job. Returns the event."""
    event = threading.Event()
    with _cancel_registry_lock:
        _cancel_registry[job_id] = event
    return event


def request_cancellation(job_id: int) -> bool:
    """Signal cancellation for a running job. Returns True if the job was found."""
    with _cancel_registry_lock:
        event = _cancel_registry.get(job_id)
    if event is not None:
        event.set()
        return True
    return False


def unregister_cancel_event(job_id: int) -> None:
    """Remove a cancel event after the job finishes."""
    with _cancel_registry_lock:
        _cancel_registry.pop(job_id, None)


# Job types that do a module's work; module_run names its module in the payload.
_JOB_TYPE_MODULE = {
    "webhook": "poster_renamerr",
    "poster_rename": "poster_renamerr",
    "labelarr_bulk_sync": "labelarr",
}


def process_job(job: Dict[str, Any], logger, db: ChubDB = None) -> Dict[str, Any]:
    """
    Route jobs to appropriate handlers.

    Args:
        job: Job data from the database
        logger: Logger instance
        db: Shared database context (optional, creates new if not provided)

    Returns:
        dict: Job processing result
    """
    job_id = job.get("id")
    job_type = job.get("type")
    payload = json.loads(job.get("payload", "{}"))

    log = logger.get_adapter("JOB_PROCESSOR")
    log.debug(f"[JOB:{job_id}] Processing {job_type}")

    start_time = time.time()

    try:
        module_name = (
            payload.get("module_name")
            if job_type == "module_run"
            else _JOB_TYPE_MODULE.get(job_type)
        )
        if module_name and (skipped := _skip_if_disabled(module_name, job_id, log)):
            return skipped
        if job_type == "webhook":
            return _process_webhook_job(payload, logger, job_id, db)
        elif job_type == "poster_rename":
            return _process_poster_rename_job(payload, logger, job_id, db)
        elif job_type == "module_run":
            return _process_module_run_job(payload, logger, job_id, db)
        elif job_type == "media_sync":
            return _process_media_sync_job(payload, logger, job_id, db)
        elif job_type == "cache_refresh":
            return _process_cache_refresh_job(payload, logger, job_id, db)
        elif job_type == "plex_metadata_scan":
            return _process_plex_metadata_scan_job(payload, logger, job_id, db)
        elif job_type == "kometa_assets_scan":
            return _process_kometa_assets_scan_job(payload, logger, job_id, db)
        elif job_type == "labelarr_bulk_sync":
            return _process_labelarr_bulk_sync_job(payload, logger, job_id, db)
        else:
            return {
                "status": 400,
                "success": False,
                "message": f"Unknown job type: {job_type}",
                "error_code": "UNKNOWN_JOB_TYPE",
            }

    except Exception as e:
        log.error(f"[JOB:{job_id}] Error processing {job_type}: {e}", exc_info=True)
        return {
            "status": 500,
            "success": False,
            "message": failure_text("Job", e),
            "error_code": "JOB_EXCEPTION",
        }
    finally:
        duration = time.time() - start_time
        log.debug(f"[JOB:{job_id}] Completed in {duration:.2f}s")


def _skip_if_disabled(module_name: str, job_id: int, log) -> Optional[Dict[str, Any]]:
    """A skip result when the module is switched off, or config can't be read; else None."""
    from backend.util.config import module_is_disabled

    if not module_is_disabled(module_name):
        return None
    log.info(
        f"[JOB:{job_id}] {module_name} is disabled (or config is unreadable) — skipping this job"
    )
    return {
        "status": 200,
        "success": True,
        "disabled": True,
        "message": f"Skipped — {module_name} is disabled",
        "data": {"module": module_name},
    }


def _process_media_sync_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """Background media-cache reconciliation.

    Steps through each configured *arr instance SEQUENTIALLY (Connector already
    syncs one instance at a time), refreshing media_cache, then refreshes Plex
    via the TTL-guarded path (``refresh_plex_cache_if_stale`` — one instance at a
    time, per-library, deduped against a recent walk) rather than a forced full
    walk, then collections + Plex mappings. Logs to General via ``get_adapter``
    on the shared worker logger — this is NOT a module, so it never gets its own
    log file or a Modules-page entry. Stepping sequentially + the gentle Plex
    path keep this pass from spiking resources.
    """
    log = logger.get_adapter("media_sync")
    lock = _get_module_lock("media_sync")
    if not lock.acquire(blocking=False):
        log.info(f"[JOB:{job_id}] media_sync already running; skipping this trigger")
        return {
            "status": 200,
            "success": True,
            "deferred": True,
            "message": "media_sync already in flight",
        }
    try:
        from backend.util.config import load_config
        from backend.util.connector import Connector, build_sync_instance_map
        from backend.util.lidarr_cache_scope import drop_uncached_lidarr
        from backend.util.plex_refresh import refresh_plex_cache_if_stale

        start = time.time()
        cfg = load_config()
        instance_map = build_sync_instance_map(cfg, log)
        log.info("Media-cache reconciliation starting (arr + plex + collections)")

        owns_db = db is None
        db_ctx = db if db is not None else ChubDB(logger=logger)
        if owns_db:
            db_ctx.__enter__()
        try:
            connector = Connector(db=db_ctx, logger=logger, instance_map=instance_map)
            try:
                # Same config as instance_map: a Lidarr it leaves out as unread loses its rows.
                drop_uncached_lidarr(db_ctx, cfg, log)
                arr_results = connector.update_arr_database()
                results, warnings = [*arr_results], []

                # Plex: gentle, TTL-guarded refresh (walks only stale libraries,
                # one instance at a time) — NOT the forced full walk, so a daily
                # cadence can't hammer a large library.
                if instance_map["plex"]:
                    try:
                        results += refresh_plex_cache_if_stale(
                            db_ctx, cfg, logger, instance_map["plex"]
                        )
                    except Exception as exc:
                        log.warning(f"Plex refresh failed: {exc}")
                        warnings.append(failure_text("Plex refresh", exc))

                results += connector.update_collections_database()
                try:
                    connector.update_media_plex_mappings()
                except Exception as exc:
                    log.warning(f"Plex mapping update failed: {exc}")
                    warnings.append(failure_text("Plex mapping update", exc))
            finally:
                connector.connection_manager.close_all_connections()
        finally:
            if owns_db:
                db_ctx.__exit__(None, None, None)

        warnings += [f"{r.instance_name}: {r.error_message}" for r in results if r.error_message]
        succeeded = len([r for r in arr_results if r.success])
        elapsed = time.time() - start
        log.info(
            f"Media-cache reconciliation complete: {succeeded}/{len(arr_results)} "
            f"instances in {elapsed:.1f}s"
        )
        return {
            "status": 200,
            "success": True,
            "message": f"Synced {succeeded}/{len(arr_results)} instances",
            "data": {
                "synced": succeeded,
                "attempted": len(arr_results),
                "warnings": warnings,
            },
        }
    except Exception as e:
        log.error(f"[JOB:{job_id}] media_sync failed: {e}", exc_info=True)
        return {
            "status": 500,
            "success": False,
            "message": failure_text("media_sync", e),
            "error_code": "MEDIA_SYNC_FAILED",
        }
    finally:
        lock.release()


def _run_module_once(module_instance, module_args: dict, log, label: str) -> Any:
    """Call run() once and return its result; unbindable module_args are dropped."""
    if module_args:
        try:
            inspect.signature(module_instance.run).bind(**module_args)
        except TypeError:
            log.warning(
                f"{label}.run() does not accept module_args "
                f"{list(module_args)}; running without"
            )
            module_args = {}
    return module_instance.run(**module_args)


def _record_run_finish(run_state, log, module_name: str, **finish) -> None:
    """record_run_finish that logs a failed write instead of raising it."""
    try:
        run_state.record_run_finish(module_name, **finish)
    except Exception as e:  # a raise would make the job a retryable failure
        log.error(f"Could not save how the {module_name} run ended: {e}")


def _process_module_run_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """
    Process module run job - executes a CHUB module.

    Args:
        payload: Job payload containing module info
        logger: Logger instance
        job_id: Job ID for tracking
        db: Shared database context (creates new if not provided)

    Returns:
        dict: Processing result
    """
    log = logger.get_adapter("MODULE_PROCESSOR")

    module_name = payload.get("module_name")
    origin = payload.get("origin", "job")
    # The immediate flag was intended to potentially adjust behavior (like priority or timeout), but it's not currently used in the job processing logic.
    # immediate = payload.get("immediate", False)

    if not module_name:
        return {
            "status": 400,
            "success": False,
            "message": "No module_name provided for module run",
            "error_code": "MISSING_MODULE_NAME",
        }

    log.info(f"[JOB:{job_id}] Running module {module_name} (origin={origin})")

    module_lock = _get_module_lock(module_name)
    if not module_lock.acquire(blocking=False):
        # Backstop for callers that bypass enqueue dedupe (e.g. webhook
        # handlers invoking us directly). Non-blocking so a worker thread
        # isn't tied up waiting — we surface the skip as success+deferred
        # so the queue doesn't retry.
        log.warning(
            f"[JOB:{job_id}] {module_name} is already running on another worker; "
            "deferring this run."
        )
        return {
            "status": 200,
            "success": True,
            "deferred": True,
            "message": f"Skipped — {module_name} already in flight",
            "data": {"module": module_name, "origin": origin},
        }

    try:
        from backend.modules import MODULES

        if module_name not in MODULES:
            return {
                "status": 400,
                "success": False,
                "message": f"Unknown module: {module_name}",
                "error_code": "UNKNOWN_MODULE",
            }

        module_class = MODULES[module_name]

        # Create a module-specific logger so each module gets its own log file
        from backend.util.config import load_config
        from backend.util.logger import Logger

        try:
            full_config = load_config()
            module_config = getattr(full_config, module_name, None)
            module_log_level = (
                getattr(module_config, "log_level", "INFO") if module_config else "INFO"
            )
            max_logs = getattr(full_config.general, "max_logs", 9)
            module_logger = Logger(
                log_level=module_log_level,
                module_name=module_name,
                max_logs=max_logs,
            )
        except Exception:
            # Fall back to shared logger if module-specific logger fails
            module_logger = logger

        module_instance = module_class(logger=module_logger)
        module_instance.origin = origin

        # Apply payload overrides to the module's config. This is how the API
        # (e.g. the Poster Cleanarr UI) steers a module run without mutating
        # the on-disk config file. Overrides are attribute-level; unknown
        # keys are tolerated so modules can opt in as they gain support.
        overrides = payload.get("overrides")
        if isinstance(overrides, dict):
            for key, value in overrides.items():
                try:
                    setattr(module_instance.config, key, value)
                    # Some modules cache config values on self at __init__ —
                    # mirror the override onto the instance for parity.
                    if hasattr(module_instance, key):
                        setattr(module_instance, key, value)
                except Exception:  # noqa: S112 -- best-effort overrides
                    continue

        # Register cancel event so this job can be cancelled via the API
        cancel_event = register_cancel_event(job_id) if job_id else None
        if cancel_event is not None:
            module_instance.set_cancel_event(cancel_event)

        # Helper function to execute module with database context
        def _execute_module_with_db(db_context):
            # Record run start in database
            db_context.run_state.record_run_start(module_name, run_by=origin)

            # Hand the module a job-progress channel so long-running phases
            # (e.g. poster_renamerr.merge_assets) can update the Jobs page
            # percentage instead of leaving it stuck at 0% until completion.
            module_instance.set_job_context(job_id, db_context)

            # Report initial progress
            if job_id:
                try:
                    db_context.worker.update_progress("jobs", job_id, 0)
                except Exception:  # noqa: S110 -- progress update is non-critical
                    pass

            start_time = time.time()

            # Optional run() kwargs, e.g. sync_gdrive's only_folders + notify.
            module_args = payload.get("module_args") or {}

            try:
                outcome = _run_module_once(
                    module_instance, module_args, log, f"[JOB:{job_id}] {module_name}"
                )

                # Check if cancelled during execution
                if cancel_event and cancel_event.is_set():
                    duration = int(time.time() - start_time)
                    _record_run_finish(
                        db_context.run_state,
                        log,
                        module_name,
                        success=False,
                        status="cancelled",
                        message="Cancelled by user",
                        duration=duration,
                        run_by=origin,
                    )
                    log.info(
                        f"[JOB:{job_id}] Module {module_name} was cancelled after {duration}s"
                    )
                    return {
                        "status": 200,
                        "success": True,
                        "message": f"Module {module_name} was cancelled",
                        "data": {
                            "module": module_name,
                            "duration": duration,
                            "origin": origin,
                            "cancelled": True,
                            **told(module_instance),
                        },
                    }

                duration = int(time.time() - start_time)

                # Report completion progress
                if job_id:
                    try:
                        db_context.worker.update_progress("jobs", job_id, 100)
                    except Exception:
                        pass

                # Record successful completion
                _record_run_finish(
                    db_context.run_state,
                    log,
                    module_name,
                    success=True,
                    status="success",
                    message="Completed successfully",
                    duration=duration,
                    run_by=origin,
                )

                log.info(
                    f"[JOB:{job_id}] Module {module_name} completed successfully in {duration}s"
                )

                return {
                    "status": 200,
                    "success": True,
                    "message": f"Module {module_name} completed successfully",
                    "data": {
                        "module": module_name,
                        "duration": duration,
                        "origin": origin,
                        **told(module_instance),
                        # The run's own counts, for the page that started it
                        **({"result": outcome} if isinstance(outcome, dict) else {}),
                    },
                }

            except Exception as e:
                duration = int(time.time() - start_time)
                # Run states and job results reach the browser; the log gets the error.
                public = failure_text(f"Module {module_name}", e)

                # Record failure
                _record_run_finish(
                    db_context.run_state,
                    log,
                    module_name,
                    success=False,
                    status="error",
                    message=public,
                    duration=duration,
                    run_by=origin,
                )

                log_failure(log, f"[JOB:{job_id}] Module {module_name} failed: {e}", e)

                return {
                    "status": 500,
                    "success": False,
                    "message": public,
                    "error_code": "MODULE_EXECUTION_FAILED",
                    "retryable": getattr(e, "retryable", True),
                    "already_logged": getattr(e, "already_logged", False),
                    "data": {
                        "module": module_name,
                        "duration": duration,
                        "origin": origin,
                        "error": public,
                        **told(module_instance),
                    },
                }

        # Use shared database context or create new one if not provided
        try:
            if db is not None:
                return _execute_module_with_db(db)
            else:
                with ChubDB(logger=logger, quiet=True) as temp_db:
                    return _execute_module_with_db(temp_db)
        finally:
            # Always clean up the cancel event when the job finishes
            if job_id:
                unregister_cancel_event(job_id)

    except Exception as e:
        log.error(f"[JOB:{job_id}] Exception in module run job: {e}", exc_info=True)
        return {
            "status": 500,
            "success": False,
            "message": failure_text("Module run job", e),
            "error_code": "MODULE_JOB_EXCEPTION",
        }
    finally:
        module_lock.release()


def _process_labelarr_bulk_sync_job(
    payload: Dict[str, Any], logger, job_id: int, db: Any = None
) -> Dict[str, Any]:
    """Bulk labelarr sync — one job processes a list of media_cache_ids.

    Single canonical handler for both /labelarr/sync (single item, with
    notify=False from the API layer) and /labelarr/bulk-sync (many items,
    notify=True default). One Discord summary fires at the end when
    notify is True.
    """
    log = logger.get_adapter("LABELARR_BULK")
    log.info(f"[JOB:{job_id}] Starting bulk labelarr sync")

    try:
        from backend.modules.labelarr import Labelarr

        source_instance = payload.get("source_instance")
        media_cache_ids = payload.get("media_cache_ids") or []
        tag_actions = payload.get("tag_actions") or {}
        plex_instance = payload.get("plex_instance")
        dry_run = payload.get("dry_run", False)
        # notify: True (default) sends one aggregate Discord summary at
        # the end of the bulk operation; /labelarr/sync (single-item
        # path) sets this False so single-click UI actions stay silent
        # while still going through the canonical bulk processor.
        notify = payload.get("notify", True)

        if not source_instance or not media_cache_ids:
            return {
                "status": 400,
                "success": False,
                "message": "Missing required parameters: source_instance or media_cache_ids",
                "error_code": "MISSING_PARAMETERS",
            }

        labelarr = Labelarr(logger=logger)
        result = labelarr.labelarr_bulk_sync_adhoc(
            source_instance=source_instance,
            media_cache_ids=media_cache_ids,
            tag_actions=tag_actions,
            plex_instance=plex_instance,
            dry_run=dry_run,
            notify=notify,
        )

        if not result.get("success", True):
            return {
                "status": 500,
                "success": False,
                "message": result.get("message", "Bulk labelarr sync failed"),
                "error_code": result.get("error_code", "LABELARR_BULK_SYNC_FAILED"),
                "data": result.get("data", {}),
            }
        return {
            "status": 200,
            "success": True,
            "message": result.get("message", "Bulk labelarr sync completed"),
            "data": result.get("data", {}),
        }

    except Exception as e:
        log.error(f"[JOB:{job_id}] Bulk labelarr sync failed: {e}", exc_info=True)
        return {
            "status": 500,
            "success": False,
            "message": failure_text("Bulk labelarr sync", e),
            "error_code": "LABELARR_BULK_SYNC_FAILED",
        }


def _process_plex_metadata_scan_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """Warm the Poster Cleanarr scan cache on a worker thread.

    Walks the Plex Metadata tree + PhotoTranscoder cache (a ~140k-file scan on
    large libraries) and stores the result in the in-memory TTL cache that the
    GET /plex-metadata/by-media + /bloat endpoints read. Runs here, off the
    FastAPI event loop, so the scan never blocks the API or trips the client's
    request timeout.
    """
    log = logger.get_adapter("PLEX_METADATA_SCAN")
    plex_path = payload.get("plex_path")
    if not plex_path:
        return {
            "status": 400,
            "success": False,
            "message": "plex_path missing from scan payload",
            "error_code": "PLEX_PATH_UNSET",
        }

    from backend.util.plex_metadata import scan_bundles, scan_transcoder_cache

    log.info(f"[JOB:{job_id}] Scanning Plex metadata at {plex_path}")
    scan = scan_bundles(plex_path, force=True)
    transcoder = scan_transcoder_cache(plex_path, force=True)
    stats = scan["stats"]
    # An unreadable Plex database gives counts of 0 and a reason.
    warnings = [*scan.get("warnings", []), *filter(None, [scan.get("reason")])]
    log.info(
        f"[JOB:{job_id}] Scan complete: {stats['bundle_count']} bundles, "
        f"{stats['variant_count']} variants, {stats['bloat_count']} bloat; "
        f"transcoder {transcoder['count']} files"
    )
    return {
        "status": 200,
        "success": True,
        "message": "Plex metadata scan complete",
        "data": {"stats": stats, "transcoder": transcoder, "warnings": warnings},
    }


def _process_kometa_assets_scan_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """Warm the Kometa stale/orphan scan cache on a worker thread.

    The asset-dir walk + Plex-mapping detection ran on the event loop on every
    Poster Cleanarr page load; this moves it off-loop. Results land in the TTL
    cache read by GET /plex-metadata/kometa-assets-scan.
    """
    log = logger.get_adapter("KOMETA_ASSETS_SCAN")
    from backend.modules.asset_passes import scan_kometa_assets

    log.info(f"[JOB:{job_id}] Scanning Kometa assets")
    with ChubDB(logger=logger) as scan_db:
        result = scan_kometa_assets(scan_db, logger, force=True)
    stats = result["stats"]
    orphans = stats["orphan_count"]
    warnings = [*result["unlisted"], *filter(None, [result["orphan_error"]])]
    log.info(
        f"[JOB:{job_id}] Kometa scan complete: {stats['stale_count']} stale, "
        + ("orphans not scanned" if orphans is None else f"{orphans} orphan")
    )
    return {
        "status": 200,
        "success": True,
        "message": "Kometa assets scan complete",
        "data": {"stats": stats, "warnings": warnings},
    }


def _names_no_instance(payload: Dict[str, Any]) -> bool:
    """True for a cache refresh that names no instance: it takes build_sync_instance_map's."""
    return not payload.get("arr_instances") and not payload.get("plex_instances")


def _cache_refresh_map(
    payload: Dict[str, Any], cfg: Any, left_out: Dict[str, str], log: Any
) -> Dict[str, Any]:
    """instance_map of a cache refresh: the instances it names, less each Lidarr in left_out; with none named, build_sync_instance_map's."""
    from backend.util.connector import build_sync_instance_map

    named = payload.get("arr_instances", [])
    arrs = [name for name in named if name not in left_out]
    plex = payload.get("plex_instances", [])
    if _names_no_instance(payload):
        found = build_sync_instance_map(cfg, log)
        arrs, plex = found["arrs"], list(found["plex"])
    # Expected format: {'arrs': ['Radarr Test'], 'plex': {'plex_1': ['Test Movies']}}
    instance_map: Dict[str, Any] = {}
    if arrs:
        instance_map["arrs"] = arrs
    if plex:
        # No library named: every library of the instance.
        libraries = payload.get("libraries", []) or []
        instance_map["plex"] = {name: libraries for name in plex}
    return instance_map


def _process_cache_refresh_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """
    Process cache refresh job by syncing ARR and Plex databases.

    Args:
        payload: Job payload containing refresh configuration
        logger: Logger instance
        job_id: Job ID for tracking

    Returns:
        dict: Processing result
    """
    log = logger.get_adapter("CACHE_REFRESH")
    log.info(f"[JOB:{job_id}] Starting cache refresh")

    try:
        from backend.util.config import load_config
        from backend.util.connector import Connector
        from backend.util.instance_names import shadowed_instances
        from backend.util.lidarr_cache_scope import drop_uncached_lidarr, uncached_lidarr

        # Extract refresh configuration from payload
        arr_instances = payload.get("arr_instances", [])
        plex_instances = payload.get("plex_instances", [])
        libraries = payload.get("libraries", [])

        # sync_all_databases() always refreshes plex mappings — no opt-out.
        log.info(
            f"[JOB:{job_id}] Refresh config - ARR: {len(arr_instances)}, Plex: {len(plex_instances)}, Libraries: {len(libraries)}"
        )

        cfg = load_config()
        left_out = uncached_lidarr(cfg)
        refused = [
            f"{name}: {left_out[name]}" for name in arr_instances if name in left_out
        ]
        for reason in refused:
            log.warning(f"[JOB:{job_id}] {reason}")
        instance_map = _cache_refresh_map(payload, cfg, left_out, log)
        log.info(f"[JOB:{job_id}] Instances to sync: {instance_map}")
        if refused and not instance_map:
            return {
                "status": 409,
                "success": False,
                "message": " ".join(refused),
                "error_code": "INSTANCE_NOT_CACHED",
                # The same config gives the same answer.
                "retryable": False,
            }

        # Initialize connector with proper instance_map and database
        with ChubDB(logger=logger) as db:
            with Connector(
                db=db, instance_map=instance_map, logger=logger
            ) as connector:
                # Same config as instance_map; a refresh that names instances drops nothing.
                if _names_no_instance(payload):
                    drop_uncached_lidarr(db, cfg, log)
                results = connector.sync_all_databases()

                # Log results
                arr_results = results.get("arr", [])
                plex_results = results.get("plex", [])
                collections_results = results.get("collections", [])
                mapping_results = results.get("mappings", {})

                arr_success = len([r for r in arr_results if r.success])
                plex_success = len([r for r in plex_results if r.success])
                collections_success = len([r for r in collections_results if r.success])

                log.info(
                    f"[JOB:{job_id}] Sync results - ARR: {arr_success}/{len(arr_results)}, Plex: {plex_success}/{len(plex_results)}, Collections: {collections_success}/{len(collections_results)}"
                )

                if isinstance(mapping_results, dict) and "updated" in mapping_results:
                    log.info(
                        f"[JOB:{job_id}] Plex mappings - Updated: {mapping_results['updated']}, No match: {mapping_results['no_match']}"
                    )

                # Determine overall success
                total_attempted = (
                    len(arr_results) + len(plex_results) + len(collections_results)
                )
                total_successful = arr_success + plex_success + collections_success

                # Only a full refresh ends with an empty map: it has not failed.
                nothing_to_sync = not instance_map
                success = nothing_to_sync or (
                    total_successful == total_attempted and total_attempted > 0
                )
                message = f"Cache refresh completed: {total_successful}/{total_attempted} instances successful"
                if nothing_to_sync:
                    reasons = [f"{name}: {why}" for name, why in left_out.items()]
                    reasons += shadowed_instances(cfg.instances)
                    message = " ".join(["Cache refresh: no instance to sync.", *reasons])

                # Convert SyncResult objects to dictionaries for JSON serialization
                serializable_results = {}
                for key, value in results.items():
                    if key == "mappings":
                        serializable_results[key] = value  # Already a dict
                    else:
                        # Convert SyncResult objects to dicts
                        serializable_results[key] = [
                            {
                                "instance_name": r.instance_name,
                                "instance_type": r.instance_type,
                                "success": r.success,
                                "items_processed": r.items_processed,
                                "error_message": r.error_message,
                                "duration": r.duration,
                            }
                            for r in value
                        ]

                return {
                    "status": 200,
                    "success": success,
                    "message": message,
                    "data": {
                        "arr_synced": len(arr_results),
                        "plex_synced": len(plex_results),
                        "collections_synced": len(collections_results),
                        "mappings_updated": (
                            mapping_results.get("updated", 0)
                            if isinstance(mapping_results, dict)
                            else 0
                        ),
                        "results": serializable_results,
                    },
                }

    except Exception as e:
        log.error(f"[JOB:{job_id}] Cache refresh failed: {e}", exc_info=True)
        return {
            "status": 500,
            "success": False,
            "message": failure_text("Cache refresh", e),
            "error_code": "CACHE_REFRESH_FAILED",
        }
