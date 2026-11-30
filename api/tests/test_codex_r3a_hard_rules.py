"""Codex Round-3A Hard Rules & Scheduling Correctness Closure Tests.

Covers all 5 API-side Round-3A defects (engine-only T02 & oncall pruning are in
engine/tests/test_codex_r2a_engine_rules.py):
2. [P0] Cross-ward pregnancy/lactation restriction dropped when home ward has NO night shifts
   (joint solve + Ward B independent revalidation/publish + Ward A float-out revalidation).
3. [P0] Frozen oncall segments bypassing same-day overlap check on revalidation & unrelated swap.
4. [P0-05] Legacy is_night=true (without 'night' tag) lost on unrelated swap after template mutated
   to day (plus forward solve_input explicit is_night preservation).
5c. [P1] Single-ward mid-week winter/summer season switch: solve vs persist segments match.
6. [P1] Manual local assignment staff_id vs staff code mismatch rejected with 422.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import psycopg
from conftest import Api, assert_problem
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.domain.joint_snapshot import build_joint_snapshot
from nsched_api.domain.rosters import _infer_frozen_is_night, cells_to_roster
from nsched_api.domain.snapshot import build as build_single_snapshot
from nsched_api.domain.workbench import validation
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
    wa = admin.create_ward(owner, t, "WA", "日间病房A", [campus], department_id=dept)
    wb = admin.create_ward(owner, t, "WB", "住院病房B", [campus], department_id=dept)

    nd_id = admin.create_user(owner, t, "护理部主任", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_id, "tenant", t, "write")
    dh_id = admin.create_user(owner, t, "科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_id, "department", dept, "write")
    ha_id = admin.create_user(owner, t, "A区护长", "head_nurse", [wa])
    hb_id = admin.create_user(owner, t, "B区护长", "head_nurse", [wb])

    return {
        "tenant": t,
        "campus": campus,
        "dept": dept,
        "wa": wa,
        "wb": wb,
        "nd_id": nd_id,
        "dh_id": dh_id,
        "ha_id": ha_id,
        "hb_id": hb_id,
        "nd": Api(client, admin.issue_token(owner, nd_id)),
        "dh": Api(client, admin.issue_token(owner, dh_id)),
        "ha": Api(client, admin.issue_token(owner, ha_id)),
        "hb": Api(client, admin.issue_token(owner, hb_id)),
    }


def _add_staff(
    api: Api,
    ward_id: uuid.UUID,
    code: str,
    emp_no: str,
    name: str,
) -> dict[str, Any]:
    r = api.post(
        f"/wards/{ward_id}/staff",
        {
            "code": code,
            "employee_no": emp_no,
            "name": name,
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _add_shift(api: Api, ward_id: uuid.UUID, shift: dict[str, Any]) -> dict[str, Any]:
    r = api.post(f"/wards/{ward_id}/shift-types", shift)
    assert r.status_code == 201, r.text
    return r.json()


def _add_period(api: Api, ward_id: uuid.UUID, start: str, end: str) -> dict[str, Any]:
    r = api.post(f"/wards/{ward_id}/periods", {"start_date": start, "end_date": end})
    assert r.status_code == 201, r.text
    return r.json()


def _set_gov(nd: Api, ward_id: uuid.UUID, expected_version: int = 0, **kwargs: Any) -> None:
    r = nd.put(
        f"/rule-governance/scopes/ward/{ward_id}",
        {"expected_version": expected_version, **kwargs},
    )
    assert r.status_code == 200, r.text


def _set_rules(api: Api, ward_id: uuid.UUID, rules: list[dict[str, Any]]) -> None:
    r = api.put(
        f"/wards/{ward_id}/rule-set",
        {
            "expected_version": 0,
            "rules": [{"rule": rule, "meta": {"reason": "R3-A测试规则"}} for rule in rules],
        },
    )
    assert r.status_code == 201, r.text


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


# ---------------------------------------------------------------------------
# Item 2 [P0]: Cross-ward pregnancy restriction when home ward has NO night shifts
# ---------------------------------------------------------------------------


def test_r3a_2_cross_ward_pregnancy_restriction_home_ward_day_only(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Ward A has ONLY day shifts (no night/high_risk/tier2), Ward B has night shift N.
    Ward A's pregnant nurse PA supporting Ward B must be blocked from Ward B's N in:
    (a) joint solve,
    (b) Ward B independent revalidation,
    (c) Ward B public publish endpoint,
    (d) Ward A float-out revalidation."""
    env = _setup_org(owner, client, "r3a-preg-dayonly")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    # Ward A: ONLY day shift A + OFF (zero night shifts!)
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, OFF)
    # Ward B: day A + night N + OFF
    _add_shift(hb, wb, A)
    _add_shift(hb, wb, N)
    _add_shift(hb, wb, OFF)

    _set_gov(nd, wa, pregnancy_prohibition_enabled=True)
    _set_gov(nd, wb, pregnancy_prohibition_enabled=True)

    pa = _add_staff(ha, wa, "PA", "E-R3A-PA", "A区孕期护士")
    b1 = _add_staff(hb, wb, "B1", "E-R3A-B1", "B区护士1")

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

    # Ward B requires 2 night shifts on 2026-12-07 -> impossible without PA taking WB's N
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

    p_wa = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")

    db = Database(app_dsn)
    db.open()
    try:
        # (a) Joint solve must be INFEASIBLE
        with db.tx_for_worker_multi(env["tenant"], (wa, wb), department_ids=(dept,)) as conn:
            jsnap = build_joint_snapshot(
                conn,
                tenant_id=env["tenant"],
                department_id=dept,
                ward_period_pairs=[(wa, uuid.UUID(p_wa["id"])), (wb, uuid.UUID(p_wb["id"]))],
                department_load_balance_enabled=False,
            )
            parsed = parse_problem(jsnap.problem)
            assert parsed.problem is not None, parsed.issues
            res = solve(parsed.problem, SolveOptions(time_limit_s=5))
            assert res.status == "infeasible", (
                f"Pregnant PA from day-only Ward A was assigned WB N! roster={res.roster}"
            )

        # (b) Ward B independent revalidation (under Ward B head nurse's read scope ONLY!)
        wb_scope = {"level": "ward", "id": str(wb)}
        wb_cells = {"B1": ["N"] + [OFF_CODE] * 6}
        wb_assignments = [
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "B1",
                "staff_id": b1["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "N",
                "service_scope": wb_scope,
                "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                "paid_minutes": 480,
                "is_night": True,
                "source": "joint_solve",
            },
            *[
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": "B1",
                    "staff_id": b1["id"],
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
            ],
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "PA",
                "staff_id": pa["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "N",
                "service_scope": wb_scope,
                "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                "paid_minutes": 480,
                "is_night": True,
                "source": "joint_solve",
                "is_external_support": True,
                "home_ward_id": str(wa),
            },
        ]
        with db.tx(
            env["tenant"],
            read_ward_ids=[wb],
            write_ward_ids=[wb],
            actor_role="head_nurse",
        ) as conn:
            p_wb_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wb["id"]),)
            ).fetchone()
            assert p_wb_row is not None
            wb_snap = build_single_snapshot(conn, wb, p_wb_row)
            wb_prob = parse_problem(wb_snap.problem).problem
            assert wb_prob is not None
            val_wb = validation(
                wb_prob,
                cells_to_roster(wb_cells, date(2026, 12, 7)),
                assignments=wb_assignments,
                ward_id=wb,
                conn=conn,
            )
            assert val_wb["hard_violations"] > 0, (
                f"Ward B revalidation failed to block external pregnant PA on N: {val_wb}"
            )

        # (d) Ward A independent revalidation when PA floats out to WB on N
        with db.tx(
            env["tenant"],
            read_ward_ids=[wa],
            write_ward_ids=[wa],
            actor_role="head_nurse",
        ) as conn:
            p_wa_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p_wa["id"]),)
            ).fetchone()
            assert p_wa_row is not None
            wa_snap = build_single_snapshot(conn, wa, p_wa_row)
            wa_prob = parse_problem(wa_snap.problem).problem
            assert wa_prob is not None
            wa_scope = {"level": "ward", "id": str(wa)}
            pa_float_assignments = [
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": "PA",
                    "staff_id": pa["id"],
                    "date": "2026-12-07",
                    "slot": "primary",
                    "shift_code": "N",
                    "service_scope": wb_scope,
                    "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                    "paid_minutes": 480,
                    "is_night": True,
                    "source": "joint_solve",
                },
                *[
                    {
                        "assignment_id": str(uuid.uuid4()),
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
                ],
            ]
            val_wa = validation(
                wa_prob,
                cells_to_roster({"PA": ["N"] + [OFF_CODE] * 6}, date(2026, 12, 7)),
                assignments=pa_float_assignments,
                ward_id=wa,
                conn=conn,
            )
            assert val_wa["hard_violations"] > 0, (
                f"Day-only Ward A failed to block pregnant PA floating out on N: {val_wa}"
            )
    finally:
        db.close()

    # (c) Ward B public publish endpoint must block publishing a draft with pregnant PA on N!
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'joint_solve', %s, %s, 1, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wb,
            uuid.UUID(p_wb["id"]),
            Jsonb(wb_cells),
            Jsonb(wb_assignments),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1 WHERE id = %s",
        (uuid.UUID(p_wb["id"]),),
    )
    r_pub = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/publish",
        {"expected_version": 1},
    )
    assert_problem(r_pub, 422, "PUBLISH_BLOCKED")


