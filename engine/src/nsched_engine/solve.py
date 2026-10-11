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
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import ortools
from ortools.sat.python import cp_model

from nsched_engine.check import Violation, evaluate
from nsched_engine.compile import ModelBuilder
from nsched_engine.compile.model_builder import TIERS
from nsched_engine.problem.validate import ValidatedProblem

Status = Literal["optimal", "feasible", "time_limit", "infeasible", "unknown", "error"]
Roster = dict[tuple[str, date], str]


@dataclass(frozen=True)
class SolveOptions:
    time_limit_s: float = 10.0
    workers: int = 8
    seed: int = 0
    diagnose: bool = True
    diagnose_time_limit_s: float = 10.0
    max_conflicts: int = 1  # disjoint rule conflicts to look for when infeasible


@dataclass(frozen=True)
class StageResult:
    tier: str
    objective: int
    bound: int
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
    builder = ModelBuilder(problem).build()
    build_time_s = time.monotonic() - build_started
    model = builder.model
    tiers = [(t, obj) for t in TIERS if (obj := builder.tier_objective(t)) is not None]
    soft_rules = [r.id for r in builder.rules if r.priority != "hard"]

    solver = cp_model.CpSolver()
    feasibility_budget = clock.remaining() / 2 if tiers else clock.remaining()
    configure(solver, feasibility_budget, options.workers, options.seed)
    status = solver.solve(model)
    feasibility_status = solver.status_name(status)
    stats: dict[str, Any] = {
        "stats_schema_version": "nsched-solve-stats/v2",
        "assignment_variables": len(builder.x),
        "model_variables_total": len(model.proto.variables),
        "num_variables": len(model.proto.variables),
        "model_constraints_total": len(model.proto.constraints),
        "num_constraints": len(model.proto.constraints),
        "model_size_phase": "compiled_before_tier_bounds",
        "build_time_s": build_time_s,
        "solver_wall_time_s": solver.wall_time,
        "solver_wall_time_scope": "main_schedule_solves",
        "check_time_s": 0.0,
        "ortools_version": ortools.__version__,
        "workers": options.workers,
        "seed": options.seed,
        "time_limit_s": options.time_limit_s,
        "feasibility_cp_sat_status": feasibility_status,
        "cp_sat_status": feasibility_status,
    }

    if status == cp_model.INFEASIBLE:
        diagnosis = None
        if options.diagnose:
            from nsched_engine.diagnose import diagnose

            diagnosis = diagnose(problem, options, known_infeasible=True)
        _finish_stats(stats, run_started)
        return SolveResult(
            "infeasible",
            None,
            False,
            "hard rules cannot all be satisfied",
            diagnosis=diagnosis,
            stats=stats,
        )
    if status == cp_model.UNKNOWN:
        _finish_stats(stats, run_started)
        return SolveResult(
            "unknown",
            None,
            False,
            f"time limit of {options.time_limit_s}s reached without a solution or proof",
            stats=stats,
        )
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        _finish_stats(stats, run_started)
        return SolveResult(
            "error", None, False, f"solver returned {solver.status_name(status)}", stats=stats
        )

    values = _snapshot(builder, solver, soft_rules)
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
        stats["solver_wall_time_s"] += solver.wall_time
        stats["cp_sat_status"] = solver.status_name(tier_status)
        if tier_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            values = _snapshot(builder, solver, soft_rules)
            achieved = round(solver.objective_value)
            bound = round(solver.best_objective_bound)
            proven = tier_status == cp_model.OPTIMAL
        else:  # no improvement found in time: keep the previous solution
            achieved = sum(
                r.weight * values.measures[r.id] for r in builder.rules if r.priority == tier
            )
            bound = 0
            proven = False
        stages.append(StageResult(tier, achieved, bound, proven, time.monotonic() - started))
        model.add(objective <= achieved)
    model.clear_objective()

    roster = {(s, builder.index.dates[i]): code for (s, i, code), on in values.cells.items() if on}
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
    )


@dataclass(frozen=True)
class _Values:
    cells: dict[tuple[str, int, str], int]
    measures: dict[str, int]


def _snapshot(builder: ModelBuilder, solver: cp_model.CpSolver, soft: list[str]) -> _Values:
    cells = {key: int(solver.boolean_value(var)) for key, var in builder.x.items()}
    measures = {}
    for rule_id in soft:
        expr = builder.measure(rule_id)
        measures[rule_id] = expr if isinstance(expr, int) else int(solver.value(expr))
    return _Values(cells, measures)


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
