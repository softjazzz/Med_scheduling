"""Precomputed lookups over a validated problem."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from nsched_engine.problem.models import ShiftType, Staff
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import horizon_dates


@dataclass(frozen=True)
class ProblemIndex:
    problem: ValidatedProblem
    dates: tuple[date, ...]
    shifts: dict[str, ShiftType]
    staff: dict[str, Staff]
    _day_of: dict[date, int]

    @classmethod
    def build(cls, problem: ValidatedProblem) -> ProblemIndex:
        dates = horizon_dates(problem.horizon)
        return cls(
            problem=problem,
            dates=dates,
            shifts={s.code: s for s in problem.shift_types},
            staff={s.id: s for s in problem.staff},
            _day_of={d: i for i, d in enumerate(dates)},
        )

    def day(self, when: date) -> int:
        """Zero-based position of ``when`` in the horizon."""
        return self._day_of[when]

    @property
    def work_codes(self) -> frozenset[str]:
        return frozenset(c for c, s in self.shifts.items() if s.state == "work")

    @property
    def rest_like_codes(self) -> frozenset[str]:
        return frozenset(c for c, s in self.shifts.items() if s.state != "work")

    def counts_as_work_day(self, code: str) -> bool:
        shift = self.shifts[code]
        if shift.counts_as_work_day is not None:
            return shift.counts_as_work_day
        return shift.state == "work"

    def counts_as_rest_day(self, code: str) -> bool:
        shift = self.shifts[code]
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
