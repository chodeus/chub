"""Gives the second of two *arr instances with one name a name of its own."""

import contextlib
import os
import shutil
import sqlite3
from copy import deepcopy
from datetime import datetime
from typing import Any, Callable, List, NamedTuple

from backend.util.arr_instances import ARR_TYPES
from backend.util.config import (
    ChubConfig,
    ConfigError,
    config_write_lock,
    get_config_path,
    load_config,
    save_config,
)
from backend.util.database import ChubDB
from backend.util.instance_names import arr_kind, name_taken, own_name, shadowed

# Lists of a module that acts on every *arr type here which has a listed name.
_ACTS_ON_ALL = (
    ("poster_renamerr", "instances", ARR_TYPES),
    ("asset_renamerr", "instances", ARR_TYPES),
    ("unmatched_assets", "instances", ARR_TYPES),
    ("poster_cleanarr", "orphan_instances", ARR_TYPES),
    ("renameinatorr", "instances", ARR_TYPES),
    ("queue_cleanarr", "instances", ARR_TYPES),
    ("tagarr", "instances", ARR_TYPES),
    ("nestarr", "instances", ARR_TYPES),
    ("health_checkarr", "instances", ("radarr", "sonarr")),
)


class _Renamed(NamedTuple):
    kind: str
    old: str
    new: str
    holder: str  # the type whose instance keeps the old name


def _free_name(config: ChubConfig, old: str, kind: str) -> str:
    new, number = own_name(old, kind), 2
    while name_taken(config.instances, new, kind):
        new, number = own_name(old, kind, number), number + 1
    return new


def _edit_list(config: ChubConfig, module: str, field: str, edit: Callable[[List[Any]], List[Any]]) -> None:
    """Apply ``edit`` to a module's instance list and to the lists its schedule blocks set instead."""
    section = getattr(config, module)
    setattr(section, field, edit(getattr(section, field) or []))
    for block in config.schedule_blocks.get(module) or []:
        if isinstance(block.overrides.get(field), list):
            block.overrides[field] = edit(block.overrides[field])


def _with_copies(mappings: List[Any], old: str, new: str) -> List[Any]:
    """Nestarr ``mappings`` and a copy for ``new`` of each one that is for ``old``."""
    copies = []
    for mapping in mappings:
        if isinstance(mapping, dict) and mapping.get("arr_instance") == old:
            copies.append({**deepcopy(mapping), "arr_instance": new})
        elif getattr(mapping, "arr_instance", None) == old:
            copies.append(mapping.model_copy(deep=True, update={"arr_instance": new}))
    return [*mappings, *copies]


def _list_new_name(config: ChubConfig, renamed: _Renamed) -> None:
    """List the new name in each module that used the renamed app."""
    # Upgradinatorr and Labelarr read a shared name as its holder: nothing to change.
    kind, old, new, _holder = renamed
    for module, field, kinds in _ACTS_ON_ALL:
        if kind not in kinds:
            continue
        # The orphan check matches its list in any case (resolve_instance_names).
        same = str.casefold if field == "orphan_instances" else str
        _edit_list(
            config,
            module,
            field,
            lambda names, same=same: [*names, new] if same(old) in [same(str(n)) for n in names] else names,
        )
    # Nohl reads a name that a Radarr and a Sonarr share as the Sonarr.
    if kind == "sonarr":
        _edit_list(config, "nohl", "instances", lambda names: [new if n == old else n for n in names])
    _edit_list(config, "nestarr", "library_mappings", lambda mappings: _with_copies(mappings, old, new))


def _split(config: ChubConfig) -> List[_Renamed]:
    """Rename, in ``config``, each *arr instance with a URL and API key whose name stands for another one."""
    done = []
    for kind in ARR_TYPES:
        for old, app in list(getattr(config.instances, kind).items()):
            # Poster Renamerr's whole run ends on a listed app without a URL or API key.
            if not shadowed(config.instances, old, kind) or not (app.url and app.api):
                continue
            renamed = _Renamed(kind, old, _free_name(config, old, kind), arr_kind(config.instances, old))
            named = getattr(config.instances, kind)
            setattr(config.instances, kind, {renamed.new if n == old else n: d for n, d in named.items()})
            _list_new_name(config, renamed)
            done.append(renamed)
    return done


def _undo(db: ChubDB, moved: List[_Renamed], backup: str) -> None:
    """Move the rows back to the name the config still has, and drop its unused copy."""
    with contextlib.suppress(OSError):
        os.unlink(backup)
    for kind, old, new, _holder in reversed(moved):
        with contextlib.suppress(sqlite3.Error):  # get_connection has logged it
            db.rename_instance(new, old, kind, holds_name=False)


def rename_shared_names(db: ChubDB, log: Any) -> None:
    """Rename each second app in the database and the saved config; the config is backed up first."""
    with config_write_lock():
        config = load_config()
        done = _split(config)
        if not done:
            return
        path = get_config_path()
        backup = f"{path}.before-rename-{datetime.now():%Y%m%dT%H%M%S}.yml"
        moved = []
        try:
            shutil.copy2(path, backup)
            # Before the config: while that still has the shared name, the next start tries again.
            for renamed in done:
                db.rename_instance(renamed.old, renamed.new, renamed.kind, holds_name=False)
                moved.append(renamed)
            save_config(config)
        except (OSError, ConfigError, sqlite3.Error) as e:
            _undo(db, moved, backup)
            names = ", ".join(sorted({renamed.old for renamed in done}))
            log.error(
                f"Two instances still share a name ({names}). CHUB could not rename one, "
                f"and tries again at its next start: {e}"
            )
            return
    for kind, old, new, holder in done:
        log.warning(
            f"Renamed the {kind.capitalize()} instance '{old}' to '{new}', because the {holder.capitalize()} "
            f"instance has the same name. The modules that used it now list '{new}': check the instances "
            f"selected in each one. The config from before is in {backup}"
        )
