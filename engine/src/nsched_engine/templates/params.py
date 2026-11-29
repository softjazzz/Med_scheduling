"""Parameter schemas of the constraint templates (T02-T13).

T01 (one state per person per day), the employment window and long absences are
structural and always enforced; they are not configurable rule templates.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Literal, Self

from pydantic import Field, TypeAdapter, model_validator
from pydantic_core import PydanticCustomError

from nsched_engine.problem.models import (
    DateRange,
    DateSelector,
    EngineModel,
    Ident,
    ShiftSelector,
    StaffSelector,
)

Selector = StaffSelector | ShiftSelector | DateSelector


def _out_of_range(message: str) -> PydanticCustomError:
    return PydanticCustomError("param_out_of_range", "{detail}", {"detail": message})


def _check_bounds(low: int | None, high: int | None, low_name: str, high_name: str) -> None:
    if low is None and high is None:
        raise _out_of_range(f"at least one of {low_name} / {high_name} is required")
    if low is not None and high is not None and low > high:
        raise _out_of_range(f"{low_name} must not exceed {high_name}")


class CoverageParams(EngineModel):
    """T02: number of selected staff working selected shifts on each selected date."""

    template: Literal["T02"] = "T02"
    staff: StaffSelector = StaffSelector()
    shifts: ShiftSelector
    dates: DateSelector = DateSelector()
    ward_id: Ident | None = None
    min: int | None = Field(default=None, ge=0, le=500)
    max: int | None = Field(default=None, ge=0, le=500)

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        _check_bounds(self.min, self.max, "min", "max")
        return self

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "shifts", self.shifts
        yield "dates", self.dates


class EligibilityParams(EngineModel):
    """T03: selected staff may not (deny) / may only (only) work selected shifts."""

    template: Literal["T03"] = "T03"
    staff: StaffSelector
    shifts: ShiftSelector
    mode: Literal["deny", "only"] = "deny"
    ranges: Annotated[tuple[DateRange, ...], Field(min_length=1)] | None = None

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "shifts", self.shifts


class AvailabilityParams(EngineModel):
    """T04: selected staff are unavailable for work in the given ranges.

    Ranges may extend beyond the horizon (e.g. a leave spanning two months).
    """

    template: Literal["T04"] = "T04"
    staff: StaffSelector
    ranges: tuple[DateRange, ...] = Field(min_length=1)
    kind: Literal["leave", "unavailable"] = "leave"

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff


class TransitionForbid(EngineModel):
    """T05: a shift in ``from_shifts`` on day d forbids ``to_shifts`` on day d+1."""

    kind: Literal["forbid"]
    staff: StaffSelector = StaffSelector()
    from_shifts: ShiftSelector
    to_shifts: ShiftSelector

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "from_shifts", self.from_shifts
        yield "to_shifts", self.to_shifts


class TransitionMinRest(EngineModel):
    """T05: consecutive-day work shifts must leave at least ``min_rest_hours`` between them."""

    kind: Literal["min_rest"]
    staff: StaffSelector = StaffSelector()
    min_rest_hours: int = Field(ge=1, le=48)

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff


class TransitionSequence(EngineModel):
    """T05: when day d matches steps[0], day d+i must match steps[i]."""

    kind: Literal["sequence"]
    staff: StaffSelector = StaffSelector()
    steps: tuple[ShiftSelector, ...] = Field(min_length=2, max_length=7)

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        for i, step in enumerate(self.steps):
            yield f"steps[{i}]", step


class TransitionMinShiftInterval(EngineModel):
    """T05: any two selected shifts must be separated by at least ``min_interval_hours``."""

    kind: Literal["min_shift_interval"]
    staff: StaffSelector = StaffSelector()
    shifts: ShiftSelector
    min_interval_hours: int = Field(ge=1, le=96)

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "shifts", self.shifts


TransitionParams = Annotated[
    TransitionForbid | TransitionMinRest | TransitionSequence | TransitionMinShiftInterval,
    Field(discriminator="kind"),
]


MAX_WINDOW_MINUTES = 62 * 24 * 60


class CounterParams(EngineModel):
    """T06: count within windows and bound it.

    ``basis``: ``shifts`` counts shifts matched by ``shifts``; ``work_days`` /
    ``rest_days`` count days whose shift counts as a work / rest day; ``minutes``
    sums the paid minutes of the shifts matched by ``shifts`` (all shifts when
    omitted), for working-time limits such as 40 hours a week.
    """

    template: Literal["T06"] = "T06"
    staff: StaffSelector = StaffSelector()
    basis: Literal["shifts", "work_days", "rest_days", "minutes"] = "shifts"
    shifts: ShiftSelector | None = None
    window: Literal["day", "rolling", "week", "month", "horizon"]
    window_days: int | None = Field(default=None, ge=2, le=62)
    min: int | None = Field(default=None, ge=0, le=MAX_WINDOW_MINUTES)
    max: int | None = Field(default=None, ge=0, le=MAX_WINDOW_MINUTES)
    include_external_published_nights: bool = False

    @model_validator(mode="after")
    def _consistency(self) -> Self:
        _check_bounds(self.min, self.max, "min", "max")
        if self.basis != "minutes" and any(v is not None and v > 62 for v in (self.min, self.max)):
            raise _out_of_range("counts of days or shifts must be at most 62")
        if self.basis == "shifts" and self.shifts is None:
            raise _out_of_range("shifts is required when basis is 'shifts'")
        if self.basis in ("work_days", "rest_days") and self.shifts is not None:
            raise _out_of_range("shifts is only allowed when basis is 'shifts' or 'minutes'")
        if (self.window == "rolling") != (self.window_days is not None):
            raise _out_of_range("window_days is required exactly when window is 'rolling'")
        if self.include_external_published_nights and not (
            self.basis == "shifts" and self.window == "month"
        ):
            raise _out_of_range(
                "include_external_published_nights requires basis='shifts' and window='month'"
            )
        return self

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        if self.shifts is not None:
            yield "shifts", self.shifts


class RunLengthParams(EngineModel):
    """T07: length of consecutive runs of selected shifts."""

    template: Literal["T07"] = "T07"
    staff: StaffSelector = StaffSelector()
    shifts: ShiftSelector
    min_run: int | None = Field(default=None, ge=1, le=31)
    max_run: int | None = Field(default=None, ge=1, le=62)

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        _check_bounds(self.min_run, self.max_run, "min_run", "max_run")
        return self

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "shifts", self.shifts


class PairingParams(EngineModel):
    """T08: co-assignment of two staff groups on the same shift.

    ``apart``: a and b never share a selected shift on the same day.
    ``together``: on each selected date, a and b hold the same selected shift.
    ``mentor``: when a staff member of ``staff_a`` (mentee) works a selected shift,
    at least one other member of ``staff_b`` (mentor) works that same shift.
    """

    template: Literal["T08"] = "T08"
    staff_a: StaffSelector
    staff_b: StaffSelector
    shifts: ShiftSelector
    dates: DateSelector = DateSelector()
    ward_id: Ident | None = None
    mode: Literal["apart", "together", "mentor"]
    max_mentees_per_mentor: int | None = Field(default=None, ge=1, le=5)

    @model_validator(mode="after")
    def _mentor_capacity_mode(self) -> Self:
        if self.max_mentees_per_mentor is not None and self.mode != "mentor":
            raise _out_of_range("max_mentees_per_mentor is only allowed when mode is 'mentor'")
        return self

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff_a", self.staff_a
        yield "staff_b", self.staff_b
        yield "shifts", self.shifts
        yield "dates", self.dates


class WorkloadParams(EngineModel):
    """T09: paid minutes over the horizon versus a target.

    Without ``target_minutes`` each selected staff member's ``params.target_minutes``
    is used. Targets are pro-rated by the share of days the person can work.
    """

    template: Literal["T09"] = "T09"
    staff: StaffSelector = StaffSelector()
    target_minutes: int | None = Field(default=None, ge=0, le=62 * 24 * 60)
    tolerance_minutes: int = Field(default=0, ge=0, le=62 * 24 * 60)

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff


class FairnessParams(EngineModel):
    """T10: spread (max - min) of a count across a group, optionally ledger-offset."""

    template: Literal["T10"] = "T10"
    staff: StaffSelector = StaffSelector()
    shifts: ShiftSelector
    dates: DateSelector = DateSelector()
    ledger_key: str | None = None
    max_spread: int = Field(default=0, ge=0, le=500)

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "shifts", self.shifts
        yield "dates", self.dates


class PreferenceParams(EngineModel):
    """T11: a person's wish to work (prefer) or not work (avoid) certain shifts."""

    template: Literal["T11"] = "T11"
    staff: StaffSelector
    dates: DateSelector = DateSelector()
    shifts: ShiftSelector
    kind: Literal["prefer", "avoid"]

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "dates", self.dates
        yield "shifts", self.shifts


