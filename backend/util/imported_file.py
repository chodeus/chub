"""The file a Sonarr or Radarr import brought: it tells the new Plex copy of a title from another instance's."""

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


def _name(path: Any) -> str:
    """The file's name less its extension: a script may repack an .mkv as .mp4."""
    return os.path.splitext(str(path or "").replace("\\", "/").rsplit("/", 1)[-1])[0]


@dataclass(frozen=True)
class ImportedFile:
    """``files`` as [name, size in bytes], ``known`` as each server's ratingKeys of the films, seasons or, for a season not seen yet, shows it had before."""

    files: List[List[Any]]
    known: Dict[str, List[str]] = field(default_factory=dict)

    def is_in(self, video: Any, server: str) -> bool:
        """Whether a film or episode of this Plex server has one of the files; folders differ between containers."""
        known = self.known.get(server)
        own = ("ratingKey", "parentRatingKey", "grandparentRatingKey")
        # The size tells a file of the same name in a known copy apart; in a new one a script may have changed it.
        new = bool(known) and not any(str(getattr(video, key, None)) in known for key in own)
        return any(
            _name(part.file) == name and (new or size == part.size or None in (size, part.size))
            for part in video.iterParts()
            for name, size in self.files
        )


def imported_file(
    db: Any,
    webhook_data: Dict[str, Any],
    rows: List[Dict[str, Any]],
    known: Dict[str, List[str]],
    servers: List[str],
    season_files: Callable[[], List[Dict[str, Any]]],
) -> Optional[ImportedFile]:
    """What Plex must list before this import is in Plex; None when any copy of the title will do, or no server gets images."""
    if webhook_data.get("isUpgrade") or not servers:
        return None
    files = _named(
        [
            webhook_data.get("movieFile"),
            webhook_data.get("episodeFile"),
            *(webhook_data.get("episodeFiles") or []),
        ]
    )
    row = next((r for r in rows if r.get("season_number") is None), None)
    if not files or not row or not db.media.in_another_instance(row):
        return None
    # Any file of the season will do: with an earlier episode in Plex, this copy of the season is there.
    return ImportedFile(files + _named(season_files()), known)


def _named(records: List[Any]) -> List[List[Any]]:
    """[name, size] of each *arr file record that has a name."""
    files = [
        [_name(f.get("relativePath") or f.get("path")), f.get("size") or None]
        for f in records
        if isinstance(f, dict)
    ]
    return [file for file in files if file[0]]
