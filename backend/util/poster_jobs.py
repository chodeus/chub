"""The poster jobs of job_processor: rename and upload."""

from typing import Any, Dict, Optional, Tuple

from backend.util.database import ChubDB
from backend.util.public_error import failure_text


def _process_poster_rename_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """
    Process poster rename job.

    Args:
        payload: Job payload containing media items
        logger: Logger instance
        job_id: Job ID for tracking
        db: Shared database context (unused, kept for call-site compatibility)

    Returns:
        dict: Processing result
    """
    from backend.modules.poster_renamerr import PosterRenamerr

    media_items = payload.get("media_items", [])
    if not media_items:
        return {
            "status": 400,
            "success": False,
            "message": "No media items provided for poster rename",
            "error_code": "MISSING_MEDIA_ITEMS",
        }

    renamer = PosterRenamerr(logger=logger)
    # apply_staging() + post-rename actions (border + plex/kometa upload policy)
    # are handled inside the helper. It notifies only on the actual outcome
    # (poster uploaded / written), so upload retries don't re-notify.
    result = _adhoc_rename_and_post(renamer, media_items, logger, job_id)
    up = result.get("upload_result")
    if result.get("success") and up and not up.get("success"):
        # Fail the job so the worker's backoff retry re-stages (a fresh
        # apply_staging per attempt) and re-uploads; capped at max_attempts.
        _label, message, code = _apply_failure(up)
        return {
            "status": 500,
            "success": False,
            "message": message,
            "error_code": code,
        }
    return result


def _process_upload_posters_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """
    Process poster upload job.

    Args:
        payload: Job payload containing manifest
        logger: Logger instance
        job_id: Job ID for tracking

    Returns:
        dict: Processing result
    """
    from backend.util.upload_posters import PosterUploader

    manifest = payload.get("manifest")
    if not manifest:
        return {
            "status": 400,
            "success": False,
            "message": "No manifest provided for poster upload",
            "error_code": "MISSING_MANIFEST",
        }

    force = bool(payload.get("force", False))
    targeted = bool(payload.get("targeted", False))
    with ChubDB(logger=logger) as db:
        # Targeted (webhook) uploads reuse the cached Plex snapshot to avoid a
        # full library rebuild on every webhook — but only when a snapshot
        # already exists; otherwise fall back to a full refresh so fresh
        # installs still work. (The "wait for Plex to scan the new item/season"
        # retry lives upstream in webhook_processor.wait_for_plex_availability.)
        refresh_plex = True
        if targeted and db.plex.count() > 0:
            refresh_plex = False
            logger.get_adapter("UPLOAD_POSTERS").debug(
                "Targeted upload: reusing cached Plex snapshot (no full refresh)"
            )
        uploader = PosterUploader(
            db=db,
            logger=logger,
            manifest=manifest,
            force=force,
            refresh_plex=refresh_plex,
            verify_skips=targeted,
        )
        result = uploader.run()

    if result.get("success"):
        return {
            "status": 200,
            "success": True,
            "message": "Poster upload completed successfully",
        }
    else:
        return {
            "status": 500,
            "success": False,
            "message": f"Poster upload failed: {result.get('message')}",
            "error_code": "UPLOAD_FAILED",
        }


def _adhoc_rename_and_post(
    renamer, media_items, logger, job_id: int, force_upload: bool = False
) -> Dict[str, Any]:
    """Run the webhook/adhoc rename + post-rename actions under the apply_staging
    context so the plex path's temp staging dir lives across rename → border →
    (synchronous) upload and is cleaned up afterwards. On the kometa path
    apply_staging() is a no-op and files are written to destination_dir.
    """
    with renamer.apply_staging():
        result = renamer.run_poster_rename_adhoc(media_items)
        if result.get("success") and result.get("output"):
            upload_result = _handle_post_rename_actions(
                result, renamer, logger, job_id, force_upload=force_upload
            )
            if upload_result is not None:
                # The rename itself succeeded; each caller decides how a
                # failed upload or apply affects its job result.
                result["upload_result"] = upload_result
    return result


