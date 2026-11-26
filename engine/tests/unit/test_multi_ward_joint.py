"""S32 T1 (AC-01 / AC-03): Multi-ward joint problem expression, validation, solving & checking."""

from __future__ import annotations

from datetime import date
from typing import Any

from nsched_engine.check import evaluate_schedule
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.solve import SolveOptions, solve

OPTS = SolveOptions(workers=1, seed=0, time_limit_s=10, diagnose=False)


def _two_ward_base(*, authorize_a3_to_b: bool = False, days: int = 3) -> dict[str, Any]:
    """Fixed verification fixture: W-A (3 nurses, need 2/day) + W-B (1 nurse, need 2/day).

    Without cross-ward authorization, infeasible.
    Authorizing only N-A3 to support W-B makes it feasible with exact coverage 2 + 2 = 4.
    """
    end_day = date(2026, 11, 2 + days - 1).isoformat()
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-11-02", "end": end_day},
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
            {"id": "N-A1", "home_ward_id": "W-A"},
            {"id": "N-A2", "home_ward_id": "W-A"},
            {
                "id": "N-A3",
                "home_ward_id": "W-A",
                "support_ward_ids": ["W-B"] if authorize_a3_to_b else [],
            },
            {"id": "N-B1", "home_ward_id": "W-B"},
        ],
        "rules": [
            {
                "id": "cov-wa",
                "template": "T02",
                "priority": "hard",
                "business_label": "W-A每日至少2人",
                "params": {"ward_id": "W-A", "shifts": {"codes": ["A"]}, "min": 2},
            },
            {
                "id": "cov-wb",
                "template": "T02",
                "priority": "hard",
                "business_label": "W-B每日至少2人",
                "params": {"ward_id": "W-B", "shifts": {"codes": ["A"]}, "min": 2},
            },
        ],
    }


def test_fixed_verification_without_cross_ward_auth_is_infeasible() -> None:
    parsed = parse_problem(_two_ward_base(authorize_a3_to_b=False))
    assert parsed.ok and parsed.problem is not None, parsed.issues

    result = solve(parsed.problem, OPTS)
    assert result.status == "infeasible"
    assert result.roster is None
    assert result.publishable is False


def test_fixed_verification_with_single_authorized_float_succeeds_without_double_counting() -> None:
    parsed = parse_problem(_two_ward_base(authorize_a3_to_b=True))
    assert parsed.ok and parsed.problem is not None, parsed.issues

    result = solve(parsed.problem, OPTS)
    assert result.status in ("feasible", "optimal"), result.message
    assert result.publishable is True
    assert result.roster is not None

    ev = evaluate_schedule(
        parsed.problem,
        result.roster,
        oncall_assignments=result.oncall_assignments,
        ward_assignments=result.ward_assignments,
    )
    assert ev.violations == ()

    for offset in range(3):
        day = date(2026, 11, 2 + offset)
        assert result.roster[("N-A3", day)] == "A"
        assert result.ward_assignments[("N-A3", day)] == "W-B"
        wa_cov = sum(
            1
            for s in ("N-A1", "N-A2", "N-A3", "N-B1")
            if result.roster[(s, day)] == "A" and result.ward_assignments.get((s, day)) == "W-A"
        )
        wb_cov = sum(
            1
            for s in ("N-A1", "N-A2", "N-A3", "N-B1")
            if result.roster[(s, day)] == "A" and result.ward_assignments.get((s, day)) == "W-B"
        )
        total_cov = sum(
            1 for s in ("N-A1", "N-A2", "N-A3", "N-B1") if result.roster[(s, day)] == "A"
        )
        assert wa_cov == 2
        assert wb_cov == 2
        assert total_cov == 4  # never double counted as 5
        assert wa_cov + wb_cov == total_cov

    assert "W-A" in result.ward_summaries
    assert "W-B" in result.ward_summaries


def test_validation_rejects_invalid_multi_ward_specs() -> None:
    # 1. duplicate ward id
    p1 = _two_ward_base(authorize_a3_to_b=True)
    p1["wards"].append({"id": "W-A", "display_name": "重复病区"})
    assert not parse_problem(p1).ok

    # 2. missing home_ward_id in multi-ward mode
    p2 = _two_ward_base(authorize_a3_to_b=True)
    p2["staff"][0].pop("home_ward_id")
    assert not parse_problem(p2).ok

    # 3. unknown support_ward_id
    p3 = _two_ward_base(authorize_a3_to_b=True)
    p3["staff"][2]["support_ward_ids"] = ["W-NOPE"]
    assert not parse_problem(p3).ok

    # 4. unknown T02.ward_id
    p4 = _two_ward_base(authorize_a3_to_b=True)
    p4["rules"][0]["params"]["ward_id"] = "W-NOPE"
    assert not parse_problem(p4).ok

    # 5. Fixed.ward_id on non-work shift is rejected
    p5 = _two_ward_base(authorize_a3_to_b=True)
    p5["fixed"] = [
        {
            "staff_id": "N-A1",
            "date": "2026-11-02",
            "shift_code": "R",
            "reason": "locked",
            "ward_id": "W-A",
        }
    ]
    assert not parse_problem(p5).ok

    # 6. Fixed.ward_id for unauthorized ward is rejected
    p6 = _two_ward_base(authorize_a3_to_b=False)
    p6["fixed"] = [
        {
            "staff_id": "N-A1",
            "date": "2026-11-02",
            "shift_code": "A",
            "reason": "locked",
            "ward_id": "W-B",
        }
    ]
    assert not parse_problem(p6).ok


