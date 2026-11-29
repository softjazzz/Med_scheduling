"""Codex Round-2A Hard Rules & Roster Correctness Closure Tests.

Covers all 9 Round-2A defects:
1. Joint T08 mentor capacity unified per service ward (1 mentor + 2 WA + 2 WB interns -> rejected).
2. Cross-ward same-code night shift aliases expanded for personal rules (pregnant nurse banned in WB
   in both joint solve and single-ward split revalidation).
3. Persisted revalidation gates adoption & publishable=False on both single-ward and joint paths +
   locked campus tier-3 on-call service_scope round-trip consistency.
4. Legacy roster without is_night (and assignments=NULL) preserves historical night after unrelated
   swap (still counted by monthly max & 48h interval) + local primary frozen segments revalidation.
5. (Engine states-only oncall pruning covered in engine/tests/test_codex_r2a_engine_rules.py.)
6. Historical history.oncall_tail validated by frozen slot & segments after shift code repurposed
   to primary (solve, validation, and publish).
7. Oncall empty rotation list blocks publish after removing last rotation member.
8. HR concurrent transfer on two DB connections atomically claims old staff row (only 1 succeeds).
9. Legacy /swaps preserves full assignments (float-out, external support, auth check) &
   change_requests deletes by true local identity without deleting same-code external support.
"""

from __future__ import annotations

import threading
import uuid
from datetime import date
from typing import Any

import psycopg
from conftest import Api, assert_problem
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, SolveResult, solve
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.auth import Principal
from nsched_api.db import Database
from nsched_api.domain.hospital_interfaces import sync_hr_master
from nsched_api.domain.joint_jobs import write_joint_result
from nsched_api.domain.joint_snapshot import build_joint_snapshot
from nsched_api.domain.rosters import cells_to_roster
from nsched_api.domain.snapshot import build as build_single_snapshot
from nsched_api.domain.workbench import validation
from nsched_api.errors import ApiError
from nsched_api.jobs import write_result
from nsched_api.worker import Worker

OFF_CODE = OFF["code"]
WEEK1_DATES = [f"2026-12-{d:02d}" for d in range(7, 14)]


def _run_worker_once(app_dsn: str) -> None:
    db = Database(app_dsn)
    db.open()
    try:
        assert Worker(db).run_once() is not None
    finally:
        db.close()


