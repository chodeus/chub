"""The webhook and poster rename jobs of job_processor."""

import threading
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from backend.util.constants import plural
from backend.util.database import ChubDB
from backend.util.imported_file import ImportedFile, imported_file
from backend.util.plex_identity import row_ids
from backend.util.public_error import failure_text
from backend.util.upload_posters import server_errors, upload_enabled_instances

Episode = Tuple[Any, Any]  # season, episode, as Sonarr gives them

# (title, year) of what a job is placing artwork for now; read and changed under _ARTWORK_TURN.
_ARTWORK_TITLES: Set[Tuple[Any, Any]] = set()
_ARTWORK_TURN = threading.Condition()

# The asset type of each *arr's item, and the client's call that reads one.
_ARR_ITEMS = {
    "radarr": ("movie", "get_movie"),
    "sonarr": ("show", "get_show"),
    "lidarr": ("artist", "get_artist"),
}


def _upload_retry_seconds(in_plex: bool, is_added_event: bool) -> int:
    """Delay of a webhook's upload retry: 10 min when an import's Plex wait ran out."""
    return 60 if in_plex or is_added_event else 600


def _arr_media(
    client: Any, instance: Dict[str, Any], media_id: Any
) -> Tuple[Any, str, Optional[Dict[str, Any]]]:
    """The *arr's item and its asset type, or the job's failure in place of the item."""
    from backend.util.arr import ARRPermanentError

    name = instance["name"]
    asset_type, read = _ARR_ITEMS[instance["type"]]
    try:
        media = getattr(client, read)(media_id)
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
        # Pre-download adds (SeriesAdd/MovieAdded/ArtistAdd) have no new file for Plex
        # to scan, so the availability wait shouldn't burn the full retry budget.
        is_added_event = webhook_data.get("eventType", "") in (
            "SeriesAdd",
            "MovieAdded",
            "ArtistAdd",
        )

        servers = _image_servers(processor.config, instance_info["type"] == "lidarr")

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

                # Update only this specific media item in the database
                album_id = (webhook_data.get("album") or {}).get("id")
                stored_media, media, asset_type = _store_item(
                    db_context, instance_info, media, asset_type, album_id, log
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
                find_file = partial(
                    imported_file,
                    webhook_data=webhook_data,
                    rows=stored_media,
                    known=known,
                    servers=servers,
                    season_files=partial(_season_files, instance_info, media_id, webhook_season, arr_logger),
                )
                return {
                    "success": True,
                    "media": media,
                    "asset_type": asset_type,
                    "stored_media": stored_media,
                    "plex_matches": plex_matches,
                    "find_file": find_file,
                    "new_file": find_file(db_context),
                }

            finally:
                # Clean up the ARR client connection
                if hasattr(client, "session") and client.session:
                    client.session.close()

        with _open_db(db, logger) as open_db:
            process_result = _process_media_item(open_db)

        if not process_result["success"]:
            return process_result

        media = process_result["media"]
        stored_media = process_result["stored_media"]

        # A season import waits for that season in Plex, not just the show: its poster needs a place to land.
        search = {
            "media_title": media["title"],
            "year": media.get("year"),
            "season_number": webhook_season if instance_info["type"] == "sonarr" else None,
            "plex_matches": process_result["plex_matches"],
            "ids": row_ids(media),
            "kind": process_result["asset_type"],
            "artist": media.get("parent_title"),
            "servers": servers or None,
        }
        in_plex, new_file = _wait_for_import(
            processor, search, process_result, is_added_event, db, logger
        )
        # Before the upload: a server that lists the import during it may be past its turn.
        look = servers and not is_added_event
        behind = processor.servers_behind(**search, new_file=new_file) if look else []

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
            imported = _numbers(webhook_data.get("episodes"))
            has_images = _has_images(rename_result, renamer.config, imported)
            on_disk = partial(_season_episodes, instance_info, media_id, webhook_season, log)
            late = _behind_on_cards(rename_result, webhook_season, imported, on_disk)
            late |= _unlisted_music(rename_result, is_added_event)
            copy_missing = bool(new_file and not in_plex and has_images)
            owed = _owed_to_plex(up, copy_missing)
            if owed:
                # Queue one poster_rename job: failing here would rerun the whole *arr fetch and rename.
                # Never forced: posters already in Plex skip by their recorded hashes.
                label, reason, code = owed
                delay = _upload_retry_seconds(in_plex, is_added_event)
                file = asdict(new_file) if new_file else None
                payload = {"media_items": media_items, "search": {**search, "new_file": file}}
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
            else:
                late.update(behind if has_images else [])
                _look_again_later(sorted(late), media_items, log, logger, db)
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


def _wait_for_import(
    processor, search: Dict[str, Any], found: Dict[str, Any], added: bool, db: Optional[ChubDB], logger
) -> Tuple[bool, Optional[ImportedFile]]:
    """Whether Plex has the import, and the file that had to be listed for it, if a certain one."""
    new_file = found["new_file"]
    in_plex = processor.wait_for_plex_availability(**search, is_added_event=added, new_file=new_file)
    if in_plex and not new_file:
        # Another instance may have imported the title during the wait: Plex can list that copy only.
        with _open_db(db, logger) as open_db:
            new_file = found["find_file"](open_db)
        if new_file:
            in_plex = processor.wait_for_plex_availability(**search, new_file=new_file)
    return in_plex, new_file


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


def _numbers(episodes: Optional[List[Dict[str, Any]]]) -> Set[Episode]:
    """(season, episode) of each of Sonarr's episode records."""
    return {(e.get("seasonNumber"), e.get("episodeNumber")) for e in episodes or []}


def _behind_on_cards(
    rename_result: Dict[str, Any], season: Optional[int], imported: Set[Episode], on_disk: Callable[[], Set[Episode]]
) -> Set[str]:
    """Each server that lacks an episode of the season with a card: any on disk, as one job can stand for several imports."""
    unlisted = [card for card in rename_result.pop("cards_unlisted", []) if card[1] == season]
    have = imported | on_disk() if unlisted else imported
    return {server for server, *episode in unlisted if tuple(episode) in have}


def _unlisted_music(rename_result: Dict[str, Any], is_added_event: bool) -> Set[str]:
    """Each server that does not list the import's music yet; an added event has no files for Plex to scan."""
    unlisted = set(rename_result.pop("music_unlisted", ()))
    return set() if is_added_event else unlisted


def _season_episodes(instance: Dict[str, Any], media_id: Any, season: int, logger) -> Set[Episode]:
    """The season's episodes Sonarr has a file for; none when it cannot say."""
    from backend.util.arr import ARRPermanentError, create_arr_client

    client = create_arr_client(instance["url"], instance["api"], logger)
    if not client:
        return set()
    with closing(client.session):
        try:
            episodes = client.get_episode_data_by_season(media_id, season)
        except ARRPermanentError:  # logged; the next scheduled run places the cards
            episodes = None
    return _numbers([e for e in episodes or [] if e.get("hasFile")])


def _look_again_later(behind: List[str], media_items: list, log, logger, db: Optional[ChubDB]) -> None:
    """One more upload in 10 min for the servers the import was not seen on, no failure when they still lack it: they may never get it."""
    if not behind:
        return
    log.info(f"Import not seen on {', '.join(behind)}, uploading again in 10 min")
    queued = _queue_retry({"media_items": media_items}, 600, logger, db)
    if not queued.get("success"):
        log.warning(f"Could not queue that upload: {queued.get('message')}")


@contextmanager
def _open_db(db: Optional[ChubDB], logger) -> Iterator[ChubDB]:
    """The worker's database when there is one, else its own."""
    if db is not None:
        yield db
        return
    with ChubDB(logger=logger, quiet=True) as own_db:
        yield own_db


def _queue_retry(
    payload: Dict[str, Any], delay: int, logger, db: Optional[ChubDB]
) -> Dict[str, Any]:
    """Queue a poster_rename job ``delay`` seconds from now; enqueue_job's result, which also says why it failed."""
    due = datetime.now(timezone.utc) + timedelta(seconds=delay)
    retry = {"payload": payload, "job_type": "poster_rename", "scheduled_at": due.isoformat()}
    try:
        with _open_db(db, logger) as open_db:
            return open_db.worker.enqueue_job("jobs", **retry) or {}
    except Exception as e:
        return {"success": False, "message": str(e)}


def _has_images(rename_result: Dict[str, Any], config, imported: Set[Episode]) -> bool:
    """Whether a copy Plex lacks is owed a poster, artwork or the card of an imported episode; a dry run owes nothing."""
    staged = any((rename_result.get("manifest") or {}).values())
    staged = staged or not imported.isdisjoint(rename_result.pop("cards_wanted", ()))
    posters = staged and _posters_in_plex(config) and not config.dry_run
    if _no_server(rename_result.get("upload_result")):
        posters = False
    return posters or bool(rename_result.get("artwork"))


def _no_server(up: Optional[Dict[str, Any]]) -> bool:
    """Whether an upload had no Plex server to go to: the settings turn them off."""
    return bool(up) and up.get("error_code") == "NO_ENABLED_INSTANCES"


def _posters_in_plex(posters) -> bool:
    return posters.apply_method == "plex" and _check_plex_upload_enabled(posters)


def _image_servers(config, is_music: bool = False) -> List[str]:
    """The Plex servers a webhook puts posters or artwork on; none when all goes to Kometa's folders."""
    posters, artwork = config.poster_renamerr, config.asset_renamerr
    placing = [posters, artwork] if posters.run_asset_renamerr else [posters]
    to_plex = [module for module in placing if module.apply_method == "plex"]
    if is_music and posters.asks_online():
        to_plex.append(posters)  # online pictures go to Plex whatever the method
    found = {
        name
        for module in to_plex
        for name in upload_enabled_instances(module.plex_scope, config.instances.plex)
    }
    return sorted(found)


def _look_for_import(search: Dict[str, Any], logger) -> Tuple[bool, List[str]]:
    """One look for a webhook's import: False when no server lists the new copy it had to find, and the servers it was not seen on."""
    from backend.util.webhook_processor import WebhookProcessor

    processor = WebhookProcessor(logger)
    new_file = ImportedFile(**search["new_file"]) if search["new_file"] else None
    # The settings can change before a retry.
    search = {**search, "new_file": new_file, "servers": _image_servers(processor.config)}
    arrived = processor.wait_for_plex_availability(**search, is_added_event=True)
    return arrived or not new_file, processor.servers_behind(**search)


def _season_files(instance: Dict[str, Any], media_id: Any, season: Optional[int], logger) -> List[Dict[str, Any]]:
    """Sonarr's records of the season's files; none when it cannot say, or for a film."""
    from backend.util.arr import ARRPermanentError, create_arr_client

    client = None if season is None else create_arr_client(instance["url"], instance["api"], logger)
    if not client:
        return []
    with closing(client.session):
        try:
            files = client.get_episode_data(media_id)
        except ARRPermanentError:  # logged; the import's own file is still looked for
            files = None
    return [f for f in files or [] if f.get("seasonNumber") == season]


def _snapshot_copies(
    db: ChubDB, stored_media: Any, asset_type: str, season: Optional[int]
) -> Tuple[list, Dict[str, List[str]]]:
    """In the cached snapshot: (title, year, Plex guid) of the item's copies, by guid only, and each server's ratingKeys of what was imported."""
    from backend.util.plex_index import PlexMediaIndex, _coerce_year

    copies: Dict[Tuple[Any, Any, Any], None] = {}
    known: Dict[str, List[str]] = {}
    rows = stored_media if isinstance(stored_media, list) else [stored_media]
    row = next((r for r in rows if r.get("season_number") is None), rows[0])
    part = next((r for r in rows if r.get("season_number") == season), row)
    try:
        servers: Dict[str, List[dict]] = {}
        for entry in db.plex.get_all():
            servers.setdefault(entry["instance_name"], []).append(entry)
        # One index each: a server may have the item only by a weaker key than another's.
        for server, snapshot in servers.items():
            index = PlexMediaIndex(snapshot)
            imported, _key = index.resolve_row(part)
            known[server] = [str(e["plex_id"]) for e in imported if e.get("plex_id")]
            entries, key = index.resolve(row, media_type=asset_type)
            for e in entries:
                # A title hit is only the *arr title again.
                if key != "TITLE" and e.get("title"):
                    copies[(e["title"], _coerce_year(e.get("year")), e.get("plex_guid"))] = None
    except Exception:
        return [], {}  # best-effort: the wait still searches by the *arr title
    return list(copies), known


def _store_item(
    db: ChubDB, instance: dict, media: dict, asset_type: str, album_id: Any, logger
) -> Tuple[List[dict], dict, str]:
    """Store one *arr item; its rows as stored, then the item Plex must list, for music that of the import, and its asset type."""
    from backend.util.music_import import music_rows, stored_music

    if asset_type != "artist":
        rows = _process_media_record(media, asset_type)
        _update_media_record(db, instance, asset_type, rows, logger)
        stored = db.media.get_by_title_year_instance(
            media["title"], media.get("year"), instance["name"]
        )
        return stored, media, asset_type
    rows = music_rows(media, album_id)
    _update_media_record(db, instance, asset_type, rows, logger)
    stored = stored_music(db, rows, instance["name"])
    first = stored[0] if stored else media
    return stored, first, first.get("asset_type") or asset_type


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
            kind = item.get("asset_type") or asset_type  # an album comes with its artist
            db.media.upsert(item, kind, instance_type, instance_name)

            # Log the action
            season = item.get("season_number")
            season_str = f" Season: {season}," if season is not None else ""
            logger.info(
                f"[ADD] Title: {item.get('title')} ({item.get('year')}) ({kind}),{season_str} from {instance_name}"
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
    search = payload.get("search")
    arrived, behind = _look_for_import(search, logger) if search else (True, [])
    renamer = PosterRenamerr(logger=logger)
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
    if result.get("success") and not arrived:
        return {
            "status": 500,
            "success": False,
            "message": (
                f"Plex does not list the new copy of {search['media_title']} yet; "
                "the next Poster Renamerr run places its images"
            ),
            "error_code": "NEW_COPY_NOT_IN_PLEX",
        }
    if result.get("success"):
        if search:  # else this is that later look
            behind = sorted({*behind, *result.get("music_unlisted", ())})
        _look_again_later(behind, media_items, logger.get_adapter("POST_RENAME"), logger, db)
    if result.get("notes"):
        result["message"] = _with_notes(result["message"], result)
    return result


def _with_notes(message: str, result: Dict[str, Any]) -> str:
    """``message`` and, in brackets, what the job could not put in place."""
    return message + "".join(f" ({note})" for note in result.get("notes") or [])


def _adhoc_rename_and_post(
    renamer, media_items, logger, job_id: int, force_upload: bool = False
) -> Dict[str, Any]:
    """Rename, border and upload inside one apply_staging(), so the Plex path's temp folder outlives the upload; then the artwork."""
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
    if result.get("success"):
        artwork, result["artwork"] = _apply_artwork(renamer.config, media_items, logger, job_id)
        servers = server_errors(result.get("upload_result"))
        cards = result.get("notes") or []
        result["notes"] = list(dict.fromkeys([*servers, *cards, *artwork]))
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
) -> Optional[Dict[str, Any]]:
    """Border, upload, notify. Returns the upload's result, a POST_RENAME_FAILED one, or None when no upload ran."""
    from backend.modules.run_pass import add_placed, written_posters

    log = logger.get_adapter("POST_RENAME")

    upload_result: Optional[Dict[str, Any]] = None
    told: Dict[str, List[dict]] = {}  # the new posters, for the notification below
    bordered: Dict[str, Any] = {}
    try:
        manifest = rename_result.get("manifest", {})

        # Border replacer first, so a notified success reflects the FINISHED
        # poster (border applied), not the intermediate rename.
        if getattr(renamer.config, "run_border_replacerr", False) and manifest:
            bordered = renamer.run_border_replacerr(manifest) or {}
            log.info(f"[JOB:{job_id}] Border replacer completed")

        # "plex" must upload here, not in a queued job: apply_staging() deletes the staged files on exit.
        apply_method = getattr(renamer.config, "apply_method", "kometa")
        if apply_method != "plex":
            log.info(f"[JOB:{job_id}] apply_method=kometa - no poster files go to Plex")
            for kind, rows in written_posters(rename_result.get("output", {}), bordered).items():
                told[kind] = [row for row in rows if row.get("new", True)]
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
            _log_upload(upload_result, log, job_id)
            # Not the staged rows: Plex may have those already, or have refused them.
            told = renamer._build_plex_notify_output(upload_result)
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

    # The one notification, after the last step. A failed upload alone fails the job, which tells it.
    placed = rename_result.get("placed") or []
    # An upload counts these itself: a border that failed leaves no staged file.
    unwritten = 0 if upload_result else bordered.get("failed", 0)
    if placed or unwritten or any(told.values()):
        shown = add_placed(told, placed)
        shown["server_errors"] = server_errors(upload_result)
        unsent = ((upload_result or {}).get("payload") or {}).get("unsent", 0)
        shown["failed"] = unwritten or unsent
        _notify(renamer.full_config, logger, "poster_renamerr", shown, log, job_id)
    return upload_result


def _log_upload(result: Optional[Dict[str, Any]], log: Any, job_id: int) -> None:
    """Log the outcome of an upload."""
    from backend.util.upload_posters import HIDDEN, hidden_only

    if result and not result.get("success"):
        log.warning(f"[JOB:{job_id}] Plex upload failed: {result.get('message')}")
    elif libraries := hidden_only(result):
        log.info(f"[JOB:{job_id}] Nothing uploaded, {HIDDEN}: {libraries}")
    else:
        log.info(f"[JOB:{job_id}] Plex upload completed")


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
