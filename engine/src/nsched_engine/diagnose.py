"""Infeasibility diagnosis (S01 AC-23 .. AC-25; plan 3.2, 3.5).

Two complementary analyses:

1. Static resource gaps: for each coverage minimum, how many selected staff could
   possibly work a selected shift that day, and who was excluded by what.
2. Rule conflict: an infeasibility core over rule-instance assumptions, shrunk by
   deletion and verified by re-solving with only the conflicting rules.

Output only names rule ids, business labels, staff codes, dates and shift codes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Literal

from ortools.sat.python import cp_model

from nsched_engine.compile import ModelBuilder
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import AvailabilityParams, CoverageParams, EligibilityParams

if TYPE_CHECKING:
    from nsched_engine.solve import SolveOptions


@dataclass(frozen=True)
class Exclusion:
    staff_id: str
    reason: str  # rule id, or staff.employment_window / staff.long_absence / fixed


@dataclass(frozen=True)
class CoverageGap:
    rule_id: str
    business_label: str
    date: date
    shift_codes: tuple[str, ...]
    required: int
    available: int
    shortfall: int
    excluded: tuple[Exclusion, ...]


@dataclass(frozen=True)
class FixedConflict:
    staff_id: str
    date: date
    shift_code: str
    reason: str


@dataclass(frozen=True)
class RuleConflict:
    rule_ids: tuple[str, ...]
    business_labels: tuple[str, ...]
    verified: bool
    minimal: bool


@dataclass(frozen=True)
class Diagnosis:
    gaps: tuple[CoverageGap, ...]
    fixed_conflicts: tuple[FixedConflict, ...]
    conflict: RuleConflict | None
    complete: bool
    summary: str
    publishable: Literal[False] = False


def diagnose(problem: ValidatedProblem, options: SolveOptions) -> Diagnosis:
    blocker = _Blocker(problem)
    gaps = tuple(_coverage_gaps(problem, blocker))
    fixed_conflicts = tuple(_fixed_conflicts(problem, blocker))
    conflict, complete = _rule_conflict(problem, options)
    parts = []
    if gaps:
        parts.append(f"{len(gaps)} coverage gap(s)")
    if fixed_conflicts:
        parts.append(f"{len(fixed_conflicts)} fixed cell conflict(s)")
    if conflict is not None:
        parts.append(f"conflicting rules: {', '.join(conflict.business_labels)}")
    if not complete:
        parts.append("conflict analysis did not finish within the time limit")
    summary = "; ".join(parts) if parts else "infeasible; no specific cause identified"
    return Diagnosis(gaps, fixed_conflicts, conflict, complete, summary)


class _Blocker:
    """Why a (staff, day, shift) cell cannot be used, independent of other cells."""

    def __init__(self, problem: ValidatedProblem) -> None:
        self.problem = problem
        self.index = ProblemIndex.build(problem)
        self.fixed = {(f.staff_id, f.date): f.shift_code for f in problem.fixed}
        self.filters: list[tuple[str, EligibilityParams | AvailabilityParams, frozenset[str]]] = []
        for rule in problem.rules:
            params = problem.params[rule.id]
            if isinstance(params, EligibilityParams | AvailabilityParams):
                self.filters.append((rule.id, params, resolve_staff(params.staff, problem)))

    def structural(self, staff_id: str, day: date, code: str) -> str | None:
        if self.index.shifts[code].state == "work":
            if not self.index.is_employed(staff_id, day):
                return "staff.employment_window"
            if self.index.is_long_absent(staff_id, day):
                return "staff.long_absence"
        return None

    def reason(self, staff_id: str, day: date, code: str) -> str | None:
        structural = self.structural(staff_id, day, code)
        if structural is not None:
            return structural
        fixed = self.fixed.get((staff_id, day))
        if fixed is not None and fixed != code:
            return "fixed"
        return self.rule_reason(staff_id, day, code)

    def rule_reason(self, staff_id: str, day: date, code: str) -> str | None:
        is_work = self.index.shifts[code].state == "work"
        for rule_id, params, staff in self.filters:
            if staff_id not in staff:
                continue
            if isinstance(params, EligibilityParams):
                shifts = resolve_shifts(params.shifts, self.problem)
                if params.mode == "deny" and code in shifts:
                    return rule_id
                if params.mode == "only" and is_work and code not in shifts:
                    return rule_id
            elif is_work and any(r.contains(day) for r in params.ranges):
                return rule_id
        return None


def _coverage_gaps(problem: ValidatedProblem, blocker: _Blocker):
    for rule in problem.rules:
        params = problem.params[rule.id]
        if not isinstance(params, CoverageParams) or not params.min:
            continue
        staff = sorted(resolve_staff(params.staff, problem))
        shifts = sorted(resolve_shifts(params.shifts, problem))
        for day in resolve_dates(params.dates, problem):
            excluded: list[Exclusion] = []
            for staff_id in staff:
                reasons = [blocker.reason(staff_id, day, code) for code in shifts]
                if all(r is not None for r in reasons):
                    excluded.append(Exclusion(staff_id, str(reasons[0])))
            available = len(staff) - len(excluded)
            if available < params.min:
                yield CoverageGap(
                    rule.id,
                    rule.business_label,
                    day,
                    tuple(shifts),
                    params.min,
                    available,
                    params.min - available,
                    tuple(excluded),
                )


def _fixed_conflicts(problem: ValidatedProblem, blocker: _Blocker):
    for cell in sorted(problem.fixed, key=lambda f: (f.date, f.staff_id)):
        reason = blocker.structural(cell.staff_id, cell.date, cell.shift_code)
        reason = reason or blocker.rule_reason(cell.staff_id, cell.date, cell.shift_code)
        if reason is not None:
            yield FixedConflict(cell.staff_id, cell.date, cell.shift_code, reason)


class _Budget:
    """Shared wall-clock budget for all diagnosis sub-solves."""

    def __init__(self, seconds: float) -> None:
        self.deadline = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())


def _is_infeasible(
    problem: ValidatedProblem, rules: frozenset[str], options: SolveOptions, budget: _Budget
) -> bool | None:
    """True/False if decided within the remaining budget, None otherwise."""
    remaining = budget.remaining()
    if remaining <= 0:
        return None
    builder = ModelBuilder(problem, only_rules=rules).build()
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = remaining
    solver.parameters.num_workers = options.workers
    solver.parameters.random_seed = options.seed
    status = solver.solve(builder.model)
    if status == cp_model.INFEASIBLE:
        return True
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return False
    return None


def _assumption_core(
    problem: ValidatedProblem, options: SolveOptions, seconds: float
) -> list[str] | None:
    """Quick attempt at an assumption core; None if not obtained in ``seconds``."""
    builder = ModelBuilder(problem, diagnostic=True).build()
    builder.model.add_assumptions(list(builder.assumptions.values()))
    by_index = {lit.index: rule_id for rule_id, lit in builder.assumptions.items()}
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = options.seed
    if solver.solve(builder.model) != cp_model.INFEASIBLE:
        return None
    return [by_index[i] for i in solver.sufficient_assumptions_for_infeasibility()]


def _rule_conflict(
    problem: ValidatedProblem, options: SolveOptions
) -> tuple[RuleConflict | None, bool]:
    """Find, shrink and verify a set of mutually conflicting rules (plan 3.2)."""
    budget = _Budget(options.diagnose_time_limit_s)
    quick = min(2.0, options.diagnose_time_limit_s / 5)
    core = _assumption_core(problem, options, quick)
    hard = [r.id for r in problem.rules if r.priority == "hard"]  # AC-17
    candidates = core if core is not None else hard

    # Deletion: drop every rule whose removal keeps the problem infeasible.
    kept = list(candidates)
    minimal = True
    for rule_id in list(candidates):
        trial = frozenset(r for r in kept if r != rule_id)
        verdict = _is_infeasible(problem, trial, options, budget)
        if verdict is True:
            kept = [r for r in kept if r != rule_id]
        elif verdict is None:
            minimal = False

    if not kept:
        return None, True  # structural infeasibility (fixed cells / must-rest days)
    verdict = _is_infeasible(problem, frozenset(kept), options, budget)
    if verdict is None and core is None and not minimal:
        return None, False  # budget exhausted before anything useful was established
    labels = {r.id: r.business_label for r in problem.rules}
    ordered = tuple(r.id for r in problem.rules if r.id in kept)
    conflict = RuleConflict(ordered, tuple(labels[r] for r in ordered), verdict is True, minimal)
    return conflict, verdict is True and minimal