# ---------------------------------------------------------------------------
# Item 3 [P0]: Frozen oncall segments bypassing same-day overlap check
# ---------------------------------------------------------------------------


def test_r3a_3_frozen_oncall_segments_overlap_on_revalidation_and_swap(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Persisted oncall frozen at 17:00-21:00, template mutated to 19:00-23:00, primary shift
    08:00-18:00 -> revalidation AND unrelated swap MUST detect same-day overlap against frozen
    17:00-21:00 (not mutated 19:00-23:00)."""
    env = _setup_org(owner, client, "r3a-frozen-oncall")
    wa = env["wa"]
    ha, nd = env["ha"], env["nd"]

    d_long = {
        "code": "DL",
        "display_name": "长白班",
        "color": "#1677ff",
        "state": "work",
        "segments": [{"start": "08:00", "end": "18:00"}],
        "paid_minutes": 600,
        "tags": ["day"],
    }
    sb = {
        "code": "SB",
        "display_name": "备班",
        "color": "#722ed1",
        "state": "work",
        "segments": [{"start": "17:00", "end": "21:00"}],
        "paid_minutes": 0,
        "tags": ["standby"],
    }
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, d_long)
    sb_created = _add_shift(ha, wa, sb)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, daily_work_minutes_max=720)

    n1 = _add_staff(ha, wa, "N1", "E-OC-1", "护一")
    n2 = _add_staff(ha, wa, "N2", "E-OC-2", "护二")
    n3 = _add_staff(ha, wa, "N3", "E-OC-3", "护三")
    p = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    wa_scope = {"level": "ward", "id": str(wa)}
    # Published v1: seed N1 with A + frozen SB (17:00-21:00), N2 with DL (08:00-18:00), N3 with OFF.
    # We test both swap-into-overlap and pre-existing frozen overlap on an unrelated swap.
    v1_cells = {
        "N1": ["A"] + [OFF_CODE] * 6,
        "N2": ["DL"] + [OFF_CODE] * 6,
        "N3": [OFF_CODE] * 7,
    }
    v1_assignments = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "shift_version": 1,
            "service_scope": wa_scope,
            "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "source": "manual",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "date": "2026-12-07",
            "slot": "standby",
            "shift_code": "SB",
            "shift_version": 1,
            "service_scope": wa_scope,
            "segments": [{"start": "17:00", "end": "21:00", "day_offset": 0}],
            "paid_minutes": 0,
            "is_night": False,
            "source": "manual",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N2",
            "staff_id": n2["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "DL",
            "shift_version": 1,
            "service_scope": wa_scope,
            "segments": [{"start": "08:00", "end": "18:00", "day_offset": 0}],
            "paid_minutes": 600,
            "is_night": False,
            "source": "manual",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N3",
            "staff_id": n3["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": OFF_CODE,
            "shift_version": 1,
            "service_scope": wa_scope,
            "segments": [],
            "paid_minutes": 0,
            "is_night": False,
            "source": "manual",
        },
        *[
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": sc,
                "staff_id": sid,
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE,
                "shift_version": 1,
                "service_scope": wa_scope,
                "segments": [],
                "paid_minutes": 0,
                "is_night": False,
                "source": "manual",
            }
            for sc, sid in (("N1", n1["id"]), ("N2", n2["id"]), ("N3", n3["id"]))
            for d in WEEK1_DATES[1:]
        ],
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, true)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wa,
            uuid.UUID(p["id"]),
            Jsonb(v1_cells),
            Jsonb(v1_assignments),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p["id"]),),
    )

    # Mutate SB template from 17:00-21:00 to 19:00-23:00!
    r_mut = ha.patch(
        f"/wards/{wa}/shift-types/{sb_created['id']}",
        {
            "expected_version": sb_created["version"],
            "segments": [{"start": "19:00", "end": "23:00"}],
        },
    )
    assert r_mut.status_code == 200, r_mut.text

    # (a) Swap N1 (A 08:00-16:00 + frozen SB 17:00-21:00) <-> N2 (DL 08:00-18:00) on 2026-12-07:
    # N1 would get DL 08:00-18:00 + frozen SB 17:00-21:00 -> MUST REJECT with 422 SWAP_NOT_ALLOWED!
    r_swap = ha.post(
        f"/wards/{wa}/periods/{p['id']}/swaps",
        {
            "expected_version": 1,
            "date": "2026-12-07",
            "staff_a": "N1",
            "staff_b": "N2",
        },
    )
    assert_problem(r_swap, 422, "SWAP_NOT_ALLOWED")

    # (b) Direct revalidation & unrelated swap when persisted version has DL (08:00-18:00) +
    # frozen SB (17:00-21:00) and template is 19:00-23:00:
    overlap_cells = {
        "N1": ["DL"] + [OFF_CODE] * 6,
        "N2": ["A"] + [OFF_CODE] * 6,
        "N3": [OFF_CODE] * 7,
    }
    overlap_assignments = [
        (
            dict(a)
            | {
                "shift_code": "DL",
                "segments": [{"start": "08:00", "end": "18:00", "day_offset": 0}],
                "paid_minutes": 600,
            }
            if a["staff"] == "N1" and a["date"] == "2026-12-07" and a["slot"] == "primary"
            else (
                dict(a)
                | {
                    "shift_code": "A",
                    "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
                    "paid_minutes": 480,
                }
                if a["staff"] == "N2" and a["date"] == "2026-12-07" and a["slot"] == "primary"
                else dict(a)
            )
        )
        for a in v1_assignments
    ]
    owner.execute(
        "UPDATE roster_version SET cells = %s, assignments = %s "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(overlap_cells), Jsonb(overlap_assignments), uuid.UUID(p["id"])),
    )
    # Unrelated swap between N2 & N3 on 2026-12-08 MUST detect N1's frozen 17:00-21:00 overlap!
    r_unrel = ha.post(
        f"/wards/{wa}/periods/{p['id']}/swaps",
        {
            "expected_version": 1,
            "date": "2026-12-08",
            "staff_a": "N2",
            "staff_b": "N3",
        },
    )
    assert_problem(r_unrel, 422, "SWAP_NOT_ALLOWED")


# ---------------------------------------------------------------------------
# Item 4 [P0-05]: Legacy is_night=true (without 'night' tag) lost on unrelated swap
# ---------------------------------------------------------------------------


def test_r3a_4_legacy_is_night_without_night_tag_preserved_after_template_flip(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """(1) Forward solve_input projection from config.engine_shift includes explicit is_night.
    (2) Legacy version with shift X (is_night=True, NO 'night' tag, solve_input lacking is_night)
        -> template X mutated to day (is_night=False) -> unrelated swap on another nurse ->
        historical night shift is NOT downgraded to is_night=False, and monthly night cap & 48h
        interval remain protected!
    (3) Truly ambiguous legacy shift (no is_night, no night/day tag, non-overnight, no gov-night)
        returns None rather than fabricating False."""
    env = _setup_org(owner, client, "r3a-legacy-night")
    wa = env["wa"]
    ha, nd = env["ha"], env["nd"]

    # Create shift X: is_night=True, tags=[] (NO 'night' tag!)
    shift_x = {
        "code": "X",
        "display_name": "特夜班",
        "color": "#531dab",
        "state": "work",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 480,
        "tags": [],
        "is_night": True,
    }
    _add_shift(ha, wa, A)
    x_created = _add_shift(ha, wa, shift_x)
    _add_shift(ha, wa, OFF)

    _set_gov(
        nd,
        wa,
        night_interval_hours=48,
        monthly_night_max=1,
        consecutive_night_max=2,
    )

    n1 = _add_staff(ha, wa, "N1", "E-LN-1", "护甲")
    n2 = _add_staff(ha, wa, "N2", "E-LN-2", "护乙")
    n3 = _add_staff(ha, wa, "N3", "E-LN-3", "护丙")

    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")

    # (1) Verify current snapshot.build emits explicit is_night=True in solve_input shift_types!
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env["tenant"],
            read_ward_ids=[wa],
            write_ward_ids=[wa],
            actor_role="head_nurse",
        ) as conn:
            p1_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p1["id"]),)
            ).fetchone()
            assert p1_row is not None
            snap_now = build_single_snapshot(conn, wa, p1_row)
            x_es = next(s for s in snap_now.problem["shift_types"] if s["code"] == "X")
            assert x_es.get("is_night") is True, f"engine_shift must emit explicit is_night: {x_es}"
    finally:
        db.close()

    # (2) Seed legacy published v1 of p1:
    #     - solve_input has X WITHOUT 'is_night' and WITHOUT 'night' tag (legacy pre-fix format)
    #     - v1 assignments has N1 on X (2026-12-13, last day of week 1) WITHOUT 'is_night' key!
    legacy_problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-13", "timezone": "Asia/Shanghai"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
                "paid_minutes": 480,
                "tags": ["day"],
            },
            {
                "code": "X",
                "display_name": "特夜班",
                "state": "work",
                "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                "paid_minutes": 480,
                "tags": [],
            },
            {
                "code": OFF_CODE,
                "display_name": "休",
                "state": "rest",
                "paid_minutes": 0,
                "tags": [],
            },
        ],
        "staff": [{"id": "N1"}, {"id": "N2"}, {"id": "N3"}],
        "rules": [],
    }
    si_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO solve_input
            (id, tenant_id, ward_id, period_id, fingerprint, problem,
             rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, 'sha256:legacy-r3a-4', %s, 0, 1, 0)
        """,
        (si_id, env["tenant"], wa, uuid.UUID(p1["id"]), Jsonb(legacy_problem)),
    )
    wa_scope = {"level": "ward", "id": str(wa)}
    v1_cells = {
        "N1": [OFF_CODE] * 6 + ["X"],
        "N2": ["A"] + [OFF_CODE] * 6,
        "N3": [OFF_CODE] * 7,
    }
    v1_assignments = [
        *[
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": sc,
                "staff_id": sid,
                "date": d,
                "slot": "primary",
                "shift_code": code,
                "shift_version": 1,
                "service_scope": wa_scope,
                "segments": (
                    [{"start": "22:00", "end": "08:00", "day_offset": 0}]
                    if code == "X"
                    else (
                        [{"start": "08:00", "end": "16:00", "day_offset": 0}] if code == "A" else []
                    )
                ),
                "paid_minutes": 480 if code in ("X", "A") else 0,
                "source": "manual",
            }
            for sc, sid, row in (
                ("N1", n1["id"], v1_cells["N1"]),
                ("N2", n2["id"], v1_cells["N2"]),
                ("N3", n3["id"], v1_cells["N3"]),
            )
            for d, code in zip(WEEK1_DATES, row, strict=True)
        ]
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, input_id, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'manual', %s, %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wa,
            uuid.UUID(p1["id"]),
            si_id,
            Jsonb(v1_cells),
            Jsonb(v1_assignments),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p1["id"]),),
    )

    # Mutate X template to a day shift (is_night=False, 08:00-16:00, tags=["day"])
    # and add a new night shift N for week 2.
    r_flip = ha.patch(
        f"/wards/{wa}/shift-types/{x_created['id']}",
        {
            "expected_version": x_created["version"],
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert r_flip.status_code == 200, r_flip.text
    _add_shift(ha, wa, N)

    # Execute UNRELATED swap between N2 and N3 on 2026-12-07
    r_swap = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/swaps",
        {
            "expected_version": 1,
            "date": "2026-12-07",
            "staff_a": "N2",
            "staff_b": "N3",
        },
    )
    assert r_swap.status_code == 200, r_swap.text

    # Check v2 persisted assignment for N1 on 2026-12-13 X: must NOT have is_night=False!
    v2_row = owner.execute(
        "SELECT assignments FROM roster_version WHERE period_id = %s AND version = 2",
        (uuid.UUID(p1["id"]),),
    ).fetchone()
    assert v2_row is not None
    n1_x = next(
        a
        for a in v2_row[0]
        if a["staff"] == "N1" and a["date"] == "2026-12-13" and a["shift_code"] == "X"
    )
    assert n1_x.get("is_night") is True, (
        f"Legacy night shift X downgraded after unrelated swap: {n1_x}"
    )

    # Verify week 2 (2026-12-14..20) still sees N1's 2026-12-13 night shift in
    # external_published_nights and blocks N1 from N on 2026-12-14 (48h gap & monthly cap=1).
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env["tenant"],
            read_ward_ids=[wa],
            write_ward_ids=[wa],
            actor_role="head_nurse",
        ) as conn:
            p2_row = conn.execute(
                "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p2["id"]),)
            ).fetchone()
            assert p2_row is not None
            snap2 = build_single_snapshot(conn, wa, p2_row)
            ext_nights = snap2.problem.get("history", {}).get("external_published_nights", [])
            assert any(e["staff_id"] == "N1" and e["date"] == "2026-12-13" for e in ext_nights), (
                f"Historical night missing from week 2 external_published_nights: {ext_nights}"
            )
            prob2 = parse_problem(snap2.problem).problem
            assert prob2 is not None
            val2 = validation(
                prob2,
                cells_to_roster(
                    {
                        "N1": ["N"] + [OFF_CODE] * 6,
                        "N2": [OFF_CODE] * 7,
                        "N3": [OFF_CODE] * 7,
                    },
                    date(2026, 12, 14),
                ),
                ward_id=wa,
                conn=conn,
            )
            viol_ids = {v["rule_id"] for v in val2["violations"]}
            assert "gov-monthly-night-max" in viol_ids, val2
            assert "gov-night-interval" in viol_ids, val2
    finally:
        db.close()

    # (3) Unit check: truly ambiguous legacy shift without is_night, without night/day tag,
    # non-overnight segments, and no gov-night rule must NOT fabricate False.
    inferred_ambig = _infer_frozen_is_night(
        {"shift_code": "EV", "slot": "primary", "segments": [{"start": "18:00", "end": "23:00"}]},
        input_shift={
            "code": "EV",
            "state": "work",
            "segments": [{"start": "18:00", "end": "23:00"}],
            "tags": [],
        },
        current_shift={
            "code": "EV",
            "state": "work",
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert inferred_ambig is None, (
        f"Must not fabricate False on ambiguous legacy shift: {inferred_ambig}"
    )


# ---------------------------------------------------------------------------
# Item 5c [P1]: Single-ward mid-week winter/summer season switch
# ---------------------------------------------------------------------------


def test_r3a_5c_single_ward_mid_week_season_switch_solve_and_persist_match(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """Period 2026-04-27..2026-05-03 crosses summer_start_mmdd='05-01'.
    Winter D=08:00-16:00 (does NOT overlap SB 16:30-20:00);
    Summer D=10:00-18:00 (OVERLAPS SB 16:30-20:00).
    Single-ward solve + worker persist MUST respect summer overlap on May 01..03,
    persist real shift_code 'D' with day-accurate winter/summer segments, and pass revalidation."""
    env = _setup_org(owner, client, "r3a-midweek-season")
    wa = env["wa"]
    ha, nd = env["ha"], env["nd"]

    seasonal_d = {
        "code": "D",
        "display_name": "季节白班",
        "color": "#52c41a",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "summer_segments": [{"start": "10:00", "end": "18:00"}],
        "winter_summer_schedule": {
            "enabled": True,
            "summer_start_mmdd": "05-01",
            "summer_end_mmdd": "09-30",
        },
        "paid_minutes": 480,
        "tags": ["day"],
    }
    sb = {
        "code": "SB",
        "display_name": "傍晚备班",
        "color": "#722ed1",
        "state": "work",
        "segments": [{"start": "16:30", "end": "20:00"}],
        "paid_minutes": 0,
        "tags": ["standby"],
    }
    _add_shift(ha, wa, seasonal_d)
    _add_shift(ha, wa, sb)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, daily_work_minutes_max=720)

    _add_staff(ha, wa, "N1", "E-SS-1", "季护1")
    _add_staff(ha, wa, "N2", "E-SS-2", "季护2")

    # Require 1 D and 1 SB every day, and force N1 to work D on May 01..03 while only N2 can take SB
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "need-d",
                "template": "T02",
                "priority": "hard",
                "business_label": "每日白班1人",
                "params": {"shifts": {"codes": ["D"]}, "min": 1},
            },
            {
                "id": "need-sb",
                "template": "T02",
                "priority": "hard",
                "business_label": "每日备班1人",
                "params": {"shifts": {"codes": ["SB"]}, "min": 1},
            },
            # Force N2 off on May 01..03 for D (only N1 works D -> N2 must take SB!)
            {
                "id": "n2-no-d-summer",
                "template": "T03",
                "priority": "hard",
                "business_label": "N2夏令不排D",
                "params": {
                    "staff": {"ids": ["N2"]},
                    "shifts": {"codes": ["D"]},
                    "mode": "deny",
                    "ranges": [{"start": "2026-05-01", "end": "2026-05-03"}],
                },
            },
            # Also test N1+SB on May 01..03 would overlap! Add soft preference for N1 to take SB
            # so if solver wrongly used winter 08:00-16:00 on May 01..03, solver WOULD put SB on N1!
            {
                "id": "prefer-n1-sb",
                "template": "T11",
                "priority": "high",
                "business_label": "偏好N1备班",
                "params": {
                    "staff": {"ids": ["N1"]},
                    "shifts": {"codes": ["SB"]},
                    "kind": "prefer",
                },
            },
        ],
    )

    p = _add_period(ha, wa, "2026-04-27", "2026-05-03")
    r_job = ha.post(f"/wards/{wa}/periods/{p['id']}/solve-jobs", {"time_limit_s": 5})
    assert r_job.status_code == 202, r_job.text
    _run_worker_once(app_dsn)

    job_row = owner.execute(
        """
        SELECT j.status, r.roster_version, r.adopted
          FROM solve_job j
          JOIN solve_result r ON r.job_id = j.id
         WHERE j.id = %s
        """,
        (uuid.UUID(r_job.json()["id"]),),
    ).fetchone()
    assert job_row is not None
    assert job_row[0] == "succeeded", job_row
    assert job_row[1] == 1 and job_row[2] is True, (
        f"Mid-week seasonal solve was not adopted! job_row={job_row}"
    )

    rv = owner.execute(
        "SELECT cells, assignments, hard_violations FROM roster_version "
        "WHERE period_id = %s AND version = 1",
        (uuid.UUID(p["id"]),),
    ).fetchone()
    assert rv is not None
    cells, assignments, hard_viol = rv
    assert hard_viol == 0, f"Post-persist validation found hard violations: {hard_viol}"

    # Verify all persisted primary D assignments use real code 'D' and day-accurate segments!
    d_assigns = [a for a in assignments if a["slot"] == "primary" and a["shift_code"] == "D"]
    assert len(d_assigns) >= 7
    for a in d_assigns:
        if a["date"] <= "2026-04-30":
            assert a["segments"] == [{"start": "08:00", "end": "16:00", "day_offset": 0}], a
        else:
            assert a["segments"] == [{"start": "10:00", "end": "18:00", "day_offset": 0}], a

    # Verify NO seasonal alias leaked into cells or assignments!
    for row in cells.values():
        assert all(c in ("D", OFF_CODE, "") for c in row), row
    assert all(a["shift_code"] in ("D", "SB", OFF_CODE) for a in assignments), assignments

    # Verify on May 01..03, N1 holds D and N2 holds SB (never N1 holding D 10-18 + SB 16:30-20!)
    for summer_day in ("2026-05-01", "2026-05-02", "2026-05-03"):
        d_staff = {
            a["staff"] for a in assignments if a["date"] == summer_day and a["shift_code"] == "D"
        }
        sb_staff = {
            a["staff"] for a in assignments if a["date"] == summer_day and a["shift_code"] == "SB"
        }
        assert d_staff.isdisjoint(sb_staff), (
            f"Summer overlap on {summer_day}: D={d_staff}, SB={sb_staff}"
        )

    # R3-Fix 3: Mid-week season switch parity across /cell-candidates, /explain, /quality,
    # /swap-candidates, and /cover-candidates on summer dates (May 01..03).
    r_cc = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters/cell-candidates",
        {"staff": "N1", "date": "2026-05-01", "base_version": 1},
    )
    assert r_cc.status_code == 200, r_cc.text
    cc_opts = {o["shift_code"]: o for o in r_cc.json()["options"]}
    assert "D" in cc_opts, cc_opts
    assert all("." not in code for code in cc_opts), f"Synthetic alias leaked: {cc_opts}"
    assert cc_opts["D"]["compliant"] is True, cc_opts["D"]
    assert cc_opts["D"]["hard_violations"] == 0, cc_opts["D"]

    r_exp_n1 = ha.get(
        f"/wards/{wa}/periods/{p['id']}/rosters/1/explain",
        params={"staff": "N1", "date": "2026-05-01"},
    )
    assert r_exp_n1.status_code == 200, r_exp_n1.text
    exp_n1 = r_exp_n1.json()
    assert exp_n1["shift_code"] == "D", exp_n1
    assert not any(
        str(reason.get("rule_id") or "").startswith("season-") for reason in exp_n1["reasons"]
    ), exp_n1

    r_exp_n2 = ha.get(
        f"/wards/{wa}/periods/{p['id']}/rosters/1/explain",
        params={"staff": "N2", "date": "2026-05-01"},
    )
    assert r_exp_n2.status_code == 200, r_exp_n2.text
    exp_n2 = r_exp_n2.json()
    assert not any(
        str(reason.get("rule_id") or "").startswith("season-") for reason in exp_n2["reasons"]
    ), exp_n2

    r_qual = ha.get(f"/wards/{wa}/periods/{p['id']}/rosters/1/quality")
    assert r_qual.status_code == 200, r_qual.text
    qual = r_qual.json()
    season_rules = [r for r in qual["rules"] if r["rule_id"].startswith("season-")]
    assert len(season_rules) >= 2, qual["rules"]
    assert all(
        r["measure"] == 0 and r["satisfied"] is True and r["locations"] == [] for r in season_rules
    ), season_rules
    for cov_cell in qual["coverage"]["cells"]:
        assert all("." not in c for c in cov_cell["shift_codes"]), cov_cell
    for s_stat in qual["staff"].values():
        assert all("." not in c for c in s_stat["shift_counts"]), s_stat

    # Add N3 (eligible for D on summer dates) and save v2 so swap/cover candidates on 2026-05-01
    # can verify ChangeChecker allows real "D" on summer dates without bogus season-0-D rejection.
    _add_staff(ha, wa, "N3", "E-SS-3", "季护3")
    period_days = [
        "2026-04-27",
        "2026-04-28",
        "2026-04-29",
        "2026-04-30",
        "2026-05-01",
        "2026-05-02",
        "2026-05-03",
    ]
    v2_assignments = (
        [{"staff": "N1", "date": d, "slot": "primary", "shift_code": "D"} for d in period_days]
        + [
            {"staff": "N2", "date": d, "slot": "primary", "shift_code": OFF_CODE}
            for d in period_days
        ]
        + [
            {"staff": "N3", "date": d, "slot": "primary", "shift_code": OFF_CODE}
            for d in period_days
        ]
    )
    r_v2 = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters",
        {"expected_version": 1, "assignments": v2_assignments},
    )
    assert r_v2.status_code == 201, r_v2.text

    r_swap = ha.get(
        f"/wards/{wa}/periods/{p['id']}/swap-candidates",
        params={"staff": "N1", "date": "2026-05-01"},
    )
    assert r_swap.status_code == 200, r_swap.text
    swap_cands = {c["staff"]: c for c in r_swap.json()["candidates"]}
    assert "N3" in swap_cands, r_swap.json()
    assert swap_cands["N3"]["my_shift"] == "D"
    assert "N2" not in swap_cands, r_swap.json()

    r_cover = ha.get(
        f"/wards/{wa}/periods/{p['id']}/cover-candidates",
        params={"date": "2026-05-01", "shift_code": "D", "absent": "N1"},
    )
    assert r_cover.status_code == 200, r_cover.text
    cover_cands = {c["staff"] for c in r_cover.json()["candidates"]}
    assert "N3" in cover_cands, r_cover.json()
    assert "N2" not in cover_cands, r_cover.json()


