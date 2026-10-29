"""S18 stage-3 run identity and lifecycle artifact contract."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from factories import base_problem, rule

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402
from s18_observe import build_run_bundle, validate_run_bundle  # noqa: E402

from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


@pytest.fixture(scope="module")
def observed_run() -> tuple[dict, dict]:
    input_bundle = ci_pressure_input_bundle()
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    options = SolveOptions(
        time_limit_s=10,
        workers=1,
        seed=7,
        diagnose=False,
        capture_trace=True,
    )
    result = solve(parsed.problem, options)

    bundle = build_run_bundle(
        input_bundle,
        result,
        options,
        source_commit="a" * 40,
    )
    return input_bundle, bundle


def test_run_bundle_separates_input_identity_from_search_options(observed_run) -> None:
    input_bundle, bundle = observed_run

    assert bundle["schema_version"] == "nsched-s18-run/v3"
    assert bundle["roster_encoding"] == "cells"
    assert bundle["input"] == {
        "case_id": "s18-ci-pressure-30",
        "data_seed": 0,
        "problem_fingerprint": input_bundle["fingerprint"],
        "ruleset_fingerprint": bundle["input"]["ruleset_fingerprint"],
        "input_schema_version": "nsched-benchmark-input/v1",
    }
    assert bundle["run"]["search_seed"] == 7
    assert bundle["run"]["budget_strategy"] == "current"
    assert bundle["run"]["hint_mode"] == "current_assignment"
    assert "data_seed" not in bundle["run"]
    assert "search_seed" not in bundle["input"]
    validate_run_bundle(input_bundle, bundle)

    wrong = deepcopy(bundle)
    wrong["input"]["problem_fingerprint"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="problem fingerprint"):
        validate_run_bundle(input_bundle, wrong)

    wrong_data_seed = deepcopy(bundle)
    wrong_data_seed["input"]["data_seed"] = 7
    with pytest.raises(ValueError, match="input identity"):
        validate_run_bundle(input_bundle, wrong_data_seed)

    missing_schema = deepcopy(input_bundle)
    del missing_schema["schema_version"]
    with pytest.raises(ValueError, match="schema version"):
        validate_run_bundle(missing_schema, bundle)

    wrong_workers = deepcopy(bundle)
    wrong_workers["run"]["workers"] = 8
    with pytest.raises(ValueError, match="workers"):
        validate_run_bundle(input_bundle, wrong_workers)

    wrong_status = deepcopy(bundle)
    wrong_status["run"]["status"] = "time_limit"
    with pytest.raises(ValueError, match="status"):
        validate_run_bundle(input_bundle, wrong_status)


def test_validator_binds_declared_hint_mode_to_every_solver_call(observed_run) -> None:
    input_bundle, bundle = observed_run
    assert [call["hint_source"] for call in bundle["solver_calls"]] == [
        "none",
        "current_assignment",
    ]

    wrong_source = deepcopy(bundle)
    wrong_source["solver_calls"][0]["hint_source"] = "certified_witness"
    with pytest.raises(ValueError, match="hint source"):
        validate_run_bundle(input_bundle, wrong_source)

    wrong_mode = deepcopy(bundle)
    wrong_mode["run"]["hint_mode"] = "none"
    with pytest.raises(ValueError, match="hint"):
        validate_run_bundle(input_bundle, wrong_mode)


@pytest.mark.parametrize(
    ("field", "expected_message"),
    [
        ("first_roster", "roster"),
        ("checker_measure", "checker"),
        ("stage_objective", "objective"),
        ("final_roster", "roster"),
    ],
)
def test_validator_recomputes_snapshot_and_stage_quality(
    observed_run, field: str, expected_message: str
) -> None:
    input_bundle, bundle = observed_run
    wrong = deepcopy(bundle)

    if field == "first_roster":
        first = next(item for item in wrong["snapshots"] if item["kind"] == "first_feasible")
        first["roster"].pop()
    elif field == "checker_measure":
        first = wrong["snapshots"][0]
        rule_id = next(iter(first["checker_measures"]))
        first["checker_measures"][rule_id] += 1
    elif field == "stage_objective":
        wrong["stage_quality"][0]["solver_objective_at_stage_end"] += 1
    else:
        final = next(item for item in wrong["snapshots"] if item["kind"] == "final")
        final["roster"].pop()

    with pytest.raises(ValueError, match=expected_message):
        validate_run_bundle(input_bundle, wrong)


def test_stage_quality_has_solver_checker_and_final_objectives(observed_run) -> None:
    input_bundle, bundle = observed_run
    validate_run_bundle(input_bundle, bundle)

    assert bundle["stage_quality"]
    for stage in bundle["stage_quality"]:
        assert stage["solver_objective_at_stage_end"] == stage["checker_objective_at_stage_end"]
        assert stage["objective_in_final_roster"] <= stage["solver_objective_at_stage_end"]
        assert set(stage) >= {
            "best_objective_bound",
            "optimal",
            "budget_s",
            "engine_elapsed_s",
            "solver_wall_time_s",
            "cp_sat_status",
            "end_reason",
        }
        assert stage["budget_s"] > 0
        assert stage["solver_wall_time_s"] >= 0
        assert stage["engine_elapsed_s"] >= 0
        assert (
            stage["engine_elapsed_s"] + max(0.01, stage["solver_wall_time_s"] * 0.01)
            >= stage["solver_wall_time_s"]
        )
        assert stage["end_reason"] in {
            "proven_optimal",
            "feasible_not_proven",
            "no_solution_or_proof",
            "solver_error",
        }


def test_every_snapshot_declares_zero_independently_checked_hard_violations(
    observed_run,
) -> None:
    _, bundle = observed_run

    assert bundle["snapshots"]
    assert all(snapshot["hard_violations"] == 0 for snapshot in bundle["snapshots"])


def test_validator_rejects_deleted_tier_lifecycle(observed_run) -> None:
    input_bundle, bundle = observed_run
    wrong = deepcopy(bundle)
    wrong["snapshots"] = [item for item in wrong["snapshots"] if item["kind"] != "tier_end"]
    wrong["stage_quality"] = []

    with pytest.raises(ValueError, match="tier"):
        validate_run_bundle(input_bundle, wrong)


def test_validator_rejects_missing_model_samples(observed_run) -> None:
    input_bundle, bundle = observed_run
    wrong = deepcopy(bundle)
    wrong["model_samples"] = []

    with pytest.raises(ValueError, match="model samples"):
        validate_run_bundle(input_bundle, wrong)

    wrong_delta = deepcopy(bundle)
    wrong_delta["model_samples"][0]["template_deltas"][0]["model_constraints_total"] += 1
    with pytest.raises(ValueError, match="per-template"):
        validate_run_bundle(input_bundle, wrong_delta)

    wrong_split = deepcopy(bundle)
    wrong_split["model_samples"][0]["model_boolean_variables"] -= 1
    wrong_split["model_samples"][0]["model_integer_variables"] += 1
    wrong_split["engine_stats"]["model_boolean_variables"] -= 1
    wrong_split["engine_stats"]["model_integer_variables"] += 1
    with pytest.raises(ValueError, match="boolean or integer"):
        validate_run_bundle(input_bundle, wrong_split)


def test_validator_binds_tier_solver_outcome_objective_and_snapshot_source(observed_run) -> None:
    input_bundle, bundle = observed_run

    wrong_objective = deepcopy(bundle)
    wrong_objective["solver_calls"][1]["objective"] += 1
    with pytest.raises(ValueError, match="solver-call objective"):
        validate_run_bundle(input_bundle, wrong_objective)

    false_carry = deepcopy(bundle)
    call = false_carry["solver_calls"][1]
    call.update(
        {
            "cp_sat_status": "UNKNOWN",
            "outcome": "no_solution_or_proof",
            "objective": None,
            "bound": None,
        }
    )
    false_carry["engine_stats"]["cp_sat_status"] = "UNKNOWN"
    snapshot = false_carry["snapshots"][1]
    snapshot["source"] = "carried_forward"
    stage = false_carry["stage_quality"][0]
    stage.update(
        {
            "best_objective_bound": None,
            "optimal": False,
            "cp_sat_status": "UNKNOWN",
            "end_reason": "no_solution_or_proof",
        }
    )
    false_carry["run"]["status"] = "time_limit"
    with pytest.raises(ValueError, match="carried-forward"):
        validate_run_bundle(input_bundle, false_carry)


def test_validator_checks_fixed_lexicographic_bounds_at_every_tier() -> None:
    payload = base_problem(
        rules=[
            rule(
                "high-A",
                "T02",
                {"shifts": {"codes": ["A"]}, "min": 1},
                priority="high",
            ),
            rule(
                "normal-P",
                "T02",
                {"shifts": {"codes": ["P"]}, "min": 1},
                priority="normal",
            ),
            rule(
                "low-N",
                "T02",
                {"shifts": {"codes": ["N"]}, "min": 1},
                priority="low",
            ),
        ]
    )
    parsed = parse_problem(payload)
    assert parsed.problem is not None
    input_bundle = {
        "schema_version": "nsched-benchmark-input/v1",
        "case_id": "s18-validator-three-tiers",
        "data_seed": 0,
        "fingerprint": fingerprint(parsed.problem),
        "payload": payload,
    }
    options = SolveOptions(
        time_limit_s=10,
        workers=1,
        seed=0,
        diagnose=False,
        capture_trace=True,
    )
    result = solve(parsed.problem, options)
    bundle = build_run_bundle(input_bundle, result, options, source_commit="b" * 40)
    assert (
        bundle["snapshots"][0]["objective_vector"]["high"]
        > bundle["snapshots"][1]["objective_vector"]["high"]
    )

    wrong = deepcopy(bundle)
    replacement = deepcopy(wrong["snapshots"][0])
    replacement.update({"kind": "tier_end", "tier": "normal", "source": "solver_result"})
    wrong["snapshots"][2] = replacement
    normal_objective = replacement["objective_vector"]["normal"]
    normal_call = wrong["solver_calls"][2]
    normal_call.update({"objective": float(normal_objective), "bound": float(normal_objective)})
    normal_stage = wrong["stage_quality"][1]
    normal_stage.update(
        {
            "solver_objective_at_stage_end": normal_objective,
            "checker_objective_at_stage_end": normal_objective,
            "best_objective_bound": normal_objective,
        }
    )

    with pytest.raises(ValueError, match="fixed high objective"):
        validate_run_bundle(input_bundle, wrong)


def test_partial_objective_run_keeps_full_quality_and_binds_selected_ids() -> None:
    payload = base_problem(
        rules=[
            rule(
                "high-A",
                "T02",
                {"shifts": {"codes": ["A"]}, "min": 2},
                priority="high",
            ),
            rule(
                "high-P",
                "T02",
                {"shifts": {"codes": ["P"]}, "min": 2},
                priority="high",
            ),
            rule(
                "normal-N",
                "T02",
                {"shifts": {"codes": ["N"]}, "min": 2},
                priority="normal",
            ),
        ]
    )
    parsed = parse_problem(payload)
    assert parsed.problem is not None
    input_bundle = {
        "schema_version": "nsched-benchmark-input/v1",
        "case_id": "s18-validator-partial-objective",
        "data_seed": 0,
        "fingerprint": fingerprint(parsed.problem),
        "payload": payload,
    }
    options = SolveOptions(
        workers=1,
        diagnose=False,
        capture_trace=True,
        optimized_rule_ids=frozenset({"high-A"}),
    )
    result = solve(parsed.problem, options)
    bundle = build_run_bundle(input_bundle, result, options, source_commit="c" * 40)

    assert bundle["run"]["optimized_rule_ids"] == ["high-A"]
    assert [stage["tier"] for stage in bundle["stage_quality"]] == ["high"]
    assert set(bundle["final_quality"]["soft_consistency"]["checker_measures"]) == {
        "high-A",
        "high-P",
        "normal-N",
    }
    validate_run_bundle(input_bundle, bundle)

    wrong = deepcopy(bundle)
    wrong["run"]["optimized_rule_ids"] = ["high-P"]
    with pytest.raises(ValueError, match="optimized rule"):
        validate_run_bundle(input_bundle, wrong)


@pytest.fixture(scope="module")
def compact_observed_run() -> tuple[dict, dict]:
    input_bundle = ci_pressure_input_bundle()
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    options = SolveOptions(
        time_limit_s=10,
        workers=1,
        seed=9,
        diagnose=False,
        capture_trace=True,
    )
    result = solve(parsed.problem, options)
    bundle = build_run_bundle(
        input_bundle,
        result,
        options,
        source_commit="d" * 40,
        compact_rosters=True,
    )
    return input_bundle, bundle


def test_v3_compact_rosters_are_complete_and_v1_remains_supported(
    compact_observed_run,
) -> None:
    input_bundle, bundle = compact_observed_run

    assert bundle["schema_version"] == "nsched-s18-run/v3"
    assert bundle["roster_encoding"] == "staff_rows"
    assert len(bundle["snapshots"][0]["roster"]["rows"]) == len(input_bundle["payload"]["staff"])
    validate_run_bundle(input_bundle, bundle)

    frozen_input = json.loads(
        (ROOT / "docs" / "results" / "s18-ci-pressure-30.json").read_text(encoding="utf-8")
    )
    frozen_v1 = json.loads(
        (ROOT / "docs" / "results" / "s18-observability-ci-pressure-30-search-0.json").read_text(
            encoding="utf-8"
        )
    )
    validate_run_bundle(frozen_input, frozen_v1)


@pytest.mark.parametrize("tamper", ["row_length", "staff", "start", "shift"])
def test_v2_compact_roster_tampering_is_rejected(compact_observed_run, tamper: str) -> None:
    input_bundle, bundle = compact_observed_run
    wrong = deepcopy(bundle)
    roster = wrong["snapshots"][0]["roster"]
    first_staff = next(iter(roster["rows"]))

    if tamper == "row_length":
        roster["rows"][first_staff].pop()
    elif tamper == "staff":
        roster["rows"]["UNKNOWN"] = roster["rows"].pop(first_staff)
    elif tamper == "start":
        roster["start"] = "2026-01-01"
    else:
        roster["rows"][first_staff][0] = "UNKNOWN"

    with pytest.raises(ValueError, match="roster"):
        validate_run_bundle(input_bundle, wrong)


def test_frozen_ci_observability_artifact_is_bound_and_meets_quality_gate() -> None:
    input_bundle = json.loads(
        (ROOT / "docs" / "results" / "s18-ci-pressure-30.json").read_text(encoding="utf-8")
    )
    bundle = json.loads(
        (ROOT / "docs" / "results" / "s18-observability-ci-pressure-30-search-0.json").read_text(
            encoding="utf-8"
        )
    )

    validate_run_bundle(input_bundle, bundle)

    assert bundle["schema_version"] == "nsched-s18-run/v1"
    assert bundle["input"]["case_id"] == "s18-ci-pressure-30"
    assert bundle["input"]["data_seed"] == 0
    assert bundle["run"]["search_seed"] == 0
    assert bundle["run"]["workers"] == 1
    assert bundle["run"]["source_commit"] == ("b8033758034df69d9a658c3537a05524ca4e251a")
    assert [snapshot["kind"] for snapshot in bundle["snapshots"]] == [
        "first_feasible",
        "tier_end",
        "final",
    ]
    assert all(snapshot["hard_violations"] == 0 for snapshot in bundle["snapshots"])

    quality = bundle["final_quality"]
    assert quality["workload"]["hours"]["measure_minutes"] <= 11_520
    assert quality["workload"]["hours"]["lower_bound_minutes"] == 11_520
    assert quality["workload"]["hours"]["gap_to_lower_bound_minutes"] == 0
    assert quality["fairness"]["fair-shifts"]["penalty"] == 0
    assert quality["fairness"]["fair-weekends"]["penalty"] == 0
    assert quality["soft_consistency"]["matches"] is True


def test_frozen_200_person_build_recovery_has_positive_solver_budget() -> None:
    input_bundle = json.loads(
        (ROOT / "docs" / "results" / "s18-pressure-200-seed-0.json").read_text(encoding="utf-8")
    )
    bundle = json.loads(
        (ROOT / "docs" / "results" / "s18-stage4-build-recovery-200-seed-0.json").read_text(
            encoding="utf-8"
        )
    )

    validate_run_bundle(input_bundle, bundle)

    assert bundle["run"]["source_commit"] == ("96fc52e559d1495a1c349703f586603dbd532c8d")
    assert bundle["run"]["status"] == "time_limit"
    assert bundle["engine_stats"]["build_time_s"] < 60
    assert bundle["solver_calls"][0]["budget_s"] > 0
    assert bundle["engine_stats"]["model_variables_total"] == 32_078
    assert bundle["engine_stats"]["model_constraints_total"] == 47_797
    assert all(snapshot["hard_violations"] == 0 for snapshot in bundle["snapshots"])
    assert bundle["final_quality"]["soft_consistency"]["matches"] is True
    assert all(
        stage["solver_objective_at_stage_end"] == stage["checker_objective_at_stage_end"]
        for stage in bundle["stage_quality"]
    )
