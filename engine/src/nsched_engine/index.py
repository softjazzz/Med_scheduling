"""Precomputed lookups over a validated problem."""

from __future__ import annotations

from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from nsched_engine.problem.models import (
    ExternalPublishedNight,
    OncallAssignment,
    Segment,
    ShiftType,
    Staff,
    WardConfig,
)
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import horizon_dates


def shift_bounds(segments: Sequence[Segment], day: date) -> tuple[datetime, datetime]:
    """Return (earliest_start, latest_end) across all segments of a shift on ``day``."""
    base = datetime.combine(day, time(0, 0))
    starts: list[datetime] = []
    ends: list[datetime] = []
    for seg in segments:
        begin_m, end_m = seg.absolute_minutes()
        starts.append(base + timedelta(minutes=begin_m))
        ends.append(base + timedelta(minutes=end_m))
    return min(starts), max(ends)


def matches_external_night(
    rec: ExternalPublishedNight,
    selected_codes: AbstractSet[str],
    index: ProblemIndex,
) -> bool:
    """Unified matching predicate for external published nights (including cross-ward codes
    and frozen historical night records whose shift code was later mutated to non-night)."""
    if rec.shift_code in selected_codes:
        return True
    if not rec.segments:
        return False
    cur = index.shifts.get(rec.shift_code)
    return cur is None or "night" not in cur.tags


