"""Freeze the registered 200-person spike, including every E3 UNKNOWN as recorded."""

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

from s18_spike import validate_spike_directory  # noqa: E402

RESULTS = ROOT / "docs/results/s18-spike-2026-10-24"
SOURCE = "ce6772ffc181524e44421a2efa5d9210c104c548"


def _hours(name: str) -> int:
    artifact = json.loads((RESULTS / name).read_bytes())
    return artifact["run_bundle"]["final_quality"]["workload"]["hours"]["measure_minutes"]


def test_frozen_spike_is_hash_bound_and_keeps_e2_curve_and_e3_unknowns():
    raw = (RESULTS / "manifest.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "507532edf86db70e951108c073b42fe4956cb88196bd7bc7206912d7cd9d9224"
    )
    manifest = validate_spike_directory(RESULTS)
    assert manifest["source_commit"] == SOURCE
    assert manifest["protocol_id"] == "registered-200"
    assert manifest["completion_status"] == "complete"
    assert len(manifest["files"]) == 30
    for name, digest in manifest["files"].items():
        content = (RESULTS / name).read_bytes()
        assert b"\r\n" not in content
        assert "sha256:" + hashlib.sha256(content).hexdigest() == digest
    assert {row["trial_id"]: row["status"] for row in manifest["e2_results"]} == {
        row["trial_id"]: "time_limit" for row in manifest["e2_results"]
    }
    assert [_hours(row["file"]) for row in manifest["e2_results"]] == [
        57197,
        22127,
        64227,
        0,
        53156,
        22405,
        42286,
        0,
        57522,
        21956,
        59148,
        0,
        21460,
    ]
    assert [(row["status"], row["rescore_file"]) for row in manifest["e3_results"]] == [
        ("unknown", None)
    ] * 8
