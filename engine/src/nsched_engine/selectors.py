"""Resolve selectors to concrete sets (constraint model 3.3).

Resolution happens once before compilation; the solver never matches strings.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Protocol

from nsched_engine.problem.models import (
    DateSelector,
    Horizon,
    ShiftSelector,
    ShiftType,
    Staff,
    StaffSelector,
)


class HasEntities(Protocol):
    @property
    def horizon(self) -> Horizon: ...

    @property
    def shift_types(self) -> Sequence[ShiftType]: ...

    @property
    def staff(self) -> Sequence[Staff]: ...


def horizon_dates(horizon: Horizon) -> tuple[date, ...]:
    days = (horizon.end - horizon.start).days
    return tuple(horizon.start + timedelta(days=i) for i in range(days + 1))


def resolve_staff(selector: StaffSelector, problem: HasEntities) -> frozenset[str]:
    selected: set[str] = set()
    for member in problem.staff:
        if selector.ids is not None and member.id not in selector.ids:
            continue
        if selector.labels_any is not None and not (member.labels & selector.labels_any):
            continue
        if selector.labels_all is not None and not (selector.labels_all <= member.labels):
            continue
        if selector.pools_any is not None and not (member.pools & selector.pools_any):
            continue
        if member.id in selector.exclude_ids:
            continue
        selected.add(member.id)
    return frozenset(selected)


ONCALL_EXPLICIT_TAGS: frozenset[str] = frozenset(
    {"standby", "oncall", "oncall_tier2", "tier2", "oncall_tier3", "tier3"}
)


def resolve_shifts(selector: ShiftSelector, problem: HasEntities) -> frozenset[str]:
    selected: set[str] = set()
    for shift in problem.shift_types:
        if selector.codes is not None and shift.code not in selector.codes:
            continue
        if selector.tags_any is not None and not (shift.tags & selector.tags_any):
            continue
        if selector.states is not None and shift.state not in selector.states:
            continue
        if selector.sites is not None and shift.site not in selector.sites:
            continue
        selected.add(shift.code)
    return frozenset(selected)


def resolve_coverage_shifts(selector: ShiftSelector, problem: HasEntities) -> frozenset[str]:
    """Resolve shifts for T02 coverage per S26.

    Standby/on-call shifts only count toward on-call coverage when explicitly targeted by
    shift code or on-call tag (or a tag that matches exclusively on-call shifts), never
    toward generic on-duty staffing coverage (such as ``states=['work']`` or empty selectors).
    """
    matched = resolve_shifts(selector, problem)
    if not matched:
        return matched
    shift_by_code = {s.code: s for s in problem.shift_types}
    primary = frozenset(c for c in matched if shift_by_code[c].slot == "primary")
    oncall = frozenset(c for c in matched if shift_by_code[c].slot != "primary")
    if not oncall:
        return primary
    if selector.codes is not None:
        return matched
    if selector.tags_any is not None:
        if not primary:
            return oncall
        explicit_oncall = frozenset(
            c for c in oncall if (selector.tags_any & shift_by_code[c].tags & ONCALL_EXPLICIT_TAGS)
        )
        return primary | explicit_oncall
    return primary


def resolve_dates(selector: DateSelector, problem: HasEntities) -> tuple[date, ...]:
    return tuple(
        day
        for day in horizon_dates(problem.horizon)
        if date_matches(selector, day, problem.horizon)
    )


def date_matches(selector: DateSelector, day: date, horizon: Horizon) -> bool:
    """Whether one day matches a selector, including days on the history axis."""
    if selector.range is not None and not selector.range.contains(day):
        return False
    if selector.dates is not None and day not in selector.dates:
        return False
    if selector.weekdays is not None and day.weekday() not in selector.weekdays:
        return False
    if selector.monthly_nth_weekdays is not None:
        ordinal = (day.day - 1) // 7 + 1
        if not any(
            item.ordinal == ordinal and item.weekday == day.weekday()
            for item in selector.monthly_nth_weekdays
        ):
            return False
    if selector.holidays is True and day not in horizon.holidays:
        return False
    return not (selector.holidays is False and day in horizon.holidays)