def _handle_post_rename_actions(
    rename_result: Dict[str, Any],
    renamer,
    logger,
    job_id: int,
    force_upload: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Handle notifications and uploads after successful rename.

    Args:
        rename_result: Result from poster rename operation
        renamer: PosterRenamerr instance
        logger: Logger instance
        job_id: Job ID for tracking
        force_upload: When True, queues the upload job with `force=True` so
            the uploader skips its hash-equal short-circuit. Webhook flows
            set this from the *arr instance's `webhook_force_reupload`.

    Returns the synchronous plex-path upload result dict, or a POST_RENAME_FAILED
    result when the border or upload step raised (None on the kometa path when it
    worked, or when no upload ran) so callers can react; see _apply_failure.
    """
    log = logger.get_adapter("POST_RENAME")

    upload_result: Optional[Dict[str, Any]] = None
    output = rename_result.get("output", {})
    landed = False
    try:
        manifest = rename_result.get("manifest", {})

        # Border replacer first, so a notified success reflects the FINISHED
        # poster (border applied), not the intermediate rename.
        if getattr(renamer.config, "run_border_replacerr", False) and manifest:
            renamer.run_border_replacerr(manifest)
            log.info(f"[JOB:{job_id}] Border replacer completed")

        # Strict either/or (PosterRenamerrConfig.apply_method):
        #   - "kometa": files were written to destination_dir; do NOT upload.
        #   - "plex": posters were staged in a temp dir by apply_staging(); they
        #     must be uploaded SYNCHRONOUSLY here (a queued async upload job
        #     would run after the staging dir is cleaned up). The uploader still
        #     gates per-instance on add_posters. Targeted: reuse the cached Plex
        #     snapshot when one exists to avoid a full rebuild per webhook.
        # `landed` records the real OUTCOME so the notification below fires only
        # on success (poster in Plex / written to disk), never on a failed upload
        # — terminal failures are reported by the on-failure error handler.
        apply_method = getattr(renamer.config, "apply_method", "kometa")
        if apply_method != "plex":
            log.info(f"[JOB:{job_id}] apply_method=kometa - no Plex upload")
            landed = True
        elif _check_plex_upload_enabled(renamer.config) and manifest:
            from backend.util.upload_posters import PosterUploader

            with ChubDB(logger=logger) as updb:
                refresh_plex = updb.plex.count() == 0
                upload_result = PosterUploader(
                    db=updb,
                    logger=logger,
                    manifest=manifest,
                    force=force_upload,
                    refresh_plex=refresh_plex,
                    verify_skips=True,
                ).run()
            landed = _upload_landed(upload_result, log, job_id)
        else:
            log.info(
                f"[JOB:{job_id}] Nothing uploaded: Plex upload not enabled or no manifest"
            )
    except Exception as e:
        log.error(f"[JOB:{job_id}] Error in post-rename actions: {e}")
        return {
            "success": False,
            "message": failure_text("Poster apply", e),
            "error_code": "POST_RENAME_FAILED",
        }

    # Notify once, only after the poster landed (Plex upload or kometa write);
    # never on the intermediate rename or a failed/retried upload.
    if landed and any(output.values()):
        try:
            from backend.util.notification import NotificationManager

            manager = NotificationManager(
                renamer.full_config, logger, module_name="poster_renamerr"
            )
            manager.send_notification(output)
            log.info(f"[JOB:{job_id}] Notifications sent")
        except Exception as e:
            # The poster is in place; a lost notification must not fail the job.
            log.warning(f"[JOB:{job_id}] Notification failed: {e}")
    return upload_result


def _upload_landed(result: Optional[Dict[str, Any]], log: Any, job_id: int) -> bool:
    """Whether the posters are in Plex after an upload; logs its outcome."""
    from backend.util.upload_posters import HIDDEN, hidden_only

    if result and not result.get("success"):
        log.warning(f"[JOB:{job_id}] Plex upload failed: {result.get('message')}")
        return False
    libraries = hidden_only(result)
    if libraries:
        log.info(f"[JOB:{job_id}] Nothing uploaded, {HIDDEN}: {libraries}")
        return False
    log.info(f"[JOB:{job_id}] Plex upload completed")
    return True


def _apply_failure(up: Dict[str, Any]) -> Tuple[str, str, str]:
    """(short label, job message, error code) for a failed post-rename result."""
    if up.get("error_code") == "POST_RENAME_FAILED":
        return "poster not applied", up["message"], "POST_RENAME_FAILED"
    return "Plex upload failed", f"Poster upload failed: {up.get('message')}", "UPLOAD_FAILED"


def _instance_force_reupload(instance_info: Dict[str, Any]) -> bool:
    """
    Return the configured `webhook_force_reupload` for a Sonarr/Radarr/Lidarr
    instance identified by `instance_info`. Falls back to False on any
    config-loading or attribute-lookup error so a malformed config can never
    silently force-upload everything.
    """
    try:
        from backend.util.config import load_config

        cfg = load_config()
        bucket = getattr(cfg.instances, instance_info.get("type", ""), None) or {}
        details = bucket.get(instance_info.get("name", ""))
        return bool(getattr(details, "webhook_force_reupload", False))
    except Exception:
        return False


def _check_plex_upload_enabled(config) -> bool:
    """
    Check if any Plex instances have poster upload enabled.

    Args:
        config: Application configuration

    Returns:
        bool: True if upload is enabled for any Plex instance
    """
    try:
        for scope in getattr(config, "plex_scope", []) or []:
            if getattr(scope, "add_posters", False):
                return True
        return False
    except Exception:
        return False
