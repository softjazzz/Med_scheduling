"""Freeze both the interruption and the complete, non-cherry-picked measurement."""

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_measurement import validate_measurement_directory  # noqa: E402

SOURCE = "e92615b4b97cf48f54109c5f14841ca9e2b927d6"
FIRST = ROOT / "docs/results/s18-step1-measurement-20261013"
SECOND = ROOT / "docs/results/s18-step1-measurement-20261014-batch2"


def test_interrupted_measurement_preserves_twenty_results_and_original_bytes():
    raw = (FIRST / "manifest.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "08f316b554fe0eb219f211c952d320e9fd349c73034ad49fb97f18d86f277fdb"
    )
    manifest = json.loads(raw)
    assert manifest["source_commit"] == SOURCE
    assert manifest["completion_status"] == "incomplete"
    assert len(manifest["trial_results"]) == 20
    assert manifest["count_results"] == []
    assert len(manifest["files"]) == 28
    for name, expected in manifest["files"].items():
        artifact = (FIRST / name).read_bytes()
        assert b"\r\n" not in artifact
        assert "sha256:" + hashlib.sha256(artifact).hexdigest() == expected


def test_complete_measurement_validates_all_results_without_hiding_failures_or_overrun():
    raw = (SECOND / "manifest.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "92ff5e31204c51a2cd93e145576ffad9f5e127301bd3de3715d702e745a2ec33"
    )
    manifest = validate_measurement_directory(SECOND)
    assert manifest["source_commit"] == SOURCE
    assert manifest["completion_status"] == "complete"
    assert len(manifest["trial_results"]) == 30
    assert len(manifest["count_results"]) == 7
    assert len(manifest["files"]) == 45
    # Preserve the known deadline deviation, NOT a relaxed acceptance threshold.
    assert manifest["count_elapsed_s"] > manifest["count_controls"]["total_time_limit_s"]
    for name in manifest["files"]:
        assert b"\r\n" not in (SECOND / name).read_bytes()
    trials = [json.loads((SECOND / row["file"]).read_bytes()) for row in manifest["trial_results"]]
    assert Counter(t["status"] for t in trials) == {
        "optimal": 1,
        "time_limit": 26,
        "unknown": 3,
    }
    assert [t["spec"]["trial_id"] for t in trials if not t["publishable"]] == [
        "m0-search-4",
        "m0-search-7",
        "m0-search-9",
    ]
    large = [t["run_bundle"] for t in trials[20:] if t["publishable"]]
    assert median(q["final_quality"]["workload"]["hours"]["measure_minutes"] for q in large) == (
        73966
    )
    assert (
        median(q["final_quality"]["soft_consistency"]["objective_vector"]["high"] for q in large)
        == 74686
    )
    deltas = {
        (t["spec"]["trial_id"], c["tier"]): c["objective_delta"]
        for t in trials
        if t["publishable"]
        for c in t["run_bundle"]["solver_calls"]
        if c["response_objective_status"] == "response_above_solution"
    }
    assert deltas == {
        ("m0-search-2", "high"): 8531,
        ("m0-search-3", "high"): 5280,
        ("m0-search-5", "high"): 7866,
    }
    count = json.loads((SECOND / "count-200-seed-0.json").read_bytes())
    assert count["lb_hours"]["status"] == count["lb_high"]["status"] == "OPTIMAL"
    assert count["lb_hours"]["best_value"] == 21321
    assert count["lb_high"]["best_value"] == 21381
    assert Counter(c["status"] for c in count["tradeoff"]) == {
        "OPTIMAL": 28,
        "FEASIBLE": 1,
        "not_run": 41,
    }
