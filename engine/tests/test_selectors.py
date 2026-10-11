"""Selector resolution semantics (constraint model 3.3)."""

from __future__ import annotations

from datetime import date

import pytest
from factories import base_problem
from pydantic import ValidationError

from nsched_engine.problem import (
    DateRange,
    DateSelector,
    ShiftSelector,
    StaffSelector,
    ValidatedProblem,
    parse_problem,
)
from nsched_engine.selectors import date_matches, resolve_dates, resolve_shifts, resolve_staff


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


def test_date_selector_monthly_nth_weekdays_across_months() -> None:
    payload = base_problem(horizon={"start": "2026-11-01", "end": "2026-12-31"})
    parsed = parse_problem(payload)
    assert parsed.problem is not None

    selected = resolve_dates(
        DateSelector.model_validate(
            {
                "monthly_nth_weekdays": [
                    {"ordinal": 1, "weekday": 0},
                    {"ordinal": 5, "weekday": 6},
                ]
            }
        ),
        parsed.problem,
    )

    assert selected == (date(2026, 11, 2), date(2026, 11, 29), date(2026, 12, 7))


def test_monthly_nth_weekdays_intersect_with_existing_date_conditions() -> None:
    payload = base_problem(
        horizon={
            "start": "2026-11-01",
            "end": "2026-12-31",
            "holidays": ["2026-11-29", "2026-12-07"],
        }
    )
    parsed = parse_problem(payload)
    assert parsed.problem is not None

    selected = resolve_dates(
        DateSelector.model_validate(
            {
                "monthly_nth_weekdays": [
                    {"ordinal": 1, "weekday": 0},
                    {"ordinal": 5, "weekday": 6},
                ],
                "range": {"start": "2026-11-03", "end": "2026-12-31"},
                "weekdays": [0],
                "holidays": True,
            }
        ),
        parsed.problem,
    )

    assert selected == (date(2026, 12, 7),)


@pytest.mark.parametrize(
    "value",
    [
        [{"ordinal": 0, "weekday": 0}],
        [{"ordinal": 6, "weekday": 0}],
        [{"ordinal": 1, "weekday": -1}],
        [{"ordinal": 1, "weekday": 7}],
        [{"ordinal": 1, "weekday": 0, "extra": True}],
    ],
)
def test_monthly_nth_weekday_rejects_invalid_entries(value: list[dict[str, object]]) -> None:
    with pytest.raises(ValidationError):
        DateSelector.model_validate({"monthly_nth_weekdays": value})


def test_invalid_monthly_nth_weekday_has_a_structured_parameter_path() -> None:
    payload = base_problem()
    payload["rules"][0]["params"]["dates"] = {
        "monthly_nth_weekdays": [{"ordinal": 6, "weekday": 0}]
    }

    parsed = parse_problem(payload)

    assert parsed.problem is None
    assert [(issue.code.value, issue.path) for issue in parsed.issues] == [
        (
            "PARAM_OUT_OF_RANGE",
            "rules[0].params.dates.monthly_nth_weekdays[0].ordinal",
        )
    ]


def test_empty_monthly_nth_weekday_selection_uses_allow_empty_validation() -> None:
    payload = base_problem()
    payload["rules"][0]["params"]["dates"] = {"monthly_nth_weekdays": []}

    parsed = parse_problem(payload)

    assert parsed.problem is None
    assert [(issue.code.value, issue.path) for issue in parsed.issues] == [
        ("EMPTY_SELECTION", "rules[0].params.dates")
    ]


@pytest.mark.parametrize("empty_field", ["dates", "weekdays"])
def test_explicit_empty_date_condition_is_not_hidden_by_monthly_recurrence(
    empty_field: str,
) -> None:
    payload = base_problem()
    payload["rules"][0]["params"]["dates"] = {
        "monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}],
        empty_field: [],
    }

    parsed = parse_problem(payload)

    assert parsed.problem is None
    assert [(issue.code.value, issue.path) for issue in parsed.issues] == [
        ("EMPTY_SELECTION", "rules[0].params.dates")
    ]


def test_nonempty_monthly_rule_may_be_inactive_in_a_short_horizon() -> None:
    payload = base_problem(horizon={"start": "2026-11-03", "end": "2026-11-08"})
    payload["rules"][0]["params"]["dates"] = {
        "monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]
    }

    parsed = parse_problem(payload)

    assert parsed.problem is not None, parsed.issues
    selector = DateSelector.model_validate(payload["rules"][0]["params"]["dates"])
    assert resolve_dates(selector, parsed.problem) == ()


def test_monthly_nth_weekday_matches_dates_on_the_history_axis() -> None:
    p = problem()
    selector = DateSelector.model_validate({"monthly_nth_weekdays": [{"ordinal": 1, "weekday": 6}]})

    assert date_matches(selector, date(2026, 11, 1), p.horizon)
    assert not date_matches(selector, date(2026, 10, 25), p.horizon)
