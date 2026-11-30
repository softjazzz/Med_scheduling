"""Codex Round-2A engine tests:
1. T08 mentor capacity unified per service ward (including optional PairingParams.ward_id).
5. oncall_x variable pruning preserves on-call shifts matched solely via ShiftSelector.states.
6. history.oncall_tail validated by frozen historical slot & segments even if shift_code was
   later repurposed to a primary shift.
"""

from __future__ import annotations

from datetime import date, time

from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.compile.model_builder import ModelBuilder
from nsched_engine.problem.issues import IssueCode
from nsched_engine.problem.models import OncallAssignment, Segment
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

    # Case 1 (S26 P0): T02 coverage using ONLY states=["work"], min=2 for 1 staff.
    # Standby/on-call shifts MUST NEVER count toward generic on-duty staffing coverage!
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
    assert res_t02.status == "infeasible", (
        "1 nurse with D+SB must NOT satisfy T02(states=['work'], min=2): "
        f"{res_t02.roster}, {res_t02.oncall_assignments}"
    )
    d0 = date(2026, 12, 7)
    ev_t02 = evaluate_schedule(
        parsed_t02.problem,
        {("S01", d0): "D"},
        oncall_assignments=(
            OncallAssignment(staff_id="S01", date=d0, shift_code="SB", slot="standby"),
        ),
    )
    assert any(v.rule_id == "need-2-work-by-state" for v in ev_t02.violations), ev_t02.violations

    # Case 1b: Explicit standby coverage by code AND by tag MUST be feasible with 0 violations
    for rule_id, selector in (
        ("need-sb-by-code", {"codes": ["SB"]}),
        ("need-sb-by-tag", {"tags_any": ["standby"]}),
    ):
        problem_sb = {
            "schema_version": "nsched-problem/v1",
            "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
            "shift_types": shifts,
            "staff": [{"id": "S01"}],
            "rules": [
                {
                    "id": rule_id,
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "显式备班覆盖",
                    "params": {"shifts": selector, "min": 1},
                }
            ],
        }
        parsed_sb = parse_problem(problem_sb)
        assert parsed_sb.problem is not None, parsed_sb.issues
        res_sb = solve(parsed_sb.problem, SolveOptions(time_limit_s=5))
        assert res_sb.status in ("optimal", "feasible"), res_sb.message
        assert res_sb.roster is not None
        assert any(a.shift_code == "SB" for a in res_sb.oncall_assignments)
        ev_sb = evaluate_schedule(
            parsed_sb.problem, res_sb.roster, oncall_assignments=res_sb.oncall_assignments
        )
        assert not ev_sb.violations, ev_sb.violations

    # Case 1c: Mixed explicit primary+oncall codes=["D", "SB"], min=2 with 1 staff
    # MUST NOT double-count 1 person as 2
    problem_mixed = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": shifts,
        "staff": [{"id": "S01"}],
        "rules": [
            {
                "id": "need-2-mixed",
                "template": "T02",
                "priority": "hard",
                "business_label": "混合主班不重复计人次",
                "params": {"shifts": {"codes": ["D", "SB"]}, "min": 2},
            }
        ],
    }
    parsed_mixed = parse_problem(problem_mixed)
    assert parsed_mixed.problem is not None, parsed_mixed.issues
    res_mixed = solve(parsed_mixed.problem, SolveOptions(time_limit_s=5))
    assert res_mixed.status == "infeasible", (
        "1 nurse with D+SB must NOT satisfy T02(codes=['D','SB'], min=2)"
    )
    ev_mixed = evaluate_schedule(
        parsed_mixed.problem,
        {("S01", d0): "D"},
        oncall_assignments=(
            OncallAssignment(staff_id="S01", date=d0, shift_code="SB", slot="standby"),
        ),
    )
    assert any(v.rule_id == "need-2-mixed" for v in ev_mixed.violations), ev_mixed.violations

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


