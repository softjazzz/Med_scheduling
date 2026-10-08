"""Parameter schemas of the constraint templates supported in S01 (T02-T07).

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


TransitionParams = Annotated[
    TransitionForbid | TransitionMinRest | TransitionSequence, Field(discriminator="kind")
]


class CounterParams(EngineModel):
    """T06: count within windows and bound it.

    ``basis``: ``shifts`` counts shifts matched by ``shifts``; ``work_days`` /
    ``rest_days`` count days whose shift counts as a work / rest day.
    """

    template: Literal["T06"] = "T06"
    staff: StaffSelector = StaffSelector()
    basis: Literal["shifts", "work_days", "rest_days"] = "shifts"
    shifts: ShiftSelector | None = None
    window: Literal["rolling", "week", "month", "horizon"]
    window_days: int | None = Field(default=None, ge=2, le=62)
    min: int | None = Field(default=None, ge=0, le=62)
    max: int | None = Field(default=None, ge=0, le=62)

    @model_validator(mode="after")
    def _consistency(self) -> Self:
        _check_bounds(self.min, self.max, "min", "max")
        if (self.basis == "shifts") != (self.shifts is not None):
            raise _out_of_range("shifts is required exactly when basis is 'shifts'")
        if (self.window == "rolling") != (self.window_days is not None):
            raise _out_of_range("window_days is required exactly when window is 'rolling'")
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


TemplateParams = (
    CoverageParams
    | EligibilityParams
    | AvailabilityParams
    | TransitionForbid
    | TransitionMinRest
    | TransitionSequence
    | CounterParams
    | RunLengthParams
)

PARAM_ADAPTERS: dict[str, TypeAdapter[TemplateParams]] = {
    "T02": TypeAdapter(CoverageParams),
    "T03": TypeAdapter(EligibilityParams),
    "T04": TypeAdapter(AvailabilityParams),
    "T05": TypeAdapter(TransitionParams),
    "T06": TypeAdapter(CounterParams),
    "T07": TypeAdapter(RunLengthParams),
}

# Raw selector fields per template, used to keep checking references when the
# params as a whole fail to parse (so every issue is reported in one pass).
RAW_SELECTOR_FIELDS: dict[str, dict[str, type[EngineModel]]] = {
    "T02": {"staff": StaffSelector, "shifts": ShiftSelector, "dates": DateSelector},
    "T03": {"staff": StaffSelector, "shifts": ShiftSelector},
    "T04": {"staff": StaffSelector},
    "T05": {"staff": StaffSelector, "from_shifts": ShiftSelector, "to_shifts": ShiftSelector},
    "T06": {"staff": StaffSelector, "shifts": ShiftSelector},
    "T07": {"staff": StaffSelector, "shifts": ShiftSelector},
}

SUPPORTED_PRIORITIES = frozenset({"hard"})
