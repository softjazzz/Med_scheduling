"""Independent count-level relaxation for S18 quality measurement."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import date
from time import perf_counter
from typing import Any, Literal

from ortools.sat.python import cp_model

from nsched_engine.index import ProblemIndex
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.problem.models import DateSelector
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    AvailabilityParams,
    CoverageParams,
    EligibilityParams,
    FairnessParams,
    WorkloadParams,
)

CountKey = tuple[str, str, int]
Roster = Mapping[tuple[str, date], str]


@dataclass(frozen=True)
class DayClass:
    id: int
    days: tuple[date, ...]


@dataclass(frozen=True)
class CountSolution:
    counts: dict[CountKey, int]


@dataclass(frozen=True)
class CountScore:
    measures: dict[str, int]
    actual_spreads: dict[str, int]
    hours_objective: int
    high_objective: int


@dataclass(frozen=True)
class CountSolveOptions:
    per_call_time_limit_s: float = 60.0
    workers: int = 8
    search_seed: int = 0


@dataclass(frozen=True)
class CountSolveResult:
    objective: Literal["hours", "high"]
    status: str
    best_value: int | None
    bound: int | float | None
    raw_solver_bound: float | None
    proven: bool
    solution: CountSolution | None
    wall_time_s: float
    parameters: dict[str, int | float]


@dataclass(frozen=True)
class CountRelaxation:
    problem: ValidatedProblem
    staff_ids: tuple[str, ...]
    dates: tuple[date, ...]
    allowed_shifts: dict[tuple[str, date], frozenset[str]]
    day_classes: tuple[DayClass, ...]

    def project_roster(self, roster: Roster) -> CountSolution:
        counts: Counter[CountKey] = Counter()
        for day_class in self.day_classes:
            for staff_id in self.staff_ids:
                for day in day_class.days:
                    code = roster.get((staff_id, day))
                    if code is None:
                        raise ValueError(f"roster is missing {staff_id} on {day.isoformat()}")
                    if code not in self.allowed_shifts[(staff_id, day)]:
                        raise ValueError(
                            f"roster uses disallowed shift {code} for {staff_id} "
                            f"on {day.isoformat()}"
                        )
                    counts[(staff_id, code, day_class.id)] += 1
        return CountSolution(
            {
                (staff_id, shift.code, day_class.id): counts[(staff_id, shift.code, day_class.id)]
                for staff_id in self.staff_ids
                for shift in self.problem.shift_types
                for day_class in self.day_classes
            }
        )

    def validate_counts(self, solution: CountSolution) -> None:
        expected = {
            (staff_id, shift.code, day_class.id)
            for staff_id in self.staff_ids
            for shift in self.problem.shift_types
            for day_class in self.day_classes
        }
        if set(solution.counts) != expected:
            raise ValueError("count solution key set does not match the relaxation")
        if any(
            not isinstance(value, int) or isinstance(value, bool) or value < 0
            for value in solution.counts.values()
        ):
            raise ValueError("count solution values must be non-negative integers")
        for staff_id in self.staff_ids:
            for day_class in self.day_classes:
                if any(not self.allowed_shifts[(staff_id, day)] for day in day_class.days):
                    raise ValueError("an empty per-day domain makes the relaxation infeasible")
                total = sum(
                    solution.counts[(staff_id, shift.code, day_class.id)]
                    for shift in self.problem.shift_types
                )
                if total != len(day_class.days):
                    raise ValueError("daily-state count equality is violated")
                for shift in self.problem.shift_types:
                    value = solution.counts[(staff_id, shift.code, day_class.id)]
                    upper = sum(
                        shift.code in self.allowed_shifts[(staff_id, day)] for day in day_class.days
                    )
                    lower = sum(
                        self.allowed_shifts[(staff_id, day)] == frozenset({shift.code})
                        for day in day_class.days
                    )
                    if not lower <= value <= upper:
                        raise ValueError("single-shift count bound is violated")
        for rule in self.problem.rules:
            params = self.problem.params[rule.id]
            if rule.priority != "hard" or not isinstance(params, CoverageParams):
                continue
            staff = resolve_staff(params.staff, self.problem)
            shifts = resolve_shifts(params.shifts, self.problem)
            selected_days = frozenset(resolve_dates(params.dates, self.problem))
            for day_class in self.day_classes:
                if not day_class.days or day_class.days[0] not in selected_days:
                    continue
                value = sum(
                    solution.counts[(staff_id, code, day_class.id)]
                    for staff_id in staff
                    for code in shifts
                )
                days = len(day_class.days)
                if params.min is not None and value < days * params.min:
                    raise ValueError(f"coverage lower bound for {rule.id} is violated")
                if params.max is not None and value > days * params.max:
                    raise ValueError(f"coverage upper bound for {rule.id} is violated")

    def score_counts(self, solution: CountSolution) -> CountScore:
        self.validate_counts(solution)
        index = ProblemIndex.build(self.problem)
        measures: dict[str, int] = {}
        spreads: dict[str, int] = {}
        for rule in self.problem.rules:
            params = self.problem.params[rule.id]
            if isinstance(params, WorkloadParams):
                measure = 0
                for staff_id in resolve_staff(params.staff, self.problem):
                    minutes = sum(
                        index.shifts[code].paid_minutes
                        * solution.counts[(staff_id, code, day_class.id)]
                        for code in index.shifts
                        for day_class in self.day_classes
                    )
                    target = index.prorated_target(staff_id, params.target_minutes)
                    measure += max(0, abs(minutes - target) - params.tolerance_minutes)
                measures[rule.id] = measure
            elif isinstance(params, FairnessParams):
                if params.dates.monthly_nth_weekdays:
                    monthly = DateSelector(monthly_nth_weekdays=params.dates.monthly_nth_weekdays)
                    if not resolve_dates(monthly, self.problem):
                        measures[rule.id] = 0
                        spreads[rule.id] = 0
                        continue
                group = [
                    staff_id
                    for staff_id in sorted(resolve_staff(params.staff, self.problem))
                    if index.can_work_all_horizon(staff_id)
                ]
                if len(group) < 2:
                    measures[rule.id] = 0
                    spreads[rule.id] = 0
                    continue
                selected_shifts = resolve_shifts(params.shifts, self.problem)
                selected_days = frozenset(resolve_dates(params.dates, self.problem))
                ledger = self.problem.model.history.ledgers.get(params.ledger_key or "", {})
                values = [
                    ledger.get(staff_id, 0)
                    + sum(
                        solution.counts[(staff_id, code, day_class.id)]
                        for code in selected_shifts
                        for day_class in self.day_classes
                        if day_class.days[0] in selected_days
                    )
                    for staff_id in group
                ]
                spread = max(values) - min(values)
                spreads[rule.id] = spread
                measures[rule.id] = max(0, spread - params.max_spread)
        return CountScore(
            measures=measures,
            actual_spreads=spreads,
            hours_objective=sum(
                measures[rule.id]
                for rule in self.problem.rules
                if rule.priority == "high"
                and isinstance(self.problem.params[rule.id], WorkloadParams)
            ),
            high_objective=sum(
                rule.weight * measures.get(rule.id, 0)
                for rule in self.problem.rules
                if rule.priority == "high"
            ),
        )


def _day_classes(problem: ValidatedProblem, dates: tuple[date, ...]) -> tuple[DayClass, ...]:
    selectors: list[tuple[str, str, frozenset[date]]] = []
    for rule in problem.rules:
        params = problem.params[rule.id]
        for field, selector in params.selectors():
            if not isinstance(selector, DateSelector):
                continue
            if rule.template not in {"T02", "T10"} and selector.weekdays is None:
                continue
            selectors.append((rule.id, field, frozenset(resolve_dates(selector, problem))))
    buckets: dict[tuple[bool, ...], list[date]] = {}
    for day in dates:
        signature = tuple(day in selected for _, _, selected in selectors)
        buckets.setdefault(signature, []).append(day)
    return tuple(
        DayClass(index, tuple(members))
        for index, (_, members) in enumerate(sorted(buckets.items(), key=lambda item: item[1][0]))
    )


def build_count_relaxation(problem: ValidatedProblem) -> CountRelaxation:
    """Build the per-cell domain without importing the production compiler."""
    index = ProblemIndex.build(problem)
    fixed = {(cell.staff_id, cell.date): cell.shift_code for cell in problem.fixed}
    domains: dict[tuple[str, date], frozenset[str]] = {}
    for member in problem.staff:
        for day in index.dates:
            allowed = {
                shift.code
                for shift in problem.shift_types
                if not (index.must_rest(member.id, day) and shift.state == "work")
                and fixed.get((member.id, day), shift.code) == shift.code
            }
            for rule in problem.rules:
                if rule.priority != "hard":
                    continue
                params = problem.params[rule.id]
                if isinstance(params, EligibilityParams) and member.id in resolve_staff(
                    params.staff, problem
                ):
                    selected = resolve_shifts(params.shifts, problem)
                    if params.mode == "deny":
                        allowed.difference_update(selected)
                    else:
                        allowed = {
                            code
                            for code in allowed
                            if index.shifts[code].state != "work" or code in selected
                        }
                elif (
                    isinstance(params, AvailabilityParams)
                    and member.id in resolve_staff(params.staff, problem)
                    and any(period.start <= day <= period.end for period in params.ranges)
                ):
                    allowed.difference_update(index.work_codes)
            domains[(member.id, day)] = frozenset(allowed)
    return CountRelaxation(
        problem=problem,
        staff_ids=tuple(member.id for member in problem.staff),
        dates=index.dates,
        allowed_shifts=domains,
        day_classes=_day_classes(problem, index.dates),
    )


def solve_count_relaxation(
    relaxation: CountRelaxation,
    *,
    objective: Literal["hours", "high"],
    options: CountSolveOptions,
    spread_limits: tuple[int, int] | None = None,
    work_day_caps: Mapping[str, int] | None = None,
) -> CountSolveResult:
    """Solve one count relaxation; every bound is for the declared objective.

    ``work_day_caps`` (S18 spike only) caps each listed member's work-state count. It is
    a heuristic restriction, not implied by hard rules, so a capped optimum is not a
    lower bound of the full problem. ``None`` leaves the model unchanged.
    """
    call_started = perf_counter()
    model = cp_model.CpModel()
    problem = relaxation.problem
    index = ProblemIndex.build(problem)
    variables: dict[CountKey, cp_model.IntVar] = {}
    for staff_id in relaxation.staff_ids:
        for shift in problem.shift_types:
            for day_class in relaxation.day_classes:
                upper = sum(
                    shift.code in relaxation.allowed_shifts[(staff_id, day)]
                    for day in day_class.days
                )
                variables[(staff_id, shift.code, day_class.id)] = model.new_int_var(
                    0, upper, f"n[{staff_id},{shift.code},{day_class.id}]"
                )
    for staff_id in relaxation.staff_ids:
        for day_class in relaxation.day_classes:
            if any(not relaxation.allowed_shifts[(staff_id, day)] for day in day_class.days):
                model.add_bool_or([])
            model.add(
                sum(
                    variables[(staff_id, shift.code, day_class.id)] for shift in problem.shift_types
                )
                == len(day_class.days)
            )
            for shift in problem.shift_types:
                lower = sum(
                    relaxation.allowed_shifts[(staff_id, day)] == frozenset({shift.code})
                    for day in day_class.days
                )
                if lower:
                    model.add(variables[(staff_id, shift.code, day_class.id)] >= lower)
    for rule in problem.rules:
        params = problem.params[rule.id]
        if rule.priority != "hard" or not isinstance(params, CoverageParams):
            continue
        staff = resolve_staff(params.staff, problem)
        shifts = resolve_shifts(params.shifts, problem)
        selected_days = frozenset(resolve_dates(params.dates, problem))
        for day_class in relaxation.day_classes:
            if day_class.days[0] not in selected_days:
                continue
            total = sum(
                variables[(staff_id, code, day_class.id)] for staff_id in staff for code in shifts
            )
            if params.min is not None:
                model.add(total >= len(day_class.days) * params.min)
            if params.max is not None:
                model.add(total <= len(day_class.days) * params.max)
    if work_day_caps is not None:
        unknown = set(work_day_caps) - set(relaxation.staff_ids)
        if unknown:
            raise ValueError(f"work-day caps name unknown staff: {sorted(unknown)}")
        work_codes = [shift.code for shift in problem.shift_types if shift.state == "work"]
        for staff_id, cap in sorted(work_day_caps.items()):
            model.add(
                sum(
                    variables[(staff_id, code, day_class.id)]
                    for code in work_codes
                    for day_class in relaxation.day_classes
                )
                <= cap
            )

    measure_vars: dict[str, cp_model.LinearExprT] = {}
    spread_vars: dict[str, cp_model.IntVar | int] = {}
    for rule in problem.rules:
        params = problem.params[rule.id]
        if isinstance(params, WorkloadParams):
            excesses: list[cp_model.IntVar] = []
            for staff_id in sorted(resolve_staff(params.staff, problem)):
                total = sum(
                    index.shifts[code].paid_minutes * variables[(staff_id, code, day_class.id)]
                    for code in index.shifts
                    for day_class in relaxation.day_classes
                )
                target = index.prorated_target(staff_id, params.target_minutes)
                upper = max(target, len(relaxation.dates) * 24 * 60)
                deviation = model.new_int_var(0, upper, "")
                model.add_abs_equality(deviation, total - target)
                excess = model.new_int_var(0, upper, "")
                model.add_max_equality(excess, [deviation - params.tolerance_minutes, 0])
                excesses.append(excess)
            measure_vars[rule.id] = sum(excesses)
        elif isinstance(params, FairnessParams):
            if params.dates.monthly_nth_weekdays:
                monthly = DateSelector(monthly_nth_weekdays=params.dates.monthly_nth_weekdays)
                if not resolve_dates(monthly, problem):
                    measure_vars[rule.id] = 0
                    spread_vars[rule.id] = 0
                    continue
            group = [
                staff_id
                for staff_id in sorted(resolve_staff(params.staff, problem))
                if index.can_work_all_horizon(staff_id)
            ]
            if len(group) < 2:
                measure_vars[rule.id] = 0
                spread_vars[rule.id] = 0
                continue
            shifts = resolve_shifts(params.shifts, problem)
            selected_days = frozenset(resolve_dates(params.dates, problem))
            ledger = problem.model.history.ledgers.get(params.ledger_key or "", {})
            counts = []
            for staff_id in group:
                count = sum(
                    variables[(staff_id, code, day_class.id)]
                    for code in shifts
                    for day_class in relaxation.day_classes
                    if day_class.days[0] in selected_days
                ) + ledger.get(staff_id, 0)
                counts.append(count)
            low = min(ledger.get(staff_id, 0) for staff_id in group)
            high = max(ledger.get(staff_id, 0) for staff_id in group) + len(selected_days)
            top = model.new_int_var(low, high, "")
            bottom = model.new_int_var(low, high, "")
            model.add_max_equality(top, counts)
            model.add_min_equality(bottom, counts)
            spread = model.new_int_var(0, high - low, "")
            model.add(spread == top - bottom)
            excess = model.new_int_var(0, high - low, "")
            model.add_max_equality(excess, [spread - params.max_spread, 0])
            measure_vars[rule.id] = excess
            spread_vars[rule.id] = spread

    if spread_limits is not None:
        tradeoff = _tradeoff_rule_ids(relaxation)
        if tradeoff is None:
            raise ValueError("spread tradeoff requires one all-date and one weekend high T10 rule")
        for rule_id, limit in zip(tradeoff, spread_limits, strict=True):
            model.add(spread_vars[rule_id] <= limit)
    hours_expr = sum(
        measure_vars[rule.id]
        for rule in problem.rules
        if rule.priority == "high" and isinstance(problem.params[rule.id], WorkloadParams)
    )
    high_expr = sum(
        rule.weight * measure_vars.get(rule.id, 0)
        for rule in problem.rules
        if rule.priority == "high"
    )
    model.minimize(hours_expr if objective == "hours" else high_expr)
    solver = cp_model.CpSolver()
    solver_time_limit_s = max(0.0, options.per_call_time_limit_s - (perf_counter() - call_started))
    solver.parameters.max_time_in_seconds = solver_time_limit_s
    solver.parameters.num_search_workers = options.workers
    solver.parameters.random_seed = options.search_seed
    raw_status = solver.solve(model)
    status = solver.status_name(raw_status).upper()
    has_solution = raw_status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    solution = None
    best_value = None
    bound = None
    raw_solver_bound = None
    if has_solution:
        solution = CountSolution({key: solver.value(var) for key, var in variables.items()})
        score = relaxation.score_counts(solution)
        best_value = score.hours_objective if objective == "hours" else score.high_objective
        raw_solver_bound = solver.best_objective_bound
        bound = raw_solver_bound
    return CountSolveResult(
        objective=objective,
        status=status,
        best_value=best_value,
        bound=bound,
        raw_solver_bound=raw_solver_bound,
        proven=raw_status == cp_model.OPTIMAL,
        solution=solution,
        wall_time_s=solver.wall_time,
        parameters={
            "time_limit_s": options.per_call_time_limit_s,
            "solver_time_limit_s": solver_time_limit_s,
            "workers": options.workers,
            "search_seed": options.search_seed,
        },
    )


def _tradeoff_rule_ids(relaxation: CountRelaxation) -> tuple[str, str] | None:
    """Infer semantic roles from selectors; never rely on pressure-case rule ids."""
    problem = relaxation.problem
    index = ProblemIndex.build(problem)
    all_days = frozenset(relaxation.dates)
    weekend_days = frozenset(day for day in relaxation.dates if day.weekday() in {5, 6})
    all_date_rules: list[str] = []
    weekend_rules: list[str] = []
    for rule in problem.rules:
        params = problem.params[rule.id]
        if rule.priority != "high" or not isinstance(params, FairnessParams):
            continue
        days = frozenset(resolve_dates(params.dates, problem))
        shifts = resolve_shifts(params.shifts, problem)
        is_night = bool(shifts) and all("night" in index.shifts[c].tags for c in shifts)
        if days == all_days and is_night:
            all_date_rules.append(rule.id)
        is_work = bool(shifts) and all(index.shifts[c].state == "work" for c in shifts)
        if days == weekend_days and is_work:
            weekend_rules.append(rule.id)
    if len(all_date_rules) != 1 or len(weekend_rules) != 1:
        return None
    return all_date_rules[0], weekend_rules[0]


COUNT_RELAXATION_SCHEMA_VERSION = "nsched-s18-count-relaxation/v1"


def build_count_relaxation_bundle(
    input_bundle: Mapping[str, Any],
    source_commit: str,
    options: CountSolveOptions,
    *,
    total_time_limit_s: float = 600.0,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run registered lower bounds and emit interruption-preserving progress snapshots."""
    started = perf_counter()
    if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
        raise ValueError("source_commit must be a 40-character lowercase hex commit")
    payload = input_bundle.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("input bundle payload must be an object")
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"input bundle payload is invalid: {parsed.issues!r}")
    problem = parsed.problem
    actual_fingerprint = fingerprint(problem)
    if input_bundle.get("fingerprint") != actual_fingerprint:
        raise ValueError("input bundle fingerprint does not match its payload")
    relaxation = build_count_relaxation(problem)
    tradeoff_ids = _tradeoff_rule_ids(relaxation)
    represented = {
        rule.id
        for rule in problem.rules
        if (rule.priority == "hard" and rule.template in {"T02", "T03", "T04"})
        or (rule.priority == "high" and rule.template in {"T09", "T10"})
    }
    relaxed_rules = [
        {
            "rule_id": rule.id,
            "template": rule.template,
            "priority": rule.priority,
            "reason": (
                "hard constraint omitted from the count relaxation"
                if rule.priority == "hard"
                else "soft rule omitted from the selected high objective"
            ),
        }
        for rule in problem.rules
        if rule.id not in represented
    ]
    bundle: dict[str, Any] = {
        "schema_version": COUNT_RELAXATION_SCHEMA_VERSION,
        "completion_status": "incomplete",
        "input": {
            "case_id": input_bundle.get("case_id"),
            "fingerprint": actual_fingerprint,
            "data_seed": input_bundle.get("data_seed"),
        },
        "source_commit": source_commit,
        "parameters": {
            "per_call_time_limit_s": options.per_call_time_limit_s,
            "workers": options.workers,
            "search_seed": options.search_seed,
            "total_time_limit_s": total_time_limit_s,
        },
        "day_classes": [
            {"id": day_class.id, "dates": [day.isoformat() for day in day_class.days]}
            for day_class in relaxation.day_classes
        ],
        "relaxed_rules": relaxed_rules,
        "optional_strengthenings": [],
        "constraint_proofs": {
            "daily_state": "A legal roster assigns exactly one allowed state on every day.",
            "single_shift_bounds": (
                "A projected count cannot exceed days allowing that shift and includes every "
                "day whose allowed domain is that singleton."
            ),
            "fixed_cells": "A fixed cell is a singleton domain, so it is counted exactly once.",
            "coverage": (
                "Summing each hard T02 daily bound over selector-homogeneous days gives the "
                "class-level lower and upper bounds."
            ),
        },
        "tradeoff_rule_ids": (
            None if tradeoff_ids is None else {"night": tradeoff_ids[0], "weekend": tradeoff_ids[1]}
        ),
        "tradeoff_applicability": (
            {
                "applicable": False,
                "reason": "requires exactly one all-date and one weekend high T10 rule",
            }
            if tradeoff_ids is None
            else {"applicable": True, "reason": None}
        ),
        "lb_hours": None,
        "lb_high": None,
        "tradeoff": [],
        "self_consistency": {},
    }

    def publish() -> None:
        if progress_callback is not None:
            progress_callback(deepcopy(bundle))

    publish()

    def remaining_options() -> CountSolveOptions | None:
        remaining = total_time_limit_s - (perf_counter() - started)
        if remaining <= 0:
            return None
        return replace(
            options,
            per_call_time_limit_s=min(options.per_call_time_limit_s, remaining),
        )

    run_specs: tuple[tuple[str, Literal["hours", "high"]], ...] = (
        ("lb_hours", "hours"),
        ("lb_high", "high"),
    )
    for field, objective in run_specs:
        call_options = remaining_options()
        if call_options is None:
            bundle[field] = _not_run_result(objective)
        else:
            bundle[field] = _encode_result(
                relaxation,
                solve_count_relaxation(
                    relaxation,
                    objective=objective,
                    options=call_options,
                ),
            )
        publish()

    if tradeoff_ids is not None:
        proven_infeasible: list[tuple[int, int]] = []
        for night_limit in range(9, -1, -1):
            for weekend_limit in range(6, -1, -1):
                source = next(
                    (
                        pair
                        for pair in proven_infeasible
                        if night_limit <= pair[0] and weekend_limit <= pair[1]
                    ),
                    None,
                )
                if source is not None:
                    cell = {
                        "night_limit": night_limit,
                        "weekend_limit": weekend_limit,
                        **_not_run_result("hours", status="implied_infeasible"),
                        "implied_by": {
                            "night_limit": source[0],
                            "weekend_limit": source[1],
                        },
                    }
                else:
                    call_options = remaining_options()
                    if call_options is None:
                        encoded = _not_run_result("hours")
                    else:
                        encoded = _encode_result(
                            relaxation,
                            solve_count_relaxation(
                                relaxation,
                                objective="hours",
                                options=call_options,
                                spread_limits=(night_limit, weekend_limit),
                            ),
                        )
                    cell = {
                        "night_limit": night_limit,
                        "weekend_limit": weekend_limit,
                        **encoded,
                    }
                    if encoded["status"] == "INFEASIBLE":
                        proven_infeasible.append((night_limit, weekend_limit))
                cell["cost"] = _cost_description(bundle["lb_hours"], cell)
                bundle["tradeoff"].append(cell)
                publish()
    bundle["self_consistency"] = _self_consistency(bundle, problem)
    bundle["completion_status"] = "complete"
    publish()
    return bundle


