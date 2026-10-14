"""Strict v2 validation for raw CP-SAT objective observations."""

from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402
from s18_experiment import TrialSpec, run_trial, validate_trial  # noqa: E402
from s18_observe import build_run_bundle, validate_run_bundle  # noqa: E402

from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


@pytest.fixture(scope="module")
def v2_run() -> tuple[dict, dict]:
    input_bundle = ci_pressure_input_bundle()
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    options = SolveOptions(
        time_limit_s=10,
        workers=1,
        seed=0,
        diagnose=False,
        capture_trace=True,
    )
    result = solve(parsed.problem, options)
    assert result.publishable
    bundle = build_run_bundle(input_bundle, result, options, source_commit="a" * 40)
    return input_bundle, bundle


def test_v2_run_bundle_classifies_the_objective_from_the_returned_solution(v2_run) -> None:
    input_bundle, bundle = v2_run

    assert bundle["run"]["objective_observation_schema_version"] == ("nsched-s18-objectives/v2")
    feasibility, *quality_calls = bundle["solver_calls"]
    for field in (
        "response_objective",
        "objective_delta",
        "solution_objective",
        "solution_info",
        "response_objective_status",
    ):
        assert field in feasibility
    assert feasibility["solution_objective"] is None
    assert feasibility["solution_info"] is None
    assert feasibility["response_objective_status"] is None
    for call in quality_calls:
        if call["outcome"] in {"proven_optimal", "feasible_not_proven"}:
            assert call["solution_objective"] == call["objective"]
            assert call["solution_info"]
            assert call["response_objective_status"] == "consistent"
    validate_run_bundle(input_bundle, bundle)


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_solution_objective",
        "missing_solution_info",
        "missing_status",
        "changed_solution_objective",
        "changed_status",
        "feasibility_claims_solution",
    ],
)
def test_v2_run_bundle_rejects_missing_or_tampered_solution_observations(
    v2_run, mutation: str
) -> None:
    input_bundle, bundle = v2_run
    invalid = deepcopy(bundle)
    feasibility, quality = invalid["solver_calls"][:2]
    if mutation == "missing_solution_objective":
        del quality["solution_objective"]
    elif mutation == "missing_solution_info":
        del quality["solution_info"]
    elif mutation == "missing_status":
        del quality["response_objective_status"]
    elif mutation == "changed_solution_objective":
        quality["solution_objective"] += 1
    elif mutation == "changed_status":
        quality["response_objective_status"] = "response_above_solution"
    else:
        feasibility["solution_objective"] = 0
        feasibility["solution_info"] = "fabricated"
        feasibility["response_objective_status"] = "consistent"

    with pytest.raises(ValueError, match="objective|solution info"):
        validate_run_bundle(input_bundle, invalid)


def test_v1_objective_observations_remain_read_only_compatible(v2_run) -> None:
    input_bundle, bundle = v2_run
    legacy = deepcopy(bundle)
    legacy["run"]["objective_observation_schema_version"] = "nsched-s18-objectives/v1"
    for call in legacy["solver_calls"]:
        del call["solution_objective"]
        del call["solution_info"]
        del call["response_objective_status"]
    before = deepcopy(legacy)

    validate_run_bundle(input_bundle, legacy)

    assert legacy == before


def test_v1_metadata_cannot_hide_v2_solution_fields(v2_run) -> None:
    input_bundle, bundle = v2_run
    downgraded = deepcopy(bundle)
    downgraded["run"]["objective_observation_schema_version"] = "nsched-s18-objectives/v1"

    with pytest.raises(ValueError, match="v1|objective"):
        validate_run_bundle(input_bundle, downgraded)


@pytest.mark.parametrize(
    ("delta", "status"),
    [
        (1, "response_above_solution"),
        (-1, "response_below_solution"),
    ],
)
def test_v2_classifies_both_directions_without_rejecting_response_disagreement(
    v2_run, delta: int, status: str
) -> None:
    input_bundle, bundle = v2_run
    classified = deepcopy(bundle)
    quality = classified["solver_calls"][1]
    quality["response_objective"] = quality["solution_objective"] + delta
    quality["objective_delta"] = delta
    quality["response_objective_status"] = status

    validate_run_bundle(input_bundle, classified)


@pytest.mark.parametrize("expected_status", ["unknown", "infeasible"])
def test_failed_trial_requires_v2_objective_evidence_when_registered(
    expected_status: str,
) -> None:
    input_bundle = ci_pressure_input_bundle()
    time_limit_s = 1e-9
    if expected_status == "infeasible":
        input_bundle = deepcopy(input_bundle)
        input_bundle["payload"]["rules"][0]["params"]["min"] = 30
        input_bundle["payload"]["rules"][0]["params"]["max"] = 30
        parsed = parse_problem(input_bundle["payload"])
        assert parsed.problem is not None
        input_bundle["fingerprint"] = fingerprint(parsed.problem)
        time_limit_s = 10
    spec = TrialSpec(
        trial_id=f"objectives-v2-{expected_status}",
        factor="baseline",
        arm_id="baseline",
        baseline_arm_id="baseline",
        input_bundle=input_bundle,
        search_seed=0,
        workers=1,
        time_limit_s=time_limit_s,
        repetition=0,
        required_objective_observation_schema_version="nsched-s18-objectives/v2",
    )
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["status"] == expected_status
    telemetry = artifact["telemetry"]
    assert telemetry["objective_observation_schema_version"] == "nsched-s18-objectives/v2"
    call = telemetry["solver_calls"][0]
    assert call["solution_objective"] is None
    assert call["solution_info"] is None
    assert call["response_objective_status"] is None
    validate_trial(spec, artifact)

    missing = deepcopy(artifact)
    del missing["telemetry"]["objective_observation_schema_version"]
    with pytest.raises(ValueError, match="required objective"):
        validate_trial(spec, missing)

    fabricated = deepcopy(artifact)
    call = fabricated["telemetry"]["solver_calls"][0]
    call["solution_objective"] = 0
    call["solution_info"] = "fabricated"
    call["response_objective_status"] = "consistent"
    with pytest.raises(ValueError, match="quality-stage solution"):
        validate_trial(spec, fabricated)


def test_publishable_trial_cannot_drop_its_registered_v2_schema() -> None:
    spec = TrialSpec(
        trial_id="objectives-v2-success",
        factor="baseline",
        arm_id="baseline",
        baseline_arm_id="baseline",
        input_bundle=ci_pressure_input_bundle(),
        search_seed=0,
        workers=1,
        time_limit_s=10,
        repetition=0,
        required_objective_observation_schema_version="nsched-s18-objectives/v2",
    )
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["publishable"]
    missing = deepcopy(artifact)
    del missing["run_bundle"]["run"]["objective_observation_schema_version"]

    with pytest.raises(ValueError, match="required objective"):
        validate_trial(spec, missing)


def test_new_failure_cannot_drop_v2_metadata_when_the_spec_is_legacy_compatible() -> None:
    spec = TrialSpec(
        trial_id="objectives-v2-optional-unknown",
        factor="baseline",
        arm_id="baseline",
        baseline_arm_id="baseline",
        input_bundle=ci_pressure_input_bundle(),
        search_seed=0,
        workers=1,
        time_limit_s=1e-9,
        repetition=0,
    )
    artifact = run_trial(spec, source_commit="a" * 40)
    assert artifact["status"] == "unknown"
    missing = deepcopy(artifact)
    del missing["telemetry"]["objective_observation_schema_version"]

    with pytest.raises(ValueError, match="objective.*schema|v2"):
        validate_trial(spec, missing)
