"""Precomputed lookups over a validated problem."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from nsched_engine.problem.models import ShiftType, Staff
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import horizon_dates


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
    _day_of: dict[date, int]

    @classmethod
    def build(cls, problem: ValidatedProblem) -> ProblemIndex:
        dates = horizon_dates(problem.horizon)
        tail = {(c.staff_id, c.date): c.shift_code for c in problem.model.history.tail}
        start = problem.horizon.start
        earliest = min((d for _, d in tail), default=start)
        history = tuple(earliest + timedelta(days=i) for i in range((start - earliest).days))
        return cls(
            problem=problem,
            dates=dates,
            history_dates=history,
            shifts={s.code: s for s in problem.shift_types},
            staff={s.id: s for s in problem.staff},
            tail=tail,
            _day_of={d: i for i, d in enumerate(dates)},
        )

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
