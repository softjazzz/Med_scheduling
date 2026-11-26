"""S32 T1 (AC-02): Department load balance priority tier (T14) strictly above T11 preference."""

from __future__ import annotations

from datetime import date
from typing import Any

from nsched_engine.check import evaluate_schedule
from nsched_engine.problem import parse_problem
from nsched_engine.solve import SolveOptions, solve

OPTS = SolveOptions(workers=1, seed=0, time_limit_s=10, diagnose=False)


def _balance_vs_preference_problem() -> dict[str, Any]:
    """Constructive 1-day, 2-ward example proving dept_balance > T11 preference.

    W-A: baseline R=1 (hard T02 min=1), plus a subset T02 (N3 min=1) that must not
         be double-counted into R_{W-A, d}.
    W-B: baseline R=1 (hard T02 min=1).
    Fixed: A1, A2, A3 on A in W-A (actual=3, surplus=+2); B1 on A in W-B (actual=1, surplus=0).
    B2 and B3 are paired with hard T08 together on A; only B2 has high-priority T11 prefer R:
      - Plan Alpha (B2=R, B3=R): T11=0, W-A surplus +2, W-B surplus 0 -> T14=2
      - Plan Beta  (B2=A, B3=A): T11=1, W-A surplus +2, W-B surplus +2 -> T14=0
    """
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-11-02", "end": "2026-11-02"},
        "wards": [
            {"id": "W-A", "display_name": "病区A"},
            {"id": "W-B", "display_name": "病区B"},
        ],
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {"code": "R", "display_name": "休", "state": "rest", "tags": ["off"]},
        ],
        "staff": [
            {"id": "A1", "labels": ["N3"], "home_ward_id": "W-A"},
            {"id": "A2", "home_ward_id": "W-A"},
            {"id": "A3", "home_ward_id": "W-A"},
            {"id": "B1", "labels": ["N3"], "home_ward_id": "W-B"},
            {"id": "B2", "home_ward_id": "W-B"},
            {"id": "B3", "home_ward_id": "W-B"},
        ],
        "fixed": [
            {
                "staff_id": "A1",
                "date": "2026-11-02",
                "shift_code": "A",
                "reason": "locked",
                "ward_id": "W-A",
            },
            {
                "staff_id": "A2",
                "date": "2026-11-02",
                "shift_code": "A",
                "reason": "locked",
                "ward_id": "W-A",
            },
            {
                "staff_id": "A3",
                "date": "2026-11-02",
                "shift_code": "A",
                "reason": "locked",
                "ward_id": "W-A",
            },
            {
                "staff_id": "B1",
                "date": "2026-11-02",
                "shift_code": "A",
                "reason": "locked",
                "ward_id": "W-B",
            },
        ],
        "rules": [
            {
                "id": "cov-wa-base",
                "template": "T02",
                "priority": "hard",
                "business_label": "W-A 全员底线至少1人",
                "params": {"ward_id": "W-A", "shifts": {"codes": ["A"]}, "min": 1},
            },
            {
                # Subset-filtered T02 MUST NOT be added into default R_{W-A, d}
                "id": "cov-wa-senior",
                "template": "T02",
                "priority": "hard",
                "business_label": "W-A 高年资至少1人",
                "params": {
                    "ward_id": "W-A",
                    "staff": {"labels_any": ["N3"]},
                    "shifts": {"codes": ["A"]},
                    "min": 1,
                },
            },
            {
                "id": "cov-wb-base",
                "template": "T02",
                "priority": "hard",
                "business_label": "W-B 全员底线至少1人",
                "params": {"ward_id": "W-B", "shifts": {"codes": ["A"]}, "min": 1},
            },
            {
                "id": "pair-b2-b3",
                "template": "T08",
                "priority": "hard",
                "business_label": "B2与B3同班",
                "params": {
                    "mode": "together",
                    "staff_a": {"ids": ["B2"]},
                    "staff_b": {"ids": ["B3"]},
                    "shifts": {"codes": ["A"]},
                },
            },
            {
                "id": "dept-bal",
                "template": "T14",
                "priority": "dept_balance",
                "weight": 1,
                "business_label": "大科负荷均衡",
                "params": {"shifts": {"codes": ["A"]}, "max_spread": 0},
            },
            {
                "id": "pref-b2-rest",
                "template": "T11",
                "priority": "high",
                "weight": 100,
                "business_label": "B2 希望休息",
                "params": {
                    "staff": {"ids": ["B2"]},
                    "shifts": {"codes": ["R"]},
                    "kind": "prefer",
                },
            },
        ],
    }


def test_dept_balance_strictly_outranks_high_priority_personal_preference() -> None:
    parsed = parse_problem(_balance_vs_preference_problem())
    assert parsed.ok and parsed.problem is not None, parsed.issues

    result = solve(parsed.problem, OPTS)
    assert result.status == "optimal", result.message
    assert result.publishable is True
    assert result.roster is not None

    # Lexicographic tier order: dept_balance comes before high
    assert [s.tier for s in result.stages] == ["dept_balance", "high"]
    assert result.measures["dept-bal"] == 0
    assert result.solver_measures["dept-bal"] == result.measures["dept-bal"]
    assert result.measures["pref-b2-rest"] == 1
    assert result.solver_measures["pref-b2-rest"] == 1
    assert result.breaches["dept-bal"] == ()
    assert len(result.breaches["pref-b2-rest"]) == 1


def test_t14_explanation_traces_real_per_ward_scores_on_imbalanced_plan() -> None:
    parsed = parse_problem(_balance_vs_preference_problem())
    assert parsed.ok and parsed.problem is not None, parsed.issues
    d0 = date(2026, 11, 2)

    # Plan Alpha: B2 & B3 take R -> T11=0, W-A actual=3 (+2), W-B actual=1 (0)
    plan_alpha = {
        ("A1", d0): "A",
        ("A2", d0): "A",
        ("A3", d0): "A",
        ("B1", d0): "A",
        ("B2", d0): "R",
        ("B3", d0): "R",
    }
    ward_assign = {
        ("A1", d0): "W-A",
        ("A2", d0): "W-A",
        ("A3", d0): "W-A",
        ("B1", d0): "W-B",
    }
    ev = evaluate_schedule(parsed.problem, plan_alpha, ward_assignments=ward_assign)
    assert ev.violations == ()
    assert ev.measures["pref-b2-rest"] == 0
    assert ev.measures["dept-bal"] == 2
    assert len(ev.breaches["dept-bal"]) == 1
    breach = ev.breaches["dept-bal"][0]
    assert breach.amount == 2
    assert breach.dates == (d0,)
    # Explanation must cite real per-ward actual/target/surplus values
    assert "W-A" in breach.message and "W-B" in breach.message
    assert "3" in breach.message and "1" in breach.message


def test_t14_rejects_hard_priority_and_single_ward_problem() -> None:
    p_hard = _balance_vs_preference_problem()
    for r in p_hard["rules"]:
        if r["id"] == "dept-bal":
            r["priority"] = "hard"
    assert not parse_problem(p_hard).ok

    p_single = _balance_vs_preference_problem()
    p_single["wards"] = [{"id": "W-A", "display_name": "病区A"}]
    p_single["staff"] = [s for s in p_single["staff"] if s["home_ward_id"] == "W-A"]
    p_single["fixed"] = [f for f in p_single["fixed"] if f["ward_id"] == "W-A"]
    p_single["rules"] = [r for r in p_single["rules"] if r["id"] in ("cov-wa-base", "dept-bal")]
    assert not parse_problem(p_single).ok
