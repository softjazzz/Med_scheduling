"""S30 T3: 48h full-timeline night shift interval (AC-05) and natural-month night cap (AC-06)."""

from __future__ import annotations

from datetime import date
from typing import Any

from nsched_engine.check import evaluate_schedule
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve


def _night_shifts() -> list[dict[str, Any]]:
    return [
        {
            "code": "N",
            "display_name": "夜班22-08",
            "state": "work",
            "segments": [{"start": "22:00", "end": "08:00"}],
            "paid_minutes": 600,
            "tags": ["night"],
        },
        {
            "code": "N_0759",
            "display_name": "夜班0759",
            "state": "work",
            "segments": [{"start": "07:59", "end": "15:59"}],
            "paid_minutes": 480,
            "tags": ["night"],
        },
        {
            "code": "N_0800",
            "display_name": "夜班0800",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["night"],
        },
        {
            "code": "N_0859",
            "display_name": "夜班0859",
            "state": "work",
            "segments": [{"start": "08:59", "end": "16:59"}],
            "paid_minutes": 480,
            "tags": ["night"],
        },
        {
            "code": "N_0900",
            "display_name": "夜班0900",
            "state": "work",
            "segments": [{"start": "09:00", "end": "17:00"}],
            "paid_minutes": 480,
            "tags": ["night"],
        },
        {
            "code": "N_1201",
            "display_name": "夜班1201-2201",
            "state": "work",
            "segments": [{"start": "12:01", "end": "22:01"}],
            "paid_minutes": 600,
            "tags": ["night"],
        },
        {
            "code": "N_1200",
            "display_name": "夜班1200-2200",
            "state": "work",
            "segments": [{"start": "12:00", "end": "22:00"}],
            "paid_minutes": 600,
            "tags": ["night"],
        },
        {
            "code": "N_SPLIT",
            "display_name": "组合夜班",
            "state": "work",
            "segments": [
                {"start": "20:00", "end": "00:00", "day_offset": 0},
                {"start": "04:00", "end": "09:00", "day_offset": 1},
            ],
            "paid_minutes": 540,
            "tags": ["night"],
        },
        {"code": "R", "display_name": "休", "state": "rest"},
    ]


def _make_problem(
    *,
    start: str = "2026-11-02",
    end: str = "2026-11-08",
    rules: list[dict[str, Any]],
    fixed: list[dict[str, Any]] | None = None,
    history: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start, "end": end},
        "shift_types": _night_shifts(),
        "staff": [{"id": "S01"}],
        "rules": rules,
        "fixed": fixed or [],
        "history": history or {},
    }


def _interval_rule(hours: int = 48) -> dict[str, Any]:
    return {
        "id": "r-night-48h",
        "template": "T05",
        "priority": "hard",
        "business_label": "48h夜班间隔",
        "params": {
            "kind": "min_shift_interval",
            "shifts": {"tags_any": ["night"]},
            "min_interval_hours": hours,
        },
    }


def _monthly_cap_rule(max_nights: int = 8) -> dict[str, Any]:
    return {
        "id": "r-month-cap",
        "template": "T06",
        "priority": "hard",
        "business_label": "自然月夜班上限",
        "params": {
            "basis": "shifts",
            "shifts": {"tags_any": ["night"]},
            "window": "month",
            "max": max_nights,
            "include_external_published_nights": True,
        },
    }


