import re
from typing import Any, Dict, Iterator, List, Optional, Pattern, Set, Tuple

# Image extensions Kometa reads from an asset directory. Scanners, the orphan
# sweep and the gdrive sync filter all key off this tuple so they can't drift.
ASSET_IMAGE_EXTENSIONS: Tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp", ".tbn")

# Matches a season/specials *suffix* tag — "- Season 1", "_Season01", or
# "- Specials"/"_Specials" (Specials returns season 0 via a None capture).
# The leading `(?:\s*-\s*|_)` delimiter is REQUIRED: a real season poster in
# the Kometa/Drazzilb naming scheme always separates the tag from the title
# with " - " or "_" (e.g. "Show Name (2020) - Season 1.jpg"). Without the
# delimiter, a bare "Season <n>" embedded in a *movie title* ("Open Season 2",
# "Open Season 3") was being eaten as a TV season marker — mutilating the
# title to "Open" and stamping season_number=2, which broke both asset search
# (normalized_title became "open") and poster matching against the Radarr row.
# `Specials` stays plural-only with a trailing `\b` so singular "Special" in a
# movie title ("X-Men First Class 35mm Special") is never matched.
#
# The `^` alternative additionally accepts a tag at the very start of the name
# so folder-based layouts still work — a bare "Season01.jpg" file or a "Season
# 01" folder (chub searches both the filename and the folder). "Open Season 2"
# matches neither the delimiter nor the start anchor, so it stays a movie.
# Whitespace runs are bounded (``\s{0,8}`` not ``\s*``) so the delimiter can't
# cause polynomial-time backtracking (ReDoS) on a crafted title — no real
# filename has 8+ consecutive spaces around the season delimiter.
# The delimiter prefix is factored out (one ``(?:^|…)`` instead of two) so there is
# a single, matchable start anchor — equivalent to the old two-branch form but
# without the spurious "unmatchable caret" the duplicated anchor produced.
season_number_regex = re.compile(
    r"(?:^|\s{0,8}-\s{0,8}|_)(?:Season\s{0,8}(\d{1,4})|Specials\b)",
    re.IGNORECASE,
)

# Matches an additional-asset type tag suffix — " - Logo"/"_Logo", "- SquareArt",
# "- Background", "- Banner" (case-insensitive), capturing the type as group 1.
# The leading `(?:\s*-\s*|_)` delimiter is REQUIRED (same rationale as
# season_number_regex): a real asset file in the Kometa/Drazzilb scheme always
# separates the type tag from the title with " - " or "_" (e.g.
# "Show Name (2020) - Logo.png", "Movie (1999) {tmdb-1} - SquareArt.png"). The
# delimiter requirement plus a trailing `\b` keeps a bare "Logo"/"Background"
# inside a real title (a movie literally named "Logo", "Open Background") from
# being mistaken for an asset-type tag. Used by asset_renamerr to (a) detect the
# image_type and (b) strip the tag before normalising the title so the asset's
# match key equals the same media's poster key.
#
# Banner is matched on purpose even though it is NOT a processable asset type
# (no Plex upload API, not read by Kometa — see asset_renamerr.ALL_ASSET_TYPES):
# recognising "Movie (2020) - Banner.png" as a banner means it's classified and
# ignored rather than mis-parsed as a poster titled "Movie - Banner".
#
# Bare "Square" is Kometa's own stem, written to a Kometa destination; without
# it the orphan sweep keys "<title>square" and flags CHUB's own output.
asset_type_regex = re.compile(
    r"(?:\s{0,8}-\s{0,8}|_)(Logo|SquareArt|Square|Background|Banner)\b", re.IGNORECASE
)

# Another word right after an image type's, as in "Background Noise".
_next_word_regex = re.compile(r"\s+[^\s()\[\]{}_\d.…–—-]")

# An episode title card, never a poster: "S01E01" with no letter or digit beside it, or
# a season's "S01E01E02", "S01E01-E02", "S01E01-S01E02".
episode_card_regex = re.compile(
    r"(?<![^\W_])S(\d{1,4})\s{0,2}E\d{1,4}"
    r"(?:[\s._-]{0,3}(?:S\1\s{0,2})?E\d{1,4})*(?![^\W_])",
    re.IGNORECASE,
)

# A drive's per-kind folder names the kind of a file whose own name does not.
KIND_FOLDERS = {
    "logos": "logo",
    "backgrounds": "background",
    "squareart": "squareart",
    "banners": "banner",
    "cards": "card",
}

