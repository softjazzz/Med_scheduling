"""Solving: feasibility, then tiered optimisation of soft rules.

Constraint model 4.2; S01 AC-15 .. AC-19; S02 AC-01 .. AC-05, AC-13, AC-14.

Status semantics:
* ``feasible``  - all hard rules satisfied and there was nothing to optimise;
* ``optimal``   - every tier's objective proven optimal;
* ``time_limit``- a solution satisfying all hard rules, but at least one tier was
                  not proven optimal before the time ran out;
* ``infeasible``- hard rules proven unsatisfiable (no roster, diagnosis attached);
* ``unknown``   - no solution and no proof within the time limit;
* ``error``     - solver failure, or a solution rejected by the independent checker.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import ortools
from ortools.sat.python import cp_model

from nsched_engine.check import Violation, evaluate
from nsched_engine.compile import ModelBuilder
from nsched_engine.compile.model_builder import TIERS, model_counts
from nsched_engine.problem.validate import ValidatedProblem

Status = Literal["optimal", "feasible", "time_limit", "infeasible", "unknown", "error"]
Roster = dict[tuple[str, date], str]
SolverOutcome = Literal[
    "proven_optimal",
    "proven_infeasible",
    "feasible_not_proven",
    "no_solution_or_proof",
    "solver_error",
]


@dataclass(frozen=True)
class TemplateModelDelta:
    template: str
    model_variables_total: int
    model_boolean_variables: int
    model_integer_variables: int
    model_constraints_total: int


@dataclass(frozen=True)
class ModelSample:
    phase: Literal["compiled_before_tier_bounds", "after_tier_bound"]
    tier: str | None
    assignment_variables: int
    model_variables_total: int
    model_boolean_variables: int
    model_integer_variables: int
    model_constraints_total: int
    base_model_variables_total: int
    base_model_boolean_variables: int
    base_model_integer_variables: int
    base_model_constraints_total: int
    template_deltas: tuple[TemplateModelDelta, ...]


@dataclass(frozen=True)
class SolverCallSample:
    phase: Literal["feasibility", "tier"]
    tier: str | None
    budget_s: float
    cp_sat_status: str
    outcome: SolverOutcome
    objective: float | None
    bound: float | None
    response_size_phase: Literal["solver_response_after_presolve"]
    response_num_integers: int
    response_num_booleans: int
    response_num_fixed_booleans: int
    num_conflicts: int
    num_branches: int
    num_binary_propagations: int
    num_integer_propagations: int
    num_restarts: int
    num_lp_iterations: int
    first_solution_wall_time_s: float | None
    wall_time_s: float
    deterministic_time_s: float


@dataclass(frozen=True)
class SolutionSnapshot:
    kind: Literal["first_feasible", "tier_end", "final"]
    tier: str | None
    source: Literal["solution_callback", "solver_result", "carried_forward"]
    roster: Roster
    solver_measures: dict[str, int]


@dataclass(frozen=True)
class SolveTrace:
    schema_version: Literal["nsched-solve-trace/v1"]
    model_samples: tuple[ModelSample, ...]
    solver_calls: tuple[SolverCallSample, ...]
    snapshots: tuple[SolutionSnapshot, ...]


@dataclass(frozen=True)
class SolveOptions:
    time_limit_s: float = 10.0
    workers: int = 8
    seed: int = 0
    diagnose: bool = True
    diagnose_time_limit_s: float = 10.0
    max_conflicts: int = 1  # disjoint rule conflicts to look for when infeasible
    capture_trace: bool = False


@dataclass(frozen=True)
class StageResult:
    tier: str
    objective: int
    bound: int | None
    optimal: bool
    seconds: float


@dataclass(frozen=True)
class SolveResult:
    status: Status
    roster: Roster | None
    publishable: bool
    message: str
    violations: tuple[Violation, ...] = ()
    diagnosis: Any = None  # nsched_engine.diagnose.Diagnosis, set when infeasible
    stats: dict[str, Any] = field(default_factory=dict)
    stages: tuple[StageResult, ...] = ()
    measures: dict[str, int] = field(default_factory=dict)  # from the independent checker
    solver_measures: dict[str, int] = field(default_factory=dict)  # soft rules, solver side
    breaches: dict[str, tuple[Violation, ...]] = field(default_factory=dict)
    trace: SolveTrace | None = None


def overall_status(stages: tuple[StageResult, ...]) -> Status:
    if not stages:
        return "feasible"
    return "optimal" if all(s.optimal for s in stages) else "time_limit"


def configure(solver: cp_model.CpSolver, time_limit_s: float, workers: int, seed: int) -> None:
    solver.parameters.max_time_in_seconds = max(time_limit_s, 0.001)
    solver.parameters.num_workers = workers
    solver.parameters.random_seed = seed


class _Clock:
    def __init__(self, seconds: float) -> None:
        self.deadline = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())


def _finish_stats(stats: dict[str, Any], started: float) -> None:
    elapsed = time.monotonic() - started
    stats["engine_wall_time_s"] = elapsed
    stats["wall_time_s"] = elapsed  # backwards-compatible name for end-to-end time


def solve(problem: ValidatedProblem, options: SolveOptions | None = None) -> SolveResult:
    options = options or SolveOptions()
    run_started = time.monotonic()
    clock = _Clock(options.time_limit_s)
    build_started = time.monotonic()
    builder = ModelBuilder(problem, collect_model_stats=options.capture_trace).build()
    build_time_s = time.monotonic() - build_started
    model = builder.model
    compiled_counts = model_counts(model)
    tiers = [(t, obj) for t in TIERS if (obj := builder.tier_objective(t)) is not None]
    soft_rules = [r.id for r in builder.rules if r.priority != "hard"]
    model_samples: list[ModelSample] = []
    solver_calls: list[SolverCallSample] = []
    snapshots: list[SolutionSnapshot] = []
    if options.capture_trace:
        model_samples.append(_model_sample(builder, "compiled_before_tier_bounds", None))

    solver = cp_model.CpSolver()
    feasibility_budget = clock.remaining() / 2 if tiers else clock.remaining()
    configure(solver, feasibility_budget, options.workers, options.seed)
    first_solution = _FirstSolutionRecorder(builder, soft_rules) if options.capture_trace else None
    status = (
        solver.solve(model, first_solution) if first_solution is not None else solver.solve(model)
    )
    feasibility_status = solver.status_name(status)
    if options.capture_trace:
        solver_calls.append(
            _solver_call_sample(
                solver,
                status,
                phase="feasibility",
                tier=None,
                budget_s=feasibility_budget,
                first_solution_wall_time_s=(
                    first_solution.wall_time_s if first_solution is not None else None
                ),
            )
        )
    stats: dict[str, Any] = {
        "stats_schema_version": "nsched-solve-stats/v3",
        "legacy_fields_version": "nsched-solve-stats/v2",
        "assignment_variables": len(builder.x),
        "model_variables_total": compiled_counts.model_variables_total,
        "model_boolean_variables": compiled_counts.model_boolean_variables,
        "model_integer_variables": compiled_counts.model_integer_variables,
        "num_variables": compiled_counts.model_variables_total,
        "model_constraints_total": compiled_counts.model_constraints_total,
        "num_constraints": compiled_counts.model_constraints_total,
        "model_size_phase": "compiled_before_tier_bounds",
        "build_time_s": build_time_s,
        "solver_wall_time_s": solver.wall_time,
        "solver_wall_time_scope": "main_schedule_solves",
        "diagnosis_wall_time_s": 0.0,
        "diagnosis_solver_wall_time_s": 0.0,
        "diagnosis_solver_calls": 0,
        "diagnosis_solver_wall_time_scope": "diagnostic_subsolves",
        "check_time_s": 0.0,
        "ortools_version": ortools.__version__,
        "workers": options.workers,
        "search_seed": options.seed,
        "seed": options.seed,
        "time_limit_s": options.time_limit_s,
        "feasibility_cp_sat_status": feasibility_status,
        "cp_sat_status": feasibility_status,
    }

    if status == cp_model.INFEASIBLE:
        diagnosis = None
        if options.diagnose:
            from nsched_engine.diagnose import DiagnosisMetrics, diagnose

            diagnosis_started = time.monotonic()
            diagnosis_metrics = DiagnosisMetrics()
            diagnosis = diagnose(
                problem,
                options,
                known_infeasible=True,
                metrics=diagnosis_metrics,
            )
            stats["diagnosis_wall_time_s"] = time.monotonic() - diagnosis_started
            stats["diagnosis_solver_wall_time_s"] = diagnosis_metrics.solver_wall_time_s
            stats["diagnosis_solver_calls"] = diagnosis_metrics.solver_calls
        _finish_stats(stats, run_started)
        return SolveResult(
            "infeasible",
            None,
            False,
            "hard rules cannot all be satisfied",
            diagnosis=diagnosis,
            stats=stats,
            trace=_trace(options.capture_trace, model_samples, solver_calls, snapshots),
        )
    if status == cp_model.UNKNOWN:
        _finish_stats(stats, run_started)
        return SolveResult(
            "unknown",
            None,
            False,
            f"time limit of {options.time_limit_s}s reached without a solution or proof",
            stats=stats,
            trace=_trace(options.capture_trace, model_samples, solver_calls, snapshots),
        )
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        _finish_stats(stats, run_started)
        return SolveResult(
            "error",
            None,
            False,
            f"solver returned {solver.status_name(status)}",
            stats=stats,
            trace=_trace(options.capture_trace, model_samples, solver_calls, snapshots),
        )

    if first_solution is not None and first_solution.values is None:
        _finish_stats(stats, run_started)
        return SolveResult(
            "error",
            None,
            False,
            "internal error: CP-SAT returned a solution without invoking the solution callback",
            stats=stats,
            trace=_trace(options.capture_trace, model_samples, solver_calls, snapshots),
        )

    values = _snapshot(builder, solver, soft_rules)
    if first_solution is not None:
        first_values = first_solution.values
        if first_values is None:  # guarded above; keeps the type narrow
            raise RuntimeError("first solution callback value unexpectedly missing")
        snapshots.append(
            _solution_snapshot(
                builder,
                first_values,
                kind="first_feasible",
                tier=None,
                source="solution_callback",
            )
        )
    stages: list[StageResult] = []
    for position, (tier, objective) in enumerate(tiers):
        started = time.monotonic()
        model.clear_hints()
        for key, var in builder.x.items():
            model.add_hint(var, values.cells[key])
        model.clear_objective()
        model.minimize(objective)
        budget = clock.remaining() / (len(tiers) - position)
        configure(solver, budget, options.workers, options.seed)
        tier_status = solver.solve(model)
        if options.capture_trace:
            solver_calls.append(
                _solver_call_sample(
                    solver,
                    tier_status,
                    phase="tier",
                    tier=tier,
                    budget_s=budget,
                )
            )
        stats["solver_wall_time_s"] += solver.wall_time
        stats["cp_sat_status"] = solver.status_name(tier_status)
        if tier_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            values = _snapshot(builder, solver, soft_rules)
            achieved = round(solver.objective_value)
            bound = round(solver.best_objective_bound)
            proven = tier_status == cp_model.OPTIMAL
            snapshot_source: Literal["solver_result", "carried_forward"] = "solver_result"
        elif tier_status == cp_model.UNKNOWN:  # no improvement found in time: keep previous
            achieved = sum(
                r.weight * values.measures[r.id] for r in builder.rules if r.priority == tier
            )
            bound = None
            proven = False
            snapshot_source = "carried_forward"
        else:
            _finish_stats(stats, run_started)
            return SolveResult(
                "error",
                None,
                False,
                f"solver returned {solver.status_name(tier_status)} while optimizing tier {tier}",
                stats=stats,
                stages=tuple(stages),
                trace=_trace(options.capture_trace, model_samples, solver_calls, snapshots),
            )
        stages.append(StageResult(tier, achieved, bound, proven, time.monotonic() - started))
        if options.capture_trace:
            snapshots.append(
                _solution_snapshot(
                    builder,
                    values,
                    kind="tier_end",
                    tier=tier,
                    source=snapshot_source,
                )
            )
        model.add(objective <= achieved)
        if options.capture_trace:
            model_samples.append(_model_sample(builder, "after_tier_bound", tier))
    model.clear_objective()

    roster = _roster(builder, values)
    if options.capture_trace:
        snapshots.append(
            _solution_snapshot(
                builder,
                values,
                kind="final",
                tier=None,
                source="solver_result",
            )
        )
    check_started = time.monotonic()
    evaluation = evaluate(problem, roster)
    stats["check_time_s"] = time.monotonic() - check_started
    _finish_stats(stats, run_started)
    if evaluation.violations:
        return SolveResult(
            "error",
            None,
            False,
            f"internal error: solution failed independent check ({len(evaluation.violations)})",
            violations=evaluation.violations,
            stats=stats,
            trace=_trace(options.capture_trace, model_samples, solver_calls, snapshots),
        )
    final = overall_status(tuple(stages))
    message = {
        "feasible": "all hard rules satisfied",
        "optimal": "all hard rules satisfied; every tier proven optimal",
        "time_limit": "all hard rules satisfied; time limit reached before proving optimality",
    }[final]
    return SolveResult(
        final,
        roster,
        True,
        message,
        stats=stats,
        stages=tuple(stages),
        measures=evaluation.measures,
        solver_measures=values.measures,
        breaches=evaluation.breaches,
        trace=_trace(options.capture_trace, model_samples, solver_calls, snapshots),
    )


@dataclass(frozen=True)
class _Values:
    cells: dict[tuple[str, int, str], int]
    measures: dict[str, int]


class _FirstSolutionRecorder(cp_model.CpSolverSolutionCallback):
    """Keep only the first CP-SAT solution without changing the search."""

    def __init__(self, builder: ModelBuilder, soft: list[str]) -> None:
        super().__init__()
        self._builder = builder
        self._soft = soft
        self.values: _Values | None = None
        self.wall_time_s: float | None = None

    def on_solution_callback(self) -> None:
        if self.values is None:
            self.wall_time_s = float(self.wall_time)
            self.values = _capture_values(
                self._builder,
                self.boolean_value,
                self.value,
                self._soft,
            )


def _capture_values(
    builder: ModelBuilder,
    boolean_value: Callable[[Any], bool],
    value: Callable[[Any], int],
    soft: list[str],
) -> _Values:
    cells = {key: int(boolean_value(var)) for key, var in builder.x.items()}
    measures = {}
    for rule_id in soft:
        expr = builder.measure(rule_id)
        measures[rule_id] = expr if isinstance(expr, int) else int(value(expr))
    return _Values(cells, measures)


def _snapshot(builder: ModelBuilder, solver: cp_model.CpSolver, soft: list[str]) -> _Values:
    return _capture_values(builder, solver.boolean_value, solver.value, soft)


def _roster(builder: ModelBuilder, values: _Values) -> Roster:
    return {
        (staff_id, builder.index.dates[day]): code
        for (staff_id, day, code), on in values.cells.items()
        if on
    }


def _solution_snapshot(
    builder: ModelBuilder,
    values: _Values,
    *,
    kind: Literal["first_feasible", "tier_end", "final"],
    tier: str | None,
    source: Literal["solution_callback", "solver_result", "carried_forward"],
) -> SolutionSnapshot:
    return SolutionSnapshot(kind, tier, source, _roster(builder, values), dict(values.measures))


def _model_sample(
    builder: ModelBuilder,
    phase: Literal["compiled_before_tier_bounds", "after_tier_bound"],
    tier: str | None,
) -> ModelSample:
    counts = model_counts(builder.model)
    base = builder.base_model_counts
    return ModelSample(
        phase=phase,
        tier=tier,
        assignment_variables=len(builder.x),
        model_variables_total=counts.model_variables_total,
        model_boolean_variables=counts.model_boolean_variables,
        model_integer_variables=counts.model_integer_variables,
        model_constraints_total=counts.model_constraints_total,
        base_model_variables_total=base.model_variables_total,
        base_model_boolean_variables=base.model_boolean_variables,
        base_model_integer_variables=base.model_integer_variables,
        base_model_constraints_total=base.model_constraints_total,
        template_deltas=tuple(
            TemplateModelDelta(
                template,
                delta.model_variables_total,
                delta.model_boolean_variables,
                delta.model_integer_variables,
                delta.model_constraints_total,
            )
            for template, delta in sorted(builder.template_model_deltas.items())
        ),
    )


def _solver_outcome(status: cp_model.CpSolverStatus) -> SolverOutcome:
    if status == cp_model.OPTIMAL:
        return "proven_optimal"
    if status == cp_model.INFEASIBLE:
        return "proven_infeasible"
    if status == cp_model.FEASIBLE:
        return "feasible_not_proven"
    if status == cp_model.UNKNOWN:
        return "no_solution_or_proof"
    return "solver_error"


def _solver_call_sample(
    solver: cp_model.CpSolver,
    status: cp_model.CpSolverStatus,
    *,
    phase: Literal["feasibility", "tier"],
    tier: str | None,
    budget_s: float,
    first_solution_wall_time_s: float | None = None,
) -> SolverCallSample:
    response = solver.response_proto
    has_solution = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    return SolverCallSample(
        phase=phase,
        tier=tier,
        budget_s=budget_s,
        cp_sat_status=solver.status_name(status),
        outcome=_solver_outcome(status),
        objective=float(response.objective_value) if has_solution and phase == "tier" else None,
        bound=float(response.best_objective_bound) if has_solution and phase == "tier" else None,
        response_size_phase="solver_response_after_presolve",
        response_num_integers=int(response.num_integers),
        response_num_booleans=int(response.num_booleans),
        response_num_fixed_booleans=int(response.num_fixed_booleans),
        num_conflicts=int(response.num_conflicts),
        num_branches=int(response.num_branches),
        num_binary_propagations=int(response.num_binary_propagations),
        num_integer_propagations=int(response.num_integer_propagations),
        num_restarts=int(response.num_restarts),
        num_lp_iterations=int(response.num_lp_iterations),
        first_solution_wall_time_s=first_solution_wall_time_s,
        wall_time_s=float(response.wall_time),
        deterministic_time_s=float(response.deterministic_time),
    )


def _trace(
    enabled: bool,
    model_samples: list[ModelSample],
    solver_calls: list[SolverCallSample],
    snapshots: list[SolutionSnapshot],
) -> SolveTrace | None:
    if not enabled:
        return None
    return SolveTrace(
        "nsched-solve-trace/v1",
        tuple(model_samples),
        tuple(solver_calls),
        tuple(snapshots),
    )


# -- diff ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    staff_id: str
    date: date
    before: str | None
    after: str | None


@dataclass(frozen=True)
class RosterDiff:
    changes: tuple[Change, ...]
    changed_cells: int
    changed_people: int


def diff(
    before: Mapping[tuple[str, date], str], after: Mapping[tuple[str, date], str]
) -> RosterDiff:
    """Every cell whose shift differs between two rosters (S02 AC-14)."""
    keys = sorted(set(before) | set(after))
    changes = tuple(
        Change(s, d, before.get((s, d)), after.get((s, d)))
        for s, d in keys
        if before.get((s, d)) != after.get((s, d))
    )
    return RosterDiff(changes, len(changes), len({c.staff_id for c in changes}))
