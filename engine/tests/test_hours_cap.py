"""T06 basis "minutes": working-time limits per week, month or rolling window (G1).

Labour rules cap weekly hours (e.g. 40 or 44); with 12-hour shifts a count of days
is not enough. Minutes are the shift types' paid minutes.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from factories import base_problem, roster, rule, staff, validated

from nsched_engine.check import check, evaluate
from nsched_engine.problem import parse_problem
from nsched_engine.solve import SolveOptions, solve

START = "2026-11-02"  # Monday
OPTIONS = SolveOptions(time_limit_s=10, workers=1, seed=1, diagnose=False)
LONG = {
    "code": "L",
    "display_name": "长白班",
    "state": "work",
    "segments": [{"start": "08:00", "end": "20:00"}],
    "paid_minutes": 720,
    "tags": ["day"],
}


def payload(rules: list[dict[str, Any]], n_staff: int = 2, **overrides: Any) -> dict[str, Any]:
    p = base_problem(staff=staff(n_staff), rules=rules, **overrides)
    p["shift_types"] = [*p["shift_types"], LONG]
    return p


def hours_cap(max_minutes: int, window: str = "week", **params: Any) -> dict[str, Any]:
    return rule(
        "week-hours", "T06", {"basis": "minutes", "window": window, "max": max_minutes} | params
    )


def test_minutes_bounds_are_validated() -> None:
    ok = parse_problem(payload([hours_cap(40 * 60)]))
    assert ok.problem is not None, ok.issues
    # counts keep their 0..62 range; minutes go up to 62 days of 24 hours
    too_many_days = rule("x", "T06", {"basis": "work_days", "window": "week", "max": 100})
    assert parse_problem(payload([too_many_days])).problem is None
    too_many_minutes = hours_cap(62 * 1440 + 1)
    assert parse_problem(payload([too_many_minutes])).problem is None


def test_checker_sums_paid_minutes() -> None:
    problem = validated(payload([hours_cap(40 * 60)]))
    # S01: 4 long shifts = 48 h > 40 h; S02: 5 eight-hour shifts = 40 h, allowed
    rows = {"S01": "L L L L 休 休 休", "S02": "A A A A A 休 休"}
    found = [(v.rule_id, v.staff_id, v.dates) for v in check(problem, roster(START, rows))]
    assert found == [("week-hours", "S01", (date(2026, 11, 2), date(2026, 11, 8)))]
    violation = check(problem, roster(START, rows))[0]
    assert violation.amount == 8 * 60


def test_minutes_of_selected_shifts_only() -> None:
    evenings_and_nights = hours_cap(16 * 60, shifts={"codes": ["P", "N"]})
    problem = validated(payload([evenings_and_nights]))
    rows = {"S01": "P N 夜下 休 A A A", "S02": "P P N 夜下 休 A A"}
    found = [(v.rule_id, v.staff_id) for v in check(problem, roster(START, rows))]
    assert found == [("week-hours", "S02")]  # 24 h of P and N; S01 has 16 (A not counted)


def test_minimum_minutes_only_in_full_windows() -> None:
    at_least = rule("min-hours", "T06", {"basis": "minutes", "window": "week", "min": 32 * 60})
    problem = validated(payload([at_least]))
    rows = {"S01": "A A A 休 休 休 休", "S02": "L L L 休 休 休 休"}
    found = [(v.staff_id, v.amount) for v in check(problem, roster(START, rows))]
    assert found == [("S01", 8 * 60)]  # 24 h < 32 h; S02 has 36 h


def test_solver_splits_long_shifts_under_the_cap() -> None:
    p = payload(
        [
            rule("cov-L", "T02", {"shifts": {"codes": ["L"]}, "min": 1, "max": 1}),
            hours_cap(40 * 60),
        ],
        n_staff=3,
    )
    p["rules"] = [r for r in p["rules"] if r["id"] != "cov-A"]
    problem = validated(p)
    result = solve(problem, OPTIONS)
    assert result.status in {"feasible", "optimal"}, result.message
    assert result.roster is not None
    assert check(problem, result.roster) == ()
    for s in ("S01", "S02", "S03"):
        longs = sum(1 for (who, _d), code in result.roster.items() if who == s and code == "L")
        assert longs * 12 <= 40


def test_two_people_cannot_cover_84_hours_under_40_each() -> None:
    # 7 twelve-hour shifts: one of two people works at least 4 of them, 48 h > 40 h
    p = payload(
        [
            rule("cov-L", "T02", {"shifts": {"codes": ["L"]}, "min": 1, "max": 1}),
            hours_cap(40 * 60),
        ]
    )
    p["rules"] = [r for r in p["rules"] if r["id"] != "cov-A"]
    result = solve(validated(p), OPTIONS)
    assert result.status == "infeasible"
    assert result.roster is None


@pytest.mark.parametrize("priority", ["high", "normal"])
def test_soft_cap_penalises_excess_minutes(priority: str) -> None:
    p = payload(
        [
            rule("cov-L", "T02", {"shifts": {"codes": ["L"]}, "min": 1, "max": 1}),
            hours_cap(40 * 60) | {"priority": priority},
        ]
    )
    p["rules"] = [r for r in p["rules"] if r["id"] != "cov-A"]
    problem = validated(p)
    result = solve(problem, OPTIONS)
    assert result.roster is not None
    assert check(problem, result.roster) == ()  # hard rules hold
    excess = evaluate(problem, result.roster).measures["week-hours"]
    assert result.solver_measures["week-hours"] == excess  # solver and checker agree
    # 7 twelve-hour shifts split 3 + 4 at best: 36 h and 48 h, so 8 h over 40 h
    assert excess == 8 * 60
