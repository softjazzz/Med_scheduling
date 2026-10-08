"""Infeasibility diagnosis (S01 AC-23 .. AC-25; plan 3.2, 3.5).

Two complementary analyses:

1. Static resource gaps: for each coverage minimum, how many selected staff could
   possibly work a selected shift that day, and who was excluded by what.
2. Rule conflict: an infeasibility core over rule-instance assumptions, shrunk by
   deletion and verified by re-solving with only the conflicting rules.

Output only names rule ids, business labels, staff codes, dates and shift codes.
"""

from __future__ import annotations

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


def _is_infeasible(
    problem: ValidatedProblem, rules: frozenset[str], options: SolveOptions
) -> bool | None:
    """True/False if decided within the time limit, None otherwise."""
    builder = ModelBuilder(problem, only_rules=rules).build()
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = options.diagnose_time_limit_s
    solver.parameters.num_workers = options.workers
    solver.parameters.random_seed = options.seed
    status = solver.solve(builder.model)
    if status == cp_model.INFEASIBLE:
        return True
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return False
    return None


def _rule_conflict(
    problem: ValidatedProblem, options: SolveOptions
) -> tuple[RuleConflict | None, bool]:
    builder = ModelBuilder(problem, diagnostic=True).build()
    literals = list(builder.assumptions.values())
    builder.model.add_assumptions(literals)
    by_index = {lit.index: rule_id for rule_id, lit in builder.assumptions.items()}
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = options.diagnose_time_limit_s
    solver.parameters.num_workers = 1  # assumption cores are reliable single-threaded
    solver.parameters.random_seed = options.seed
    status = solver.solve(builder.model)
    if status != cp_model.INFEASIBLE:
        return None, False
    core = [by_index[i] for i in solver.sufficient_assumptions_for_infeasibility()]
    if not core:
        return None, True  # structural infeasibility (fixed cells / must-rest days)

    # Deletion-based shrinking: drop each rule that is not needed for infeasibility.
    kept = list(core)
    minimal = True
    for rule_id in list(core):
        trial = frozenset(r for r in kept if r != rule_id)
        verdict = _is_infeasible(problem, trial, options)
        if verdict is True:
            kept = [r for r in kept if r != rule_id]
        elif verdict is None:
            minimal = False

    verified = _is_infeasible(problem, frozenset(kept), options) is True
    labels = {r.id: r.business_label for r in problem.rules}
    ordered = tuple(r.id for r in problem.rules if r.id in kept)
    conflict = RuleConflict(ordered, tuple(labels[r] for r in ordered), verified, minimal)
    return conflict, True
