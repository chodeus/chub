"""An *arr's file paths as CHUB sees them, through the user's path mappings."""

import os
from typing import Dict, Iterable


def is_same_or_child_path(path: str, prefix: str) -> bool:
    path_norm = os.path.normpath(path)
    prefix_norm = os.path.normpath(prefix)
    if path_norm == prefix_norm:
        return True
    try:
        return os.path.commonpath([path_norm, prefix_norm]) == prefix_norm
    except ValueError:
        return False


def translate_path(path: str, mappings: Iterable[Dict[str, str]]) -> str:
    """``path`` under the longest matching ``arr_path``, moved to its ``local_path``."""
    candidates = []
    for mapping in mappings:
        arr_prefix = os.path.normpath(mapping["arr_path"])
        if is_same_or_child_path(path, arr_prefix):
            candidates.append((arr_prefix, os.path.normpath(mapping["local_path"])))
    if not candidates:
        return path
    arr_prefix, local_prefix = max(candidates, key=lambda item: len(item[0]))
    remainder = os.path.relpath(os.path.normpath(path), arr_prefix)
    return local_prefix if remainder == "." else os.path.join(local_prefix, remainder)
