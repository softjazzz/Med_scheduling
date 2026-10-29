"""S18 keeps response metadata separate from independently checked objectives."""

from __future__ import annotations

import sys
from copy import deepcopy
from dataclasses import asdict
from math import isfinite
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle, ci_pressure_witness_bundle  # noqa: E402
from s18_observe import build_run_bundle, validate_run_bundle  # noqa: E402
from s18_witness import certify_witness  # noqa: E402

from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


@pytest.fixture(scope="module")
def raw_objective_run() -> tuple[dict, dict, list[dict]]:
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
    assert result.trace is not None
    bundle = build_run_bundle(input_bundle, result, options, source_commit="a" * 40)
    return input_bundle, bundle, [asdict(call) for call in result.trace.solver_calls]


def test_real_solve_retains_response_and_exact_objectives_independently(
    raw_objective_run,
) -> None:
    input_bundle, bundle, trace_calls = raw_objective_run

    assert bundle["run"].get("objective_observation_schema_version") == ("nsched-s18-objectives/v2")
    assert trace_calls[0]["response_objective"] is None
    assert trace_calls[0]["objective_delta"] is None
    tier_call = trace_calls[1]
    # The constructed CI witness and independent supply proof both give 11,520.
    assert tier_call["objective"] == 11520
    assert tier_call["response_objective"] == 11520
    assert tier_call["objective_delta"] == 0
    assert [
        {key: value for key, value in call.items() if key != "response_objective_status"}
        for call in bundle["solver_calls"]
    ] == trace_calls
    validate_run_bundle(input_bundle, bundle)


@pytest.mark.parametrize("field", ["response_objective", "objective_delta"])
def test_validator_rejects_missing_declared_response_observation(raw_objective_run, field) -> None:
    input_bundle, bundle, _ = raw_objective_run
    incomplete = deepcopy(bundle)
    del incomplete["solver_calls"][1][field]

    with pytest.raises(ValueError, match="objective"):
        validate_run_bundle(input_bundle, incomplete)


def test_certified_hint_validation_cost_is_reported_outside_the_solve_budget(
    raw_objective_run,
) -> None:
    input_bundle, without_hint, _ = raw_objective_run
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    certificate = certify_witness(input_bundle, ci_pressure_witness_bundle())
    result = solve(
        parsed.problem,
        SolveOptions(
            time_limit_s=10,
            workers=1,
            diagnose=False,
            capture_trace=True,
            hint_mode="certified_witness",
            initial_hint=certificate.roster,
        ),
    )

    assert result.publishable
    elapsed = result.stats.get("initial_hint_validation_time_s")
    assert isinstance(elapsed, int | float) and not isinstance(elapsed, bool)
    assert isfinite(elapsed) and elapsed >= 0
    assert without_hint["engine_stats"]["initial_hint_validation_time_s"] == 0
    assert result.stats["time_limit_s"] == 10


@pytest.mark.parametrize("field", ["response_objective", "objective_delta"])
@pytest.mark.parametrize("value", [None, True, "11520", float("nan"), float("inf")])
def test_validator_rejects_non_numeric_or_non_finite_response_observations(
    raw_objective_run, field, value
) -> None:
    input_bundle, bundle, _ = raw_objective_run
    invalid = deepcopy(bundle)
    invalid["solver_calls"][1][field] = value

    with pytest.raises(ValueError, match="objective"):
        validate_run_bundle(input_bundle, invalid)


@pytest.mark.parametrize("field", ["response_objective", "objective_delta"])
def test_validator_rejects_independently_changed_response_observations(
    raw_objective_run, field
) -> None:
    input_bundle, bundle, _ = raw_objective_run
    invalid = deepcopy(bundle)
    invalid["solver_calls"][1][field] += 1

    with pytest.raises(ValueError, match="objective (delta|status)"):
        validate_run_bundle(input_bundle, invalid)


def test_validator_does_not_invent_response_objectives_for_legacy_artifacts(
    raw_objective_run,
) -> None:
    input_bundle, bundle, _ = raw_objective_run
    legacy = deepcopy(bundle)
    del legacy["run"]["objective_observation_schema_version"]
    del legacy["engine_stats"]["initial_hint_validation_time_s"]
    for call in legacy["solver_calls"]:
        for field in (
            "response_objective",
            "objective_delta",
            "solution_objective",
            "solution_info",
            "response_objective_status",
        ):
            del call[field]
    before = deepcopy(legacy)

    validate_run_bundle(input_bundle, legacy)

    assert legacy == before


def test_response_observations_cannot_silently_drop_their_schema_version(
    raw_objective_run,
) -> None:
    input_bundle, bundle, _ = raw_objective_run
    undeclared = deepcopy(bundle)
    del undeclared["run"]["objective_observation_schema_version"]

    with pytest.raises(ValueError, match="objective.*schema"):
        validate_run_bundle(input_bundle, undeclared)


def test_feasibility_call_cannot_claim_a_response_quality_objective(raw_objective_run) -> None:
    input_bundle, bundle, _ = raw_objective_run
    invalid = deepcopy(bundle)
    invalid["solver_calls"][0]["response_objective"] = 0
    invalid["solver_calls"][0]["objective_delta"] = 0

    with pytest.raises(ValueError, match="objective.*quality"):
        validate_run_bundle(input_bundle, invalid)


@pytest.mark.parametrize("value", [-1, True, float("nan"), float("inf"), 0.1])
def test_no_hint_cannot_claim_invalid_or_nonzero_validation_time(raw_objective_run, value) -> None:
    input_bundle, bundle, _ = raw_objective_run
    invalid = deepcopy(bundle)
    invalid["engine_stats"]["initial_hint_validation_time_s"] = value

    with pytest.raises(ValueError, match="hint.*time"):
        validate_run_bundle(input_bundle, invalid)


def test_new_observations_require_initial_hint_validation_time(raw_objective_run) -> None:
    input_bundle, bundle, _ = raw_objective_run
    invalid = deepcopy(bundle)
    del invalid["engine_stats"]["initial_hint_validation_time_s"]

    with pytest.raises(ValueError, match="hint.*time"):
        validate_run_bundle(input_bundle, invalid)
