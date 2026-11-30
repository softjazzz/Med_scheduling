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

from nsched_engine.index import ProblemIndex, matches_external_night, shift_bounds
from nsched_engine.problem.models import (
    MINUTES_PER_DAY,
    DateSelector,
    OncallAssignment,
    RuleInstance,
    Segment,
    ShiftType,
    StaffSelector,
)
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import (
    date_matches,
    resolve_coverage_shifts,
    resolve_dates,
    resolve_shifts,
    resolve_staff,
)
from nsched_engine.templates.params import (
    AvailabilityParams,
    CounterParams,
    CoverageParams,
    DepartmentBalanceParams,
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
    TransitionMinShiftInterval,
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
    ward_assignments: Mapping[tuple[str, date], str] | None = None,
) -> Evaluation:
    ctx = _Context.build(problem, roster, oncall_assignments, ward_assignments)
    violations: list[Violation] = []
    violations.extend(_daily_state(ctx))
    violations.extend(_structural(ctx))
    if ctx.is_multi_ward:
        violations.extend(_multi_ward(ctx))
    violations.extend(_fixed(ctx))
    if oncall_assignments or ctx.index.oncall_codes or ctx.index.oncall_only_codes:
        violations.extend(_route_a(ctx))
    if (
        ctx.problem.model.enforce_segment_overlap
        or oncall_assignments
        or ctx.index.oncall_codes
        or ctx.index.oncall_only_codes
        or ctx.index.oncall_tail
    ):
        violations.extend(_timeline_overlap(ctx))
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
    ward_assignments: Mapping[tuple[str, date], str] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        problem: ValidatedProblem,
        roster: Roster,
        oncall: Sequence[OncallAssignment] = (),
        ward_assignments: Mapping[tuple[str, date], str] | None = None,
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
            dict(ward_assignments) if ward_assignments is not None else {},
        )

    @property
    def is_multi_ward(self) -> bool:
        return self.index.is_multi_ward

    def service_ward(self, staff_id: str, day: date) -> str | None:
        return self.ward_assignments.get((staff_id, day))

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

    def has_shift(self, staff_id: str, day: date, code: str) -> bool:
        if self.code(staff_id, day) == code:
            return True
        if day < self.start:
            shift = self.index.shifts.get(code)
            if shift is None:
                return False
            return any(
                a.shift_code == code and a.slot == shift.slot
                for a in self.index.oncall_tail_for(staff_id, day)
            )
        return any(a.shift_code == code for a in self.oncall_by_cell.get((staff_id, day), ()))

    def matching_codes(self, staff_id: str, day: date, codes: frozenset[str]) -> list[str]:
        """All assigned shift codes (primary + on-call, including history) matching ``codes``."""
        found: list[str] = []
        pcode = self.code(staff_id, day)
        if pcode is not None and pcode in codes:
            found.append(pcode)
        if day < self.start:
            for oc in self.index.oncall_tail_for(staff_id, day):
                if oc.shift_code in codes:
                    oshift = self.index.shifts.get(oc.shift_code)
                    if oshift is not None and oshift.slot == oc.slot:
                        found.append(oc.shift_code)
        else:
            for oc in self.oncall_by_cell.get((staff_id, day), ()):
                if oc.shift_code in codes:
                    found.append(oc.shift_code)
        return found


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


