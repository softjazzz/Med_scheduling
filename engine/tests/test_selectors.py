"""Selector resolution semantics (constraint model 3.3)."""

from __future__ import annotations

from datetime import date

from factories import base_problem

from nsched_engine.problem import (
    DateRange,
    DateSelector,
    ShiftSelector,
    StaffSelector,
    ValidatedProblem,
    parse_problem,
)
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff


def problem() -> ValidatedProblem:
    payload = base_problem()
    payload["staff"][0]["pools"] = ["fixed_admin"]
    payload["shift_types"][0]["site"] = "main"
    payload["shift_types"][1]["site"] = "branch"
    payload["horizon"]["holidays"] = ["2026-11-04"]
    parsed = parse_problem(payload)
    assert parsed.problem is not None
    return parsed.problem


def test_empty_staff_selector_selects_everyone() -> None:
    p = problem()

    assert resolve_staff(StaffSelector(), p) == {f"S{i:02d}" for i in range(1, 7)}


def test_staff_selector_criteria_intersect() -> None:
    p = problem()
    # Labels cycle N1..N4: S01=N1, S02=N2, S03=N3, S04=N4, S05=N1, S06=N2.
    sel = StaffSelector(
        labels_any=frozenset({"N1", "N3"}),
        pools_any=frozenset({"rotating"}),
        exclude_ids=frozenset({"S03"}),
    )

    assert resolve_staff(sel, p) == {"S05"}


def test_staff_labels_all_requires_every_label() -> None:
    payload = base_problem()
    payload["staff"][0]["labels"] = ["N3", "mentor"]
    parsed = parse_problem(payload)
    assert parsed.problem is not None

    sel = StaffSelector(labels_all=frozenset({"N3", "mentor"}))

    assert resolve_staff(sel, parsed.problem) == {"S01"}


def test_shift_selector_by_tags_states_and_sites() -> None:
    p = problem()

    assert resolve_shifts(ShiftSelector(tags_any=frozenset({"night", "evening"})), p) == {"N", "P"}
    assert resolve_shifts(ShiftSelector(states=frozenset({"rest"})), p) == {"夜下", "休"}
    assert resolve_shifts(ShiftSelector(sites=frozenset({"main"})), p) == {"A"}
    assert resolve_shifts(ShiftSelector(), p) == {"A", "P", "N", "夜下", "休"}


def test_date_selector_weekdays_holidays_and_range() -> None:
    p = problem()

    weekend = resolve_dates(DateSelector(weekdays=frozenset({5, 6})), p)
    holidays = resolve_dates(DateSelector(holidays=True), p)
    not_holidays = resolve_dates(DateSelector(holidays=False), p)
    ranged = resolve_dates(
        DateSelector(range=DateRange(start=date(2026, 11, 3), end=date(2026, 11, 5))), p
    )

    assert weekend == (date(2026, 11, 7), date(2026, 11, 8))
    assert holidays == (date(2026, 11, 4),)
    assert date(2026, 11, 4) not in not_holidays and len(not_holidays) == 6
    assert ranged == (date(2026, 11, 3), date(2026, 11, 4), date(2026, 11, 5))
