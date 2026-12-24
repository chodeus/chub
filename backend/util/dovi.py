"""Which Dolby Vision layer a film file carries, read with dovi_tool."""

import os
import re
import subprocess
import tempfile

from backend.util.public_error import PublicError

FEL = "fel"
MEL = "mel"
NONE = "none"

# About ten seconds of film. Finding the video takes most of the time, not reading it.
SAMPLE_FRAMES = 240
# Each frame names its own layer, so an opening logo could be MEL in a FEL film: look at seven minutes.
CONFIRM_FRAMES = 10_000
TIMEOUT_SECONDS = 300

_PROFILE_RE = re.compile(r"^\s*Profiles?: (.+)$", re.MULTILINE)


class DoviError(PublicError):
    """This file's Dolby Vision layer could not be read."""

    public = "the Dolby Vision layer could not be read"


class DoviToolMissing(DoviError):
    """dovi_tool did not start, so no file can be read."""

    public = "dovi_tool did not start"


def _run(*args: str) -> str:
    try:
        result = subprocess.run(
            ["dovi_tool", *args],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise DoviError(f"dovi_tool took over {TIMEOUT_SECONDS} seconds") from exc
    except OSError as exc:
        # from None: public_reason would name the cause, "not found", as if the film were gone.
        raise DoviToolMissing(f"dovi_tool did not start: {exc}") from None
    if result.returncode != 0:
        lines = [line.strip() for line in (result.stderr or result.stdout).splitlines()]
        # A panic ends with a "note:" on backtraces, after the line that says what went wrong.
        lines = [line for line in lines if line and not line.startswith("note:")]
        raise DoviError(lines[-1] if lines else f"dovi_tool exit code {result.returncode}")
    return result.stdout


def _sample(path: str, frames: int) -> str:
    """The layer named by the film's first ``frames`` frames."""
    try:
        with tempfile.TemporaryDirectory(prefix="chub-dovi-") as folder:
            rpu = os.path.join(folder, "rpu.bin")
            _run("extract-rpu", "-i", path, "-l", str(frames), "-o", rpu)
            summary = _run("info", "-i", rpu, "-s")
    except OSError as exc:
        # from None: as above, the cause would read as a missing film.
        raise DoviError(f"CHUB cannot use its temp folder: {exc}") from None
    match = _PROFILE_RE.search(summary)
    profile = match.group(1) if match else ""
    if "FEL" in profile:
        return FEL
    if "MEL" in profile:
        return MEL
    if not profile or "7" in profile:
        raise DoviError(f"dovi_tool named no layer: {profile or 'no profile line'}")
    return NONE


def read_layer(path: str) -> str:
    """``fel``, ``mel``, or ``none`` for Dolby Vision without an enhancement layer."""
    # dovi_tool fails the same way on a file without Dolby Vision, so never read that as ``none``.
    if not os.path.isfile(path):
        raise DoviError(f"CHUB cannot see a file at {path}")
    if not path.endswith(".mkv"):  # dovi_tool goes by the name, in lower case
        raise DoviError("only .mkv files can be read")
    layer = _sample(path, SAMPLE_FRAMES)
    return _sample(path, CONFIRM_FRAMES) if layer == MEL else layer
