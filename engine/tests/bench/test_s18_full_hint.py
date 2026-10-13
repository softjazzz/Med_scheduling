"""Full-hint trials keep new evidence mandatory and old artifacts read-only."""

import json
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402
from s18_experiment import TrialSpec, run_trial, validate_trial  # noqa: E402
from s18_observe import validate_run_bundle  # noqa: E402

from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402


def _spec(**changes) -> TrialSpec:
    baseline = TrialSpec(
        trial_id="baseline-r0",
        factor="baseline",
        arm_id="baseline",
        baseline_arm_id="baseline",
        input_bundle=ci_pressure_input_bundle(),
        search_seed=0,
        workers=1,
        time_limit_s=10.0,
        repetition=0,
    )
    return replace(baseline, **changes)


@pytest.fixture(scope="module")
def assignment_trial():
    spec = _spec()
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["publishable"]
    return spec, artifact


def test_new_trials_require_versioned_actual_hint_evidence(assignment_trial):
    spec, artifact = assignment_trial
    assert artifact["schema_version"] == "nsched-s18-trial/v2"
    run = artifact["run_bundle"]
    assert run["schema_version"] == "nsched-s18-run/v3"
    counts = [call["hint_variable_count"] for call in run["solver_calls"]]
    assert counts == [0, run["engine_stats"]["assignment_variables"]]
    assert all(call["hint_sha256"] is None for call in run["solver_calls"])
    assert all(call["solution_sha256"] is None for call in run["solver_calls"])
    validate_trial(spec, artifact)


@pytest.mark.parametrize("field", ["hint_variable_count", "hint_sha256", "solution_sha256"])
def test_new_run_rejects_missing_hint_evidence(assignment_trial, field):
    spec, artifact = assignment_trial
    invalid = deepcopy(artifact["run_bundle"])
    invalid["solver_calls"][1].pop(field, None)
    with pytest.raises(ValueError, match="hint"):
        validate_run_bundle(spec.input_bundle, invalid)


@pytest.mark.parametrize("count", [True, None, -1, 0, 1.5])
def test_new_run_rejects_invalid_actual_hint_count(assignment_trial, count):
    spec, artifact = assignment_trial
    invalid = deepcopy(artifact["run_bundle"])
    invalid["solver_calls"][1]["hint_variable_count"] = count
    with pytest.raises(ValueError, match="hint"):
        validate_run_bundle(spec.input_bundle, invalid)


def test_new_trial_cannot_hide_observation_by_downgrading_nested_run(assignment_trial):
    spec, artifact = assignment_trial
    invalid = deepcopy(artifact)
    invalid["run_bundle"]["schema_version"] = "nsched-s18-run/v2"
    with pytest.raises(ValueError, match="hint|schema"):
        validate_trial(spec, invalid)


def _pressure_input():
    return json.loads(
        (ROOT / "docs/results/s18-pressure-200-seed-0.json").read_text(encoding="utf-8")
    )


def test_full_hint_registration_changes_only_hint_and_repeats_exactly_three_times():
    from s18_experiment import full_hint_specs

    specs = full_hint_specs(_pressure_input())
    assert [spec.trial_id for spec in specs] == [
        "baseline-r0",
        "baseline-r1",
        "baseline-r2",
        "hint-full-r0",
        "hint-full-r1",
        "hint-full-r2",
    ]
    assert [spec.repetition for spec in specs] == [0, 1, 2, 0, 1, 2]
    for baseline, full in zip(specs[:3], specs[3:], strict=True):
        left = baseline.identity(source_commit="a" * 40)
        right = full.identity(source_commit="a" * 40)
        assert {key for key in left if left[key] != right[key]} == {
            "trial_id",
            "factor",
            "arm_id",
            "hint_mode",
        }
        assert (baseline.workers, baseline.time_limit_s, baseline.search_seed) == (8, 60, 0)
        assert baseline.budget_strategy == full.budget_strategy == "current"
        assert baseline.optimized_rule_ids is full.optimized_rule_ids is None
        assert baseline.hint_mode == "current_assignment"
        assert full.hint_mode == "current_solution"


@pytest.mark.parametrize("replacement", ["ci", "seed-one", "relabeled"])
def test_full_hint_registration_rejects_whole_experiment_input_replacement(replacement):
    from s18_experiment import full_hint_specs

    bundle = _pressure_input()
    if replacement == "ci":
        bundle = ci_pressure_input_bundle()
    elif replacement == "seed-one":
        bundle = json.loads(
            (ROOT / "docs/results/s18-pressure-200-seed-1.json").read_text(encoding="utf-8")
        )
    else:
        bundle["data_seed"] = 1
    with pytest.raises(ValueError, match="registered.*input"):
        full_hint_specs(bundle)


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "duplicate",
        "extra",
        "order",
        "budget",
        "workers",
        "seed",
        "input",
        "objective",
        "witness",
        "factor",
        "seconds",
    ],
)
def test_full_hint_runner_rejects_registration_drift_before_writing(tmp_path, change):
    from s18_experiment import full_hint_specs, run_full_hint_screening

    specs = list(full_hint_specs(_pressure_input()))
    changes = {
        "budget": {"budget_strategy": "high_first"},
        "workers": {"workers": 1},
        "seed": {"search_seed": 1},
        "input": {"input_bundle": ci_pressure_input_bundle()},
        "objective": {"optimized_rule_ids": frozenset({"hours"})},
        "witness": {"hint_binding": {"status": "unavailable"}},
        "factor": {"factor": "budget"},
        "seconds": {"time_limit_s": 120.0},
    }
    if change == "missing":
        specs.pop()
    elif change == "duplicate":
        specs[-1] = specs[-2]
    elif change == "extra":
        specs.append(specs[-1])
    elif change == "order":
        specs.reverse()
    else:
        specs[-1] = replace(specs[-1], **changes[change])
    with pytest.raises(ValueError, match="registration|six|witness"):
        run_full_hint_screening(
            specs,
            source_commit="a" * 40,
            out_dir=tmp_path / "trials",
            manifest_path=tmp_path / "manifest.json",
        )
    assert list(tmp_path.iterdir()) == []


