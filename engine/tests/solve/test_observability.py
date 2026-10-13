"""S18 solver lifecycle observability through the public solve seam."""

from __future__ import annotations

import time
from typing import Any

import pytest
from factories import base_problem, rule, validated
from ortools.sat.python import cp_model

from nsched_engine.compile import model_builder as model_builder_module
from nsched_engine.compile.model_builder import ModelBuilder, model_counts
from nsched_engine.solve import SolveOptions, solve


def test_stage_elapsed_encloses_solver_when_coarse_clock_does_not_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A short solve can begin and end within one coarse Windows clock tick.
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    payload = base_problem()
    payload["rules"] = [rule("hours", "T09", {"target_minutes": 480}, priority="high")]
    result = solve(
        validated(payload),
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert result.publishable
    assert result.trace is not None
    assert len(result.stages) == 1
    call = next(call for call in result.trace.solver_calls if call.phase == "tier")
    assert call.wall_time_s > 0
    assert result.stages[0].seconds >= call.wall_time_s


def test_stats_v3_names_search_seed_and_keeps_v2_aliases() -> None:
    result = solve(
        validated(base_problem()),
        SolveOptions(workers=1, seed=7, diagnose=False),
    )

    assert result.stats["stats_schema_version"] == "nsched-solve-stats/v3"
    assert result.stats["search_seed"] == result.stats["seed"] == 7
    assert result.stats["legacy_fields_version"] == "nsched-solve-stats/v2"
    assert result.stats["num_variables"] == result.stats["model_variables_total"]
    assert (
        result.stats["model_boolean_variables"] + result.stats["model_integer_variables"]
        == result.stats["model_variables_total"]
    )
    assert result.stats["wall_time_s"] == result.stats["engine_wall_time_s"]
    assert result.stats["diagnosis_solver_calls"] == 0
    assert result.stats["diagnosis_solver_wall_time_s"] == 0


def test_trace_is_opt_in_and_default_solve_keeps_no_roster_history() -> None:
    problem = validated(base_problem())

    ordinary = solve(problem, SolveOptions(workers=1, seed=0, diagnose=False))
    observed = solve(
        problem,
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert ordinary.trace is None
    assert observed.trace is not None
    assert ordinary.status == observed.status
    assert ordinary.roster == observed.roster


def test_default_solve_does_not_install_a_solution_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_solver = cp_model.CpSolver

    class CallbackRejectingSolver:
        def __init__(self) -> None:
            self.inner = real_solver()

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def solve(self, model: Any, *args: Any) -> Any:
            assert args == ()
            return self.inner.solve(model)

    monkeypatch.setattr(cp_model, "CpSolver", CallbackRejectingSolver)

    result = solve(
        validated(base_problem()),
        SolveOptions(workers=1, seed=0, diagnose=False),
    )

    assert result.status == "feasible"
    assert result.trace is None


def test_diagnosis_solver_time_is_counted_separately_from_main_solve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_solver = cp_model.CpSolver
    created: list[MeteredSolver] = []

    class MeteredSolver:
        def __init__(self) -> None:
            self.inner = real_solver()
            self.ordinal = len(created)
            created.append(self)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def solve(self, model: Any, *args: Any, **kwargs: Any) -> Any:
            return self.inner.solve(model, *args, **kwargs)

        @property
        def wall_time(self) -> float:
            return 0.25 if self.ordinal == 0 else 10.0

    monkeypatch.setattr(cp_model, "CpSolver", MeteredSolver)
    result = solve(
        validated(
            base_problem(rules=[rule("too-many", "T02", {"shifts": {"codes": ["A"]}, "min": 7})])
        ),
        SolveOptions(
            workers=1,
            seed=0,
            diagnose=True,
            diagnose_time_limit_s=5,
            max_conflicts=1,
        ),
    )

    assert result.status == "infeasible"
    assert result.stats["solver_wall_time_s"] == 0.25
    assert result.stats["diagnosis_solver_calls"] > 0
    assert result.stats["diagnosis_solver_wall_time_s"] == (
        10.0 * result.stats["diagnosis_solver_calls"]
    )
    assert result.stats["diagnosis_solver_wall_time_scope"] == "diagnostic_subsolves"
    assert result.stats["solver_wall_time_scope"] == "main_schedule_solves"


def test_trace_captures_callback_first_solution_tier_ends_and_final_roster() -> None:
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

    result = solve(
        validated(payload),
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert result.trace is not None
    assert [sample.kind for sample in result.trace.snapshots] == [
        "first_feasible",
        "tier_end",
        "tier_end",
        "tier_end",
        "final",
    ]
    assert [sample.tier for sample in result.trace.snapshots] == [
        None,
        "high",
        "normal",
        "low",
        None,
    ]
    assert result.trace.snapshots[0].source == "solution_callback"
    assert result.trace.snapshots[-1].source == "solver_result"
    assert result.trace.snapshots[-1].roster == result.roster

    assert [call.phase for call in result.trace.solver_calls] == [
        "feasibility",
        "tier",
        "tier",
        "tier",
    ]
    assert [call.tier for call in result.trace.solver_calls] == [None, "high", "normal", "low"]
    assert all(call.budget_s > 0 for call in result.trace.solver_calls)
    assert all(call.cp_sat_status for call in result.trace.solver_calls)
    assert all(call.response_num_integers >= 0 for call in result.trace.solver_calls)
    assert all(call.num_conflicts >= 0 for call in result.trace.solver_calls)
    assert all(call.num_branches >= 0 for call in result.trace.solver_calls)
    assert all(call.num_binary_propagations >= 0 for call in result.trace.solver_calls)
    assert all(call.num_integer_propagations >= 0 for call in result.trace.solver_calls)
    assert result.trace.solver_calls[0].first_solution_wall_time_s is not None
    assert (
        0
        <= result.trace.solver_calls[0].first_solution_wall_time_s
        <= result.trace.solver_calls[0].wall_time_s
    )
    assert all(call.first_solution_wall_time_s is None for call in result.trace.solver_calls[1:])

    assert [sample.phase for sample in result.trace.model_samples] == [
        "compiled_before_tier_bounds",
        "after_tier_bound",
        "after_tier_bound",
        "after_tier_bound",
    ]
    constraint_counts = [sample.model_constraints_total for sample in result.trace.model_samples]
    assert constraint_counts == sorted(constraint_counts)
    assert all(
        sample.model_boolean_variables + sample.model_integer_variables
        == sample.model_variables_total
        for sample in result.trace.model_samples
    )


def test_trace_reports_reconcilable_template_model_deltas() -> None:
    problem = validated(
        base_problem(
            rules=[
                rule(
                    "hours",
                    "T09",
                    {"target_minutes": 1_920, "tolerance_minutes": 0},
                    priority="high",
                ),
                rule(
                    "fair",
                    "T10",
                    {"shifts": {"codes": ["N"]}, "max_spread": 1},
                    priority="normal",
                ),
                rule(
                    "wish",
                    "T11",
                    {
                        "staff": {"ids": ["S01"]},
                        "shifts": {"codes": ["P"]},
                        "kind": "prefer",
                    },
                    priority="low",
                ),
                rule(
                    "rest-pattern",
                    "T13",
                    {
                        "staff": {"ids": ["S02"]},
                        "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
                        "window": "horizon",
                        "min_occurrences": 1,
                    },
                    priority="low",
                ),
            ]
        )
    )

    result = solve(
        problem,
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert result.trace is not None
    compiled = result.trace.model_samples[0]
    assert {item.template for item in compiled.template_deltas} == {
        "T09",
        "T10",
        "T11",
        "T13",
    }
    assert all(
        item.model_boolean_variables + item.model_integer_variables == item.model_variables_total
        for item in compiled.template_deltas
    )
    assert compiled.model_variables_total == compiled.base_model_variables_total + sum(
        item.model_variables_total for item in compiled.template_deltas
    )
    assert compiled.model_boolean_variables == compiled.base_model_boolean_variables + sum(
        item.model_boolean_variables for item in compiled.template_deltas
    )
    assert compiled.model_integer_variables == compiled.base_model_integer_variables + sum(
        item.model_integer_variables for item in compiled.template_deltas
    )
    assert compiled.model_constraints_total == compiled.base_model_constraints_total + sum(
        item.model_constraints_total for item in compiled.template_deltas
    )


def test_trace_model_stats_scan_full_proto_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    problem = validated(
        base_problem(
            rules=[
                rule(
                    "hours",
                    "T09",
                    {"target_minutes": 1_920, "tolerance_minutes": 0},
                    priority="high",
                ),
                rule(
                    "fair",
                    "T10",
                    {"shifts": {"codes": ["N"]}, "max_spread": 1},
                    priority="normal",
                ),
                rule(
                    "wish",
                    "T11",
                    {
                        "staff": {"ids": ["S01"]},
                        "shifts": {"codes": ["P"]},
                        "kind": "prefer",
                    },
                    priority="low",
                ),
            ]
        )
    )
    real_model_counts = model_builder_module.model_counts
    full_scans: list[tuple[int, int]] = []

    def counted_model_counts(model: cp_model.CpModel) -> model_builder_module.ModelCounts:
        full_scans.append((len(model.proto.variables), len(model.proto.constraints)))
        return real_model_counts(model)

    monkeypatch.setattr(model_builder_module, "model_counts", counted_model_counts)

    ModelBuilder(problem, collect_model_stats=True).build()

    assert len(full_scans) == 1


def test_trace_model_stats_match_full_proto_without_changing_model() -> None:
    problem = validated(
        base_problem(
            rules=[
                rule(
                    "hours",
                    "T09",
                    {"target_minutes": 1_920, "tolerance_minutes": 0},
                    priority="high",
                ),
                rule(
                    "fair",
                    "T10",
                    {"shifts": {"codes": ["N"]}, "max_spread": 1},
                    priority="normal",
                ),
                rule(
                    "wish",
                    "T11",
                    {
                        "staff": {"ids": ["S01"]},
                        "shifts": {"codes": ["P"]},
                        "kind": "prefer",
                    },
                    priority="low",
                ),
            ]
        )
    )

    plain = ModelBuilder(problem, collect_model_stats=False).build()
    observed = ModelBuilder(problem, collect_model_stats=True).build()
    reconciled = observed.base_model_counts
    for delta in observed.template_model_deltas.values():
        reconciled = reconciled.plus(delta)

    assert str(observed.model.proto) == str(plain.model.proto)
    assert reconciled == model_counts(observed.model)


def test_tier_objective_uses_returned_solution_when_response_metadata_disagrees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_solver = cp_model.CpSolver

    class ResponseProxy:
        def __init__(self, inner: Any, *, offset: int) -> None:
            self.inner = inner
            self.offset = offset

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        @property
        def objective_value(self) -> float:
            return float(self.inner.objective_value) + self.offset

    class MismatchedObjectiveSolver:
        def __init__(self) -> None:
            self.inner = real_solver()
            self.solve_count = 0

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def solve(self, model: Any, *args: Any) -> Any:
            self.solve_count += 1
            return self.inner.solve(model, *args)

        @property
        def objective_value(self) -> float:
            offset = 1 if self.solve_count >= 2 else 0
            return float(self.inner.objective_value) + offset

        @property
        def response_proto(self) -> ResponseProxy:
            offset = 1 if self.solve_count >= 2 else 0
            return ResponseProxy(self.inner.response_proto, offset=offset)

    monkeypatch.setattr(cp_model, "CpSolver", MismatchedObjectiveSolver)
    problem = validated(
        base_problem(
            rules=[
                rule(
                    "soft-A",
                    "T02",
                    {"shifts": {"codes": ["A"]}, "min": 1},
                    priority="high",
                )
            ]
        )
    )

    result = solve(
        problem,
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert result.trace is not None
    tier_snapshot = next(item for item in result.trace.snapshots if item.kind == "tier_end")
    expected = sum(
        item.weight * tier_snapshot.solver_measures[item.id]
        for item in problem.rules
        if item.priority == "high"
    )
    assert result.stages[0].objective == expected
    assert result.trace.solver_calls[1].objective == expected


def test_trace_carries_forward_last_solution_when_a_tier_finds_no_solution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_solver = cp_model.CpSolver

    class UnknownTierSolver:
        def __init__(self) -> None:
            self.inner = real_solver()
            self.solve_count = 0

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def solve(self, model: Any, callback: Any = None) -> Any:
            self.solve_count += 1
            if self.solve_count == 2:
                return cp_model.UNKNOWN
            if callback is None:
                return self.inner.solve(model)
            return self.inner.solve(model, callback)

        def status_name(self, status: Any) -> str:
            return cp_model.CpSolverStatus(status).name

    monkeypatch.setattr(cp_model, "CpSolver", UnknownTierSolver)
    payload = base_problem(
        rules=[
            rule(
                "soft-A",
                "T02",
                {"shifts": {"codes": ["A"]}, "min": 1},
                priority="high",
            )
        ]
    )

    result = solve(
        validated(payload),
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert result.status == "time_limit"
    assert result.trace is not None
    first, tier_end, final = result.trace.snapshots
    assert tier_end.source == "carried_forward"
    assert tier_end.roster == first.roster == final.roster == result.roster
    assert result.stages[0].optimal is False
    assert result.stages[0].bound is None
    assert result.trace.solver_calls[1].outcome == "no_solution_or_proof"
    assert result.trace.solver_calls[1].objective is None
    assert result.trace.solver_calls[1].bound is None


@pytest.mark.parametrize("bad_status", [cp_model.INFEASIBLE, cp_model.MODEL_INVALID])
def test_impossible_or_invalid_tier_status_does_not_publish_a_carried_forward_roster(
    monkeypatch: pytest.MonkeyPatch, bad_status: cp_model.CpSolverStatus
) -> None:
    real_solver = cp_model.CpSolver

    class BadTierSolver:
        def __init__(self) -> None:
            self.inner = real_solver()
            self.solve_count = 0

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def solve(self, model: Any, callback: Any = None) -> Any:
            self.solve_count += 1
            if self.solve_count == 2:
                return bad_status
            if callback is None:
                return self.inner.solve(model)
            return self.inner.solve(model, callback)

        def status_name(self, status: Any) -> str:
            return cp_model.CpSolverStatus(status).name

    monkeypatch.setattr(cp_model, "CpSolver", BadTierSolver)
    problem = validated(
        base_problem(
            rules=[
                rule(
                    "soft-A",
                    "T02",
                    {"shifts": {"codes": ["A"]}, "min": 1},
                    priority="high",
                )
            ]
        )
    )

    result = solve(
        problem,
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert result.status == "error"
    assert result.roster is None
    assert result.publishable is False
    assert "tier high" in result.message