# ---------------------------------------------------------------------------
# Item 6 [P1]: Manual local assignment staff_id vs staff code mismatch
# ---------------------------------------------------------------------------


def test_r3a_6_manual_local_assignment_staff_id_mismatch_rejected_422(
    owner: psycopg.Connection, client: Any
) -> None:
    """Saving local assignment with Nurse A's staff code + Nurse B's staff_id MUST return 422,
    not create a roster version, and never credit Nurse B for work hours."""
    env = _setup_org(owner, client, "r3a-staff-id-mismatch")
    wa = env["wa"]
    ha = env["ha"]

    _add_shift(ha, wa, A)
    _add_shift(ha, wa, OFF)
    n1 = _add_staff(ha, wa, "N1", "E-SM-1", "护甲")
    n2 = _add_staff(ha, wa, "N2", "E-SM-2", "护乙")
    p = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    # 1. Forged staff_id on manual save -> MUST return 422 ASSIGNMENT_INVALID
    bad_assignments = [
        {
            "staff": "N1",
            "staff_id": n2["id"],  # MISMATCH: N1's code with N2's UUID!
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
        },
        *[
            {
                "staff": "N1",
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE,
            }
            for d in WEEK1_DATES[1:]
        ],
        *[
            {
                "staff": "N2",
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE,
            }
            for d in WEEK1_DATES
        ],
    ]
    r_bad = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters",
        {"expected_version": 0, "assignments": bad_assignments},
    )
    assert_problem(r_bad, 422, "ASSIGNMENT_INVALID")
    ver_count = owner.execute(
        "SELECT count(*) FROM roster_version WHERE period_id = %s",
        (uuid.UUID(p["id"]),),
    ).fetchone()
    assert ver_count == (0,)

    # 2. Forged staff_id on /rosters/validate -> MUST also return 422 ASSIGNMENT_INVALID
    r_val_bad = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters/validate",
        {"base_version": 0, "assignments": bad_assignments},
    )
    assert_problem(r_val_bad, 422, "ASSIGNMENT_INVALID")

    # 3. Valid manual save omitting staff_id -> 201 and server resolves authoritative staff_id!
    good_assignments = [
        {
            "staff": "N1",
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
        },
        *[
            {"staff": "N1", "date": d, "slot": "primary", "shift_code": OFF_CODE}
            for d in WEEK1_DATES[1:]
        ],
        *[
            {"staff": "N2", "date": d, "slot": "primary", "shift_code": OFF_CODE}
            for d in WEEK1_DATES
        ],
    ]
    r_ok = ha.post(
        f"/wards/{wa}/periods/{p['id']}/rosters",
        {"expected_version": 0, "assignments": good_assignments},
    )
    assert r_ok.status_code == 201, r_ok.text
    saved = owner.execute(
        "SELECT assignments FROM roster_version WHERE period_id = %s AND version = 1",
        (uuid.UUID(p["id"]),),
    ).fetchone()
    assert saved is not None
    n1_day0 = next(a for a in saved[0] if a["staff"] == "N1" and a["date"] == "2026-12-07")
    n2_day0 = next(a for a in saved[0] if a["staff"] == "N2" and a["date"] == "2026-12-07")
    assert n1_day0.get("staff_id") == n1["id"]
    assert n2_day0.get("staff_id") == n2["id"]
