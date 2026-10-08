"""CP-SAT model construction (constraint model 4.1; S01 plan 3.1-3.3).

Variables ``x[s, i, t]`` exist only for allowed (staff, day index, shift) cells.
Structural rules (T01, must-rest days, fixed cells) are never relaxed. In
``diagnostic`` mode every configurable rule is guarded by its own assumption
literal so an infeasibility core can be mapped back to rule instances, and
T03/T04 become explicit guarded constraints instead of domain filtering.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Iterator, Sequence
from datetime import date

from ortools.sat.python import cp_model

from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import RuleInstance
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    AvailabilityParams,
    CounterParams,
    CoverageParams,
    EligibilityParams,
    RunLengthParams,
    TemplateParams,
    TransitionForbid,
    TransitionMinRest,
    TransitionSequence,
)

Key = tuple[str, int, str]
MINUTES_PER_DAY = 24 * 60


class ModelBuilder:
    def __init__(
        self,
        problem: ValidatedProblem,
        *,
        diagnostic: bool = False,
        only_rules: frozenset[str] | None = None,
    ) -> None:
        self.problem = problem
        self.index = ProblemIndex.build(problem)
        self.diagnostic = diagnostic
        self.rules = tuple(r for r in problem.rules if only_rules is None or r.id in only_rules)
        self.model = cp_model.CpModel()
        self.x: dict[Key, cp_model.IntVar] = {}
        self.assumptions: dict[str, cp_model.IntVar] = {}
        self.staff_ids = tuple(s.id for s in problem.staff)
        self.codes = tuple(s.code for s in problem.shift_types)
        self.n = len(self.index.dates)

    # -- public ----------------------------------------------------------------------------

    def build(self) -> ModelBuilder:
        self._create_variables()
        self._daily_state()
        for rule in self.rules:
            if self.diagnostic:
                self.assumptions[rule.id] = self.model.new_bool_var(f"assume[{rule.id}]")
            params = self.problem.params[rule.id]
            _COMPILERS[rule.template](self, rule, params)
        return self

    def var(self, staff_id: str, day: int, code: str) -> cp_model.IntVar | None:
        return self.x.get((staff_id, day, code))

    def vars_for(self, staff_id: str, day: int, codes: frozenset[str]) -> list[cp_model.IntVar]:
        return [
            v for c in self.codes if c in codes if (v := self.var(staff_id, day, c)) is not None
        ]

    # -- variables and structural rules -------------------------------------------------------

    def _create_variables(self) -> None:
        fixed = {(f.staff_id, f.date): f.shift_code for f in self.problem.fixed}
        denied = self._filtered_cells() if not self.diagnostic else set()
        for staff_id in self.staff_ids:
            for i, day in enumerate(self.index.dates):
                must_rest = self.index.must_rest(staff_id, day)
                for code in self.codes:
                    if must_rest and self.index.shifts[code].state == "work":
                        continue
                    if (staff_id, day) in fixed and fixed[(staff_id, day)] != code:
                        continue
                    if (staff_id, i, code) in denied:
                        continue
                    self.x[(staff_id, i, code)] = self.model.new_bool_var(
                        f"x[{staff_id},{day.isoformat()},{code}]"
                    )

    def _filtered_cells(self) -> set[Key]:
        """Cells removed by T03/T04 in normal mode (domain filtering)."""
        removed: set[Key] = set()
        for rule in self.rules:
            params = self.problem.params[rule.id]
            for key in self._forbidden_cells(params):
                removed.add(key)
        return removed

    def _forbidden_cells(self, params: TemplateParams) -> Iterator[Key]:
        if isinstance(params, EligibilityParams):
            staff = resolve_staff(params.staff, self.problem)
            shifts = resolve_shifts(params.shifts, self.problem)
            for code in self.codes:
                if params.mode == "deny":
                    bad = code in shifts
                else:
                    bad = self.index.shifts[code].state == "work" and code not in shifts
                if bad:
                    for staff_id in staff:
                        for i in range(self.n):
                            yield staff_id, i, code
        elif isinstance(params, AvailabilityParams):
            staff = resolve_staff(params.staff, self.problem)
            work = self.index.work_codes
            for i, day in enumerate(self.index.dates):
                if any(r.start <= day <= r.end for r in params.ranges):
                    for staff_id in staff:
                        for code in work:
                            yield staff_id, i, code

    def _daily_state(self) -> None:
        for staff_id in self.staff_ids:
            for i in range(self.n):
                cell = [v for c in self.codes if (v := self.var(staff_id, i, c)) is not None]
                if cell:
                    self.model.add_exactly_one(cell)
                else:
                    self.model.add_bool_or([])  # no allowed state: infeasible

    # -- helpers for template compilers -------------------------------------------------------

    def enforce(self, ct: cp_model.Constraint, rule: RuleInstance) -> None:
        if self.diagnostic:
            ct.only_enforce_if(self.assumptions[rule.id])

    def require_false(self, rule: RuleInstance) -> None:
        self.enforce(self.model.add_bool_or([]), rule)

    def add(self, relation: object, rule: RuleInstance) -> None:
        """Add a linear relation; constant relations (all terms empty) become true/false."""
        if isinstance(relation, bool):
            if not relation:
                self.require_false(rule)
            return
        self.enforce(self.model.add(relation), rule)  # type: ignore[arg-type]


# -- template compilers ---------------------------------------------------------------------------


def _coverage(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, CoverageParams)
    staff = sorted(resolve_staff(p.staff, b.problem))
    shifts = resolve_shifts(p.shifts, b.problem)
    for day in resolve_dates(p.dates, b.problem):
        i = b.index.day(day)
        cell_vars = [v for s in staff for v in b.vars_for(s, i, shifts)]
        if p.min is not None and p.min > 0:
            if len(cell_vars) < p.min:
                b.require_false(rule)
            else:
                b.add(sum(cell_vars) >= p.min, rule)
        if p.max is not None and len(cell_vars) > p.max:
            b.add(sum(cell_vars) <= p.max, rule)


def _filtered(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    """T03 / T04: domain filtering in normal mode, guarded zero-constraints in diagnosis."""
    if not b.diagnostic:
        return
    cells = [b.x[k] for k in b._forbidden_cells(p) if k in b.x]
    if cells:
        b.add(sum(cells) == 0, rule)


def _rest_conflicts(b: ModelBuilder, hours: int) -> list[tuple[str, str]]:
    """Pairs (a on day d, b on day d+1) of work shifts leaving less than ``hours`` of rest."""
    limit = hours * 60
    spans = {
        code: [seg.absolute_minutes() for seg in shift.segments]
        for code, shift in b.index.shifts.items()
        if shift.state == "work"
    }
    pairs = []
    for first, first_spans in spans.items():
        latest_end = max(end for _, end in first_spans)
        for second, second_spans in spans.items():
            earliest_start = min(start for start, _ in second_spans) + MINUTES_PER_DAY
            if earliest_start - latest_end < limit:
                pairs.append((first, second))
    return pairs


def _transition(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, TransitionForbid | TransitionMinRest | TransitionSequence)
    staff = sorted(resolve_staff(p.staff, b.problem))
    if isinstance(p, TransitionForbid):
        before = resolve_shifts(p.from_shifts, b.problem)
        after = resolve_shifts(p.to_shifts, b.problem)
        for s in staff:
            for i in range(b.n - 1):
                first, second = b.vars_for(s, i, before), b.vars_for(s, i + 1, after)
                if first and second:
                    b.add(sum(first) + sum(second) <= 1, rule)
    elif isinstance(p, TransitionMinRest):
        pairs = _rest_conflicts(b, p.min_rest_hours)
        for s in staff:
            for i in range(b.n - 1):
                for first_code, second_code in pairs:
                    first = b.var(s, i, first_code)
                    second = b.var(s, i + 1, second_code)
                    if first is not None and second is not None:
                        b.add(first + second <= 1, rule)
    elif isinstance(p, TransitionSequence):
        steps = [resolve_shifts(step, b.problem) for step in p.steps]
        for s in staff:
            for i in range(b.n):
                trigger = b.vars_for(s, i, steps[0])
                if not trigger:
                    continue
                for k in range(1, len(steps)):
                    if i + k >= b.n:
                        break
                    follow = b.vars_for(s, i + k, steps[k])
                    b.add(sum(follow) >= sum(trigger), rule)


def _counter_windows(
    kind: str, dates: Sequence[date], size: int | None
) -> list[tuple[list[int], bool]]:
    if kind == "horizon":
        return [(list(range(len(dates))), True)]
    if kind == "rolling":
        assert size is not None
        return [(list(range(start, start + size)), True) for start in range(len(dates) - size + 1)]
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, day in enumerate(dates):
        key = (
            (day.isocalendar()[0], day.isocalendar()[1])
            if kind == "week"
            else (day.year, day.month)
        )
        buckets[key].append(i)
    out = []
    for (a, m), members in buckets.items():
        length = 7 if kind == "week" else calendar.monthrange(a, m)[1]
        out.append((members, len(members) == length))
    return out


def _counter(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, CounterParams)
    if p.basis == "shifts":
        assert p.shifts is not None
        counted = resolve_shifts(p.shifts, b.problem)
    elif p.basis == "work_days":
        counted = frozenset(c for c in b.codes if b.index.counts_as_work_day(c))
    else:
        counted = frozenset(c for c in b.codes if b.index.counts_as_rest_day(c))
    for s in sorted(resolve_staff(p.staff, b.problem)):
        employed = [b.index.is_employed(s, d) for d in b.index.dates]
        for days, full in _counter_windows(p.window, b.index.dates, p.window_days):
            terms = [v for i in days if employed[i] for v in b.vars_for(s, i, counted)]
            if p.max is not None and len(terms) > p.max:
                b.add(sum(terms) <= p.max, rule)
            if p.min is not None and p.min > 0 and full and all(employed[i] for i in days):
                if len(terms) < p.min:
                    b.require_false(rule)
                else:
                    b.add(sum(terms) >= p.min, rule)


def _run_length(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, RunLengthParams)
    shifts = resolve_shifts(p.shifts, b.problem)
    for s in sorted(resolve_staff(p.staff, b.problem)):
        on = [sum(b.vars_for(s, i, shifts)) for i in range(b.n)]
        must_rest = [b.index.must_rest(s, d) for d in b.index.dates]
        if p.max_run is not None:
            width = p.max_run + 1
            for start in range(b.n - width + 1):
                b.add(sum(on[start : start + width]) <= p.max_run, rule)
        if p.min_run is not None and p.min_run > 1:
            for start in range(b.n):
                end = start + p.min_run - 1
                if (
                    start == 0
                    or must_rest[start - 1]
                    or end > b.n - 1
                    or any(must_rest[start : end + 1])
                ):
                    continue
                for k in range(1, p.min_run):
                    # A run starting at `start` must continue through `end`.
                    b.add(on[start] - on[start - 1] <= on[start + k], rule)


_COMPILERS = {
    "T02": _coverage,
    "T03": _filtered,
    "T04": _filtered,
    "T05": _transition,
    "T06": _counter,
    "T07": _run_length,
}