def test_checker_rejects_unauthorized_missing_and_wrong_fixed_ward() -> None:
    payload = _two_ward_base(authorize_a3_to_b=True, days=1)
    payload["fixed"] = [
        {
            "staff_id": "N-A3",
            "date": "2026-11-02",
            "shift_code": "A",
            "reason": "locked",
            "ward_id": "W-B",
        }
    ]
    parsed = parse_problem(payload)
    assert parsed.ok and parsed.problem is not None, parsed.issues
    d0 = date(2026, 11, 2)
    roster = {("N-A1", d0): "A", ("N-A2", d0): "A", ("N-A3", d0): "A", ("N-B1", d0): "A"}

    # Missing ward assignment
    ev_missing = evaluate_schedule(
        parsed.problem,
        roster,
        ward_assignments={("N-A1", d0): "W-A", ("N-A2", d0): "W-A", ("N-B1", d0): "W-B"},
    )
    assert any(v.rule_id == "multi_ward.missing_ward" for v in ev_missing.violations)

    # Unauthorized ward assignment (N-A1 only allowed in W-A)
    ev_unauth = evaluate_schedule(
        parsed.problem,
        roster,
        ward_assignments={
            ("N-A1", d0): "W-B",
            ("N-A2", d0): "W-A",
            ("N-A3", d0): "W-B",
            ("N-B1", d0): "W-B",
        },
    )
    assert any(v.rule_id == "multi_ward.unauthorized_ward" for v in ev_unauth.violations)

    # Wrong fixed ward_id (N-A3 fixed to W-B but placed in W-A)
    ev_fixed = evaluate_schedule(
        parsed.problem,
        roster,
        ward_assignments={
            ("N-A1", d0): "W-A",
            ("N-A2", d0): "W-A",
            ("N-A3", d0): "W-A",
            ("N-B1", d0): "W-B",
        },
    )
    assert any(v.rule_id == "fixed" for v in ev_fixed.violations)


def test_t08_mentor_requires_same_service_ward_in_multi_ward_mode() -> None:
    payload = {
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
            },
            {"code": "R", "display_name": "休", "state": "rest"},
        ],
        "staff": [
            {"id": "M1", "labels": ["mentor"], "home_ward_id": "W-A"},
            {
                "id": "I1",
                "labels": ["intern"],
                "home_ward_id": "W-B",
                "counts_for_coverage": False,
            },
        ],
        "fixed": [
            {
                "staff_id": "I1",
                "date": "2026-11-02",
                "shift_code": "A",
                "reason": "locked",
                "ward_id": "W-B",
            }
        ],
        "rules": [
            {
                "id": "mentor-same-ward",
                "template": "T08",
                "priority": "hard",
                "business_label": "实习生须同病区带教",
                "params": {
                    "mode": "mentor",
                    "staff_a": {"labels_any": ["intern"]},
                    "staff_b": {"labels_any": ["mentor"]},
                    "shifts": {"codes": ["A"]},
                    "max_mentees_per_mentor": 2,
                },
            }
        ],
    }
    parsed = parse_problem(payload)
    assert parsed.ok and parsed.problem is not None, parsed.issues
    # M1 is only in W-A while I1 is fixed to W-B -> infeasible
    res = solve(parsed.problem, OPTS)
    assert res.status == "infeasible"

    # Authorizing M1 to support W-B makes it feasible and M1 serves W-B
    payload["staff"][0]["support_ward_ids"] = ["W-B"]
    parsed2 = parse_problem(payload)
    assert parsed2.ok and parsed2.problem is not None, parsed2.issues
    res2 = solve(parsed2.problem, OPTS)
    assert res2.status in ("feasible", "optimal")
    assert res2.ward_assignments[("M1", date(2026, 11, 2))] == "W-B"


def test_t02_oncall_with_ward_id_uses_home_ward_consistently() -> None:
    payload = {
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
            },
        ],
        "staff": [
            {"id": "S-A", "home_ward_id": "W-A", "support_ward_ids": ["W-B"]},
            {"id": "S-B", "home_ward_id": "W-B"},
        ],
        "rules": [
            {
                "id": "cov-wb-sb",
                "template": "T02",
                "priority": "hard",
                "business_label": "W-B 备班至少1人",
                "params": {"ward_id": "W-B", "shifts": {"codes": ["SB"]}, "min": 1},
            }
        ],
    }
    parsed = parse_problem(payload)
    assert parsed.ok and parsed.problem is not None, parsed.issues
    res = solve(parsed.problem, OPTS)
    assert res.status in ("feasible", "optimal")
    assert res.roster is not None
    # S-B has home_ward_id == W-B so S-B must cover W-B's SB
    assert any(a.staff_id == "S-B" and a.shift_code == "SB" for a in res.oncall_assignments)
    ev = evaluate_schedule(
        parsed.problem,
        res.roster,
        oncall_assignments=res.oncall_assignments,
        ward_assignments=res.ward_assignments,
    )
    assert ev.violations == ()


def test_legacy_single_ward_fingerprint_unchanged() -> None:
    from factories import base_problem

    parsed = parse_problem(base_problem())
    assert parsed.ok and parsed.problem is not None
    assert fingerprint(parsed.problem) == (
        "sha256:6430e72819b02680df82e3d60b550c26e8bba19cfd76b62fb654d0ffdebb32cd"
    )
