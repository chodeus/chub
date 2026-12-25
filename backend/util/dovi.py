"""A film file's Dolby Vision profile and enhancement layer, read with hdrprobe and dovi_tool."""

import json
import os
import re
import subprocess
import tempfile
from typing import Any, Dict, NamedTuple

from backend.util.public_error import PublicError

FEL = "fel"
MEL = "mel"
NONE = "none"

# hdrprobe keeps the first layer it meets, and an opening logo could be MEL in a FEL film: look at seven minutes.
CONFIRM_FRAMES = 10_000
TIMEOUT_SECONDS = 300

_PROFILE_RE = re.compile(r"^\s*Profiles?: (.+)$", re.MULTILINE)


class DolbyVision(NamedTuple):
    """``layer`` is ``fel``, ``mel`` or ``none``; a film with two profiles or versions has "7.6 + 8"."""

    profiles: str
    layer: str
    cm_versions: str = ""
    brighter: bool = False  # by its mastering data, the full layer goes above the base layer


NOT_DOLBY_VISION = DolbyVision("", NONE)


class DoviError(PublicError):
    """This file's Dolby Vision data could not be read."""

    public = "the Dolby Vision data could not be read"


class DoviToolMissing(DoviError):
    """hdrprobe or dovi_tool did not start: CHUB's install is at fault, not the film."""

    public = "a Dolby Vision tool did not start"


def _run(tool: str, *args: str) -> str:
    try:
        result = subprocess.run(
            [tool, *args],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise DoviError(f"{tool} took over {TIMEOUT_SECONDS} seconds") from exc
    except OSError as exc:
        # from None: public_reason would name the cause, "not found", as if the film were gone.
        raise DoviToolMissing(f"{tool} did not start: {exc}") from None
    if result.returncode != 0:
        lines = [line.strip() for line in (result.stderr or result.stdout).splitlines()]
        # A panic ends with a "note:" on backtraces, after the line that says what went wrong.
        lines = [line for line in lines if line and not line.startswith("note:")]
        raise DoviError(lines[-1] if lines else f"{tool} exit code {result.returncode}")
    return result.stdout


def _profiles(found: Dict[str, Any]) -> str:
    """The profiles in the label, as "7.6 (FEL)" or "7 + 8", and those only the frames hold."""
    label = found["profile"]
    if found.get("compat_source") == "assumed":  # an 8.1 by convention: nothing in the film says .1
        label = label.split(".")[0]
    named = re.findall(r"\d+(?:\.\d+)?", label)
    if not named:
        raise DoviError(f"hdrprobe names no profile: {label}")
    known = {profile.split(".")[0] for profile in named}
    in_frames = map(str, found.get("mixed", {}).get("rpu_profile", []))
    return " + ".join(sorted([*named, *(p for p in in_frames if p not in known)], key=float))


def _above_base(track: Dict[str, Any], found: Dict[str, Any]) -> bool:
    """hdrprobe's own test for a brighter full layer, which it skips when it meets a MEL one first."""
    if "mastering_display" in found.get("mixed", {}):  # several: no single one to compare
        return False
    grade, base = (
        (part.get("mastering_display") or {}).get("max_luminance") or 0
        for part in (found, track.get("hdr") or {})
    )
    return base > 0 and grade > base * 1.1


def _probe(path: str) -> DolbyVision:
    """What hdrprobe finds; the layer is empty when only the container names one."""
    report = _run("hdrprobe", "--format", "ndjson", path)
    try:
        tracks = json.loads(report)["video_tracks"]
        track = next((t for t in tracks if "dolby_vision" in t), None)
        if track is None:
            raise DoviError("no Dolby Vision found in it")
        found = track["dolby_vision"]
        # A disc's layer data can be left in a film that has no second layer any more
        layer = (found.get("el_type") or "").lower() if found["el_present"] else NONE
        cm_versions = " + ".join(re.findall(r"\d+\.\d+", found.get("cm_version") or ""))
        brighter = "fel_brightness_expansion" in found or (layer == MEL and _above_base(track, found))
        return DolbyVision(_profiles(found), layer, cm_versions, brighter)
    except (ValueError, KeyError, TypeError) as exc:
        raise DoviError(f"hdrprobe gave no report CHUB can use: {exc!r}") from None


def _layer_in_frames(path: str) -> str:
    """The layer dovi_tool finds in the film's first ``CONFIRM_FRAMES`` frames."""
    try:
        with tempfile.TemporaryDirectory(prefix="chub-dovi-") as folder:
            rpu = os.path.join(folder, "rpu.bin")
            _run("dovi_tool", "extract-rpu", "-i", path, "-l", str(CONFIRM_FRAMES), "-o", rpu)
            summary = _run("dovi_tool", "info", "-i", rpu, "-s")
    except OSError as exc:
        # from None: as above, the cause would read as a missing film.
        raise DoviError(f"CHUB cannot use its temp folder: {exc}") from None
    match = _PROFILE_RE.search(summary)
    named = match.group(1) if match else ""
    if "FEL" in named:
        return FEL
    if "MEL" in named:
        return MEL
    if not named or "7" in named:
        raise DoviError(f"dovi_tool named no layer: {named or 'no profile line'}")
    return NONE


def read_dolby_vision(path: str) -> DolbyVision:
    """The Dolby Vision in a film the *arr says has it; an error when it can't be read."""
    if not os.path.isfile(path):
        raise DoviError(f"CHUB cannot see a file at {path}")
    film = _probe(path)
    layer = film.layer
    if not layer:
        layer = _layer_in_frames(path)
    # dovi_tool opens only .mkv, by its name in lower case
    elif layer == MEL and path.endswith(".mkv") and _layer_in_frames(path) == FEL:
        layer = FEL
    return film._replace(layer=layer, brighter=film.brighter and layer == FEL)
