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
    """``layer`` is ``fel``, ``mel`` or ``none``; ``profile`` is 0 for a film without a single one."""

    profile: int
    layer: str


NOT_DOLBY_VISION = DolbyVision(0, NONE)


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


def _profile(named: str) -> int:
    """The profile in a tool's words, such as "7.6 (FEL)"; 0 when they name several, as "7 + 8" does."""
    profiles = {int(number) for number in re.findall(r"(\d+)(?:\.\d+)?", named)}
    if not profiles:
        raise DoviError(f"no Dolby Vision profile named: {named or 'no profile line'}")
    return profiles.pop() if len(profiles) == 1 else 0


def _probe(path: str) -> Tuple[int, Optional[str]]:
    """The profile and layer hdrprobe finds; None for a layer that only the container names."""
    report = _run("hdrprobe", "--format", "ndjson", path)
    try:
        tracks = json.loads(report)["video_tracks"]
        found = next((t["dolby_vision"] for t in tracks if "dolby_vision" in t), None)
        if found is None:
            raise DoviError("no Dolby Vision found in it")
        profile = _profile(found["profile"])
        # A disc's layer data can be left in a film that has no second layer any more
        if not found["el_present"]:
            return profile, NONE
        return profile, found["el_type"].lower() if found.get("el_type") else None
    except (ValueError, KeyError, TypeError) as exc:
        raise DoviError(f"hdrprobe gave no report CHUB can use: {exc!r}") from None


def _first_frames(path: str) -> DolbyVision:
    """What dovi_tool finds in the film's first ``CONFIRM_FRAMES`` frames."""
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
    profile = _profile(named)
    if "FEL" in named:
        return DolbyVision(profile, FEL)
    if "MEL" in named:
        return DolbyVision(profile, MEL)
    if "7" in named:
        raise DoviError(f"dovi_tool named no layer: {named}")
    return DolbyVision(profile, NONE)


def read_dolby_vision(path: str) -> DolbyVision:
    """The profile and layer of a film the *arr calls Dolby Vision; an error when it can't be read."""
    if not os.path.isfile(path):
        raise DoviError(f"CHUB cannot see a file at {path}")
    profile, layer = _probe(path)
    if layer is None:
        return _first_frames(path)
    # dovi_tool opens only .mkv, by its name in lower case
    if layer == MEL and path.endswith(".mkv") and _first_frames(path).layer == FEL:
        layer = FEL
    return DolbyVision(profile, layer)
