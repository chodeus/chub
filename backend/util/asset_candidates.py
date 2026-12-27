"""
Candidate assets for a media row — the shared gather + rank behind the manual
poster picker and its artwork counterpart.

Returns scored rows only; each caller owns the JSON shape it renders.
"""

import difflib
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.util.helper import is_match, parse_alternate_titles
from backend.util.normalization import normalize_titles, title_prefix


def with_film_files_of_shows(
    media: Dict[str, Any], asset_type: Optional[str], fetch: Callable[..., List[Dict[str, Any]]]
) -> List[Dict[str, Any]]:
    """``fetch(asset_type=…)``'s rows; for a film, also its own among the shows': see classify_asset_records."""
    rows = fetch(asset_type=asset_type)
    if asset_type != "movie":
        return rows
    ids = [(key, media[key]) for key in ("tmdb_id", "imdb_id", "tvdb_id") if media.get(key)]
    return rows + [
        row
        for row in fetch(asset_type="show")
        if row.get("normalized_title") == media.get("normalized_title")
        and any(row.get(key) == value for key, value in ids)
    ]


def rank_candidates(
    db: Any,
    row: Dict[str, Any],
    asset_type: Optional[str],
    image_type: Optional[str] = "poster",
    limit: int = 24,
) -> List[Tuple[Dict[str, Any], bool, float, str]]:
    """Best-first (row, would_match, similarity, reason) tuples for a media row."""
    season_number = row.get("season_number")
    search_titles = [row.get("title")] + parse_alternate_titles(row.get("alternate_titles"))
    row_norm = row.get("normalized_title") or normalize_titles(row.get("title") or "")

    # Every row of a prefix is scored: "the" has thousands, and the title's own can be the last.
    gathered: Dict[str, Dict[str, Any]] = {}
    for title in {title_prefix(title or ""): title or "" for title in search_titles}.values():
        by_prefix = partial(db.poster.get_candidates_by_prefix, title, image_type=image_type)
        for c in with_film_files_of_shows(row, asset_type, by_prefix):
            if c.get("file"):
                gathered.setdefault(c["file"], c)

    # Score every candidate by title similarity. The prefix bucket alone is
    # NOT relevance — without this, the picker showed every poster sharing
    # the first 3 chars ("str" → Striptease, Strays, …) regardless of the
    # title. Rank real matches first, then by similarity, and drop posters
    # that neither match nor resemble the title.
    scored = []
    for c in gathered.values():
        cs = c.get("season_number")
        if season_number is not None and cs != season_number:
            continue
        if season_number is None and cs is not None:
            continue
        matched, reason = is_match(c, row)
        sim = difflib.SequenceMatcher(
            None, row_norm, c.get("normalized_title") or ""
        ).ratio()
        scored.append((bool(matched), sim, c, reason))

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)

    ranked: List[Tuple[Dict[str, Any], bool, float, str]] = []
    for matched, sim, c, reason in scored:
        # Real matches always show; non-matching extras only if the title
        # genuinely resembles (drops same-prefix-but-unrelated noise).
        if not matched and sim < 0.6:
            continue
        ranked.append((c, matched, sim, reason))
        if len(ranked) >= limit:
            break
    return ranked