def _multi_ward(ctx: _Context) -> Iterator[Violation]:
    for staff_id in sorted(ctx.index.staff):
        allowed = set(ctx.index.allowed_wards(staff_id))
        for day in ctx.dates:
            shift = ctx.shift(staff_id, day)
            is_prim_work = shift is not None and shift.slot == "primary" and shift.state == "work"
            assigned_ward = ctx.service_ward(staff_id, day)
            if is_prim_work:
                assert shift is not None
                if assigned_ward is None:
                    yield Violation(
                        "multi_ward.missing_ward",
                        "structural",
                        staff_id,
                        (day,),
                        (shift.code,),
                        "work shift missing service ward assignment",
                    )
                elif assigned_ward not in allowed:
                    yield Violation(
                        "multi_ward.unauthorized_ward",
                        "structural",
                        staff_id,
                        (day,),
                        (shift.code,),
                        f"staff {staff_id} is not authorized for ward {assigned_ward}",
                    )
                elif shift.ward_id is not None and assigned_ward != shift.ward_id:
                    yield Violation(
                        "multi_ward.shift_ward_mismatch",
                        "structural",
                        staff_id,
                        (day,),
                        (shift.code,),
                        f"shift {shift.code} belongs to ward {shift.ward_id}, not {assigned_ward}",
                    )
            elif assigned_ward is not None and assigned_ward not in allowed:
                yield Violation(
                    "multi_ward.unauthorized_ward",
                    "structural",
                    staff_id,
                    (day,),
                    (shift.code if shift is not None else "",),
                    f"staff {staff_id} is not authorized for ward {assigned_ward}",
                )
            home_w = ctx.index.staff[staff_id].home_ward_id
            for oc in ctx.oncall_by_cell.get((staff_id, day), ()):
                oc_shift = ctx.index.shifts.get(oc.shift_code)
                if (
                    oc_shift is not None
                    and oc_shift.ward_id is not None
                    and oc_shift.ward_id != home_w
                ):
                    yield Violation(
                        "multi_ward.shift_ward_mismatch",
                        "structural",
                        staff_id,
                        (day,),
                        (oc_shift.code,),
                        (
                            f"on-call shift {oc_shift.code} belongs to ward"
                            f" {oc_shift.ward_id}, not {home_w}"
                        ),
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
            continue
        if ctx.is_multi_ward:
            shift = ctx.index.shifts.get(cell.shift_code)
            if shift is not None and shift.slot == "primary" and shift.state == "work":
                expected_ward = cell.ward_id or ctx.index.staff[cell.staff_id].home_ward_id
                actual_ward = ctx.service_ward(cell.staff_id, cell.date)
                if actual_ward != expected_ward:
                    yield Violation(
                        "fixed",
                        "structural",
                        cell.staff_id,
                        (cell.date,),
                        (actual or "",),
                        f"{cell.reason} cell must serve ward {expected_ward}, got {actual_ward}",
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
        for day in ctx.dates:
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


def _timeline_overlap(ctx: _Context) -> Iterator[Violation]:
    """Independent full-timeline segment overlap check (day_delta 0..2 + history tail)."""
    for staff_id in sorted(ctx.index.staff):
        items: list[tuple[date, str, bool, bool, list[tuple[datetime, datetime]]]] = []
        # History tail (start-2, start-1)
        for hist_offset in (2, 1):
            hday = ctx.start - timedelta(days=hist_offset)
            tcode = ctx.index.tail_code(staff_id, hday)
            if tcode is not None:
                tshift = ctx.index.shifts.get(tcode)
                if tshift is not None and tshift.slot == "primary" and tshift.state == "work":
                    items.append((hday, tcode, True, False, list(_segment_bounds(tshift, hday))))
            for oc in ctx.index.oncall_tail_for(staff_id, hday):
                oc_segs: Sequence[Segment] = oc.segments
                if not oc_segs:
                    oshift = ctx.index.shifts.get(oc.shift_code)
                    if oshift is not None and oshift.slot == oc.slot:
                        oc_segs = oshift.segments
                if oc_segs:
                    items.append(
                        (
                            hday,
                            oc.shift_code,
                            False,
                            False,
                            list(_segments_bounds(oc_segs, hday)),
                        )
                    )
        # Horizon
        for day in ctx.dates:
            pcode = ctx.roster.get((staff_id, day))
            pshift = ctx.index.shifts.get(pcode) if pcode is not None else None
            if pshift is not None and pshift.slot == "primary" and pshift.state == "work":
                items.append((day, pshift.code, True, True, list(_segment_bounds(pshift, day))))
            for oc in ctx.oncall_by_cell.get((staff_id, day), ()):
                oc_segs: Sequence[Segment] = oc.segments
                if not oc_segs:
                    oshift = ctx.index.shifts.get(oc.shift_code)
                    if oshift is not None and oshift.slot == oc.slot:
                        oc_segs = oshift.segments
                if oc_segs:
                    items.append(
                        (day, oc.shift_code, False, True, list(_segments_bounds(oc_segs, day)))
                    )
        for idx_a, (da, ca, pa, in_ha, segs_a) in enumerate(items):
            for db, cb, pb, in_hb, segs_b in items[idx_a + 1 :]:
                if not in_ha and not in_hb:
                    continue
                if (db - da).days > 2:
                    break
                if da == db and pa and pb:
                    continue
                if any(ba < eb and bb < ea for ba, ea in segs_a for bb, eb in segs_b):
                    yield Violation(
                        "route_a.overlap",
                        "structural",
                        staff_id,
                        (da,) if da == db else (da, db),
                        (ca, cb),
                        "shift segments overlap",
                    )


def _coverage(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, CoverageParams)
    staff = [
        s for s in resolve_staff(p.staff, ctx.problem) if ctx.index.staff[s].counts_for_coverage
    ]
    shifts = resolve_coverage_shifts(p.shifts, ctx.problem)
    codes = tuple(sorted(shifts))
    work_codes = ctx.index.work_codes
    multi_slot = len({ctx.index.shifts[c].slot for c in shifts}) > 1
    for day in resolve_dates(p.dates, ctx.problem):
        if p.ward_id is None:
            if not multi_slot:
                count = sum(1 for s in staff if ctx.code(s, day) in shifts)
                if ctx.oncall_by_cell:
                    count += sum(
                        1
                        for s in staff
                        for a in ctx.oncall_by_cell.get((s, day), ())
                        if a.shift_code in shifts
                    )
            else:
                count = sum(
                    1
                    for s in staff
                    if (ctx.code(s, day) in shifts)
                    or any(a.shift_code in shifts for a in ctx.oncall_by_cell.get((s, day), ()))
                )
        else:
            if not multi_slot:
                count = sum(
                    1
                    for s in staff
                    if (code := ctx.code(s, day)) in shifts
                    and code in work_codes
                    and ctx.service_ward(s, day) == p.ward_id
                )
                if ctx.oncall_by_cell:
                    count += sum(
                        1
                        for s in staff
                        if ctx.index.staff[s].home_ward_id == p.ward_id
                        for a in ctx.oncall_by_cell.get((s, day), ())
                        if a.shift_code in shifts
                    )
            else:
                count = sum(
                    1
                    for s in staff
                    if (
                        (code := ctx.code(s, day)) in shifts
                        and code in work_codes
                        and ctx.service_ward(s, day) == p.ward_id
                    )
                    or (
                        ctx.index.staff[s].home_ward_id == p.ward_id
                        and any(
                            a.shift_code in shifts for a in ctx.oncall_by_cell.get((s, day), ())
                        )
                    )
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
            if p.ranges is not None and not any(r.contains(day) for r in p.ranges):
                continue
            shift = ctx.shift(staff_id, day)
            if shift is not None:
                if p.mode == "deny":
                    bad = shift.code in shifts
                else:
                    bad = shift.state == "work" and shift.code not in shifts
                if bad:
                    yield _v(
                        rule,
                        staff_id,
                        (day,),
                        (shift.code,),
                        f"{shift.code} is not allowed ({p.mode})",
                    )
            for oc in ctx.oncall_by_cell.get((staff_id, day), ()):
                oc_shift = ctx.index.shifts.get(oc.shift_code)
                if oc_shift is None:
                    continue
                bad_oc = (
                    oc_shift.code in shifts if p.mode == "deny" else oc_shift.code not in shifts
                )
                if bad_oc:
                    yield _v(
                        rule,
                        staff_id,
                        (day,),
                        (oc_shift.code,),
                        f"{oc_shift.code} is not allowed ({p.mode})",
                    )


def _availability(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(p, AvailabilityParams)
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for day in ctx.dates:
            if not any(r.contains(day) for r in p.ranges):
                continue
            if ctx.is_work(staff_id, day):
                yield _v(
                    rule,
                    staff_id,
                    (day,),
                    (ctx.code(staff_id, day) or "",),
                    f"works during {p.kind}",
                )
            for oc in ctx.oncall_by_cell.get((staff_id, day), ()):
                yield _v(
                    rule,
                    staff_id,
                    (day,),
                    (oc.shift_code,),
                    f"works on-call during {p.kind}",
                )


def _transition(ctx: _Context, rule: RuleInstance, p: TemplateParams) -> Iterator[Violation]:
    assert isinstance(
        p, TransitionForbid | TransitionMinRest | TransitionSequence | TransitionMinShiftInterval
    )
    staff = sorted(resolve_staff(p.staff, ctx.problem))
    ext = ctx.index.ext_dates
    pairs = [(a, b) for a, b in zip(ext, ext[1:], strict=False) if b >= ctx.start]
    if isinstance(p, TransitionForbid):
        before = resolve_shifts(p.from_shifts, ctx.problem)
        after = resolve_shifts(p.to_shifts, ctx.problem)
        for staff_id in staff:
            for day, nxt in pairs:
                a_codes = ctx.matching_codes(staff_id, day, before)
                b_codes = ctx.matching_codes(staff_id, nxt, after)
                excess = len(a_codes) + len(b_codes) - 1
                if a_codes and b_codes and excess > 0:
                    yield _v(
                        rule,
                        staff_id,
                        (day, nxt),
                        (a_codes[0], b_codes[0]),
                        f"{a_codes[0]} followed by {b_codes[0]} is forbidden",
                        excess,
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
    elif isinstance(p, TransitionMinShiftInterval):
        yield from _transition_min_shift_interval(ctx, rule, p, staff)
    else:
        steps = [resolve_shifts(step, ctx.problem) for step in p.steps]
        for staff_id in staff:
            for i, day in enumerate(ext):
                trigger_codes = ctx.matching_codes(staff_id, day, steps[0])
                if not trigger_codes:
                    continue
                for k in range(1, len(steps)):
                    if i + k >= len(ext):
                        break
                    later = ext[i + k]
                    if later < ctx.start:
                        continue
                    later_codes = ctx.matching_codes(staff_id, later, steps[k])
                    shortfall = len(trigger_codes) - len(later_codes)
                    if shortfall > 0:
                        code = ctx.code(staff_id, later)
                        yield _v(
                            rule,
                            staff_id,
                            (day, later),
                            (code or "",),
                            f"step {k + 1} of the sequence is not satisfied",
                            shortfall,
                        )


def _transition_min_shift_interval(
    ctx: _Context,
    rule: RuleInstance,
    p: TransitionMinShiftInterval,
    staff: list[str],
) -> Iterator[Violation]:
    limit = timedelta(hours=p.min_interval_hours)
    night_codes = resolve_shifts(p.shifts, ctx.problem)
    raw_ext_keys = {
        (rec.staff_id, rec.date, rec.slot)
        for rec in ctx.problem.model.history.external_published_nights
    }
    for staff_id in staff:
        horizon_items: list[tuple[date, str, datetime, datetime]] = []
        for day in ctx.dates:
            pcode = ctx.code(staff_id, day)
            if pcode in night_codes and pcode is not None:
                pshift = ctx.index.shifts[pcode]
                if pshift.segments:
                    s_dt, e_dt = shift_bounds(pshift.segments, day)
                    horizon_items.append((day, pcode, s_dt, e_dt))
            for oc in ctx.oncall_by_cell.get((staff_id, day), ()):
                if oc.shift_code in night_codes:
                    oc_segs: Sequence[Segment] = oc.segments
                    if not oc_segs:
                        oshift = ctx.index.shifts.get(oc.shift_code)
                        if oshift is not None and oshift.slot == oc.slot:
                            oc_segs = oshift.segments
                    if oc_segs:
                        s_dt, e_dt = shift_bounds(oc_segs, day)
                        horizon_items.append((day, oc.shift_code, s_dt, e_dt))

        ext_items: list[tuple[date, str, datetime, datetime]] = []
        for rec in ctx.index.external_nights_for_staff(staff_id):
            if not matches_external_night(rec, night_codes, ctx.index):
                continue
            segs = rec.segments or ctx.index.shifts[rec.shift_code].segments
            if segs:
                s_dt, e_dt = shift_bounds(segs, rec.date)
                ext_items.append((rec.date, rec.shift_code, s_dt, e_dt))
        for hday in ctx.index.history_dates:
            tcode = ctx.index.tail_code(staff_id, hday)
            if (
                tcode in night_codes
                and tcode is not None
                and (staff_id, hday, "primary") not in raw_ext_keys
            ):
                segs = ctx.index.shifts[tcode].segments
                if segs:
                    s_dt, e_dt = shift_bounds(segs, hday)
                    ext_items.append((hday, tcode, s_dt, e_dt))

        def _check_pair(
            sid: str,
            a: tuple[date, str, datetime, datetime],
            b: tuple[date, str, datetime, datetime],
        ) -> Violation | None:
            da, ca, sa, ea = a
            db, cb, sb, eb = b
            if sa <= sb:
                gap = sb - ea
                span = (da,) if da == db else (da, db)
                codes = (ca, cb)
            else:
                gap = sa - eb
                span = (db,) if da == db else (db, da)
                codes = (cb, ca)
            if gap < limit:
                hours = gap.total_seconds() / 3600
                return _v(
                    rule,
                    sid,
                    span,
                    codes,
                    f"only {hours:.2f}h between shifts, {p.min_interval_hours}h required",
                )
            return None

        for idx_a, item_a in enumerate(horizon_items):
            for item_b in horizon_items[idx_a + 1 :]:
                viol = _check_pair(staff_id, item_a, item_b)
                if viol is not None:
                    yield viol
            for item_ext in ext_items:
                viol = _check_pair(staff_id, item_a, item_ext)
                if viol is not None:
                    yield viol


def _segments_bounds(segments: Sequence[Segment], day: date) -> Iterator[tuple[datetime, datetime]]:
    for seg in segments:
        base = day + timedelta(days=seg.day_offset)
        start = datetime.combine(base, seg.start)
        end = datetime.combine(base, seg.end)
        if end <= start:
            end += timedelta(days=1)
        yield start, end


def _segment_bounds(shift: ShiftType, day: date) -> Iterator[tuple[datetime, datetime]]:
    yield from _segments_bounds(shift.segments, day)


def _latest_end(shift: ShiftType, day: date) -> datetime:
    return max(end for _, end in _segment_bounds(shift, day))


def _earliest_start(shift: ShiftType, day: date) -> datetime:
    return min(start for start, _ in _segment_bounds(shift, day))


def _windows(
    kind: str, dates: tuple[date, ...], size: int | None
) -> Iterator[tuple[tuple[date, ...], bool]]:
    """Yield (days, is_full) for each window of the given kind over ``dates``."""
    if kind == "day":
        for day in dates:
            yield (day,), True
    elif kind == "horizon":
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

    def day_amount(staff_id: str, day: date) -> int:
        total = amount(ctx.code(staff_id, day))
        if p.basis == "shifts":
            if day < ctx.start:
                total += sum(
                    1
                    for a in ctx.index.oncall_tail_for(staff_id, day)
                    if a.shift_code in selected
                    and (s := ctx.index.shifts.get(a.shift_code)) is not None
                    and s.slot == a.slot
                )
            else:
                total += sum(
                    1
                    for a in ctx.oncall_by_cell.get((staff_id, day), ())
                    if a.shift_code in selected
                )
        return total

    unit = "minutes" if p.basis == "minutes" else "count"

    if p.include_external_published_nights:
        months: dict[tuple[int, int], list[date]] = defaultdict(list)
        for day in ctx.dates:
            months[(day.year, day.month)].append(day)
        for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
            ext_records = ctx.index.external_nights_for_staff(staff_id)
            for (year, month), month_days in sorted(months.items()):
                ext_count = sum(
                    1
                    for rec in ext_records
                    if rec.date.year == year
                    and rec.date.month == month
                    and matches_external_night(rec, selected, ctx.index)
                )
                employed = [d for d in month_days if ctx.index.is_employed(staff_id, d)]
                total = ext_count + sum(day_amount(staff_id, d) for d in employed)
                span = (month_days[0], month_days[-1])
                if p.max is not None and total > p.max:
                    yield _v(
                        rule,
                        staff_id,
                        span,
                        (),
                        f"{unit} {total} exceeds {p.max}",
                        total - p.max,
                    )
                full_month = len(month_days) == calendar.monthrange(year, month)[1]
                if (
                    p.min is not None
                    and full_month
                    and len(employed) == len(month_days)
                    and total < p.min
                ):
                    yield _v(
                        rule,
                        staff_id,
                        span,
                        (),
                        f"{unit} {total} below {p.min}",
                        p.min - total,
                    )
        return

    axis = ctx.dates if p.window in ("horizon", "day") else ctx.index.ext_dates
    for staff_id in sorted(resolve_staff(p.staff, ctx.problem)):
        for days, full in _windows(p.window, axis, p.window_days):
            if days[-1] < ctx.start:
                continue  # entirely in history
            employed = [d for d in days if ctx.index.is_employed(staff_id, d)]
            count = sum(day_amount(staff_id, d) for d in employed)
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
    work_codes = ctx.index.work_codes
    if p.mode == "mentor":
        target_wards = (p.ward_id,) if p.ward_id is not None else ctx.index.ward_ids
        if p.max_mentees_per_mentor is not None:
            cap = p.max_mentees_per_mentor
            group_a_set = set(group_a)
            mentors_pool = [m for m in group_b if m not in group_a_set]
            for day in days:
                for code in sorted(shifts):
                    if ctx.is_multi_ward and code in work_codes:
                        for ward_id in target_wards:
                            mentee_cnt = sum(
                                1
                                for a in group_a
                                if ctx.code(a, day) == code and ctx.service_ward(a, day) == ward_id
                            )
                            mentor_cnt = sum(
                                1
                                for m in mentors_pool
                                if ctx.code(m, day) == code and ctx.service_ward(m, day) == ward_id
                            )
                            excess = mentee_cnt - cap * mentor_cnt
                            if excess > 0:
                                yield _v(
                                    rule,
                                    None,
                                    (day,),
                                    (code,),
                                    f"ward {ward_id}: {mentee_cnt} mentees exceed "
                                    f"{cap} * {mentor_cnt} mentors",
                                    excess,
                                )
                        continue
                    mentee_cnt = sum(1 for a in group_a if ctx.has_shift(a, day, code))
                    mentor_cnt = sum(1 for m in mentors_pool if ctx.has_shift(m, day, code))
                    excess = mentee_cnt - cap * mentor_cnt
                    if excess > 0:
                        yield _v(
                            rule,
                            None,
                            (day,),
                            (code,),
                            f"{mentee_cnt} mentees exceed {cap} * {mentor_cnt} mentors",
                            excess,
                        )
            return
        for mentee in group_a:
            for day in days:
                for code in sorted(shifts):
                    if ctx.is_multi_ward and code in work_codes:
                        if ctx.code(mentee, day) == code:
                            ward_id = ctx.service_ward(mentee, day)
                            if (
                                ward_id is not None
                                and (p.ward_id is None or ward_id == p.ward_id)
                                and not any(
                                    ctx.code(m, day) == code and ctx.service_ward(m, day) == ward_id
                                    for m in group_b
                                    if m != mentee
                                )
                            ):
                                yield _v(
                                    rule,
                                    mentee,
                                    (day,),
                                    (code,),
                                    f"no mentor on the same shift in ward {ward_id}",
                                )
                        continue
                    if ctx.has_shift(mentee, day, code) and not any(
                        ctx.has_shift(m, day, code) for m in group_b if m != mentee
                    ):
                        yield _v(rule, mentee, (day,), (code,), "no mentor on the same shift")
        return
    pairs = sorted({(min(a, b), max(a, b)) for a in group_a for b in group_b if a != b})
    for a, b in pairs:
        for day in days:
            if p.mode == "apart":
                for code in sorted(shifts):
                    if ctx.has_shift(a, day, code) and ctx.has_shift(b, day, code):
                        yield _v(rule, a, (day,), (code,), f"{a} and {b} share {code}")
            else:
                for code in sorted(shifts):
                    if ctx.is_multi_ward and code in work_codes:
                        for ward_id in ctx.index.ward_ids:
                            a_on = ctx.code(a, day) == code and ctx.service_ward(a, day) == ward_id
                            b_on = ctx.code(b, day) == code and ctx.service_ward(b, day) == ward_id
                            if a_on != b_on:
                                yield _v(
                                    rule,
                                    a,
                                    (day,),
                                    (code,),
                                    f"{a} and {b} differ on {code} in ward {ward_id}",
                                )
                        continue
                    if ctx.has_shift(a, day, code) != ctx.has_shift(b, day, code):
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


def _department_balance(
    ctx: _Context, rule: RuleInstance, p: TemplateParams
) -> Iterator[Violation]:
    assert isinstance(p, DepartmentBalanceParams)
    wards = tuple(p.ward_ids) if p.ward_ids else ctx.index.ward_ids
    if len(wards) < 2:
        return
    c_sel = resolve_shifts(p.shifts, ctx.problem) & ctx.index.work_codes
    if not c_sel:
        return
    days = resolve_dates(p.dates, ctx.problem)
    if not days:
        return
    cov_staff = [s.id for s in ctx.problem.staff if s.counts_for_coverage]
    empty_staff_selector = StaffSelector()

    # Independent computation of default baseline demand R_{w, d} (AC-02 6-condition predicate)
    t02_rules_info: list[tuple[str, int, frozenset[date]]] = []
    for r in ctx.problem.rules:
        if r.template != "T02" or r.priority != "hard":
            continue
        rp = ctx.problem.params[r.id]
        assert isinstance(rp, CoverageParams)
        if rp.ward_id is None or rp.min is None or rp.staff != empty_staff_selector:
            continue
        r_shifts = resolve_shifts(rp.shifts, ctx.problem)
        if not r_shifts or not (r_shifts <= c_sel):
            continue
        t02_rules_info.append((rp.ward_id, rp.min, frozenset(resolve_dates(rp.dates, ctx.problem))))

    codes_tuple = tuple(sorted(c_sel))
    for day in days:
        surpluses: list[int] = []
        details: list[str] = []
        for ward_id in wards:
            if ward_id in p.ward_targets:
                r_wd = p.ward_targets[ward_id]
            else:
                r_wd = sum(
                    r_min
                    for r_w, r_min, r_days in t02_rules_info
                    if r_w == ward_id and day in r_days
                )
            actual = sum(
                1
                for s in cov_staff
                if ctx.code(s, day) in c_sel and ctx.service_ward(s, day) == ward_id
            )
            delta = actual - r_wd
            surpluses.append(delta)
            details.append(f"{ward_id}: actual={actual}, target={r_wd}, surplus={delta:+d}")
        spread = max(surpluses) - min(surpluses)
        excess = spread - p.max_spread
        if excess > 0:
            yield _v(
                rule,
                None,
                (day,),
                codes_tuple,
                f"spread {spread} exceeds {p.max_spread} ({'; '.join(details)})",
                excess,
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
    "T14": _department_balance,
}