def _encode_solution(relaxation: CountRelaxation, solution: CountSolution) -> dict[str, Any]:
    return {
        staff_id: {
            shift.code: [
                solution.counts[(staff_id, shift.code, day_class.id)]
                for day_class in relaxation.day_classes
            ]
            for shift in relaxation.problem.shift_types
        }
        for staff_id in relaxation.staff_ids
    }


def _encode_result(relaxation: CountRelaxation, result: CountSolveResult) -> dict[str, Any]:
    score = None if result.solution is None else relaxation.score_counts(result.solution)
    return {
        "objective": result.objective,
        "status": result.status,
        "best_value": result.best_value,
        "bound": result.bound,
        "raw_solver_bound": result.raw_solver_bound,
        "proven": result.proven,
        "wall_time_s": result.wall_time_s,
        "parameters": result.parameters,
        "measures": None if score is None else score.measures,
        "actual_spreads": None if score is None else score.actual_spreads,
        "count_solution": (
            None if result.solution is None else _encode_solution(relaxation, result.solution)
        ),
    }


def _not_run_result(objective: str, *, status: str = "not_run") -> dict[str, Any]:
    return {
        "objective": objective,
        "status": status,
        "best_value": None,
        "bound": None,
        "raw_solver_bound": None,
        "proven": False,
        "wall_time_s": 0.0,
        "parameters": None,
        "measures": None,
        "actual_spreads": None,
        "count_solution": None,
    }