def test_r3a_t02_multi_ward_states_work_excludes_oncall() -> None:
    """Multi-ward T02(ward_id='WA', states=['work'], min=2) with 1 nurse D+SB must be infeasible
    in solver and fail checker, while explicit codes=['SB'] min=1 is feasible."""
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
    d0 = date(2026, 12, 7)
    base = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "wards": [{"id": "WA", "display_name": "A区"}],
        "shift_types": shifts,
        "staff": [{"id": "S01", "home_ward_id": "WA"}],
    }
    p_work = parse_problem(
        {
            **base,
            "rules": [
                {
                    "id": "wa-need-2",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "A区在岗2人",
                    "params": {"ward_id": "WA", "shifts": {"states": ["work"]}, "min": 2},
                }
            ],
        }
    )
    assert p_work.problem is not None, p_work.issues
    res_work = solve(p_work.problem, SolveOptions(time_limit_s=5))
    assert res_work.status == "infeasible"
    ev_work = evaluate_schedule(
        p_work.problem,
        {("S01", d0): "D"},
        oncall_assignments=(
            OncallAssignment(staff_id="S01", date=d0, shift_code="SB", slot="standby"),
        ),
        ward_assignments={("S01", d0): "WA"},
    )
    assert any(v.rule_id == "wa-need-2" for v in ev_work.violations)

    p_sb = parse_problem(
        {
            **base,
            "rules": [
                {
                    "id": "wa-need-sb",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "A区备班1人",
                    "params": {"ward_id": "WA", "shifts": {"codes": ["SB"]}, "min": 1},
                }
            ],
        }
    )
    assert p_sb.problem is not None, p_sb.issues
    res_sb = solve(p_sb.problem, SolveOptions(time_limit_s=5))
    assert res_sb.status in ("optimal", "feasible")
    assert any(a.shift_code == "SB" for a in res_sb.oncall_assignments)
    ev_sb = evaluate_schedule(
        p_sb.problem,
        res_sb.roster or {},
        oncall_assignments=res_sb.oncall_assignments,
        ward_assignments=res_sb.ward_assignments,
    )
    assert not ev_sb.violations


def test_r3a_t05_sequence_requiring_oncall_is_feasible_and_inactive_oncall_zeroed() -> None:
    """(a) T05 sequence 'day 0 fixed D -> day 1 required SB' must keep SB active and solve feasible;
    (b) When SB1 is active and SB2 is inactive, SB2 must be strictly zeroed per code."""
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
            "code": "SB1",
            "display_name": "备班一",
            "state": "work",
            "slot": "standby",
            "segments": [{"start": "18:00", "end": "22:00"}],
            "paid_minutes": 0,
            "tags": ["standby"],
        },
        {
            "code": "SB2",
            "display_name": "闲置二值",
            "state": "work",
            "slot": "oncall_tier2",
            "segments": [{"start": "22:00", "end": "23:59"}],
            "paid_minutes": 0,
            "tags": ["oncall_tier2"],
        },
    ]

    # (a) Day 0 fixed D -> Day 1 required SB1 via hard T05 sequence
    prob_seq = parse_problem(
        {
            "schema_version": "nsched-problem/v1",
            "horizon": {"start": "2026-12-07", "end": "2026-12-08", "timezone": "Asia/Shanghai"},
            "shift_types": shifts,
            "staff": [{"id": "S01"}],
            "fixed": [
                {
                    "staff_id": "S01",
                    "date": "2026-12-07",
                    "shift_code": "D",
                    "reason": "locked",
                }
            ],
            "rules": [
                {
                    "id": "d-then-sb1",
                    "template": "T05",
                    "priority": "hard",
                    "business_label": "白班次日需备班一",
                    "params": {
                        "kind": "sequence",
                        "steps": [{"codes": ["D"]}, {"codes": ["SB1"]}],
                    },
                }
            ],
        }
    )
    assert prob_seq.problem is not None, prob_seq.issues
    builder_seq = ModelBuilder(prob_seq.problem)
    assert builder_seq.active_oncall_codes == ("SB1",)
    res_seq = solve(prob_seq.problem, SolveOptions(time_limit_s=5))
    assert res_seq.status in ("optimal", "feasible"), res_seq.message
    assert any(
        a.shift_code == "SB1" and a.date == date(2026, 12, 8) for a in res_seq.oncall_assignments
    )
    assert not any(a.shift_code == "SB2" for a in res_seq.oncall_assignments)
    ev_seq = evaluate_schedule(
        prob_seq.problem, res_seq.roster or {}, oncall_assignments=res_seq.oncall_assignments
    )
    assert not ev_seq.violations

    # (b) SB1 is active (T02 min=1), SB2 is inactive (only referenced by a max-only T06 / avoid)
    # Even if a soft T06 max=0 doesn't discourage SB2, SB2 must NEVER be assigned (zeroed out).
    prob_zero = parse_problem(
        {
            "schema_version": "nsched-problem/v1",
            "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
            "shift_types": shifts,
            "staff": [{"id": "S01"}],
            "rules": [
                {
                    "id": "need-sb1",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "需要备班一",
                    "params": {"shifts": {"codes": ["SB1"]}, "min": 1},
                },
                {
                    "id": "soft-forbid-off-without-sb2",
                    "template": "T06",
                    "priority": "high",
                    "business_label": "仅上限引用SB2不应激活SB2",
                    "params": {
                        "basis": "shifts",
                        "shifts": {"codes": ["SB2"]},
                        "window": "day",
                        "max": 1,
                    },
                },
            ],
        }
    )
    assert prob_zero.problem is not None, prob_zero.issues
    b_zero = ModelBuilder(prob_zero.problem)
    assert b_zero.active_oncall_codes == ("SB1",)
    # Add a synthetic T06 min=1 on SB2 is NOT present; verify SB2 cannot be chosen when solver runs
    # AND verify directly that solve zeros SB2 by testing a soft T10 fairness/prefer scenario
    res_zero = solve(prob_zero.problem, SolveOptions(time_limit_s=5))
    assert res_zero.status in ("optimal", "feasible")
    assert any(a.shift_code == "SB1" for a in res_zero.oncall_assignments)
    assert not any(a.shift_code == "SB2" for a in res_zero.oncall_assignments)

    # Stronger per-code zeroing check: SB1 is active (T02 min=1), SB2 is inactive, and a soft T10
    # fairness rule with an unbalanced ledger {"S01": 0, "S02": 1} incentivizes SB2 on S01.
    # Without per-code zeroing, CP-SAT hallucinates SB2 on S01 to reduce fairness spread to 0!
    prob_zero_hard_check = parse_problem(
        {
            "schema_version": "nsched-problem/v1",
            "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
            "shift_types": shifts,
            "staff": [{"id": "S01"}, {"id": "S02"}],
            "history": {"ledgers": {"sb2_bal": {"S01": 0, "S02": 1}}},
            "rules": [
                {
                    "id": "need-sb1",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "需要备班一",
                    "params": {"shifts": {"codes": ["SB1"]}, "min": 1},
                },
                {
                    "id": "fair-sb2",
                    "template": "T10",
                    "priority": "high",
                    "business_label": "二值历史均衡（不应激活闲置SB2）",
                    "params": {
                        "shifts": {"codes": ["SB2"]},
                        "ledger_key": "sb2_bal",
                        "max_spread": 0,
                    },
                },
            ],
        }
    )
    assert prob_zero_hard_check.problem is not None, prob_zero_hard_check.issues
    assert ModelBuilder(prob_zero_hard_check.problem).active_oncall_codes == ("SB1",)
    res_zh = solve(prob_zero_hard_check.problem, SolveOptions(time_limit_s=5))
    assert res_zh.status in ("optimal", "feasible")
    assert any(a.shift_code == "SB1" for a in res_zh.oncall_assignments)
    assert not any(a.shift_code == "SB2" for a in res_zh.oncall_assignments), (
        f"Inactive SB2 was hallucinated while SB1 was active: {res_zh.oncall_assignments}"
    )


