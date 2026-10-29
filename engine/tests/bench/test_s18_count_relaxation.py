from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

import s18_count_relaxation as count_module  # noqa: E402
from s18_cases import ci_pressure_input_bundle, ci_pressure_witness_bundle  # noqa: E402
from s18_count_relaxation import (  # noqa: E402
    CountSolveOptions,
    build_count_relaxation,
    build_count_relaxation_bundle,
    solve_count_relaxation,
    validate_count_relaxation_bundle,
)
from s18_input import pressure_input_bundle  # noqa: E402
from s18_witness import certify_witness  # noqa: E402

from nsched_engine.check import evaluate  # noqa: E402
from nsched_engine.compile.model_builder import ModelBuilder  # noqa: E402
from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402


def test_count_relaxation_allowed_domain_matches_full_model() -> None:
    parsed = parse_problem(ci_pressure_input_bundle()["payload"])
    assert parsed.problem is not None

    relaxation = build_count_relaxation(parsed.problem)
    full_model = ModelBuilder(parsed.problem).build()

    for staff_id in relaxation.staff_ids:
        for day_index, day in enumerate(relaxation.dates):
            expected = {
                code
                for candidate_staff, candidate_day, code in full_model.x
                if candidate_staff == staff_id and candidate_day == day_index
            }
            assert relaxation.allowed_shifts[(staff_id, day)] == frozenset(expected)


def test_legal_witness_projects_to_valid_counts_with_checker_identical_scores() -> None:
    input_bundle = ci_pressure_input_bundle()
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    roster = certify_witness(input_bundle, ci_pressure_witness_bundle()).roster

    relaxation = build_count_relaxation(parsed.problem)
    counts = relaxation.project_roster(roster)
    relaxation.validate_counts(counts)

    evaluation = evaluate(parsed.problem, roster)
    assert relaxation.score_counts(counts).measures == {
        rule.id: evaluation.measures[rule.id]
        for rule in parsed.problem.rules
        if rule.template in {"T09", "T10"}
    }


def test_ci_count_relaxation_proves_workload_lower_bound_and_witness_upper_bound() -> None:
    parsed = parse_problem(ci_pressure_input_bundle()["payload"])
    assert parsed.problem is not None
    relaxation = build_count_relaxation(parsed.problem)
    options = CountSolveOptions(per_call_time_limit_s=10, workers=1, search_seed=0)

    hours = solve_count_relaxation(relaxation, objective="hours", options=options)
    high = solve_count_relaxation(relaxation, objective="high", options=options)

    assert hours.status == "OPTIMAL"
    assert hours.best_value == hours.bound == 11_520
    assert high.status == "OPTIMAL"
    assert high.best_value == high.bound
    assert high.best_value is not None
    assert high.best_value <= 11_520


def test_tradeoff_bundle_covers_registered_grid_and_reports_progress() -> None:
    input_bundle = deepcopy(ci_pressure_input_bundle())
    input_bundle["payload"]["shift_types"][0]["tags"] = ["day", "night"]
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    input_bundle["fingerprint"] = fingerprint(parsed.problem)
    snapshots: list[dict] = []

    bundle = build_count_relaxation_bundle(
        input_bundle,
        "d" * 40,
        CountSolveOptions(per_call_time_limit_s=1, workers=1, search_seed=0),
        total_time_limit_s=30,
        progress_callback=lambda partial: snapshots.append(partial),
    )

    assert bundle["schema_version"] == "nsched-s18-count-relaxation/v1"
    assert bundle["completion_status"] == "complete"
    assert len(bundle["tradeoff"]) == 10 * 7
    assert {(cell["night_limit"], cell["weekend_limit"]) for cell in bundle["tradeoff"]} == {
        (night, weekend) for night in range(10) for weekend in range(7)
    }
    assert snapshots[0]["completion_status"] == "incomplete"
    assert snapshots[-1]["completion_status"] == "complete"
    for snapshot in snapshots:
        validate_count_relaxation_bundle(snapshot, input_bundle)
    assert bundle["self_consistency"]["lb_hours_grid_equality"] == {
        "applicable": True,
        "passed": True,
    }
    assert bundle["self_consistency"]["lb_high_grid_equality"] == {
        "applicable": True,
        "passed": True,
    }


