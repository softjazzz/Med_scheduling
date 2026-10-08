"""Cross-period history and minimal-change repair (S02 AC-11, AC-13, AC-14)."""

from __future__ import annotations

from datetime import date
from typing import Any

from factories import base_problem, roster, rule, staff, validated

from nsched_engine.solve import SolveOptions, diff, solve

OPTS = SolveOptions(workers=1, seed=0, time_limit_s=30, diagnose=False)
START = "2026-11-02"


def tail(cells: dict[str, str], start: str = "2026-10-30") -> list[dict[str, Any]]:
    return [
        {"staff_id": s, "date": d.isoformat(), "shift_code": c}
        for (s, d), c in roster(start, cells).items()
    ]


def test_history_constrains_the_first_days() -> None:
    payload = base_problem(
        staff=staff(3),
        rules=[
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
            rule(
                "night-then-night-or-post",
                "T05",
                {"kind": "sequence", "steps": [{"codes": ["N"]}, {"codes": ["N", "夜下"]}]},
            ),
            rule(
                "post-then-off",
                "T05",
                {"kind": "sequence", "steps": [{"codes": ["夜下"]}, {"codes": ["休"]}]},
            ),
            rule(
                "max-5",
                "T06",
                {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5},
            ),
            rule("night-pair", "T07", {"shifts": {"codes": ["N"]}, "min_run": 2, "max_run": 2}),
        ],
    )
    payload["history"] = {
        "tail": tail(
            {
                "S01": "A A N",  # N on 11-01 must continue: N on 11-02
                "S02": "A A A",  # 3 work days so far: at most 2 more
                "S03": "N N 夜下",  # 夜下 on 11-01 -> 休 on 11-02
            }
        )
    }

    result = solve(validated(payload), OPTS)

    assert result.status == "feasible" and result.roster is not None
    r = result.roster
    assert r[("S01", date(2026, 11, 2))] == "N"
    assert r[("S03", date(2026, 11, 2))] == "休"
    first_days = [r[("S02", date(2026, 11, d))] for d in (2, 3, 4)]
    assert sum(1 for c in first_days if c in {"A", "P", "N"}) <= 2


def test_repair_finds_the_known_minimum_change() -> None:
    base_rows = {
        "S01": "A A A A A 休 休",
        "S02": "休 休 休 休 休 A A",
        "S03": "休 休 休 休 休 休 休",
        "S04": "休 休 休 休 休 休 休",
    }
    payload = base_problem(
        staff=staff(4),
        rules=[
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1, "max": 1}),
            rule(
                "leave",
                "T04",
                {
                    "staff": {"ids": ["S01"]},
                    "ranges": [{"start": "2026-11-04", "end": "2026-11-04"}],
                },
            ),
            rule("stable", "T12", {"cell_weight": 1, "person_weight": 3}, priority="high"),
        ],
    )
    baseline = roster(START, base_rows)
    payload["baseline"] = [
        {"staff_id": s, "date": d.isoformat(), "shift_code": c} for (s, d), c in baseline.items()
    ]

    result = solve(validated(payload), OPTS)

    assert result.status == "optimal"
    # S01 must rest on 11-04 and somebody else must take that A: 2 cells, 2 people.
    assert result.measures["stable"] == 2 * 1 + 2 * 3
    changes = diff(baseline, result.roster or {})
    assert changes.changed_cells == 2 and changes.changed_people == 2
    assert {(c.staff_id, c.date, c.before) for c in changes.changes} >= {
        ("S01", date(2026, 11, 4), "A")
    }


def test_diff_lists_every_change() -> None:
    before = roster(START, {"S01": "A A 休", "S02": "P P P"})
    after = roster(START, {"S01": "A 休 休", "S02": "A P A"})

    result = diff(before, after)

    assert [(c.staff_id, c.date.day, c.before, c.after) for c in result.changes] == [
        ("S01", 3, "A", "休"),
        ("S02", 2, "P", "A"),
        ("S02", 4, "P", "A"),
    ]
    assert (result.changed_cells, result.changed_people) == (3, 2)
