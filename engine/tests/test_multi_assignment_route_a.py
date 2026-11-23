"""S26 (1B) T3.1: engine Route A, ONCALL_ONLY biconditional, combo paid_minutes, cross-midnight."""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

from ortools.sat.python import cp_model

from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.compile import ModelBuilder
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.problem.models import OncallAssignment


def _base_shifts() -> list[dict[str, Any]]:
    return [
        {
            "code": "A",
            "display_name": "白班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "Z",
            "display_name": "两头组合班",
            "state": "work",
            "segments": [
                {"start": "08:00", "end": "12:00", "day_offset": 0},
                {"start": "16:00", "end": "20:00", "day_offset": 0},
            ],
            "paid_minutes": 420,
            "tags": ["day", "combo"],
        },
        {
            "code": "N",
            "display_name": "跨夜一值",
            "state": "work",
            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["night"],
        },
        {
            "code": "休",
            "display_name": "休息",
            "state": "rest",
            "tags": ["off"],
        },
        {
            "code": "ONCALL_ONLY",
            "display_name": "仅听班无主班",
            "state": "oncall_only",
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
            "paid_minutes": 0,
            "tags": ["oncall_placeholder"],
        },
        {
            "code": "SB",
            "display_name": "病区备班",
            "state": "work",
            "slot": "standby",
            "segments": [{"start": "08:00", "end": "12:00", "day_offset": 1}],
            "paid_minutes": 0,
            "tags": ["standby"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
        {
            "code": "SB_OVERLAP",
            "display_name": "重叠备班",
            "state": "work",
            "slot": "standby",
            "segments": [{"start": "07:59", "end": "12:00", "day_offset": 1}],
            "paid_minutes": 0,
            "tags": ["standby"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
        {
            "code": "T2",
            "display_name": "大科二值",
            "state": "work",
            "slot": "oncall_tier2",
            "segments": [{"start": "16:00", "end": "22:00", "day_offset": 0}],
            "paid_minutes": 0,
            "tags": ["tier2"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
        {
            "code": "T3",
            "display_name": "院区三值",
            "state": "work",
            "slot": "oncall_tier3",
            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
            "paid_minutes": 0,
            "tags": ["tier3"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
    ]


def _make_problem(
    rules: list[dict[str, Any]],
    *,
    emergency_allow_tier2_tier3: bool = False,
    start: str = "2026-12-07",
    end: str = "2026-12-13",
) -> Any:
    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start, "end": end},
        "shift_types": _base_shifts(),
        "staff": [{"id": "S001", "labels": ["N3"], "pools": ["rotating"]}],
        "rules": rules,
        "emergency_allow_tier2_tier3": emergency_allow_tier2_tier3,
    }
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    return parsed.problem


def _compile_check_fixed(
    problem: Any,
    primary: dict[tuple[str, date], str],
    oncall: tuple[OncallAssignment, ...] = (),
) -> tuple[bool, dict[str, int]]:
    """Pin every primary and on-call variable in CP-SAT and solve to verify compilation."""
    builder = ModelBuilder(problem).build()
    for (sid, day), code in primary.items():
        d_idx = builder.index.day(day)
        var = builder.var(sid, d_idx, code)
        if var is None:
            return False, {}
        builder.model.add(var == 1)
    oncall_set = {(a.staff_id, builder.index.day(a.date), a.shift_code) for a in oncall}
    for key, var in builder.oncall_x.items():
        builder.model.add(var == (1 if key in oncall_set else 0))
    solver = cp_model.CpSolver()
    status = solver.solve(builder.model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return False, {}
    measures = {}
    for r in problem.rules:
        if r.priority != "hard":
            expr = builder.measure(r.id)
            measures[r.id] = expr if isinstance(expr, int) else int(solver.value(expr))
    return True, measures


def test_oncall_only_biconditional_and_full_weekend_t13() -> None:
    """AC-05 (P1): 3 fixed rosters verified independently in both compiler and checker."""
    # Dec 7 (Mon) .. Dec 13 (Sun): Sat=Dec 12, Sun=Dec 13
    t13_weekend = {
        "id": "full-weekend-rest",
        "template": "T13",
        "priority": "hard",
        "business_label": "每周至少一个完整周末休息",
        "params": {
            "dates": {"weekdays": [5]},
            "steps": [{"states": ["rest"]}, {"states": ["rest"]}],
            "window": "horizon",
            "min_occurrences": 1,
        },
    }
    problem = _make_problem([t13_weekend])
    days = [date(2026, 12, d) for d in range(7, 14)]

    # 1) Saturday standby-only (ONCALL_ONLY + SB) + Sunday rest -> MUST FAIL T13 full weekend!
    roster_sat_sb = {("S001", d): "A" for d in days[:5]}
    roster_sat_sb[("S001", date(2026, 12, 12))] = "ONCALL_ONLY"
    roster_sat_sb[("S001", date(2026, 12, 13))] = "休"
    oncall_sat_sb = (
        OncallAssignment(staff_id="S001", date=date(2026, 12, 12), shift_code="SB", slot="standby"),
    )
    ev1 = evaluate_schedule(problem, roster_sat_sb, oncall_sat_sb)
    assert any(v.rule_id == "full-weekend-rest" for v in ev1.violations)
    sat1, _ = _compile_check_fixed(problem, roster_sat_sb, oncall_sat_sb)
    assert sat1 is False

    # 2) Saturday rest + Sunday rest (no oncall) -> MUST PASS T13 full weekend!
    roster_true_wknd = {("S001", d): "A" for d in days[:5]}
    roster_true_wknd[("S001", date(2026, 12, 12))] = "休"
    roster_true_wknd[("S001", date(2026, 12, 13))] = "休"
    ev2 = evaluate_schedule(problem, roster_true_wknd, ())
    assert ev2.violations == ()
    sat2, _ = _compile_check_fixed(problem, roster_true_wknd, ())
    assert sat2 is True

    # 3) No on-call on Monday yet primary picks ONCALL_ONLY -> MUST FAIL both checker & compiler!
    roster_fake_placeholder = dict(roster_true_wknd)
    roster_fake_placeholder[("S001", date(2026, 12, 7))] = "ONCALL_ONLY"
    ev3 = evaluate_schedule(problem, roster_fake_placeholder, ())
    assert len(ev3.violations) >= 1
    sat3, _ = _compile_check_fixed(problem, roster_fake_placeholder, ())
    assert sat3 is False


def test_combo_shift_paid_minutes_separate_from_segments_and_cross_midnight_boundary() -> None:
    """AC-01, AC-02: combo 480m segments vs 420m paid_minutes; 07:59 overlap vs 08:00 adjacent."""
    rules = [
        {
            "id": "cov-Z",
            "template": "T02",
            "priority": "hard",
            "business_label": "组合班覆盖",
            "params": {"shifts": {"codes": ["Z"]}, "dates": {"dates": ["2026-12-07"]}, "min": 1},
        },
        {
            "id": "max-hours",
            "template": "T06",
            "priority": "soft" if False else "high",
            "business_label": "工时上限",
            "params": {
                "basis": "minutes",
                "shifts": {"codes": ["Z"]},
                "window": "horizon",
                "max": 420,
            },
        },
        {
            "id": "hours-t09",
            "template": "T09",
            "priority": "high",
            "business_label": "工时接近420",
            "params": {"target_minutes": 420, "tolerance_minutes": 0},
        },
    ]
    problem = _make_problem(rules, start="2026-12-07", end="2026-12-08")

    # Day 0: Z (480m segments, 420m paid_minutes), Day 1: 休
    roster_z = {("S001", date(2026, 12, 7)): "Z", ("S001", date(2026, 12, 8)): "休"}
    ev_z = evaluate_schedule(problem, roster_z, ())
    assert ev_z.violations == ()
    assert ev_z.measures["max-hours"] == 0
    assert ev_z.measures["hours-t09"] == 0
    sat_z, meas_z = _compile_check_fixed(problem, roster_z, ())
    assert sat_z is True and meas_z["max-hours"] == 0 and meas_z["hours-t09"] == 0

    # Primary N (22:00-next 08:00, day_offset=0) + SB (next 08:00-12:00, day_offset=1) -> LEGAL
    p_plain = _make_problem([], start="2026-12-07", end="2026-12-08")
    roster_n = {("S001", date(2026, 12, 7)): "N", ("S001", date(2026, 12, 8)): "休"}
    adj_sb = (
        OncallAssignment(staff_id="S001", date=date(2026, 12, 7), shift_code="SB", slot="standby"),
    )
    assert evaluate_schedule(p_plain, roster_n, adj_sb).violations == ()
    assert _compile_check_fixed(p_plain, roster_n, adj_sb)[0] is True

    # Primary N (22:00-next 08:00) + SB_OVERLAP (next 07:59-12:00) -> OVERLAP VIOLATION
    ov_sb = (
        OncallAssignment(
            staff_id="S001", date=date(2026, 12, 7), shift_code="SB_OVERLAP", slot="standby"
        ),
    )
    assert len(evaluate_schedule(p_plain, roster_n, ov_sb).violations) >= 1
    assert _compile_check_fixed(p_plain, roster_n, ov_sb)[0] is False

    # Emergency toggle: T2 + T3 rejected when False, allowed when True
    roster_t23 = {("S001", date(2026, 12, 7)): "ONCALL_ONLY", ("S001", date(2026, 12, 8)): "休"}
    t23 = (
        OncallAssignment(
            staff_id="S001", date=date(2026, 12, 7), shift_code="T2", slot="oncall_tier2"
        ),
        OncallAssignment(
            staff_id="S001", date=date(2026, 12, 7), shift_code="T3", slot="oncall_tier3"
        ),
    )
    assert len(evaluate_schedule(p_plain, roster_t23, t23).violations) >= 1
    assert _compile_check_fixed(p_plain, roster_t23, t23)[0] is False

    p_emerg = _make_problem(
        [], emergency_allow_tier2_tier3=True, start="2026-12-07", end="2026-12-08"
    )
    assert evaluate_schedule(p_emerg, roster_t23, t23).violations == ()
    assert _compile_check_fixed(p_emerg, roster_t23, t23)[0] is True


def test_randomized_oncall_fixed_roster_cross_validation_and_v1_fingerprint_stability() -> None:
    """AC-03, AC-05: compiler vs independent checker agree on randomized on-call rosters."""
    # 1) Legacy single-shift v1 fingerprint must remain unchanged
    legacy_payload = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-08"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]},
        ],
        "staff": [{"id": "S001"}],
        "rules": [],
    }
    p_legacy = parse_problem(legacy_payload).problem
    assert p_legacy is not None
    # Verify canonical form does not leak new optional fields for legacy problems
    from nsched_engine.problem.fingerprint import canonical

    canon = canonical(p_legacy)
    assert "oncall_fixed" not in canon
    assert "emergency_allow_tier2_tier3" not in canon
    assert "oncall_tail" not in canon["history"]
    assert all("slot" not in s for s in canon["shift_types"])
    assert fingerprint(p_legacy).startswith("sha256:")

    # 2) Randomized fixed-roster cross-validation with on-call combinations (25 trials)
    rules = [
        {
            "id": "min-1-rest",
            "template": "T06",
            "priority": "hard",
            "business_label": "至少休1天",
            "params": {"basis": "rest_days", "window": "horizon", "min": 1},
        },
        {
            "id": "hours-soft",
            "template": "T09",
            "priority": "high",
            "business_label": "工时目标",
            "params": {"target_minutes": 960, "tolerance_minutes": 0},
        },
    ]
    problem = _make_problem(
        rules, emergency_allow_tier2_tier3=True, start="2026-12-07", end="2026-12-10"
    )
    days = [date(2026, 12, 7) + timedelta(days=i) for i in range(4)]
    rng = random.Random(42)
    primary_choices = ["A", "Z", "N", "休", "ONCALL_ONLY"]
    for _ in range(25):
        primary = {("S001", d): rng.choice(primary_choices) for d in days}
        oncall: list[OncallAssignment] = []
        for d in days:
            if rng.random() < 0.35:
                oncall.append(
                    OncallAssignment(staff_id="S001", date=d, shift_code="SB", slot="standby")
                )
            if rng.random() < 0.35:
                oncall.append(
                    OncallAssignment(staff_id="S001", date=d, shift_code="T2", slot="oncall_tier2")
                )
            if rng.random() < 0.2:
                oncall.append(
                    OncallAssignment(staff_id="S001", date=d, shift_code="T3", slot="oncall_tier3")
                )
        ev = evaluate_schedule(problem, primary, tuple(oncall))
        sat, compiled_meas = _compile_check_fixed(problem, primary, tuple(oncall))
        assert sat == (len(ev.violations) == 0)
        if sat:
            assert compiled_meas["hours-soft"] == ev.measures["hours-soft"]