def _setup_org(owner: psycopg.Connection, client: Any, name: str) -> dict[str, Any]:
    t = admin.create_tenant(owner, name)
    campus = admin.create_site(owner, t, "C1", "本部")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    wa = admin.create_ward(owner, t, "WA", "心内一区", [campus], department_id=dept)
    wb = admin.create_ward(owner, t, "WB", "心内二区", [campus], department_id=dept)
    wc = admin.create_ward(owner, t, "WC", "心内三区", [campus], department_id=dept)

    nd_id = admin.create_user(owner, t, "护理部主任", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_id, "tenant", t, "write")
    dh_id = admin.create_user(owner, t, "科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_id, "department", dept, "write")
    ha_id = admin.create_user(owner, t, "A区护长", "head_nurse", [wa])
    hb_id = admin.create_user(owner, t, "B区护长", "head_nurse", [wb])
    hc_id = admin.create_user(owner, t, "C区护长", "head_nurse", [wc])

    return {
        "tenant": t,
        "campus": campus,
        "dept": dept,
        "wa": wa,
        "wb": wb,
        "wc": wc,
        "nd_id": nd_id,
        "dh_id": dh_id,
        "ha_id": ha_id,
        "hb_id": hb_id,
        "nd": Api(client, admin.issue_token(owner, nd_id)),
        "dh": Api(client, admin.issue_token(owner, dh_id)),
        "ha": Api(client, admin.issue_token(owner, ha_id)),
        "hb": Api(client, admin.issue_token(owner, hb_id)),
        "hc": Api(client, admin.issue_token(owner, hc_id)),
    }


def _add_staff(
    api: Api,
    ward_id: uuid.UUID,
    code: str,
    emp_no: str,
    name: str,
    *,
    labels: list[str] | None = None,
    pools: list[str] | None = None,
    mentor_qualified: bool = False,
) -> dict[str, Any]:
    r = api.post(
        f"/wards/{ward_id}/staff",
        {
            "code": code,
            "employee_no": emp_no,
            "name": name,
            "labels": labels or ["N2"],
            "pools": pools or ["rotating"],
            "mentor_qualified": mentor_qualified,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _add_shift(api: Api, ward_id: uuid.UUID, shift: dict[str, Any]) -> None:
    r = api.post(f"/wards/{ward_id}/shift-types", shift)
    assert r.status_code == 201, r.text


def _add_period(api: Api, ward_id: uuid.UUID, start: str, end: str) -> dict[str, Any]:
    r = api.post(f"/wards/{ward_id}/periods", {"start_date": start, "end_date": end})
    assert r.status_code == 201, r.text
    return r.json()


def _grant_support(
    dh: Api, dept: uuid.UUID, staff_id: str, home_ward: uuid.UUID, support_ward: uuid.UUID
) -> None:
    r = dh.post(
        f"/departments/{dept}/support-wards",
        {
            "staff_id": staff_id,
            "home_ward_id": str(home_ward),
            "support_ward_id": str(support_ward),
        },
    )
    assert r.status_code == 201, r.text


def _set_gov(nd: Api, ward_id: uuid.UUID, expected_version: int = 0, **kwargs: Any) -> None:
    r = nd.put(
        f"/rule-governance/scopes/ward/{ward_id}",
        {"expected_version": expected_version, **kwargs},
    )
    assert r.status_code == 200, r.text


def _set_rules(api: Api, ward_id: uuid.UUID, rules: list[dict[str, Any]]) -> None:
    r = api.put(
        f"/wards/{ward_id}/rule-set",
        {"expected_version": 0, "rules": [{"rule": rule} for rule in rules]},
    )
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------------------
# 1. Joint T08 cross-ward mentor capacity (P0-06)
# ---------------------------------------------------------------------------


def test_r2a_1_joint_t08_mentor_capacity_blocks_4_mentees_for_1_mentor(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """1 WA mentor + 2 WA interns supporting WB + 2 WB local interns on same shift = 1:4 > 1:2;
    must be rejected by both joint solver and single-ward independent checker."""
    env = _setup_org(owner, client, "r2a-t08")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for api, w in ((ha, wa), (hb, wb)):
        _add_shift(api, w, A)
        _add_shift(api, w, OFF)
        _set_gov(nd, w, mentor_capacity=2)

    ma = _add_staff(ha, wa, "MA", "E101", "A老师", labels=["N3"], mentor_qualified=True)
    ia1 = _add_staff(ha, wa, "IA1", "E102", "A实习1", labels=["intern"])
    ia2 = _add_staff(ha, wa, "IA2", "E103", "A实习2", labels=["intern"])
    _add_staff(hb, wb, "IB1", "E201", "B实习1", labels=["intern"])
    _add_staff(hb, wb, "IB2", "E202", "B实习2", labels=["intern"])

    for st in (ma, ia1, ia2):
        _grant_support(dh, dept, st["id"], wa, wb)

    p_wa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx_for_worker_multi(env["tenant"], (wa, wb), department_ids=(dept,)) as conn:
            jsnap = build_joint_snapshot(
                conn,
                tenant_id=env["tenant"],
                department_id=dept,
                ward_period_pairs=[(wa, uuid.UUID(p_wa["id"])), (wb, uuid.UUID(p_wb["id"]))],
                department_load_balance_enabled=False,
            )
            # Force MA + IA1 + IA2 + IB1 + IB2 onto shift A in WB on day 1 -> 1 mentor, 4 interns
            forced_bad = dict(jsnap.problem)
            forced_bad["fixed"] = [
                {
                    "staff_id": "MA",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
                {
                    "staff_id": "IA1",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
                {
                    "staff_id": "IA2",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
                {
                    "staff_id": "IB1",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
                {
                    "staff_id": "IB2",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
            ]
            parsed_bad = parse_problem(forced_bad)
            assert parsed_bad.problem is not None, parsed_bad.issues
            res_bad = solve(parsed_bad.problem, SolveOptions(time_limit_s=5))
            assert res_bad.status == "infeasible"

            # Single-ward independent validation on WB split with 4 interns & 1 mentor -> rejected
            p_wb_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wb["id"]),)
            ).fetchone()
            assert p_wb_row is not None
            wb_snap = build_single_snapshot(conn, wb, p_wb_row)
            wb_prob = parse_problem(wb_snap.problem).problem
            assert wb_prob is not None
            wb_scope = {"level": "ward", "id": str(wb)}
            wb_bad_cells = {
                "IB1": ["A"] + [OFF_CODE] * 6,
                "IB2": ["A"] + [OFF_CODE] * 6,
            }
            wb_bad_assigns = [
                {
                    "staff": sc,
                    "date": d,
                    "slot": "primary",
                    "shift_code": code,
                    "service_scope": wb_scope,
                }
                for sc, row in wb_bad_cells.items()
                for d, code in zip(WEEK1_DATES, row, strict=True)
            ] + [
                {
                    "staff": "MA",
                    "staff_id": ma["id"],
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "A",
                    "service_scope": wb_scope,
                    "is_external_support": True,
                    "home_ward_id": str(wa),
                },
                {
                    "staff": "IA1",
                    "staff_id": ia1["id"],
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "A",
                    "service_scope": wb_scope,
                    "is_external_support": True,
                    "home_ward_id": str(wa),
                },
                {
                    "staff": "IA2",
                    "staff_id": ia2["id"],
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "A",
                    "service_scope": wb_scope,
                    "is_external_support": True,
                    "home_ward_id": str(wa),
                },
            ]
            val_bad = validation(
                wb_prob,
                cells_to_roster(wb_bad_cells, date(2026, 12, 7)),
                assignments=wb_bad_assigns,
                ward_id=wb,
                conn=conn,
            )
            assert val_bad["hard_violations"] > 0

            # Allow 1:2 (MA + IA1 + IB1 on A in WB; IA2 & IB2 on OFF) -> passes solver & checker
            forced_ok = dict(jsnap.problem)
            forced_ok["fixed"] = [
                {
                    "staff_id": "MA",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
                {
                    "staff_id": "IA1",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
                {
                    "staff_id": "IA2",
                    "date": "2026-12-07",
                    "shift_code": OFF_CODE,
                    "reason": "locked",
                },
                {
                    "staff_id": "IB1",
                    "date": "2026-12-07",
                    "shift_code": "A",
                    "ward_id": "WB",
                    "reason": "locked",
                },
                {
                    "staff_id": "IB2",
                    "date": "2026-12-07",
                    "shift_code": OFF_CODE,
                    "reason": "locked",
                },
            ]
            parsed_ok = parse_problem(forced_ok)
            assert parsed_ok.problem is not None, parsed_ok.issues
            res_ok = solve(parsed_ok.problem, SolveOptions(time_limit_s=5))
            assert res_ok.status in ("optimal", "feasible")

            wb_ok_cells = {
                "IB1": ["A"] + [OFF_CODE] * 6,
                "IB2": [OFF_CODE] * 7,
            }
            wb_ok_assigns = [
                {
                    "staff": sc,
                    "date": d,
                    "slot": "primary",
                    "shift_code": code,
                    "service_scope": wb_scope,
                }
                for sc, row in wb_ok_cells.items()
                for d, code in zip(WEEK1_DATES, row, strict=True)
            ] + [
                {
                    "staff": "MA",
                    "staff_id": ma["id"],
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "A",
                    "service_scope": wb_scope,
                    "is_external_support": True,
                    "home_ward_id": str(wa),
                },
                {
                    "staff": "IA1",
                    "staff_id": ia1["id"],
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "A",
                    "service_scope": wb_scope,
                    "is_external_support": True,
                    "home_ward_id": str(wa),
                },
            ]
            val_ok = validation(
                wb_prob,
                cells_to_roster(wb_ok_cells, date(2026, 12, 7)),
                assignments=wb_ok_assigns,
                ward_id=wb,
                conn=conn,
            )
            assert val_ok["hard_violations"] == 0, val_ok

            # Regression (audit P1): when WB's template A changes (08:00-16:00 -> 08:30-16:30),
            # local intern IB1 and external mentor MA holding identical frozen 08:00-16:00
            # must share the same frozen shift alias (FZ1.A) so T08 mentor pairing still passes.
            wb_shifts = hb.get(f"/wards/{wb}/shift-types").json()
            wb_a_row = next(s for s in wb_shifts if s["code"] == "A")
            assert (
                hb.patch(
                    f"/wards/{wb}/shift-types/{wb_a_row['id']}",
                    {
                        "expected_version": wb_a_row["version"],
                        "segments": [{"start": "08:30", "end": "16:30"}],
                    },
                ).status_code
                == 200
            )
            wb_snap_mut = build_single_snapshot(conn, wb, p_wb_row)
            wb_prob_mut = parse_problem(wb_snap_mut.problem).problem
            assert wb_prob_mut is not None
            frozen_segs = [{"start": "08:00", "end": "16:00", "day_offset": 0}]
            wb_frozen_ok = [
                (
                    dict(a)
                    | {
                        "segments": frozen_segs,
                        "paid_minutes": 480,
                        "is_night": False,
                    }
                    if a["shift_code"] == "A"
                    else dict(a)
                )
                for a in wb_ok_assigns
            ]
            val_frozen_ok = validation(
                wb_prob_mut,
                cells_to_roster(wb_ok_cells, date(2026, 12, 7)),
                assignments=wb_frozen_ok,
                ward_id=wb,
                conn=conn,
            )
            assert val_frozen_ok["hard_violations"] == 0, val_frozen_ok
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. Cross-ward same-code night shift ban for pregnant nurse (P1-07)
# ---------------------------------------------------------------------------


def test_r2a_2_cross_ward_same_code_night_ban_pregnant_nurse_joint_and_split(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """WA pregnant nurse authorized for WB where WA N (22:00-08:00) and WB N (21:00-07:00)
    share code 'N' with different segments must be barred from WB N in BOTH joint solve and
    single-ward split revalidation."""
    env = _setup_org(owner, client, "r2a-preg-cross")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    n_wa = {**N, "segments": [{"start": "22:00", "end": "08:00"}]}
    n_wb = {**N, "segments": [{"start": "21:00", "end": "07:00"}]}
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, n_wa)
    _add_shift(ha, wa, OFF)
    _add_shift(hb, wb, A)
    _add_shift(hb, wb, n_wb)
    _add_shift(hb, wb, OFF)

    _set_gov(nd, wa, pregnancy_prohibition_enabled=True)
    _set_gov(nd, wb, pregnancy_prohibition_enabled=True)

    pa = _add_staff(ha, wa, "PA", "E301", "孕哺护士A")
    _add_staff(hb, wb, "B1", "E302", "B区护士1")

    # Pregnant restriction window for PA covering 2026-12-01..31 (recorded by ward head nurse)
    r_preg = ha.post(
        f"/wards/{wa}/staff/{pa['id']}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": "2026-12-01",
            "end_date": "2026-12-31",
        },
    )
    assert r_preg.status_code == 201, r_preg.text

    _grant_support(dh, dept, pa["id"], wa, wb)

    # WB requires 2 night shifts on 2026-12-07 -> impossible without PA working WB's N!
    _set_rules(
        hb,
        wb,
        [
            {
                "id": "wb-need-2n",
                "template": "T02",
                "priority": "hard",
                "business_label": "B区夜班需2人",
                "params": {
                    "shifts": {"codes": ["N"]},
                    "dates": {"dates": ["2026-12-07"]},
                    "min": 2,
                },
            }
        ],
    )

    # Also add a T13 pattern rule on WA referencing 'N' to verify `steps` alias expansion (audit P2)
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "wa-t13-steps",
                "template": "T13",
                "priority": "low",
                "business_label": "夜班后休模式",
                "params": {
                    "steps": [{"codes": ["N"]}, {"codes": [OFF_CODE]}],
                    "window": "horizon",
                    "min_occurrences": 1,
                },
            }
        ],
    )

    p_wa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx_for_worker_multi(env["tenant"], (wa, wb), department_ids=(dept,)) as conn:
            jsnap = build_joint_snapshot(
                conn,
                tenant_id=env["tenant"],
                department_id=dept,
                ward_period_pairs=[(wa, uuid.UUID(p_wa["id"])), (wb, uuid.UUID(p_wb["id"]))],
                department_load_balance_enabled=False,
            )
            # Verify T13 `steps[0]` expanded WA's 'N' across both WA and WB variants
            t13_rule = next(r for r in jsnap.problem["rules"] if r.get("template") == "T13")
            assert len(t13_rule["params"]["steps"][0]["codes"]) == 2
            # Joint solve must refuse assigning PA to WB's N variant -> infeasible
            parsed = parse_problem(jsnap.problem)
            assert parsed.problem is not None, parsed.issues
            res = solve(parsed.problem, SolveOptions(time_limit_s=5))
            assert res.status == "infeasible", f"Pregnant PA was assigned WB N! roster={res.roster}"

            # Single-ward independent validation on WA when PA floats out to WB on N (21:00-07:00)
            p_wa_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wa["id"]),)
            ).fetchone()
            assert p_wa_row is not None
            wa_snap = build_single_snapshot(conn, wa, p_wa_row)
            wa_prob = parse_problem(wa_snap.problem).problem
            assert wa_prob is not None
            wa_scope = {"level": "ward", "id": str(wa)}
            pa_cells = {"PA": ["N"] + [OFF_CODE] * 6}
            float_out_n_assign = [
                {
                    "staff": "PA",
                    "staff_id": pa["id"],
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "N",
                    "service_scope": {"level": "ward", "id": str(wb)},
                    "segments": [{"start": "21:00", "end": "07:00", "day_offset": 0}],
                    "paid_minutes": 600,
                    "is_night": True,
                    "source": "joint_solve",
                }
            ] + [
                {
                    "staff": "PA",
                    "staff_id": pa["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": OFF_CODE,
                    "service_scope": wa_scope,
                    "segments": [],
                    "paid_minutes": 0,
                    "is_night": False,
                    "source": "joint_solve",
                }
                for d in WEEK1_DATES[1:]
            ]
            val_wa = validation(
                wa_prob,
                cells_to_roster(pa_cells, date(2026, 12, 7)),
                assignments=float_out_n_assign,
                ward_id=wa,
                conn=conn,
            )
            assert val_wa["hard_violations"] > 0, (
                "Single-ward split validation must reject pregnant PA floating out to WB N"
            )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. Persisted revalidation gates adoption/publishable + locked campus tier-3
# ---------------------------------------------------------------------------


def test_r2a_3_persisted_revalidation_gate_and_locked_campus_tier3_roundtrip(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """(a) Hard violations in persisted revalidation reject adoption & force publishable=False
    on both single-ward and joint worker write paths;
    (b) Locked campus-level tier-3 on-call preserves service_scope.level=='campus' & campus_id
    across both single-ward and joint solve round-trips."""
    env = _setup_org(owner, client, "r2a-p002-gate")
    wa, wb, dept, campus = env["wa"], env["wb"], env["dept"], env["campus"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    oc3_shift = {
        "code": "OC3",
        "display_name": "院区三值",
        "color": "#eb2f96",
        "state": "work",
        "segments": [{"start": "18:00", "end": "08:00"}],
        "paid_minutes": 0,
        "tags": ["oncall_tier3"],
        "perf_eligible": False,
    }
    for api, w in ((ha, wa), (hb, wb)):
        _add_shift(api, w, A)
        _add_shift(api, w, OFF)
        _add_shift(api, w, oc3_shift)

    _add_staff(ha, wa, "S1", "E401", "A护1")
    _add_staff(ha, wa, "S2", "E402", "A护2")
    _add_staff(hb, wb, "B1", "E403", "B护1")

    _set_rules(
        ha,
        wa,
        [
            {
                "id": "wa-need-a",
                "template": "T02",
                "priority": "hard",
                "business_label": "A区白班需1人",
                "params": {"shifts": {"codes": ["A"]}, "min": 1},
            }
        ],
    )

    p_wa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    # (b) Save draft v1 in WA with locked campus tier-3 on-call for S1 on 2026-12-07
    v1_assigns = [
        {
            "staff": "S1",
            "date": "2026-12-07",
            "slot": "oncall_tier3",
            "shift_code": "OC3",
            "service_scope": {"level": "campus", "id": str(campus)},
        },
        *[
            {
                "staff": "S1",
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE,
                "service_scope": {"level": "ward", "id": str(wa)},
            }
            for d in WEEK1_DATES[1:]
        ],
        *[
            {
                "staff": "S2",
                "date": d,
                "slot": "primary",
                "shift_code": "A",
                "service_scope": {"level": "ward", "id": str(wa)},
            }
            for d in WEEK1_DATES
        ],
    ]
    r_v1 = nd.post(
        f"/wards/{wa}/periods/{p_wa['id']}/rosters",
        {
            "expected_version": 0,
            "assignments": v1_assigns,
            "locks": [{"staff": "S1", "date": "2026-12-07", "slot": "oncall_tier3"}],
        },
    )
    assert r_v1.status_code == 201, r_v1.text

    # Single-ward re-solve -> locked campus tier-3 must round-trip with level=='campus' & campus_id
    r_job = ha.post(f"/wards/{wa}/periods/{p_wa['id']}/solve-jobs", {"time_limit_s": 5})
    assert r_job.status_code == 202, r_job.text
    _run_worker_once(app_dsn)
    job_done = ha.get(f"/wards/{wa}/solve-jobs/{r_job.json()['id']}").json()
    assert job_done["status"] == "succeeded"
    assert job_done["result"]["adopted"] is True
    assert job_done["result"]["publishable"] is True
    v2_ver = job_done["result"]["roster_version"]
    v2_body = ha.get(f"/wards/{wa}/periods/{p_wa['id']}/rosters/{v2_ver}").json()
    oc3_items = [
        a
        for a in v2_body["assignments"]
        if a["slot"] == "oncall_tier3" and a["date"] == "2026-12-07" and a["staff"] == "S1"
    ]
    assert len(oc3_items) == 1
    assert oc3_items[0]["service_scope"] == {"level": "campus", "id": str(campus)}

    # Joint solve -> locked campus tier-3 must STILL round-trip with level=='campus' & campus_id
    r_jjob = dh.post(
        f"/departments/{dept}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(wa), "period_id": p_wa["id"]},
                {"ward_id": str(wb), "period_id": p_wb["id"]},
            ],
            "time_limit_s": 5,
            "department_load_balance_enabled": False,
        },
    )
    assert r_jjob.status_code == 202, r_jjob.text
    _run_worker_once(app_dsn)
    jjob_done = dh.get(f"/departments/{dept}/joint-solve-jobs/{r_jjob.json()['id']}").json()
    assert jjob_done["status"] == "succeeded"
    assert jjob_done["publishable"] is True
    wa_ward_res = next(w for w in jjob_done["wards"] if w["ward_id"] == str(wa))
    assert wa_ward_res["adopted"] is True
    v3_body = ha.get(
        f"/wards/{wa}/periods/{p_wa['id']}/rosters/{wa_ward_res['result_roster_version']}"
    ).json()
    oc3_joint = [
        a
        for a in v3_body["assignments"]
        if a["slot"] == "oncall_tier3" and a["date"] == "2026-12-07" and a["staff"] == "S1"
    ]
    assert len(oc3_joint) == 1
    assert oc3_joint[0]["service_scope"] == {"level": "campus", "id": str(campus)}

    # (a) Persisted revalidation hard-violation gate:
    # Single-ward: simulate a SolveResult claiming publishable=True but violating WA coverage
    db = Database(app_dsn)
    db.open()
    try:
        r_job_bad = ha.post(f"/wards/{wa}/periods/{p_wa['id']}/solve-jobs", {"time_limit_s": 5})
        assert r_job_bad.status_code == 202, r_job_bad.text
        bad_job_id = uuid.UUID(r_job_bad.json()["id"])
        with db.tx_for_worker(env["tenant"], wa) as conn:
            job_row = conn.execute(
                "SELECT * FROM solve_job WHERE id = %s", (bad_job_id,)
            ).fetchone()
            assert job_row is not None
            in_row = conn.execute(
                "SELECT id, problem, rule_set_version, config_version, requests_version "
                "FROM solve_input WHERE id = %s",
                (job_row["input_id"],),
            ).fetchone()
            assert in_row is not None
            prob = parse_problem(in_row["problem"]).problem
            assert prob is not None
            head_before = conn.execute(
                "SELECT roster_version FROM schedule_period WHERE id = %s",
                (uuid.UUID(p_wa["id"]),),
            ).fetchone()
            assert head_before is not None

            all_off_single = {
                (s, date.fromisoformat(d)): OFF_CODE for s in ("S1", "S2") for d in WEEK1_DATES
            }
            fake_bad_result = SolveResult(
                status="optimal",
                roster=all_off_single,
                publishable=True,
                message="fake ok",
                violations=(),
                stages=(),
                measures={},
                stats={},
            )
            write_result(
                conn,
                job=job_row,
                tenant_id=env["tenant"],
                ward_id=wa,
                input_row=in_row,
                problem=prob,
                result=fake_bad_result,
            )
            head_after = conn.execute(
                "SELECT roster_version FROM schedule_period WHERE id = %s",
                (uuid.UUID(p_wa["id"]),),
            ).fetchone()
            assert head_after is not None
            assert head_after["roster_version"] == head_before["roster_version"]
            sr = conn.execute(
                "SELECT publishable, adopted, roster_version FROM solve_result WHERE job_id = %s",
                (bad_job_id,),
            ).fetchone()
            assert sr is not None
            assert sr["adopted"] is False
            assert sr["publishable"] is False
            rv_bad = conn.execute(
                "SELECT hard_violations, publishable FROM roster_version "
                "WHERE period_id = %s AND version = %s",
                (uuid.UUID(p_wa["id"]), sr["roster_version"]),
            ).fetchone()
            assert rv_bad is not None
            assert rv_bad["hard_violations"] > 0
            assert rv_bad["publishable"] is False

        # Joint path: simulate a SolveResult claiming publishable=True but violating WA coverage
        r_jjob_bad = dh.post(
            f"/departments/{dept}/joint-solve-jobs",
            {
                "ward_periods": [
                    {"ward_id": str(wa), "period_id": p_wa["id"]},
                    {"ward_id": str(wb), "period_id": p_wb["id"]},
                ],
                "time_limit_s": 5,
                "department_load_balance_enabled": False,
            },
        )
        assert r_jjob_bad.status_code == 202, r_jjob_bad.text
        bad_jjob_id = uuid.UUID(r_jjob_bad.json()["id"])
        with db.tx_for_worker_multi(env["tenant"], (wa, wb), department_ids=(dept,)) as conn:
            jrow = conn.execute(
                "SELECT * FROM joint_solve_job WHERE id = %s", (bad_jjob_id,)
            ).fetchone()
            assert jrow is not None
            jwards = conn.execute(
                "SELECT * FROM joint_solve_job_ward WHERE joint_job_id = %s ORDER BY ward_id",
                (bad_jjob_id,),
            ).fetchall()
            jprob = parse_problem(jrow["problem"]).problem
            assert jprob is not None
            wa_head_before_row = conn.execute(
                "SELECT roster_version FROM schedule_period WHERE id = %s",
                (uuid.UUID(p_wa["id"]),),
            ).fetchone()
            assert wa_head_before_row is not None
            wa_head_before = wa_head_before_row["roster_version"]
            all_off_joint = {
                (s, date.fromisoformat(d)): OFF_CODE
                for s in ("S1", "S2", "B1")
                for d in WEEK1_DATES
            }
            fake_bad_joint = SolveResult(
                status="optimal",
                roster=all_off_joint,
                publishable=True,
                message="fake joint ok",
                violations=(),
                stages=(),
                measures={},
                stats={},
            )
            write_joint_result(
                conn,
                job=jrow,
                job_wards=jwards,
                tenant_id=env["tenant"],
                problem=jprob,
                result=fake_bad_joint,
            )
            wa_head_after_row = conn.execute(
                "SELECT roster_version FROM schedule_period WHERE id = %s",
                (uuid.UUID(p_wa["id"]),),
            ).fetchone()
            assert wa_head_after_row is not None
            assert wa_head_after_row["roster_version"] == wa_head_before
            jj_after = conn.execute(
                "SELECT publishable FROM joint_solve_job WHERE id = %s", (jrow["id"],)
            ).fetchone()
            assert jj_after is not None and jj_after["publishable"] is False
            jw_wa = conn.execute(
                "SELECT adopted, stale_rejected FROM joint_solve_job_ward "
                "WHERE joint_job_id = %s AND ward_id = %s",
                (jrow["id"], wa),
            ).fetchone()
            assert jw_wa is not None
            assert jw_wa["adopted"] is False
            assert jw_wa["stale_rejected"] is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Legacy night preserved after unrelated swap + local frozen segments check
# ---------------------------------------------------------------------------


def test_r2a_4_legacy_night_preserved_on_unrelated_swap_and_local_frozen_segments_checked(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """(a) Legacy published roster lacking is_night on assignments (and assignments=NULL)
    keeps historical night intact after an unrelated change_request swap, so next week's
    monthly night max and 48h interval still enforce it;
    (b) workbench.validation validates local primary frozen segments when template mutated."""
    env = _setup_org(owner, client, "r2a-legacy-night")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    _add_shift(ha, wa, A)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    n2_shift = {
        **N,
        "code": "N2",
        "display_name": "夜班二",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "tags": ["night"],
        "is_night": True,
    }
    _add_shift(ha, wa, n2_shift)
    _set_gov(nd, wa, monthly_night_max=1, night_interval_hours=48)

    s1 = _add_staff(ha, wa, "S1", "E501", "护1")
    s2 = _add_staff(ha, wa, "S2", "E502", "护2")
    s3 = _add_staff(ha, wa, "S3", "E503", "护3")

    # Week 1: 2026-12-07..13 — S1 works N on Sunday 2026-12-13; S2/S3 work A/OFF on 2026-12-07
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    r_v1 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S1": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N"],
                "S2": ["A", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
                "S3": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
            },
        },
    )
    assert r_v1.status_code == 201, r_v1.text
    assert (
        ha.post(f"/wards/{wa}/periods/{p1['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Simulate legacy v1 format: strip `is_night` from stored assignments (older schema)
    row_v1 = owner.execute(
        "SELECT assignments FROM roster_version WHERE period_id = %s AND version = 1",
        (uuid.UUID(p1["id"]),),
    ).fetchone()
    assert row_v1 is not None and row_v1[0] is not None
    stripped = [{k: v for k, v in item.items() if k != "is_night"} for item in row_v1[0]]
    owner.execute(
        "UPDATE roster_version SET assignments = %s WHERE period_id = %s AND version = 1",
        (Jsonb(stripped), uuid.UUID(p1["id"])),
    )

    # Mutate template 'N' to a day shift (is_night=False, tags=['day'], 08:00-16:00)
    shifts_list = ha.get(f"/wards/{wa}/shift-types").json()
    n_row = next(s for s in shifts_list if s["code"] == "N")
    r_mut = ha.patch(
        f"/wards/{wa}/shift-types/{n_row['id']}",
        {
            "expected_version": n_row["version"],
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert r_mut.status_code == 200, r_mut.text

    # Unrelated swap between S2 and S3 on 2026-12-07 via change_request
    n2_user_id = admin.create_user(owner, env["tenant"], "护2账号", "nurse", [wa])
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s", (uuid.UUID(s2["id"]), n2_user_id)
    )
    n2_api = Api(client, admin.issue_token(owner, n2_user_id))
    r_cr = n2_api.post(
        f"/wards/{wa}/periods/{p1['id']}/change-requests",
        {
            "request_type": "shift_swap",
            "target_date": "2026-12-07",
            "target_staff_id": s3["id"],
            "payload": {"target_date_b": "2026-12-07"},
            "note": "无关换班",
        },
    )
    assert r_cr.status_code == 201, r_cr.text
    cr_id = r_cr.json()["id"]
    r_app = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/change-requests/{cr_id}/approve",
        {"expected_version": 1},
    )
    assert r_app.status_code == 200, r_app.text

    # Verify v2 preserved S1's 2026-12-13 night shift as is_night=True (NOT False!)
    v2_row = owner.execute(
        "SELECT assignments FROM roster_version WHERE period_id = %s AND version = 2",
        (uuid.UUID(p1["id"]),),
    ).fetchone()
    assert v2_row is not None
    s1_sun = next(a for a in v2_row[0] if a["staff"] == "S1" and a["date"] == "2026-12-13")
    assert s1_sun.get("is_night") is True, f"Historical night wiped! item={s1_sun}"

    # Week 2: 2026-12-14..20 — assigning S1 a night shift N2 on 2026-12-14 violates BOTH
    # monthly_night_max=1 and 48h night interval!
    p2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    r_p2_v1 = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S1": ["N2", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
                "S2": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
                "S3": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
            },
        },
    )
    assert r_p2_v1.status_code == 201, r_p2_v1.text
    r_p2_pub = ha.post(f"/wards/{wa}/periods/{p2['id']}/publish", {"expected_version": 1})
    prob = assert_problem(r_p2_pub, 422, "PUBLISH_BLOCKED")
    rule_ids = {e.get("rule_id") for e in prob.get("errors", [])}
    assert "gov-monthly-night-max" in rule_ids
    assert "gov-night-interval" in rule_ids

    # Also verify legacy assignments=NULL row preserves historical night on unrelated swap!
    owner.execute(
        "UPDATE roster_version SET assignments = NULL WHERE period_id = %s AND version = 2",
        (uuid.UUID(p1["id"]),),
    )
    # Restore solve_input of v2 to reflect original N=night (simulating a pre-mutation legacy row)
    v1_input_id = owner.execute(
        "SELECT input_id FROM roster_version WHERE period_id = %s AND version = 1",
        (uuid.UUID(p1["id"]),),
    ).fetchone()
    assert v1_input_id is not None
    owner.execute(
        "UPDATE roster_version SET input_id = %s WHERE period_id = %s AND version = 2",
        (v1_input_id[0], uuid.UUID(p1["id"])),
    )
    r_cr2 = n2_api.post(
        f"/wards/{wa}/periods/{p1['id']}/change-requests",
        {
            "request_type": "shift_swap",
            "target_date": "2026-12-07",
            "target_staff_id": s3["id"],
            "payload": {"target_date_b": "2026-12-07"},
            "note": "旧NULL班表无关换班",
        },
    )
    assert r_cr2.status_code == 201, r_cr2.text
    r_app2 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/change-requests/{r_cr2.json()['id']}/approve",
        {"expected_version": 1},
    )
    assert r_app2.status_code == 200, r_app2.text
    v3_row = owner.execute(
        "SELECT assignments FROM roster_version WHERE period_id = %s AND version = 3",
        (uuid.UUID(p1["id"]),),
    ).fetchone()
    assert v3_row is not None
    s1_sun_v3 = next(a for a in v3_row[0] if a["staff"] == "S1" and a["date"] == "2026-12-13")
    assert s1_sun_v3.get("is_night") is True, f"NULL-assignments night wiped! item={s1_sun_v3}"

    # (b) Local primary frozen segments revalidation in workbench.validation:
    # Current template A is 08:00-16:00 (no overlap with N2 22:00-08:00),
    # while local primary assignment has frozen segments 07:00-15:00 (OVERLAPS 22:00-08:00!).
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx_for_worker(env["tenant"], wa) as conn:
            p2_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p2["id"]),)
            ).fetchone()
            assert p2_row is not None
            snap2 = build_single_snapshot(conn, wa, p2_row)
            prob2 = parse_problem(snap2.problem).problem
            assert prob2 is not None
            local_cells = {
                "S1": [OFF_CODE] * 7,
                "S2": ["N2", "A", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
                "S3": [OFF_CODE] * 7,
            }
            ward_scope = {"level": "ward", "id": str(wa)}
            local_frozen_assigns = [
                {
                    "staff": "S2",
                    "date": "2026-12-14",
                    "slot": "primary",
                    "shift_code": "N2",
                    "service_scope": ward_scope,
                    "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                    "paid_minutes": 600,
                    "is_night": True,
                },
                {
                    "staff": "S2",
                    "date": "2026-12-15",
                    "slot": "primary",
                    "shift_code": "A",
                    "service_scope": ward_scope,
                    "segments": [{"start": "07:00", "end": "15:00", "day_offset": 0}],
                    "paid_minutes": 480,
                    "is_night": False,
                },
            ]
            # Without frozen segments, N2 (22:00-08:00) -> A (08:00-16:00) has 0 overlap:
            val_template = validation(
                prob2, cells_to_roster(local_cells, date(2026, 12, 14)), ward_id=wa, conn=conn
            )
            assert val_template["hard_violations"] == 0, val_template
            # With frozen segments 07:00-15:00 on S2's 2026-12-15 A shift -> overlap MUST be caught!
            val_frozen = validation(
                prob2,
                cells_to_roster(local_cells, date(2026, 12, 14)),
                assignments=local_frozen_assigns,
                ward_id=wa,
                conn=conn,
            )
            assert val_frozen["hard_violations"] > 0
            assert any(v["rule_id"] == "route_a.overlap" for v in val_frozen["violations"])
    finally:
        db.close()

    assert s1["id"]


# ---------------------------------------------------------------------------
# 6. history.oncall_tail validated by frozen slot & segments after repurpose
# ---------------------------------------------------------------------------


def test_r2a_6_oncall_tail_repurposed_to_primary_works_on_solve_and_publish(
    owner: psycopg.Connection, client: Any
) -> None:
    """After week 1 publishes OC2 (oncall_tier2 22:00-08:00) and week 2 repurposes OC2 to a
    primary day shift (08:00-16:00), week 2 snapshot validates, blocks overlapping 07:30-15:30,
    and allows non-overlapping 08:00-16:00."""
    env = _setup_org(owner, client, "r2a-oncall-tail")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    d730 = {
        "code": "D730",
        "display_name": "早白班",
        "color": "#1890ff",
        "state": "work",
        "segments": [{"start": "07:30", "end": "15:30"}],
        "paid_minutes": 480,
        "tags": ["day"],
    }
    oc2_tier2 = {
        "code": "OC2",
        "display_name": "二值",
        "color": "#722ed1",
        "state": "work",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 0,
        "tags": ["oncall_tier2"],
        "perf_eligible": False,
    }
    _add_shift(ha, wa, d730)
    _add_shift(ha, wa, oc2_tier2)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, pregnancy_prohibition_enabled=True)
    _add_staff(ha, wa, "S1", "E601", "护1")

    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    ward_scope = {"level": "ward", "id": str(wa)}
    w1_assigns = [
        {
            "staff": "S1",
            "date": f"2026-12-{d:02d}",
            "slot": "primary",
            "shift_code": OFF_CODE,
            "service_scope": ward_scope,
        }
        for d in range(7, 13)
    ] + [
        {
            "staff": "S1",
            "date": "2026-12-13",
            "slot": "oncall_tier2",
            "shift_code": "OC2",
            "service_scope": ward_scope,
        }
    ]
    r_w1 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {"expected_version": 0, "assignments": w1_assigns},
    )
    assert r_w1.status_code == 201, r_w1.text
    r_sub = ha.post(f"/wards/{wa}/periods/{p1['id']}/approvals/submit", {"expected_version": 1})
    assert r_sub.status_code == 201, r_sub.text
    assert (
        env["dh"]
        .post(
            f"/wards/{wa}/periods/{p1['id']}/approvals/{r_sub.json()['id']}/approve",
            {"expected_version": r_sub.json()["version"]},
        )
        .status_code
        == 200
    )
    assert (
        ha.post(f"/wards/{wa}/periods/{p1['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Repurpose OC2 into a primary day shift (08:00-16:00) before week 2!
    shifts_list = ha.get(f"/wards/{wa}/shift-types").json()
    oc2_row = next(s for s in shifts_list if s["code"] == "OC2")
    r_patch = ha.patch(
        f"/wards/{wa}/shift-types/{oc2_row['id']}",
        {
            "expected_version": oc2_row["version"],
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
        },
    )
    assert r_patch.status_code == 200, r_patch.text

    p2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    # Overlapping Monday D730 (07:30-15:30) must be blocked at publish (422 PUBLISH_BLOCKED)
    r_w2_bad = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {"S1": ["D730", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]},
        },
    )
    assert r_w2_bad.status_code == 201, r_w2_bad.text
    r_pub_bad = ha.post(f"/wards/{wa}/periods/{p2['id']}/publish", {"expected_version": 1})
    prob = assert_problem(r_pub_bad, 422, "PUBLISH_BLOCKED")
    assert any(e.get("rule_id") == "route_a.overlap" for e in prob.get("errors", []))

    # Non-overlapping Monday OC2 (now primary 08:00-16:00) must succeed!
    r_w2_ok = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters",
        {
            "expected_version": 1,
            "cells": {"S1": ["OC2", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]},
        },
    )
    assert r_w2_ok.status_code == 201, r_w2_ok.text
    assert (
        ha.post(f"/wards/{wa}/periods/{p2['id']}/publish", {"expected_version": 2}).status_code
        == 200
    )


