"""Which configured Lidarr instances the media cache leaves out, and why."""

from typing import Any, Dict, Iterable, Set

# Settings that list the *arr instances whose cached rows a module reads.
_CACHE_READER_LISTS = (
    ("poster_renamerr", "instances"),
    ("asset_renamerr", "instances"),
    ("unmatched_assets", "instances"),
    ("poster_cleanarr", "orphan_instances"),
)

# Names the four cache readers whose picker offers a Lidarr.
_NOT_READ = (
    "No module reads its music from the media cache, which Media > Search and Media > Statistics "
    "show, so CHUB does not sync it. To sync it, select it under Instances in Poster Renamerr "
    "or Unmatched Assets, or in an enabled Labelarr mapping or a Nestarr mapping."
)


def _folded(names: Iterable[Any]) -> Set[str]:
    """Casefolded names, as resolve_instance_names matches them."""
    return {str(name).casefold() for name in names if name}


def _listed_names(config: Any) -> Set[str]:
    """Casefolded instance names that a cache-reading module's list holds."""
    return _folded(
        name
        for module, field in _CACHE_READER_LISTS
        for name in getattr(getattr(config, module, None), field, None) or []
    )


def _mapped_names(config: Any) -> Set[str]:
    """Casefolded instance names in a Nestarr mapping or a Labelarr mapping that is on."""
    labelarr = getattr(config, "labelarr", None)
    nestarr = getattr(config, "nestarr", None)
    # Same test as Labelarr's own skip of a mapping that is off.
    labelarr_on = [
        m.app_instance
        for m in getattr(labelarr, "mappings", None) or []
        if getattr(m, "enabled", True) is not False
    ]
    return _folded(
        labelarr_on + [m.arr_instance for m in getattr(nestarr, "library_mappings", None) or []]
    )


def uncached_lidarr(config: Any) -> Dict[str, str]:
    """Each configured Lidarr instance the media cache leaves out, with why."""
    instances = getattr(config, "instances", None)
    lidarr = getattr(instances, "lidarr", None) or {}
    # One mapped Lidarr keeps them all: Labelarr and Nestarr read every instance's rows.
    if _mapped_names(config) & _folded(lidarr):
        return {}
    # A listed Lidarr keeps itself only: a module reads the rows of the instances it lists.
    listed = _listed_names(config)
    # A name that a Radarr or Sonarr instance shares stays: its rows sync by name.
    shared = {
        name
        for kind in ("radarr", "sonarr")
        for name in getattr(instances, kind, None) or {}
    }
    return {
        name: _NOT_READ
        for name in lidarr
        if name not in shared and name.casefold() not in listed
    }


def drop_uncached_lidarr(db: Any, config: Any, logger: Any) -> None:
    """Delete the cached rows of each Lidarr the cache leaves out, but those the user ignored or locked."""
    for name in uncached_lidarr(config):
        try:
            count = db.media.delete_uncurated("lidarr", name)
        except Exception as e:
            # The sync goes on; the next one tries again.
            logger.warning(f"Could not remove the cached music rows of {name}: {e}")
            continue
        if count:
            logger.info(
                f"Removed {count} cached music rows of {name}: no module reads them."
            )
