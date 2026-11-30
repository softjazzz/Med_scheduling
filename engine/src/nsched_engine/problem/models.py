"""Engine input models (constraint model, sections 3.1-3.4).

All models are immutable and reject unknown fields, so personal data such as
names cannot slip into the engine (S01 AC-03). Set-like fields serialize as
sorted lists so that fingerprints do not depend on input order (AC-04).
"""

from __future__ import annotations

from datetime import date, time
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer


def _sorted_strs(value: frozenset[str]) -> list[str]:
    return sorted(value)


def _sorted_ints(value: frozenset[int]) -> list[int]:
    return sorted(value)


def _sorted_dates(value: frozenset[date]) -> list[str]:
    return sorted(d.isoformat() for d in value)


StrSet = Annotated[frozenset[str], PlainSerializer(_sorted_strs, return_type=list[str])]
IntSet = Annotated[frozenset[int], PlainSerializer(_sorted_ints, return_type=list[int])]
DateSet = Annotated[frozenset[date], PlainSerializer(_sorted_dates, return_type=list[str])]

ShiftCode = Annotated[str, Field(min_length=1, max_length=16, pattern=r"^\S+$")]
Ident = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
State = Literal["work", "rest", "leave", "oncall_only"]
Slot = Literal["primary", "standby", "oncall_tier2", "oncall_tier3"]
OncallSlot = Literal["standby", "oncall_tier2", "oncall_tier3"]
ONCALL_SLOTS: frozenset[str] = frozenset({"standby", "oncall_tier2", "oncall_tier3"})
Priority = Literal["hard", "dept_balance", "high", "normal", "low"]

MINUTES_PER_DAY = 24 * 60


class EngineModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DateRange(EngineModel):
    """Inclusive date range."""

    start: date
    end: date

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end


class Segment(EngineModel):
    """A working time segment of a shift.

    Starts ``day_offset`` days after the shift date at ``start``. An ``end`` earlier
    than ``start`` crosses midnight. ``end == start`` is invalid (zero length).
    """

    start: time
    end: time
    day_offset: int = Field(default=0, ge=0, le=1)

    def absolute_minutes(self) -> tuple[int, int]:
        """(start, end) in minutes from 00:00 of the shift date."""
        begin = self.day_offset * MINUTES_PER_DAY + self.start.hour * 60 + self.start.minute
        finish = self.day_offset * MINUTES_PER_DAY + self.end.hour * 60 + self.end.minute
        if finish <= begin:
            finish += MINUTES_PER_DAY
        return begin, finish


class ShiftType(EngineModel):
    code: ShiftCode
    display_name: str = Field(min_length=1, max_length=32)
    state: State
    slot: Slot = "primary"
    segments: tuple[Segment, ...] = ()
    paid_minutes: int = Field(default=0, ge=0, le=MINUTES_PER_DAY)
    tags: StrSet = frozenset()
    site: Ident | None = None
    ward_id: Ident | None = None
    counts_as_rest_day: bool | None = None
    counts_as_work_day: bool | None = None
    is_night: bool | None = None


class WardConfig(EngineModel):
    """A ward participating in a multi-ward joint solve."""

    id: Ident
    display_name: str = Field(min_length=1, max_length=64)


class Staff(EngineModel):
    id: Ident
    labels: StrSet = frozenset()
    pools: StrSet = frozenset()
    employment_start: date | None = None
    employment_end: date | None = None
    long_absences: tuple[DateRange, ...] = ()
    params: dict[str, int | float | str] = Field(default_factory=dict)
    counts_for_coverage: bool = True
    home_ward_id: Ident | None = None
    support_ward_ids: StrSet = frozenset()


class Horizon(EngineModel):
    start: date
    end: date
    timezone: str = "Asia/Shanghai"
    holidays: DateSet = frozenset()


class StaffSelector(EngineModel):
    """Criteria intersect; an empty selector selects every staff member."""

    ids: StrSet | None = None
    labels_any: StrSet | None = None
    labels_all: StrSet | None = None
    pools_any: StrSet | None = None
    exclude_ids: StrSet = frozenset()


class ShiftSelector(EngineModel):
    """Criteria intersect; an empty selector selects every shift type."""

    codes: StrSet | None = None
    tags_any: StrSet | None = None
    states: frozenset[State] | None = None
    sites: StrSet | None = None


