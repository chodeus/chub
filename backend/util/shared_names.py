"""Gives the second of two *arr instances with one name a name of its own."""

import contextlib
import os
import shutil
import sqlite3
from copy import deepcopy
from datetime import datetime
from functools import partial
from typing import Any, Callable, Dict, List, NamedTuple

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


class _ListEdit(NamedTuple):
    module: str
    field: str
    apply: Callable[[List[Any]], List[Any]]


def _free_name(config: ChubConfig, old: str, kind: str) -> str:
    new, number = own_name(old, kind), 2
    while name_taken(config.instances, new, kind):
        new, number = own_name(old, kind, number), number + 1
    return new


def _with_copies(mappings: List[Any], old: str, new: str) -> List[Any]:
    """Nestarr ``mappings`` and a copy for ``new`` of each one that is for ``old``."""
    copies = []
    for mapping in mappings:
        if isinstance(mapping, dict) and mapping.get("arr_instance") == old:
            copies.append({**deepcopy(mapping), "arr_instance": new})
        elif getattr(mapping, "arr_instance", None) == old:
            copies.append(mapping.model_copy(deep=True, update={"arr_instance": new}))
    return [*mappings, *copies]


def list_edits(kind: str, old: str, new: str) -> List[_ListEdit]:
    """The edits that list a renamed *arr in each module that used it, while another instance keeps the old name."""
    if kind not in ARR_TYPES:
        return []

    def add_to(same: Callable[[str], str]) -> Callable[[List[Any]], List[Any]]:
        return lambda names: [*names, new] if same(old) in [same(str(n)) for n in names] else names

    # Upgradinatorr and Labelarr read a shared name as one app: which one is for the user to say.
    edits = [
        # The orphan check matches its list in any case (resolve_instance_names).
        _ListEdit(module, field, add_to(str.casefold if field == "orphan_instances" else str))
        for module, field, kinds in _ACTS_ON_ALL
        if kind in kinds
    ]
    # Nohl reads a name that a Radarr and a Sonarr share as the Sonarr.
    if kind == "sonarr":
        edits.append(_ListEdit("nohl", "instances", lambda names: [new if n == old else n for n in names]))
    edits.append(_ListEdit("nestarr", "library_mappings", lambda mappings: _with_copies(mappings, old, new)))
    return edits


def edit_overrides(edits: List[_ListEdit], module: str, overrides: Dict[str, Any]) -> None:
    """Apply ``edits`` to the lists that a schedule block or a stored run of ``module`` sets itself."""
    for edit in edits:
        if edit.module == module and isinstance(overrides.get(edit.field), list):
            overrides[edit.field] = edit.apply(overrides[edit.field])


def edit_config(edits: List[_ListEdit], config: ChubConfig) -> None:
    """Apply ``edits`` to the module settings and to the schedule blocks."""
    for module, field, apply in edits:
        section = getattr(config, module)
        setattr(section, field, apply(getattr(section, field) or []))
    for module, blocks in config.schedule_blocks.items():
        for block in blocks or []:
            edit_overrides(edits, module, block.overrides)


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
            done.append(renamed)
    return done


def _save(db: ChubDB, config: ChubConfig, done: List[_Renamed]) -> str:
    """Save the new names in the config, the rows and the stored runs; a failed write undoes all. Return the old config's copy."""
    path = get_config_path()
    backup = f"{path}.before-rename-{datetime.now():%Y%m%dT%H%M%S}.yml"
    edits = [edit for kind, old, new, _holder in done for edit in list_edits(kind, old, new)]
    edit_config(edits, config)
    try:
        shutil.copy2(path, backup)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(backup)
        raise
    try:
        with db.media.get_connection() as conn:
            for renamed in done:
                db.rename_instance(conn, renamed.old, renamed.new, renamed.kind, holds_name=False)
            db.worker.edit_run_overrides(conn, partial(edit_overrides, edits))
            save_config(config)
            conn.commit()
    except (ConfigError, sqlite3.Error):
        # A commit that fails comes after the save: put the old config back.
        with contextlib.suppress(OSError):
            os.replace(backup, path)
        raise
    return backup


def rename_shared_names(db: ChubDB, log: Any) -> None:
    """Rename each second app in the database and the saved config; the config is backed up first."""
    with config_write_lock():
        config = load_config()
        done = _split(config)
        if not done:
            return
        try:
            backup = _save(db, config, done)
        except (OSError, ConfigError, sqlite3.Error) as e:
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
