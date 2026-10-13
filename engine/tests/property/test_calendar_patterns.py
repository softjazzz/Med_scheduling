"""S20 full-calendar T13 cross-checks without engine calendar/matching helpers."""

import calendar
from copy import deepcopy
from datetime import date
from typing import Any

import pytest
from calendar_strategies import calendar_pattern_cases
from factories import base_problem, rule, validated
from hypothesis import event, given, settings
from hypothesis import strategies as st

from nsched_engine.check import check, evaluate
from nsched_engine.solve import SolveOptions, solve

OPTIONS = SolveOptions(workers=1, seed=0, time_limit_s=5, diagnose=False)


def calendar_shortfall(
    payload: dict[str, Any], cells: dict[tuple[str, date], str]
) -> tuple[int, int]:
    """Independent worked-calendar arithmetic, not the engine's window iteration."""
    start = date.fromisoformat(payload["horizon"]["start"])
    end = date.fromisoformat(payload["horizon"]["end"])
    known = {day: code for (_, day), code in cells.items()}
    known.update(
        {
            date.fromisoformat(c["date"]): c["shift_code"]
            for c in payload.get("history", {}).get("tail", [])
        }
    )
    employed = date.fromisoformat(payload["staff"][0].get("employment_start", "2000-01-01"))
    params = payload["rules"][0]["params"]
    pattern = [step["codes"][0] for step in params["steps"]]
    weekdays = params.get("dates", {}).get("weekdays", list(range(7)))
    months = {(day.year, day.month) for day in known}
    deficit, checked = 0, 0
    for year, month in months:
        days = [date(year, month, d) for d in range(1, calendar.monthrange(year, month)[1] + 1)]
        if days[-1] < start or days[0] > end or days[0] < employed:
            continue
        if not all(day in known for day in days):
            continue
        checked += 1
        matches = 0
        for i in range(len(days) - len(pattern) + 1):
            if days[i].weekday() in weekdays:
                matches += [known[d] for d in days[i : i + len(pattern)]] == pattern
        deficit += max(0, params["min_occurrences"] - matches)
    return deficit, checked


def assert_soft_and_hard(
    payload: dict[str, Any], cells: dict[tuple[str, date], str], expected: int
) -> None:
    problem = validated(payload)
    evaluation = evaluate(problem, cells)
    assert evaluation.measures == {"monthly": expected}
    assert check(problem, cells) == ()
    result = solve(problem, OPTIONS)
    assert result.publishable and result.roster == cells
    assert result.measures == result.solver_measures == {"monthly": expected}
    hard = deepcopy(payload)
    hard["rules"][0]["priority"] = "hard"
    hard_problem = validated(hard)
    hard_check = check(hard_problem, cells)
    assert sum(v.amount for v in hard_check) == expected
    hard_result = solve(hard_problem, OPTIONS)
    if expected:
        assert hard_result.status == "infeasible"
        assert hard_result.roster is None and not hard_result.publishable
    else:
        assert hard_result.status == "feasible" and hard_result.publishable
        assert hard_result.roster == cells and hard_check == ()


@pytest.mark.parametrize(
    "first", [date(2026, 2, 1), date(2028, 2, 1), date(2026, 11, 1), date(2026, 12, 1)]
)
@pytest.mark.parametrize(
    "mode", ["whole", "history", "history_gap", "partial", "employment", "trailing"]
)
@settings(max_examples=12, deadline=None, derandomize=True)
@given(data=st.data())
def test_full_month_fixed_roster_matches_independent_calendar(
    first: date, mode: str, data: st.DataObject
) -> None:
    payload, cells = data.draw(calendar_pattern_cases(first, mode))
    expected, checked = calendar_shortfall(payload, cells)
    # Coverage is stratified, not left to chance or filtered by assume().
    assert checked == int(mode in {"whole", "history", "trailing"})
    event(f"shortfall={'positive' if expected else 'zero'}")
    assert_soft_and_hard(payload, cells, expected)


@pytest.mark.parametrize(("required", "expected"), [(28, 0), (29, 1)])
def test_leap_february_counts_overlapping_pairs(required: int, expected: int) -> None:
    cells = {("S01", date(2028, 2, d)): "休" for d in range(1, 30)}
    payload = base_problem(
        horizon={"start": "2028-02-01", "end": "2028-02-29"},
        staff=[{"id": "S01"}],
        rules=[
            rule(
                "monthly",
                "T13",
                {"steps": [{"codes": ["休"]}] * 2, "window": "month", "min_occurrences": required},
                priority="high",
            )
        ],
        fixed=[
            {"staff_id": sid, "date": day.isoformat(), "shift_code": code, "reason": "locked"}
            for (sid, day), code in cells.items()
        ],
    )
    # 29 rest days contain 28 starts, not 14 non-overlapping pairs or 29 starts.
    assert calendar_shortfall(payload, cells) == (expected, 1)
    assert_soft_and_hard(payload, cells, expected)