class MonthlyNthWeekday(EngineModel):
    """One ordinal weekday within each calendar month."""

    ordinal: int = Field(ge=1, le=5)
    weekday: int = Field(ge=0, le=6)


def _sorted_monthly_nth_weekdays(
    value: frozenset[MonthlyNthWeekday],
) -> list[dict[str, int]]:
    return [
        {"ordinal": item.ordinal, "weekday": item.weekday}
        for item in sorted(value, key=lambda item: (item.ordinal, item.weekday))
    ]


class DateSelector(EngineModel):
    """Criteria intersect; an empty selector selects every date in the horizon.

    ``weekdays`` uses Monday=0 .. Sunday=6. ``holidays`` True keeps only holidays,
    False drops them.
    """

    range: DateRange | None = None
    dates: DateSet | None = None
    weekdays: (
        Annotated[
            frozenset[Annotated[int, Field(ge=0, le=6)]],
            PlainSerializer(_sorted_ints, return_type=list[int]),
        ]
        | None
    ) = None
    monthly_nth_weekdays: (
        Annotated[
            frozenset[MonthlyNthWeekday],
            PlainSerializer(
                _sorted_monthly_nth_weekdays,
                return_type=list[dict[str, int]],
            ),
        ]
        | None
    ) = None
    holidays: bool | None = None


class RuleInstance(EngineModel):
    """A configured rule. ``params`` are validated against the template's schema."""

    id: Ident
    template: str
    priority: Priority = "hard"
    weight: int = Field(default=1, ge=1, le=1000)
    business_label: str = Field(min_length=1, max_length=80)
    allow_empty: bool = False
    params: dict[str, Any] = Field(default_factory=dict)


class Fixed(EngineModel):
    """A cell that no solve may change (locked or published)."""

    staff_id: Ident
    date: date
    shift_code: ShiftCode
    reason: Literal["locked", "published"]
    ward_id: Ident | None = None


class Cell(EngineModel):
    """An already-decided assignment (baseline or history)."""

    staff_id: Ident
    date: date
    shift_code: ShiftCode


class OncallAssignment(EngineModel):
    """An independent standby / tier-2 / tier-3 assignment (S26 Route A)."""

    staff_id: Ident
    date: date
    shift_code: ShiftCode
    slot: OncallSlot
    service_scope: Ident | None = None
    segments: tuple[Segment, ...] = ()


class OncallFixed(EngineModel):
    """A locked or published on-call assignment that no solve may alter."""

    staff_id: Ident
    date: date
    shift_code: ShiftCode
    slot: OncallSlot
    reason: Literal["locked", "published"] = "locked"


class ExternalPublishedNight(EngineModel):
    """A published night assignment outside (or across wards from) the current solve."""

    assignment_id: Ident
    staff_id: Ident
    date: date
    shift_code: ShiftCode
    slot: Slot = "primary"
    segments: tuple[Segment, ...] = ()
    source_ward_id: Ident | None = None
    source_period_id: Ident | None = None
    source_version: int = Field(default=1, ge=1)


class History(EngineModel):
    """Context from earlier periods (S02 AC-11, AC-12; S26 Route A; S30).

    ``tail``: decided primary shifts of up to 14 days right before the horizon.
    ``oncall_tail``: optional independent on-call assignments before the horizon.
    ``ledgers``: cumulative counts per ledger key and staff (e.g. nights this year).
    ``external_published_nights``: published night records before/after/across wards.
    ``replaced_assignment_ids``: assignment IDs replaced by the current solve.
    """

    tail: tuple[Cell, ...] = ()
    oncall_tail: tuple[OncallAssignment, ...] = ()
    ledgers: dict[Ident, dict[Ident, int]] = Field(default_factory=dict)
    external_published_nights: tuple[ExternalPublishedNight, ...] = ()
    replaced_assignment_ids: StrSet = frozenset()


class ScheduleProblem(EngineModel):
    schema_version: Literal["nsched-problem/v1"]
    horizon: Horizon
    shift_types: tuple[ShiftType, ...] = Field(min_length=1)
    staff: tuple[Staff, ...]
    rules: tuple[RuleInstance, ...] = ()
    fixed: tuple[Fixed, ...] = ()
    oncall_fixed: tuple[OncallFixed, ...] = ()
    baseline: tuple[Cell, ...] = ()
    history: History = History()
    emergency_allow_tier2_tier3: bool = False
    enforce_segment_overlap: bool = False
    wards: tuple[WardConfig, ...] = ()
