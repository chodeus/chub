import json
import os
import re
import subprocess
from pathlib import Path

import requests

MANIFEST = Path(__file__).parents[2] / ".release-please-manifest.json"


def _read_base_version() -> str:
    """Read the current version from the release-please manifest."""
    return json.loads(MANIFEST.read_text())["."].strip()


def get_version() -> str:
    """Get the version string based on environment variables or git information."""
    base_version = _read_base_version()
    ci_build = os.getenv("BUILD_NUMBER")
    ci_branch = os.getenv("BRANCH")
    if ci_build and ci_branch:
        return f"{base_version}.{ci_branch}{ci_build}"

    try:
        branch = (
            subprocess.check_output(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
        commit_count = (
            subprocess.check_output(
                ["git", "rev-list", "--count", "HEAD"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
        return f"{base_version}.{branch}{commit_count}"
    except Exception:
        return base_version


# ----- what is actually published -------------------------------------------
GHCR_IMAGE = "chodeus/chub"
_GHCR_ACCEPT = ",".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
    )
)


def _image_tag() -> str:
    """Rolling tag this container tracks: :full with the extensions baked in, else the one its build names."""
    if os.getenv("CHUB_IMAGE_FLAVOR") == "full":
        return "full"
    return os.getenv("CHUB_ROLLING_TAG") or "latest"


def _published_build(logger, tag: str | None = None) -> int | None:
    """BUILD_NUMBER of the newest published image, or None if unknown.

    Every failure returns None, so an unreachable registry never raises a badge.
    """
    tag = tag or _image_tag()
    try:
        tok = requests.get(
            f"https://ghcr.io/token?scope=repository:{GHCR_IMAGE}:pull&service=ghcr.io",
            timeout=5,
        )
        if not tok.ok:
            logger.debug(f"GHCR token failed: {tok.status_code}")
            return None
        head = {
            "Authorization": f"Bearer {tok.json()['token']}",
            "Accept": _GHCR_ACCEPT,
        }
        man = requests.get(
            f"https://ghcr.io/v2/{GHCR_IMAGE}/manifests/{tag}", headers=head, timeout=5
        )
        if not man.ok:
            logger.debug(f"GHCR manifest {tag} failed: {man.status_code}")
            return None
        doc = man.json()
        if "manifests" in doc:  # multi-arch index; BUILD_NUMBER is per-build, not per-arch
            children = [
                m
                for m in doc["manifests"]
                if m.get("platform", {}).get("architecture") not in (None, "unknown")
            ]
            if not children:
                return None
            man = requests.get(
                f"https://ghcr.io/v2/{GHCR_IMAGE}/manifests/{children[0]['digest']}",
                headers=head,
                timeout=5,
            )
            if not man.ok:
                logger.debug(f"GHCR child manifest failed: {man.status_code}")
                return None
            doc = man.json()
        blob = requests.get(
            f"https://ghcr.io/v2/{GHCR_IMAGE}/blobs/{doc['config']['digest']}",
            headers=head,
            timeout=5,
        )
        if not blob.ok:
            logger.debug(f"GHCR config blob failed: {blob.status_code}")
            return None
        for entry in blob.json().get("config", {}).get("Env", []):
            if entry.startswith("BUILD_NUMBER="):
                return int(entry.split("=", 1)[1])
        return None
    except Exception as exc:
        logger.debug(f"Exception reading the published image: {exc}")
        return None


def _check_remote_version(local_version, branch, logger):

    raw_url = f"https://raw.githubusercontent.com/chodeus/chub/{branch}/.release-please-manifest.json"
    try:
        remote_manifest = requests.get(raw_url, timeout=5)
        if not remote_manifest.ok:
            logger.debug(
                f"Could not fetch remote manifest: {remote_manifest.status_code}"
            )
            return None, None, False
        remote_version_str = json.loads(remote_manifest.text)["."].strip()
    except Exception as e:
        logger.debug(f"Exception fetching manifest: {e}")
        return None, None, False

    build_count = _published_build(logger)
    if build_count is None:
        return remote_version_str, None, False

    remote_full = f"{remote_version_str}.{branch}{build_count}"

    # By build number only: main's manifest names a release before its image is out.
    local_parts = local_version.strip().split(".")
    local_build = re.search(r"\d+$", local_parts[3]) if len(local_parts) >= 4 else None
    return remote_full, build_count, bool(local_build) and build_count > int(local_build[0])


def check_for_update(logger) -> dict:
    """On-demand update check used by GET /api/version/check.

    Derives the branch from the local version, polls the remote manifest +
    commit count via `_check_remote_version`, and returns a summary the UI can
    render. Network failures degrade to `update_available=False` with whatever
    we managed to resolve (never raises).
    """
    local_version = get_version()
    local_parts = local_version.strip().split(".")
    branch = "main"
    if len(local_parts) >= 4:
        m = re.match(r"([a-zA-Z]+)", local_parts[3])
        if m:
            branch = m.group(1)

    remote_full, build_count, update_available = _check_remote_version(
        local_version, branch, logger
    )
    return {
        "local_version": local_version,
        "remote_version": remote_full,
        "branch": branch,
        "build_count": build_count,
        "update_available": bool(update_available),
        "checked": remote_full is not None,
    }


