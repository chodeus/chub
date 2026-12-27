"""The webhook and poster rename jobs of job_processor."""

import threading
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.imported_file import ImportedFile, imported_file
from backend.util.public_error import failure_text
from backend.util.upload_posters import server_errors

# (title, year) of what a job is placing artwork for now; read and changed under _ARTWORK_TURN.
_ARTWORK_TITLES: Set[Tuple[Any, Any]] = set()
_ARTWORK_TURN = threading.Condition()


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
    """Refresh only the *arr item a webhook names, then rename and apply its posters."""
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
                    except Exception:  # best-effort: the failed connection is what gets reported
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

                plex_matches, known = _snapshot_copies(
                    db_context, stored_media, asset_type, webhook_season
                )
                return {
                    "success": True,
                    "media": media,
                    "stored_media": stored_media,
                    "plex_matches": plex_matches,
                    "new_file": imported_file(
                        db_context,
                        webhook_data,
                        stored_media,
                        known,
                        lambda: _season_files(client, media_id, webhook_season),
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

        new_file = process_result["new_file"]
        if new_file and not _places_in_plex(processor.config):
            new_file = None
        # A season import waits for that season in Plex, not just the show: its poster needs a place to land.
        search = {
            "media_title": media["title"],
            "year": media.get("year"),
            "season_number": webhook_season if instance_info["type"] == "sonarr" else None,
            "plex_matches": process_result["plex_matches"],
        }
        in_plex = processor.wait_for_plex_availability(
            **search, is_added_event=is_added_event, new_file=new_file
        )

        # An import names its season: rename only the show's row and that season's.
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
        # Forced: an unchanged poster goes to Plex again, past the uploader's hash check.
        force_upload = _instance_force_reupload(instance_info)
        rename_result = _adhoc_rename_and_post(
            renamer, media_items, logger, job_id, force_upload=force_upload
        )

        if rename_result["success"]:
            log.info(f"[JOB:{job_id}] Webhook processing successful")
            message = _with_notes(
                f"Webhook processed successfully: {media['title']}", rename_result
            )
            up = rename_result.get("upload_result")
            copy_missing = bool(new_file and not in_plex and _has_images(rename_result, renamer.config))
            owed = _owed_to_plex(up, copy_missing)
            if owed:
                # Queue one poster_rename job: failing here would rerun the whole *arr fetch and rename.
                # Never forced: posters already in Plex skip by their recorded hashes.
                label, reason, code = owed
                delay = _upload_retry_seconds(in_plex, is_added_event)
                payload = {"media_items": media_items}
                if copy_missing:
                    payload["new_copy"] = {**search, "new_file": asdict(new_file)}
                queued = _queue_retry(payload, delay, logger, db)
                if not queued.get("success"):
                    log.error(
                        f"[JOB:{job_id}] Failed to enqueue upload retry: "
                        f"{queued.get('message')}"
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
                    f"({reason}); queued a poster_rename retry "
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


def _owed_to_plex(
    up: Optional[Dict[str, Any]], copy_missing: bool
) -> Optional[Tuple[str, str, str]]:
    """(short label, reason, error code) of what a webhook's retry must still place; None when nothing."""
    if up and not up.get("success") and not _no_server(up):
        label, _message, code = _apply_failure(up)
        return label, up.get("message"), code
    if copy_missing:
        return "new copy not found in Plex yet", "the wait ran out", "NEW_COPY_NOT_IN_PLEX"
    return None


def _queue_retry(
    payload: Dict[str, Any], delay: int, logger, db: Optional[ChubDB]
) -> Dict[str, Any]:
    """Queue a poster_rename job ``delay`` seconds from now; enqueue_job's result, which also says why it failed."""
    due = datetime.now(timezone.utc) + timedelta(seconds=delay)
    retry = {"payload": payload, "job_type": "poster_rename", "scheduled_at": due.isoformat()}
    try:
        if db is not None:
            return db.worker.enqueue_job("jobs", **retry) or {}
        with ChubDB(logger=logger, quiet=True) as own_db:
            return own_db.worker.enqueue_job("jobs", **retry) or {}
    except Exception as e:
        return {"success": False, "message": str(e)}


def _has_images(rename_result: Dict[str, Any], config) -> bool:
    """Whether a copy Plex lacks is owed a poster or artwork; a dry run owes nothing."""
    staged = any((rename_result.get("manifest") or {}).values())
    posters = staged and _posters_in_plex(config) and not config.dry_run
    if _no_server(rename_result.get("upload_result")):
        posters = False
    return posters or bool(rename_result.get("artwork"))


def _no_server(up: Optional[Dict[str, Any]]) -> bool:
    """Whether an upload had no Plex server to go to: the settings turn them off."""
    return bool(up) and up.get("error_code") == "NO_ENABLED_INSTANCES"


def _posters_in_plex(posters) -> bool:
    return posters.apply_method == "plex" and _check_plex_upload_enabled(posters)


def _places_in_plex(config) -> bool:
    """Whether a webhook puts posters or artwork in Plex itself, not only in Kometa's folders."""
    posters = config.poster_renamerr
    artwork = posters.run_asset_renamerr and config.asset_renamerr.apply_method == "plex"
    return artwork or _posters_in_plex(posters)


def _copy_arrived(new_copy: Dict[str, Any], logger) -> bool:
    """One look for the copy a webhook's wait did not find."""
    from backend.util.webhook_processor import WebhookProcessor

    search = {**new_copy, "new_file": ImportedFile(**new_copy["new_file"])}
    return WebhookProcessor(logger).wait_for_plex_availability(**search, is_added_event=True)


def _season_files(client: Any, media_id: Any, season: Optional[int]) -> List[Dict[str, Any]]:
    """Sonarr's records of the season's files; none when it cannot say, or for a film."""
    from backend.util.arr import ARRPermanentError

    if season is None:
        return []
    try:
        files = client.get_episode_data(media_id)
    except ARRPermanentError:  # logged; the import's own file is still looked for
        files = None
    return [f for f in files or [] if f.get("seasonNumber") == season]


def _snapshot_copies(
    db: ChubDB, stored_media: Any, asset_type: str, season: Optional[int]
) -> Tuple[list, List[str]]:
    """In the cached snapshot: (title, year, Plex guid) of the item's copies, by guid only, and the ratingKeys of what was imported."""
    from backend.util.plex_index import PlexMediaIndex, _coerce_year

    rows = stored_media if isinstance(stored_media, list) else [stored_media]
    row = next((r for r in rows if r.get("season_number") is None), rows[0])
    part = next((r for r in rows if r.get("season_number") == season), row)
    try:
        index = PlexMediaIndex(db.plex.get_all())
        entries, key = index.resolve(row, media_type=asset_type)
        copies, _key = index.resolve_row(part)
    except Exception:
        return [], []  # best-effort: the wait still searches by the *arr title
    known = [str(e["plex_id"]) for e in copies if e.get("plex_id")]
    # A title hit is only the *arr title again.
    if key == "TITLE":
        return [], known
    found = (
        (e["title"], _coerce_year(e.get("year")), e.get("plex_guid"))
        for e in entries
        if e.get("title")
    )
    return list(dict.fromkeys(found)), known


def _process_media_record(media: dict, asset_type: str) -> list:
    """The database rows of one *arr item: a show's own row plus one per season, else the item alone."""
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
            # The season's own values, not the show's, or a webhook undoes a full sync.
            # Mirrors connector._process_arr_media.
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
    """Upsert one *arr item's rows, not the instance's other items; a row that fails is only logged."""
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
    """Rename and apply the payload's media items; a failed upload fails the job, so the worker retries it."""
    from backend.modules.poster_renamerr import PosterRenamerr

    media_items = payload.get("media_items", [])
    if not media_items:
        return {
            "status": 400,
            "success": False,
            "message": "No media items provided for poster rename",
            "error_code": "MISSING_MEDIA_ITEMS",
        }

    # Looked for before the upload, which then reaches it.
    new_copy = payload.get("new_copy")
    arrived = not new_copy or _copy_arrived(new_copy, logger)
    renamer = PosterRenamerr(logger=logger)
    result = _adhoc_rename_and_post(renamer, media_items, logger, job_id, retry=True)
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
    if result.get("success") and not arrived:
        return {
            "status": 500,
            "success": False,
            "message": (
                f"Plex does not list the new copy of {new_copy['media_title']} yet; "
                "the next Poster Renamerr run places its images"
            ),
            "error_code": "NEW_COPY_NOT_IN_PLEX",
        }
    if result.get("notes"):
        result["message"] = _with_notes(result["message"], result)
    return result


def _with_notes(message: str, result: Dict[str, Any]) -> str:
    """``message`` and, in brackets, what the job could not put in place."""
    return message + "".join(f" ({note})" for note in result.get("notes") or [])


def _adhoc_rename_and_post(
    renamer, media_items, logger, job_id: int, force_upload: bool = False, retry: bool = False
) -> Dict[str, Any]:
    """Rename, border and upload inside one apply_staging(), so the Plex path's temp folder outlives the upload; then the artwork."""
    with renamer.apply_staging():
        result = renamer.run_poster_rename_adhoc(media_items)
        if result.get("success") and result.get("output"):
            upload_result = _handle_post_rename_actions(
                result, renamer, logger, job_id, force_upload=force_upload, retry=retry
            )
            if upload_result is not None:
                # The rename itself succeeded; each caller decides how a
                # failed upload or apply affects its job result.
                result["upload_result"] = upload_result
    if result.get("success"):
        artwork, result["artwork"] = _apply_artwork(renamer.config, media_items, logger, job_id)
        servers = server_errors(result.get("upload_result"))
        result["notes"] = list(dict.fromkeys([*servers, *artwork]))
    return result


@contextmanager
def _artwork_turn(media_items) -> Iterator[None]:
    """One job at a time per title: two imports of one show would each place the same art."""
    titles = {(item.get("title"), item.get("year")) for item in media_items}
    with _ARTWORK_TURN:
        _ARTWORK_TURN.wait_for(lambda: _ARTWORK_TITLES.isdisjoint(titles))
        _ARTWORK_TITLES.update(titles)
    try:
        yield
    finally:
        with _ARTWORK_TURN:
            _ARTWORK_TITLES.difference_update(titles)
            _ARTWORK_TURN.notify_all()


def _apply_artwork(config, media_items, logger, job_id: int) -> Tuple[List[str], int]:
    """Asset Renamerr for these rows when Poster Renamerr chains it: what was not applied, and how many images it has for Plex."""
    if not getattr(config, "run_asset_renamerr", False):
        return [], 0
    log = logger.get_adapter("POST_RENAME")
    try:
        from backend.modules.asset_renamerr import AssetRenamerr

        module = AssetRenamerr(logger=logger)
        with _artwork_turn(media_items), ChubDB(logger=logger) as db:
            output = module.match_and_apply_assets(
                db, media_ids={item["id"] for item in media_items if item.get("id")}
            )
        entries = [e for found in output.values() for e in found]
        if entries:
            module.handle_output(output)
        missed = sum(1 for e in entries if not e["applied"])
        log.info(f"[JOB:{job_id}] Artwork: {len(entries) - missed} of {len(entries)} applied")
    except Exception as e:
        # Never fails the poster's job; the next scheduled run tries the artwork again.
        log.error(f"[JOB:{job_id}] Artwork not applied: {e}", exc_info=True)
        return [failure_text("Artwork", e)], 0
    if any(e["applied"] and not e["dry_run"] for e in entries):
        shown = module.notification(output)
        _notify(module.full_config, logger, "asset_renamerr", shown, log, job_id)
    not_applied = [f"{plural(missed, 'artwork image')} not applied"] if missed else []
    for_plex = 0
    if module.config.apply_method == "plex":
        for_plex = module.unchanged_in_plex + sum(1 for e in entries if not e["dry_run"])
    return [*module.servers_down(), *not_applied], for_plex


def _notify(full_config, logger, module_name: str, output: Any, log: Any, job_id: int) -> None:
    """Send a module's notification; a lost one never fails the job."""
    try:
        from backend.util.notification import NotificationManager

        manager = NotificationManager(full_config, logger, module_name=module_name)
        manager.send_notification(output)
        log.info(f"[JOB:{job_id}] Notifications sent")
    except Exception as e:
        log.warning(f"[JOB:{job_id}] Notification failed: {e}")


def _handle_post_rename_actions(
    rename_result: Dict[str, Any],
    renamer,
    logger,
    job_id: int,
    force_upload: bool = False,
    retry: bool = False,
) -> Optional[Dict[str, Any]]:
    """Border, upload, notify (a ``retry`` only of a poster it uploaded). Returns the upload's result, a POST_RENAME_FAILED one, or None when no upload ran."""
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
            if retry and not (upload_result.get("payload") or {}).get("updated"):
                landed = False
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
        shown = {**output, "server_errors": server_errors(upload_result)}
        _notify(renamer.full_config, logger, "poster_renamerr", shown, log, job_id)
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
    """Whether any Plex instance in the config's plex_scope has add_posters on."""
    try:
        for scope in getattr(config, "plex_scope", []) or []:
            if getattr(scope, "add_posters", False):
                return True
        return False
    except Exception:
        return False
