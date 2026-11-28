"""Codex Audit Batch 1A engine tests: P0-04 (T04 oncall + history.oncall_tail),
P0-05 (frozen external_published_nights after shift mutation), and P1-07 (ShiftType.ward_id).
"""

from __future__ import annotations

from datetime import date

from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.problem.models import OncallAssignment
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve


def _base_shifts() -> list[dict]:
    return [
        {
            "code": "D",
            "display_name": "白班",
            "state": "work",
            "segments": [{"start": "07:30", "end": "15:30"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "D8",
            "display_name": "晚白班",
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
            "segments": [{"start": "22:00", "end": "08:00"}],
            "paid_minutes": 0,
            "tags": ["standby"],
        },
        {
            "code": "OC2",
            "display_name": "二值",
            "state": "work",
            "slot": "oncall_tier2",
            "segments": [{"start": "22:00", "end": "08:00"}],
            "paid_minutes": 0,
            "tags": ["oncall_tier2"],
        },
    ]


def test_p0_04_t04_leave_forbids_oncall_in_solver_and_checker() -> None:
    """T04 leave day must forbid both primary work shifts and all on-call slots."""
    problem_data = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": _base_shifts(),
        "staff": [{"id": "S01"}],
        "rules": [
            {
                "id": "leave-s01",
                "template": "T04",
                "priority": "hard",
                "business_label": "请假",
                "params": {
                    "staff": {"ids": ["S01"]},
                    "ranges": [{"start": "2026-12-07", "end": "2026-12-07"}],
                    "kind": "leave",
                },
            },
            {
                "id": "need-oc2",
                "template": "T02",
                "priority": "hard",
                "business_label": "必排二值",
                "params": {
                    "shifts": {"codes": ["OC2"]},
                    "min": 1,
                },
            },
        ],
    }
    parsed = parse_problem(problem_data)
    assert parsed.ok and parsed.problem is not None

    # Solver must find infeasible because S01 is on leave and cannot take OC2.
    res = solve(parsed.problem, SolveOptions(diagnose=False))
    assert res.status == "infeasible", (
        f"Expected infeasible, got {res.status}: {res.oncall_assignments}"
    )

    # Checker must flag T04 violation if S01 is given ONCALL_ONLY + OC2 on leave day.
    ev = evaluate_schedule(
        parsed.problem,
        {("S01", date(2026, 12, 7)): "__ONCALL_ONLY__"},
        oncall_assignments=(
            OncallAssignment(
                staff_id="S01",
                date=date(2026, 12, 7),
                shift_code="OC2",
                slot="oncall_tier2",
            ),
        ),
    )
    assert any(v.rule_id == "leave-s01" and v.staff_id == "S01" for v in ev.violations), (
        ev.violations
    )


def test_p0_04_t04_leave_assigns_oncall_to_other_staff() -> None:
    """When S01 is on leave and S02 is available, mandatory standby/tier2 goes to S02."""
    problem_data = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": _base_shifts(),
        "staff": [{"id": "S01"}, {"id": "S02"}],
        "rules": [
            {
                "id": "leave-s01",
                "template": "T04",
                "priority": "hard",
                "business_label": "请假",
                "params": {
                    "staff": {"ids": ["S01"]},
                    "ranges": [{"start": "2026-12-07", "end": "2026-12-07"}],
                    "kind": "leave",
                },
            },
            {
                "id": "need-sb",
                "template": "T02",
                "priority": "hard",
                "business_label": "必排备班",
                "params": {"shifts": {"codes": ["SB"]}, "min": 1},
            },
        ],
    }
    parsed = parse_problem(problem_data)
    assert parsed.ok and parsed.problem is not None
    res = solve(parsed.problem, SolveOptions(diagnose=False))
    assert res.status in ("optimal", "feasible") and res.roster is not None
    assert all(a.staff_id == "S02" for a in res.oncall_assignments)
    assert len(res.oncall_assignments) == 1
    ev = evaluate_schedule(parsed.problem, res.roster, oncall_assignments=res.oncall_assignments)
    assert not ev.violations


def test_p0_04_history_oncall_tail_frozen_segments_block_cross_week_overlap() -> None:
    """Cross-midnight oncall in history.oncall_tail (with frozen segments) must block overlapping
    Monday shift even if the current shift definition was changed or removed."""
    shifts = [
        {
            "code": "D",
            "display_name": "早白班",
            "state": "work",
            "segments": [{"start": "07:30", "end": "15:30"}],
            "paid_minutes": 480,
        },
        {
            "code": "D8",
            "display_name": "正白班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
        },
        {
            "code": "OFF",
            "display_name": "休",
            "state": "rest",
            "counts_as_rest_day": True,
            "counts_as_work_day": False,
            "paid_minutes": 0,
        },
    ]
    # Sunday 2026-12-06 had frozen oncall 22:00-08:00 (not even present in current shift_types!)
    history = {
        "oncall_tail": [
            {
                "staff_id": "S01",
                "date": "2026-12-06",
                "shift_code": "OLD_OC2",
                "slot": "oncall_tier2",
                "segments": [{"start": "22:00", "end": "08:00"}],
            }
        ]
    }
    bad_data = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "shift_types": shifts,
        "staff": [{"id": "S01"}],
        "fixed": [{"staff_id": "S01", "date": "2026-12-07", "shift_code": "D", "reason": "locked"}],
        "history": history,
    }
    parsed_bad = parse_problem(bad_data)
    assert parsed_bad.ok and parsed_bad.problem is not None, parsed_bad.issues

    # Solver must reject overlapping D (07:30-15:30) on Monday.
    res_bad = solve(parsed_bad.problem, SolveOptions(diagnose=False))
    assert res_bad.status == "infeasible"

    # Checker must flag route_a.overlap for Monday D (07:30-15:30), but allow D8 (08:00-16:00).
    ev_bad = evaluate_schedule(parsed_bad.problem, {("S01", date(2026, 12, 7)): "D"})
    assert any(v.rule_id == "route_a.overlap" for v in ev_bad.violations), ev_bad.violations

    ok_data = dict(bad_data)
    ok_data["fixed"] = [
        {"staff_id": "S01", "date": "2026-12-07", "shift_code": "D8", "reason": "locked"}
    ]
    parsed_ok = parse_problem(ok_data)
    assert parsed_ok.ok and parsed_ok.problem is not None
    res_ok = solve(parsed_ok.problem, SolveOptions(diagnose=False))
    assert res_ok.status in ("optimal", "feasible") and res_ok.roster is not None
    ev_ok = evaluate_schedule(parsed_ok.problem, res_ok.roster)
    assert not ev_ok.violations


