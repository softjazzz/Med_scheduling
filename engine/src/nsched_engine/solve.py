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

import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

import ortools
from ortools.sat.python import cp_model

from nsched_engine.check import Violation, evaluate, evaluate_schedule
from nsched_engine.compile import ModelBuilder
from nsched_engine.compile.model_builder import TIERS, model_counts
from nsched_engine.problem.models import OncallAssignment
from nsched_engine.problem.validate import ValidatedProblem

Status = Literal["optimal", "feasible", "time_limit", "infeasible", "unknown", "error"]
Roster = dict[tuple[str, date], str]
BudgetStrategy = Literal["current", "high_first"]
FeasibilityBudget = Literal["tier_share", "remaining"]
HintMode = Literal["none", "current_assignment", "current_solution", "certified_witness"]
HintSource = Literal["none", "current_assignment", "current_solution", "certified_witness"]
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
    hint_source: HintSource
    hint_variable_count: int
    hint_sha256: str | None
    solution_sha256: str | None
    budget_s: float
    cp_sat_status: str
    outcome: SolverOutcome
    objective: float | None
    response_objective: float | None
    objective_delta: float | None
    solution_objective: float | None
    solution_info: str | None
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
    budget_strategy: BudgetStrategy = "current"
    feasibility_budget: FeasibilityBudget = "tier_share"
    hint_mode: HintMode = "current_assignment"
    initial_hint: Roster | None = field(default=None, repr=False, compare=False)
    optimized_rule_ids: frozenset[str] | None = None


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
    oncall_assignments: tuple[OncallAssignment, ...] = ()
    ward_assignments: dict[tuple[str, date], str] = field(default_factory=dict)
    ward_summaries: dict[str, dict[str, Any]] = field(default_factory=dict)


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


@dataclass(frozen=True)
class _BudgetPlan:
    calls: tuple[str, ...]
    weights: tuple[int, ...]

    def budget(self, position: int, remaining_s: float) -> float:
        return remaining_s * self.weights[position] / sum(self.weights[position:])


def _budget_plan(strategy: BudgetStrategy, tiers: tuple[str, ...]) -> _BudgetPlan:
    calls = ("feasibility", *tiers)
    if strategy == "high_first" and "high" in tiers:
        weights = (2, *(6 if tier == "high" else 1 for tier in tiers))
    elif strategy in ("current", "high_first"):
        weights = (len(tiers) or 1, *([1] * len(tiers)))
    else:
        raise ValueError(f"unsupported budget strategy: {strategy}")
    return _BudgetPlan(calls, weights)


def _finish_stats(stats: dict[str, Any], started: float) -> None:
    elapsed = time.monotonic() - started
    stats["engine_wall_time_s"] = elapsed
    stats["wall_time_s"] = elapsed  # backwards-compatible name for end-to-end time


def _validated_initial_hint(problem: ValidatedProblem, options: SolveOptions) -> Roster | None:
    if options.hint_mode not in (
        "none",
        "current_assignment",
        "current_solution",
        "certified_witness",
    ):
        raise ValueError(f"unsupported hint mode: {options.hint_mode}")
    if options.hint_mode != "certified_witness":
        if options.initial_hint is not None:
            raise ValueError("initial hint is only valid in certified_witness mode")
        return None
    if options.initial_hint is None:
        raise ValueError("certified witness mode requires an initial hint")

    roster = options.initial_hint
    expected = {
        (member.id, problem.horizon.start + timedelta(days=offset))
        for member in problem.staff
        for offset in range((problem.horizon.end - problem.horizon.start).days + 1)
    }
    if set(roster) != expected:
        raise ValueError("certified witness roster is not complete for the problem horizon")
    shift_codes = {shift.code for shift in problem.shift_types}
    if any(code not in shift_codes for code in roster.values()):
        raise ValueError("certified witness roster contains an unknown shift code")
    evaluation = evaluate(problem, roster)
    if evaluation.violations:
        raise ValueError(
            "certified witness roster violates hard rules "
            f"({len(evaluation.violations)} violations)"
        )
    return roster


