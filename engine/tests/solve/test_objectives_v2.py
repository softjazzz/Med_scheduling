"""S18 objective observations are derived from the returned CP-SAT solution."""

from __future__ import annotations

import sys
from pathlib import Path

from factories import base_problem, rule, validated

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402

from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


def test_default_hint_records_the_returned_solution_objective_and_solver_info() -> None:
    """A real 30-person solve exposes objective evidence only for solved quality calls."""
    parsed = parse_problem(ci_pressure_input_bundle()["payload"])
    assert parsed.problem is not None
    result = solve(
        parsed.problem,
        SolveOptions(
            time_limit_s=10,
            workers=1,
            seed=0,
            diagnose=False,
            capture_trace=True,
        ),
    )

    assert result.publishable
    assert result.trace is not None
    feasibility, *quality_calls = result.trace.solver_calls
    assert feasibility.solution_objective is None
    assert feasibility.solution_info is None
    assert quality_calls
    for call in quality_calls:
        if call.outcome in {"proven_optimal", "feasible_not_proven"}:
            assert call.solution_objective == call.objective
            assert isinstance(call.solution_info, str) and call.solution_info
        else:
            assert call.solution_objective is None
            assert call.solution_info is None


def test_full_solution_hint_records_objectives_only_for_new_quality_solutions() -> None:
    parsed = parse_problem(ci_pressure_input_bundle()["payload"])
    assert parsed.problem is not None
    result = solve(
        parsed.problem,
        SolveOptions(
            time_limit_s=10,
            workers=1,
            seed=0,
            diagnose=False,
            capture_trace=True,
            hint_mode="current_solution",
        ),
    )

    assert result.publishable
    assert result.trace is not None
    for call in result.trace.solver_calls:
        has_new_quality_solution = call.phase == "tier" and call.outcome in {
            "proven_optimal",
            "feasible_not_proven",
        }
        if has_new_quality_solution:
            assert call.solution_objective == call.objective
            assert isinstance(call.solution_info, str) and call.solution_info
        else:
            assert call.solution_objective is None
            assert call.solution_info is None


def test_trace_disabled_keeps_objective_observation_work_out_of_production_path() -> None:
    parsed = parse_problem(ci_pressure_input_bundle()["payload"])
    assert parsed.problem is not None

    result = solve(
        parsed.problem,
        SolveOptions(
            time_limit_s=10,
            workers=1,
            seed=0,
            diagnose=False,
            capture_trace=False,
        ),
    )

    assert result.publishable
    assert result.trace is None


def test_real_solve_recomputes_constant_offset_and_signed_objective_terms() -> None:
    problem = validated(
        base_problem(
            baseline=[{"staff_id": "S01", "date": "2026-11-02", "shift_code": "P"}],
            rules=[
                rule("no-A", "T03", {"staff": {}, "shifts": {"codes": ["A"]}}),
                rule(
                    "want-A",
                    "T02",
                    {"shifts": {"codes": ["A"]}, "min": 1},
                    priority="high",
                ),
                rule(
                    "stability",
                    "T12",
                    {"cell_weight": 1, "person_weight": 0},
                    priority="normal",
                ),
            ],
        )
    )
    result = solve(
        problem,
        SolveOptions(workers=1, diagnose=False, capture_trace=True),
    )

    assert result.status == "optimal"
    assert result.trace is not None
    quality_calls = [call for call in result.trace.solver_calls if call.phase == "tier"]
    assert [call.objective for call in quality_calls] == [7, 0]
    assert [call.solution_objective for call in quality_calls] == [7, 0]
    assert all(call.solution_info for call in quality_calls)
