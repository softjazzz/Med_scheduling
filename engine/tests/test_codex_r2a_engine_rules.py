"""Codex Round-2A engine tests:
1. T08 mentor capacity unified per service ward (including optional PairingParams.ward_id).
5. oncall_x variable pruning preserves on-call shifts matched solely via ShiftSelector.states.
6. history.oncall_tail validated by frozen historical slot & segments even if shift_code was
   later repurposed to a primary shift.
"""

from __future__ import annotations

from datetime import date

from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.compile.model_builder import ModelBuilder
from nsched_engine.problem.issues import IssueCode
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve


def test_t08_mentor_capacity_unified_by_service_ward_blocks_4_mentees_for_1_mentor() -> None:
    """1 Ward-A mentor + 2 Ward-A interns floating to Ward B + 2 Ward-B interns on same shift
    exceeds 1:2 mentor capacity in Ward B and must be rejected by both solver and checker."""
    base_problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "wards": [
            {"id": "WA", "display_name": "A病区"},
            {"id": "WB", "display_name": "B病区"},
        ],
        "shift_types": [
            {
                "code": "D",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "OFF",
                "display_name": "休",
                "state": "rest",
                "counts_as_rest_day": True,
                "counts_as_work_day": False,
                "paid_minutes": 0,
            },
        ],
        "staff": [
            {"id": "MA", "home_ward_id": "WA", "support_ward_ids": ["WB"]},
            {
                "id": "IA1",
                "home_ward_id": "WA",
                "support_ward_ids": ["WB"],
                "counts_for_coverage": False,
            },
            {
                "id": "IA2",
                "home_ward_id": "WA",
                "support_ward_ids": ["WB"],
                "counts_for_coverage": False,
            },
            {"id": "IB1", "home_ward_id": "WB", "counts_for_coverage": False},
            {"id": "IB2", "home_ward_id": "WB", "counts_for_coverage": False},
        ],
        "rules": [
            {
                "id": "wb-mentor-cap",
                "template": "T08",
                "priority": "hard",
                "business_label": "B病区统一带教容量1:2",
                "params": {
                    "ward_id": "WB",
                    "staff_a": {"ids": ["IA1", "IA2", "IB1", "IB2"]},
                    "staff_b": {"ids": ["MA"]},
                    "shifts": {"codes": ["D"]},
                    "mode": "mentor",
                    "max_mentees_per_mentor": 2,
                },
            },
            {
                "id": "wa-mentor-cap",
                "template": "T08",
                "priority": "hard",
                "business_label": "A病区统一带教容量1:1",
                "params": {
                    "ward_id": "WA",
                    "staff_a": {"ids": ["IA1", "IA2"]},
                    "staff_b": {"ids": ["MA"]},
                    "shifts": {"codes": ["D"]},
                    "mode": "mentor",
                    "max_mentees_per_mentor": 1,
                },
            },
        ],
    }

    # Subcase A: Force 1 mentor + 4 interns (2 from WA + 2 from WB) all on D in WB -> infeasible
    infeasible_data = {
        **base_problem,
        "fixed": [
            {
                "staff_id": "MA",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
            {
                "staff_id": "IA1",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
            {
                "staff_id": "IA2",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
            {
                "staff_id": "IB1",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
            {
                "staff_id": "IB2",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
        ],
    }
    parsed_inf = parse_problem(infeasible_data)
    assert parsed_inf.problem is not None, parsed_inf.issues
    res_inf = solve(parsed_inf.problem, SolveOptions(time_limit_s=5))
    assert res_inf.status == "infeasible"

    d0 = date(2026, 12, 7)
    bad_roster = {
        ("MA", d0): "D",
        ("IA1", d0): "D",
        ("IA2", d0): "D",
        ("IB1", d0): "D",
        ("IB2", d0): "D",
    }
    bad_wards = {
        ("MA", d0): "WB",
        ("IA1", d0): "WB",
        ("IA2", d0): "WB",
        ("IB1", d0): "WB",
        ("IB2", d0): "WB",
    }
    ev_bad = evaluate_schedule(parsed_inf.problem, bad_roster, ward_assignments=bad_wards)
    assert any(v.rule_id == "wb-mentor-cap" and v.amount == 2 for v in ev_bad.violations)
    assert not any(v.rule_id == "wa-mentor-cap" for v in ev_bad.violations)

    # Subcase B: 1 mentor + 2 interns (1 from WA + 1 from WB) in WB -> feasible & 0 violations
    feasible_data = {
        **base_problem,
        "fixed": [
            {
                "staff_id": "MA",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
            {
                "staff_id": "IA1",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
            {"staff_id": "IA2", "date": "2026-12-07", "shift_code": "OFF", "reason": "locked"},
            {
                "staff_id": "IB1",
                "date": "2026-12-07",
                "shift_code": "D",
                "ward_id": "WB",
                "reason": "locked",
            },
            {"staff_id": "IB2", "date": "2026-12-07", "shift_code": "OFF", "reason": "locked"},
        ],
    }
    parsed_ok = parse_problem(feasible_data)
    assert parsed_ok.problem is not None, parsed_ok.issues
    res_ok = solve(parsed_ok.problem, SolveOptions(time_limit_s=5))
    assert res_ok.status in ("optimal", "feasible")
    assert res_ok.roster is not None
    ev_ok = evaluate_schedule(
        parsed_ok.problem,
        res_ok.roster,
        oncall_assignments=res_ok.oncall_assignments,
        ward_assignments=res_ok.ward_assignments,
    )
    assert not ev_ok.violations

    # Subcase C: Unknown ward_id on T08 rejected at validation time
    bad_ward_data = {
        **base_problem,
        "rules": [
            {
                "id": "bad-ward",
                "template": "T08",
                "priority": "hard",
                "business_label": "未知病区",
                "params": {
                    "ward_id": "W_MISSING",
                    "staff_a": {"ids": ["IA1"]},
                    "staff_b": {"ids": ["MA"]},
                    "shifts": {"codes": ["D"]},
                    "mode": "mentor",
                    "max_mentees_per_mentor": 2,
                },
            }
        ],
    }
    parsed_bad = parse_problem(bad_ward_data)
    assert parsed_bad.problem is None
    assert any(iss.code == IssueCode.UNKNOWN_WARD for iss in parsed_bad.issues)


def test_oncall_not_pruned_when_selected_only_by_states() -> None:
    """Rules selecting shifts solely via ShiftSelector.states (no codes/tags/sites/oncall_fixed)
    must keep matching on-call shifts active and agree with checker."""
    shifts = [
        {
            "code": "D",
            "display_name": "白班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "OFF",
            "display_name": "休",
            "state": "rest",
            "counts_as_rest_day": True,
            "counts_as_work_day": False,
            "paid_minutes": 0,
        },
        {
            "code": "__ONCALL_ONLY__",
            "display_name": "仅听班无主班",
            "state": "oncall_only",
            "counts_as_rest_day": False,
            "counts_as_work_day": False,
            "paid_minutes": 0,
        },
        {
            "code": "SB",
            "display_name": "备班",
            "state": "work",
            "slot": "standby",
            "segments": [{"start": "18:00", "end": "23:00"}],
            "paid_minutes": 0,
            "tags": ["standby"],
        },
    ]

    # Case 1: T02 coverage using ONLY states=["work"], min=2 for 1 staff -> requires D + SB
    problem_t02 = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": shifts,
        "staff": [{"id": "S01"}],
        "rules": [
            {
                "id": "need-2-work-by-state",
                "template": "T02",
                "priority": "hard",
                "business_label": "仅按states统计在岗班次",
                "params": {
                    "shifts": {"states": ["work"]},
                    "min": 2,
                },
            }
        ],
    }
    parsed_t02 = parse_problem(problem_t02)
    assert parsed_t02.problem is not None, parsed_t02.issues
    res_t02 = solve(parsed_t02.problem, SolveOptions(time_limit_s=5))
    assert res_t02.status in ("optimal", "feasible"), res_t02.message
    assert res_t02.roster is not None
    assert any(a.shift_code == "SB" for a in res_t02.oncall_assignments)
    ev_t02 = evaluate_schedule(
        parsed_t02.problem, res_t02.roster, oncall_assignments=res_t02.oncall_assignments
    )
    assert not ev_t02.violations

    # Case 2: T06 counter using ONLY states=["work"], min=2 in day window -> requires D + SB
    problem_t06 = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": shifts,
        "staff": [{"id": "S01"}],
        "rules": [
            {
                "id": "daily-2-work-by-state",
                "template": "T06",
                "priority": "hard",
                "business_label": "仅按states要求单日两班",
                "params": {
                    "basis": "shifts",
                    "shifts": {"states": ["work"]},
                    "window": "day",
                    "min": 2,
                },
            }
        ],
    }
    parsed_t06 = parse_problem(problem_t06)
    assert parsed_t06.problem is not None, parsed_t06.issues
    res_t06 = solve(parsed_t06.problem, SolveOptions(time_limit_s=5))
    assert res_t06.status in ("optimal", "feasible"), res_t06.message
    assert res_t06.roster is not None
    assert any(a.shift_code == "SB" for a in res_t06.oncall_assignments)
    ev_t06 = evaluate_schedule(
        parsed_t06.problem, res_t06.roster, oncall_assignments=res_t06.oncall_assignments
    )
    assert not ev_t06.violations

    # Case 3: Negative control — idle catalog SB with primary T02, max-only T06,
    # T08 mentor (referencing catalog work shifts including SB), and T05 sequence stays pruned
    problem_idle = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-08", "timezone": "Asia/Shanghai"},
        "shift_types": shifts,
        "staff": [{"id": "S01"}, {"id": "I01", "counts_for_coverage": False}],
        "rules": [
            {
                "id": "need-d",
                "template": "T02",
                "priority": "hard",
                "business_label": "白班1人",
                "params": {"shifts": {"codes": ["D"]}, "min": 1},
            },
            {
                "id": "cap-work",
                "template": "T06",
                "priority": "hard",
                "business_label": "单日工时上限",
                "params": {"basis": "minutes", "window": "day", "max": 960},
            },
            {
                "id": "gov-mentor-with-sb",
                "template": "T08",
                "priority": "hard",
                "business_label": "带教容量（含目录备班码）",
                "params": {
                    "staff_a": {"ids": ["I01"]},
                    "staff_b": {"ids": ["S01"]},
                    "shifts": {"codes": ["D", "SB"]},
                    "mode": "mentor",
                    "max_mentees_per_mentor": 2,
                },
            },
            {
                "id": "seq-sb",
                "template": "T05",
                "priority": "low",
                "business_label": "序列软规则",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["SB"]}, {"codes": ["OFF"]}],
                },
            },
            {
                "id": "fair-weekends",
                "template": "T10",
                "priority": "high",
                "business_label": "周末公平（默认模板含states:work）",
                "params": {
                    "shifts": {"states": ["work"]},
                    "max_spread": 1,
                },
            },
        ],
    }
    parsed_idle = parse_problem(problem_idle)
    assert parsed_idle.problem is not None, parsed_idle.issues
    builder_idle = ModelBuilder(parsed_idle.problem)
    assert builder_idle.active_oncall_codes == ()
    res_idle = solve(parsed_idle.problem, SolveOptions(time_limit_s=5))
    assert res_idle.status in ("optimal", "feasible")
    assert not res_idle.oncall_assignments


def test_oncall_tail_frozen_slot_and_segments_after_shift_repurposed_to_primary() -> None:
    """When last week's tier-2 shift code OC2 is changed to a primary shift next week,
    history.oncall_tail with frozen segments must still validate, enforce cross-midnight
    overlap, and NOT be confused with next week's primary OC2 in T06 counters."""
    problem_data = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": [
            {
                "code": "D",
                "display_name": "早白班",
                "state": "work",
                "segments": [{"start": "07:30", "end": "15:30"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "OC2",
                "display_name": "改为主班的同码班",
                "state": "work",
                "slot": "primary",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "OFF",
                "display_name": "休",
                "state": "rest",
                "counts_as_rest_day": True,
                "counts_as_work_day": False,
                "paid_minutes": 0,
            },
        ],
        "staff": [{"id": "S01"}],
        "rules": [
            {
                "id": "need-work",
                "template": "T02",
                "priority": "hard",
                "business_label": "需排主班",
                "params": {"shifts": {"codes": ["D", "OC2"]}, "min": 1},
            },
            {
                "id": "primary-oc2-cap",
                "template": "T06",
                "priority": "hard",
                "business_label": "近2天同码主班最多1次",
                "params": {
                    "basis": "shifts",
                    "shifts": {"codes": ["OC2"]},
                    "window": "rolling",
                    "window_days": 2,
                    "max": 1,
                },
            },
        ],
        "history": {
            "oncall_tail": [
                {
                    "staff_id": "S01",
                    "date": "2026-12-06",
                    "shift_code": "OC2",
                    "slot": "oncall_tier2",
                    "segments": [{"start": "22:00", "end": "08:00"}],
                }
            ]
        },
        "enforce_segment_overlap": True,
    }

    parsed = parse_problem(problem_data)
    assert parsed.problem is not None, parsed.issues

    # Solver must avoid D (07:30 overlaps 22:00-08:00) and assign primary OC2 (08:00-16:00)
    res = solve(parsed.problem, SolveOptions(time_limit_s=5))
    assert res.status in ("optimal", "feasible"), res.message
    assert res.roster is not None
    d0 = date(2026, 12, 7)
    assert res.roster[("S01", d0)] == "OC2"

    # Checker must agree: OC2 (08:00-16:00) has 0 violations, D (07:30-15:30) triggers overlap
    ev_ok = evaluate_schedule(parsed.problem, {("S01", d0): "OC2"})
    assert not ev_ok.violations
    ev_overlap = evaluate_schedule(parsed.problem, {("S01", d0): "D"})
    assert any(v.rule_id == "route_a.overlap" for v in ev_overlap.violations)