def test_subsolve_evidence_preserves_solver_bound_and_actual_parameters() -> None:
    parsed = parse_problem(ci_pressure_input_bundle()["payload"])
    assert parsed.problem is not None
    relaxation = build_count_relaxation(parsed.problem)
    options = CountSolveOptions(per_call_time_limit_s=10, workers=1, search_seed=7)

    result = solve_count_relaxation(relaxation, objective="hours", options=options)

    assert result.status == "OPTIMAL"
    assert result.raw_solver_bound == result.best_value
    assert result.parameters["time_limit_s"] == 10
    assert 0 <= result.parameters["solver_time_limit_s"] <= 10
    assert result.parameters["workers"] == 1
    assert result.parameters["search_seed"] == 7


def test_strict_bundle_validator_recomputes_count_constraints_and_scores() -> None:
    input_bundle = deepcopy(ci_pressure_input_bundle())
    input_bundle["payload"]["shift_types"][0]["tags"] = ["day", "night"]
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    input_bundle["fingerprint"] = fingerprint(parsed.problem)
    bundle = build_count_relaxation_bundle(
        input_bundle,
        "d" * 40,
        CountSolveOptions(per_call_time_limit_s=1, workers=1, search_seed=0),
        total_time_limit_s=30,
    )

    validate_count_relaxation_bundle(bundle, input_bundle)

    tampered = deepcopy(bundle)
    first_staff = next(iter(tampered["lb_hours"]["count_solution"]))
    first_shift = next(iter(tampered["lb_hours"]["count_solution"][first_staff]))
    tampered["lb_hours"]["count_solution"][first_staff][first_shift][0] += 1
    with pytest.raises(ValueError, match="count|constraint|score"):
        validate_count_relaxation_bundle(tampered, input_bundle)

    tampered_bound = deepcopy(bundle)
    tampered_bound["lb_hours"]["raw_solver_bound"] += 1e-8
    with pytest.raises(ValueError, match="bound"):
        validate_count_relaxation_bundle(tampered_bound, input_bundle)

    tampered_workers = deepcopy(bundle)
    tampered_workers["lb_hours"]["parameters"]["workers"] = 16
    with pytest.raises(ValueError, match="parameters|workers"):
        validate_count_relaxation_bundle(tampered_workers, input_bundle)

    tampered_self_check = deepcopy(bundle)
    tampered_self_check["self_consistency"]["optimal_grid_monotone"] = False
    with pytest.raises(ValueError, match="self_consistency"):
        validate_count_relaxation_bundle(tampered_self_check, input_bundle)


def test_frozen_200_count_workload_lower_bound_is_at_least_supply_bound() -> None:
    parsed = parse_problem(pressure_input_bundle(0)["payload"])
    assert parsed.problem is not None

    result = solve_count_relaxation(
        build_count_relaxation(parsed.problem),
        objective="hours",
        options=CountSolveOptions(per_call_time_limit_s=20, workers=1, search_seed=0),
    )

    assert result.status == "OPTIMAL"
    assert result.best_value is not None
    assert result.best_value >= 21_321


def test_bundle_rejects_false_source_identity_before_any_subsolve() -> None:
    with pytest.raises(ValueError, match="source_commit"):
        build_count_relaxation_bundle(
            ci_pressure_input_bundle(),
            "deadbeef",
            CountSolveOptions(per_call_time_limit_s=1, workers=1, search_seed=0),
            total_time_limit_s=0,
        )


