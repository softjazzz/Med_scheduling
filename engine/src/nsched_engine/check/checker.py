"""Check a roster against a validated problem.

Every rule is evaluated directly on the roster in plain Python. Template checks
skip cells that are missing or carry an unknown code; those are reported once
as T01 violations instead of cascading.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import RuleInstance, ShiftType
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

Roster = Mapping[tuple[str, date], str]


@dataclass(frozen=True)
class Violation:
    """One broken rule occurrence.

    ``dates`` is a single day or the (first, last) days of the span involved.
    """

    rule_id: str
    template: str
    staff_id: str | None
    dates: tuple[date, ...]
    shift_codes: tuple[str, ...]
    message: str


def _sort_key(v: Violation) -> tuple:
    return (v.dates, v.rule_id, v.staff_id or "", v.shift_codes, v.message)


def check(problem: ValidatedProblem, roster: Roster) -> tuple[Violation, ...]:
    ctx = _Context.build(problem, roster)
    found: list[Violation] = []
    found.extend(_daily_state(ctx))
    found.extend(_structural(ctx))
    found.extend(_fixed(ctx))
    for rule in problem.rules:
        checker = _TEMPLATE_CHECKS[rule.template]
        found.extend(checker(ctx, rule, problem.params[rule.id]))
    return tuple(sorted(found, key=_sort_key))


@dataclass(frozen=True)
class _Context:
    problem: ValidatedProblem
    index: ProblemIndex
    roster: Roster

    @classmethod
    def build(cls, problem: ValidatedProblem, roster: Roster) -> _Context:
        return cls(problem, ProblemIndex.build(problem), roster)

    @property
    def dates(self) -> tuple[date, ...]:
        return self.index.dates

    def code(self, staff_id: str, day: date) -> str | None:
        """Assigned code if present and known, else None."""
        value = self.roster.get((staff_id, day))
        return value if value in self.index.shifts else None

    def shift(self, staff_id: str, day: date) -> ShiftType | None:
        value = self.code(staff_id, day)
        return None if value is None else self.index.shifts[value]

    def is_work(self, staff_id: str, day: date) -> bool:
        shift = self.shift(staff_id, day)
        return shift is not None and shift.state == "work"


# -- structural rules ------------------------------------------------------------------


def _daily_state(ctx: _Context) -> Iterator[Violation]:
    expected = {(s, d) for s in ctx.index.staff for d in ctx.dates}
    for staff_id, day in sorted(expected):
        value = ctx.roster.get((staff_id, day))
        if value is None:
            yield Violation("T01", "T01", staff_id, (day,), (), "no shift assigned")
        elif value not in ctx.index.shifts:
            yield Violation("T01", "T01", staff_id, (day,), (value,), f"unknown shift {value}")
    for (staff_id, day), value in ctx.roster.items():
        if (staff_id, day) not in expected:
            yield Violation(
                "T01", "T01", staff_id, (day,), (value,), "cell outside the problem's staff/dates"
            )


def _structural(ctx: _Context) -> Iterator[Violation]:
    for staff_id in ctx.index.staff:
        for day in ctx.dates:
            if not ctx.is_work(staff_id, day):
                continue
            code = ctx.code(staff_id, day)
            assert code is not None
            if not ctx.index.is_employed(staff_id, day):
                yield Violation(
                    "staff.employment_window",
                    "structural",
                    staff_id,
                    (day,),
                    (code,),
                    "works outside the employment window",
                )
            elif ctx.index.is_long_absent(staff_id, day):
                yield Violation(
                    "staff.long_absence",
                    "structural",
                    staff_id,
                    (day,),
                    (code,),
                    "works during a long absence",
                )


def _fixed(ctx: _Context) -> Iterator[Violation]:
    for cell in ctx.problem.fixed:
        actual = ctx.roster.get((cell.staff_id, cell.date))
        if actual != cell.shift_code:
            yield Violation(
                "fixed",
                "structural",
                cell.staff_id,
                (cell.date,),
                (actual or "",),
                f"{cell.reason} cell must be {cell.shift_code}",
            )


# -- templates -----------------------------------------------------------------------------


def _coverage(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, CoverageParams)
    staff = resolve_staff(p.staff, ctx.problem)
    shifts = resolve_shifts(p.shifts, ctx.problem)
    codes = tuple(sorted(shifts))
    for day in resolve_dates(p.dates, ctx.problem):
        count = sum(1 for s in staff if ctx.code(s, day) in shifts)
        if p.min is not None and count < p.min:
            yield Violation(
                rule.id,
                rule.template,
                None,
                (day,),
                codes,
                f"{count} assigned, at least {p.min} required",
            )
        if p.max is not None and count > p.max:
            yield Violation(
                rule.id,
                rule.template,
                None,
                (day,),
                codes,
                f"{count} assigned, at most {p.max} allowed",
            )


def _eligibility(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, EligibilityParams)
    shifts = resolve_shifts(p.shifts, ctx.problem)
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for day in ctx.dates:
            shift = ctx.shift(staff_id, day)
            if shift is None:
                continue
            if p.mode == "deny":
                bad = shift.code in shifts
            else:
                bad = shift.state == "work" and shift.code not in shifts
            if bad:
                yield Violation(
                    rule.id,
                    rule.template,
                    staff_id,
                    (day,),
                    (shift.code,),
                    f"{shift.code} is not allowed ({p.mode})",
                )


def _availability(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, AvailabilityParams)
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for day in ctx.dates:
            if ctx.is_work(staff_id, day) and any(r.contains(day) for r in p.ranges):
                code = ctx.code(staff_id, day) or ""
                yield Violation(
                    rule.id, rule.template, staff_id, (day,), (code,), f"works during {p.kind}"
                )


def _transition(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, TransitionForbid | TransitionMinRest | TransitionSequence)
    staff = sorted(resolve_staff(p.staff, ctx.problem))
    if isinstance(p, TransitionForbid):
        before = resolve_shifts(p.from_shifts, ctx.problem)
        after = resolve_shifts(p.to_shifts, ctx.problem)
        for staff_id in staff:
            for day, nxt in zip(ctx.dates, ctx.dates[1:], strict=False):
                a, b = ctx.code(staff_id, day), ctx.code(staff_id, nxt)
                if a in before and b in after:
                    yield Violation(
                        rule.id,
                        rule.template,
                        staff_id,
                        (day, nxt),
                        (a, b),
                        f"{a} followed by {b} is forbidden",
                    )
    elif isinstance(p, TransitionMinRest):
        limit = timedelta(hours=p.min_rest_hours)
        for staff_id in staff:
            for day, nxt in zip(ctx.dates, ctx.dates[1:], strict=False):
                first, second = ctx.shift(staff_id, day), ctx.shift(staff_id, nxt)
                if first is None or second is None:
                    continue
                if first.state != "work" or second.state != "work":
                    continue
                gap = _earliest_start(second, nxt) - _latest_end(first, day)
                if gap < limit:
                    hours = gap.total_seconds() / 3600
                    yield Violation(
                        rule.id,
                        rule.template,
                        staff_id,
                        (day, nxt),
                        (first.code, second.code),
                        f"only {hours:g}h between shifts, {p.min_rest_hours}h required",
                    )
    elif isinstance(p, TransitionSequence):
        steps = [resolve_shifts(step, ctx.problem) for step in p.steps]
        n = len(ctx.dates)
        for staff_id in staff:
            for i, day in enumerate(ctx.dates):
                if ctx.code(staff_id, day) not in steps[0]:
                    continue
                for k in range(1, len(steps)):
                    if i + k >= n:
                        break
                    later = ctx.dates[i + k]
                    code = ctx.code(staff_id, later)
                    if code not in steps[k]:
                        yield Violation(
                            rule.id,
                            rule.template,
                            staff_id,
                            (day, later),
                            (code or "",),
                            f"step {k + 1} of the sequence is not satisfied",
                        )
                        break


def _segment_bounds(shift: ShiftType, day: date) -> Iterator[tuple[datetime, datetime]]:
    for seg in shift.segments:
        base = day + timedelta(days=seg.day_offset)
        start = datetime.combine(base, seg.start)
        end = datetime.combine(base, seg.end)
        if end <= start:
            end += timedelta(days=1)
        yield start, end


def _latest_end(shift: ShiftType, day: date) -> datetime:
    return max(end for _, end in _segment_bounds(shift, day))


def _earliest_start(shift: ShiftType, day: date) -> datetime:
    return min(start for start, _ in _segment_bounds(shift, day))


def _windows(
    kind: str, dates: tuple[date, ...], size: int | None
) -> Iterator[tuple[tuple[date, ...], bool]]:
    """Yield (days, is_full) for each window of the given kind."""
    if kind == "horizon":
        yield dates, True
    elif kind == "rolling":
        assert size is not None
        for i in range(len(dates) - size + 1):
            yield dates[i : i + size], True
    else:
        groups: dict[tuple[int, int], list[date]] = defaultdict(list)
        for day in dates:
            if kind == "week":
                iso = day.isocalendar()
                groups[(iso.year, iso.week)].append(day)
            else:
                groups[(day.year, day.month)].append(day)
        for (a, b), days in sorted(groups.items()):
            full_size = 7 if kind == "week" else calendar.monthrange(a, b)[1]
            yield tuple(days), len(days) == full_size


def _counter(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, CounterParams)
    selected = resolve_shifts(p.shifts, ctx.problem) if p.shifts is not None else frozenset()

    def counted(code: str | None) -> bool:
        if code is None:
            return False
        if p.basis == "shifts":
            return code in selected
        if p.basis == "work_days":
            return ctx.index.counts_as_work_day(code)
        return ctx.index.counts_as_rest_day(code)

    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for days, full in _windows(p.window, ctx.dates, p.window_days):
            employed = [d for d in days if ctx.index.is_employed(staff_id, d)]
            count = sum(1 for d in employed if counted(ctx.code(staff_id, d)))
            span = (days[0], days[-1])
            if p.max is not None and count > p.max:
                yield Violation(
                    rule.id, rule.template, staff_id, span, (), f"count {count} exceeds {p.max}"
                )
            if p.min is not None and full and len(employed) == len(days) and count < p.min:
                yield Violation(
                    rule.id, rule.template, staff_id, span, (), f"count {count} below {p.min}"
                )


def _run_length(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, RunLengthParams)
    shifts = resolve_shifts(p.shifts, ctx.problem)
    n = len(ctx.dates)
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        must_rest = [ctx.index.must_rest(staff_id, d) for d in ctx.dates]
        on = [ctx.code(staff_id, d) in shifts for d in ctx.dates]
        for start, end in _runs(on):
            length = end - start + 1
            span = (ctx.dates[start], ctx.dates[end])
            if p.max_run is not None and length > p.max_run:
                yield Violation(
                    rule.id,
                    rule.template,
                    staff_id,
                    span,
                    (),
                    f"run of {length} exceeds {p.max_run}",
                )
            if p.min_run is not None and length < p.min_run:
                needed_end = start + p.min_run - 1
                exempt = (
                    start == 0
                    or must_rest[start - 1]
                    or needed_end > n - 1
                    or any(must_rest[start : needed_end + 1])
                )
                if not exempt:
                    yield Violation(
                        rule.id,
                        rule.template,
                        staff_id,
                        span,
                        (),
                        f"run of {length} shorter than {p.min_run}",
                    )


def _runs(flags: Iterable[bool]) -> Iterator[tuple[int, int]]:
    start: int | None = None
    last = -1
    for i, flag in enumerate(flags):
        last = i
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            yield start, i - 1
            start = None
    if start is not None:
        yield start, last


_TEMPLATE_CHECKS: dict[
    str, Callable[[_Context, RuleInstance, TemplateParams], Iterator[Violation]]
] = {
    "T02": _coverage,
    "T03": _eligibility,
    "T04": _availability,
    "T05": _transition,
    "T06": _counter,
    "T07": _run_length,
}