def _cost_description(reference: Mapping[str, Any], cell: Mapping[str, Any]) -> dict[str, Any]:
    status = cell["status"]
    if status == "INFEASIBLE":
        return {"kind": "not_computable", "reason": "cell_infeasible"}
    if status == "implied_infeasible":
        return {"kind": "not_computable", "reason": "cell_implied_infeasible"}
    if status == "UNKNOWN":
        return {"kind": "not_computable", "reason": "cell_unknown_no_solution"}
    if status == "not_run":
        return {"kind": "not_computable", "reason": "cell_not_run"}
    if reference.get("best_value") is None or reference.get("bound") is None:
        return {"kind": "not_computable", "reason": "reference_missing"}
    if cell.get("best_value") is None or cell.get("bound") is None:
        return {"kind": "not_computable", "reason": "cell_unknown_no_solution"}
    if reference.get("status") == "OPTIMAL" and status == "OPTIMAL":
        return {
            "kind": "exact",
            "value": cell["best_value"] - reference["best_value"],
        }
    return {
        "kind": "interval",
        "proven": False,
        "lower": max(0, cell["bound"] - reference["best_value"]),
        "upper": cell["best_value"] - reference["bound"],
    }


def _self_consistency(bundle: Mapping[str, Any], problem: ValidatedProblem) -> dict[str, Any]:
    optimal_cells = {
        (cell["night_limit"], cell["weekend_limit"]): cell
        for cell in bundle["tradeoff"]
        if cell["status"] == "OPTIMAL"
    }
    monotone = True
    for (night, weekend), cell in optimal_cells.items():
        for (other_night, other_weekend), other in optimal_cells.items():
            if other_night >= night and other_weekend >= weekend:
                monotone &= other["best_value"] <= cell["best_value"]
    widest = optimal_cells.get((9, 6))
    lb_hours = bundle["lb_hours"]
    lower_bound_order = (
        None
        if widest is None or lb_hours.get("status") != "OPTIMAL"
        else lb_hours["best_value"] <= widest["best_value"]
    )
    rule_ids = bundle.get("tradeoff_rule_ids")
    night_rule_id = rule_ids.get("night") if isinstance(rule_ids, Mapping) else None
    weekend_rule_id = rule_ids.get("weekend") if isinstance(rule_ids, Mapping) else None
    hours_spreads = lb_hours.get("actual_spreads")
    hours_equality_applicable = bool(
        isinstance(night_rule_id, str)
        and isinstance(weekend_rule_id, str)
        and widest is not None
        and lb_hours.get("status") == "OPTIMAL"
        and isinstance(hours_spreads, Mapping)
        and hours_spreads.get(night_rule_id, 10) <= 9
        and hours_spreads.get(weekend_rule_id, 7) <= 6
    )
    hours_equality = None
    if hours_equality_applicable:
        assert widest is not None
        hours_equality = widest["best_value"] == lb_hours["best_value"]
    composition = [rule for rule in problem.rules if rule.priority == "high"]
    applicable = (
        sum(rule.template == "T09" for rule in composition) == 1
        and sum(rule.template == "T10" for rule in composition) == 2
        and len(composition) == 3
        and bool(optimal_cells)
    )
    high_order: bool | None = None
    high_equality_applicable = False
    high_equality: bool | None = None
    if (
        applicable
        and bundle["lb_high"].get("status") == "OPTIMAL"
        and isinstance(night_rule_id, str)
        and isinstance(weekend_rule_id, str)
    ):
        weights = {rule.id: rule.weight for rule in problem.rules}
        night_params = problem.params[night_rule_id]
        weekend_params = problem.params[weekend_rule_id]
        assert isinstance(night_params, FairnessParams)
        assert isinstance(weekend_params, FairnessParams)
        workload_rule = next(rule for rule in composition if rule.template == "T09")
        candidates = [
            workload_rule.weight * cell["best_value"]
            + weights[night_rule_id] * max(0, cell["night_limit"] - night_params.max_spread)
            + weights[weekend_rule_id] * max(0, cell["weekend_limit"] - weekend_params.max_spread)
            for cell in optimal_cells.values()
        ]
        high_order = bundle["lb_high"]["best_value"] <= min(candidates)
        high_spreads = bundle["lb_high"].get("actual_spreads")
        corresponding = (
            None
            if not isinstance(high_spreads, Mapping)
            else optimal_cells.get(
                (high_spreads.get(night_rule_id), high_spreads.get(weekend_rule_id))
            )
        )
        high_equality_applicable = bool(
            isinstance(high_spreads, Mapping)
            and high_spreads.get(night_rule_id, 10) <= 9
            and high_spreads.get(weekend_rule_id, 7) <= 6
            and corresponding is not None
        )
        if high_equality_applicable:
            high_equality = bundle["lb_high"]["best_value"] == min(candidates)
    return {
        "optimal_grid_monotone": monotone,
        "lb_hours_le_hours_9_6": lower_bound_order,
        "lb_high_grid_check_applicable": applicable,
        "lb_high_le_grid_expression": high_order,
        "lb_hours_grid_equality": {
            "applicable": hours_equality_applicable,
            "passed": hours_equality,
        },
        "lb_high_grid_equality": {
            "applicable": high_equality_applicable,
            "passed": high_equality,
        },
    }


# Public re-export; the validator itself has no dependency on this implementation.
from s18_count_validation import validate_count_relaxation_bundle  # noqa: E402,F401
