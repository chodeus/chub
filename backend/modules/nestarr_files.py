"""Nestarr's file checks: stray folders and files, videos the *arr doesn't know, records whose file is gone."""

import hashlib
import os
import re
import unicodedata
from typing import Any, Dict, List

from backend.util.path_map import translate_path


class FileChecks:
    """_NestScanner's phase 3; uses its path_mapping, logger, _cancelled, _warn and _unread_folders."""

    VIDEO_EXTS = frozenset(
        {".mkv", ".mp4", ".avi", ".m4v", ".wmv", ".ts", ".m2ts", ".mov", ".mpg", ".mpeg",
         ".webm", ".vob", ".iso", ".flv", ".ogm", ".divx", ".xvid", ".3gp", ".asf", ".wtv"}
    )
    # Folders and files Sonarr's disk scan skips (DiskScanService), so never "untracked"
    SKIPPED_DIR_RE = re.compile(
        r"^(?:extras|extrafanart|behind the scenes|deleted scenes|featurettes|interviews"
        r"|other|scenes|samples|shorts|trailers|theme[-_. ]music|backdrops|@eadir"
        r"|plex versions|\..+)$",
        re.IGNORECASE,
    )
    SKIPPED_FILE_RE = re.compile(
        r"^\.(?:_|unmanic|DS_Store$)|^Thumbs\.db$"
        r"|-(?:trailer|other|behindthescenes|deleted|featurette|interview|scene|short)\.[^.]+$",
        re.IGNORECASE,
    )

    def _translate_path(self, path: str) -> str:
        return translate_path(path, self.path_mapping)

    def _is_video_file(self, filename: str) -> bool:
        return os.path.splitext(filename)[1].lower() in self.VIDEO_EXTS

    @staticmethod
    def _normalize_fs_name(name: str) -> str:
        """Normalize a folder/file basename for cross-source comparison.

        ARR-API paths are typically NFC while os.listdir() can return NFD on
        some filesystems, so a byte-for-byte `==` flags accented or
        special-character folders as stray even when ARR tracks them. NFC +
        whitespace trim makes the two comparable.
        """
        return unicodedata.normalize("NFC", name).strip()

    @staticmethod
    def _path_key(path: str) -> str:
        """normpath + NFC, so an NFD name on disk equals the NFC path the ARR API returns."""
        return unicodedata.normalize("NFC", os.path.normpath(path))

    def _file_paths_by_item(self, app, instance_type: str, raw_media: list) -> Dict[Any, Any]:
        """ARR file-record paths per media id; None or absent means unknown (file check skipped)."""

        def record_paths(records):
            if not isinstance(records, list):
                return None
            return [r.get("path") for r in records if isinstance(r, dict) and r.get("path")]

        def visible(item):
            # Only folders Phase 3 can walk are worth a request
            path = item.get("path") or item.get("folderPath") or ""
            return bool(path) and os.path.isdir(self._translate_path(path))

        if instance_type == "sonarr":
            ids = [
                item["id"]
                for item in raw_media
                if item.get("id") is not None and visible(item)
            ]
            fetched = app.get_episode_files_by_series(ids) if ids else {}
            return {sid: record_paths(records) for sid, records in fetched.items()}
        if instance_type != "radarr":
            return {}
        paths: Dict[Any, Any] = {}
        for item in raw_media:
            movie_file = item.get("movieFile") or {}
            if movie_file.get("path"):
                paths[item.get("id")] = [movie_file["path"]]
            elif item.get("hasFile") and item.get("id") is not None and visible(item):
                paths[item["id"]] = record_paths(app.get_movie_data(item["id"]))
            elif not item.get("hasFile"):
                paths[item.get("id")] = []
        return paths

    def _detect_file_mismatches(self, item: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Compare a tracked folder's video files with the ARR's file records, both ways."""
        records = item.get("file_paths")
        local_folder = self._translate_path(item["path"])
        if records is None or not os.path.isdir(local_folder):
            return []

        walk_errors: List[OSError] = []
        present: set = set()
        scannable: Dict[str, str] = {}
        for dirpath, _dirnames, filenames in os.walk(
            local_folder, onerror=walk_errors.append
        ):
            relative_dir = os.path.relpath(dirpath, local_folder)
            skipped_dir = relative_dir != "." and any(
                self.SKIPPED_DIR_RE.match(part) for part in relative_dir.split(os.sep)
            )
            for name in filenames:
                full = os.path.join(dirpath, name)
                key = self._path_key(full)
                present.add(key)
                if skipped_dir or self.SKIPPED_FILE_RE.search(name):
                    continue
                if self._is_video_file(name):
                    scannable[key] = os.path.relpath(full, local_folder)
        if walk_errors:
            # A partial walk would report every unread file as missing
            self.logger.debug(
                f"[Phase 3] Skipping file check for {item['path']}: {walk_errors[0]}"
            )
            self._unread_folders.append(item["path"])
            return []

        tracked = {
            self._path_key(self._translate_path(record)): record for record in records
        }
        untracked = sorted(rel for key, rel in scannable.items() if key not in tracked)
        missing = sorted(
            os.path.relpath(record, item["path"])
            for key, record in tracked.items()
            if key not in present and not os.path.exists(self._translate_path(record))
        )

        issue_key = f"{item['instance_name']}_{item['media_id']}".replace(" ", "_")
        base = {
            "name": item["title"],
            "year": item.get("year"),
            "path": item["path"],
            "root_folder": item["root_folder"],
            "instance": item["instance_name"],
            "instance_type": item["instance_type"],
            "parent": {
                "title": item["title"],
                "year": item.get("year"),
                "path": item["path"],
                "media_id": item["media_id"],
                "instance": item["instance_name"],
                "instance_type": item["instance_type"],
            },
            "nested": None,
            "suggested_path": None,
            "suggested_action": "review",
        }
        issues: List[Dict[str, Any]] = []
        if untracked:
            self.logger.debug(f"  [UNTRACKED VIDEO] {item['path']}: {untracked}")
            issues.append(
                {
                    **base,
                    "id": f"extra_video_{issue_key}",
                    "type": "extra_video_in_folder",
                    "video_files": untracked,
                }
            )
        if missing:
            self.logger.debug(f"  [MISSING FILE] {item['path']}: {missing}")
            issues.append(
                {
                    **base,
                    "id": f"missing_file_{issue_key}",
                    "type": "missing_file",
                    "missing_files": missing,
                }
            )
        return issues

    def _detect_stray_files(
        self, media_by_type: Dict[str, List[Dict[str, Any]]]
    ) -> List[Dict[str, Any]]:
        """
        Phase 3: Walk ARR root folders on the filesystem and detect:
        - Directories not tracked by any media item (stray_folder)
        - Video files sitting directly in a root folder (stray_file)
        - Video files in a tracked movie/series folder the ARR has no record of (extra_video_in_folder)
        - ARR file records whose file is gone from disk (missing_file)
        """
        issues: List[Dict[str, Any]] = []

        for media_type, media_items in media_by_type.items():
            if self._cancelled() or not media_items:
                continue

            # Group items by root folder
            root_to_items: Dict[str, List[Dict[str, Any]]] = {}
            for item in media_items:
                raw_root = item.get("root_folder") or ""
                if not raw_root:
                    self.logger.warning(
                        f"[Phase 3] Skipping '{item.get('title', 'Unknown')}' "
                        "because ARR did not provide rootFolderPath."
                    )
                    continue
                root = os.path.normpath(raw_root)
                root_to_items.setdefault(root, []).append(item)

            for arr_root, items_in_root in root_to_items.items():
                if self._cancelled():
                    break

                local_root = self._translate_path(arr_root)

                if not os.path.isdir(local_root):
                    self.logger.debug(
                        f"[Phase 3] Root folder not accessible: {arr_root}"
                        + (
                            f" (translated to {local_root})"
                            if local_root != arr_root
                            else ""
                        )
                        + " — skipping filesystem scan"
                    )
                    continue

                # Build set of expected folder basenames for this root
                expected_folders = set()
                for item in items_in_root:
                    basename = self._normalize_fs_name(os.path.basename(item["path"]))
                    expected_folders.add(basename)

                self.logger.debug(
                    f"[Phase 3] Scanning root '{arr_root}' ({media_type}): "
                    f"{len(expected_folders)} tracked folders"
                )

                # Scan root folder children
                try:
                    children = os.listdir(local_root)
                except OSError as e:
                    self.logger.warning(
                        f"[Phase 3] Cannot list root '{local_root}': {e}"
                    )
                    continue

                stray_count = 0
                for child in children:
                    if self._cancelled():
                        break
                    child_path = os.path.join(local_root, child)

                    if os.path.isdir(child_path):
                        if self._normalize_fs_name(child) not in expected_folders:
                            stray_count += 1
                            # Map back to ARR path for display
                            arr_child_path = os.path.join(arr_root, child)
                            issue_key = f"{media_type}|folder|{arr_child_path}"
                            digest = hashlib.sha1(issue_key.encode("utf-8")).hexdigest()
                            issue_id = (f"stray_{media_type}_{digest[:12]}").replace(
                                " ", "_"
                            )
                            self.logger.debug(f"  [STRAY FOLDER] {arr_child_path}")
                            issues.append(
                                {
                                    "id": issue_id,
                                    "type": "stray_folder",
                                    "name": child,
                                    "path": arr_child_path,
                                    "root_folder": arr_root,
                                    "instance": items_in_root[0]["instance_name"],
                                    "instance_type": items_in_root[0]["instance_type"],
                                    "parent": None,
                                    "nested": None,
                                    "suggested_path": None,
                                    "suggested_action": "review",
                                }
                            )
                    elif os.path.isfile(child_path) and self._is_video_file(child):
                        stray_count += 1
                        arr_child_path = os.path.join(arr_root, child)
                        issue_key = f"{media_type}|file|{arr_child_path}"
                        digest = hashlib.sha1(issue_key.encode("utf-8")).hexdigest()
                        issue_id = f"stray_file_{media_type}_{digest[:12]}".replace(
                            " ", "_"
                        )
                        self.logger.debug(f"  [STRAY FILE] {arr_child_path}")
                        issues.append(
                            {
                                "id": issue_id,
                                "type": "stray_file",
                                "name": child,
                                "path": arr_child_path,
                                "root_folder": arr_root,
                                "instance": items_in_root[0]["instance_name"],
                                "instance_type": items_in_root[0]["instance_type"],
                                "parent": None,
                                "nested": None,
                                "suggested_path": None,
                                "suggested_action": "review",
                            }
                        )

                if media_type in ("movie", "series"):
                    for item in items_in_root:
                        if self._cancelled():
                            break
                        found = self._detect_file_mismatches(item)
                        stray_count += len(found)
                        issues.extend(found)

                self.logger.debug(f"[Phase 3] {arr_root}: {stray_count} issues found")

        if self._unread_folders:
            self._warn(
                f"File check skipped for {len(self._unread_folders)} folder(s) CHUB "
                f"could not fully read, e.g. {self._unread_folders[0]}."
            )
        self.logger.debug(f"[Phase 3] Total filesystem issues: {len(issues)}")
        return issues