# Spelling variants -> CHUB's image_type. Kometa names the file "square"; the
# Drazzilb-scheme source files say "SquareArt". They are one type.
_ASSET_TYPE_ALIASES = {"square": "squareart"}

# Kometa asset folders name files by bare stem under "<Title (Year)>/" —
# callers must take identity from the parent folder, not the filename.
FOLDERED_ASSET_STEMS = {
    # poster
    "poster": "poster",
    "cover": "poster",
    "default": "poster",
    "folder": "poster",
    "movie": "poster",
    # background
    "background": "background",
    "art": "background",
    "backdrop": "background",
    "fanart": "background",
    # logo
    "logo": "logo",
    "clearlogo": "logo",
    # square art
    "square": "squareart",
    "square_art": "squareart",
    "squareart": "squareart",
    "backgroundsquare": "squareart",
}

# A bare "Season01" / "Season01_background" stem in a foldered layout — the show
# identity is on the parent folder, only the season number is in the name.
foldered_season_regex: Pattern = re.compile(
    r"^Season\s*(\d{1,4})$", re.IGNORECASE
)


def before_episode(name: str) -> str:
    """``name`` up to its episode tag; all of it when it has none."""
    return episode_card_regex.split(name, maxsplit=1)[0].strip(" -_")


def card_episodes(name: str) -> Optional[Tuple[int, Tuple[int, ...]]]:
    """(season, episodes) a card's name gives, "S01E01-E03" being 1 to 3; else None."""
    tag = episode_card_regex.search(name)
    # "S01E01_logo" is that episode's logo; "S01E01 - Logo" the card of one named so.
    if tag is None or (
        name.startswith("_", tag.end()) and asset_type_regex.fullmatch(name, tag.end())
    ):
        return None
    episodes = [int(number) for number in re.findall(r"E(\d+)", tag.group().upper())]
    return int(tag.group(1)), tuple(range(min(episodes), max(episodes) + 1))


def _in_title(name: str, word: "re.Match[str]", folder: str) -> bool:
    """True when an image type's ``word`` is part of the title, as in "Muse - Background Noise"."""
    if not _next_word_regex.match(name, word.end()):
        return False
    ids = (tmdb_id_regex, tvdb_id_regex, imdb_id_regex)
    years = (year_regex, unknown_year_regex)
    ends = (*years, id_content_regex, season_number_regex, *ids)
    if any(end.search(name, 0, word.start()) for end in ends) or any(i.search(folder) for i in ids):
        return False
    # With an id, only "Title (Year) {id}" says the word is the title's: art matches on its id alone.
    return any(y.search(name, word.end()) for y in years) or not any(i.search(name) for i in ids)


def split_type_tag(name: str, folder: str = "") -> Tuple[Optional[str], str]:
    """(image type, name without its tag); (None, name) when it has none."""
    for tag in asset_type_regex.finditer(name):
        if not _in_title(name, tag, folder):
            rest = name[: tag.start()] + asset_type_regex.sub("", name[tag.start() :])
            return tag.group(1).lower(), rest.strip(" -_")
    return None, name


def parse_asset_type(filename: str, folder: str = "") -> Tuple[str, str]:
    """(kind, name minus its type tag); untagged: its folder's kind or poster."""
    foldered = FOLDERED_ASSET_STEMS.get(filename.strip().lower())
    if foldered is not None:
        # Empty base: a foldered Kometa stem, named by its folder; never key on it.
        return foldered, ""
    # Before the asset tags: an episode's title can be "Background Check".
    if episode_card_regex.search(filename):
        return "card", before_episode(filename)
    image_type, base = split_type_tag(filename, folder)
    if image_type is None:
        return KIND_FOLDERS.get(folder.strip().lower(), "poster"), filename
    return _ASSET_TYPE_ALIASES.get(image_type, image_type), base

# Matches the literal "Season " followed by 1–4 digits (e.g. "Season 1", "Season 12", up to "Season 9999"), capturing those digits as group 1
season_regex: str = r"Season (\d{1,4})"

# Matches strings like "E01" or "e5", capturing 1–2 digits as the episode number
episode_regex: str = r"(?:E|e)(\d{1,2})"

# Matches any text (group 1) followed by a space and a 4-digit year in parentheses (group 2), e.g. "Movie Title (2022)"
folder_year_regex: Pattern = re.compile(r"(.*)\s\((\d{4})\)")

