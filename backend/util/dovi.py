"""A film file's Dolby Vision profile and enhancement layer, read with hdrprobe and dovi_tool."""

import json
import os
import re
import subprocess
import tempfile
from typing import NamedTuple, Optional, Tuple

from backend.util.public_error import PublicError

FEL = "fel"
MEL = "mel"
NONE = "none"

# hdrprobe keeps the first layer it meets, and an opening logo could be MEL in a FEL film: look at seven minutes.
CONFIRM_FRAMES = 10_000
TIMEOUT_SECONDS = 300

_PROFILE_RE = re.compile(r"^\s*Profiles?: (.+)$", re.MULTILINE)


class DolbyVision(NamedTuple):
    """``layer`` is ``fel``, ``mel`` or ``none``; ``profiles`` is "8", or "7 + 8" for a film with both."""

    profiles: str
    layer: str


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


def _probe(path: str) -> Tuple[str, Optional[str]]:
    """The profiles and layer hdrprobe finds; None for a layer that only the container names."""
    report = _run("hdrprobe", "--format", "ndjson", path)
    try:
        tracks = json.loads(report)["video_tracks"]
        found = next((t["dolby_vision"] for t in tracks if "dolby_vision" in t), None)
        if found is None:
            raise DoviError("no Dolby Vision found in it")
        # "7.6 (FEL)", or "7 + 8"; frames that hold several are listed apart when the container names one
        named = [found["profile"], *map(str, found.get("mixed", {}).get("rpu_profile", []))]
        numbers = {int(n) for n in re.findall(r"(\d+)(?:\.\d+)?", " ".join(named))}
        if not numbers:
            raise DoviError(f"hdrprobe names no profile: {found['profile']}")
        profiles = " + ".join(map(str, sorted(numbers)))
        # A disc's layer data can be left in a film that has no second layer any more
        if not found["el_present"]:
            return profiles, NONE
        return profiles, found["el_type"].lower() if found.get("el_type") else None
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
    """The profiles and layer of a film the *arr calls Dolby Vision; an error when it can't be read."""
    if not os.path.isfile(path):
        raise DoviError(f"CHUB cannot see a file at {path}")
    profiles, layer = _probe(path)
    if layer is None:
        layer = _layer_in_frames(path)
    # dovi_tool opens only .mkv, by its name in lower case
    elif layer == MEL and path.endswith(".mkv") and _layer_in_frames(path) == FEL:
        layer = FEL
    return DolbyVision(profiles, layer)
