"""Codex R4-A P1-6: T05 multi-slot transition boolean match parity (model_builder vs checker).

When a single staff member matches a T05 step on BOTH primary AND on-call on day d:
- Forbidden transition (T05 forbid):
  (a) 0 matching slots on day d+1 -> FEASIBLE (0 violations), NOT falsely infeasible (2 + 0 <= 1).
  (b) 1 matching slot on day d+1 -> INFEASIBLE (1 violation, amount=1), NOT double-counted as 2.
- Required sequence (T05 sequence, 2-step and 3-step):
  (a) 0 matching slots on day d+1 -> INFEASIBLE (1 violation, amount=1).
  (b) 1 matching slot on day d+1 -> FEASIBLE (0 violations), NOT demanding 2 successors!
  Also verifies soft-rule penalty measure parity between solver and independent checker.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.problem.models import OncallAssignment
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve

SHIFTS: list[dict[str, Any]] = [
    {
        "code": "D",
        "display_name": "白班",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "paid_minutes": 480,
        "tags": ["day", "trig"],
    },
    {
        "code": "E",
        "display_name": "中班",
        "state": "work",
        "segments": [{"start": "16:00", "end": "23:00"}],
        "paid_minutes": 420,
        "tags": ["succ"],
    },
    {
        "code": "OFF",
        "display_name": "休",
        "state": "rest",
        "counts_as_rest_day": True,
        "counts_as_work_day": False,
        "paid_minutes": 0,
        "tags": ["off"],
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
        "segments": [{"start": "17:00", "end": "22:00"}],
        "paid_minutes": 0,
        "tags": ["standby", "trig"],
    },
]


def _make_problem(
    rule: dict[str, Any],
    *,
    day1_primary: str,
    day2_primary: str = "OFF",
    end_date: str = "2026-12-09",
    include_day0_sb: bool = True,
) -> dict[str, Any]:
    fixed = [
        {"staff_id": "S01", "date": "2026-12-07", "shift_code": "D", "reason": "locked"},
        {"staff_id": "S01", "date": "2026-12-08", "shift_code": day1_primary, "reason": "locked"},
    ]
    if end_date >= "2026-12-09":
        fixed.append(
            {
                "staff_id": "S01",
                "date": "2026-12-09",
                "shift_code": day2_primary,
                "reason": "locked",
            }
        )
    oncall_fixed = (
        [
            {
                "staff_id": "S01",
                "date": "2026-12-07",
                "slot": "standby",
                "shift_code": "SB",
                "reason": "locked",
            }
        ]
        if include_day0_sb
        else []
    )
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": end_date, "timezone": "Asia/Shanghai"},
        "shift_types": SHIFTS,
        "staff": [{"id": "S01"}],
        "rules": [rule],
        "fixed": fixed,
        "oncall_fixed": oncall_fixed,
    }


@pytest.mark.parametrize("day1_primary,expect_ok", [("OFF", True), ("E", False)])
def test_t05_forbid_multislot_antecedent_parity(day1_primary: str, expect_ok: bool) -> None:
    """Antecedent matches BOTH primary (D) and oncall (SB) on day 0.
    - day 1 = OFF (0 successor slots): feasible and 0 checker violations.
    - day 1 = E (1 successor slot): infeasible and 1 checker violation (amount=1)."""
    rule = {
        "id": "forbid-trig-to-e",
        "template": "T05",
        "priority": "hard",
        "business_label": "禁止触发班次后接中班",
        "params": {
            "kind": "forbid",
            "from_shifts": {"tags_any": ["trig"]},
            "to_shifts": {"codes": ["E"]},
        },
    }
    raw = _make_problem(rule, day1_primary=day1_primary, end_date="2026-12-08")
    parsed = parse_problem(raw)
    assert parsed.problem is not None, parsed.issues

    res = solve(parsed.problem, SolveOptions(time_limit_s=5))
    roster = {("S01", date(2026, 12, 7)): "D", ("S01", date(2026, 12, 8)): day1_primary}
    oncall = (
        OncallAssignment(staff_id="S01", date=date(2026, 12, 7), shift_code="SB", slot="standby"),
    )
    ev = evaluate_schedule(parsed.problem, roster, oncall_assignments=oncall)

    if expect_ok:
        assert res.status in ("optimal", "feasible"), res.message
        assert len(ev.violations) == 0, ev.violations
    else:
        assert res.status == "infeasible", res.roster
        assert len(ev.violations) == 1, ev.violations
        assert ev.violations[0].amount == 1, ev.violations


def test_t05_forbid_multislot_unfixed_day1_stays_feasible() -> None:
    """When day 0 matches BOTH D and SB and day 1 is unfixed (E is in domain),
    solver MUST stay feasible by picking OFF/D on day 1 (not falsely infeasible via 2 + x <= 1)."""
    raw = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-08", "timezone": "Asia/Shanghai"},
        "shift_types": SHIFTS,
        "staff": [{"id": "S01"}],
        "rules": [
            {
                "id": "forbid-trig-to-e",
                "template": "T05",
                "priority": "hard",
                "business_label": "禁止触发班次后接中班",
                "params": {
                    "kind": "forbid",
                    "from_shifts": {"tags_any": ["trig"]},
                    "to_shifts": {"codes": ["E"]},
                },
            }
        ],
        "fixed": [{"staff_id": "S01", "date": "2026-12-07", "shift_code": "D", "reason": "locked"}],
        "oncall_fixed": [
            {
                "staff_id": "S01",
                "date": "2026-12-07",
                "slot": "standby",
                "shift_code": "SB",
                "reason": "locked",
            }
        ],
    }
    parsed = parse_problem(raw)
    assert parsed.problem is not None
    res = solve(parsed.problem, SolveOptions(time_limit_s=5))
    assert res.status in ("optimal", "feasible"), res.message
    assert res.roster is not None
    assert res.roster[("S01", date(2026, 12, 8))] != "E"
    ev = evaluate_schedule(parsed.problem, res.roster, oncall_assignments=res.oncall_assignments)
    assert not ev.violations, ev.violations


def test_t05_forbid_soft_multislot_measure_parity() -> None:
    """Soft T05 forbid measure equals checker amount (1, not 2) when antecedent has 2 slots."""
    rule = {
        "id": "soft-forbid-trig-to-e",
        "template": "T05",
        "priority": "high",
        "weight": 10,
        "business_label": "软禁止触发班次后接中班",
        "params": {
            "kind": "forbid",
            "from_shifts": {"tags_any": ["trig"]},
            "to_shifts": {"codes": ["E"]},
        },
    }
    for day1_primary, expected_measure in (("OFF", 0), ("E", 1)):
        raw = _make_problem(rule, day1_primary=day1_primary, end_date="2026-12-08")
        parsed = parse_problem(raw)
        assert parsed.problem is not None, parsed.issues
        res = solve(parsed.problem, SolveOptions(time_limit_s=5))
        assert res.status in ("optimal", "feasible")
        assert res.roster is not None
        ev = evaluate_schedule(
            parsed.problem, res.roster, oncall_assignments=res.oncall_assignments
        )
        assert ev.measures["soft-forbid-trig-to-e"] == expected_measure
        assert res.measures.get("soft-forbid-trig-to-e", 0) == expected_measure


@pytest.mark.parametrize("day1_primary,expect_ok", [("OFF", False), ("E", True)])
def test_t05_sequence_2step_multislot_antecedent_parity(day1_primary: str, expect_ok: bool) -> None:
    """2-step required sequence [trig -> E] when day 0 matches BOTH D and SB:
    - day 1 = OFF (0 slots): infeasible & 1 checker violation (amount=1).
    - day 1 = E (1 slot): feasible & 0 checker violations (must NOT require 2 successors!)."""
    rule = {
        "id": "seq-trig-then-e",
        "template": "T05",
        "priority": "hard",
        "business_label": "触发班次次日必须接中班",
        "params": {
            "kind": "sequence",
            "steps": [{"tags_any": ["trig"]}, {"codes": ["E"]}],
        },
    }
    raw = _make_problem(rule, day1_primary=day1_primary, end_date="2026-12-08")
    parsed = parse_problem(raw)
    assert parsed.problem is not None, parsed.issues

    res = solve(parsed.problem, SolveOptions(time_limit_s=5))
    roster = {("S01", date(2026, 12, 7)): "D", ("S01", date(2026, 12, 8)): day1_primary}
    oncall = (
        OncallAssignment(staff_id="S01", date=date(2026, 12, 7), shift_code="SB", slot="standby"),
    )
    ev = evaluate_schedule(parsed.problem, roster, oncall_assignments=oncall)

    if expect_ok:
        assert res.status in ("optimal", "feasible"), res.message
        assert len(ev.violations) == 0, ev.violations
    else:
        assert res.status == "infeasible", res.roster
        assert len(ev.violations) == 1, ev.violations
        assert ev.violations[0].amount == 1, ev.violations


def test_t05_sequence_3step_and_soft_multislot_parity() -> None:
    """3-step sequence [trig -> E -> OFF] with 2-slot antecedent on day 0."""
    rule_hard = {
        "id": "seq3-hard",
        "template": "T05",
        "priority": "hard",
        "business_label": "三步序列",
        "params": {
            "kind": "sequence",
            "steps": [{"tags_any": ["trig"]}, {"codes": ["E"]}, {"codes": ["OFF"]}],
        },
    }
    # Satisfied: day0=D+SB, day1=E, day2=OFF -> feasible & 0 violations
    parsed_ok = parse_problem(
        _make_problem(rule_hard, day1_primary="E", day2_primary="OFF", end_date="2026-12-09")
    )
    assert parsed_ok.problem is not None
    res_ok = solve(parsed_ok.problem, SolveOptions(time_limit_s=5))
    assert res_ok.status in ("optimal", "feasible"), res_ok.message
    assert res_ok.roster is not None
    ev_ok = evaluate_schedule(
        parsed_ok.problem, res_ok.roster, oncall_assignments=res_ok.oncall_assignments
    )
    assert not ev_ok.violations

    # Violated on step 3: day0=D+SB, day1=E, day2=E -> infeasible & 1 violation (amount=1)
    parsed_bad = parse_problem(
        _make_problem(rule_hard, day1_primary="E", day2_primary="E", end_date="2026-12-09")
    )
    assert parsed_bad.problem is not None
    res_bad = solve(parsed_bad.problem, SolveOptions(time_limit_s=5))
    assert res_bad.status == "infeasible"
    ev_bad = evaluate_schedule(
        parsed_bad.problem,
        {
            ("S01", date(2026, 12, 7)): "D",
            ("S01", date(2026, 12, 8)): "E",
            ("S01", date(2026, 12, 9)): "E",
        },
        oncall_assignments=(
            OncallAssignment(
                staff_id="S01", date=date(2026, 12, 7), shift_code="SB", slot="standby"
            ),
        ),
    )
    assert len(ev_bad.violations) == 1 and ev_bad.violations[0].amount == 1

    # Soft 3-step parity when step 2 fails (day1=OFF, day2=OFF): measure == 1 (not 2!)
    rule_soft = {**rule_hard, "id": "seq3-soft", "priority": "high", "weight": 10}
    parsed_soft = parse_problem(
        _make_problem(rule_soft, day1_primary="OFF", day2_primary="OFF", end_date="2026-12-09")
    )
    assert parsed_soft.problem is not None
    res_soft = solve(parsed_soft.problem, SolveOptions(time_limit_s=5))
    assert res_soft.status in ("optimal", "feasible")
    assert res_soft.roster is not None
    ev_soft = evaluate_schedule(
        parsed_soft.problem, res_soft.roster, oncall_assignments=res_soft.oncall_assignments
    )
    assert ev_soft.measures["seq3-soft"] == 1
    assert res_soft.measures.get("seq3-soft", 0) == 1
