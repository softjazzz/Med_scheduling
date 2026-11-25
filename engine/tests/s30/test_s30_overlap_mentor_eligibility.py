"""S30 T2: full timeline overlap, mentor capacity, intern coverage exclusion,
date-ranged eligibility (primary + on-call), daily work minutes cap, and rest semantics."""

from __future__ import annotations

from datetime import date
from typing import Any

from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.problem.models import OncallAssignment
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve


def _route_a_shifts() -> list[dict[str, Any]]:
    return [
        {
            "code": "A",
            "display_name": "白班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "E",
            "display_name": "早班",
            "state": "work",
            "segments": [{"start": "07:30", "end": "15:30"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "N",
            "display_name": "夜班",
            "state": "work",
            "segments": [{"start": "22:00", "end": "08:00"}],
            "paid_minutes": 600,
            "tags": ["night"],
        },
        {
            "code": "LONG12",
            "display_name": "组合12h",
            "state": "work",
            "segments": [
                {"start": "08:00", "end": "12:00"},
                {"start": "14:00", "end": "22:00"},
            ],
            "paid_minutes": 720,
            "tags": ["day"],
        },
        {
            "code": "LONG13",
            "display_name": "超长13h",
            "state": "work",
            "segments": [{"start": "07:00", "end": "20:00"}],
            "paid_minutes": 780,
            "tags": ["day"],
        },
        {"code": "R", "display_name": "休", "state": "rest"},
        {
            "code": "OC",
            "display_name": "仅听班",
            "state": "oncall_only",
            "slot": "primary",
            "counts_as_rest_day": False,
            "counts_as_work_day": False,
        },
        {
            "code": "SB",
            "display_name": "备班",
            "state": "work",
            "slot": "standby",
            "segments": [{"start": "16:00", "end": "20:00"}],
            "paid_minutes": 0,
            "tags": ["oncall"],
        },
        {
            "code": "SB_NEXT_OVERLAP",
            "display_name": "次日早备班重叠",
            "state": "work",
            "slot": "standby",
            "segments": [{"start": "07:59", "end": "12:00", "day_offset": 1}],
            "paid_minutes": 0,
            "tags": ["oncall"],
        },
        {
            "code": "SB_NEXT_OK",
            "display_name": "次日早备班相接",
            "state": "work",
            "slot": "standby",
            "segments": [{"start": "08:00", "end": "12:00", "day_offset": 1}],
            "paid_minutes": 0,
            "tags": ["oncall"],
        },
        {
            "code": "T2",
            "display_name": "二值",
            "state": "work",
            "slot": "oncall_tier2",
            "segments": [{"start": "18:00", "end": "21:00"}],
            "paid_minutes": 0,
            "tags": ["oncall"],
        },
        {
            "code": "T3",
            "display_name": "三值",
            "state": "work",
            "slot": "oncall_tier3",
            "segments": [{"start": "08:00", "end": "12:00"}],
            "paid_minutes": 0,
            "tags": ["oncall"],
        },
    ]


def _problem(
    *,
    start: str = "2026-11-02",
    end: str = "2026-11-03",
    staff: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
    fixed: list[dict[str, Any]] | None = None,
    oncall_fixed: list[dict[str, Any]] | None = None,
    history: dict[str, Any] | None = None,
    emergency_allow_tier2_tier3: bool = False,
    enforce_segment_overlap: bool = True,
) -> dict[str, Any]:
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start, "end": end},
        "shift_types": _route_a_shifts(),
        "staff": staff or [{"id": "S01", "labels": ["senior"]}],
        "rules": rules or [],
        "fixed": fixed or [],
        "oncall_fixed": oncall_fixed or [],
        "history": history or {},
        "emergency_allow_tier2_tier3": emergency_allow_tier2_tier3,
        "enforce_segment_overlap": enforce_segment_overlap,
    }