# ---------------------------------------------------------------------------
# 7. Oncall empty rotation list blocks publish (P0-03)
# ---------------------------------------------------------------------------


def test_r2a_7_oncall_empty_rotation_blocks_publish_after_removing_last_member(
    owner: psycopg.Connection, client: Any
) -> None:
    """After creating a draft on-call schedule, removing the last rotation member must cause
    publish to be rejected (never silently skipped)."""
    env = _setup_org(owner, client, "r2a-oncall-empty-rot")
    wa, dept, ha, dh = env["wa"], env["dept"], env["ha"], env["dh"]
    s1 = _add_staff(ha, wa, "OC1", "E701", "值班员1")

    defn = dh.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept),
            "name": "内科二值",
            "shift_code": "OC2",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()

    # Empty rotation initially -> manual schedule add must be rejected (422)
    r_empty_add = dh.post(
        "/oncall/schedules",
        {"definition_id": defn["id"], "duty_date": "2026-12-14", "staff_id": s1["id"]},
    )
    assert_problem(r_empty_add, 422, "ONCALL_STAFF_NOT_QUALIFIED")

    # Add s1 to rotation -> create draft succeeds
    r_rot1 = dh.put(
        f"/oncall/definitions/{defn['id']}/rotation",
        {
            "expected_version": defn["version"],
            "members": [{"staff_id": s1["id"], "sort_order": 0, "qualified": True, "active": True}],
        },
    )
    assert r_rot1.status_code == 200, r_rot1.text
    r_draft = dh.post(
        "/oncall/schedules",
        {"definition_id": defn["id"], "duty_date": "2026-12-14", "staff_id": s1["id"]},
    )
    assert r_draft.status_code == 201, r_draft.text

    # Remove last rotation member -> rotation list is now empty
    r_rot_clear = dh.put(
        f"/oncall/definitions/{defn['id']}/rotation",
        {"expected_version": r_rot1.json()["version"], "members": []},
    )
    assert r_rot_clear.status_code == 200, r_rot_clear.text

    # Attempt publish -> MUST be rejected (409 ONCALL_STAFF_NOT_QUALIFIED)
    r_pub = dh.post(
        "/oncall/schedules/publish",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept),
            "date_from": "2026-12-14",
            "date_to": "2026-12-14",
        },
    )
    assert_problem(r_pub, 409, "ONCALL_STAFF_NOT_QUALIFIED")


