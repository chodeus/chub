"""Every settings box edited as one entry per line saves, through the real save route."""

import re
from pathlib import Path

import pytest

pytest.importorskip("httpx")

from backend.api import config as config_router  # noqa: E402
from backend.util.config import ChubConfig  # noqa: E402
from tests.test_config_save_schedule_validation import make_client  # noqa: E402, F401

SCHEMA = Path(__file__).parents[1] / "frontend/src/utils/constants/settings_schema.js"


def _text_boxes():
    """``(module, setting)`` of each text box on the module settings pages."""
    module, found = None, []
    for block in re.split(r"\n(?=\s+key: ')", SCHEMA.read_text()):
        key = re.match(r"(\s+)key: '(\w+)'", block)
        if key and len(key[1]) == 8:
            module = key[2]
        elif key and "type: 'textarea'" in block:
            found.append((module, key[2]))
    return found


def test_the_schema_is_read():
    assert ("nohl", "exclude_movies") in _text_boxes()
    assert ("unmatched_assets", "ignore_titles") in _text_boxes()


@pytest.mark.parametrize("module, setting", _text_boxes())
@pytest.mark.parametrize(
    "typed, stored",
    [
        ("Crazy, Stupid, Love\n  Up \r\n\n", ["Crazy, Stupid, Love", "Up"]),
        ("", []),
        (["Up"], ["Up"]),
    ],
    ids=["lines", "emptied", "left as loaded"],
)
def test_a_text_box_is_saved_as_its_lines(make_client, module, setting, typed, stored):  # noqa: F811
    client, saves = make_client(config_router, ChubConfig())

    answer = client.post("/api/config", json={module: {setting: typed}})

    assert answer.status_code == 200, answer.text
    assert getattr(getattr(saves[0], module), setting) == stored
