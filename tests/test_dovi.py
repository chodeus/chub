import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

from backend.util import dovi
from backend.util.public_error import public_reason

SAMPLES = Path(__file__).parent / "fixtures" / "dolby_vision"
# As dovi_tool 2.3.4 prints it.
SUMMARY = """Parsing RPU file...
Summary:
  Frames: 240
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
def tool(tmp_path, monkeypatch):
    """Put a stand-in dovi_tool on PATH; each call's arguments land in `calls`."""
    folder = tmp_path / "bin"
    folder.mkdir()
    calls = tmp_path / "calls"

    def install(extract="printf rpu > \"$7\"", info=":"):
        script = folder / "dovi_tool"
        script.write_text(
            "#!/bin/sh\n"
            f'echo "$*" >> "{calls}"\n'
            f'if [ "$1" = extract-rpu ]; then\n{extract}\nelse\n{info}\nfi\n'
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        return calls

    return install


def _prints(profile):
    return f"cat <<'EOF'\n{SUMMARY.format(profile=profile)}EOF"


@pytest.mark.parametrize(
    "profile, layer",
    [
        ("7 (FEL)", dovi.FEL),
        ("7 (MEL)", dovi.MEL),
        ("7 (FEL, MEL)", dovi.FEL),
        ("8", dovi.NONE),
        ("5", dovi.NONE),
    ],
)
def test_the_layer_comes_from_the_profile_line(tool, film, profile, layer):
    tool(info=_prints(profile))

    found = dovi.read_layer(film)

    assert found == layer


def test_two_profiles_in_one_file_still_name_the_layer(tool, film):
    tool(info=_prints("7 (FEL), 8").replace("Profile:", "Profiles:"))

    found = dovi.read_layer(film)

    assert found == dovi.FEL


def test_the_film_is_sampled_and_nothing_is_left_behind(tool, film):
    calls = tool(info=_prints("8"))

    dovi.read_layer(film)

    extract, info = calls.read_text().splitlines()
    rpu = extract.rsplit(" -o ", 1)[1]
    assert extract == f"extract-rpu -i {film} -l 240 -o {rpu}"
    assert info == f"info -i {rpu} -s"
    assert not os.path.exists(os.path.dirname(rpu))


def test_a_film_that_opens_with_mel_frames_is_read_further(tool, film):
    calls = tool(
        extract='printf %s "$5" > "$7"',
        info=f'if [ "$(cat "$3")" = 240 ]; then\n{_prints("7 (MEL)")}\nelse\n{_prints("7 (FEL, MEL)")}\nfi',
    )

    found = dovi.read_layer(film)

    assert found == dovi.FEL
    assert [line.split(" -l ")[1].split()[0] for line in calls.read_text().splitlines()[::2]] == ["240", "10000"]


@pytest.mark.parametrize("name", ["Film.2020.H.265.mp4", "Film.MKV", "Film.m2ts"])
def test_a_file_the_tool_cannot_open_is_named_as_such(tool, tmp_path, name):
    calls = tool(info=_prints("8"))
    (tmp_path / name).write_bytes(b"film")

    with pytest.raises(dovi.DoviError, match="only .mkv files can be read"):
        dovi.read_layer(str(tmp_path / name))

    assert not calls.exists()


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
        ("true", "echo '  Profile: 7 ()'", "7 ()"),
    ],
)
def test_a_failed_read_is_an_error_never_none(tool, film, extract, info, reason):
    tool(extract=extract, info=info)

    with pytest.raises(dovi.DoviError) as error:
        dovi.read_layer(film)

    assert reason in str(error.value)
    assert str(error.value) == str(error.value).strip()
    assert not isinstance(error.value, dovi.DoviToolMissing)


def test_a_tool_that_hangs_is_stopped(tool, film, monkeypatch):
    tool(extract="exec sleep 30")
    monkeypatch.setattr(dovi, "TIMEOUT_SECONDS", 0.2)

    with pytest.raises(dovi.DoviError, match="took over 0.2 seconds"):
        dovi.read_layer(film)


def test_a_film_chub_cannot_see_is_named(tool, tmp_path):
    calls = tool(info=_prints("8"))
    missing = str(tmp_path / "gone.mkv")

    with pytest.raises(dovi.DoviError, match="cannot see a file at .*gone.mkv"):
        dovi.read_layer(missing)

    assert not calls.exists()


def test_a_temp_folder_chub_cannot_use_is_not_a_missing_film(tool, film, tmp_path, monkeypatch):
    tool(info=_prints("8"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "gone"))

    with pytest.raises(dovi.DoviError, match="cannot use its temp folder") as error:
        dovi.read_layer(film)

    assert public_reason(error.value) == "the Dolby Vision layer could not be read"


def test_a_missing_tool_is_told_apart_from_a_bad_film(film, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(dovi.DoviToolMissing) as error:
        dovi.read_layer(film)

    assert public_reason(error.value) == "dovi_tool did not start"


# The image's smoke test reads the same samples with the tool it ships.
@pytest.mark.skipif(not shutil.which("dovi_tool"), reason="dovi_tool is not installed")
@pytest.mark.parametrize("sample, layer", [("fel", "fel"), ("mel", "mel"), ("p8", "none")])
def test_real_samples(sample, layer):
    found = dovi.read_layer(str(SAMPLES / f"{sample}.mkv"))

    assert found == layer