def test_ac01_cross_midnight_primary_primary_and_history_overlap() -> None:
    """AC-01: N (22:00-08:00) on Mon + E (07:30-15:30) on Tue overlaps 30m; A (08:00-16:00) ok."""
    # Case 1: primary N on Mon + primary E on Tue -> infeasible & checker reports route_a.overlap
    p_bad = parse_problem(
        _problem(
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-03", "shift_code": "E", "reason": "locked"},
            ]
        )
    )
    assert p_bad.ok and p_bad.problem is not None
    res_bad = solve(p_bad.problem, SolveOptions(diagnose=False))
    assert res_bad.status == "infeasible"
    ev_bad = evaluate_schedule(
        p_bad.problem,
        {("S01", date(2026, 11, 2)): "N", ("S01", date(2026, 11, 3)): "E"},
    )
    assert any(v.rule_id == "route_a.overlap" for v in ev_bad.violations)

    # Case 2: primary N on Mon + primary A (08:00-16:00) on Tue -> abutting, valid
    p_ok = parse_problem(
        _problem(
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-03", "shift_code": "A", "reason": "locked"},
            ]
        )
    )
    assert p_ok.ok and p_ok.problem is not None
    res_ok = solve(p_ok.problem, SolveOptions(diagnose=False))
    assert res_ok.status in ("feasible", "optimal")
    ev_ok = evaluate_schedule(
        p_ok.problem,
        {("S01", date(2026, 11, 2)): "N", ("S01", date(2026, 11, 3)): "A"},
    )
    assert not ev_ok.violations

    # Case 3: same-day N (22:00-next 08:00) + SB_NEXT_OVERLAP (day_offset=1 07:59-12:00) -> overlap
    p_oc_bad = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"}
            ],
            oncall_fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-02",
                    "shift_code": "SB_NEXT_OVERLAP",
                    "slot": "standby",
                }
            ],
        )
    )
    assert p_oc_bad.ok and p_oc_bad.problem is not None
    assert solve(p_oc_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"

    p_oc_ok = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"}
            ],
            oncall_fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-02",
                    "shift_code": "SB_NEXT_OK",
                    "slot": "standby",
                }
            ],
        )
    )
    assert p_oc_ok.ok and p_oc_ok.problem is not None
    assert solve(p_oc_ok.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # Case 4: history.tail N on 2026-11-01 overlaps 2026-11-02 E (07:30-15:30)
    p_hist_bad = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            history={"tail": [{"staff_id": "S01", "date": "2026-11-01", "shift_code": "N"}]},
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "E", "reason": "locked"}
            ],
        )
    )
    assert p_hist_bad.ok and p_hist_bad.problem is not None
    assert solve(p_hist_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_hist = evaluate_schedule(p_hist_bad.problem, {("S01", date(2026, 11, 2)): "E"})
    assert any(v.rule_id == "route_a.overlap" for v in ev_hist.violations)


def test_ac01_emergency_toggle_tier2_tier3() -> None:
    """AC-01: T2+T3 blocked when emergency toggle is False, allowed when True."""
    common_kwargs: dict[str, Any] = dict(
        start="2026-11-02",
        end="2026-11-02",
        fixed=[{"staff_id": "S01", "date": "2026-11-02", "shift_code": "OC", "reason": "locked"}],
        oncall_fixed=[
            {"staff_id": "S01", "date": "2026-11-02", "shift_code": "T2", "slot": "oncall_tier2"},
            {"staff_id": "S01", "date": "2026-11-02", "shift_code": "T3", "slot": "oncall_tier3"},
        ],
    )
    p_off = parse_problem(_problem(**common_kwargs, emergency_allow_tier2_tier3=False))
    assert p_off.ok and p_off.problem is not None
    assert solve(p_off.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_off = evaluate_schedule(
        p_off.problem,
        {("S01", date(2026, 11, 2)): "OC"},
        oncall_assignments=[
            OncallAssignment(
                staff_id="S01", date=date(2026, 11, 2), shift_code="T2", slot="oncall_tier2"
            ),
            OncallAssignment(
                staff_id="S01", date=date(2026, 11, 2), shift_code="T3", slot="oncall_tier3"
            ),
        ],
    )
    assert any(v.rule_id == "route_a.emergency_required" for v in ev_off.violations)

    p_on = parse_problem(_problem(**common_kwargs, emergency_allow_tier2_tier3=True))
    assert p_on.ok and p_on.problem is not None
    assert solve(p_on.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")


def test_ac02_mentor_capacity_and_intern_coverage_exclusion() -> None:
    """AC-02: 1 mentor <= 2 interns (3 fails, 0 mentor fails); interns excluded from T02."""
    staff = [
        {"id": "M1", "labels": ["mentor"]},
        {"id": "M2", "labels": ["mentor"]},
        {"id": "I1", "labels": ["intern"], "counts_for_coverage": False},
        {"id": "I2", "labels": ["intern"], "counts_for_coverage": False},
        {"id": "I3", "labels": ["intern"], "counts_for_coverage": False},
    ]
    mentor_rule = {
        "id": "r-mentor-1to2",
        "template": "T08",
        "priority": "hard",
        "business_label": "带教1师最多带2人",
        "params": {
            "staff_a": {"labels_any": ["intern"]},
            "staff_b": {"labels_any": ["mentor"]},
            "shifts": {"codes": ["A"]},
            "mode": "mentor",
            "max_mentees_per_mentor": 2,
        },
    }

    # 1 mentor + 2 interns -> OK
    p_1_2 = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            staff=staff,
            rules=[mentor_rule],
            fixed=[
                {"staff_id": "M1", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "M2", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
                {"staff_id": "I1", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "I2", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "I3", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
            ],
        )
    )
    assert p_1_2.ok and p_1_2.problem is not None
    assert solve(p_1_2.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # 1 mentor + 3 interns -> infeasible & checker amount == 1
    p_1_3 = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            staff=staff,
            rules=[mentor_rule],
            fixed=[
                {"staff_id": "M1", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "M2", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
                {"staff_id": "I1", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "I2", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "I3", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
            ],
        )
    )
    assert p_1_3.ok and p_1_3.problem is not None
    assert solve(p_1_3.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_1_3 = evaluate_schedule(
        p_1_3.problem,
        {
            ("M1", date(2026, 11, 2)): "A",
            ("M2", date(2026, 11, 2)): "R",
            ("I1", date(2026, 11, 2)): "A",
            ("I2", date(2026, 11, 2)): "A",
            ("I3", date(2026, 11, 2)): "A",
        },
    )
    assert ev_1_3.measures["r-mentor-1to2"] == 1

    # 0 mentors + 1 intern -> infeasible
    p_0_1 = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            staff=staff,
            rules=[mentor_rule],
            fixed=[
                {"staff_id": "M1", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
                {"staff_id": "M2", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
                {"staff_id": "I1", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "I2", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
                {"staff_id": "I3", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
            ],
        )
    )
    assert p_0_1.ok and p_0_1.problem is not None
    assert solve(p_0_1.problem, SolveOptions(diagnose=False)).status == "infeasible"

    # T02 coverage: min=2 on A; 1 regular + 2 interns -> shortfall 1
    cov_rule = {
        "id": "r-cov-a",
        "template": "T02",
        "priority": "hard",
        "business_label": "白班至少2正式护士",
        "params": {"shifts": {"codes": ["A"]}, "min": 2},
    }
    p_cov_bad = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            staff=staff,
            rules=[cov_rule],
            fixed=[
                {"staff_id": "M1", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "M2", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
                {"staff_id": "I1", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "I2", "date": "2026-11-02", "shift_code": "A", "reason": "locked"},
                {"staff_id": "I3", "date": "2026-11-02", "shift_code": "R", "reason": "locked"},
            ],
        )
    )
    assert p_cov_bad.ok and p_cov_bad.problem is not None
    assert solve(p_cov_bad.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_cov = evaluate_schedule(
        p_cov_bad.problem,
        {
            ("M1", date(2026, 11, 2)): "A",
            ("M2", date(2026, 11, 2)): "R",
            ("I1", date(2026, 11, 2)): "A",
            ("I2", date(2026, 11, 2)): "A",
            ("I3", date(2026, 11, 2)): "R",
        },
    )
    assert ev_cov.measures["r-cov-a"] == 1


def test_ac03_ranged_eligibility_primary_and_oncall() -> None:
    """AC-03: [2026-11-03, 2026-11-05] blocks N and T2 inside range, allows 11-02 and 11-06."""
    elig_rule = {
        "id": "r-restrict",
        "template": "T03",
        "priority": "hard",
        "business_label": "受限班次禁排",
        "params": {
            "staff": {"ids": ["S01"]},
            "shifts": {"codes": ["N", "T2"]},
            "mode": "deny",
            "ranges": [{"start": "2026-11-03", "end": "2026-11-05"}],
        },
    }

    # Outside range: 11-02 (N) and 11-06 (OC + T2) -> allowed
    p_out = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-06",
            rules=[elig_rule],
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-03", "shift_code": "R", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-04", "shift_code": "R", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-05", "shift_code": "R", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-06", "shift_code": "OC", "reason": "locked"},
            ],
            oncall_fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-06",
                    "shift_code": "T2",
                    "slot": "oncall_tier2",
                }
            ],
        )
    )
    assert p_out.ok and p_out.problem is not None
    assert solve(p_out.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # Inside range: 11-03 primary N -> blocked
    p_in_n = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-06",
            rules=[elig_rule],
            fixed=[
                {"staff_id": "S01", "date": "2026-11-03", "shift_code": "N", "reason": "locked"}
            ],
        )
    )
    assert p_in_n.ok and p_in_n.problem is not None
    assert solve(p_in_n.problem, SolveOptions(diagnose=False)).status == "infeasible"

    # Inside range: 11-05 on-call T2 -> blocked!
    p_in_t2 = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-06",
            rules=[elig_rule],
            fixed=[
                {"staff_id": "S01", "date": "2026-11-05", "shift_code": "OC", "reason": "locked"}
            ],
            oncall_fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-05",
                    "shift_code": "T2",
                    "slot": "oncall_tier2",
                }
            ],
        )
    )
    assert p_in_t2.ok and p_in_t2.problem is not None
    assert solve(p_in_t2.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_t2 = evaluate_schedule(
        p_in_t2.problem,
        {
            ("S01", date(2026, 11, 2)): "R",
            ("S01", date(2026, 11, 3)): "R",
            ("S01", date(2026, 11, 4)): "R",
            ("S01", date(2026, 11, 5)): "OC",
            ("S01", date(2026, 11, 6)): "R",
        },
        oncall_assignments=[
            OncallAssignment(
                staff_id="S01", date=date(2026, 11, 5), shift_code="T2", slot="oncall_tier2"
            )
        ],
    )
    assert any(
        v.rule_id == "r-restrict" and v.dates == (date(2026, 11, 5),) for v in ev_t2.violations
    )


def test_ac04_daily_work_minutes_cap_and_oncall_not_rest() -> None:
    """AC-04: 720m passes, 780m fails (amount=60), A+T2=480m passes; OC+R != 2 rest days."""
    daily_cap_rule = {
        "id": "r-day-720",
        "template": "T06",
        "priority": "hard",
        "business_label": "单日工时上限720分",
        "params": {"basis": "minutes", "window": "day", "max": 720},
    }

    # 720m passes
    p_720 = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            rules=[daily_cap_rule],
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-02",
                    "shift_code": "LONG12",
                    "reason": "locked",
                }
            ],
        )
    )
    assert p_720.ok and p_720.problem is not None
    assert solve(p_720.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # 780m fails with excess 60
    p_780 = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            rules=[daily_cap_rule],
            fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-02",
                    "shift_code": "LONG13",
                    "reason": "locked",
                }
            ],
        )
    )
    assert p_780.ok and p_780.problem is not None
    assert solve(p_780.problem, SolveOptions(diagnose=False)).status == "infeasible"
    ev_780 = evaluate_schedule(p_780.problem, {("S01", date(2026, 11, 2)): "LONG13"})
    assert ev_780.measures["r-day-720"] == 60

    # A (480) + T2 (0) passes
    p_a_t2 = parse_problem(
        _problem(
            start="2026-11-02",
            end="2026-11-02",
            rules=[daily_cap_rule],
            fixed=[
                {"staff_id": "S01", "date": "2026-11-02", "shift_code": "A", "reason": "locked"}
            ],
            oncall_fixed=[
                {
                    "staff_id": "S01",
                    "date": "2026-11-02",
                    "shift_code": "T2",
                    "slot": "oncall_tier2",
                }
            ],
        )
    )
    assert p_a_t2.ok and p_a_t2.problem is not None
    assert solve(p_a_t2.problem, SolveOptions(diagnose=False)).status in ("feasible", "optimal")

    # On-call only day does not count as rest day
    rest_rule = {
        "id": "r-rest-2",
        "template": "T06",
        "priority": "hard",
        "business_label": "至少2天休息",
        "params": {"basis": "rest_days", "window": "horizon", "min": 2},
    }
    p_rest = parse_problem(
        _problem(
            start="2026-11-07",
            end="2026-11-08",
            rules=[rest_rule],
            fixed=[
                {"staff_id": "S01", "date": "2026-11-07", "shift_code": "OC", "reason": "locked"},
                {"staff_id": "S01", "date": "2026-11-08", "shift_code": "R", "reason": "locked"},
            ],
            oncall_fixed=[
                {"staff_id": "S01", "date": "2026-11-07", "shift_code": "SB", "slot": "standby"}
            ],
        )
    )
    assert p_rest.ok and p_rest.problem is not None
    assert solve(p_rest.problem, SolveOptions(diagnose=False)).status == "infeasible"