def test_ac05_exact_47h59m_vs_48h00m_in_horizon() -> None:
    """AC-05 Case 1: Mon N (22:00-Tue 08:00) -> Thu 07:59 fails, Thu 08:00 passes."""
    base_rest = [
        {"staff_id": "S01", "date": "2026-11-03", "shift_code": "R", "reason": "locked"},
        {"staff_id": "S01", "date": "2026-11-04", "shift_code": "R", "reason": "locked"},
        {"staff_id": "S01", "date": "2026-11-06", "shift_code": "R", "reason": "locked"},
        {"staff_id": "S01", "date": "2026-11-07", "shift_code": "R", "reason": "locked"},
        {"staff_id": "S01", "date": "2026-11-08", "shift_code": "R", "reason": "locked"},
    ]
    p_bad = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
                {
                    "staff_id": "S01",
                    "date": "2026-11-05",
                    "shift_code": "N_0759",
                    "reason": "locked",
                },
                *base_rest,
            ],
        )
    )
    assert p_bad.ok and p_bad.problem is not None
    assert solve(p_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_bad = evaluate_schedule(
        p_bad.problem,
        {
            ("S01", date(2026, 11, 2)): "N",
            ("S01", date(2026, 11, 3)): "R",
            ("S01", date(2026, 11, 4)): "R",
            ("S01", date(2026, 11, 5)): "N_0759",
            ("S01", date(2026, 11, 6)): "R",
            ("S01", date(2026, 11, 7)): "R",
            ("S01", date(2026, 11, 8)): "R",
        },
    )
    assert ev_bad.measures["r-night-48h"] == 1

    p_ok = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
                {
                    "staff_id": "S01",
                    "date": "2026-11-05",
                    "shift_code": "N_0800",
                    "reason": "locked",
                },
                *base_rest,
            ],
        )
    )
    assert p_ok.ok and p_ok.problem is not None
    assert solve(p_ok.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")


def test_ac05_cross_week_left_right_and_split_shift_and_cross_ward() -> None:
    """AC-05 Cases 2, 3, 4 + cross-ward different code."""
    # Case 2: Sunday 2026-11-01 published N (22:00-Mon 08:00) -> Wed 11-04 07:59 fails, 08:00 passes
    left_hist = {
        "external_published_nights": [
            {
                "assignment_id": "W1-SUN",
                "staff_id": "S01",
                "date": "2026-11-01",
                "shift_code": "OTHER_WARD_N",
                "segments": [{"start": "22:00", "end": "08:00"}],
                "source_ward_id": "WARD-B",
            }
        ]
    }
    p_left_bad = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            history=left_hist,
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-04",
                    "shift_code": "N_0759",
                    "reason": "locked",
                }
            ],
        )
    )
    assert p_left_bad.ok and p_left_bad.problem is not None
    assert solve(p_left_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"

    p_left_ok = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            history=left_hist,
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-04",
                    "shift_code": "N_0800",
                    "reason": "locked",
                }
            ],
        )
    )
    assert p_left_ok.ok and p_left_ok.problem is not None
    assert solve(p_left_ok.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # Case 3: Post-horizon Mon 2026-11-09 N -> Sat 12:01-22:01 fails, 12:00-22:00 passes
    right_hist = {
        "external_published_nights": [
            {
                "assignment_id": "W2-MON",
                "staff_id": "S01",
                "date": "2026-11-09",
                "shift_code": "N",
            }
        ]
    }
    p_right_bad = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            history=right_hist,
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-07",
                    "shift_code": "N_1201",
                    "reason": "locked",
                }
            ],
        )
    )
    assert p_right_bad.ok and p_right_bad.problem is not None
    assert solve(p_right_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"

    p_right_ok = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            history=right_hist,
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-07",
                    "shift_code": "N_1200",
                    "reason": "locked",
                }
            ],
        )
    )
    assert p_right_ok.ok and p_right_ok.problem is not None
    assert solve(p_right_ok.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # Case 4: Split night shift N_SPLIT (ends Tue 09:00) -> Thu 08:59 fails, Thu 09:00 passes
    p_split_bad = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-02",
                    "shift_code": "N_SPLIT",
                    "reason": "locked",
                },
                {
                    "staff_id": "S01",
                    "date": "2026-11-05",
                    "shift_code": "N_0859",
                    "reason": "locked",
                },
            ],
        )
    )
    assert p_split_bad.ok and p_split_bad.problem is not None
    assert solve(p_split_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"

    p_split_ok = parse_problem(
        _make_problem(
            rules=[_interval_rule(48)],
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-02",
                    "shift_code": "N_SPLIT",
                    "reason": "locked",
                },
                {
                    "staff_id": "S01",
                    "date": "2026-11-05",
                    "shift_code": "N_0900",
                    "reason": "locked",
                },
            ],
        )
    )
    assert p_split_ok.ok and p_split_ok.problem is not None
    assert solve(p_split_ok.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")


def test_ac06_monthly_cap_7_to_8_vs_9_and_cross_ward_and_dedup() -> None:
    """AC-06 Cases 1/3/4: 5 WARD-A + 2 WARD-B + 1 replaced = 7; +1 ok, +2 fails."""
    ext_records = (
        [
            {
                "assignment_id": f"WA-{i}",
                "staff_id": "S01",
                "date": f"2026-10-{i:02d}",
                "shift_code": "N",
                "source_ward_id": "WARD-A",
            }
            for i in range(1, 6)
        ]
        + [
            {
                "assignment_id": f"WB-{i}",
                "staff_id": "S01",
                "date": f"2026-10-{10 + i:02d}",
                "shift_code": "WB_NIGHT",
                "segments": [{"start": "22:00", "end": "08:00"}],
                "source_ward_id": "WARD-B",
            }
            for i in range(1, 3)
        ]
        + [
            {
                "assignment_id": "A-pub-8",
                "staff_id": "S01",
                "date": "2026-10-25",
                "shift_code": "N",
                "source_ward_id": "WARD-A",
            }
        ]
    )
    hist = {
        "external_published_nights": ext_records,
        "replaced_assignment_ids": ["A-pub-8"],
    }

    # +1 in Oct (total 8) -> passes
    p_8 = parse_problem(
        _make_problem(
            start="2026-10-25",
            end="2026-10-27",
            rules=[_monthly_cap_rule(8)],
            history=hist,
            fixed=[
                {"staff_id": "S01", "date": "2026-10-25", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-26", "shift_code": "R", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-27", "shift_code": "R", "reason": "locked"},
            ],
        )
    )
    assert p_8.ok and p_8.problem is not None
    assert solve(p_8.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # +2 in Oct (total 9) -> infeasible & checker amount == 1
    p_9 = parse_problem(
        _make_problem(
            start="2026-10-25",
            end="2026-10-27",
            rules=[_monthly_cap_rule(8)],
            history=hist,
            fixed=[
                {"staff_id": "S01", "date": "2026-10-25", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-26", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-27", "shift_code": "R", "reason": "locked"},
            ],
        )
    )
    assert p_9.ok and p_9.problem is not None
    assert solve(p_9.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_9 = evaluate_schedule(
        p_9.problem,
        {
            ("S01", date(2026, 10, 25)): "N",
            ("S01", date(2026, 10, 26)): "N",
            ("S01", date(2026, 10, 27)): "R",
        },
    )
    assert ev_9.measures["r-month-cap"] == 1


def test_ac06_cross_month_week_and_post_horizon_published() -> None:
    """AC-06 Cases 2 & 5: 2026-10-28..11-03 independent month balances & post-horizon nights."""
    # Oct has 7 external (balance 1); Nov has 1 external + 3 post-horizon (balance 4 for cap 8)
    ext_oct = [
        {
            "assignment_id": f"OCT-{i}",
            "staff_id": "S01",
            "date": f"2026-10-{i:02d}",
            "shift_code": "N",
        }
        for i in range(1, 8)
    ]
    ext_nov = [
        {"assignment_id": "NOV-POST-1", "staff_id": "S01", "date": "2026-11-10", "shift_code": "N"},
        {"assignment_id": "NOV-POST-2", "staff_id": "S01", "date": "2026-11-12", "shift_code": "N"},
        {"assignment_id": "NOV-POST-3", "staff_id": "S01", "date": "2026-11-14", "shift_code": "N"},
    ]
    hist = {"external_published_nights": ext_oct + ext_nov}

    # Oct gets 1 (on 10-31 overnight, attributed to Oct), Nov gets 2 (total 5 <= 8) -> passes
    p_ok = parse_problem(
        _make_problem(
            start="2026-10-28",
            end="2026-11-03",
            rules=[_monthly_cap_rule(8)],
            history=hist,
            fixed=[
                {"staff_id": "S01", "date": "2026-10-28", "shift_code": "R", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-29", "shift_code": "R", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-30", "shift_code": "R", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-31", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-01", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-03", "shift_code": "R", "reason": "locked"},
            ],
        )
    )
    assert p_ok.ok and p_ok.problem is not None
    assert solve(p_ok.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # Oct gets 2 -> fails (9 > 8), never borrows from Nov
    p_oct_over = parse_problem(
        _make_problem(
            start="2026-10-28",
            end="2026-11-03",
            rules=[_monthly_cap_rule(8)],
            history=hist,
            fixed=[
                {"staff_id": "S01", "date": "2026-10-28", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-10-31", "shift_code": "N", "reason": "locked"},
            ],
        )
    )
    assert p_oct_over.ok and p_oct_over.problem is not None
    assert solve(p_oct_over.problem, SolveOptions(diagnose=False)).status == "infeasible"

    # Nov cap=4 with 3 post-horizon nights: +1 in 11-02..11-08 passes, +2 fails
    p_post_bad = parse_problem(
        _make_problem(
            start="2026-11-02",
            end="2026-11-08",
            rules=[_monthly_cap_rule(4)],
            history={"external_published_nights": ext_nov},
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-05", "shift_code": "N", "reason": "locked"},
            ],
        )
    )
    assert p_post_bad.ok and p_post_bad.problem is not None
    assert solve(p_post_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"
