"""Metadata-completeness rules for media_cache, mixed into MediaCache."""

from typing import List

from .db_base import DatabaseBase

# Columns find_incomplete_metadata may test, and the subset stored as INTEGER
# (they can't hold '', so they compare against NULL/0 instead).
INCOMPLETE_METADATA_FIELDS = frozenset(
    {
        "rating",
        "studio",
        "language",
        "genre",
        "runtime",
        "edition",
        "tmdb_id",
        "tvdb_id",
        "imdb_id",
        "year",
    }
)

def is_missing_value(field: str, value) -> bool:
    """True when `value` is missing for `field`."""
    # One rule for every field: year is stored TEXT but arrives as 0 from the
    # ARRs when unknown, so an INT/TEXT split silently kept those rows complete.
    return value is None or value in ("", "0", 0)


# Fields the ARR normalize layer never populates for a given asset_type, so
# flagging them as "missing" is a false positive. Radarr has no tvdbId,
# Sonarr has no tmdbId.
NEVER_POPULATED_FIELDS = {
    "movie": {"tvdb_id"},
    "show": {"tmdb_id"},
}
# The only asset_types checked. Music is left out: its ids are MusicBrainz ids.
_CHECKED_ASSET_TYPES = tuple(NEVER_POPULATED_FIELDS)


class MetadataCompletenessMixin(DatabaseBase):
    """Queries for movie and show rows missing metadata their asset_type can hold."""

    @staticmethod
    def _empty_field_clauses(fields: List[str]) -> str:
        """OR-joined "is null or blank" test for each field."""
        # SQL mirror of is_missing_value — keep in sync. `= 0` also matches the
        # text '0' by column affinity, which is how year arrives.
        return " OR ".join(
            f"({f} IS NULL OR {f} = '' OR {f} = 0)" for f in fields
        )

    def find_incomplete_metadata(
        self, fields: List[str], limit: int = 200, offset: int = 0
    ) -> list:
        """Return movie and show rows missing any of `fields` their asset_type can populate."""
        # Field names are interpolated into SQL — drop anything off the
        # column allow-list before building the clause.
        requested = [f for f in fields if f in INCOMPLETE_METADATA_FIELDS]
        if not requested:
            return []

        # One clause per checked asset_type, using only the fields that type can populate.
        subclauses = []
        params: list = []
        for atype in _CHECKED_ASSET_TYPES:
            effective = [f for f in requested if f not in NEVER_POPULATED_FIELDS[atype]]
            if not effective:
                continue
            subclauses.append(
                f"(asset_type = ? AND ({self._empty_field_clauses(effective)}))"
            )
            params.append(atype)

        where = " OR ".join(subclauses)
        return (
            self.execute_query(
                f"SELECT * FROM media_cache WHERE {where} "
                "ORDER BY title ASC, id ASC LIMIT ? OFFSET ?",
                (*params, limit, offset),
                fetch_all=True,
            )
            or []
        )
