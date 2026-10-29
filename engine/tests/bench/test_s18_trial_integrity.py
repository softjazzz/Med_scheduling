"""Public trial/manifest rejection boundaries before rerunning quality experiments."""

import json
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402
from s18_experiment import (  # noqa: E402
    TrialSpec,
    build_experiment_manifest,
    ci_mechanism_specs,
    run_screening,
    run_trial,
    screening_specs,
    select_for_matrix,
    validate_trial,
)
from s18_variants import variant_input_bundle  # noqa: E402

from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402


def unknown_spec() -> TrialSpec:
    return TrialSpec(
        trial_id="baseline-r0",
        factor="baseline",
        arm_id="baseline",
        baseline_arm_id="baseline",
        input_bundle=ci_pressure_input_bundle(),
        search_seed=0,
        workers=1,
        time_limit_s=1e-9,
        repetition=0,
    )


@pytest.fixture(scope="module")
def unknown_trial():
    spec = unknown_spec()
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["status"] == "unknown"
    assert artifact["publishable"] is False
    validate_trial(spec, artifact)
    return spec, artifact


@pytest.mark.parametrize(
    "change",
    [
        {"budget_strategy": "high_first"},
        {"hint_mode": "none"},
        {"workers": 8},
        {"search_seed": 19},
        {"time_limit_s": 60.0},
        {"optimized_rule_ids": frozenset({"hours"})},
    ],
)
def test_real_unknown_trial_cannot_be_relabelled_as_other_controls(unknown_trial, change):
    spec, artifact = unknown_trial
    other = replace(spec, **change)
    tampered = deepcopy(artifact)
    tampered["spec"] = other.identity(source_commit="a" * 40)
    with pytest.raises(ValueError, match="control"):
        validate_trial(other, tampered)


@pytest.mark.parametrize("status", ["infeasible", "error"])
def test_real_unknown_trial_cannot_claim_proof_or_error(unknown_trial, status):
    spec, artifact = unknown_trial
    tampered = deepcopy(artifact)
    tampered["status"] = status
    with pytest.raises(ValueError, match="status"):
        validate_trial(spec, tampered)


def _save(tmp_path, name, artifact):
    path = tmp_path / name
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return path


@pytest.mark.parametrize("difference", ["source_commit", "ortools_version"])
def test_manifest_rejects_different_implementations(unknown_trial, tmp_path, difference):
    baseline, first = unknown_trial
    budget = replace(
        baseline,
        trial_id="budget-r0",
        factor="budget",
        arm_id="budget",
        budget_strategy="high_first",
    )
    second = run_trial(budget, source_commit="a" * 40)
    if difference == "source_commit":
        second["spec"]["source_commit"] = "b" * 40
    else:
        second["telemetry"]["engine_stats"]["ortools_version"] = "9.99.0"
    paths = [_save(tmp_path, "base.json", first), _save(tmp_path, "budget.json", second)]
    with pytest.raises(ValueError, match="source|version"):
        build_experiment_manifest([baseline, budget], paths)


def test_manifest_rejects_duplicate_trial_even_with_identical_content(unknown_trial, tmp_path):
    spec, artifact = unknown_trial
    path = _save(tmp_path, "baseline.json", artifact)
    with pytest.raises(ValueError, match="duplicate"):
        build_experiment_manifest([spec, spec], [path, path])


def test_manifest_rejects_baseline_control_drift_across_repeats(unknown_trial, tmp_path):
    first_spec, first = unknown_trial
    second_spec = replace(first_spec, repetition=1, trial_id="baseline-r1", workers=2)
    second = run_trial(second_spec, source_commit="a" * 40)
    paths = [_save(tmp_path, "base0.json", first), _save(tmp_path, "base1.json", second)]
    with pytest.raises(ValueError, match="repeat|control"):
        build_experiment_manifest([first_spec, second_spec], paths)


def test_matrix_cannot_weight_best_repeat_by_duplicating_it():
    rows = []
    for arm, scores in [("baseline", [10, 10, 10]), ("budget", [0, 20, 20])]:
        for repetition, score in enumerate(scores):
            rows.append(
                {
                    "arm_id": arm,
                    "repetition": repetition,
                    "publishable": True,
                    "factor": "baseline" if arm == "baseline" else "budget",
                    "metrics": {
                        "objective_vector": {"high": score, "normal": 0, "low": 0},
                        "high_gap": score,
                        "first_feasible_time_s": 10,
                    },
                }
            )
    manifest = {"schema_version": "nsched-s18-experiment/v1", "trials": rows}
    assert select_for_matrix(manifest) == ()
    rows.extend([deepcopy(rows[3]), deepcopy(rows[3])])
    with pytest.raises(ValueError, match="duplicate|repeat"):
        select_for_matrix(manifest)


