"""Which configured Lidarr instances the media cache leaves out, and why."""

from typing import Any, Dict, Iterable, List, Set, Tuple

# Settings that list the *arr instances whose art a module places for Kometa or Plex.
_ART_PLACER_LISTS = (
    ("poster_renamerr", "instances"),
    ("asset_renamerr", "instances"),
)
# Settings that list the *arr instances whose cached rows a module reads.
_CACHE_READER_LISTS = _ART_PLACER_LISTS + (
    ("poster_cleanarr", "orphan_instances"),
)

# Names the cache readers whose picker offers a Lidarr.
_NOT_READ = (
    "No module reads its music from the media cache, which Media > Search and Media > Statistics "
    "show, so CHUB does not sync it. To sync it, select it under Instances in Poster Renamerr or "
    "Asset Renamerr, under Library Instances in Poster Cleanarr, or in an enabled Labelarr mapping or a Nestarr "
    "mapping."
)


def _folded(names: Iterable[Any]) -> Set[str]:
    """Casefolded names, as resolve_instance_names matches them."""
    return {str(name).casefold() for name in names if name}


def _listed_names(config: Any, lists: Tuple[Tuple[str, str], ...]) -> Set[str]:
    """Casefolded instance names that the settings in `lists` hold."""
    return _folded(
        name
        for module, field in lists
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


def music_only_names(config: Any) -> List[str]:
    """Configured Lidarr names that no Radarr or Sonarr shares; cached rows are filed by name."""
    instances = getattr(config, "instances", None)
    shared = {
        name
        for kind in ("radarr", "sonarr")
        for name in getattr(instances, kind, None) or {}
    }
    return [n for n in getattr(instances, "lidarr", None) or {} if n not in shared]


def uncached_lidarr(config: Any) -> Dict[str, str]:
    """Each configured Lidarr instance the media cache leaves out, with why."""
    instances = getattr(config, "instances", None)
    lidarr = getattr(instances, "lidarr", None) or {}
    # One mapped Lidarr keeps them all: Labelarr and Nestarr read every instance's rows.
    if _mapped_names(config) & _folded(lidarr):
        return {}
    # A listed Lidarr keeps itself only: a module reads the rows of the instances it lists.
    listed = _listed_names(config, _CACHE_READER_LISTS)
    return {
        name: _NOT_READ
        for name in music_only_names(config)
        if name.casefold() not in listed
    }


def _listed_lidarr(config: Any, lists: Tuple[Tuple[str, str], ...]) -> List[str]:
    listed = _listed_names(config, lists)
    return [name for name in config.instances.lidarr or {} if name.casefold() in listed]


def art_placing_lidarr(config: Any) -> List[str]:
    """Each configured Lidarr instance whose music art Poster Renamerr or Asset Renamerr places."""
    return _listed_lidarr(config, _ART_PLACER_LISTS)


def poster_matched_lidarr(config: Any) -> List[str]:
    """Each configured Lidarr instance whose posters Poster Renamerr matches."""
    return _listed_lidarr(config, (("poster_renamerr", "instances"),))


def art_matched_lidarr(config: Any) -> List[str]:
    """Each configured Lidarr instance whose backgrounds Asset Renamerr matches."""
    return _listed_lidarr(config, (("asset_renamerr", "instances"),))


def drop_uncached_lidarr(db: Any, config: Any, logger: Any) -> None:
    """Delete the cached rows of each Lidarr the cache leaves out, but those the user ignored or locked."""
    for name in uncached_lidarr(config):
        try:
            db.sync_state.forget("lidarr", name)
            count = db.media.delete_uncurated("lidarr", name)
        except Exception as e:
            # The sync goes on; the next one tries again.
            logger.warning(f"Could not remove the cached music rows of {name}: {e}")
            continue
        if count:
            logger.info(
                f"Removed {count} cached music rows of {name}: no module reads them."
            )