def test_total_budget_counts_modeling_and_does_not_claim_unrun_grid_equality(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    input_bundle = deepcopy(ci_pressure_input_bundle())
    input_bundle["payload"]["shift_types"][0]["tags"] = ["day", "night"]
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    input_bundle["fingerprint"] = fingerprint(parsed.problem)
    calls = 0

    def controlled_clock() -> float:
        nonlocal calls
        calls += 1
        return 0.0 if calls <= 10 else 100.0

    monkeypatch.setattr(count_module, "perf_counter", controlled_clock)
    bundle = build_count_relaxation_bundle(
        input_bundle,
        "d" * 40,
        CountSolveOptions(per_call_time_limit_s=10, workers=1, search_seed=0),
        total_time_limit_s=10,
    )

    assert bundle["lb_hours"]["status"] == "OPTIMAL"
    assert bundle["lb_high"]["status"] == "OPTIMAL"
    assert bundle["tradeoff"][0]["status"] == "OPTIMAL"
    assert all(cell["status"] == "not_run" for cell in bundle["tradeoff"][1:])
    assert bundle["lb_hours"]["parameters"]["solver_time_limit_s"] == 10
    assert bundle["self_consistency"]["lb_high_grid_equality"] == {
        "applicable": False,
        "passed": None,
    }


def test_validator_enforces_all_tradeoff_status_cost_and_walltime_contracts() -> None:
    input_bundle = deepcopy(ci_pressure_input_bundle())
    input_bundle["payload"]["shift_types"][0]["tags"] = ["day", "night"]
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    input_bundle["fingerprint"] = fingerprint(parsed.problem)
    base = build_count_relaxation_bundle(
        input_bundle,
        "d" * 40,
        CountSolveOptions(per_call_time_limit_s=1, workers=1, search_seed=0),
        total_time_limit_s=30,
    )

    feasible = deepcopy(base)
    feasible["completion_status"] = "incomplete"
    feasible_cell = feasible["tradeoff"][0]
    feasible_cell["status"] = "FEASIBLE"
    feasible_cell["proven"] = False
    feasible_cell["cost"] = {
        "kind": "interval",
        "proven": False,
        "lower": 0.0,
        "upper": 0.0,
    }
    validate_count_relaxation_bundle(feasible, input_bundle)

    infeasible = deepcopy(base)
    infeasible["completion_status"] = "incomplete"
    source = infeasible["tradeoff"][0]
    for field in (
        "best_value",
        "bound",
        "raw_solver_bound",
        "count_solution",
        "measures",
        "actual_spreads",
    ):
        source[field] = None
    source["status"] = "INFEASIBLE"
    source["proven"] = False
    source["cost"] = {"kind": "not_computable", "reason": "cell_infeasible"}
    implied = infeasible["tradeoff"][1]
    for field in (
        "best_value",
        "bound",
        "raw_solver_bound",
        "count_solution",
        "measures",
        "actual_spreads",
    ):
        implied[field] = None
    implied.update(
        {
            "status": "implied_infeasible",
            "proven": False,
            "wall_time_s": 0.0,
            "parameters": None,
            "implied_by": {"night_limit": 9, "weekend_limit": 6},
            "cost": {
                "kind": "not_computable",
                "reason": "cell_implied_infeasible",
            },
        }
    )
    validate_count_relaxation_bundle(infeasible, input_bundle)

    unknown = deepcopy(base)
    unknown["completion_status"] = "incomplete"
    unknown_cell = unknown["tradeoff"][0]
    for field in (
        "best_value",
        "bound",
        "raw_solver_bound",
        "count_solution",
        "measures",
        "actual_spreads",
    ):
        unknown_cell[field] = None
    unknown_cell.update(
        {
            "status": "UNKNOWN",
            "proven": False,
            "cost": {
                "kind": "not_computable",
                "reason": "cell_unknown_no_solution",
            },
        }
    )
    validate_count_relaxation_bundle(unknown, input_bundle)
    unknown_cell["wall_time_s"] = float("nan")
    with pytest.raises(ValueError, match="wall time"):
        validate_count_relaxation_bundle(unknown, input_bundle)

    not_run = deepcopy(base)
    not_run["completion_status"] = "incomplete"
    not_run_cell = not_run["tradeoff"][0]
    for field in (
        "best_value",
        "bound",
        "raw_solver_bound",
        "count_solution",
        "measures",
        "actual_spreads",
    ):
        not_run_cell[field] = None
    not_run_cell.update(
        {
            "status": "not_run",
            "proven": False,
            "wall_time_s": 0.0,
            "parameters": None,
            "cost": {"kind": "not_computable", "reason": "cell_not_run"},
        }
    )
    validate_count_relaxation_bundle(not_run, input_bundle)