def test_p0_05_frozen_external_night_survives_same_code_mutation_to_day() -> None:
    """When historical night code 'N' is later mutated to a day shift in current shift_types,
    frozen external_published_nights must still count toward monthly night max and 48h interval."""
    problem_data = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-09", "timezone": "Asia/Shanghai"},
        "shift_types": [
            {
                "code": "N",  # Mutated to day shift!
                "display_name": "旧夜班改白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "N2",
                "display_name": "现夜班",
                "state": "work",
                "segments": [{"start": "22:00", "end": "08:00"}],
                "paid_minutes": 600,
                "tags": ["night"],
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
                "id": "monthly-cap",
                "template": "T06",
                "priority": "hard",
                "business_label": "月夜班上限1个",
                "params": {
                    "basis": "shifts",
                    "shifts": {"codes": ["N2"]},
                    "window": "month",
                    "max": 1,
                    "include_external_published_nights": True,
                },
            },
            {
                "id": "night-48h",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜班间隔48小时",
                "params": {
                    "kind": "min_shift_interval",
                    "shifts": {"codes": ["N2"]},
                    "min_interval_hours": 48,
                },
            },
        ],
        "fixed": [
            {"staff_id": "S01", "date": "2026-12-08", "shift_code": "N2", "reason": "locked"}
        ],
        "history": {
            "external_published_nights": [
                {
                    "assignment_id": "pub-w1-n",
                    "staff_id": "S01",
                    "date": "2026-12-06",
                    "shift_code": "N",
                    "slot": "primary",
                    "segments": [{"start": "22:00", "end": "08:00"}],
                }
            ]
        },
    }
    parsed = parse_problem(problem_data)
    assert parsed.ok and parsed.problem is not None
    res = solve(parsed.problem, SolveOptions(diagnose=False))
    assert res.status == "infeasible"

    ev = evaluate_schedule(
        parsed.problem,
        {
            ("S01", date(2026, 12, 7)): "OFF",
            ("S01", date(2026, 12, 8)): "N2",
            ("S01", date(2026, 12, 9)): "OFF",
        },
    )
    hit_rules = {v.rule_id for v in ev.violations}
    assert "monthly-cap" in hit_rules
    assert "night-48h" in hit_rules


def test_p1_07_shift_type_ward_id_restricts_service_ward() -> None:
    """ShiftType.ward_id must confine a ward-private shift to that exact service ward."""
    problem_data = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-07", "timezone": "Asia/Shanghai"},
        "wards": [
            {"id": "W1", "display_name": "一区"},
            {"id": "W2", "display_name": "二区"},
        ],
        "shift_types": [
            {
                "code": "D1",
                "display_name": "一区白班",
                "state": "work",
                "ward_id": "W1",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
            },
            {
                "code": "BPRIV",
                "display_name": "二区专班",
                "state": "work",
                "ward_id": "W2",
                "segments": [{"start": "07:30", "end": "15:30"}],
                "paid_minutes": 480,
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
            {"id": "S1", "home_ward_id": "W1", "support_ward_ids": ["W2"]},
        ],
        "rules": [
            {
                "id": "need-bpriv",
                "template": "T02",
                "priority": "hard",
                "business_label": "二区专班需求",
                "params": {"ward_id": "W2", "shifts": {"codes": ["BPRIV"]}, "min": 1},
            }
        ],
    }
    parsed = parse_problem(problem_data)
    assert parsed.ok and parsed.problem is not None, parsed.issues
    res = solve(parsed.problem, SolveOptions(diagnose=False))
    assert res.status in ("optimal", "feasible") and res.roster is not None
    assert res.roster[("S1", date(2026, 12, 7))] == "BPRIV"
    assert res.ward_assignments[("S1", date(2026, 12, 7))] == "W2"

    # Checker must reject BPRIV placed on W1.
    ev_bad = evaluate_schedule(
        parsed.problem,
        {("S1", date(2026, 12, 7)): "BPRIV"},
        ward_assignments={("S1", date(2026, 12, 7)): "W1"},
    )
    assert any(v.rule_id == "multi_ward.shift_ward_mismatch" for v in ev_bad.violations), (
        ev_bad.violations
    )
