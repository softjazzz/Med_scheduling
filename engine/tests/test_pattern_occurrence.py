"""T13 pattern occurrence: parameter and independent-checker behavior (S16)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from nsched_engine.check import check, evaluate
from nsched_engine.compile import ModelBuilder
from nsched_engine.problem import IssueCode, fingerprint, parse_problem
from nsched_engine.solve import SolveOptions, solve

OPTIONS = SolveOptions(time_limit_s=5, workers=1, seed=1, diagnose=False)


def _rule(**params: Any) -> dict[str, Any]:
    return {
        "id": "quality-rest",
        "template": "T13",
        "business_label": "周期内至少一次连续休息",
        "params": {
            "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
            "window": "horizon",
            "min_occurrences": 1,
            **params,
        },
    }


def _payload(
    start: str,
    end: str,
    *,
    rule: dict[str, Any] | None = None,
    staff: list[dict[str, Any]] | None = None,
    history: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start, "end": end},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]},
        ],
        "staff": staff or [{"id": "S01"}],
        "rules": [rule or _rule()],
        "fixed": [],
    }
    if history is not None:
        out["history"] = history
    return out


def _parsed(payload: dict[str, Any]):
    result = parse_problem(payload)
    assert result.problem is not None, result.issues
    return result.problem


def _roster(payload: dict[str, Any], off: set[date]) -> dict[tuple[str, date], str]:
    start = date.fromisoformat(payload["horizon"]["start"])
    end = date.fromisoformat(payload["horizon"]["end"])
    return {
        (member["id"], day): "休" if day in off else "A"
        for member in payload["staff"]
        for offset in range((end - start).days + 1)
        for day in (start + timedelta(days=offset),)
    }


def test_t13_parameters_validate_and_affect_the_fingerprint() -> None:
    base = _payload(
        "2026-11-01",
        "2026-11-30",
        rule=_rule(dates={"weekdays": [5]}, window="month"),
    )
    parsed = _parsed(base)

    changed = _payload(
        "2026-11-01",
        "2026-11-30",
        rule=_rule(dates={"weekdays": [5]}, window="month", min_occurrences=2),
    )

    assert fingerprint(parsed) != fingerprint(_parsed(changed))


@pytest.mark.parametrize(
    ("params", "path"),
    [
        ({"steps": [{"codes": ["休"]}], "window": "horizon"}, "rules[0].params.steps"),
        (
            {
                "steps": [{"codes": ["休"]}] * 3,
                "window": "rolling",
                "window_days": 2,
            },
            "rules[0].params",
        ),
        (
            {
                "steps": [{"codes": ["休"]}] * 2,
                "window": "rolling",
            },
            "rules[0].params",
        ),
        (
            {
                "steps": [{"codes": ["休"]}] * 2,
                "window": "week",
                "window_days": 7,
            },
            "rules[0].params",
        ),
    ],
)
def test_t13_rejects_invalid_window_or_pattern(params: dict[str, Any], path: str) -> None:
    payload = _payload("2026-11-01", "2026-11-30", rule=_rule(**params))

    result = parse_problem(payload)

    assert result.problem is None
    found = {(issue.code, issue.path) for issue in result.issues}
    assert (IssueCode.PARAM_OUT_OF_RANGE, path) in found


def test_monthly_weekend_checker_requires_both_days_inside_the_month() -> None:
    payload = _payload(
        "2026-01-01",
        "2026-02-01",
        rule=_rule(dates={"weekdays": [5]}, window="month"),
    )
    problem = _parsed(payload)

    crossing_only = _roster(payload, {date(2026, 1, 31), date(2026, 2, 1)})
    violation = check(problem, crossing_only)
    assert len(violation) == 1
    assert violation[0].rule_id == "quality-rest"
    assert violation[0].staff_id == "S01"
    assert violation[0].dates == (date(2026, 1, 1), date(2026, 1, 31))
    assert violation[0].amount == 1

    complete_weekend = _roster(payload, {date(2026, 1, 3), date(2026, 1, 4)})
    assert check(problem, complete_weekend) == ()


def test_rolling_checker_checks_each_complete_window() -> None:
    payload = _payload(
        "2026-11-01",
        "2026-11-15",
        rule=_rule(window="rolling", window_days=14),
    )
    problem = _parsed(payload)
    roster = _roster(payload, {date(2026, 11, 1), date(2026, 11, 2)})

    found = check(problem, roster)

    assert [(v.dates, v.amount) for v in found] == [((date(2026, 11, 2), date(2026, 11, 15)), 1)]


def test_overlapping_rolling_windows_reuse_each_pattern_start_variable() -> None:
    problem = _parsed(
        _payload(
            "2026-11-01",
            "2026-11-15",
            rule=_rule(window="rolling", window_days=14),
        )
    )

    builder = ModelBuilder(problem).build()

    assert len(builder.x) == 30
    assert len(builder.model.proto.variables) == 44


def test_checker_counts_a_pattern_across_known_history() -> None:
    payload = _payload(
        "2026-11-02",
        "2026-11-14",
        rule=_rule(window="rolling", window_days=14),
        history={
            "tail": [{"staff_id": "S01", "date": "2026-11-01", "shift_code": "休"}],
            "ledgers": {},
        },
    )
    problem = _parsed(payload)
    roster = _roster(payload, {date(2026, 11, 2)})

    assert check(problem, roster) == ()


def test_checker_skips_a_window_with_unknown_history_for_that_person() -> None:
    payload = _payload(
        "2026-11-02",
        "2026-11-14",
        rule=_rule(staff={"ids": ["S01"]}, window="rolling", window_days=14),
        staff=[{"id": "S01"}, {"id": "S02"}],
        history={
            "tail": [{"staff_id": "S02", "date": "2026-11-01", "shift_code": "休"}],
            "ledgers": {},
        },
    )
    problem = _parsed(payload)

    assert check(problem, _roster(payload, set())) == ()


def test_checker_only_enforces_windows_fully_inside_employment() -> None:
    payload = _payload(
        "2026-11-01",
        "2026-11-15",
        rule=_rule(window="rolling", window_days=14),
        staff=[{"id": "S01", "employment_start": "2026-11-02"}],
    )
    problem = _parsed(payload)

    found = check(problem, _roster(payload, {date(2026, 11, 1)}))

    assert [(v.dates, v.amount) for v in found] == [((date(2026, 11, 2), date(2026, 11, 15)), 1)]


def test_overlapping_pattern_starts_are_counted_separately() -> None:
    payload = _payload(
        "2026-11-01",
        "2026-11-03",
        rule=_rule(window="horizon", min_occurrences=2),
    )
    problem = _parsed(payload)

    assert (
        check(
            problem,
            _roster(payload, {date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)}),
        )
        == ()
    )


def test_soft_t13_reports_the_total_shortfall_without_a_hard_violation() -> None:
    soft = _rule(window="rolling", window_days=14)
    soft["priority"] = "high"
    payload = _payload("2026-11-01", "2026-11-15", rule=soft)
    problem = _parsed(payload)
    roster = _roster(payload, set())

    result = evaluate(problem, roster)

    assert result.violations == ()
    assert result.measures == {"quality-rest": 2}
    assert [v.amount for v in result.breaches["quality-rest"]] == [1, 1]


def test_solver_can_create_a_complete_weekend() -> None:
    payload = _payload(
        "2026-11-01",
        "2026-11-30",
        rule=_rule(dates={"weekdays": [5]}, window="month"),
    )
    problem = _parsed(payload)

    result = solve(problem, OPTIONS)

    assert result.status in {"feasible", "optimal"}, result.message
    assert result.roster is not None
    assert check(problem, result.roster) == ()


def test_hard_t13_is_inactive_when_monthly_condition_has_no_date_in_horizon() -> None:
    payload = _payload(
        "2026-11-03",
        "2026-11-08",
        rule=_rule(
            dates={"monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]},
        ),
    )
    payload["fixed"] = [
        {
            "staff_id": "S01",
            "date": (date(2026, 11, 3) + timedelta(days=offset)).isoformat(),
            "shift_code": "A",
            "reason": "locked",
        }
        for offset in range(6)
    ]
    problem = _parsed(payload)

    result = solve(problem, OPTIONS)

    assert result.status in {"feasible", "optimal"}, result.message
    assert result.roster is not None
    assert check(problem, result.roster) == ()


def test_soft_t13_has_no_penalty_when_monthly_condition_is_inactive() -> None:
    soft = _rule(dates={"monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]})
    soft["priority"] = "high"
    payload = _payload("2026-11-03", "2026-11-08", rule=soft)
    roster = _roster(payload, set())
    problem = _parsed(payload)

    evaluated = evaluate(problem, roster)
    result = solve(problem, OPTIONS)

    assert evaluated.violations == ()
    assert evaluated.measures == {"quality-rest": 0}
    assert result.status in {"feasible", "optimal"}, result.message
    assert result.solver_measures == {"quality-rest": 0}
    assert result.measures == {"quality-rest": 0}


def test_checker_enforces_t13_when_monthly_condition_exists_but_intersection_is_empty() -> None:
    rule = _rule(
        dates={
            "monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}],
            "weekdays": [1],
        }
    )
    rule["allow_empty"] = True
    payload = _payload("2026-11-01", "2026-11-07", rule=rule)
    problem = _parsed(payload)

    found = check(problem, _roster(payload, set()))

    assert [(violation.rule_id, violation.amount) for violation in found] == [("quality-rest", 1)]


@pytest.mark.parametrize("priority", ["hard", "high"])
def test_solver_enforces_t13_when_monthly_condition_exists_but_intersection_is_empty(
    priority: str,
) -> None:
    rule = _rule(
        dates={
            "monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}],
            "weekdays": [1],
        }
    )
    rule["allow_empty"] = True
    rule["priority"] = priority
    payload = _payload("2026-11-01", "2026-11-07", rule=rule)
    payload["fixed"] = [
        {
            "staff_id": "S01",
            "date": (date(2026, 11, 1) + timedelta(days=offset)).isoformat(),
            "shift_code": "A",
            "reason": "locked",
        }
        for offset in range(7)
    ]
    problem = _parsed(payload)

    result = solve(problem, OPTIONS)

    if priority == "hard":
        assert result.status == "infeasible"
        assert result.roster is None
    else:
        assert result.status in {"optimal", "time_limit"}, result.message
        assert result.roster is not None
        assert result.solver_measures == {"quality-rest": 1}
        assert result.measures == result.solver_measures


@settings(max_examples=28, deadline=None)
@given(
    monthly_weekday=st.integers(0, 6),
    intersecting_weekday=st.integers(0, 6),
    priority=st.sampled_from(["hard", "high"]),
)
def test_monthly_compound_empty_intersection_solver_and_checker_cross_validate(
    monthly_weekday: int,
    intersecting_weekday: int,
    priority: str,
) -> None:
    assume(monthly_weekday != intersecting_weekday)
    rule = _rule(
        dates={
            "monthly_nth_weekdays": [{"ordinal": 1, "weekday": monthly_weekday}],
            "weekdays": [intersecting_weekday],
        }
    )
    rule["allow_empty"] = True
    rule["priority"] = priority
    payload = _payload("2026-11-01", "2026-11-07", rule=rule)
    payload["fixed"] = [
        {
            "staff_id": "S01",
            "date": (date(2026, 11, 1) + timedelta(days=offset)).isoformat(),
            "shift_code": "A",
            "reason": "locked",
        }
        for offset in range(7)
    ]
    problem = _parsed(payload)
    expected = evaluate(problem, _roster(payload, set()))

    result = solve(problem, OPTIONS)

    if priority == "hard":
        assert [(item.rule_id, item.amount) for item in expected.violations] == [
            ("quality-rest", 1)
        ]
        assert result.status == "infeasible"
        assert result.roster is None
    else:
        assert expected.violations == ()
        assert expected.measures == {"quality-rest": 1}
        assert result.status in {"optimal", "time_limit"}, result.message
        assert result.roster is not None
        assert result.solver_measures == expected.measures
        assert result.measures == expected.measures


def test_hard_t13_is_infeasible_when_every_day_is_fixed_to_work() -> None:
    payload = _payload("2026-11-01", "2026-11-07")
    payload["fixed"] = [
        {
            "staff_id": "S01",
            "date": (date(2026, 11, 1) + timedelta(days=offset)).isoformat(),
            "shift_code": "A",
            "reason": "locked",
        }
        for offset in range(7)
    ]

    result = solve(_parsed(payload), OPTIONS)

    assert result.status == "infeasible"
    assert result.roster is None
    assert result.publishable is False


def test_soft_t13_solver_measure_matches_the_independent_checker() -> None:
    soft = _rule()
    soft["priority"] = "high"
    payload = _payload("2026-11-01", "2026-11-07", rule=soft)
    payload["fixed"] = [
        {
            "staff_id": "S01",
            "date": (date(2026, 11, 1) + timedelta(days=offset)).isoformat(),
            "shift_code": "A",
            "reason": "locked",
        }
        for offset in range(7)
    ]
    problem = _parsed(payload)

    result = solve(problem, OPTIONS)

    assert result.status in {"optimal", "time_limit"}, result.message
    assert result.roster is not None
    assert result.solver_measures == {"quality-rest": 1}
    assert result.measures == result.solver_measures