class StabilityParams(EngineModel):
    """T12: keep the baseline roster; cost = cell_weight * cells + person_weight * people."""

    template: Literal["T12"] = "T12"
    staff: StaffSelector = StaffSelector()
    dates: DateSelector = DateSelector()
    cell_weight: int = Field(default=1, ge=1, le=100)
    person_weight: int = Field(default=3, ge=0, le=100)

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        yield "dates", self.dates


class PatternOccurrenceParams(EngineModel):
    """T13: a consecutive multi-day pattern occurs often enough in every window.

    ``dates`` selects candidate start days, not every day in the pattern.
    """

    template: Literal["T13"] = "T13"
    staff: StaffSelector = StaffSelector()
    steps: tuple[ShiftSelector, ...] = Field(min_length=2, max_length=7)
    dates: DateSelector = DateSelector()
    window: Literal["rolling", "week", "month", "horizon"]
    window_days: int | None = Field(default=None, ge=2, le=62)
    min_occurrences: int = Field(default=1, ge=1, le=62)

    @model_validator(mode="after")
    def _consistency(self) -> Self:
        if (self.window == "rolling") != (self.window_days is not None):
            raise _out_of_range("window_days is required exactly when window is 'rolling'")
        if self.window_days is not None and self.window_days < len(self.steps):
            raise _out_of_range("window_days must not be shorter than steps")
        return self

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "staff", self.staff
        for i, step in enumerate(self.steps):
            yield f"steps[{i}]", step
        yield "dates", self.dates


