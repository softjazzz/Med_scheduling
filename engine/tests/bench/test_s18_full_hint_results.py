"""Freeze all approved full-hint repeats, including their fairness regression."""

import json
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_experiment import (  # noqa: E402
    build_experiment_manifest,
    full_hint_ci_specs,
    full_hint_specs,
    select_for_matrix,
    validate_trial,
)

RESULTS = ROOT / "docs/results/s18-full-solution-hint-20261013"
SOURCE = "5de78aab6d0ddd47cf04f2170e083635a39389ef"


def test_frozen_full_hint_ci_has_both_real_validated_mechanisms():
    bundle = json.loads((RESULTS / "ci-mechanism.json").read_text(encoding="utf-8"))
    specs = full_hint_ci_specs()
    assert bundle["schema_version"] == "nsched-s18-full-hint-ci/v1"
    assert bundle["source_commit"] == SOURCE
    assert [row["arm_id"] for row in bundle["trials"]] == [spec.arm_id for spec in specs]
    for spec, row in zip(specs, bundle["trials"], strict=True):
        artifact = row["artifact"]
        assert artifact["spec"]["source_commit"] == SOURCE
        assert artifact["status"] == "optimal"
        assert artifact["schema_version"] == "nsched-s18-trial/v2"
        validate_trial(spec, artifact)
        run = artifact["run_bundle"]
        assert run["final_quality"]["soft_consistency"]["objective_vector"] == {
            "high": 11520,
            "normal": 0,
            "low": 0,
        }
        expected = 819 if spec.arm_id == "baseline" else 941
        assert [call["hint_variable_count"] for call in run["solver_calls"]] == [0, expected]


def test_frozen_full_hint_screening_keeps_all_repeats_and_fairness_tradeoff(monkeypatch):
    base = json.loads(
        (ROOT / "docs/results/s18-pressure-200-seed-0.json").read_text(encoding="utf-8")
    )
    specs = full_hint_specs(base)
    paths = [(RESULTS / f"{spec.trial_id}.json").relative_to(ROOT) for spec in specs]
    manifest = json.loads((RESULTS / "manifest.json").read_text(encoding="utf-8"))
    monkeypatch.chdir(ROOT)
    rebuilt = build_experiment_manifest(specs, paths)
    assert manifest["registration"] == "nsched-s18-full-hint-screening/v1"
    assert manifest["trials"] == rebuilt["trials"]
    assert manifest["selected_for_matrix"] == list(select_for_matrix(rebuilt)) == ["hint-full"]
    assert len(rebuilt["trials"]) == 6
    deltas = {}
    for row, path in zip(rebuilt["trials"], paths, strict=True):
        assert row["source_commit"] == SOURCE
        assert row["status"] == "time_limit" and row["publishable"] is True
        raw = path.read_bytes()
        assert b"\r\n" not in raw
        artifact = json.loads(raw)
        assert artifact["schema_version"] == "nsched-s18-trial/v2"
        assert artifact["spec"]["trial_id"] == row["trial_id"]
        calls = artifact["run_bundle"]["solver_calls"]
        expected = 29652 if row["arm_id"] == "baseline" else 32078
        assert [call["hint_variable_count"] for call in calls] == [0, expected, expected]
        for call in calls[1:]:
            deltas[(row["trial_id"], call["tier"])] = call["objective_delta"]
    assert deltas.pop(("hint-full-r2", "high")) == 619
    assert len(deltas) == 11 and set(deltas.values()) == {0}
    before, after = (
        [row["metrics"] for row in rebuilt["trials"] if row["arm_id"] == arm]
        for arm in ("baseline", "hint-full")
    )
    assert [median(row["objective_vector"]["high"] for row in arm) for arm in (before, after)] == [
        56820,
        51612,
    ]
    assert [
        median(row["objective_vector"]["normal"] for row in arm) for arm in (before, after)
    ] == [176, 89]
    # Passing the aggregate objective gate is NOT a fairness improvement.
    for rule_id, expected in (("fair-nights", [7, 9]), ("fair-weekends", [5, 6])):
        assert [
            median(row["fairness_actual_spread"][rule_id] for row in arm) for arm in (before, after)
        ] == expected
    for arm_id, metrics in (("baseline", before), ("hint-full", after)):
        summary = manifest["summary"][arm_id]
        assert summary["publishable"] == 3
        assert summary["status_counts"]["time_limit"] == 3
        assert sum(summary["status_counts"].values()) == 3
        assert summary["objective_vectors"] == [row["objective_vector"] for row in metrics]
        assert summary["fairness_actual_spread"] == [
            row["fairness_actual_spread"] for row in metrics
        ]
