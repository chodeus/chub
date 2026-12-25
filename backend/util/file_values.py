"""Words for what a media file holds, from what its *arr already read out of it."""

import re
from typing import Any, Dict, List, Set

from backend.util.dovi import DolbyVision

_RANGES = {"DV": "dolby-vision", "HDR10PLUS": "hdr10plus", "HDR10": "hdr10", "HLG": "hlg"}
# The *arrs name a codec after the encoder when they know it
_VIDEO_CODECS = {
    "HEVC": "hevc",
    "H265": "hevc",
    "X265": "hevc",
    "AVC": "avc",
    "H264": "avc",
    "X264": "avc",
    "AV1": "av1",
}
_AUDIO_CODECS = {
    "TRUEHD ATMOS": ("truehd", "atmos"),
    "TRUEHD": ("truehd",),
    "DTS-X": ("dts-x",),
    "DTS-HD MA": ("dts-hd-ma",),
    "DTS-HD HRA": ("dts",),
    "DTS-ES": ("dts",),
    "DTS EXPRESS": ("dts",),
    "DTS 96/24": ("dts",),
    "DTS": ("dts",),
    "EAC3 ATMOS": ("dd-plus", "atmos"),
    "EAC3": ("dd-plus",),
    "AC3": ("dd",),
    "AAC": ("aac",),
    "HE-AAC": ("aac",),
    "XHE-AAC": ("aac",),
    "FLAC": ("flac",),
}
_LOSSLESS_CODECS = {
    "TRUEHD ATMOS", "TRUEHD", "DTS-X", "DTS-HD MA", "FLAC", "ALAC", "PCM", "APE", "WAVPACK",
}  # fmt: skip
_LOSSY_CODECS = {
    "DTS-HD HRA", "DTS-ES", "DTS EXPRESS", "DTS 96/24", "DTS", "EAC3 ATMOS", "EAC3", "AC3",
    "AAC", "HE-AAC", "XHE-AAC", "MP1", "MP2", "MP3", "OPUS", "OGG", "VORBIS", "WMA",
}  # fmt: skip

VIDEO_VALUES = [*_RANGES.values(), "sdr", *dict.fromkeys(_VIDEO_CODECS.values())]
# What no *arr tells: CHUB reads it from the film itself. Only profiles 8, 10 and 20 have more than one variant.
_PROFILES = "0 1 2 3 4 5 6 7 8 8.1 8.2 8.4 9 10 10.0 10.1 10.2 10.4 20 20.0 20.4".split()
DOLBY_VISION_VALUES = [
    *(f"dv-p{profile.replace('.', '-')}" for profile in _PROFILES),
    "dv-cm2-9",
    "dv-cm4-0",
    "dv-fel-brighter",
]
AUDIO_VALUES = ["lossless", "lossy", *dict.fromkeys(v for found in _AUDIO_CODECS.values() for v in found)]


def tag_label(text: str) -> str:
    """``text`` as a tag label Radarr and Sonarr accept: a-z, 0-9 and dashes."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def group_value(name: str) -> str:
    """A release group as a value that can't be taken for a codec of the same name."""
    return f"group:{tag_label(name)}"


def is_analysed(file: Dict[str, Any]) -> bool:
    """Whether the *arr could read the file; Lidarr calls the codec of one it could not Unknown."""
    info = file.get("mediaInfo")
    return bool(info) and info.get("audioCodec") != "Unknown"


def file_values(file: Dict[str, Any]) -> Set[str]:
    """Every value known to hold for one file."""
    values: Set[str] = set()
    if file.get("releaseGroup"):
        values.add(group_value(file["releaseGroup"]))
    if not is_analysed(file):
        return values
    info = file["mediaInfo"]
    audio = (info.get("audioCodec") or "").upper()
    values.update(_AUDIO_CODECS.get(audio, ()))
    # A codec listed in neither gets neither value
    if audio in _LOSSLESS_CODECS:
        values.add("lossless")
    if audio in _LOSSY_CODECS:
        values.add("lossy")
    ranges = (info.get("videoDynamicRangeType") or "").upper().split()
    values.update(_RANGES[r] for r in ranges if r in _RANGES)
    if not ranges:
        values.add("sdr")
    codec = (info.get("videoCodec") or "").upper()
    if codec in _VIDEO_CODECS:
        values.add(_VIDEO_CODECS[codec])
    return values


def dolby_vision_values(film: DolbyVision) -> Set[str]:
    """Every value known to hold for one film's Dolby Vision."""
    profiles = film.profiles.split(" + ")
    values = {f"dv-p{profile.split('.')[0]}" for profile in profiles}
    values.update(tag_label(f"dv-p{profile}") for profile in profiles)
    values.update(tag_label(f"dv-cm{version}") for version in film.cm_versions.split(" + "))
    if film.brighter:
        values.add("dv-fel-brighter")
    return values.intersection(DOLBY_VISION_VALUES)


def possible_values(file: Dict[str, Any]) -> Set[str]:
    """Every value one file may turn out to hold: any video or audio value until it is analysed."""
    return file_values(file) | (set() if is_analysed(file) else {*VIDEO_VALUES, *AUDIO_VALUES})


def shared_values(files: List[Set[str]]) -> Set[str]:
    """The values all of an item's files share, and ``lossy`` when even one file is."""
    shared = set.intersection(*files) if files else set()
    return shared | {v for values in files for v in values if v == "lossy"}
