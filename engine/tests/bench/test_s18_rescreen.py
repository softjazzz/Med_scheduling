"""Frozen 2026-10-13 screening is complete, independently validated, and not cherry-picked."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_experiment import (  # noqa: E402
    build_experiment_manifest,
    ci_mechanism_specs,
    screening_specs,
    select_for_matrix,
    validate_trial,
)

RESULTS = ROOT / "docs/results"
RESCREEN = RESULTS / "s18-stage4-rescreen-20261013"
SOURCE = "6c308170f8c049f1dc989f20d756153fdcd2b876"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_frozen_rescreen_preserves_all_successes_failures_and_original_objectives(monkeypatch):
    monkeypatch.chdir(ROOT)
    base = read(RESULTS / "s18-pressure-200-seed-0.json")
    variants = {
        name: read(RESULTS / f"s18-pressure-200-seed-0-t13-{name}.json")
        for name in ("monthly", "rolling", "combined")
    }
    specs = screening_specs(base, variants)
    paths = [
        Path("docs/results/s18-stage4-rescreen-20261013/trials") / f"{s.trial_id}.json"
        for s in specs
    ]
    manifest = read(RESCREEN / "manifest.json")
    rebuilt = build_experiment_manifest(specs, paths)
    assert manifest["trials"] == rebuilt["trials"]
    assert len(manifest["trials"]) == 24
    assert {row["source_commit"] for row in manifest["trials"]} == {SOURCE}
    assert manifest["selected_for_matrix"] == list(select_for_matrix(rebuilt)) == []
    assert sum(row["publishable"] for row in manifest["trials"]) == 15
    assert sum(row["status"] == "unknown" for row in manifest["trials"]) == 9
    for path in paths:
        trial = read(path)
        if trial["publishable"]:
            run = trial["run_bundle"]
            assert run["run"]["objective_observation_schema_version"] == "nsched-s18-objectives/v1"
            assert all(call["objective_delta"] in (None, 0) for call in run["solver_calls"])
        else:
            assert trial["telemetry"]["solver_calls"][0]["budget_s"] > 0
            assert trial["telemetry"]["engine_stats"]["build_time_s"] < 60
            assert trial["spec"]["factor"] == "t13"


def test_frozen_new_mechanism_retains_eight_real_validated_arms():
    bundle = read(RESCREEN / "ci-mechanism.json")
    specs = {spec.arm_id: spec for spec in ci_mechanism_specs()}
    assert bundle["source_commit"] == SOURCE
    assert [item["arm_id"] for item in bundle["trials"]] == list(specs)
    for item in bundle["trials"]:
        validate_trial(specs[item["arm_id"]], item["artifact"])
        assert item["artifact"]["publishable"] is True
        assert item["artifact"]["status"] == "optimal"