def _optimized_soft_rule_ids(
    problem: ValidatedProblem, options: SolveOptions
) -> tuple[frozenset[str], Literal["all", "selected"]]:
    soft_ids = frozenset(rule.id for rule in problem.rules if rule.priority != "hard")
    requested = options.optimized_rule_ids
    if requested is None:
        return soft_ids, "all"
    if not requested:
        raise ValueError("optimized rule ids must not be empty")
    invalid = requested - soft_ids
    if invalid:
        raise ValueError("optimized rule ids must name soft rules: " + ", ".join(sorted(invalid)))
    return requested, "selected"


def _rule_ids_sha256(rule_ids: frozenset[str]) -> str:
    payload = "\n".join(sorted(rule_ids)).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def solve(problem: ValidatedProblem, options: SolveOptions | None = None) -> SolveResult:
    options = options or SolveOptions()
    hint_validation_started = (
        time.perf_counter() if options.hint_mode == "certified_witness" else None
    )
    initial_hint = _validated_initial_hint(problem, options)
    initial_hint_validation_time_s = (
        time.perf_counter() - hint_validation_started
        if hint_validation_started is not None
        else 0.0
    )
    optimized_rule_ids, objective_scope = _optimized_soft_rule_ids(problem, options)
    run_started = time.monotonic()
    clock = _Clock(options.time_limit_s)
    build_started = time.monotonic()
    builder = ModelBuilder(problem, collect_model_stats=options.capture_trace).build()
    build_time_s = time.monotonic() - build_started
    model = builder.model
    active_oncall = set(builder.active_oncall_codes)
    if builder.oncall_x and len(active_oncall) < len(builder.oncall_codes):
        for (_staff_id, _day_idx, code), var in builder.oncall_x.items():
            if code not in active_oncall:
                model.add(var == 0)
    compiled_counts = model_counts(model)
    tiers = [
        (tier, objective)
        for tier in TIERS
        if (objective := builder.tier_objective(tier, optimized_rule_ids)) is not None
    ]
    budget_plan = _budget_plan(options.budget_strategy, tuple(tier for tier, _ in tiers))
    soft_rules = [r.id for r in builder.rules if r.priority != "hard"]
    model_samples: list[ModelSample] = []
    solver_calls: list[SolverCallSample] = []
    snapshots: list[SolutionSnapshot] = []
    if options.capture_trace:
        model_samples.append(_model_sample(builder, "compiled_before_tier_bounds", None))

    solver = cp_model.CpSolver()
    if options.feasibility_budget not in ("tier_share", "remaining"):
        raise ValueError(f"unsupported feasibility budget: {options.feasibility_budget}")
    feasibility_remaining_before_s = clock.remaining()
    feasibility_budget = (
        feasibility_remaining_before_s
        if options.feasibility_budget == "remaining"
        else budget_plan.budget(0, feasibility_remaining_before_s)
    )
    feasibility_hint_source: HintSource = "none"
    if initial_hint is not None:
        _apply_roster_hint(builder, initial_hint)
        feasibility_hint_source = "certified_witness"
    feasibility_hint = (
        _hint_observation(builder, full=options.hint_mode == "current_solution")
        if options.capture_trace
        else (0, None)
    )
    configure(solver, feasibility_budget, options.workers, options.seed)
    first_solution = _FirstSolutionRecorder(builder, soft_rules) if options.capture_trace else None
    status = (
        solver.solve(model, first_solution) if first_solution is not None else solver.solve(model)
    )
    feasibility_status = solver.status_name(status)
    full_solution = (
        _full_solution_values(builder, solver)
        if options.hint_mode == "current_solution"
        and status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        else None
    )
    if options.capture_trace:
        solver_calls.append(
            _solver_call_sample(
                model,
                solver,
                status,
                phase="feasibility",
                tier=None,
                hint_source=feasibility_hint_source,
                hint_observation=feasibility_hint,
                full_solution=full_solution,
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
        "oncall_variables": len(builder.oncall_x),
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
        "budget_strategy": options.budget_strategy,
        "feasibility_budget_mode": options.feasibility_budget,
        "feasibility_remaining_before_s": feasibility_remaining_before_s,
        "hint_mode": options.hint_mode,
        "initial_hint_validation_time_s": initial_hint_validation_time_s,
        "objective_scope": objective_scope,
        "optimized_rule_count": len(optimized_rule_ids),
        "optimized_rule_ids_sha256": _rule_ids_sha256(optimized_rule_ids),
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
            "no compliant roster found and infeasibility not proven: "
            f"feasibility search had {feasibility_budget:.1f}s; "
            f"engine used {stats['engine_wall_time_s']:.1f}s of the "
            f"{options.time_limit_s:g}s time limit",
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

    values = _snapshot(builder, solver, soft_rules, full_solution=full_solution)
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
        # Windows monotonic() can have a 15.625ms tick on Python 3.12.
        started = time.perf_counter()
        model.clear_hints()
        tier_hint_source: HintSource = "none"
        if options.hint_mode == "current_solution":
            _apply_full_solution_hint(builder, values.full_solution)
            tier_hint_source = "current_solution"
        elif options.hint_mode != "none":
            _apply_values_hint(builder, values)
            tier_hint_source = "current_assignment"
        model.clear_objective()
        model.minimize(objective)
        tier_hint = (
            _hint_observation(builder, full=options.hint_mode == "current_solution")
            if options.capture_trace
            else (0, None)
        )
        budget = budget_plan.budget(position + 1, clock.remaining())
        configure(solver, budget, options.workers, options.seed)
        tier_status = solver.solve(model)
        stats["solver_wall_time_s"] += solver.wall_time
        stats["cp_sat_status"] = solver.status_name(tier_status)
        if tier_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            full_solution = (
                _full_solution_values(builder, solver)
                if options.hint_mode == "current_solution"
                else None
            )
            values = _snapshot(builder, solver, soft_rules, full_solution=full_solution)
            achieved = _objective_from_values(builder, values, tier, optimized_rule_ids)
            bound = round(solver.best_objective_bound)
            proven = tier_status == cp_model.OPTIMAL
            snapshot_source: Literal["solver_result", "carried_forward"] = "solver_result"
        elif tier_status == cp_model.UNKNOWN:  # no improvement found in time: keep previous
            achieved = _objective_from_values(builder, values, tier, optimized_rule_ids)
            bound = None
            proven = False
            snapshot_source = "carried_forward"
        else:
            if options.capture_trace:
                solver_calls.append(
                    _solver_call_sample(
                        model,
                        solver,
                        tier_status,
                        phase="tier",
                        tier=tier,
                        hint_source=tier_hint_source,
                        hint_observation=tier_hint,
                        budget_s=budget,
                    )
                )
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
        if options.capture_trace:
            solver_calls.append(
                _solver_call_sample(
                    model,
                    solver,
                    tier_status,
                    phase="tier",
                    tier=tier,
                    hint_source=tier_hint_source,
                    hint_observation=tier_hint,
                    full_solution=(
                        values.full_solution
                        if tier_status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
                        else None
                    ),
                    budget_s=budget,
                    exact_objective=(
                        achieved if tier_status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None
                    ),
                )
            )
        stages.append(StageResult(tier, achieved, bound, proven, time.perf_counter() - started))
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
        if options.hint_mode == "current_solution" and isinstance(objective, int):
            # add(True) can allocate a new constant variable. Keep full response
            # indices stable without synthesising values absent from that response.
            if objective <= achieved:
                model.add_bool_and([])
            else:
                model.add_bool_or([])
        else:
            model.add(objective <= achieved)
        if options.capture_trace:
            model_samples.append(_model_sample(builder, "after_tier_bound", tier))
    model.clear_objective()

    roster = _roster(builder, values)
    oncall_assignments = _oncall_assignments(builder, values)
    ward_assignments = _ward_assignments(builder, values) if builder.is_multi_ward else {}
    ward_summaries = (
        _ward_summaries(builder, roster, ward_assignments) if builder.is_multi_ward else {}
    )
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
    evaluation = (
        evaluate_schedule(
            problem,
            roster,
            oncall_assignments=oncall_assignments,
            ward_assignments=ward_assignments if builder.is_multi_ward else None,
        )
        if builder.is_multi_ward
        or oncall_assignments
        or builder.oncall_codes
        or builder.index.oncall_only_codes
        else evaluate(problem, roster)
    )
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
        oncall_assignments=oncall_assignments,
        ward_assignments=ward_assignments,
        ward_summaries=ward_summaries,
    )


@dataclass(frozen=True)
class _Values:
    cells: dict[tuple[str, int, str], int]
    measures: dict[str, int]
    full_solution: tuple[int, ...] | None = None
    oncall_cells: dict[tuple[str, int, str], int] = field(default_factory=dict)
    ward_cells: dict[tuple[str, int, str, str], int] = field(default_factory=dict)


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
    full_solution: tuple[int, ...] | None = None,
) -> _Values:
    cells = {key: int(boolean_value(var)) for key, var in builder.x.items()}
    oncall_cells = {key: int(boolean_value(var)) for key, var in builder.oncall_x.items()}
    ward_cells = {key: int(boolean_value(var)) for key, var in builder.xw.items()}
    measures = {}
    for rule_id in soft:
        expr = builder.measure(rule_id)
        measures[rule_id] = expr if isinstance(expr, int) else int(value(expr))
    return _Values(cells, measures, full_solution, oncall_cells, ward_cells)


