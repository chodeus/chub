import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from backend.util import dovi
from backend.util.public_error import public_reason

SAMPLES = Path(__file__).parent / "fixtures" / "dolby_vision"
# As hdrprobe 1.1.0 prints it, as far as these tests need it.
FEL_VISION = {"profile": "7.6 (FEL)", "el_present": True, "rpu_present": True, "el_type": "FEL", "rpu_count": 16}
MEL_VISION = {**FEL_VISION, "profile": "7.6 (MEL)", "el_type": "MEL"}
WEB_VISION = {"profile": "8.1", "el_present": False, "rpu_present": True, "rpu_count": 16}
BRIGHTER = {"bl_max_nits": 1000.0, "rpu_max_nits": 4000.0}
# As dovi_tool 2.3.4 prints it.
SUMMARY = """Parsing RPU file...
Summary:
  Frames: 10000
  Profile: {profile}
  DM version: 1 (CM v2.9)
  Scene/shot count: 2
"""
# And how it stops on a film it may not open, with exit code 101.
PANIC = """
thread 'main' (35553331) panicked at src/dovi/mod.rs:54:38:
No file found: Os { code: 13, kind: PermissionDenied, message: "Permission denied" }
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace
"""


@pytest.fixture
def film(tmp_path):
    path = tmp_path / "Film (2020).mkv"
    path.write_bytes(b"film")
    return str(path)


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Put stand-ins for both tools on PATH; each call's name and arguments land in the returned file."""
    folder = tmp_path / "bin"
    folder.mkdir()
    calls = tmp_path / "calls"

    def install(probe=":", extract='printf rpu > "$7"', info=":"):
        bodies = {
            "hdrprobe": probe,
            "dovi_tool": f'if [ "$1" = extract-rpu ]; then\n{extract}\nelse\n{info}\nfi',
        }
        for name, body in bodies.items():
            script = folder / name
            script.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\n{body}\n')
            script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        return calls

    return install


def _reports(*visions):
    """hdrprobe's one line for a film with one video track per item; None is a track without Dolby Vision."""
    tracks = [{"codec": "HEVC", **({"dolby_vision": vision} if vision else {})} for vision in visions]
    return f"cat <<'EOF'\n{json.dumps({'hdrprobe_schema_version': '3.1', 'video_tracks': tracks})}\nEOF"


def _mastered(grade, base, **vision):
    """A MEL answer with the peak of the layer data and of the picture under it, in nits."""
    peak = {"mastering_display": {"max_luminance": grade}}
    track = {"hdr": {"mastering_display": {"max_luminance": base}}, "dolby_vision": {**MEL_VISION, **peak, **vision}}
    return f"cat <<'EOF'\n{json.dumps({'video_tracks': [track]})}\nEOF"


def _prints(profile):
    return f"cat <<'EOF'\n{SUMMARY.format(profile=profile)}EOF"


@pytest.mark.parametrize(
    "vision, found",
    [
        (FEL_VISION, ("7.6", dovi.FEL)),
        (WEB_VISION, ("8.1", dovi.NONE)),
        ({**WEB_VISION, "profile": "5.0"}, ("5.0", dovi.NONE)),
        ({**WEB_VISION, "profile": "10"}, ("10", dovi.NONE)),
        # Its frames hold two profiles, and the container names one of them or none
        ({**FEL_VISION, "mixed": {"rpu_profile": [7, 8]}}, ("7.6 + 8", dovi.FEL)),
        ({**WEB_VISION, "profile": "5 + 8", "mixed": {"rpu_profile": [5, 8]}}, ("5 + 8", dovi.NONE)),
        # The .1 of the first is hdrprobe's guess
        ({**WEB_VISION, "compat_source": "assumed"}, ("8", dovi.NONE)),
        ({**WEB_VISION, "compat_source": "inferred"}, ("8.1", dovi.NONE)),
        ({**WEB_VISION, "cm_version": "CM v4.0"}, ("8.1", dovi.NONE, "4.0")),
        ({**WEB_VISION, "cm_version": "CM v2.9 + v4.0"}, ("8.1", dovi.NONE, "2.9 + 4.0")),
        ({**FEL_VISION, "fel_brightness_expansion": BRIGHTER}, ("7.6", dovi.FEL, "", True)),
        # A disc's data left in a file that has no second layer any more
        (
            {**WEB_VISION, "el_type": "FEL", "fel_brightness_expansion": BRIGHTER},
            ("8.1", dovi.NONE),
        ),
    ],
)
def test_one_look_tells_what_the_film_holds(tools, film, vision, found):
    calls = tools(probe=_reports(vision))

    seen = dovi.read_dolby_vision(film)
    assert seen == dovi.DolbyVision(*found)

    assert calls.read_text().splitlines() == [f"hdrprobe --format ndjson {film}"]


