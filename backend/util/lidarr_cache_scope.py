"""Which configured Lidarr instances the media cache leaves out, and why."""

from typing import Any, Dict, Set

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
    "or Unmatched Assets, or in a Labelarr or Nestarr mapping."
)


def _names_read_from_cache(config: Any) -> Set[str]:
    """Casefolded instance names that a cache-reading module lists."""
    # Casefolded as resolve_instance_names matches them.
    names = [
        name
        for module, field in _CACHE_READER_LISTS
        for name in getattr(getattr(config, module, None), field, None) or []
    ]
    labelarr = getattr(config, "labelarr", None)
    names += [m.app_instance for m in getattr(labelarr, "mappings", None) or []]
    nestarr = getattr(config, "nestarr", None)
    names += [m.arr_instance for m in getattr(nestarr, "library_mappings", None) or []]
    return {str(name).casefold() for name in names if name}


def uncached_lidarr(config: Any) -> Dict[str, str]:
    """Each configured Lidarr instance the media cache leaves out, with why."""
    instances = getattr(config, "instances", None)
    lidarr = getattr(instances, "lidarr", None) or {}
    # One Lidarr read keeps them all: Labelarr and Nestarr read every instance's rows.
    if _names_read_from_cache(config) & {name.casefold() for name in lidarr}:
        return {}
    # A name that a Radarr or Sonarr instance shares stays: its rows sync by name.
    shared = {
        name
        for kind in ("radarr", "sonarr")
        for name in getattr(instances, kind, None) or {}
    }
    return {name: _NOT_READ for name in lidarr if name not in shared}
