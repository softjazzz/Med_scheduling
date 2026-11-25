"""Infeasibility diagnosis (S01 AC-23 .. AC-25; plan 3.2, 3.5).

Two complementary analyses:

1. Static resource gaps: for each coverage minimum, how many selected staff could
   possibly work a selected shift that day, and who was excluded by what.
2. Rule conflict: an infeasibility core over rule-instance assumptions, shrunk by
   deletion and verified by re-solving with only the conflicting rules.

Output only names rule ids, business labels, staff codes, dates and shift codes.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Literal

from ortools.sat.python import cp_model

from nsched_engine.check import evaluate_schedule
from nsched_engine.compile import ModelBuilder
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import OncallAssignment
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
    conflicts: tuple[RuleConflict, ...] = ()
    publishable: Literal[False] = False


@dataclass
class DiagnosisMetrics:
    """Thread-safe counters for actual diagnostic CP-SAT calls."""

    solver_calls: int = 0
    solver_wall_time_s: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, solver: cp_model.CpSolver) -> None:
        with self._lock:
            self.solver_calls += 1
            self.solver_wall_time_s += solver.wall_time


def diagnose(
    problem: ValidatedProblem,
    options: SolveOptions,
    *,
    known_infeasible: bool = False,
    metrics: DiagnosisMetrics | None = None,
) -> Diagnosis:
    """``known_infeasible``: the caller already proved all hard rules infeasible."""
    metrics = metrics or DiagnosisMetrics()
    blocker = _Blocker(problem)
    gaps = tuple(_coverage_gaps(problem, blocker))
    fixed_conflicts = tuple(_fixed_conflicts(problem, blocker))
    conflicts, complete = _rule_conflicts(problem, options, known_infeasible, metrics)
    conflict = conflicts[0] if conflicts else None
    parts = []
    if gaps:
        parts.append(f"{len(gaps)} coverage gap(s)")
    if fixed_conflicts:
        parts.append(f"{len(fixed_conflicts)} fixed cell conflict(s)")
    for found in conflicts:
        parts.append(f"conflicting rules: {', '.join(found.business_labels)}")
    if not complete:
        parts.append("conflict analysis did not finish within the time limit")
    summary = "; ".join(parts) if parts else "infeasible; no specific cause identified"
    return Diagnosis(gaps, fixed_conflicts, conflict, complete, summary, conflicts)


class _Blocker:
    """Why a (staff, day, shift) cell cannot be used, independent of other cells."""

    def __init__(self, problem: ValidatedProblem) -> None:
        self.problem = problem
        self.index = ProblemIndex.build(problem)
        self.fixed = {(f.staff_id, f.date): f.shift_code for f in problem.fixed}
        self.filters: list[tuple[str, EligibilityParams | AvailabilityParams, frozenset[str]]] = []
        for rule in problem.rules:
            if rule.priority != "hard":
                continue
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
        shift = self.index.shifts[code]
        is_work = shift.state == "work"
        is_oncall = shift.slot != "primary"
        for rule_id, params, staff in self.filters:
            if staff_id not in staff:
                continue
            if isinstance(params, EligibilityParams):
                if params.ranges is not None and not any(r.contains(day) for r in params.ranges):
                    continue
                shifts = resolve_shifts(params.shifts, self.problem)
                if params.mode == "deny" and code in shifts:
                    return rule_id
                if params.mode == "only" and (is_work or is_oncall) and code not in shifts:
                    return rule_id
            elif is_work and any(r.contains(day) for r in params.ranges):
                return rule_id
        return None


def _coverage_gaps(problem: ValidatedProblem, blocker: _Blocker):
    for rule in problem.rules:
        if rule.priority != "hard":
            continue
        params = problem.params[rule.id]
        if not isinstance(params, CoverageParams) or not params.min:
            continue
        staff = [
            s
            for s in sorted(resolve_staff(params.staff, problem))
            if blocker.index.staff[s].counts_for_coverage
        ]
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


class _Oracle:
    """Answers "is this set of hard rules infeasible?" as cheaply as possible.

    * Monotonicity: subsets of a feasible set are feasible; supersets of an
      infeasible set are infeasible.
    * Rosters found by earlier solves are re-used: a roster that satisfies every
      rule in the set (independent checker) proves feasibility without solving.
    * One diagnostic model is built once; each query clones it and fixes the
      rule switches to constants, so presolve sees a plain model.
    """

    def __init__(
        self,
        problem: ValidatedProblem,
        options: SolveOptions,
        budget: _Budget,
        metrics: DiagnosisMetrics,
    ):
        self.problem = problem
        self.options = options
        self.budget = budget
        self.metrics = metrics
        self.builder = ModelBuilder(problem, diagnostic=True).build()
        self.feasible: list[frozenset[str]] = []
        self.infeasible: list[frozenset[str]] = []
        self.rosters: list[tuple[frozenset[str], dict[tuple[str, int, str], int]]] = []
        # each cached roster: (hard rule ids it violates, cell values)
        self.lock = threading.Lock()

    def __call__(self, rules: frozenset[str], workers: int | None = None) -> bool | None:
        with self.lock:
            cached = self._cached(rules)
        if cached is not None:
            return cached
        return self._solve(rules, workers or self.options.workers)

    def _cached(self, rules: frozenset[str]) -> bool | None:
        if any(known <= rules for known in self.infeasible):
            return True
        if any(rules <= known for known in self.feasible):
            return False
        if any(not (violated & rules) for violated, _ in self.rosters):
            self.feasible.append(rules)
            return False
        return None

    def _solve(self, rules: frozenset[str], workers: int) -> bool | None:
        remaining = self.budget.remaining()
        if remaining <= 0:
            return None
        model = self.builder.model.clone()
        for rule_id, switch in self.builder.assumptions.items():
            model.add(switch == int(rule_id in rules))
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = remaining
        solver.parameters.num_workers = workers
        solver.parameters.random_seed = self.options.seed
        status = solver.solve(model)
        self.metrics.record(solver)
        if status == cp_model.INFEASIBLE:
            with self.lock:
                self.infeasible.append(rules)
            return True
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            cells = {key: int(solver.boolean_value(var)) for key, var in self.builder.x.items()}
            roster = {
                (staff_id, self.builder.index.dates[day]): code
                for (staff_id, day, code), on in cells.items()
                if on
            }
            oncall_assignments = tuple(
                OncallAssignment(
                    staff_id=staff_id,
                    date=self.builder.index.dates[day],
                    shift_code=code,
                    slot=self.builder.index.shifts[code].slot,  # type: ignore[arg-type]
                )
                for (staff_id, day, code), var in self.builder.oncall_x.items()
                if solver.boolean_value(var)
            )
            violated = {
                v.rule_id
                for v in evaluate_schedule(
                    self.problem, roster, oncall_assignments=oncall_assignments
                ).violations
            }
            with self.lock:
                self.rosters.append((frozenset(violated), cells))
                self.feasible.append(rules)
            return False
        return None


def _assumption_core(
    problem: ValidatedProblem,
    options: SolveOptions,
    seconds: float,
    metrics: DiagnosisMetrics,
) -> list[str] | None:
    """Quick attempt at an assumption core; None if not obtained in ``seconds``."""
    builder = ModelBuilder(problem, diagnostic=True).build()
    builder.model.add_assumptions(list(builder.assumptions.values()))
    by_index = {lit.index: rule_id for rule_id, lit in builder.assumptions.items()}
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = options.seed
    status = solver.solve(builder.model)
    metrics.record(solver)
    if status != cp_model.INFEASIBLE:
        return None
    return [by_index[i] for i in solver.sufficient_assumptions_for_infeasibility()]


MAX_CONFLICTS = 3
ASSUMPTION_CORE_MAX_VARIABLES = 3000


def _constructive(oracle: _Oracle, candidates: list[str]) -> tuple[list[str], bool]:
    """Constructive core extraction with binary search over prefixes (plan S02 section 6).

    Invariant: core + candidates is infeasible. Each round finds the shortest
    prefix p such that core + p is infeasible; its last rule is necessary and
    joins the core. Small prefixes are cheap to solve and often answered by the
    roster cache, which is why this beats deletion on large wards.
    Returns (rules, minimal); on an undecided query it stops early (not minimal).
    """
    core: list[str] = []
    cands = list(candidates)
    while True:
        verdict = oracle(frozenset(core))
        if verdict is True:
            return core, True
        if verdict is None or not cands:
            return core + cands, False
        lo, hi = 0, len(cands) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            verdict = oracle(frozenset(core + cands[: mid + 1]))
            if verdict is None:
                return core + cands, False
            if verdict:
                hi = mid
            else:
                lo = mid + 1
        core.append(cands[lo])
        cands = cands[:lo]


def _rule_conflicts(
    problem: ValidatedProblem,
    options: SolveOptions,
    known_infeasible: bool,
    metrics: DiagnosisMetrics,
) -> tuple[tuple[RuleConflict, ...], bool]:
    """Find up to three disjoint, verified sets of conflicting hard rules (AC-16, AC-17)."""
    budget = _Budget(options.diagnose_time_limit_s)
    oracle = _Oracle(problem, options, budget, metrics)
    labels = {r.id: r.business_label for r in problem.rules}
    remaining = [r.id for r in problem.rules if r.priority == "hard"]
    if known_infeasible:
        oracle.infeasible.append(frozenset(remaining))
    quick = min(1.0, options.diagnose_time_limit_s / 5)
    # Assumption cores only pay off on small models (S01 report, plan S02 section 6).
    small = len(oracle.builder.x) <= ASSUMPTION_CORE_MAX_VARIABLES
    core = _assumption_core(problem, options, quick, metrics) if small else None
    conflicts: list[RuleConflict] = []
    complete = False
    for round_no in range(max(1, min(options.max_conflicts, MAX_CONFLICTS))):
        verdict = oracle(frozenset(remaining))
        if verdict is not True:
            break  # satisfiable (or undecided): no (further) rule conflict
        candidates = core if round_no == 0 and core is not None else remaining
        kept, minimal = _constructive(oracle, candidates)
        if not kept:
            if round_no == 0:
                complete = True  # structural infeasibility (fixed cells / must-rest days)
            break
        verified = oracle(frozenset(kept)) is True
        ordered = tuple(r for r in remaining if r in kept)
        conflicts.append(
            RuleConflict(ordered, tuple(labels[r] for r in ordered), verified, minimal)
        )
        if round_no == 0:
            complete = verified and minimal
        remaining = [r for r in remaining if r not in kept]
    return tuple(conflicts), complete