# ---------------------------------------------------------------------------
# 8. HR concurrent transfer atomic claim on two DB connections (P0-01)
# ---------------------------------------------------------------------------


def test_r2a_8_hr_concurrent_transfer_two_connections_only_one_succeeds(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Two concurrent DB connections attempting HR transfer of the same employee_no:
    atomic `UPDATE staff ... AND archived_at IS NULL RETURNING id` guarantees strictly 1
    transfer succeeds and 1 fails with 409 HR_CONCURRENT_TRANSFER."""
    env = _setup_org(owner, client, "r2a-hr-race")
    wa, wb, wc, ha = env["wa"], env["wb"], env["wc"], env["ha"]

    s_orig = _add_staff(ha, wa, "TR1", "EMP-RACE-01", "调动测试护士")
    assert (
        ha.post(
            f"/wards/{wa}/staff/{s_orig['id']}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": "2026-12-01",
                "end_date": "2026-12-31",
            },
        ).status_code
        == 201
    )

    principal = Principal(
        user_id=env["nd_id"],
        tenant_id=env["tenant"],
        role="nursing_dept",
        display_name="护理部主任",
        read_ward_ids=frozenset({wa, wb, wc}),
        write_ward_ids=frozenset({wa, wb, wc}),
        has_tenant_read_scope=True,
        has_tenant_write_scope=True,
    )

    class _FakeReq:
        class _Client:
            host = "127.0.0.1"

        class _State:
            trace_id = "r2a-hr-race"

        client = _Client()
        state = _State()
        headers: dict[str, str] = {"X-Client-Channel": "pc"}

    barrier = threading.Barrier(2, timeout=10)
    results: list[tuple[str, Any]] = []
    lock = threading.Lock()

    class _SyncConnProxy:
        """Wraps a real psycopg connection to align both threads right before the UPDATE."""

        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self._waited = False

        def execute(self, query: Any, params: Any = None) -> Any:
            q_str = str(query)
            if not self._waited and "UPDATE staff SET archived_at = now()" in q_str:
                self._waited = True
                barrier.wait()
            return self._inner.execute(query, params)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    def _run_transfer(target_ward_code: str, delivery_id: str) -> None:
        db = Database(app_dsn)
        db.open()
        try:
            with db.tx_for_principal(principal) as conn:
                proxy = _SyncConnProxy(conn)
                out = sync_hr_master(
                    proxy,  # type: ignore[arg-type]
                    _FakeReq(),  # type: ignore[arg-type]
                    principal,
                    records=[
                        {
                            "external_emp_no": "EMP-RACE-01",
                            "name": "调动测试护士",
                            "ward_code": target_ward_code,
                            "staff_level": "N2",
                        }
                    ],
                    delivery_id=delivery_id,
                    contract_mode="synthetic_contract",
                    dry_run=False,
                    atomic=True,
                    allow_cross_ward_transfer=True,
                )
            with lock:
                results.append(("ok", out))
        except ApiError as exc:
            with lock:
                results.append(("err", (exc.status, exc.code)))
        finally:
            db.close()

    t1 = threading.Thread(target=_run_transfer, args=("WB", "race-deliv-1"))
    t2 = threading.Thread(target=_run_transfer, args=("WC", "race-deliv-2"))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    ok_res = [r for r in results if r[0] == "ok"]
    err_res = [r for r in results if r[0] == "err"]
    assert len(ok_res) == 1, f"Expected strictly 1 winner, got {results}"
    assert len(err_res) == 1, f"Expected strictly 1 409 loser, got {results}"
    assert err_res[0][1] == (409, "HR_CONCURRENT_TRANSFER")

    active_rows = owner.execute(
        "SELECT id, ward_id FROM staff WHERE tenant_id = %s "
        "AND employee_no = 'EMP-RACE-01' AND archived_at IS NULL",
        (env["tenant"],),
    ).fetchall()
    assert len(active_rows) == 1


# ---------------------------------------------------------------------------
# 9. Legacy /swaps preserves full assignments & change_requests identity match
# ---------------------------------------------------------------------------


def test_r2a_9a_legacy_swaps_preserves_float_out_external_support_and_auth_check(
    owner: psycopg.Connection, client: Any
) -> None:
    """Legacy POST /swaps preserves unrelated float-out scopes & external support records on
    the new published roster_version and enforces support authorization checks."""
    env = _setup_org(owner, client, "r2a-legacy-swap")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for api, w in ((ha, wa), (hb, wb)):
        _add_shift(api, w, A)
        _add_shift(api, w, OFF)

    s1 = _add_staff(ha, wa, "S1", "E901", "护1")
    s2 = _add_staff(ha, wa, "S2", "E902", "护2")
    s3 = _add_staff(ha, wa, "S3", "E903", "外派护3")
    b1 = _add_staff(hb, wb, "B1", "E904", "外援B1")

    _grant_support(dh, dept, s3["id"], wa, wb)
    _grant_support(dh, dept, b1["id"], wb, wa)

    p_wa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    r_v1 = ha.post(
        f"/wards/{wa}/periods/{p_wa['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S1": ["A"] + [OFF_CODE] * 6,
                "S2": [OFF_CODE] * 7,
                "S3": ["A"] + [OFF_CODE] * 6,
            },
        },
    )
    assert r_v1.status_code == 201, r_v1.text
    wa_scope = {"level": "ward", "id": str(wa)}
    wb_scope = {"level": "ward", "id": str(wb)}
    joint_assigns: list[dict[str, Any]] = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "S1",
            "staff_id": s1["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "service_scope": wa_scope,
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "source": "joint_solve",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "S2",
            "staff_id": s2["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": OFF_CODE,
            "service_scope": wa_scope,
            "segments": [],
            "paid_minutes": 0,
            "is_night": False,
            "source": "joint_solve",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "S3",
            "staff_id": s3["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "service_scope": wb_scope,
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "source": "joint_solve",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "B1",
            "staff_id": b1["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "service_scope": wa_scope,
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "source": "joint_solve",
            "is_external_support": True,
            "home_ward_id": str(wb),
        },
    ]
    for st_code, st_obj in (("S1", s1), ("S2", s2), ("S3", s3)):
        for d in WEEK1_DATES[1:]:
            joint_assigns.append(
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": st_code,
                    "staff_id": st_obj["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": OFF_CODE,
                    "service_scope": wa_scope,
                    "segments": [],
                    "paid_minutes": 0,
                    "is_night": False,
                    "source": "joint_solve",
                }
            )
    owner.execute(
        "UPDATE roster_version SET assignments = %s WHERE period_id = %s AND version = 1",
        (Jsonb(joint_assigns), uuid.UUID(p_wa["id"])),
    )
    assert (
        ha.post(f"/wards/{wa}/periods/{p_wa['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Execute legacy /swaps between S1 and S2 on 2026-12-07
    r_swap = ha.post(
        f"/wards/{wa}/periods/{p_wa['id']}/swaps",
        {"staff_a": "S1", "staff_b": "S2", "date": "2026-12-07", "expected_version": 1},
    )
    assert r_swap.status_code == 200, r_swap.text
    v2_body = ha.get(f"/wards/{wa}/periods/{p_wa['id']}/rosters/2").json()
    assigns_v2 = v2_body["assignments"]
    assert assigns_v2 is not None
    s3_v2 = next(
        a
        for a in assigns_v2
        if a["staff"] == "S3" and a["date"] == "2026-12-07" and not a.get("is_external_support")
    )
    assert s3_v2["service_scope"] == wb_scope
    b1_v2 = next(
        (
            a
            for a in assigns_v2
            if a.get("is_external_support") and a["staff"] == "B1" and a["date"] == "2026-12-07"
        ),
        None,
    )
    assert b1_v2 is not None and b1_v2["home_ward_id"] == str(wb)

    # Revoke B1's support grant -> subsequent /swaps must return 409 SUPPORT_AUTHORIZATION_REVOKED
    grants = dh.get(f"/departments/{dept}/support-wards").json()
    b1_grant = next(g for g in grants if g["staff_id"] == b1["id"])
    assert dh.delete(f"/departments/{dept}/support-wards/{b1_grant['id']}").status_code == 200
    r_swap2 = ha.post(
        f"/wards/{wa}/periods/{p_wa['id']}/swaps",
        {"staff_a": "S1", "staff_b": "S2", "date": "2026-12-07", "expected_version": 2},
    )
    assert_problem(r_swap2, 409, "SUPPORT_AUTHORIZATION_REVOKED")


def test_r2a_9b_change_request_preserves_same_code_external_support(
    owner: psycopg.Connection, client: Any
) -> None:
    """When local staff N01 and an external supporter with the exact same code N01 both have
    primary assignments on the same date, approving local N01's change_request must NOT delete
    the external supporter's record."""
    env = _setup_org(owner, client, "r2a-same-code-cr")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for api, w in ((ha, wa), (hb, wb)):
        _add_shift(api, w, A)
        _add_shift(api, w, OFF)

    wa_n01 = _add_staff(ha, wa, "N01", "E951", "A区同码外援")
    wb_n01 = _add_staff(hb, wb, "N01", "E952", "B区本区护")
    _grant_support(dh, dept, wa_n01["id"], wa, wb)

    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")
    r_v1 = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/rosters",
        {"expected_version": 0, "cells": {"N01": ["A"] + [OFF_CODE] * 6}},
    )
    assert r_v1.status_code == 201, r_v1.text
    wb_scope = {"level": "ward", "id": str(wb)}
    mixed_assigns: list[dict[str, Any]] = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N01",
            "staff_id": wb_n01["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "service_scope": wb_scope,
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "source": "joint_solve",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N01",
            "staff_id": wa_n01["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "service_scope": wb_scope,
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "source": "joint_solve",
            "is_external_support": True,
            "home_ward_id": str(wa),
        },
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N01",
            "staff_id": wb_n01["id"],
            "date": d,
            "slot": "primary",
            "shift_code": OFF_CODE,
            "service_scope": wb_scope,
            "segments": [],
            "paid_minutes": 0,
            "is_night": False,
            "source": "joint_solve",
        }
        for d in WEEK1_DATES[1:]
    ]
    owner.execute(
        "UPDATE roster_version SET assignments = %s WHERE period_id = %s AND version = 1",
        (Jsonb(mixed_assigns), uuid.UUID(p_wb["id"])),
    )
    assert (
        hb.post(f"/wards/{wb}/periods/{p_wb['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Local N01 submits roster_change from A -> OFF on 2026-12-07
    n_uid = admin.create_user(owner, env["tenant"], "B区N01账号", "nurse", [wb])
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s", (uuid.UUID(wb_n01["id"]), n_uid)
    )
    n_api = Api(client, admin.issue_token(owner, n_uid))
    r_cr = n_api.post(
        f"/wards/{wb}/periods/{p_wb['id']}/change-requests",
        {
            "request_type": "roster_change",
            "target_date": "2026-12-07",
            "payload": {"shift_code": OFF_CODE, "slot": "primary"},
            "note": "调休",
        },
    )
    assert r_cr.status_code == 201, r_cr.text
    r_app = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/change-requests/{r_cr.json()['id']}/approve",
        {"expected_version": 1},
    )
    assert r_app.status_code == 200, r_app.text

    v2 = hb.get(f"/wards/{wb}/periods/{p_wb['id']}/rosters/2").json()
    local_n01_d0 = [
        a
        for a in v2["assignments"]
        if a["date"] == "2026-12-07" and not a.get("is_external_support")
    ]
    ext_n01_d0 = [
        a for a in v2["assignments"] if a["date"] == "2026-12-07" and a.get("is_external_support")
    ]
    assert len(local_n01_d0) == 1 and local_n01_d0[0]["shift_code"] == OFF_CODE
    assert len(ext_n01_d0) == 1 and ext_n01_d0[0]["staff_id"] == wa_n01["id"]
    assert ext_n01_d0[0]["shift_code"] == "A"

    # Regression (audit P2): change local N01 back to 'A' (same shift_code as external N01)
    # and verify _parent_index does NOT reuse external supporter's assignment_id.
    r_cr_back = n_api.post(
        f"/wards/{wb}/periods/{p_wb['id']}/change-requests",
        {
            "request_type": "roster_change",
            "target_date": "2026-12-07",
            "payload": {"shift_code": "A", "slot": "primary"},
            "note": "改回白班",
        },
    )
    assert r_cr_back.status_code == 201, r_cr_back.text
    r_app_back = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/change-requests/{r_cr_back.json()['id']}/approve",
        {"expected_version": 1},
    )
    assert r_app_back.status_code == 200, r_app_back.text
    v3 = hb.get(f"/wards/{wb}/periods/{p_wb['id']}/rosters/3").json()
    local_v3 = [
        a
        for a in v3["assignments"]
        if a["date"] == "2026-12-07" and not a.get("is_external_support")
    ]
    ext_v3 = [
        a for a in v3["assignments"] if a["date"] == "2026-12-07" and a.get("is_external_support")
    ]
    assert len(local_v3) == 1 and local_v3[0]["shift_code"] == "A"
    assert len(ext_v3) == 1 and ext_v3[0]["staff_id"] == wa_n01["id"]
    assert local_v3[0]["assignment_id"] != ext_v3[0]["assignment_id"]
