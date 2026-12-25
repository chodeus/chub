"""The webhook and poster rename jobs of job_processor."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from backend.util.database import ChubDB
from backend.util.public_error import failure_text


def _upload_retry_seconds(in_plex: bool, is_added_event: bool) -> int:
    """Delay of a webhook's upload retry: 10 min when an import's Plex wait ran out."""
    return 60 if in_plex or is_added_event else 600


def _arr_media(
    client: Any, instance: Dict[str, Any], media_id: Any
) -> Tuple[Any, str, Optional[Dict[str, Any]]]:
    """The *arr's item and its asset type, or the job's failure in place of the item."""
    from backend.util.arr import ARRPermanentError

    name = instance["name"]
    asset_type = "movie" if instance["type"] == "radarr" else "show"
    fetch = client.get_movie if asset_type == "movie" else client.get_show
    try:
        media = fetch(media_id)
    except ARRPermanentError:  # a 404: gone for good, and no failure to notify
        return (
            None,
            asset_type,
            {
                "success": False,
                "message": f"Media item {media_id} not found in {name}",
                "error_code": "MEDIA_NOT_FOUND",
                "retryable": False,
                "already_logged": True,
            },
        )
    if not media:  # the read failed; its ERROR line names why
        return (
            None,
            asset_type,
            {
                "success": False,
                "message": f"Could not read media item {media_id} from {name}",
                "error_code": "CONNECTION_FAILED",
                "already_logged": True,
            },
        )
    return media, asset_type, None


def _process_webhook_job(
    payload: Dict[str, Any], logger, job_id: int, db: ChubDB = None
) -> Dict[str, Any]:
    """
    Process webhook job by fetching ONLY the specific media item and updating it.

    Args:
        payload: Job payload containing webhook data
        logger: Logger instance
        job_id: Job ID for tracking
        db: Shared database context (creates new if not provided)

    Returns:
        dict: Processing result
    """
    log = logger.get_adapter("WEBHOOK_PROCESSOR")
    log.info(f"[JOB:{job_id}] Starting webhook processing")

    try:
        from backend.modules.poster_renamerr import PosterRenamerr
        from backend.util.arr import create_arr_client
        from backend.util.webhook_processor import WebhookProcessor

        webhook_data = payload.get("webhook_data", {})
        client_info = payload.get("client_info")

        # Validate webhook and get instance info
        processor = WebhookProcessor(logger)
        validation_result = processor._validate_webhook(webhook_data, client_info)
        if validation_result.get("disabled"):
            log.info(f"[JOB:{job_id}] {validation_result['message']}")
            return {**validation_result, "success": True}
        if not validation_result["success"]:
            log.error(
                f"[JOB:{job_id}] Webhook validation failed: {validation_result['message']}"
            )
            return validation_result

        instance_info = validation_result["instance_info"]
        media_id = validation_result["media_id"]
        webhook_season = validation_result.get("season_number")
        # Pre-download adds (SeriesAdd/MovieAdded) have no new file for Plex to
        # scan, so the availability wait shouldn't burn the full retry budget.
        is_added_event = webhook_data.get("eventType", "") in (
            "SeriesAdd",
            "MovieAdded",
        )

        # Helper function to process the media item
        def _process_media_item(db_context):
            arr_logger = logger.get_adapter(
                f"{instance_info['type']}:{instance_info['name']}"
            )

            # Create direct ARR client connection
            client = create_arr_client(
                instance_info["url"], instance_info["api"], arr_logger
            )

            if not client or not client.is_connected():
                # Close the session we just opened; otherwise the socket
                # leaks on every failed-to-connect attempt.
                if client is not None:
                    try:
                        client.session.close()
                    except Exception:
                        pass
                return {
                    "success": False,
                    "message": f"Failed to connect to {instance_info['type']} instance",
                    "error_code": "ARR_CONNECTION_FAILED",
                }

            try:
                # Fetch ONLY the specific media item that triggered the webhook
                media, asset_type, failure = _arr_media(client, instance_info, media_id)
                if failure:
                    return failure
                client.add_profile_names([media])

                log.debug(
                    f"[JOB:{job_id}] Fetched {media['title']} from {instance_info['name']}"
                )

                # Process the single media item for database storage
                processed_media = _process_media_record(media, asset_type)

                # Update only this specific media item in the database
                _update_media_record(
                    db_context, instance_info, asset_type, processed_media, log
                )

                # Get stored media records for poster processing
                stored_media = db_context.media.get_by_title_year_instance(
                    media["title"], media.get("year"), instance_info["name"]
                )

                if not stored_media:
                    return {
                        "success": False,
                        "message": "Failed to retrieve stored media from database",
                        "error_code": "MEDIA_RETRIEVAL_FAILED",
                    }

                return {
                    "success": True,
                    "media": media,
                    "stored_media": stored_media,
                    "plex_matches": _snapshot_plex_matches(
                        db_context, stored_media, asset_type
                    ),
                }

            finally:
                # Clean up the ARR client connection
                if hasattr(client, "session") and client.session:
                    client.session.close()

        # Use shared database context or create new one if not provided
        if db is not None:
            # Use the shared database context
            process_result = _process_media_item(db)
        else:
            # Fallback: create new context if none provided (for backward compatibility)
            with ChubDB(logger=logger, quiet=True) as temp_db:
                process_result = _process_media_item(temp_db)

        if not process_result["success"]:
            return process_result

        media = process_result["media"]
        stored_media = process_result["stored_media"]

        # Wait for the item to appear in Plex before processing posters. For a
        # Sonarr season import, wait for that specific season folder to be
        # scanned (not just the show) so the season poster has somewhere to land.
        in_plex = processor.wait_for_plex_availability(
            media["title"],
            year=media.get("year"),
            season_number=webhook_season if instance_info["type"] == "sonarr" else None,
            is_added_event=is_added_event,
            plex_matches=process_result["plex_matches"],
        )

        # Run poster rename on the stored media. A Sonarr Download event
        # (On File Import / Upgrade / Import Complete) carries the affected
        # season; narrow `media_items` to (show row + matching season row)
        # so the renamer only re-matches what actually changed.
        media_items = stored_media if isinstance(stored_media, list) else [stored_media]
        if webhook_season is not None and instance_info["type"] == "sonarr":
            focused = [
                item
                for item in media_items
                if item.get("season_number") in (None, webhook_season)
            ]
            if focused:
                log.debug(
                    f"[JOB:{job_id}] Narrowed {len(media_items)} stored rows to "
                    f"{len(focused)} for season {webhook_season}"
                )
                media_items = focused

        renamer = PosterRenamerr(logger=logger)
        # Honour `webhook_force_reupload` on the originating *arr instance — when
        # set, the upload bypasses the uploader's hash-equal short-circuit so an
        # unchanged poster still gets re-pushed to Plex. The staging lifecycle
        # for the plex apply path lives inside the helper.
        force_upload = _instance_force_reupload(instance_info)
        rename_result = _adhoc_rename_and_post(
            renamer, media_items, logger, job_id, force_upload=force_upload
        )

        if rename_result["success"]:
            log.info(f"[JOB:{job_id}] Webhook processing successful")
            message = f"Webhook processed successfully: {media['title']}"
            up = rename_result.get("upload_result")
            if (
                up
                and not up.get("success")
                and up.get("error_code") != "NO_ENABLED_INSTANCES"
            ):
                # The rename succeeded but the synchronous plex-path upload
                # didn't. Don't fail the webhook job (the worker would re-run
                # the whole arr fetch + rename per attempt); enqueue ONE
                # delayed poster_rename job scoped to these items — it
                # re-stages and re-uploads only what's still missing, and the
                # worker's backoff covers repeat failures. Never forced:
                # already-covered posters skip via their recorded hashes.
                label, _message, code = _apply_failure(up)
                delay = _upload_retry_seconds(in_plex, is_added_event)
                retry = {
                    "payload": {"media_items": media_items},
                    "job_type": "poster_rename",
                    "scheduled_at": (
                        datetime.now(timezone.utc) + timedelta(seconds=delay)
                    ).isoformat(),
                }
                try:
                    if db is not None:
                        queued = db.worker.enqueue_job("jobs", **retry)
                    else:
                        with ChubDB(logger=logger, quiet=True) as tdb:
                            queued = tdb.worker.enqueue_job("jobs", **retry)
                except Exception as e:
                    queued = {"success": False, "message": str(e)}
                # enqueue_job reports a locked or broken jobs table in its result, not by raising.
                if not (queued or {}).get("success"):
                    log.error(
                        f"[JOB:{job_id}] Failed to enqueue upload retry: "
                        f"{(queued or {}).get('message')}"
                    )
                    # Nothing else will retry it: fail so the worker reruns this webhook.
                    return {
                        "success": False,
                        "message": (
                            f"Webhook for {media['title']} failed: {label}, "
                            "and its retry could not be queued"
                        ),
                        "error_code": code,
                    }
                log.warning(
                    f"[JOB:{job_id}] {label} "
                    f"({up.get('message')}); queued a poster_rename retry "
                    f"in {delay // 60} min"
                )
                message += f" ({label}; retry queued)"
            return {
                "success": True,
                "message": message,
                "data": {"media": media, "rename_result": rename_result},
            }
        else:
            log.error(
                f"[JOB:{job_id}] Poster rename failed: {rename_result.get('message')}"
            )
            return {
                "success": False,
                "message": f"Poster rename failed: {rename_result.get('message')}",
                "error_code": "POSTER_RENAME_FAILED",
            }

    except Exception as e:
        log.error(
            f"[JOB:{job_id}] Exception during webhook processing: {e}", exc_info=True
        )
        return {
            "success": False,
            "message": failure_text("Webhook processing", e),
            "error_code": "WEBHOOK_PROCESSING_EXCEPTION",
        }


def _snapshot_plex_matches(db: ChubDB, stored_media: Any, asset_type: str) -> list:
    """(title, year) of the Plex items this item matches in the cached snapshot, by guid only."""
    from backend.util.plex_index import PlexMediaIndex, _coerce_year

    rows = stored_media if isinstance(stored_media, list) else [stored_media]
    row = next((r for r in rows if r.get("season_number") is None), rows[0])
    try:
        entries, key = PlexMediaIndex(db.plex.get_all()).resolve(
            row, media_type=asset_type
        )
    except Exception:
        return []  # best-effort: the wait still searches by the *arr title
    # A title hit is only the *arr title again.
    if key == "TITLE":
        return []
    return list(
        dict.fromkeys(
            (e["title"], _coerce_year(e.get("year"))) for e in entries if e.get("title")
        )
    )


def _process_media_record(media: dict, asset_type: str) -> list:
    """
    Process a single media item into the format expected by the database.
    This replaces the heavy connector logic for single-item processing.

    Args:
        media: Single media item from ARR API
        asset_type: 'movie' or 'show'

    Returns:
        list: Processed media items ready for database storage
    """
    processed_items = []

    if asset_type == "show":
        # For shows, create entries for the main show and each season
        # Main show entry (no season)
        show_entry = dict(media)
        show_entry["season_number"] = None
        processed_items.append(show_entry)

        # Individual season entries
        for season in media.get("seasons", []):
            season_entry = dict(media)
            season_entry["season_number"] = season.get("season_number")
            # Override the inherited show-level has_content + monitored with each
            # season's own values (mirrors connector._process_arr_media). Without
            # this, a webhook upsert clobbers a correct full sync: an unaired
            # season with no files would inherit the show's any-season-has-files
            # rollup (has_content=True) and a per-season unmonitored flag would be
            # lost — re-flagging it as in-library / release-ready.
            season_entry["has_content"] = (season.get("season_has_episodes") or 0) > 0
            if season.get("monitored") is not None:
                season_entry["monitored"] = season.get("monitored")
            processed_items.append(season_entry)
    else:
        # For movies, just add the single item
        processed_items.append(media)

    return processed_items


def _update_media_record(
    db: ChubDB, instance_info: dict, asset_type: str, processed_media: list, logger
) -> None:
    """
    Update only the specific media records for the webhook item.
    This prevents affecting other media in the instance.

    Args:
        db: Database connection
        instance_info: ARR instance information
        asset_type: 'movie' or 'show'
        processed_media: List of processed media items to update
        logger: Logger instance
    """
    instance_name = instance_info["name"]
    # Lowercase service type — stored as media_cache.source, which must match
    # sync_state.scope / /instances/types (upsert normalizes too, belt-and-braces).
    instance_type = instance_info["type"].lower()

    for item in processed_media:
        try:
            # Use upsert to add or update the individual record
            db.media.upsert(item, asset_type, instance_type, instance_name)

            # Log the action
            season = item.get("season_number")
            season_str = f" Season: {season}," if season is not None else ""
            logger.info(
                f"[ADD] Title: {item.get('title')} ({item.get('year')}) ({asset_type}),{season_str} from {instance_name}"
            )

        except Exception as e:
            logger.error(
                f"Failed to update media record for {item.get('title')}: {e}",
                exc_info=True,
            )

    logger.debug(
        f"[SYNC] Media cache for {instance_name} ({asset_type}) synchronized. {len(processed_media)} items present."
    )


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
    # A failed upload sends no notification, so its retry doesn't repeat one.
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


def _adhoc_rename_and_post(
    renamer, media_items, logger, job_id: int, force_upload: bool = False
) -> Dict[str, Any]:
    """Rename, then border and upload, inside one apply_staging() so the Plex path's temp folder outlives the upload."""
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
        force_upload: Passes `force=True` to the uploader, which then skips its
            hash-equal short-circuit; a webhook sets it from `webhook_force_reupload`.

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

        # "plex" must upload here, not in a queued job: apply_staging() deletes the staged files on exit.
        # `landed` gates the notification below: a failed upload must not send one.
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

    # The one notification, after the last step; a failed upload sends none.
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
    """The *arr instance's `webhook_force_reupload`; False when the config can't be read, so nothing is forced."""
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
