"""File removes, rmdirs and moves confined to the allowed roots, or a base dir."""

import errno
import os
import shutil
from typing import Optional

from backend.util.config import ChubConfig
from backend.util.logger import Logger
from backend.util.path_safety import containing_root, resolve_confined


class ConfinedFS:
    """Confined file ops; each refused path is tallied for one report_refusals ERROR."""

    def __init__(self, logger: Logger) -> None:
        self.logger = logger
        self._refused_paths = 0  # tallied by _refuse, reported by report_refusals

    def _refuse(self, logger: Logger, message: str) -> None:
        """Tally one refusal, keeping its per-path detail at debug."""
        self._refused_paths += 1
        logger.debug(message)

    def report_refusals(self, logger: Logger, what: str) -> None:
        """Log one ERROR carrying the tallied refusals, then reset the tally."""
        if self._refused_paths:
            logger.error(
                f"{what}: refused {self._refused_paths} path(s) resolving outside "
                "the allowed roots or their base dir; per-path detail at debug level."
            )
        self._refused_paths = 0

    def confined_target(
        self, path: str, config: Optional[ChubConfig], logger: Logger
    ) -> Optional[str]:
        """Realpath of `path` if inside a live allowed root, else None (tallied)."""
        real = resolve_confined(path, config) if config is not None else None
        if real is None:
            self._refuse(
                logger,
                f"Target resolves outside the allowed roots, refusing to touch: {path}",
            )
            return None
        return str(real)

    def _walk_open_dir(
        self, real_dir: str, named_dir: str, config: ChubConfig, logger: Logger
    ) -> Optional[int]:
        """Descriptor on `real_dir` (`named_dir` resolved), walked down from `named_dir`'s root."""
        # The root is the trust ANCHOR: its own ancestors are unverifiable from
        # here, so confinement starts at it and every step below refuses a link.
        root = containing_root(os.path.normpath(named_dir), config)
        if root is None:
            logger.error(f"Refusing to open {real_dir}: no allowed root contains it")
            return None
        # Anchored by NAME: a component swapped to a link must not move the walk
        # into whichever other allowed root it now resolves into.
        if real_dir != str(root) and not real_dir.startswith(str(root) + os.sep):
            logger.error(f"Refusing to open {named_dir}: it resolves outside {root}")
            return None
        flags = (
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            dir_fd = os.open(str(root), flags)
        except OSError as e:
            logger.error(f"Refusing to open {real_dir}: root {root} not openable ({e})")
            return None
        rel = os.path.relpath(real_dir, str(root))
        for name in [c for c in rel.split(os.sep) if c and c != os.curdir]:
            try:
                # NEVER re-open the whole string: O_NOFOLLOW only guards the last
                # component, so an intermediate one swapped to a link would escape.
                nxt = os.open(name, flags, dir_fd=dir_fd)
            except OSError as e:
                logger.error(
                    f"Refusing to open {real_dir}: '{name}' is not a plain "
                    f"directory reached from {root} ({e})"
                )
                os.close(dir_fd)
                return None
            os.close(dir_fd)
            dir_fd = nxt
        return dir_fd

    def _confined_parent_fd(
        self, path: str, config: Optional[ChubConfig], logger: Logger
    ) -> Optional[int]:
        """Descriptor on `path`'s confined parent, or None (logged); caller closes."""
        if self.confined_target(path, config, logger) is None:
            return None
        # Confine the PARENT, not the leaf: the leaf is what we act on, and
        # naming it through this descriptor is what closes the race.
        parent = self.confined_target(os.path.dirname(path), config, logger)
        if parent is None or config is None:
            return None
        dir_fd = self._walk_open_dir(parent, os.path.dirname(path), config, logger)
        if dir_fd is None:
            return None
        try:
            # Kept as a cheap SECONDARY check — the walk above is the barrier;
            # this still catches the parent being renamed after it was opened.
            opened, authorized = os.fstat(dir_fd), os.stat(parent)
            if (opened.st_dev, opened.st_ino) != (authorized.st_dev, authorized.st_ino):
                logger.error(f"Refusing to touch {path}: its parent changed under us")
                os.close(dir_fd)
                return None
        except OSError as e:
            logger.error(f"Refusing to touch {path}: parent unverifiable ({e})")
            os.close(dir_fd)
            return None
        return dir_fd

    def remove_confined(
        self, path: str, config: Optional[ChubConfig], logger: Logger
    ) -> bool:
        """Unlink `path` by name through a descriptor pinned to its confined parent."""
        dir_fd = self._confined_parent_fd(path, config, logger)
        if dir_fd is None:
            return False
        try:
            # NEVER resolve-then-unlink: that deletes a symlink's TARGET. The
            # name is resolved by the kernel against dir_fd, so it can't escape.
            os.unlink(os.path.basename(path), dir_fd=dir_fd)
            return True
        except OSError as e:
            logger.error(f"Failed to remove {path}: {e}")
            return False
        finally:
            os.close(dir_fd)

    def rmtree_confined(
        self, folder: str, config: Optional[ChubConfig], logger: Logger
    ) -> bool:
        """rmtree `folder` by name through a descriptor on its confined parent."""
        dir_fd = self._confined_parent_fd(folder, config, logger)
        if dir_fd is None:
            return False
        try:
            shutil.rmtree(os.path.basename(folder), dir_fd=dir_fd)
            return True
        except OSError as e:
            logger.error(f"Failed to remove {folder}: {e}")
            return False
        finally:
            os.close(dir_fd)

    def rmdir_confined(self, dir_path: str, config: ChubConfig) -> bool:
        """rmdir `dir_path` by name through a descriptor on its confined parent."""
        dir_fd = self._confined_parent_fd(dir_path, config, self.logger)
        if dir_fd is None:
            return False
        try:
            # OSError propagates: the sweep's own handler explains the count gap.
            os.rmdir(os.path.basename(dir_path), dir_fd=dir_fd)
            return True
        finally:
            os.close(dir_fd)

    def _anchored_rename(
        self, src: str, dest: str, config: Optional[ChubConfig], logger: Logger
    ) -> Optional[bool]:
        """rename `src` to `dest` through both confined parents; None = cross-device."""
        src_fd = self._confined_parent_fd(src, config, logger)
        if src_fd is None:
            return False
        try:
            dest_parent = self.confined_target(os.path.dirname(dest), config, logger)
            if dest_parent is None or config is None:
                return False
            dest_fd = self._walk_open_dir(
                dest_parent, os.path.dirname(dest), config, logger
            )
            if dest_fd is None:
                return False
            try:
                # Both ends resolved by the kernel against a pinned descriptor,
                # so neither parent can be swapped for a link after the check.
                os.rename(
                    os.path.basename(src),
                    os.path.basename(dest),
                    src_dir_fd=src_fd,
                    dst_dir_fd=dest_fd,
                )
                return True
            except OSError as e:
                if e.errno == errno.EXDEV:
                    return None
                logger.error(f"Failed to move {src}: {e}")
                return False
            finally:
                os.close(dest_fd)
        finally:
            os.close(src_fd)

    def move_confined(
        self, src: str, dest: str, config: Optional[ChubConfig], logger: Logger
    ) -> bool:
        """Move `src` to `dest`, anchored to both parents; copies only across devices."""
        renamed = self._anchored_rename(src, dest, config, logger)
        if renamed is not None:
            return renamed
        # Cross-device has no anchored primitive: this copy+unlink re-resolves
        # both paths, the one case the descriptor pin cannot cover.
        logger.debug(f"Anchored rename unavailable across devices: {src} -> {dest}")
        try:
            shutil.move(src, dest)
            return True
        except OSError as e:
            logger.error(f"Failed to move {src}: {e}")
            return False

    def clean_empty_dirs(
        self, base_dir: str, config: Optional[ChubConfig] = None
    ) -> int:
        """Remove empty dirs bottom-up, never escaping `base_dir`; `config` confines further."""
        count = 0
        # Trailing sep so a sibling like `<base>_old` can't pass the prefix test.
        floor = os.path.realpath(base_dir).rstrip(os.sep) + os.sep
        for root, dirs, files in os.walk(base_dir, topdown=False):
            for dir_name in dirs:
                dir_path = os.path.join(root, dir_name)
                try:
                    if os.listdir(dir_path):
                        continue
                    # base_dir is the ONLY floor the bloat pass has (it passes no
                    # config), so it is checked before the allowed-roots check.
                    if not os.path.realpath(dir_path).startswith(floor):
                        self._refuse(
                            self.logger,
                            f"Refusing to remove {dir_path}: it resolves outside "
                            f"the tree being pruned ({base_dir})",
                        )
                        continue
                    # Confine at the rmdir, not at the walk: a component swapped
                    # to a symlink mid-sweep resolves outside the roots.
                    if config is None:
                        # The bloat pass passes no config, so it has no allowed
                        # root to anchor against — the floor above is its guard.
                        os.rmdir(dir_path)
                    elif not self.rmdir_confined(dir_path, config):
                        continue
                    count += 1
                except OSError as e:
                    # Dir vanished, became non-empty, or permissions — skip,
                    # but leave a trace so the count discrepancy is explainable.
                    self.logger.debug(f"Could not remove empty dir {dir_path}: {e}")
        self.report_refusals(self.logger, "Empty-dir sweep")
        return count
