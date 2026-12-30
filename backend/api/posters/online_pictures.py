"""Hand-picking an online picture for an artist or album: what the sources have, and applying one."""

import os
from typing import Any, Optional

from fastapi import Depends, Query
from fastapi.responses import JSONResponse

from backend.api.posters._shared import router
from backend.api.posters.matching import _unplaced_message
from backend.api.utils import error, get_database, get_logger, ok
from backend.modules.music_uploader import MusicUploader
from backend.modules.poster_renamerr import PosterRenamerr
from backend.util.config import MUSIC_SOURCES, load_config
from backend.util.database import ChubDB
from backend.util.music_art import SOURCE_NAMES, MusicArt

_NEXT_RUN = "The next Poster Renamerr run tries again"
# By the MusicUploader count that tells it.
_WHY_NOT = {
    "failed": f"the upload failed, see the log. {_NEXT_RUN}",
    "waiting": f"{{source}} or Plex did not answer. {_NEXT_RUN}",
    "kept": f"its picture in Plex changed at the same moment. {_NEXT_RUN}",
    "none": "{source} no longer has it. Pick another one",
    "unclear": "Plex has another item of the same name, so CHUB can't tell which one this is",
}
_NOT_LISTED = (
    "Plex does not list it in a library that CHUB may use, see Settings → Instances"
)


def _music_row(db: ChubDB, media_id: int) -> Optional[dict]:
    """The row of an artist or album that the sources can be asked about."""
    row = db.media.get_by_id(media_id)
    known = row and row["asset_type"] in MUSIC_SOURCES and row["musicbrainz_id"]
    return row if known else None


def _not_found() -> JSONResponse:
    return error(
        "No artist or album with a MusicBrainz id here",
        code="NOT_FOUND",
        status_code=404,
    )


def _outcome(music: MusicUploader, dry_run: bool, source: str) -> str:
    """What became of the upload of a picked picture, for the user."""
    if dry_run:
        return "Picture saved and locked. Nothing was uploaded: Dry Run is on in Poster Renamerr"
    counts = music.counts
    if counts["placed"]:
        partly = counts["failed"] or counts["waiting"]
        rest = ", but not everywhere: see the log" if partly else ""
        return f"{source} picture uploaded to Plex{rest}"
    whys = [why.format(source=source) for c, why in _WHY_NOT.items() if counts[c]]
    why = str(music.error) if music.error else [*whys, _NOT_LISTED][0]
    return f"Picture saved and locked, but not in Plex yet: {why}"


@router.get(
    "/match/{media_id}/online",
    summary="Online pictures of an artist or album",
    description="Return the pictures that fanart.tv, TheAudioDB and the Cover Art "
    "Archive have of a Lidarr artist or album, whatever sources Poster Renamerr is "
    "set to use, for the manual poster picker.",
    responses={404: {"description": "Not an artist or album with a MusicBrainz id"}},
)
def get_online_pictures(
    media_id: int,
    logger: Any = Depends(get_logger),
    db: ChubDB = Depends(get_database),
) -> JSONResponse:
    row = _music_row(db, media_id)
    if not row:
        return _not_found()
    art = MusicArt(load_config(), db, logger, patient=False)
    pictures, silent, without_key = [], [], []
    for source in MUSIC_SOURCES[row["asset_type"]]:
        name = SOURCE_NAMES[source]
        urls = art.pictures(source, row)
        if not art.has_key(source):
            without_key.append(name)
            continue  # a kept answer is no use: a run does not ask it either
        if urls is None:
            silent.append(name)
        pictures += [{"source": source, "name": name, "url": url} for url in urls or []]
    return ok(
        f"{len(pictures)} online pictures",
        {"pictures": pictures, "silent": silent, "without_key": without_key},
    )


@router.post(
    "/match/{media_id}/apply-online",
    summary="Apply an online picture to an artist or album",
    description="Lock a Lidarr artist or album to one of the pictures that "
    "GET /match/{media_id}/online lists, and upload it straight to Plex.",
    responses={
        400: {"description": "The source has no key that it takes; nothing was saved"},
        404: {
            "description": "No such artist or album, or its source has no such picture"
        },
        502: {"description": "The source did not answer; nothing was saved"},
    },
)
def apply_online_picture(
    media_id: int,
    source: str = Query(..., pattern=f"^({'|'.join(SOURCE_NAMES)})$"),
    url: str = Query(...),
    logger: Any = Depends(get_logger),
    db: ChubDB = Depends(get_database),
) -> JSONResponse:
    row = _music_row(db, media_id)
    if not row:
        return _not_found()
    name = SOURCE_NAMES[source]
    art = MusicArt(load_config(), db, logger, patient=False)
    known = art.pictures(source, row)
    if not art.has_key(source):
        return error(
            f"Nothing was saved: {name} needs a valid key in Settings → General",
            code="SOURCE_WITHOUT_KEY",
            status_code=400,
        )
    if known is None:
        return error(
            f"{name} did not answer, so nothing was saved. Try again later",
            code="SOURCE_SILENT",
            status_code=502,
        )
    if url not in known:
        return error(f"{name} has no such picture", code="NOT_FOUND", status_code=404)

    db.media.pick_online(media_id, source, url)
    # Else a picture chosen in Plex since the last pick of this one would stay.
    db.music_art.forget_source(row["musicbrainz_id"])
    renamer = PosterRenamerr(logger=logger)
    applied = False
    if row["instance_name"] in renamer.config.instances:
        music = renamer.place_music_art(db, {media_id})
        dry_run = renamer.config.dry_run
        applied = bool(music.counts["placed"]) and not dry_run
        message = _outcome(music, dry_run, name)
        kometa = renamer.config.apply_method == "kometa" and not dry_run
        if kometa and os.path.lexists(row["renamed_file"] or ""):
            message += f". Move {row['renamed_file']} out of the asset folder, or Kometa can show it again"
    else:
        message = _unplaced_message(row, "media", "", False, True)
    return ok(message, {"id": media_id, "applied": applied})
