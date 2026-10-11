"""Soft rules and tiered optimisation (S02 AC-01 .. AC-10)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from factories import base_problem, rule, staff, validated

from nsched_engine.solve import SolveOptions, StageResult, overall_status, solve

OPTS = SolveOptions(workers=1, seed=0, time_limit_s=30, diagnose=False)


def solved(payload: dict[str, Any], options: SolveOptions = OPTS):
    result = solve(validated(payload), options)
    assert result.status in {"optimal", "feasible", "time_limit"}, (result.status, result.message)
    assert result.roster is not None and result.violations == ()
    # AC-05: solver-side measures equal the independent checker's measures.
    soft = {r for r, v in result.solver_measures.items()}
    assert {r: result.measures[r] for r in soft} == result.solver_measures
    return result


def test_soft_coverage_minimises_shortfall_instead_of_failing() -> None:
    payload = base_problem(
        staff=staff(2),
        rules=[
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 3}, priority="high"),
        ],
    )

    result = solved(payload)

    assert result.status == "optimal"
    assert result.measures["cov-A"] == 7  # 2 of 3 every day at best
    assert [s.tier for s in result.stages] == ["high"]
    assert result.stages[0].objective == 7 and result.stages[0].optimal


def test_monthly_nth_weekday_soft_measure_matches_checker() -> None:
    payload = base_problem(
        staff=staff(1),
        horizon={"start": "2026-11-02", "end": "2026-11-15"},
        rules=[
            rule(
                "avoid-first-monday-A",
                "T11",
                {
                    "staff": {"ids": ["S01"]},
                    "dates": {"monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]},
                    "shifts": {"codes": ["A"]},
                    "kind": "avoid",
                },
                priority="normal",
            )
        ],
    )
    payload["fixed"] = [
        {"staff_id": "S01", "date": "2026-11-02", "shift_code": "A", "reason": "locked"}
    ]

    result = solved(payload)

    assert result.measures["avoid-first-monday-A"] == 1
    assert result.solver_measures["avoid-first-monday-A"] == 1


def test_higher_tier_is_never_traded_for_lower_tier_gains() -> None:
    payload = base_problem(
        staff=staff(2),
        rules=[
            rule(
                "S01-no-A",
                "T11",
                {"staff": {"ids": ["S01"]}, "shifts": {"codes": ["A"]}, "kind": "avoid"},
                priority="high",
            ),
            rule(
                "two-A",
                "T02",
                {"shifts": {"codes": ["A"]}, "min": 2},
                priority="normal",
                weight=100,
            ),
        ],
    )

    result = solved(payload)

    assert result.measures["S01-no-A"] == 0
    assert result.measures["two-A"] == 7
    assert [s.tier for s in result.stages] == ["high", "normal"]


def test_no_soft_rules_means_feasible_without_stages() -> None:
    result = solved(base_problem())

    assert result.status == "feasible"
    assert result.stages == ()


def test_overall_status_mapping() -> None:
    proven = StageResult("high", 3, 3, True, 0.1)
    open_ = StageResult("normal", 5, 2, False, 0.1)

    assert overall_status(()) == "feasible"
    assert overall_status((proven,)) == "optimal"
    assert overall_status((proven, open_)) == "time_limit"


@pytest.mark.parametrize("priority", ["hard", "high"])
def test_pairing_modes(priority: str) -> None:
    payload = base_problem(
        staff=staff(6),
        rules=[
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}),
            rule(
                "apart",
                "T08",
                {
                    "staff_a": {"ids": ["S01"]},
                    "staff_b": {"ids": ["S02"]},
                    "shifts": {"codes": ["A", "P"]},
                    "mode": "apart",
                },
                priority=priority,
            ),
            rule(
                "mentor",
                "T08",
                {
                    "staff_a": {"labels_any": ["N1"]},
                    "staff_b": {"labels_any": ["N3", "N4"]},
                    "shifts": {"codes": ["A", "P", "N"]},
                    "mode": "mentor",
                },
                priority=priority,
            ),
            rule(
                "together",
                "T08",
                {
                    "staff_a": {"ids": ["S03"]},
                    "staff_b": {"ids": ["S04"]},
                    "shifts": {"codes": ["A"]},
                    "mode": "together",
                },
                priority=priority,
            ),
            rule("work", "T06", {"basis": "work_days", "window": "horizon", "min": 4}),
        ],
    )

    result = solved(payload)

    assert result.measures["apart"] == 0
    assert result.measures["mentor"] == 0
    assert result.measures["together"] == 0


def test_workload_targets_are_met_within_tolerance() -> None:
    payload = base_problem(
        staff=staff(3),
        rules=[
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
            rule("hours", "T09", {"target_minutes": 1920, "tolerance_minutes": 0}, priority="high"),
        ],
    )

    result = solved(payload)

    assert result.measures["hours"] == 0  # exactly 4 eight-hour shifts each
    worked = {
        s: sum(1 for (x, _), c in (result.roster or {}).items() if x == s and c in "APN")
        for s in ("S01", "S02", "S03")
    }
    assert worked == {"S01": 4, "S02": 4, "S03": 4}


def test_fairness_with_ledger_balances_running_totals() -> None:
    payload = base_problem(
        staff=staff(3),
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1, "max": 1}),
            rule(
                "fair", "T10", {"shifts": {"codes": ["N"]}, "ledger_key": "nights"}, priority="high"
            ),
        ],
    )
    payload["history"] = {"ledgers": {"nights": {"S01": 0, "S02": 3, "S03": 5}}}

    result = solved(payload)

    # 7 nights to hand out: S01 gets 5, S02 gets 2, S03 gets 0 -> all at 5.
    assert result.measures["fair"] == 0
    nights = {
        s: sum(1 for (x, _), c in (result.roster or {}).items() if x == s and c == "N")
        for s in ("S01", "S02", "S03")
    }
    assert nights == {"S01": 5, "S02": 2, "S03": 0}


def test_preferences_are_honoured_when_possible() -> None:
    payload = base_problem(
        staff=staff(2),
        rules=[
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1, "max": 1}),
            rule(
                "S01-weekdays",
                "T11",
                {
                    "staff": {"ids": ["S01"]},
                    "dates": {"weekdays": [0, 1, 2, 3, 4]},
                    "shifts": {"codes": ["A"]},
                    "kind": "prefer",
                },
                priority="normal",
            ),
            rule(
                "S02-no-weekdays",
                "T11",
                {
                    "staff": {"ids": ["S02"]},
                    "dates": {"weekdays": [0, 1, 2, 3, 4]},
                    "shifts": {"codes": ["A"]},
                    "kind": "avoid",
                },
                priority="normal",
            ),
        ],
    )

    result = solved(payload)

    assert result.measures["S01-weekdays"] == 0 and result.measures["S02-no-weekdays"] == 0
    roster = result.roster or {}
    for day in range(2, 7):
        assert roster[("S01", date(2026, 11, day))] == "A"


def test_soft_eligibility_and_availability_are_penalised_not_filtered() -> None:
    payload = base_problem(
        staff=staff(1),
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
            rule(
                "prefer-no-N",
                "T03",
                {"staff": {"ids": ["S01"]}, "shifts": {"codes": ["N"]}},
                priority="low",
            ),
            rule(
                "leave",
                "T04",
                {
                    "staff": {"ids": ["S01"]},
                    "ranges": [{"start": "2026-11-02", "end": "2026-11-03"}],
                },
                priority="high",
            ),
        ],
    )

    result = solved(payload)

    assert result.measures["leave"] == 2 and result.measures["prefer-no-N"] == 7


def test_soft_sequence_and_run_length_measures_match() -> None:
    payload = base_problem(
        staff=staff(2),
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1, "max": 1}),
            rule(
                "seq",
                "T05",
                {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
                priority="high",
            ),
            rule(
                "pair",
                "T07",
                {"shifts": {"codes": ["N"]}, "min_run": 2, "max_run": 2},
                priority="normal",
            ),
            rule(
                "rest",
                "T06",
                {"basis": "rest_days", "window": "rolling", "window_days": 3, "min": 1},
                priority="low",
            ),
        ],
    )

    solved(payload)  # AC-05 equality is asserted inside