@dataclass(frozen=True)
class ProblemIndex:
    """Lookups over the horizon and the extended (history + horizon) date axis.

    Extended-axis positions run from ``-offset`` (earliest history day) to
    ``len(dates) - 1``; position 0 is the first horizon day.
    """

    problem: ValidatedProblem
    dates: tuple[date, ...]
    history_dates: tuple[date, ...]
    shifts: dict[str, ShiftType]
    staff: dict[str, Staff]
    tail: dict[tuple[str, date], str]
    oncall_tail: dict[tuple[str, date], tuple[OncallAssignment, ...]]
    _effective_external_nights: tuple[ExternalPublishedNight, ...]
    _external_nights_by_staff: dict[str, tuple[ExternalPublishedNight, ...]]
    _day_of: dict[date, int]
    wards: dict[str, WardConfig]
    ward_ids: tuple[str, ...]
    _allowed_wards_by_staff: dict[str, tuple[str, ...]]

    @classmethod
    def build(cls, problem: ValidatedProblem) -> ProblemIndex:
        dates = horizon_dates(problem.horizon)
        tail = {(c.staff_id, c.date): c.shift_code for c in problem.model.history.tail}
        oc_by_cell: dict[tuple[str, date], list[OncallAssignment]] = {}
        for oc in problem.model.history.oncall_tail:
            oc_by_cell.setdefault((oc.staff_id, oc.date), []).append(oc)
        oncall_tail = {k: tuple(v) for k, v in oc_by_cell.items()}
        replaced = problem.model.history.replaced_assignment_ids
        eff_ext = tuple(
            sorted(
                (
                    rec
                    for rec in problem.model.history.external_published_nights
                    if rec.assignment_id not in replaced
                ),
                key=lambda r: (r.staff_id, r.date, r.assignment_id),
            )
        )
        ext_by_staff_list: dict[str, list[ExternalPublishedNight]] = {}
        for rec in eff_ext:
            ext_by_staff_list.setdefault(rec.staff_id, []).append(rec)
        ext_by_staff = {k: tuple(v) for k, v in ext_by_staff_list.items()}
        start = problem.horizon.start
        earliest = min((*(d for _, d in tail), *(d for _, d in oncall_tail)), default=start)
        history = tuple(earliest + timedelta(days=i) for i in range((start - earliest).days))
        wards = {w.id: w for w in problem.model.wards}
        ward_ids = tuple(w.id for w in problem.model.wards)
        allowed_wards: dict[str, tuple[str, ...]] = {}
        for member in problem.staff:
            ws = set(member.support_ward_ids)
            if member.home_ward_id is not None:
                ws.add(member.home_ward_id)
            allowed_wards[member.id] = tuple(sorted(ws))
        return cls(
            problem=problem,
            dates=dates,
            history_dates=history,
            shifts={s.code: s for s in problem.shift_types},
            staff={s.id: s for s in problem.staff},
            tail=tail,
            oncall_tail=oncall_tail,
            _effective_external_nights=eff_ext,
            _external_nights_by_staff=ext_by_staff,
            _day_of={d: i for i, d in enumerate(dates)},
            wards=wards,
            ward_ids=ward_ids,
            _allowed_wards_by_staff=allowed_wards,
        )

    @property
    def is_multi_ward(self) -> bool:
        return bool(self.ward_ids)

    def allowed_wards(self, staff_id: str) -> tuple[str, ...]:
        return self._allowed_wards_by_staff.get(staff_id, ())

    def day(self, when: date) -> int:
        """Zero-based position of ``when`` in the horizon."""
        return self._day_of[when]

    @property
    def offset(self) -> int:
        """Number of history days before the horizon on the extended axis."""
        return len(self.history_dates)

    @property
    def ext_dates(self) -> tuple[date, ...]:
        return self.history_dates + self.dates

    def ext_date(self, position: int) -> date:
        """Date at an extended-axis position (negative = history)."""
        return self.ext_dates[position + self.offset]

    def tail_code(self, staff_id: str, when: date) -> str | None:
        return self.tail.get((staff_id, when))

    def oncall_tail_for(self, staff_id: str, when: date) -> tuple[OncallAssignment, ...]:
        return self.oncall_tail.get((staff_id, when), ())

    def effective_external_nights(self) -> tuple[ExternalPublishedNight, ...]:
        return self._effective_external_nights

    def external_nights_for_staff(self, staff_id: str) -> tuple[ExternalPublishedNight, ...]:
        return self._external_nights_by_staff.get(staff_id, ())

    @property
    def primary_codes(self) -> frozenset[str]:
        return frozenset(c for c, s in self.shifts.items() if s.slot == "primary")

    @property
    def oncall_codes(self) -> frozenset[str]:
        return frozenset(c for c, s in self.shifts.items() if s.slot != "primary")

    @property
    def oncall_only_codes(self) -> frozenset[str]:
        return frozenset(c for c, s in self.shifts.items() if s.state == "oncall_only")

    @property
    def work_codes(self) -> frozenset[str]:
        return frozenset(
            c for c, s in self.shifts.items() if s.slot == "primary" and s.state == "work"
        )

    @property
    def rest_like_codes(self) -> frozenset[str]:
        return frozenset(
            c for c, s in self.shifts.items() if s.slot == "primary" and s.state != "work"
        )

    def counts_as_work_day(self, code: str) -> bool:
        shift = self.shifts[code]
        if shift.state == "oncall_only" or shift.slot != "primary":
            return False
        if shift.counts_as_work_day is not None:
            return shift.counts_as_work_day
        return shift.state == "work"

    def counts_as_rest_day(self, code: str) -> bool:
        shift = self.shifts[code]
        if shift.state == "oncall_only" or shift.slot != "primary":
            return False
        if shift.counts_as_rest_day is not None:
            return shift.counts_as_rest_day
        return shift.state == "rest"

    def is_employed(self, staff_id: str, when: date) -> bool:
        member = self.staff[staff_id]
        if member.employment_start is not None and when < member.employment_start:
            return False
        return member.employment_end is None or when <= member.employment_end

    def is_long_absent(self, staff_id: str, when: date) -> bool:
        return any(r.contains(when) for r in self.staff[staff_id].long_absences)

    def must_rest(self, staff_id: str, when: date) -> bool:
        """Structural rule: outside employment or during long absence only rest/leave."""
        return not self.is_employed(staff_id, when) or self.is_long_absent(staff_id, when)

    def can_work_all_horizon(self, staff_id: str) -> bool:
        return not any(self.must_rest(staff_id, d) for d in self.dates)

    def blocked(self, staff_id: str, when: date) -> bool:
        """Must-rest, or a history day without a recorded shift (treated as unknown)."""
        if when < self.problem.horizon.start and (staff_id, when) not in self.tail:
            return True
        return self.must_rest(staff_id, when)

    def prorated_target(self, staff_id: str, target_minutes: int | None) -> int:
        """T09 target (constraint model 3.4): explicit or the person's own, pro-rated."""
        raw = target_minutes
        if raw is None:
            value = self.staff[staff_id].params["target_minutes"]
            assert isinstance(value, int)
            raw = value
        n = len(self.dates)
        available = sum(1 for d in self.dates if not self.must_rest(staff_id, d))
        return (2 * raw * available + n) // (2 * n)
