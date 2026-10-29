"""Calendar-sized synthetic fixtures; separate from fast 4–10 day strategies."""

import calendar
from datetime import date, timedelta
from typing import Any

from factories import base_problem, rule
from hypothesis import strategies as st


@st.composite
def calendar_pattern_cases(
    draw: st.DrawFn, first: date, mode: str
) -> tuple[dict[str, Any], dict[tuple[str, date], str]]:
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    start = first + timedelta(days=7) if mode in {"history", "history_gap"} else first
    end = last - timedelta(days=1) if mode == "partial" else last
    if mode == "trailing":
        end += timedelta(days=3)
    days = [first + timedelta(days=i) for i in range((end - first).days + 1)]
    bits = draw(
        st.one_of(st.just(0), st.just((1 << len(days)) - 1), st.integers(0, (1 << len(days)) - 1))
    )
    codes = {day: "A" if bits & (1 << i) else "休" for i, day in enumerate(days)}
    member: dict[str, Any] = {"id": "S01"}
    if mode == "employment":
        member["employment_start"] = (first + timedelta(days=1)).isoformat()
        codes[first] = "休"
    width = draw(st.integers(2, 3))
    steps = draw(st.lists(st.sampled_from(["A", "休"]), min_size=width, max_size=width))
    params: dict[str, Any] = {
        "steps": [{"codes": [code]} for code in steps],
        "window": "month",
        "min_occurrences": draw(st.integers(1, 4)),
    }
    if draw(st.booleans()):
        params["dates"] = {"weekdays": [5]}
    payload = base_problem(
        horizon={"start": start.isoformat(), "end": end.isoformat()},
        staff=[member],
        rules=[
            rule(
                "monthly", "T13", params, priority=draw(st.sampled_from(["high", "normal", "low"]))
            )
        ],
        history={
            "tail": [
                {"staff_id": "S01", "date": day.isoformat(), "shift_code": codes[day]}
                for day in days
                if day < start and not (mode == "history_gap" and day.day == 3)
            ]
        },
    )
    cells = {("S01", day): codes[day] for day in days if start <= day <= end}
    payload["fixed"] = [
        {"staff_id": sid, "date": day.isoformat(), "shift_code": code, "reason": "locked"}
        for (sid, day), code in cells.items()
    ]
    return payload, cells
