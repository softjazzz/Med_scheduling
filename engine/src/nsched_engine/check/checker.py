"""Evaluate a roster against a validated problem.

Every rule is evaluated directly on the roster in plain Python, independently of
the CP-SAT compilation. Each breach carries an ``amount`` defined in S02 spec
section 3; a rule's measure is the sum of its amounts. Hard rules (and the
structural rules) produce ``violations``; soft rules produce ``breaches``.

Template checks skip cells that are missing or carry an unknown code; those are
reported once as T01 violations instead of cascading. History cells (S02) take
part in T05, T06 and T07 on the extended date axis (constraint model 3.4).
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import (
    MINUTES_PER_DAY,
    DateSelector,
    OncallAssignment,
    RuleInstance,
    ShiftType,
)
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import date_matches, resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    AvailabilityParams,
    CounterParams,
    CoverageParams,
    EligibilityParams,
    FairnessParams,
    PairingParams,
    PatternOccurrenceParams,
    PreferenceParams,
    RunLengthParams,
    StabilityParams,
    TemplateParams,
    TransitionForbid,
    TransitionMinRest,
    TransitionSequence,
    WorkloadParams,
)

Roster = Mapping[tuple[str, date], str]


@dataclass(frozen=True)
class Violation:
    """One broken rule occurrence.

    ``dates`` is a single day or the (first, last) days of the span involved.
    ``amount`` is this occurrence's contribution to the rule's measure.
    """

    rule_id: str
    template: str
    staff_id: str | None
    dates: tuple[date, ...]
    shift_codes: tuple[str, ...]
    message: str
    amount: int = 1


@dataclass(frozen=True)
class Evaluation:
    violations: tuple[Violation, ...]
    measures: dict[str, int]
    breaches: dict[str, tuple[Violation, ...]] = field(default_factory=dict)


def _sort_key(v: Violation) -> tuple:
    return (v.dates, v.rule_id, v.staff_id or "", v.shift_codes, v.message)


def evaluate(problem: ValidatedProblem, roster: Roster) -> Evaluation:
    return evaluate_schedule(problem, roster, oncall_assignments=())


def evaluate_schedule(
    problem: ValidatedProblem,
    roster: Roster,
    oncall_assignments: Sequence[OncallAssignment] = (),
) -> Evaluation:
    ctx = _Context.build(problem, roster, oncall_assignments)
    violations: list[Violation] = []
    violations.extend(_daily_state(ctx))
    violations.extend(_structural(ctx))
    violations.extend(_fixed(ctx))
    if oncall_assignments or ctx.index.oncall_codes or ctx.index.oncall_only_codes:
        violations.extend(_route_a(ctx))
    measures: dict[str, int] = {}
    breaches: dict[str, tuple[Violation, ...]] = {}
    for rule in problem.rules:
        checker = _TEMPLATE_CHECKS[rule.template]
        found = tuple(sorted(checker(ctx, rule, problem.params[rule.id]), key=_sort_key))
        measures[rule.id] = sum(v.amount for v in found)
        if rule.priority == "hard":
            violations.extend(found)
        else:
            breaches[rule.id] = found
    return Evaluation(tuple(sorted(violations, key=_sort_key)), measures, breaches)


def check(problem: ValidatedProblem, roster: Roster) -> tuple[Violation, ...]:
    """Hard-rule and structural violations only."""
    return evaluate(problem, roster).violations


@dataclass(frozen=True)
class _Context:
    problem: ValidatedProblem
    index: ProblemIndex
    roster: Roster
    oncall: tuple[OncallAssignment, ...] = ()
    oncall_by_cell: Mapping[tuple[str, date], tuple[OncallAssignment, ...]] = field(
        default_factory=dict
    )

    @classmethod
    def build(
        cls,
        problem: ValidatedProblem,
        roster: Roster,
        oncall: Sequence[OncallAssignment] = (),
    ) -> _Context:
        grouped: dict[tuple[str, date], list[OncallAssignment]] = defaultdict(list)
        for item in oncall:
            grouped[(item.staff_id, item.date)].append(item)
        return cls(
            problem,
            ProblemIndex.build(problem),
            roster,
            tuple(oncall),
            {k: tuple(v) for k, v in grouped.items()},
        )

    @property
    def dates(self) -> tuple[date, ...]:
        return self.index.dates

    @property
    def start(self) -> date:
        return self.problem.horizon.start

    def code(self, staff_id: str, day: date) -> str | None:
        """Assigned code (history included) if present and known, else None."""
        if day < self.start:
            return self.index.tail_code(staff_id, day)
        value = self.roster.get((staff_id, day))
        return value if value in self.index.shifts else None

    def shift(self, staff_id: str, day: date) -> ShiftType | None:
        value = self.code(staff_id, day)
        return None if value is None else self.index.shifts[value]

    def is_work(self, staff_id: str, day: date) -> bool:
        shift = self.shift(staff_id, day)
        return shift is not None and shift.state == "work"


def _v(
    rule: RuleInstance,
    staff_id: str | None,
    dates: tuple[date, ...],
    codes: tuple[str, ...],
    message: str,
    amount: int = 1,
) -> Violation:
    return Violation(rule.id, rule.template, staff_id, dates, codes, message, amount)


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
            code = ctx.code(staff_id, day) or ""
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


# -- T02 - T07 -------------------------------------------------------------------------------


def _shifts_overlap(sa: ShiftType, sb: ShiftType, day_delta: int = 0) -> bool:
    shift_offset = day_delta * MINUTES_PER_DAY
    for seg_a in sa.segments:
        ba, ea = seg_a.absolute_minutes()
        for seg_b in sb.segments:
            bb, eb = seg_b.absolute_minutes()
            bb += shift_offset
            eb += shift_offset
            if ba < eb and bb < ea:
                return True
    return False


def _route_a(ctx: _Context) -> Iterator[Violation]:
    """Independent Route A structural validation (S26 AC-01..AC-05)."""
    expected_dates = set(ctx.dates)
    for item in ctx.oncall:
        if item.staff_id not in ctx.index.staff or item.date not in expected_dates:
            yield Violation(
                "route_a.scope",
                "structural",
                item.staff_id,
                (item.date,),
                (item.shift_code,),
                "on-call assignment outside staff/dates",
            )
            continue
        shift = ctx.index.shifts.get(item.shift_code)
        if shift is None or shift.slot != item.slot:
            yield Violation(
                "route_a.shift",
                "structural",
                item.staff_id,
                (item.date,),
                (item.shift_code,),
                f"shift {item.shift_code} does not match slot {item.slot}",
            )
            continue
        if ctx.index.must_rest(item.staff_id, item.date):
            yield Violation(
                "route_a.must_rest",
                "structural",
                item.staff_id,
                (item.date,),
                (item.shift_code,),
                "on-call assigned on a must-rest day",
            )

    actual_oc_keys = {(a.staff_id, a.date, a.shift_code, a.slot) for a in ctx.oncall}
    for oc_fixed in ctx.problem.model.oncall_fixed:
        if (
            oc_fixed.staff_id,
            oc_fixed.date,
            oc_fixed.shift_code,
            oc_fixed.slot,
        ) not in actual_oc_keys:
            yield Violation(
                "fixed.oncall",
                "structural",
                oc_fixed.staff_id,
                (oc_fixed.date,),
                (oc_fixed.shift_code,),
                f"{oc_fixed.reason} on-call cell must be {oc_fixed.shift_code}",
            )

    allow_t2_t3 = ctx.problem.model.emergency_allow_tier2_tier3
    for staff_id in sorted(ctx.index.staff):
        for i, day in enumerate(ctx.dates):
            prim_code = ctx.roster.get((staff_id, day))
            prim_shift = ctx.index.shifts.get(prim_code) if prim_code is not None else None
            ocs = ctx.oncall_by_cell.get((staff_id, day), ())
            valid_ocs = [
                (a, s)
                for a in ocs
                if (s := ctx.index.shifts.get(a.shift_code)) is not None and s.slot == a.slot
            ]

            if prim_shift is not None and prim_shift.slot != "primary":
                yield Violation(
                    "T01",
                    "T01",
                    staff_id,
                    (day,),
                    (prim_shift.code,),
                    "non-primary shift placed in primary track",
                )

            if valid_ocs:
                # Forward: on-call forbids rest-day primary shifts
                if prim_shift is not None and (
                    prim_shift.state == "rest" or ctx.index.counts_as_rest_day(prim_shift.code)
                ):
                    yield Violation(
                        "route_a.oncall_not_rest",
                        "structural",
                        staff_id,
                        (day,),
                        (prim_shift.code, *(a.shift_code for a, _ in valid_ocs)),
                        "day with on-call assignment cannot use a rest-day primary shift",
                    )
            else:
                # Backward: ONCALL_ONLY forbidden without on-call
                if prim_shift is not None and prim_shift.state == "oncall_only":
                    yield Violation(
                        "route_a.placeholder_without_oncall",
                        "structural",
                        staff_id,
                        (day,),
                        (prim_shift.code,),
                        "oncall_only placeholder requires at least one on-call assignment",
                    )

            # Per-slot uniqueness
            slot_counts: dict[str, int] = defaultdict(int)
            for a, _ in valid_ocs:
                slot_counts[a.slot] += 1
            for slot, cnt in slot_counts.items():
                if cnt > 1:
                    yield Violation(
                        "route_a.slot_duplicate",
                        "structural",
                        staff_id,
                        (day,),
                        tuple(a.shift_code for a, _ in valid_ocs if a.slot == slot),
                        f"duplicate on-call assignments in slot {slot}",
                    )

            # Whitelist & emergency toggle
            is_prim_work = (
                prim_shift is not None
                and prim_shift.slot == "primary"
                and prim_shift.state == "work"
            )
            has_sb = slot_counts["standby"] > 0
            has_t2 = slot_counts["oncall_tier2"] > 0
            has_t3 = slot_counts["oncall_tier3"] > 0
            if (is_prim_work and has_t3) or (has_sb and has_t3):
                yield Violation(
                    "route_a.whitelist",
                    "structural",
                    staff_id,
                    (day,),
                    tuple(a.shift_code for a, _ in valid_ocs),
                    "forbidden slot combination with tier-3 on-call",
                )
            if has_t2 and has_t3 and not allow_t2_t3:
                yield Violation(
                    "route_a.emergency_required",
                    "structural",
                    staff_id,
                    (day,),
                    tuple(a.shift_code for a, _ in valid_ocs),
                    "tier-2 + tier-3 on-call requires emergency toggle",
                )
            if (1 if is_prim_work else 0) + len(valid_ocs) > 2:
                yield Violation(
                    "route_a.max_assignments",
                    "structural",
                    staff_id,
                    (day,),
                    tuple(a.shift_code for a, _ in valid_ocs),
                    "at most 2 active work/on-call assignments per day",
                )

            # Same-day segment overlaps
            if is_prim_work and prim_shift is not None:
                for a, oc_shift in valid_ocs:
                    if _shifts_overlap(prim_shift, oc_shift, 0):
                        yield Violation(
                            "route_a.overlap",
                            "structural",
                            staff_id,
                            (day,),
                            (prim_shift.code, a.shift_code),
                            "primary and on-call segments overlap",
                        )
            for idx_a, (aa, sa) in enumerate(valid_ocs):
                for ab, sb in valid_ocs[idx_a + 1 :]:
                    if _shifts_overlap(sa, sb, 0):
                        yield Violation(
                            "route_a.overlap",
                            "structural",
                            staff_id,
                            (day,),
                            (aa.shift_code, ab.shift_code),
                            "on-call segments overlap",
                        )

            # Cross-midnight (day i vs day i+1) segment overlaps involving at least one on-call
            if i + 1 < len(ctx.dates):
                next_day = ctx.dates[i + 1]
                next_prim_code = ctx.roster.get((staff_id, next_day))
                next_prim = (
                    ctx.index.shifts.get(next_prim_code) if next_prim_code is not None else None
                )
                next_prim_work = (
                    next_prim
                    if next_prim is not None
                    and next_prim.slot == "primary"
                    and next_prim.state == "work"
                    else None
                )
                next_ocs = [
                    (a, s)
                    for a in ctx.oncall_by_cell.get((staff_id, next_day), ())
                    if (s := ctx.index.shifts.get(a.shift_code)) is not None and s.slot == a.slot
                ]
                if is_prim_work and prim_shift is not None:
                    for a2, s2 in next_ocs:
                        if _shifts_overlap(prim_shift, s2, 1):
                            yield Violation(
                                "route_a.overlap",
                                "structural",
                                staff_id,
                                (day, next_day),
                                (prim_shift.code, a2.shift_code),
                                "cross-midnight overlap between primary and next-day on-call",
                            )
                for a1, s1 in valid_ocs:
                    if next_prim_work is not None and _shifts_overlap(s1, next_prim_work, 1):
                        yield Violation(
                            "route_a.overlap",
                            "structural",
                            staff_id,
                            (day, next_day),
                            (a1.shift_code, next_prim_work.code),
                            "cross-midnight overlap between on-call and next-day primary",
                        )
                    for a2, s2 in next_ocs:
                        if _shifts_overlap(s1, s2, 1):
                            yield Violation(
                                "route_a.overlap",
                                "structural",
                                staff_id,
                                (day, next_day),
                                (a1.shift_code, a2.shift_code),
                                "cross-midnight overlap between on-call shifts",
                            )


def _coverage(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, CoverageParams)
    staff = resolve_staff(p.staff, ctx.problem)
    shifts = resolve_shifts(p.shifts, ctx.problem)
    codes = tuple(sorted(shifts))
    for day in resolve_dates(p.dates, ctx.problem):
        count = sum(1 for s in staff if ctx.code(s, day) in shifts)
        if ctx.oncall_by_cell:
            count += sum(
                1
                for s in staff
                for a in ctx.oncall_by_cell.get((s, day), ())
                if a.shift_code in shifts
            )
        if p.min is not None and count < p.min:
            yield _v(
                rule,
                None,
                (day,),
                codes,
                f"{count} assigned, at least {p.min} required",
                p.min - count,
            )
        if p.max is not None and count > p.max:
            yield _v(
                rule,
                None,
                (day,),
                codes,
                f"{count} assigned, at most {p.max} allowed",
                count - p.max,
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
                yield _v(
                    rule, staff_id, (day,), (shift.code,), f"{shift.code} is not allowed ({p.mode})"
                )


def _availability(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, AvailabilityParams)
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for day in ctx.dates:
            if ctx.is_work(staff_id, day) and any(r.contains(day) for r in p.ranges):
                yield _v(
                    rule,
                    staff_id,
                    (day,),
                    (ctx.code(staff_id, day) or "",),
                    f"works during {p.kind}",
                )


def _transition(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, TransitionForbid | TransitionMinRest | TransitionSequence)
    staff = sorted(resolve_staff(p.staff, ctx.problem))
    ext = ctx.index.ext_dates
    pairs = [(a, b) for a, b in zip(ext, ext[1:], strict=False) if b >= ctx.start]
    if isinstance(p, TransitionForbid):
        before = resolve_shifts(p.from_shifts, ctx.problem)
        after = resolve_shifts(p.to_shifts, ctx.problem)
        for staff_id in staff:
            for day, nxt in pairs:
                a, b = ctx.code(staff_id, day), ctx.code(staff_id, nxt)
                if a in before and b in after:
                    yield _v(
                        rule,
                        staff_id,
                        (day, nxt),
                        (a or "", b or ""),
                        f"{a} followed by {b} is forbidden",
                    )
    elif isinstance(p, TransitionMinRest):
        limit = timedelta(hours=p.min_rest_hours)
        for staff_id in staff:
            for day, nxt in pairs:
                first, second = ctx.shift(staff_id, day), ctx.shift(staff_id, nxt)
                if first is None or second is None:
                    continue
                if first.state != "work" or second.state != "work":
                    continue
                gap = _earliest_start(second, nxt) - _latest_end(first, day)
                if gap < limit:
                    hours = gap.total_seconds() / 3600
                    yield _v(
                        rule,
                        staff_id,
                        (day, nxt),
                        (first.code, second.code),
                        f"only {hours:g}h between shifts, {p.min_rest_hours}h required",
                    )
    else:
        steps = [resolve_shifts(step, ctx.problem) for step in p.steps]
        for staff_id in staff:
            for i, day in enumerate(ext):
                if ctx.code(staff_id, day) not in steps[0]:
                    continue
                for k in range(1, len(steps)):
                    if i + k >= len(ext):
                        break
                    later = ext[i + k]
                    code = ctx.code(staff_id, later)
                    if later >= ctx.start and code not in steps[k]:
                        yield _v(
                            rule,
                            staff_id,
                            (day, later),
                            (code or "",),
                            f"step {k + 1} of the sequence is not satisfied",
                        )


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
    """Yield (days, is_full) for each window of the given kind over ``dates``."""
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

    if p.basis == "minutes" and p.shifts is None:
        selected = frozenset(ctx.index.shifts)

    def amount(code: str | None) -> int:
        """What one day contributes: 1 for counted days or shifts, else paid minutes."""
        if code is None:
            return 0
        if p.basis == "minutes":
            shift = ctx.index.shifts.get(code)
            return shift.paid_minutes if shift is not None and code in selected else 0
        if p.basis == "shifts":
            return int(code in selected)
        if p.basis == "work_days":
            return int(ctx.index.counts_as_work_day(code))
        return int(ctx.index.counts_as_rest_day(code))

    unit = "minutes" if p.basis == "minutes" else "count"

    axis = ctx.dates if p.window == "horizon" else ctx.index.ext_dates
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for days, full in _windows(p.window, axis, p.window_days):
            if days[-1] < ctx.start:
                continue  # entirely in history
            employed = [d for d in days if ctx.index.is_employed(staff_id, d)]
            count = sum(amount(ctx.code(staff_id, d)) for d in employed)
            span = (days[0], days[-1])
            if p.max is not None and count > p.max:
                yield _v(rule, staff_id, span, (), f"{unit} {count} exceeds {p.max}", count - p.max)
            known = all(d >= ctx.start or ctx.index.tail_code(staff_id, d) for d in days)
            if (
                p.min is not None
                and full
                and known
                and len(employed) == len(days)
                and count < p.min
            ):
                yield _v(rule, staff_id, span, (), f"{unit} {count} below {p.min}", p.min - count)


def _run_length(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, RunLengthParams)
    shifts = resolve_shifts(p.shifts, ctx.problem)
    ext = ctx.index.ext_dates
    n = len(ext)
    offset = ctx.index.offset  # ext position of the first horizon day
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        blocked = [ctx.index.blocked(staff_id, d) for d in ext]
        on = [ctx.code(staff_id, d) in shifts for d in ext]
        for start, end in _runs(on):
            length = end - start + 1
            span = (ext[start], ext[end])
            if p.max_run is not None and length > p.max_run:
                # windows of max_run + 1 days inside the run touching the horizon
                windows = sum(
                    1 for w in range(start, end - p.max_run + 1) if w + p.max_run >= offset
                )
                if windows:
                    yield _v(
                        rule, staff_id, span, (), f"run of {length} exceeds {p.max_run}", windows
                    )
            if p.min_run is not None and length < p.min_run and end + 1 >= offset:
                needed_end = start + p.min_run - 1
                exempt = (
                    start == 0
                    or blocked[start - 1]
                    or needed_end > n - 1
                    or any(blocked[start : needed_end + 1])
                )
                if not exempt:
                    yield _v(rule, staff_id, span, (), f"run of {length} shorter than {p.min_run}")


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


# -- T08 - T12 ----------------------------------------------------------------------------------


def _pairing(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, PairingParams)
    group_a = sorted(resolve_staff(p.staff_a, ctx.problem))
    group_b = sorted(resolve_staff(p.staff_b, ctx.problem))
    shifts = resolve_shifts(p.shifts, ctx.problem)
    days = resolve_dates(p.dates, ctx.problem)
    if p.mode == "mentor":
        for mentee in group_a:
            for day in days:
                code = ctx.code(mentee, day)
                if code in shifts and not any(
                    ctx.code(m, day) == code for m in group_b if m != mentee
                ):
                    yield _v(rule, mentee, (day,), (code or "",), "no mentor on the same shift")
        return
    pairs = sorted({(min(a, b), max(a, b)) for a in group_a for b in group_b if a != b})
    for a, b in pairs:
        for day in days:
            code_a, code_b = ctx.code(a, day), ctx.code(b, day)
            if p.mode == "apart":
                if code_a is not None and code_a == code_b and code_a in shifts:
                    yield _v(rule, a, (day,), (code_a,), f"{a} and {b} share {code_a}")
            else:
                for code in sorted(shifts):
                    if (code_a == code) != (code_b == code):
                        yield _v(rule, a, (day,), (code,), f"{a} and {b} differ on {code}")


def _workload(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, WorkloadParams)
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        target = ctx.index.prorated_target(staff_id, p.target_minutes)
        total = sum(s.paid_minutes for d in ctx.dates if (s := ctx.shift(staff_id, d)))
        excess = abs(total - target) - p.tolerance_minutes
        if excess > 0:
            yield _v(
                rule,
                staff_id,
                (ctx.dates[0], ctx.dates[-1]),
                (),
                f"{total} paid minutes vs target {target}",
                excess,
            )


def _fairness(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, FairnessParams)
    if p.dates.monthly_nth_weekdays:
        monthly_only = DateSelector(monthly_nth_weekdays=p.dates.monthly_nth_weekdays)
        if not resolve_dates(monthly_only, ctx.problem):
            return
    shifts = resolve_shifts(p.shifts, ctx.problem)
    days = resolve_dates(p.dates, ctx.problem)
    ledger = ctx.problem.model.history.ledgers.get(p.ledger_key or "", {})
    counts = {
        s: sum(1 for d in days if ctx.code(s, d) in shifts) + ledger.get(s, 0)
        for s in sorted(resolve_staff(p.staff, ctx.problem))
        if ctx.index.can_work_all_horizon(s)
    }
    if len(counts) < 2:
        return
    spread = max(counts.values()) - min(counts.values())
    if spread > p.max_spread:
        yield _v(
            rule,
            None,
            (ctx.dates[0], ctx.dates[-1]),
            tuple(sorted(shifts)),
            f"spread {spread} exceeds {p.max_spread}",
            spread - p.max_spread,
        )


def _preference(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, PreferenceParams)
    shifts = resolve_shifts(p.shifts, ctx.problem)
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for day in resolve_dates(p.dates, ctx.problem):
            code = ctx.code(staff_id, day)
            if p.kind == "avoid":
                if code in shifts:
                    yield _v(rule, staff_id, (day,), (code or "",), "unwanted shift")
            elif code not in shifts and not ctx.index.must_rest(staff_id, day):
                yield _v(rule, staff_id, (day,), (code or "",), "wish not met")


def _stability(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, StabilityParams)
    baseline = {(c.staff_id, c.date): c.shift_code for c in ctx.problem.model.baseline}
    staff = resolve_staff(p.staff, ctx.problem)
    days = set(resolve_dates(p.dates, ctx.problem))
    changed: dict[str, list[date]] = defaultdict(list)
    for (staff_id, day), code in sorted(baseline.items()):
        if staff_id in staff and day in days and ctx.roster.get((staff_id, day)) != code:
            changed[staff_id].append(day)
            yield _v(rule, staff_id, (day,), (code,), f"changed from {code}", p.cell_weight)
    if p.person_weight:
        for staff_id, changed_days in sorted(changed.items()):
            yield _v(
                rule,
                staff_id,
                (changed_days[0], changed_days[-1]),
                (),
                "person affected by changes",
                p.person_weight,
            )


def _pattern_occurrence(
    ctx: _Context, rule: RuleInstance, p: TemplateParams
) -> Iterator[Violation]:
    assert isinstance(p, PatternOccurrenceParams)
    if p.dates.monthly_nth_weekdays:
        monthly_only = DateSelector(monthly_nth_weekdays=p.dates.monthly_nth_weekdays)
        if not resolve_dates(monthly_only, ctx.problem):
            return
    axis = ctx.dates if p.window == "horizon" else ctx.index.ext_dates
    steps = [resolve_shifts(step, ctx.problem) for step in p.steps]
    selected_codes = tuple(sorted(set().union(*steps)))
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for days, full in _windows(p.window, axis, p.window_days):
            if not full or days[-1] < ctx.start:
                continue
            if not all(ctx.index.is_employed(staff_id, day) for day in days):
                continue
            if not all(
                day >= ctx.start or ctx.index.tail_code(staff_id, day) is not None for day in days
            ):
                continue
            occurrences = 0
            for i, start in enumerate(days):
                if i + len(steps) > len(days):
                    break
                if not date_matches(p.dates, start, ctx.problem.horizon):
                    continue
                if all(
                    ctx.code(staff_id, days[i + k]) in choices for k, choices in enumerate(steps)
                ):
                    occurrences += 1
            if occurrences < p.min_occurrences:
                shortfall = p.min_occurrences - occurrences
                yield _v(
                    rule,
                    staff_id,
                    (days[0], days[-1]),
                    selected_codes,
                    f"pattern occurs {occurrences} times, at least {p.min_occurrences} required",
                    shortfall,
                )


_TEMPLATE_CHECKS: dict[
    str, Callable[[_Context, RuleInstance, TemplateParams], Iterator[Violation]]
] = {
    "T02": _coverage,
    "T03": _eligibility,
    "T04": _availability,
    "T05": _transition,
    "T06": _counter,
    "T07": _run_length,
    "T08": _pairing,
    "T09": _workload,
    "T10": _fairness,
    "T11": _preference,
    "T12": _stability,
    "T13": _pattern_occurrence,
}