def test_r3a_checker_respects_frozen_horizon_oncall_segments() -> None:
    """Horizon OncallAssignment with frozen segments 17:00-21:00 must trigger route_a.overlap
    against primary 08:00-18:00 even after template SB is mutated to 19:00-23:00."""
    parsed = parse_problem(
        {
            "schema_version": "nsched-problem/v1",
            "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
            "shift_types": [
                {
                    "code": "D",
                    "display_name": "长白班",
                    "state": "work",
                    "segments": [{"start": "08:00", "end": "18:00"}],
                    "paid_minutes": 600,
                    "tags": ["day"],
                },
                {
                    "code": "SB",
                    "display_name": "备班",
                    "state": "work",
                    "slot": "standby",
                    "segments": [{"start": "19:00", "end": "23:00"}],
                    "paid_minutes": 0,
                    "tags": ["standby"],
                },
                {
                    "code": "OFF",
                    "display_name": "休",
                    "state": "rest",
                    "paid_minutes": 0,
                },
            ],
            "staff": [{"id": "S01"}],
            "rules": [],
            "enforce_segment_overlap": True,
        }
    )
    assert parsed.problem is not None, parsed.issues
    d0 = date(2026, 12, 7)
    ev = evaluate_schedule(
        parsed.problem,
        {("S01", d0): "D"},
        oncall_assignments=(
            OncallAssignment(
                staff_id="S01",
                date=d0,
                shift_code="SB",
                slot="standby",
                segments=(Segment(start=time(17, 0), end=time(21, 0), day_offset=0),),
            ),
        ),
    )
    assert any(v.rule_id == "route_a.overlap" for v in ev.violations), ev.violations