# Matches an optional space, a 4-digit year in parentheses (captured as group 1), ensures “Collection” does not appear later, and consumes any trailing text
year_regex: Pattern = re.compile(r"\s?\((\d{4})\)(?!.*Collection).*")

# Matches a parenthesized all-zero "year" placeholder that *arr writes when the
# real release year is unknown (unaired/unannounced), e.g. "The Savant (0)".
# year_regex above only strips a 4-digit year, so a 1–3 digit "(0)"/"(00)"/"(000)"
# would otherwise survive as a bare "0" glued to the title ("thesavant0") and break
# title matching — stranding the poster, and looping if cleanup removes the folder
# while the renamer recreates it. Stripped alongside year_regex during normalization.
# Whitespace is bounded (``\s{0,8}`` not ``\s*``) so a crafted title full of spaces
# can't cause polynomial-time backtracking (same convention as season_number_regex).
unknown_year_regex: Pattern = re.compile(r"\s{0,8}\(0+\)")

# Matches one or more illegal filename characters—including < > : " / \ | ? * and control characters U+0000–U+001F
illegal_chars_regex: Pattern = re.compile(r"[<>:\"/\\|?*\x00-\x1f]+")

# Matches one or more characters that are not letters (A–Z, a–z), digits (0–9), or whitespace, i.e., special symbols and punctuation
remove_special_chars: Pattern = re.compile(r"[^a-zA-Z0-9\s]+")

# Matches any path ending in “/Title (YYYY)” (possibly with characters after), capturing the title (everything after the last slash up to the space) as group 1 and the 4-digit year as group 2
title_regex: str = r".*\/([^/]+)\s\((\d{4})\).*"

# matches "tmdbid 12345", "tmdbid12345", "tmdb-12345", "tmdb_12345", "tmdb 12345", "tmdb:12345"
tmdb_id_regex = re.compile(r"(?i)\btmdb(?:id[-_\s:]*|[-_\s:])(\d+)\b")

# matches "tvdbid 67890", "tvdbid67890", "tvdb-67890", "tvdb_67890", "tvdb 67890", "tvdb:67890"
tvdb_id_regex = re.compile(r"(?i)\btvdb(?:id[-_\s:]*|[-_\s:])(\d+)\b")

# Matches strings like "imdb-tt1234567", "imdb_tt1234567", "imdb tt1234567", or "imdb:tt1234567", capturing the "tt" plus digits as the IMDb ID
imdb_id_regex: Pattern = re.compile(r"imdb[-_\s:](tt\d+)")

# Matches a MusicBrainz id tag: "mbid-<uuid>", "mbid_<uuid>", "mbid <uuid>",
# "mbid:<uuid>" (case-insensitive), capturing the canonical UUID. Used to
# identify custom music art (artist/album) by MusicBrainz id in a filename or
# folder, mirroring the tmdb/tvdb id tags.
mbid_id_regex: Pattern = re.compile(
    r"(?i)\bmbid[-_\s:]*"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b"
)

# Remove bracketed blocks containing TMDB, TVDB, or IMDb IDs. The tmdb/tvdb
# branches accept the optional "id" suffix (e.g. {tvdbid-123}) so block
# stripping stays consistent with tmdb_id_regex/tvdb_id_regex extraction —
# otherwise extract_ids pulled the id but the block was left in the title,
# polluting normalized_title with "tvdbid123".
id_content_regex = re.compile(
    r"\s*[\{\[]\s*(?:"
    r"tmdb(?:id[-_\s:]*|[-_\s:])\d+|"
    r"tvdb(?:id[-_\s:]*|[-_\s:])\d+|"
    r"imdb(?:[-_\s:](?:tt)?\d+)|"
    r"mbid[-_\s:]*[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r")\s*[\}\]]",
    flags=re.IGNORECASE,
)

words_to_remove: List[str] = [
    "(US)",
    "(UK)",
    "(AU)",
    "(CA)",
    "(NZ)",
    "(FR)",
    "(NL)",
    "DC's",
]

common_words: Set[str] = {"the", "a", "an", "and", "or", "but", "in", "on", "at", "to"}

prefixes: List[str] = [
    "The",
    "A",
    "An",
]

suffixes: List[str] = [
    "Collection",
    "Saga",
]

# Discord carries at most this many item blocks per listing. Past it the section
# keeps its tally and points at the server log, which always holds everything.
NOTIFICATION_ITEM_CAP = 50

