"""Real solve/check tests for the declared feasibility allocation contract."""

import sys
import time
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from ortools.sat.python import cp_model

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402

from nsched_engine.check import evaluate  # noqa: E402
from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


def pressure_problem():
    payload = ci_pressure_input_bundle()["payload"]
    for rule in payload["rules"]:
        if rule["id"] == "fair-weekends":
            rule["priority"] = "normal"
    parsed = parse_problem(payload)
    assert parsed.problem is not None
    return parsed.problem


def test_remaining_feasibility_receives_same_remaining_reading(monkeypatch):
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    result = solve(
        pressure_problem(),
        SolveOptions(
            time_limit_s=10,
            workers=1,
            diagnose=False,
            capture_trace=True,
            feasibility_budget="remaining",
        ),
    )
    assert result.publishable and result.trace is not None
    assert result.stats["feasibility_budget_mode"] == "remaining"
    assert (
        result.trace.solver_calls[0].budget_s
        == result.stats["feasibility_remaining_before_s"]
        == 10
    )
    assert result.roster is not None and not evaluate(pressure_problem(), result.roster).violations


@pytest.mark.parametrize("mode", ["tier_share", "remaining"])
def test_unknown_explains_actual_allocated_and_elapsed_time_without_retries(monkeypatch, mode):
    reads = count()
    # Build has exhausted the synthetic Python deadline. CP-SAT really executes
    # with its existing 1ms minimum; no solver return value is substituted.
    monkeypatch.setattr(time, "monotonic", lambda: 100.0 if next(reads) < 4 else 111.0)
    result = solve(
        pressure_problem(),
        SolveOptions(
            time_limit_s=10, workers=1, diagnose=False, capture_trace=True, feasibility_budget=mode
        ),
    )
    assert result.status == "unknown" and not result.publishable
    assert result.trace is not None and len(result.trace.solver_calls) == 1
    assert (
        result.trace.solver_calls[0].budget_s == result.stats["feasibility_remaining_before_s"] == 0
    )
    assert "feasibility search had 0.0s" in result.message
    assert "engine used 11.0s of the 10s time limit" in result.message
    assert "no compliant roster found and infeasibility not proven" in result.message


def test_tier_share_unknown_does_not_claim_total_limit_reached(monkeypatch):
    reads = count()
    monkeypatch.setattr(time, "monotonic", lambda: 100.0 if next(reads) < 4 else 109.999)
    result = solve(
        pressure_problem(),
        SolveOptions(time_limit_s=10, workers=1, diagnose=False, capture_trace=True),
    )
    assert result.status == "unknown" and result.trace is not None
    call = result.trace.solver_calls[0]
    assert call.budget_s == result.stats["feasibility_remaining_before_s"] / 2
    assert result.stats["engine_wall_time_s"] < 10
    assert f"feasibility search had {call.budget_s:.1f}s" in result.message
    assert f"engine used {result.stats['engine_wall_time_s']:.1f}s" in result.message
    assert "reached" not in result.message


@pytest.mark.parametrize("mode,expected", [(None, 5), ("tier_share", 5), ("remaining", 10)])
def test_first_call_has_no_objective_and_near_deadline_tiers_carry_forward(
    monkeypatch, mode, expected
):
    original_solve = cp_model.CpSolver.solve
    objectives = []

    def observed_solve(self, model, *args: Any, **kwargs: Any):
        objectives.append(model.proto.has_objective() or model.proto.has_floating_point_objective())
        return original_solve(self, model, *args, **kwargs)

    # Observation only: all calls still execute the real CP-SAT method.
    monkeypatch.setattr(cp_model.CpSolver, "solve", observed_solve)
    reads = count()
    monkeypatch.setattr(time, "monotonic", lambda: 100.0 if next(reads) < 5 else 111.0)
    options = {} if mode is None else {"feasibility_budget": mode}
    result = solve(
        pressure_problem(),
        SolveOptions(time_limit_s=10, workers=1, diagnose=False, capture_trace=True, **options),
    )
    assert result.publishable and result.status == "time_limit" and result.trace is not None
    assert objectives == [False, True, True]
    assert len(result.trace.model_samples) == 3
    first, high, normal = result.trace.solver_calls
    assert first.budget_s == expected
    assert result.stats["feasibility_remaining_before_s"] == 10
    assert result.stats["feasibility_budget_mode"] == (mode or "tier_share")
    assert high.budget_s == normal.budget_s == 0
    assert high.cp_sat_status == normal.cp_sat_status == "UNKNOWN"
    assert all(
        s.source == "carried_forward" for s in result.trace.snapshots if s.kind == "tier_end"
    )
    assert result.roster is not None and not evaluate(pressure_problem(), result.roster).violations
