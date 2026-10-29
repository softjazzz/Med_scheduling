"""Freeze the complete F batch, including G4 failure and precise budget evidence."""

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

from s18_feasibility_budget import validate_directory  # noqa: E402

RESULTS = ROOT / "docs/results/s18-feasibility-budget-20261023"
SOURCE = "d7058aef761c4063f66c253a206dfc58298d6f33"


def test_frozen_f_batch_checks_every_roster_and_keeps_failed_promotion_gate():
    raw = (RESULTS / "manifest.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "68ba6a1ef8655e7ae41134fdd83ee4133efc2fa2448fc51ebbd874da8a5b1d39"
    )
    manifest = validate_directory(RESULTS)
    assert manifest["source_commit"] == SOURCE
    assert manifest["completion_status"] == "complete"
    assert len(manifest["trials"]) == len(manifest["files"]) == 30
    assert manifest["gates"] == {"G1": True, "G2": True, "G3": True, "G4": False, "G5": True}
    artifacts = []
    for row in manifest["trials"]:
        name = row["file"]
        content = (RESULTS / name).read_bytes()
        assert b"\r\n" not in content
        assert "sha256:" + hashlib.sha256(content).hexdigest() == manifest["files"][name]
        artifacts.append(json.loads(content))
    assert Counter(t["status"] for t in artifacts) == {"time_limit": 29, "optimal": 1}
    assert all(t["publishable"] for t in artifacts)
    assert Counter(t["spec"]["feasibility_budget"] for t in artifacts) == {
        "tier_share": 10,
        "remaining": 20,
    }
    for t in artifacts:
        run = t["run_bundle"]
        assert run["run"]["source_commit"] == SOURCE
        mode = t["spec"]["feasibility_budget"]
        assert (
            run["run"]["feasibility_budget"]
            == run["engine_stats"]["feasibility_budget_mode"]
            == mode
        )
        if mode == "remaining":
            assert (
                run["solver_calls"][0]["budget_s"]
                == run["engine_stats"]["feasibility_remaining_before_s"]
            )
    hours = [
        t["run_bundle"]["final_quality"]["workload"]["hours"]["measure_minutes"]
        for t in artifacts[20:]
    ]
    assert hours == [0, 0, 0, 0, 0, 0, 77, 759, 1517, 0]