@pytest.fixture(scope="module")
def full_trial():
    spec = _spec(hint_mode="current_solution")
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["publishable"]
    return spec, artifact


def test_full_hint_bundle_is_independently_validated(full_trial):
    spec, artifact = full_trial
    run = artifact["run_bundle"]
    first, high = run["solver_calls"]
    assert first["hint_variable_count"] == 0
    assert high["hint_variable_count"] == run["engine_stats"]["model_variables_total"]
    assert high["hint_variable_count"] > run["engine_stats"]["assignment_variables"]
    assert high["hint_sha256"] == first["solution_sha256"]
    assert artifact["preparation"]["hint_construction_and_certification_s"] == 0
    validate_trial(spec, artifact)


def test_full_hint_cannot_hide_in_legacy_run_without_run_hint_metadata(full_trial):
    spec, artifact = full_trial
    invalid = deepcopy(artifact["run_bundle"])
    invalid["schema_version"] = "nsched-s18-run/v2"
    del invalid["run"]["hint_mode"]
    for call in invalid["solver_calls"]:
        for field in ("hint_source", "hint_variable_count", "hint_sha256", "solution_sha256"):
            del call[field]
    with pytest.raises(ValueError, match="hint"):
        validate_run_bundle(spec.input_bundle, invalid)


def test_full_hint_writer_refuses_old_schema_reuse(assignment_trial, tmp_path):
    from s18_experiment import write_trial_artifact

    spec, artifact = assignment_trial
    old = deepcopy(artifact)
    old["schema_version"] = "nsched-s18-trial/v1"
    path = tmp_path / "baseline.json"
    raw = json.dumps(old).encode()
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="schema.*hint"):
        write_trial_artifact(
            spec, path, source_commit="a" * 40, required_schema_version="nsched-s18-trial/v2"
        )
    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "tamper", ["count", "source", "hash", "solution", "run_schema", "trial_schema"]
)
def test_full_hint_trial_rejects_incomplete_or_unbound_hint(full_trial, tamper):
    spec, artifact = full_trial
    invalid = deepcopy(artifact)
    run = invalid["run_bundle"]
    high = run["solver_calls"][1]
    if tamper == "count":
        high["hint_variable_count"] = run["engine_stats"]["assignment_variables"]
    elif tamper == "source":
        high["hint_source"] = "current_assignment"
    elif tamper == "hash":
        high["hint_sha256"] = "sha256:" + "0" * 64
    elif tamper == "solution":
        high["solution_sha256"] = None
    elif tamper == "run_schema":
        run["schema_version"] = "nsched-s18-run/v2"
        with pytest.raises(ValueError, match="hint|schema"):
            validate_run_bundle(spec.input_bundle, run)
    else:
        invalid["schema_version"] = "nsched-s18-trial/v1"
    with pytest.raises(ValueError, match="hint|schema"):
        validate_trial(spec, invalid)


@pytest.fixture(scope="module", params=["unknown", "infeasible"])
def failed_full_trial(request):
    bundle = ci_pressure_input_bundle()
    seconds = 1e-9
    if request.param == "infeasible":
        bundle = deepcopy(bundle)
        bundle["payload"]["rules"][0]["params"]["min"] = 30
        bundle["payload"]["rules"][0]["params"]["max"] = 30
        parsed = parse_problem(bundle["payload"])
        assert parsed.problem is not None
        bundle["fingerprint"] = fingerprint(parsed.problem)
        seconds = 10.0
    spec = _spec(input_bundle=bundle, time_limit_s=seconds, hint_mode="current_solution")
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["status"] == request.param
    return spec, artifact


def test_failed_full_hint_first_call_does_not_claim_a_solution(failed_full_trial):
    spec, artifact = failed_full_trial
    call = artifact["telemetry"]["solver_calls"][0]
    assert call["hint_source"] == "none"
    assert call["hint_variable_count"] == 0
    assert call["hint_sha256"] is call["solution_sha256"] is None
    validate_trial(spec, artifact)


@pytest.mark.parametrize(
    "field,value",
    [
        ("hint_variable_count", True),
        ("hint_source", "current_solution"),
        ("hint_sha256", "sha256:" + "0" * 64),
        ("solution_sha256", "sha256:" + "0" * 64),
    ],
)
def test_failed_trial_rejects_fabricated_hint_evidence(failed_full_trial, field, value):
    spec, artifact = failed_full_trial
    invalid = deepcopy(artifact)
    invalid["telemetry"]["solver_calls"][0][field] = value
    with pytest.raises(ValueError, match="hint"):
        validate_trial(spec, invalid)


@pytest.mark.parametrize("field", ["hint_variable_count", "hint_sha256", "solution_sha256"])
def test_failed_trial_cannot_omit_required_hint_evidence(failed_full_trial, field):
    spec, artifact = failed_full_trial
    invalid = deepcopy(artifact)
    del invalid["telemetry"]["solver_calls"][0][field]
    with pytest.raises(ValueError, match="hint"):
        validate_trial(spec, invalid)