def test_t13_screening_rejects_extra_coverage_changes():
    base = ci_pressure_input_bundle()
    variants = {
        name: variant_input_bundle(base, name) for name in ("monthly", "rolling", "combined")
    }
    tampered = variants["monthly"]
    coverage = next(rule for rule in tampered["payload"]["rules"] if rule["template"] == "T02")
    coverage["params"]["max"] += 1
    parsed = parse_problem(tampered["payload"])
    assert parsed.problem is not None
    tampered["fingerprint"] = fingerprint(parsed.problem)
    with pytest.raises(ValueError, match="T13|variant"):
        screening_specs(base, variants)


def test_cli_rejects_unrelated_source_commit_before_running(tmp_path):
    out = tmp_path / "should-not-exist.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/bench/s18_experiment.py"),
            "ci-mechanism",
            "--source-commit",
            "0" * 40,
            "--out",
            str(out),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert completed.returncode != 0
    assert "source commit" in completed.stderr
    assert not out.exists()


@pytest.mark.parametrize("mutation", ["empty", "first", "objective", "count", "nan", "wall"])
def test_unknown_trial_rejects_inconsistent_telemetry(unknown_trial, mutation):
    spec, artifact = unknown_trial
    tampered = deepcopy(artifact)
    telemetry = tampered["telemetry"]
    call = telemetry["solver_calls"][0]
    if mutation == "empty":
        telemetry["solver_calls"] = []
    elif mutation == "first":
        call["first_solution_wall_time_s"] = 0
    elif mutation == "objective":
        call["objective"] = 0
    elif mutation == "count":
        call["num_conflicts"] = -1
    elif mutation == "nan":
        call["wall_time_s"] = float("nan")
    else:
        telemetry["engine_stats"]["solver_wall_time_s"] += 1
    with pytest.raises(ValueError):
        validate_trial(spec, tampered)


def test_real_infeasible_trial_is_preserved_and_cannot_be_changed_to_unknown():
    base = ci_pressure_input_bundle()
    coverage = next(rule for rule in base["payload"]["rules"] if rule["template"] == "T02")
    coverage["params"].update(min=31, max=31)
    parsed = parse_problem(base["payload"])
    assert parsed.problem is not None
    base["fingerprint"] = fingerprint(parsed.problem)
    spec = replace(unknown_spec(), input_bundle=base, time_limit_s=10)
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["status"] == "infeasible"
    assert artifact["publishable"] is False
    validate_trial(spec, artifact)
    artifact["status"] = "unknown"
    with pytest.raises(ValueError, match="status"):
        validate_trial(spec, artifact)


def test_screening_rejects_incomplete_registration_before_writing(tmp_path):
    out = tmp_path / "trials"
    with pytest.raises(ValueError):
        run_screening(
            [unknown_spec()],
            source_commit="a" * 40,
            out_dir=out,
            manifest_path=tmp_path / "manifest.json",
        )
    assert not out.exists()


def test_certified_trial_reports_offline_hint_preparation_cost():
    specs = ci_mechanism_specs()
    spec = next(item for item in specs if item.hint_mode == "certified_witness")
    trial = run_trial(spec, source_commit="a" * 40)
    assert trial["preparation"]["schema_version"] == "nsched-s18-preparation/v1"
    assert trial["preparation"]["hint_construction_and_certification_s"] > 0
    assert trial["preparation"]["inside_solve_budget"] is False
    tampered = deepcopy(trial)
    tampered["preparation"]["hint_construction_and_certification_s"] = -1
    with pytest.raises(ValueError, match="preparation"):
        validate_trial(spec, tampered)


@pytest.mark.parametrize(
    "key,value",
    [
        ("build_time_s", -1),
        ("build_time_s", float("nan")),
        ("check_time_s", float("inf")),
        ("engine_wall_time_s", -1),
        ("wall_time_s", -1),
        ("model_variables_total", -1),
        ("num_constraints", -1),
    ],
)
def test_failure_statistics_cannot_corrupt_budget_diagnosis(unknown_trial, key, value):
    spec, artifact = unknown_trial
    tampered = deepcopy(artifact)
    tampered["telemetry"]["engine_stats"][key] = value
    with pytest.raises(ValueError, match="telemetry|stats"):
        validate_trial(spec, tampered)
