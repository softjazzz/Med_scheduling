"""S20: monthly activation through independent evaluation and real solve."""

from datetime import date, timedelta
from typing import Any

import pytest
from factories import base_problem, rule, staff, validated
from hypothesis import given, settings
from hypothesis import strategies as st

from nsched_engine.check import check, evaluate
from nsched_engine.solve import SolveOptions, solve

OPTIONS = SolveOptions(workers=1, time_limit_s=5, diagnose=False)


def fairness_case(
    start: str, end: str, ordinal: int, priority: str
) -> tuple[dict[str, Any], dict[tuple[str, date], str]]:
    payload = base_problem(
        horizon={"start": start, "end": end},
        staff=staff(2),
        rules=[
            rule(
                "fair",
                "T10",
                {
                    "shifts": {"codes": ["A"]},
                    "dates": {"monthly_nth_weekdays": [{"ordinal": ordinal, "weekday": 0}]},
                    "ledger_key": "L",
                    "max_spread": 0,
                },
                priority=priority,
            )
        ],
        history={"ledgers": {"L": {"S01": 5, "S02": 0}}},
    )
    first = date.fromisoformat(start)
    cells = {
        (sid, first + timedelta(days=i)): "休"
        for sid in ("S01", "S02")
        for i in range((date.fromisoformat(end) - first).days + 1)
    }
    payload["fixed"] = [
        {"staff_id": sid, "date": day.isoformat(), "shift_code": code, "reason": "locked"}
        for (sid, day), code in cells.items()
    ]
    return payload, cells


@pytest.mark.parametrize("priority", ["hard", "high", "normal", "low"])
@pytest.mark.parametrize(
    ("start", "end", "ordinal"),
    [("2026-11-03", "2026-11-08", 1), ("2026-02-01", "2026-02-28", 5)],
)
def test_checker_inactive_monthly_fairness_ignores_ledger(
    start: str, end: str, ordinal: int, priority: str
) -> None:
    payload, cells = fairness_case(start, end, ordinal, priority)
    problem = validated(payload)

    result = evaluate(problem, cells)

    assert result.measures == {"fair": 0}
    assert result.violations == ()
    assert check(problem, cells) == ()
    if priority != "hard":
        assert result.breaches == {"fair": ()}


@pytest.mark.parametrize("priority", ["hard", "high", "normal", "low"])
@pytest.mark.parametrize(
    ("start", "end", "ordinal"),
    [("2026-11-03", "2026-11-08", 1), ("2026-02-01", "2026-02-28", 5)],
)
def test_solver_inactive_monthly_fairness_ignores_ledger(
    start: str, end: str, ordinal: int, priority: str
) -> None:
    payload, cells = fairness_case(start, end, ordinal, priority)

    result = solve(validated(payload), OPTIONS)

    assert result.publishable, (result.status, result.message)
    assert result.roster == cells
    assert result.measures == {"fair": 0}
    if priority != "hard":
        assert result.solver_measures == {"fair": 0}


@pytest.mark.parametrize("priority", ["hard", "high"])
@pytest.mark.parametrize(
    "extra_dates",
    [
        {},
        {"weekdays": [1]},
        {"range": {"start": "2026-11-03", "end": "2026-11-08"}},
        {"dates": ["2026-11-03"]},
        {"holidays": True},
        {"weekdays": []},
    ],
)
def test_active_monthly_fairness_keeps_ledger_even_when_intersection_is_empty(
    priority: str, extra_dates: dict[str, Any]
) -> None:
    payload, cells = fairness_case("2026-11-01", "2026-11-08", 1, priority)
    payload["rules"][0]["allow_empty"] = True
    payload["rules"][0]["params"]["dates"].update(extra_dates)
    problem = validated(payload)

    assert evaluate(problem, cells).measures == {"fair": 5}
    result = solve(problem, OPTIONS)
    if priority == "hard":
        assert result.status == "infeasible"
        assert result.roster is None and not result.publishable
    else:
        assert result.publishable
        assert result.measures == result.solver_measures == {"fair": 5}


@pytest.mark.parametrize("case", ["ordinary_empty", "no_ledger", "one_member"])
def test_fairness_preserves_existing_ledger_and_group_boundaries(case: str) -> None:
    payload, cells = fairness_case("2026-11-01", "2026-11-08", 1, "high")
    params = payload["rules"][0]["params"]
    expected = 0
    if case == "ordinary_empty":
        params["dates"] = {"dates": []}
        payload["rules"][0]["allow_empty"] = True
        expected = 5
    elif case == "no_ledger":
        del params["ledger_key"]
    else:
        params["staff"] = {"ids": ["S01"]}
    problem = validated(payload)

    assert evaluate(problem, cells).measures == {"fair": expected}
    result = solve(problem, OPTIONS)
    assert result.publishable
    assert result.solver_measures == {"fair": expected}


@pytest.mark.parametrize("priority", ["hard", "high", "normal", "low"])
@settings(max_examples=40, deadline=None, derandomize=True)
@given(
    start_day=st.integers(1, 20),
    ordinal=st.integers(1, 5),
    weekday=st.integers(0, 6),
    ledger=st.tuples(st.integers(0, 10), st.integers(0, 10)),
    masks=st.tuples(st.integers(0, 127), st.integers(0, 127)),
    empty_intersection=st.booleans(),
)
def test_random_fixed_fairness_matches_calendar_arithmetic(
    priority: str,
    start_day: int,
    ordinal: int,
    weekday: int,
    ledger: tuple[int, int],
    masks: tuple[int, int],
    empty_intersection: bool,
) -> None:
    first = date(2026, 11, start_day)
    days = [first + timedelta(days=i) for i in range(7)]
    payload, _ = fairness_case(first.isoformat(), days[-1].isoformat(), ordinal, priority)
    params = payload["rules"][0]["params"]
    params["dates"]["monthly_nth_weekdays"][0]["weekday"] = weekday
    if empty_intersection:
        params["dates"]["weekdays"] = [(weekday + 1) % 7]
    payload["rules"][0]["allow_empty"] = True
    payload["history"]["ledgers"]["L"] = dict(zip(("S01", "S02"), ledger, strict=True))
    cells = {
        (sid, day): "A" if masks[person] & (1 << i) else "休"
        for person, sid in enumerate(("S01", "S02"))
        for i, day in enumerate(days)
    }
    for cell in payload["fixed"]:
        cell["shift_code"] = cells[(cell["staff_id"], date.fromisoformat(cell["date"]))]
    # Independent calendar oracle; no engine selector/compiler helpers.
    monthly_days = [d for d in days if d.weekday() == weekday and (d.day - 1) // 7 + 1 == ordinal]
    selected = [] if empty_intersection else monthly_days
    totals = [
        ledger[i] + sum(cells[(sid, d)] == "A" for d in selected)
        for i, sid in enumerate(("S01", "S02"))
    ]
    expected = abs(totals[0] - totals[1]) if monthly_days else 0
    problem = validated(payload)
    assert evaluate(problem, cells).measures == {"fair": expected}
    result = solve(problem, OPTIONS)
    if priority == "hard" and expected:
        assert result.status == "infeasible"
        assert result.roster is None and not result.publishable
    else:
        assert result.publishable and result.roster == cells
        assert result.measures == {"fair": expected}
        if priority != "hard":
            assert result.solver_measures == result.measures