def _snapshot(
    builder: ModelBuilder,
    solver: cp_model.CpSolver,
    soft: list[str],
    *,
    full_solution: tuple[int, ...] | None = None,
) -> _Values:
    return _capture_values(builder, solver.boolean_value, solver.value, soft, full_solution)


def _full_solution_values(builder: ModelBuilder, solver: cp_model.CpSolver) -> tuple[int, ...]:
    values = tuple(int(value) for value in solver.response_proto.solution)
    if len(values) != len(builder.model.proto.variables):
        raise ValueError("full solution does not match the original model variable count")
    return values


def _objective_from_values(
    builder: ModelBuilder,
    values: _Values,
    tier: str,
    optimized_rule_ids: frozenset[str],
) -> int:
    return sum(
        rule.weight * values.measures[rule.id]
        for rule in builder.rules
        if rule.priority == tier and rule.id in optimized_rule_ids
    )


def _apply_roster_hint(builder: ModelBuilder, roster: Mapping[tuple[str, date], str]) -> None:
    for (staff_id, day, code), variable in builder.x.items():
        assigned = roster[(staff_id, builder.index.dates[day])]
        builder.model.add_hint(variable, int(assigned == code))


def _apply_values_hint(builder: ModelBuilder, values: _Values) -> None:
    hinted: set[int] = set()
    for key, variable in builder.x.items():
        builder.model.add_hint(variable, values.cells[key])
        hinted.add(variable.index)
    for key, variable in builder.oncall_x.items():
        if key in values.oncall_cells and variable.index not in hinted:
            builder.model.add_hint(variable, values.oncall_cells[key])
            hinted.add(variable.index)
    for key, variable in builder.xw.items():
        if (
            len(builder.allowed_wards[key[0]]) >= 2
            and key in values.ward_cells
            and variable.index not in hinted
        ):
            builder.model.add_hint(variable, values.ward_cells[key])
            hinted.add(variable.index)