def test_the_track_with_dolby_vision_is_the_one_that_counts(tools, film):
    tools(probe=_reports(None, WEB_VISION))

    seen = dovi.read_dolby_vision(film)
    assert seen == dovi.DolbyVision("8.1", dovi.NONE)


@pytest.mark.parametrize(
    "profile, layer",
    [
        ("7 (MEL)", dovi.MEL),
        ("7 (FEL, MEL)", dovi.FEL),
        ("7 (FEL), 8", dovi.FEL),
        ("8", dovi.MEL),  # hdrprobe met the layer later in the film
    ],
)
def test_a_mel_answer_is_checked_over_more_of_the_film(tools, film, profile, layer):
    calls = tools(probe=_reports(MEL_VISION), info=_prints(profile))

    seen = dovi.read_dolby_vision(film)
    assert seen == dovi.DolbyVision("7.6", layer)

    _probe, extract, info = calls.read_text().splitlines()
    rpu = extract.rsplit(" -o ", 1)[1]
    assert extract == f"dovi_tool extract-rpu -i {film} -l 10000 -o {rpu}"
    assert info == f"dovi_tool info -i {rpu} -s"
    assert not os.path.exists(os.path.dirname(rpu))


@pytest.mark.parametrize(
    "probe, profile, brighter",
    [
        (_mastered(4000.0, 1000.0), "7 (FEL, MEL)", True),
        (_mastered(1100.0, 1000.0), "7 (FEL, MEL)", False),  # hdrprobe allows 10% for rounding
        (_mastered(1101.0, 1000.0), "7 (FEL, MEL)", True),
        (_mastered(4000.0, 0.0), "7 (FEL, MEL)", False),
        (_mastered(4000.0, 1000.0), "7 (MEL)", False),
        (_mastered(4000.0, 1000.0, mixed={"mastering_display": [{"max_luminance": 1000.0}]}), "7 (FEL)", False),
        (_reports(MEL_VISION), "7 (FEL, MEL)", False),
    ],
)
def test_a_full_layer_after_a_mel_one_can_be_brighter_too(tools, film, probe, profile, brighter):
    tools(probe=probe, info=_prints(profile))

    seen = dovi.read_dolby_vision(film)
    assert seen.brighter is brighter


@pytest.mark.parametrize("name", ["Film.2020.H.265.mp4", "Film.MKV", "Film.m2ts"])
@pytest.mark.parametrize("vision, layer", [(FEL_VISION, dovi.FEL), (MEL_VISION, dovi.MEL)])
def test_a_film_dovi_tool_cannot_open_is_read_too(tools, tmp_path, name, vision, layer):
    path = tmp_path / name
    path.write_bytes(b"film")
    calls = tools(probe=_reports(vision))

    seen = dovi.read_dolby_vision(str(path))
    assert seen == dovi.DolbyVision("7.6", layer)

    assert calls.read_text().splitlines() == [f"hdrprobe --format ndjson {path}"]


@pytest.mark.parametrize(
    "profile, layer",
    [("8", dovi.NONE), ("7 (FEL)", dovi.FEL), ("7 (MEL)", dovi.MEL), ("7 (FEL), 8", dovi.FEL)],
)
def test_dovi_tool_finds_the_layer_when_only_the_container_names_one(tools, film, profile, layer):
    tools(probe=_reports({"profile": "7.6", "el_present": True}), info=_prints(profile))

    seen = dovi.read_dolby_vision(film)
    assert seen == dovi.DolbyVision("7.6", layer)


@pytest.mark.parametrize(
    "probe, reason",
    [
        ("echo 'error: /f.mkv: demux failed: no Segment element' >&2; exit 2", "no Segment element"),
        ("exit 3", "hdrprobe exit code 3"),
        (":", "hdrprobe gave no report"),
        ("echo '{\"video_tracks\": [{\"dolby_vision\": {}}]}'", "hdrprobe gave no report"),
        (_reports(None), "no Dolby Vision found in it"),
        (_reports({**WEB_VISION, "profile": "new"}), "hdrprobe names no profile: new"),
    ],
)
def test_a_failed_look_is_an_error_never_none(tools, film, probe, reason):
    tools(probe=probe)

    with pytest.raises(dovi.DoviError) as error:
        dovi.read_dolby_vision(film)

    assert reason in str(error.value)
    assert not isinstance(error.value, dovi.DoviToolMissing)


