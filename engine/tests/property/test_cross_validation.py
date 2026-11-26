"""Solver vs. independent checker cross-validation (S01 AC-22).

1. Compilation is not weaker than the checker: any roster the solver returns
   passes the checker (``solve`` would otherwise report ``error``).
2. Compilation is not stricter than the checker: a roster the checker accepts,
   fully fixed, must be accepted by the solver.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from hypothesis import HealthCheck, assume, event, given, settings
from hypothesis import strategies as st
from ortools.sat.python import cp_model
from strategies import ALL_CODES, REST, problems

from nsched_engine.check import check, evaluate_schedule
from nsched_engine.compile import ModelBuilder
from nsched_engine.index import ProblemIndex
from nsched_engine.problem import parse_problem
from nsched_engine.solve import SolveOptions, solve

OPTS = SolveOptions(workers=1, seed=0, time_limit_s=10, diagnose=False)
SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@SETTINGS
@given(problems())
def test_solver_output_always_passes_the_checker(payload: dict[str, Any]) -> None:
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None

    result = solve(parsed.problem, OPTS)
    event(f"status={result.status}")
    event(f"rules={len(payload['rules'])}")

    assert result.status in {"feasible", "infeasible"}, (result.status, result.violations)
    if result.status == "feasible":
        assert result.roster is not None
        assert check(parsed.problem, result.roster) == ()


@SETTINGS
@given(problems(max_rules=6), st.data())
def test_checker_valid_roster_is_accepted_by_solver(
    payload: dict[str, Any], data: st.DataObject
) -> None:
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None
    index = ProblemIndex.build(parsed.problem)

    roster = _structured_roster(payload, data) if data.draw(st.booleans()) else None
    event(f"source={'random' if roster is None else 'structured'}")
    if roster is None:
        # Random roster that respects must-rest days (structural rules).
        roster = {}
        for member in parsed.problem.staff:
            for day in index.dates:
                choices = REST if index.must_rest(member.id, day) else ALL_CODES
                roster[(member.id, day)] = data.draw(st.sampled_from(choices))

    # Keep only rules this roster satisfies.
    broken = {v.rule_id for v in check(parsed.problem, roster)}
    payload = dict(payload)
    payload["rules"] = [r for r in payload["rules"] if r["id"] not in broken]
    payload["fixed"] = [
        {"staff_id": s, "date": d.isoformat(), "shift_code": c, "reason": "locked"}
        for (s, d), c in sorted(roster.items())
    ]
    event(f"kept_rules={len(payload['rules'])}")
    reduced = parse_problem(payload)
    assert reduced.problem is not None, reduced.issues
    assert check(reduced.problem, roster) == ()

    result = solve(reduced.problem, OPTS)

    assert result.status == "feasible", (result.status, payload["rules"])
    assert result.roster == roster


def _structured_roster(
    payload: dict[str, Any], data: st.DataObject
) -> dict[tuple[str, date], str] | None:
    """A solver roster for a random subset of the rules (None if that subset fails).

    It satisfies many more of the remaining rules than a uniformly random roster,
    which makes the "not stricter" property far more demanding.
    """
    subset = dict(payload)
    subset["rules"] = [r for r in payload["rules"] if data.draw(st.booleans())]
    parsed = parse_problem(subset)
    if parsed.problem is None:
        return None
    result = solve(parsed.problem, OPTS)
    return result.roster


S02_SETTINGS = settings(
    max_examples=250, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)


@S02_SETTINGS
@given(problems(max_rules=5, s02=True, t13=True, monthly_nth_weekday=True))
def test_s02_solver_output_passes_checker_and_measures_agree(payload: dict[str, Any]) -> None:
    """Property 1 with soft rules, history and baselines; property 3 (S02 AC-05)."""
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None

    result = solve(parsed.problem, OPTS)
    event(f"status={result.status}")
    event(f"soft={len(result.solver_measures)}")
    t13 = next(r for r in payload["rules"] if r["template"] == "T13")
    event(f"t13_window={t13['params']['window']}")
    event("monthly_nth_weekday=forced")

    assert result.status in {"feasible", "optimal", "time_limit", "infeasible"}, (
        result.status,
        result.violations,
        result.message,
    )
    if result.roster is not None:
        assert check(parsed.problem, result.roster) == ()
        assert result.solver_measures == {
            r: m for r, m in result.measures.items() if r in result.solver_measures
        }
        soft = {r.id for r in parsed.problem.rules if r.priority != "hard"}
        assert set(result.solver_measures) == soft


@S02_SETTINGS
@given(
    problems(max_rules=6, s02=True, t13=True, monthly_nth_weekday=True),
    st.data(),
)
def test_s02_checker_valid_roster_is_accepted(payload: dict[str, Any], data: st.DataObject) -> None:
    """Property 2 with history (compilation not stricter than the checker) and
    property 4: soft measures are encoded exactly (maximising them cannot move them)."""
    payload = dict(payload)
    payload["rules"] = [  # mostly hard rules, so the "not stricter" check has teeth
        dict(r, priority="hard") if r["template"] != "T12" and data.draw(st.booleans()) else r
        for r in payload["rules"]
    ]
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None
    index = ProblemIndex.build(parsed.problem)
    roster = _structured_roster(payload, data) if data.draw(st.booleans()) else None
    event(f"source={'random' if roster is None else 'structured'}")
    if roster is None:
        roster = {}
        for member in parsed.problem.staff:
            for day in index.dates:
                choices = REST if index.must_rest(member.id, day) else ALL_CODES
                roster[(member.id, day)] = data.draw(st.sampled_from(choices))
    broken = {v.rule_id for v in check(parsed.problem, roster)}
    payload = dict(payload)
    payload["rules"] = [r for r in payload["rules"] if r["id"] not in broken]
    payload["fixed"] = [
        {"staff_id": s, "date": d.isoformat(), "shift_code": c, "reason": "locked"}
        for (s, d), c in sorted(roster.items())
    ]
    event(f"kept_hard={sum(1 for r in payload['rules'] if r.get('priority') == 'hard')}")
    reduced = parse_problem(payload)
    assert reduced.problem is not None, reduced.issues

    result = solve(reduced.problem, OPTS)

    assert result.status in {"feasible", "optimal", "time_limit"}, (result.status, payload)
    assert result.roster == roster
    assert result.solver_measures == {
        r: m for r, m in result.measures.items() if r in result.solver_measures
    }

    # Property 4: with every cell fixed, maximising the soft measures must not change them.
    builder = ModelBuilder(reduced.problem).build()
    soft = [r.id for r in reduced.problem.rules if r.priority != "hard"]
    if soft:
        builder.model.maximize(sum(builder.measure(r) for r in soft))
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_time_in_seconds = 10
        assert solver.solve(builder.model) == cp_model.OPTIMAL
        probed = {r: int(solver.value(builder.measure(r))) for r in soft}
        assert probed == {r: result.measures[r] for r in soft}


# -- S30 Route A + full date constraints cross-validation ---------------------------------------

S30_SETTINGS = settings(
    max_examples=120, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)

_S30_SHIFTS: list[dict[str, Any]] = [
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
    {
        "code": "LONG13",
        "display_name": "超长班",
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


@st.composite
def _s30_problems(draw: st.DrawFn) -> dict[str, Any]:
    start = draw(st.sampled_from([date(2026, 10, 29), date(2026, 11, 2)]))
    days = draw(st.integers(min_value=4, max_value=6))
    end = start + timedelta(days=days - 1)
    staff = [
        {"id": "M1", "labels": ["mentor"]},
        {"id": "M2", "labels": ["mentor"]},
        {"id": "I1", "labels": ["intern"], "counts_for_coverage": False},
        {"id": "I2", "labels": ["intern"], "counts_for_coverage": False},
    ]
    staff_ids = [s["id"] for s in staff]
    priorities = st.sampled_from(["hard", "high", "normal"])

    rules: list[dict[str, Any]] = []
    # T02 coverage (interns excluded)
    if draw(st.booleans()):
        rules.append(
            {
                "id": "s30-cov",
                "template": "T02",
                "priority": draw(priorities),
                "business_label": "白班有效覆盖",
                "params": {"shifts": {"codes": ["A"]}, "min": draw(st.integers(1, 2))},
            }
        )
    # T03 ranged eligibility (primary + oncall)
    if draw(st.booleans()):
        r_start = start + timedelta(days=draw(st.integers(0, days - 2)))
        r_end = r_start + timedelta(days=draw(st.integers(0, 2)))
        rules.append(
            {
                "id": "s30-elig",
                "template": "T03",
                "priority": draw(priorities),
                "business_label": "区间受限",
                "params": {
                    "staff": {"ids": [draw(st.sampled_from(staff_ids))]},
                    "shifts": {"codes": draw(st.sampled_from([["N", "T2"], ["N"], ["T2", "SB"]]))},
                    "mode": draw(st.sampled_from(["deny", "only"])),
                    "ranges": [{"start": r_start.isoformat(), "end": r_end.isoformat()}],
                },
            }
        )
    # T05 min_shift_interval
    if draw(st.booleans()):
        rules.append(
            {
                "id": "s30-night-gap",
                "template": "T05",
                "priority": draw(priorities),
                "business_label": "夜班间隔",
                "params": {
                    "kind": "min_shift_interval",
                    "shifts": {"tags_any": ["night"]},
                    "min_interval_hours": draw(st.sampled_from([24, 36, 48])),
                },
            }
        )
    # T06 daily work minutes cap
    if draw(st.booleans()):
        rules.append(
            {
                "id": "s30-day-min",
                "template": "T06",
                "priority": draw(priorities),
                "business_label": "单日工时上限",
                "params": {"basis": "minutes", "window": "day", "max": 720},
            }
        )
    # T06 natural month effective night cap
    if draw(st.booleans()):
        rules.append(
            {
                "id": "s30-month-night",
                "template": "T06",
                "priority": draw(priorities),
                "business_label": "自然月夜班上限",
                "params": {
                    "basis": "shifts",
                    "shifts": {"tags_any": ["night"]},
                    "window": "month",
                    "max": draw(st.integers(1, 3)),
                    "include_external_published_nights": True,
                },
            }
        )
    # T08 mentor capacity
    if draw(st.booleans()):
        rules.append(
            {
                "id": "s30-mentor",
                "template": "T08",
                "priority": draw(priorities),
                "business_label": "带教容量",
                "params": {
                    "staff_a": {"labels_any": ["intern"]},
                    "staff_b": {"labels_any": ["mentor"]},
                    "shifts": {"codes": ["A"]},
                    "mode": "mentor",
                    "max_mentees_per_mentor": draw(st.integers(1, 2)),
                },
            }
        )

    # External published nights (pre-horizon, post-horizon, cross-ward) + replaced dedup
    ext_nights: list[dict[str, Any]] = []
    replaced: list[str] = []
    for idx in range(draw(st.integers(0, 3))):
        sid = draw(st.sampled_from(staff_ids))
        offset = draw(st.sampled_from([-3, -2, -1, days, days + 1]))
        edate = start + timedelta(days=offset)
        aid = f"EXT-{idx}"
        cross_ward = draw(st.booleans())
        rec: dict[str, Any] = {
            "assignment_id": aid,
            "staff_id": sid,
            "date": edate.isoformat(),
            "shift_code": "WB_N" if cross_ward else "N",
            "source_ward_id": "WARD-B" if cross_ward else "WARD-A",
        }
        if cross_ward:
            rec["segments"] = [{"start": "22:00", "end": "08:00"}]
        ext_nights.append(rec)
        if draw(st.booleans()):
            replaced.append(aid)

    tail: list[dict[str, Any]] = []
    if draw(st.booleans()):
        tail.append(
            {
                "staff_id": draw(st.sampled_from(staff_ids)),
                "date": (start - timedelta(days=1)).isoformat(),
                "shift_code": draw(st.sampled_from(["N", "A", "R"])),
            }
        )

    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start.isoformat(), "end": end.isoformat()},
        "shift_types": _S30_SHIFTS,
        "staff": staff,
        "rules": rules,
        "history": {
            "tail": tail,
            "external_published_nights": ext_nights,
            "replaced_assignment_ids": replaced,
        },
        "emergency_allow_tier2_tier3": draw(st.booleans()),
        "enforce_segment_overlap": True,
    }


@S30_SETTINGS
@given(_s30_problems())
def test_s30_solver_output_passes_checker_and_measures_agree(payload: dict[str, Any]) -> None:
    """S30 Property 1: Route A + S30 rules solver output passes evaluate_schedule."""
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None

    result = solve(parsed.problem, OPTS)
    event(f"s30_status={result.status}")
    assert result.status in {"feasible", "optimal", "time_limit", "infeasible"}, (
        result.status,
        result.violations,
        result.message,
    )
    if result.roster is not None:
        ev = evaluate_schedule(
            parsed.problem, result.roster, oncall_assignments=result.oncall_assignments
        )
        assert ev.violations == ()
        assert result.solver_measures == {
            r: m for r, m in ev.measures.items() if r in result.solver_measures
        }


@S30_SETTINGS
@given(_s30_problems(), st.data())
def test_s30_checker_valid_multi_assignment_accepted_by_solver(
    payload: dict[str, Any], data: st.DataObject
) -> None:
    """S30 Property 2: any checker-valid (roster, oncall) is accepted by ModelBuilder."""
    # Solve a random subset of rules to get a rich valid Route A (roster, oncall_assignments)
    subset = dict(payload)
    subset["rules"] = [r for r in payload["rules"] if data.draw(st.booleans())]
    sub_parsed = parse_problem(subset)
    assume(sub_parsed.problem is not None)
    assert sub_parsed.problem is not None
    sub_res = solve(sub_parsed.problem, OPTS)
    assume(sub_res.roster is not None)
    assert sub_res.roster is not None
    roster = sub_res.roster
    oncall = sub_res.oncall_assignments

    full_parsed = parse_problem(payload)
    assume(full_parsed.problem is not None)
    assert full_parsed.problem is not None

    # Keep only rules not violated by (roster, oncall)
    ev_full = evaluate_schedule(full_parsed.problem, roster, oncall_assignments=oncall)
    broken = {v.rule_id for v in ev_full.violations}
    reduced_payload = dict(payload)
    reduced_payload["rules"] = [r for r in payload["rules"] if r["id"] not in broken]
    reduced_payload["fixed"] = [
        {"staff_id": s, "date": d.isoformat(), "shift_code": c, "reason": "locked"}
        for (s, d), c in sorted(roster.items())
    ]
    reduced_payload["oncall_fixed"] = [
        {
            "staff_id": a.staff_id,
            "date": a.date.isoformat(),
            "shift_code": a.shift_code,
            "slot": a.slot,
            "reason": "locked",
        }
        for a in oncall
    ]
    reduced = parse_problem(reduced_payload)
    assert reduced.problem is not None, reduced.issues
    ev_reduced = evaluate_schedule(reduced.problem, roster, oncall_assignments=oncall)
    assert ev_reduced.violations == ()

    # Fix every primary and oncall variable in ModelBuilder and verify SAT + soft measures
    builder = ModelBuilder(reduced.problem).build()
    oncall_keys = {(a.staff_id, builder.index.day(a.date), a.shift_code) for a in oncall}
    for key, var in builder.oncall_x.items():
        builder.model.add(var == int(key in oncall_keys))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = 10
    status = solver.solve(builder.model)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE), (
        solver.status_name(status),
        reduced_payload["rules"],
    )
    soft = [r.id for r in reduced.problem.rules if r.priority != "hard"]
    for rid in soft:
        expr = builder.measure(rid)
        val = expr if isinstance(expr, int) else int(solver.value(expr))
        assert val == ev_reduced.measures[rid], (rid, val, ev_reduced.measures[rid])


# -- S32 Multi-ward joint solve + T14 dept_balance cross-validation ----------------------------

S32_SETTINGS = settings(
    max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)

_S32_SHIFTS: list[dict[str, Any]] = [
    {
        "code": "A",
        "display_name": "白班",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "paid_minutes": 480,
        "tags": ["day"],
    },
    {
        "code": "P",
        "display_name": "小夜",
        "state": "work",
        "segments": [{"start": "16:00", "end": "22:00"}],
        "paid_minutes": 360,
        "tags": ["evening"],
    },
    {"code": "R", "display_name": "休", "state": "rest", "tags": ["off"]},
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
        "segments": [{"start": "18:00", "end": "21:00"}],
        "paid_minutes": 0,
        "tags": ["oncall"],
    },
]


@st.composite
def _s32_multi_ward_problems(draw: st.DrawFn) -> dict[str, Any]:
    start = date(2026, 11, 2)
    days = draw(st.integers(min_value=2, max_value=4))
    end = start + timedelta(days=days - 1)
    staff: list[dict[str, Any]] = [
        {
            "id": "M-A1",
            "labels": ["mentor", "N3"],
            "home_ward_id": "W-A",
            "support_ward_ids": ["W-B"] if draw(st.booleans()) else [],
        },
        {
            "id": "N-A2",
            "labels": ["N2"],
            "home_ward_id": "W-A",
            "support_ward_ids": ["W-B"] if draw(st.booleans()) else [],
        },
        {
            "id": "I-A3",
            "labels": ["intern"],
            "home_ward_id": "W-A",
            "support_ward_ids": ["W-B"] if draw(st.booleans()) else [],
            "counts_for_coverage": False,
        },
        {
            "id": "M-B1",
            "labels": ["mentor", "N3"],
            "home_ward_id": "W-B",
            "support_ward_ids": ["W-A"] if draw(st.booleans()) else [],
        },
        {
            "id": "N-B2",
            "labels": ["N2"],
            "home_ward_id": "W-B",
            "support_ward_ids": [],  # always single-ward for unauthorized-ward test
        },
    ]
    priorities = st.sampled_from(["hard", "high", "normal"])
    rules: list[dict[str, Any]] = []

    if draw(st.booleans()):
        rules.append(
            {
                "id": "cov-wa-a",
                "template": "T02",
                "priority": draw(priorities),
                "business_label": "W-A白班覆盖",
                "params": {
                    "ward_id": "W-A",
                    "shifts": {"codes": ["A"]},
                    "min": draw(st.integers(1, 2)),
                },
            }
        )
    if draw(st.booleans()):
        rules.append(
            {
                "id": "cov-wb-a",
                "template": "T02",
                "priority": draw(priorities),
                "business_label": "W-B白班覆盖",
                "params": {
                    "ward_id": "W-B",
                    "shifts": {"codes": ["A"]},
                    "min": draw(st.integers(1, 2)),
                },
            }
        )
    if draw(st.booleans()):
        rules.append(
            {
                "id": "cov-dept-work",
                "template": "T02",
                "priority": draw(priorities),
                "business_label": "大科总在岗",
                "params": {"shifts": {"codes": ["A", "P"]}, "min": draw(st.integers(2, 3))},
            }
        )
    if draw(st.booleans()):
        rules.append(
            {
                "id": "cov-wb-sb",
                "template": "T02",
                "priority": draw(priorities),
                "business_label": "W-B备班覆盖",
                "params": {"ward_id": "W-B", "shifts": {"codes": ["SB"]}, "min": 1},
            }
        )
    if draw(st.booleans()):
        cap = draw(st.sampled_from([None, 1, 2]))
        mentor_params: dict[str, Any] = {
            "mode": "mentor",
            "staff_a": {"labels_any": ["intern"]},
            "staff_b": {"labels_any": ["mentor"]},
            "shifts": {"codes": ["A"]},
        }
        if cap is not None:
            mentor_params["max_mentees_per_mentor"] = cap
        rules.append(
            {
                "id": "s32-mentor",
                "template": "T08",
                "priority": draw(priorities),
                "business_label": "同病区带教",
                "params": mentor_params,
            }
        )
    if draw(st.booleans()):
        rules.append(
            {
                "id": "s32-together",
                "template": "T08",
                "priority": draw(priorities),
                "business_label": "同病区同班",
                "params": {
                    "mode": "together",
                    "staff_a": {"ids": ["M-A1"]},
                    "staff_b": {"ids": ["N-A2"]},
                    "shifts": {"codes": ["A"]},
                },
            }
        )
    if draw(st.booleans()):
        t14_params: dict[str, Any] = {
            "shifts": {"codes": ["A", "P"]},
            "max_spread": draw(st.integers(0, 1)),
        }
        if draw(st.booleans()):
            t14_params["ward_targets"] = {"W-A": 1, "W-B": 1}
        rules.append(
            {
                "id": "s32-dept-balance",
                "template": "T14",
                "priority": "dept_balance",
                "business_label": "大科负荷均衡",
                "params": t14_params,
            }
        )
    if draw(st.booleans()):
        rules.append(
            {
                "id": "s32-pref",
                "template": "T11",
                "priority": draw(st.sampled_from(["high", "normal"])),
                "business_label": "个人意愿",
                "params": {
                    "staff": {"ids": [draw(st.sampled_from(["N-A2", "N-B2"]))]},
                    "shifts": {"codes": [draw(st.sampled_from(["A", "R"]))]},
                    "kind": draw(st.sampled_from(["prefer", "avoid"])),
                },
            }
        )

    fixed: list[dict[str, Any]] = []
    if draw(st.booleans()):
        fixed.append(
            {
                "staff_id": "M-A1",
                "date": start.isoformat(),
                "shift_code": "A",
                "reason": "locked",
                "ward_id": "W-B"
                if "W-B" in staff[0]["support_ward_ids"] and draw(st.booleans())
                else "W-A",
            }
        )

    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start.isoformat(), "end": end.isoformat()},
        "wards": [
            {"id": "W-A", "display_name": "病区A"},
            {"id": "W-B", "display_name": "病区B"},
        ],
        "shift_types": _S32_SHIFTS,
        "staff": staff,
        "rules": rules,
        "fixed": fixed,
        "enforce_segment_overlap": True,
    }


@S32_SETTINGS
@given(_s32_multi_ward_problems())
def test_s32_multi_ward_solver_output_passes_checker_and_measures_agree(
    payload: dict[str, Any],
) -> None:
    """S32 Property 1: multi-ward solver output passes evaluate_schedule with 0 divergence."""
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None

    result = solve(parsed.problem, OPTS)
    event(f"s32_status={result.status}")
    assert result.status in {"feasible", "optimal", "time_limit", "infeasible"}, (
        result.status,
        result.violations,
        result.message,
    )
    if result.roster is not None:
        ev = evaluate_schedule(
            parsed.problem,
            result.roster,
            oncall_assignments=result.oncall_assignments,
            ward_assignments=result.ward_assignments,
        )
        assert ev.violations == ()
        assert result.solver_measures == {
            r: m for r, m in ev.measures.items() if r in result.solver_measures
        }
        # Per-ward coverage sum strictly equals department aggregate coverage on every day
        index = ProblemIndex.build(parsed.problem)
        for day in index.dates:
            per_ward_sum = sum(
                1
                for wid in index.ward_ids
                for s in parsed.problem.staff
                if s.counts_for_coverage
                and result.roster[(s.id, day)] in index.work_codes
                and result.ward_assignments.get((s.id, day)) == wid
            )
            dept_total = sum(
                1
                for s in parsed.problem.staff
                if s.counts_for_coverage and result.roster[(s.id, day)] in index.work_codes
            )
            assert per_ward_sum == dept_total


@S32_SETTINGS
@given(_s32_multi_ward_problems(), st.data())
def test_s32_multi_ward_checker_valid_roster_accepted_by_solver(
    payload: dict[str, Any], data: st.DataObject
) -> None:
    """S32 Property 2: any checker-valid multi-ward assignment is accepted by ModelBuilder."""
    subset = dict(payload)
    subset["rules"] = [r for r in payload["rules"] if data.draw(st.booleans())]
    sub_parsed = parse_problem(subset)
    assume(sub_parsed.problem is not None)
    assert sub_parsed.problem is not None
    sub_res = solve(sub_parsed.problem, OPTS)
    assume(sub_res.roster is not None)
    assert sub_res.roster is not None
    roster = sub_res.roster
    oncall = sub_res.oncall_assignments
    ward_assign = sub_res.ward_assignments

    full_parsed = parse_problem(payload)
    assume(full_parsed.problem is not None)
    assert full_parsed.problem is not None
    index = ProblemIndex.build(full_parsed.problem)

    ev_full = evaluate_schedule(
        full_parsed.problem,
        roster,
        oncall_assignments=oncall,
        ward_assignments=ward_assign,
    )
    broken = {v.rule_id for v in ev_full.violations}
    reduced_payload = dict(payload)
    reduced_payload["rules"] = [r for r in payload["rules"] if r["id"] not in broken]
    reduced_payload["fixed"] = [
        {
            "staff_id": s,
            "date": d.isoformat(),
            "shift_code": c,
            "reason": "locked",
            **(
                {"ward_id": ward_assign[(s, d)]}
                if c in index.work_codes and (s, d) in ward_assign
                else {}
            ),
        }
        for (s, d), c in sorted(roster.items())
    ]
    reduced_payload["oncall_fixed"] = [
        {
            "staff_id": a.staff_id,
            "date": a.date.isoformat(),
            "shift_code": a.shift_code,
            "slot": a.slot,
            "reason": "locked",
        }
        for a in oncall
    ]
    reduced = parse_problem(reduced_payload)
    assert reduced.problem is not None, reduced.issues
    ev_reduced = evaluate_schedule(
        reduced.problem,
        roster,
        oncall_assignments=oncall,
        ward_assignments=ward_assign,
    )
    assert ev_reduced.violations == ()

    # Unauthorized ward check: placing single-ward N-B2 in W-A must fail checker
    bad_wards = dict(ward_assign)
    bad_wards[("N-B2", index.dates[0])] = "W-A"
    ev_bad = evaluate_schedule(
        reduced.problem,
        roster,
        oncall_assignments=oncall,
        ward_assignments=bad_wards,
    )
    assert any(v.rule_id == "multi_ward.unauthorized_ward" for v in ev_bad.violations)

    builder = ModelBuilder(reduced.problem).build()
    oncall_keys = {(a.staff_id, builder.index.day(a.date), a.shift_code) for a in oncall}
    for key, var in builder.oncall_x.items():
        builder.model.add(var == int(key in oncall_keys))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = 10
    status = solver.solve(builder.model)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE), (
        solver.status_name(status),
        reduced_payload["rules"],
    )
    soft = [r.id for r in reduced.problem.rules if r.priority != "hard"]
    for rid in soft:
        expr = builder.measure(rid)
        val = expr if isinstance(expr, int) else int(solver.value(expr))
        assert val == ev_reduced.measures[rid], (rid, val, ev_reduced.measures[rid])