# Past this many embeds, Upgradinatorr's import diffs become counts.
SUMMARY_PART_THRESHOLD = 10

# (queue state, report tag, note, logger level) for the sections Upgradinatorr
# reports. The run log and the Discord/Notifiarr embed both render from this —
# a second copy in the formatter is how the notification kept shipping per-item
# detail after the log stopped.
QUEUE_REPORT_SECTIONS: Tuple[Tuple[str, str, str, str], ...] = (
    ("pending", "AWAITING IMPORT", "already downloaded, not searched again", "info"),
    ("stuck", "IMPORT STUCK", "manual import required", "debug"),
)


def plural(count: int, word: str, words: Optional[str] = None) -> str:
    """``1 search`` / ``2 searches``; ``words`` defaults to ``word`` + "s"."""
    return f"{count} {word if count == 1 else words or word + 's'}"


# (singular, plural) per *arr: the parent a run tags, the target one search
# covers when it searches per season/album, and the record a wanted list returns.
ARR_UNITS: Dict[str, Dict[str, Tuple[str, str]]] = {
    "radarr": {
        "parent": ("movie", "movies"),
        "child": ("movie", "movies"),
        "wanted": ("movie", "movies"),
    },
    "sonarr": {
        "parent": ("series", "series"),
        "child": ("season", "seasons"),
        "wanted": ("episode", "episodes"),
    },
    "lidarr": {
        "parent": ("artist", "artists"),
        "child": ("album", "albums"),
        "wanted": ("album", "albums"),
    },
}


def counted(count: int, instance_type: Any, unit: str = "parent") -> str:
    """``1 series``, ``4 seasons``: a count in the *arr's own word for ``unit``."""
    units = ARR_UNITS.get(str(instance_type or "").lower(), {})
    word, words = units.get(unit, ("item", "items"))
    return plural(count, word, words)


def queue_report_tally(download_count: int, items: str, note: str) -> str:
    """The run log's one-line queue-section summary; ``items`` is a ``counted`` text."""
    return f"{plural(download_count, 'download')} across {items} — {note}"


# (replaced, report tag, noun) — an import that deleted a file "for Upgrade"
# replaced something; one that did not is a first acquisition.
IMPORT_REPORT_SECTIONS: Tuple[Tuple[bool, str, str], ...] = (
    (True, "UPGRADED", "upgrade"),
    (False, "ACQUIRED", "acquisition"),
)


def import_report_sections(
    completed: List[Dict[str, Any]],
) -> Iterator[Tuple[str, str, List[Dict[str, Any]]]]:
    """(tag, noun, rows) per non-empty import section, for log and notification."""
    for replaced, tag, noun in IMPORT_REPORT_SECTIONS:
        rows = [row for row in completed if bool(row.get("replaced")) is replaced]
        if rows:
            yield tag, noun, rows


def import_report_tally(count: int, items: str, noun: str) -> str:
    """The run log's one-line import-section summary; ``items`` is a ``counted`` text."""
    # Counts imported releases, not parents — a tally naming a different noun
    # from the lines beneath it put "1 items with grabs" above seven rows.
    return f"{plural(count, noun)} across {items}"


def report_item_label(entry: Dict[str, Any]) -> str:
    """``Title (Year)``, or ``Artist - Album (Year) [Type]`` once the row names its album."""
    title = entry.get("title") or "Unknown"
    album = entry.get("album") or {}
    if album.get("title"):
        title = f"{title} - {album['title']}"
    # An album row's own year is the release's; the entry year belongs to the artist.
    year = album.get("year") if album else entry.get("year")
    label = f"{title} ({year})" if year else str(title)
    return f"{label} [{album['type']}]" if album.get("type") else label


def import_score_text(score: object, previous: object) -> Optional[str]:
    """``7007 (was 4851)``, or None when the *arr reported no score at all."""
    # None means unknown, not zero — printing it rendered a literal "Score None".
    if score is None:
        return None
    if previous is None:
        return f"{score}"
    return f"{score} (was {previous})"


def import_quality_text(quality: object, previous: object) -> Optional[str]:
    """``WEBDL-1080p → Remux-1080p``, or the quality alone when no previous is known."""
    # Worth a line only when it moved: quality outranks custom formats, so it
    # explains a genuine upgrade whose CF score FELL.
    if not quality:
        return None
    if not previous:
        return f"{quality}"
    return None if quality == previous else f"{previous} → {quality}"