class DepartmentBalanceParams(EngineModel):
    """T14: daily cross-ward staffing surplus spread across participating wards (soft-only)."""

    template: Literal["T14"] = "T14"
    ward_ids: tuple[Ident, ...] = ()
    shifts: ShiftSelector = ShiftSelector(states=frozenset({"work"}))
    dates: DateSelector = DateSelector()
    ward_targets: dict[Ident, int] = Field(default_factory=dict)
    max_spread: int = Field(default=0, ge=0, le=500)

    @model_validator(mode="after")
    def _targets_non_negative(self) -> Self:
        if any(v < 0 for v in self.ward_targets.values()):
            raise _out_of_range("ward_targets values must be non-negative")
        return self

    def selectors(self) -> Iterator[tuple[str, Selector]]:
        yield "shifts", self.shifts
        yield "dates", self.dates


TemplateParams = (
    CoverageParams
    | EligibilityParams
    | AvailabilityParams
    | TransitionForbid
    | TransitionMinRest
    | TransitionSequence
    | TransitionMinShiftInterval
    | CounterParams
    | RunLengthParams
    | PairingParams
    | WorkloadParams
    | FairnessParams
    | PreferenceParams
    | StabilityParams
    | PatternOccurrenceParams
    | DepartmentBalanceParams
)

PARAM_ADAPTERS: dict[str, TypeAdapter[TemplateParams]] = {
    "T02": TypeAdapter(CoverageParams),
    "T03": TypeAdapter(EligibilityParams),
    "T04": TypeAdapter(AvailabilityParams),
    "T05": TypeAdapter(TransitionParams),
    "T06": TypeAdapter(CounterParams),
    "T07": TypeAdapter(RunLengthParams),
    "T08": TypeAdapter(PairingParams),
    "T09": TypeAdapter(WorkloadParams),
    "T10": TypeAdapter(FairnessParams),
    "T11": TypeAdapter(PreferenceParams),
    "T12": TypeAdapter(StabilityParams),
    "T13": TypeAdapter(PatternOccurrenceParams),
    "T14": TypeAdapter(DepartmentBalanceParams),
}

# Raw selector fields per template, used to keep checking references when the
# params as a whole fail to parse (so every issue is reported in one pass).
RAW_SELECTOR_FIELDS: dict[str, dict[str, type[EngineModel]]] = {
    "T02": {"staff": StaffSelector, "shifts": ShiftSelector, "dates": DateSelector},
    "T03": {"staff": StaffSelector, "shifts": ShiftSelector},
    "T04": {"staff": StaffSelector},
    "T05": {
        "staff": StaffSelector,
        "from_shifts": ShiftSelector,
        "to_shifts": ShiftSelector,
        "shifts": ShiftSelector,
    },
    "T06": {"staff": StaffSelector, "shifts": ShiftSelector},
    "T07": {"staff": StaffSelector, "shifts": ShiftSelector},
    "T08": {
        "staff_a": StaffSelector,
        "staff_b": StaffSelector,
        "shifts": ShiftSelector,
        "dates": DateSelector,
    },
    "T09": {"staff": StaffSelector},
    "T10": {"staff": StaffSelector, "shifts": ShiftSelector, "dates": DateSelector},
    "T11": {"staff": StaffSelector, "shifts": ShiftSelector, "dates": DateSelector},
    "T12": {"staff": StaffSelector, "dates": DateSelector},
    "T13": {"staff": StaffSelector, "dates": DateSelector},
    "T14": {"shifts": ShiftSelector, "dates": DateSelector},
}

SUPPORTED_PRIORITIES = frozenset({"hard", "dept_balance", "high", "normal", "low"})
SOFT_ONLY_TEMPLATES = frozenset({"T12", "T14"})