def _apply_full_solution_hint(builder: ModelBuilder, values: tuple[int, ...] | None) -> None:
    if values is None or len(values) != len(builder.model.proto.variables):
        raise ValueError("full solution hint does not match the original model variable count")
    for index, value in enumerate(values):
        builder.model.add_hint(builder.model.get_int_var_from_proto_index(index), value)


def _indexed_values_sha256(values: list[tuple[int, int]]) -> str:
    encoded = json.dumps(values, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _hint_observation(builder: ModelBuilder, *, full: bool) -> tuple[int, str | None]:
    hint = builder.model.proto.solution_hint
    count = len(hint.vars)
    if len(hint.values) != count or len(set(hint.vars)) != count:
        raise ValueError("solution hint contains duplicate or unmatched variable indices")
    if any(index < 0 or index >= len(builder.model.proto.variables) for index in hint.vars):
        raise ValueError("solution hint index is outside the original model")
    digest = (
        _indexed_values_sha256(sorted(zip(hint.vars, hint.values, strict=True)))
        if full and count
        else None
    )
    return count, digest


def _roster(builder: ModelBuilder, values: _Values) -> Roster:
    return {
        (staff_id, builder.index.dates[day]): code
        for (staff_id, day, code), on in values.cells.items()
        if on
    }


def _oncall_assignments(builder: ModelBuilder, values: _Values) -> tuple[OncallAssignment, ...]:
    items = [
        OncallAssignment(
            staff_id=staff_id,
            date=builder.index.dates[day],
            shift_code=code,
            slot=builder.index.shifts[code].slot,  # type: ignore[arg-type]
        )
        for (staff_id, day, code), on in values.oncall_cells.items()
        if on
    ]
    return tuple(sorted(items, key=lambda a: (a.staff_id, a.date, a.slot, a.shift_code)))


def _ward_assignments(builder: ModelBuilder, values: _Values) -> dict[tuple[str, date], str]:
    return {
        (staff_id, builder.index.dates[day]): ward_id
        for (staff_id, day, ward_id, _code), on in values.ward_cells.items()
        if on
    }


def _ward_summaries(
    builder: ModelBuilder,
    roster: Roster,
    ward_assignments: Mapping[tuple[str, date], str],
) -> dict[str, dict[str, Any]]:
    work_codes = builder.index.work_codes
    summaries: dict[str, dict[str, Any]] = {}
    for ward_id in builder.ward_ids:
        daily_coverage: dict[str, int] = {}
        float_in: list[dict[str, str]] = []
        float_out: list[dict[str, str]] = []
        for day in builder.index.dates:
            day_iso = day.isoformat()
            cov = 0
            for staff_id in builder.staff_ids:
                code = roster.get((staff_id, day))
                if code not in work_codes:
                    continue
                service_ward = ward_assignments.get((staff_id, day))
                member = builder.index.staff[staff_id]
                if service_ward == ward_id:
                    if member.counts_for_coverage:
                        cov += 1
                    if member.home_ward_id != ward_id:
                        float_in.append(
                            {
                                "staff_id": staff_id,
                                "date": day_iso,
                                "shift_code": code,
                                "home_ward_id": member.home_ward_id or "",
                            }
                        )
                elif member.home_ward_id == ward_id and service_ward is not None:
                    float_out.append(
                        {
                            "staff_id": staff_id,
                            "date": day_iso,
                            "shift_code": code,
                            "service_ward_id": service_ward,
                        }
                    )
            daily_coverage[day_iso] = cov
        summaries[ward_id] = {
            "ward_id": ward_id,
            "display_name": builder.index.wards[ward_id].display_name,
            "daily_coverage": daily_coverage,
            "total_coverage_shifts": sum(daily_coverage.values()),
            "float_in_count": len(float_in),
            "float_out_count": len(float_out),
            "float_in": float_in,
            "float_out": float_out,
        }
    return summaries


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
    model: cp_model.CpModel,
    solver: cp_model.CpSolver,
    status: cp_model.CpSolverStatus,
    *,
    phase: Literal["feasibility", "tier"],
    tier: str | None,
    hint_source: HintSource,
    hint_observation: tuple[int, str | None],
    budget_s: float,
    first_solution_wall_time_s: float | None = None,
    exact_objective: int | None = None,
    full_solution: tuple[int, ...] | None = None,
) -> SolverCallSample:
    response = solver.response_proto
    has_solution = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    objective = (
        float(exact_objective)
        if has_solution and phase == "tier" and exact_objective is not None
        else None
    )
    response_objective = (
        float(response.objective_value) if has_solution and phase == "tier" else None
    )
    solution_objective = (
        _objective_from_response_solution(model, response.solution)
        if has_solution and phase == "tier"
        else None
    )
    return SolverCallSample(
        phase=phase,
        tier=tier,
        hint_source=hint_source,
        hint_variable_count=hint_observation[0],
        hint_sha256=hint_observation[1],
        solution_sha256=(
            _indexed_values_sha256(list(enumerate(full_solution)))
            if has_solution and full_solution is not None
            else None
        ),
        budget_s=budget_s,
        cp_sat_status=solver.status_name(status),
        outcome=_solver_outcome(status),
        objective=objective,
        response_objective=response_objective,
        objective_delta=(
            response_objective - objective
            if response_objective is not None and objective is not None
            else None
        ),
        solution_objective=solution_objective,
        solution_info=(response.solution_info if has_solution and phase == "tier" else None),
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


def _objective_from_response_solution(model: cp_model.CpModel, solution: Sequence[int]) -> float:
    """Evaluate the active proto objective against the returned raw solution vector."""
    objective = model.proto.objective
    total = float(objective.offset)
    for ref, coefficient in zip(objective.vars, objective.coeffs, strict=True):
        value = solution[ref] if ref >= 0 else -solution[-ref - 1]
        total += coefficient * value
    scaling_factor = objective.scaling_factor or 1.0
    return float(scaling_factor * total)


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
