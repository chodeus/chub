"""Tests for backend.api.jobs._enrich_jobs — module_name + trigger derivation
from the job payload's `origin` (drives the Jobs page TRIGGER column)."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.api.jobs import _enrich_jobs  # noqa: E402


def test_enrich_maps_origin_to_trigger():
    jobs = [
        {
            "type": "module_run",
            "payload": json.dumps({"module_name": "labelarr", "origin": "scheduled"}),
        },
        {
            "type": "module_run",
            "payload": json.dumps({"module_name": "nestarr", "origin": "web"}),
        },
        {
            "type": "module_run",
            "payload": json.dumps({"module_name": "x", "origin": "cli"}),
        },
        {"type": "webhook", "payload": "{}"},
    ]
    out = _enrich_jobs(jobs)
    assert out[0]["trigger"] == "scheduled"
    assert out[0]["module_name"] == "labelarr"
    assert out[1]["trigger"] == "manual"  # web -> manual
    assert out[2]["trigger"] == "manual"  # cli -> manual
    assert out[3]["trigger"] == "webhook"


def test_enrich_unknown_origin_falls_back_to_manual():
    jobs = [{"type": "module_run", "payload": json.dumps({"module_name": "m"})}]
    out = _enrich_jobs(jobs)
    assert out[0]["trigger"] == "manual"


@pytest.mark.parametrize(
    ("job_type", "payload", "trigger"),
    [
        ("media_sync", {"origin": "scheduled"}, "scheduled"),
        ("module_run", {"module_name": "labelarr", "origin": "tagarr"}, "tagarr"),
        ("poster_rename", {"media_items": [{"title": "Harbor"}]}, "webhook"),
        ("webhook", {"origin": {"client_host": "10.0.0.5"}}, "webhook"),
        ("plex_metadata_scan", {"plex_path": "/plex"}, "manual"),
        ("cache_refresh", None, "manual"),
    ],
)
def test_enrich_names_what_started_each_kind_of_job(job_type, payload, trigger):
    job = {"type": job_type, "payload": json.dumps(payload)}
    assert _enrich_jobs([job])[0]["trigger"] == trigger