@pytest.mark.parametrize(
    "extract, info, reason",
    [
        ("echo 'Error: Invalid PPS index' >&2; exit 1", ":", "Error: Invalid PPS index"),
        (f"cat >&2 <<'EOF'\n{PANIC}EOF\nexit 101", ":", "Permission denied"),
        ("printf 'Error: None\\n\\nCaused by:\\n    failed to fill whole buffer\\n' >&2; exit 1", ":",
         "failed to fill whole buffer"),
        ("exit 3", ":", "dovi_tool exit code 3"),
        ("true", "echo 'Error: bad RPU' >&2; exit 1", "Error: bad RPU"),
        ("true", "echo 'Summary:'", "no profile line"),
        ("true", "echo '  Profile: 7'", "named no layer: 7"),
    ],
)
def test_a_mel_answer_that_cannot_be_checked_is_an_error(tools, film, extract, info, reason):
    tools(probe=_reports(MEL_VISION), extract=extract, info=info)

    with pytest.raises(dovi.DoviError) as error:
        dovi.read_dolby_vision(film)

    assert reason in str(error.value)
    assert str(error.value) == str(error.value).strip()
    assert not isinstance(error.value, dovi.DoviToolMissing)


def test_a_tool_that_hangs_is_stopped(tools, film, monkeypatch):
    tools(probe="exec sleep 30")
    monkeypatch.setattr(dovi, "TIMEOUT_SECONDS", 0.2)

    with pytest.raises(dovi.DoviError, match="hdrprobe took over 0.2 seconds"):
        dovi.read_dolby_vision(film)


def test_a_film_chub_cannot_see_is_named(tools, tmp_path):
    calls = tools(probe=_reports(WEB_VISION))
    missing = str(tmp_path / "gone.mkv")

    with pytest.raises(dovi.DoviError, match="cannot see a file at .*gone.mkv"):
        dovi.read_dolby_vision(missing)

    assert not calls.exists()


def test_a_temp_folder_chub_cannot_use_is_not_a_missing_film(tools, film, tmp_path, monkeypatch):
    tools(probe=_reports(MEL_VISION), info=_prints("7 (MEL)"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "gone"))

    with pytest.raises(dovi.DoviError, match="cannot use its temp folder") as error:
        dovi.read_dolby_vision(film)

    assert public_reason(error.value) == "the Dolby Vision data could not be read"


@pytest.mark.parametrize("missing, named", [(("hdrprobe", "dovi_tool"), "hdrprobe"), (("dovi_tool",), "dovi_tool")])
def test_a_missing_tool_is_told_apart_from_a_bad_film(tools, film, tmp_path, monkeypatch, missing, named):
    tools(probe=f"/bin/{_reports(MEL_VISION)}")
    for name in missing:
        (tmp_path / "bin" / name).unlink()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    with pytest.raises(dovi.DoviToolMissing, match=f"{named} did not start") as error:
        dovi.read_dolby_vision(film)

    assert public_reason(error.value) == "a Dolby Vision tool did not start"


# The image's smoke test reads the same samples with the tools it ships.
@pytest.mark.skipif(
    not (shutil.which("hdrprobe") and shutil.which("dovi_tool")), reason="hdrprobe and dovi_tool are not installed"
)
@pytest.mark.parametrize(
    "sample, found",
    [
        ("fel", ("7.6", "fel", "2.9", False)),
        ("fel_brighter", ("7.6", "fel", "2.9", True)),
        ("mel", ("7.6", "mel", "4.0", False)),
        ("mel_then_fel", ("7.6", "fel", "2.9 + 4.0", False)),
        ("mel_then_fel_brighter", ("7.6", "fel", "2.9 + 4.0", True)),
        ("fel_then_p8", ("7 + 8", "fel", "2.9 + 4.0", False)),
        ("fel_then_p8_named_p7", ("7.6 + 8", "fel", "2.9 + 4.0", False)),
        ("p8", ("8.1", "none", "4.0", False)),
        ("p8_named_p7", ("7.6", "none", "4.0", False)),
    ],
)
def test_real_samples(sample, found):
    seen = dovi.read_dolby_vision(str(SAMPLES / f"{sample}.mkv"))
    assert seen == found
