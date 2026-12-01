"""Codex Independent Audit Remediation — Batch 1A (Hard Rules & Roster Integrity).

Covers all 9 audit defects (P0-01..P0-06, P1-07..P1-09) plus the Codex golden end-to-end
journey (pregnant nurse HR transfer -> 14-day fortnight joint solve with mandatory tier-2
on-call -> split weekly readback / lock-and-resolve -> approval & publish).
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import psycopg
import pytest
from conftest import Api, assert_problem
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.worker import Worker

OFF_CODE = OFF["code"]


def _run_worker_once(app_dsn: str) -> None:
    db = Database(app_dsn)
    db.open()
    try:
        assert Worker(db).run_once() is not None
    finally:
        db.close()


OC2_SHIFT = {
    "code": "OC2",
    "display_name": "大科二值",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "22:00", "end": "08:00"}],
    "paid_minutes": 0,
    "tags": ["oncall_tier2"],
    "perf_eligible": False,
}

SB_SHIFT = {
    "code": "SB",
    "display_name": "病区备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "18:00", "end": "08:00"}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "perf_eligible": False,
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
) -> dict:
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


def _setup_org(owner: psycopg.Connection, client, name: str) -> dict:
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
        "tenant_id": t,
        "campus_id": campus,
        "dept_id": dept,
        "wa": wa,
        "wb": wb,
        "wc": wc,
        "nd_id": nd_id,
        "dh_id": dh_id,
        "ha_id": ha_id,
        "hb_id": hb_id,
        "hc_id": hc_id,
        "nd": Api(client, admin.issue_token(owner, nd_id)),
        "dh": Api(client, admin.issue_token(owner, dh_id)),
        "ha": Api(client, admin.issue_token(owner, ha_id)),
        "hb": Api(client, admin.issue_token(owner, hb_id)),
        "hc": Api(client, admin.issue_token(owner, hc_id)),
    }


def _approve_and_publish(
    head_api: Api,
    approver_api: Api,
    ward_id: uuid.UUID,
    period_id: str,
    version: int,
) -> dict:
    sub = head_api.post(
        f"/wards/{ward_id}/periods/{period_id}/approvals/submit",
        {"expected_version": version, "note": "送审"},
    )
    assert sub.status_code == 201, sub.text
    appr_id = sub.json()["id"]
    dec = approver_api.post(
        f"/wards/{ward_id}/periods/{period_id}/approvals/{appr_id}/approve",
        {"expected_version": version, "note": "同意"},
    )
    assert dec.status_code == 200, dec.text
    pub = head_api.post(
        f"/wards/{ward_id}/periods/{period_id}/publish",
        {"version": version, "expected_version": version},
    )
    assert pub.status_code == 200, pub.text
    return pub.json()


def test_p0_01_hr_transfer_carries_pregnancy_mentor_and_nurse_binding(
    owner: psycopg.Connection, client
) -> None:
    """P0-01: HR cross-ward transfer carries active pregnancy restrictions, mentor_qualified,
    and updates bound nurse account (app_user.staff_id & user_ward) in one transaction."""
    env = _setup_org(owner, client, "P0-01调动医院")
    wa, wb = env["wa"], env["wb"]
    ha, hb, nd = env["ha"], env["hb"], env["nd"]

    for wid, api in ((wa, ha), (wb, hb)):
        for sh in (A, N, OFF):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    st_a = _add_staff(ha, wa, "SA01", "EMP-P001", "林护", labels=["N3"], mentor_qualified=True)
    old_staff_id = uuid.UUID(st_a["id"])

    # Bind nurse account to Ward A + old_staff_id
    nurse_user_id = admin.create_user(
        owner, env["tenant_id"], "林护", "nurse", [wa], staff_id=old_staff_id
    )
    nurse_api = Api(client, admin.issue_token(owner, nurse_user_id))

    # Record 1 active pregnancy restriction + 1 expired + 1 terminated on Ward A
    r_act = ha.post(
        f"/wards/{wa}/staff/{old_staff_id}/pregnancy-lactation",
        {"status_type": "pregnancy", "start_date": "2026-12-01", "end_date": "2027-03-31"},
    )
    assert r_act.status_code == 201, r_act.text
    r_exp = ha.post(
        f"/wards/{wa}/staff/{old_staff_id}/pregnancy-lactation",
        {"status_type": "pregnancy", "start_date": "2025-01-01", "end_date": "2025-06-30"},
    )
    assert r_exp.status_code == 201, r_exp.text
    r_term = ha.post(
        f"/wards/{wa}/staff/{old_staff_id}/pregnancy-lactation",
        {"status_type": "lactation", "start_date": "2027-04-01", "end_date": "2027-06-30"},
    )
    assert r_term.status_code == 201, r_term.text
    term_id = r_term.json()["id"]
    assert (
        ha.post(
            f"/wards/{wa}/staff/{old_staff_id}/pregnancy-lactation/{term_id}/terminate",
            {"expected_version": 1, "note": "提前结束"},
        ).status_code
        == 200
    )

    # Transfer EMP-P001 from WA -> WB via HR master sync
    sync_r = nd.post(
        "/integrations/hr/sync",
        {
            "delivery_id": "hr-p001-transfer-1",
            "allow_cross_ward_transfer": True,
            "records": [
                {
                    "external_emp_no": "EMP-P001",
                    "name": "林护",
                    "ward_code": "WB",
                    "staff_code": "SB99",
                    "staff_level": "N3",
                }
            ],
        },
    )
    assert sync_r.status_code == 200, sync_r.text
    body = sync_r.json()
    assert body["accepted_records"] == 1
    assert body["records"][0]["action"] == "transfer"
    new_staff_id = body["records"][0]["staff_id"]
    assert new_staff_id != str(old_staff_id)

    # 1. Verify old archived staff kept its 3 historical rows untouched, and new staff has
    #    exactly 1 active carried-over pregnancy row + mentor_qualified=True
    old_cnt = owner.execute(
        "SELECT count(*) FROM staff_pregnancy_lactation WHERE staff_id = %s", (old_staff_id,)
    ).fetchone()
    assert old_cnt == (3,)
    new_rows = owner.execute(
        "SELECT status_type, start_date, end_date, terminated_at "
        "FROM staff_pregnancy_lactation WHERE staff_id = %s",
        (uuid.UUID(new_staff_id),),
    ).fetchall()
    assert new_rows == [("pregnancy", date(2026, 12, 1), date(2027, 3, 31), None)]
    mentor_row = owner.execute(
        "SELECT mentor_qualified FROM staff WHERE id = %s", (uuid.UUID(new_staff_id),)
    ).fetchone()
    assert mentor_row == (True,)

    # 2. Target ward WB: manual night shift for SB99 must fail validation & publish!
    p_wb = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    val_bad = hb.post(
        f"/wards/{wb}/periods/{p_wb}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"SB99": ["N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]},
        },
    )
    assert val_bad.status_code == 200, val_bad.text
    assert val_bad.json()["hard_violations"] >= 1

    saved_bad = hb.post(
        f"/wards/{wb}/periods/{p_wb}/rosters",
        {
            "expected_version": 0,
            "cells": {"SB99": ["N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]},
        },
    )
    assert saved_bad.status_code == 201, saved_bad.text
    assert_problem(
        hb.post(
            f"/wards/{wb}/periods/{p_wb}/publish",
            {"version": 1, "expected_version": 1},
        ),
        422,
        "PUBLISH_BLOCKED",
    )

    # 3. Publish a compliant day-shift roster in WB -> nurse sees new ward, roster & restriction
    saved_ok = hb.post(
        f"/wards/{wb}/periods/{p_wb}/rosters",
        {
            "expected_version": 1,
            "cells": {"SB99": ["A", "A", OFF_CODE, "A", "A", OFF_CODE, OFF_CODE]},
        },
    )
    assert saved_ok.status_code == 201, saved_ok.text
    assert (
        hb.post(
            f"/wards/{wb}/periods/{p_wb}/publish",
            {"version": 2, "expected_version": 2},
        ).status_code
        == 200
    )

    me_r = nurse_api.get("/me")
    assert me_r.status_code == 200, me_r.text
    assert me_r.json()["staff_id"] == new_staff_id
    assert [w["id"] for w in me_r.json()["wards"]] == [str(wb)]

    restr_r = nurse_api.get("/me/restrictions")
    assert restr_r.status_code == 200, restr_r.text
    assert restr_r.json()["staff_id"] == new_staff_id
    assert len(restr_r.json()["pregnancy_lactation"]) == 1
    assert restr_r.json()["pregnancy_lactation"][0]["start_date"] == "2026-12-01"

    roster_r = nurse_api.get(f"/wards/{wb}/periods/{p_wb}/rosters/2")
    assert roster_r.status_code == 200, roster_r.text
    assert roster_r.json()["cells"]["SB99"][0] == "A"


def test_p0_02_single_and_joint_solve_preserve_oncall_and_locks(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """P0-02: Both single-ward and joint solves persist all oncall_assignments with real slot,
    service_scope, segments, has_multi_assignments=True, independent hard_violations, and locks."""
    env = _setup_org(owner, client, "P0-02听班落库医院")
    wa, wb = env["wa"], env["wb"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for wid, api in ((wa, ha), (wb, hb)):
        for sh in (A, OFF, SB_SHIFT, OC2_SHIFT):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    _add_staff(ha, wa, "SA01", "E-02-A1", "甲一")
    _add_staff(ha, wa, "SA02", "E-02-A2", "甲二")
    _add_staff(hb, wb, "SB01", "E-02-B1", "乙一")
    _add_staff(hb, wb, "SB02", "E-02-B2", "乙二")

    # Mandatory daily day shift + mandatory daily OC2 on WA and SB on WB
    assert (
        ha.put(
            f"/wards/{wa}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "cov-a",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "白班覆盖",
                            "params": {"shifts": {"codes": ["A"]}, "min": 1},
                        }
                    },
                    {
                        "rule": {
                            "id": "cov-oc2",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "必排二值",
                            "params": {"shifts": {"codes": ["OC2"]}, "min": 1, "max": 1},
                        }
                    },
                ],
            },
        ).status_code
        == 201
    )
    assert (
        hb.put(
            f"/wards/{wb}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "cov-b",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "白班覆盖",
                            "params": {"shifts": {"codes": ["A"]}, "min": 1},
                        }
                    },
                    {
                        "rule": {
                            "id": "cov-sb",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "必配备班",
                            "params": {"shifts": {"codes": ["SB"]}, "min": 1, "max": 1},
                        }
                    },
                ],
            },
        ).status_code
        == 201
    )

    # 1. Single-ward solve on WA with mandatory OC2
    p_single = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    j_single = ha.post(f"/wards/{wa}/periods/{p_single}/solve-jobs", {"time_limit_s": 15})
    assert j_single.status_code == 202, j_single.text
    _run_worker_once(app_dsn)

    rv1 = ha.get(f"/wards/{wa}/periods/{p_single}/rosters/1").json()
    assert rv1["hard_violations"] == 0
    assert rv1["has_multi_assignments"] is True
    oc2_items = [a for a in rv1["assignments"] if a["slot"] == "oncall_tier2"]
    assert len(oc2_items) == 7, oc2_items
    assert all(a["shift_code"] == "OC2" and a["segments"] for a in oc2_items)

    # Lock day 1's OC2 assignment via manual save, then re-solve and verify lock survived!
    locked_oc = next(a for a in oc2_items if a["date"] == "2026-12-07")
    m_lock = ha.post(
        f"/wards/{wa}/periods/{p_single}/rosters",
        {
            "expected_version": 1,
            "assignments": rv1["assignments"],
            "locks": [
                {
                    "staff": locked_oc["staff"],
                    "date": locked_oc["date"],
                    "slot": "oncall_tier2",
                    "assignment_id": locked_oc["assignment_id"],
                }
            ],
        },
    )
    assert m_lock.status_code == 201, m_lock.text
    j_single2 = ha.post(f"/wards/{wa}/periods/{p_single}/solve-jobs", {"time_limit_s": 15})
    assert j_single2.status_code == 202, j_single2.text
    _run_worker_once(app_dsn)
    rv3 = ha.get(f"/wards/{wa}/periods/{p_single}/rosters/3").json()
    assert rv3["hard_violations"] == 0
    assert any(
        a["slot"] == "oncall_tier2"
        and a["date"] == "2026-12-07"
        and a["staff"] == locked_oc["staff"]
        and a["shift_code"] == "OC2"
        for a in rv3["assignments"]
    )

    # 2. Joint solve across WA (OC2) and WB (SB) -> both wards keep all oncall_assignments
    pa_j = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()["id"]
    pb_j = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()["id"]
    jj = dh.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(wa), "period_id": pa_j},
                {"ward_id": str(wb), "period_id": pb_j},
            ],
            "time_limit_s": 15,
        },
    )
    assert jj.status_code == 202, jj.text
    _run_worker_once(app_dsn)

    rva = ha.get(f"/wards/{wa}/periods/{pa_j}/rosters/1").json()
    rvb = hb.get(f"/wards/{wb}/periods/{pb_j}/rosters/1").json()
    assert rva["hard_violations"] == 0 and rva["has_multi_assignments"] is True
    assert rvb["hard_violations"] == 0 and rvb["has_multi_assignments"] is True
    assert len([a for a in rva["assignments"] if a["slot"] == "oncall_tier2"]) == 7
    assert len([a for a in rvb["assignments"] if a["slot"] == "standby"]) == 7


def test_p0_03_oncall_manual_and_publish_enforce_eligibility_and_pregnancy_desensitized(
    owner: psycopg.Connection, client
) -> None:
    """P0-03: Tiered on-call manual add & publish validate archive, scope, qualification,
    rotation active status, and pregnancy restriction (with desensitized error message)."""
    env = _setup_org(owner, client, "P0-03听班拦截医院")
    wa, dept_id = env["wa"], env["dept_id"]
    ha, dh = env["ha"], env["dh"]

    s1 = _add_staff(ha, wa, "S01", "E-03-1", "合资格甲", labels=["N3"])
    s2 = _add_staff(ha, wa, "S02", "E-03-2", "合资格乙", labels=["N2"])
    s_intern = _add_staff(ha, wa, "S03", "E-03-3", "实习生丙", labels=["intern"])

    defn = dh.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_id),
            "name": "内科二值",
            "shift_code": "OC2",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()

    # Configure rotation with s1 (qualified+active) and s2 (qualified=False)
    assert (
        dh.put(
            f"/oncall/definitions/{defn['id']}/rotation",
            {
                "expected_version": 1,
                "members": [
                    {"staff_id": s1["id"], "sort_order": 0, "qualified": True, "active": True},
                    {"staff_id": s2["id"], "sort_order": 1, "qualified": False, "active": True},
                ],
            },
        ).status_code
        == 200
    )

    # Manual add: intern rejected (422), unqualified rotation member rejected (422)
    assert_problem(
        dh.post(
            "/oncall/schedules",
            {"definition_id": defn["id"], "duty_date": "2026-12-14", "staff_id": s_intern["id"]},
        ),
        422,
        "ONCALL_STAFF_NOT_QUALIFIED",
    )
    assert_problem(
        dh.post(
            "/oncall/schedules",
            {"definition_id": defn["id"], "duty_date": "2026-12-14", "staff_id": s2["id"]},
        ),
        422,
        "ONCALL_STAFF_NOT_QUALIFIED",
    )

    # Create draft for s1 while eligible -> 201
    draft_r = dh.post(
        "/oncall/schedules",
        {"definition_id": defn["id"], "duty_date": "2026-12-14", "staff_id": s1["id"]},
    )
    assert draft_r.status_code == 201, draft_r.text

    # NOW register active pregnancy restriction for s1 covering 2026-12-14
    assert (
        ha.post(
            f"/wards/{wa}/staff/{s1['id']}/pregnancy-lactation",
            {"status_type": "pregnancy", "start_date": "2026-12-01", "end_date": "2027-02-28"},
        ).status_code
        == 201
    )

    # Publishing draft MUST be blocked (409 ONCALL_STAFF_RESTRICTED) with desensitized reason
    pub_r = dh.post(
        "/oncall/schedules/publish",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_id),
            "date_from": "2026-12-14",
            "date_to": "2026-12-14",
        },
    )
    assert_problem(pub_r, 409, "ONCALL_STAFF_RESTRICTED")
    err_text = pub_r.text.lower()
    for sensitive in ("孕", "哺", "妊娠", "pregnancy", "lactation"):
        assert sensitive not in err_text

    # Draft must remain unpublished
    still_draft = owner.execute(
        "SELECT status FROM oncall_schedule_entry WHERE id = %s",
        (uuid.UUID(draft_r.json()["id"]),),
    ).fetchone()
    assert still_draft == ("draft",)

    # Manual add on restricted date is also rejected with desensitized message
    add_restricted = dh.post(
        "/oncall/schedules",
        {"definition_id": defn["id"], "duty_date": "2026-12-15", "staff_id": s1["id"]},
    )
    assert_problem(add_restricted, 422, "ONCALL_STAFF_RESTRICTED")
    for sensitive in ("孕", "哺", "pregnancy", "lactation"):
        assert sensitive not in add_restricted.text.lower()


def test_p0_04_api_leave_forbids_oncall_and_cross_week_oncall_tail_overlap(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """P0-04: Across validate, publish, and solve: (a) leave forbids oncall; (b) week-1
    cross-midnight oncall flows into history.oncall_tail and blocks overlapping week-2 shift."""
    env = _setup_org(owner, client, "P0-04跨周听班医院")
    wa = env["wa"]
    ha, dh = env["ha"], env["dh"]

    d_early = {
        "code": "DE",
        "display_name": "早白班",
        "color": "#52c41a",
        "state": "work",
        "segments": [{"start": "07:30", "end": "15:30"}],
        "paid_minutes": 480,
        "tags": ["day"],
    }
    d_late = {
        "code": "DL",
        "display_name": "正白班",
        "color": "#1677ff",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "paid_minutes": 480,
        "tags": ["day"],
    }
    for sh in (d_early, d_late, OFF, OC2_SHIFT):
        assert ha.post(f"/wards/{wa}/shift-types", sh).status_code == 201

    s1 = _add_staff(ha, wa, "S01", "E-04-1", "周一")
    _add_staff(ha, wa, "S02", "E-04-2", "周二")

    # Week 1 (2026-12-07..2026-12-13): publish S01 on OC2 (22:00-08:00) on Sunday 2026-12-13
    p1 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    w1_assigns = []
    for i in range(7):
        d_iso = (date(2026, 12, 7) + timedelta(days=i)).isoformat()
        if i < 6:
            w1_assigns.append(
                {"staff": "S01", "date": d_iso, "slot": "primary", "shift_code": OFF_CODE}
            )
        w1_assigns.append(
            {"staff": "S02", "date": d_iso, "slot": "primary", "shift_code": OFF_CODE}
        )
    w1_assigns.append(
        {
            "staff": "S01",
            "date": "2026-12-13",
            "slot": "oncall_tier2",
            "shift_code": "OC2",
            "service_scope": {"level": "ward", "id": str(wa)},
        }
    )
    m1 = ha.post(
        f"/wards/{wa}/periods/{p1}/rosters",
        {"expected_version": 0, "assignments": w1_assigns},
    )
    assert m1.status_code == 201, m1.text
    _approve_and_publish(ha, dh, wa, p1, 1)

    # Week 2 (2026-12-14..2026-12-20): add leave for S01 on 2026-12-15
    p2 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()["id"]
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p2}/requests",
            {
                "staff_id": s1["id"],
                "kind": "leave",
                "start_date": "2026-12-15",
                "end_date": "2026-12-15",
            },
        ).status_code
        == 201
    )

    # 1. Validate & publish reject S01 DE (07:30-15:30) on Mon 2026-12-14 (overlaps Sun OC2!)
    bad_overlap = [
        {"staff": "S01", "date": "2026-12-14", "slot": "primary", "shift_code": "DE"},
        *[
            {
                "staff": "S01",
                "date": (date(2026, 12, 15) + timedelta(days=i)).isoformat(),
                "slot": "primary",
                "shift_code": OFF_CODE,
            }
            for i in range(6)
        ],
        *[
            {
                "staff": "S02",
                "date": (date(2026, 12, 14) + timedelta(days=i)).isoformat(),
                "slot": "primary",
                "shift_code": OFF_CODE,
            }
            for i in range(7)
        ],
    ]
    v_ov = ha.post(
        f"/wards/{wa}/periods/{p2}/rosters/validate",
        {"base_version": 0, "assignments": bad_overlap},
    ).json()
    assert any(v["rule_id"] == "route_a.overlap" for v in v_ov["violations"]), v_ov

    m_ov = ha.post(
        f"/wards/{wa}/periods/{p2}/rosters",
        {"expected_version": 0, "assignments": bad_overlap},
    )
    assert m_ov.status_code == 201
    assert_problem(
        ha.post(f"/wards/{wa}/periods/{p2}/publish", {"version": 1, "expected_version": 1}),
        422,
        "PUBLISH_BLOCKED",
    )

    # 2. Validate rejects S01 OC2 on leave day 2026-12-15
    bad_leave_oc = [
        {"staff": "S01", "date": "2026-12-14", "slot": "primary", "shift_code": "DL"},
        {
            "staff": "S01",
            "date": "2026-12-15",
            "slot": "oncall_tier2",
            "shift_code": "OC2",
            "service_scope": {"level": "ward", "id": str(wa)},
        },
        *[
            {
                "staff": "S01",
                "date": (date(2026, 12, 16) + timedelta(days=i)).isoformat(),
                "slot": "primary",
                "shift_code": OFF_CODE,
            }
            for i in range(5)
        ],
        *[
            {
                "staff": "S02",
                "date": (date(2026, 12, 14) + timedelta(days=i)).isoformat(),
                "slot": "primary",
                "shift_code": OFF_CODE,
            }
            for i in range(7)
        ],
    ]
    v_lv = ha.post(
        f"/wards/{wa}/periods/{p2}/rosters/validate",
        {"base_version": 1, "assignments": bad_leave_oc},
    ).json()
    assert v_lv["hard_violations"] >= 1
    assert any("请假" in v["label"] for v in v_lv["violations"]), v_lv

    # 3. Solver with mandatory DE on Mon & mandatory OC2 on Tue avoids both violations
    assert (
        ha.put(
            f"/wards/{wa}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "mon-de",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "周一早班",
                            "params": {
                                "shifts": {"codes": ["DE"]},
                                "dates": {"dates": ["2026-12-14"]},
                                "min": 1,
                            },
                        }
                    },
                    {
                        "rule": {
                            "id": "tue-oc2",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "周二二值",
                            "params": {
                                "shifts": {"codes": ["OC2"]},
                                "dates": {"dates": ["2026-12-15"]},
                                "min": 1,
                            },
                        }
                    },
                ],
            },
        ).status_code
        == 201
    )
    j2 = ha.post(f"/wards/{wa}/periods/{p2}/solve-jobs", {"time_limit_s": 15})
    assert j2.status_code == 202, j2.text
    _run_worker_once(app_dsn)
    rv2 = ha.get(f"/wards/{wa}/periods/{p2}/rosters/2").json()
    assert rv2["hard_violations"] == 0
    assert rv2["cells"]["S01"][0] != "DE"
    assert rv2["cells"]["S02"][0] == "DE"
    assert not any(
        a["staff"] == "S01" and a["date"] == "2026-12-15" and a["slot"] == "oncall_tier2"
        for a in rv2["assignments"]
    )
    assert any(
        a["staff"] == "S02" and a["date"] == "2026-12-15" and a["slot"] == "oncall_tier2"
        for a in rv2["assignments"]
    )


def test_p0_05_published_night_frozen_after_same_code_mutated_to_day(
    owner: psycopg.Connection, client
) -> None:
    """P0-05: Mutating a shift code from night to day after publishing must NOT erase historical
    published night counts (monthly max) or 48h interval earliest next-night start."""
    env = _setup_org(owner, client, "P0-05夜班冻结医院")
    wa = env["wa"]
    ha, nd = env["ha"], env["nd"]

    # Configure governance: monthly_night_max=1, night_interval_hours=48
    gov_r = nd.put(
        f"/rule-governance/scopes/ward/{wa}",
        {
            "expected_version": 0,
            "monthly_night_max": 1,
            "night_interval_hours": 48,
        },
    )
    assert gov_r.status_code == 200, gov_r.text

    n_shift = ha.post(f"/wards/{wa}/shift-types", N).json()
    n2_shift = {
        **N,
        "code": "N2",
        "display_name": "夜班二",
    }
    assert ha.post(f"/wards/{wa}/shift-types", n2_shift).status_code == 201
    assert ha.post(f"/wards/{wa}/shift-types", A).status_code == 201
    assert ha.post(f"/wards/{wa}/shift-types", OFF).status_code == 201

    _add_staff(ha, wa, "S01", "E-05-1", "夜班甲")

    # Week 1 (2026-12-01..2026-12-07): publish S01 on N (22:00-08:00) on 2026-12-06
    p1 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-01", "end_date": "2026-12-07"}
    ).json()["id"]
    m1 = ha.post(
        f"/wards/{wa}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "cells": {"S01": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N", OFF_CODE]},
        },
    )
    assert m1.status_code == 201, m1.text
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p1}/publish", {"version": 1, "expected_version": 1}
        ).status_code
        == 200
    )

    # NOW mutate shift code 'N' from night (22:00-08:00) to day (08:00-16:00, is_night=False)!
    upd = ha.patch(
        f"/wards/{wa}/shift-types/{n_shift['id']}",
        {
            "expected_version": n_shift["version"],
            "display_name": "改白班",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "is_night": False,
            "tags": ["day"],
        },
    )
    assert upd.status_code == 200, upd.text

    # Week 2 (2026-12-08..2026-12-14): scheduling S01 on N2 on 2026-12-08 MUST trigger BOTH
    # gov-monthly-night-max (1 already in Dec) AND gov-night-interval (<48h from 12-06 night)!
    p2 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-08", "end_date": "2026-12-14"}
    ).json()["id"]
    val = ha.post(
        f"/wards/{wa}/periods/{p2}/rosters/validate",
        {
            "base_version": 0,
            "cells": {"S01": ["N2", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]},
        },
    ).json()
    hit_rules = {v["rule_id"] for v in val["violations"]}
    assert "gov-monthly-night-max" in hit_rules, val
    assert "gov-night-interval" in hit_rules, val


def test_p0_06_external_intern_mentor_and_same_code_supporters(
    owner: psycopg.Connection, client
) -> None:
    """P0-06: Workbench/publish revalidation reads real DB attributes of external supporters:
    (a) external intern does NOT count for coverage;
    (b) external qualified mentor CAN mentor local intern;
    (c) two same-code external nurses from different wards are counted separately (not merged)."""
    env = _setup_org(owner, client, "P0-06外援属性医院")
    wa, wb, wc = env["wa"], env["wb"], env["wc"]
    ha, hb, hc, dh = env["ha"], env["hb"], env["hc"], env["dh"]

    for wid, api in ((wa, ha), (wb, hb), (wc, hc)):
        for sh in (A, OFF):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    a_intern = _add_staff(ha, wa, "S01", "E-06-AI", "A实习", labels=["intern"])
    a_mentor = _add_staff(ha, wa, "M01", "E-06-AM", "A带教", labels=["N3"], mentor_qualified=True)
    a_dup = _add_staff(ha, wa, "DUP", "E-06-AD", "A同码", labels=["N2"])
    c_dup = _add_staff(hc, wc, "DUP", "E-06-CD", "C同码", labels=["N2"])
    _add_staff(hb, wb, "B_INT", "E-06-BI", "B实习", labels=["intern"])
    _add_staff(hb, wb, "B01", "E-06-B1", "B正式", labels=["N2"])

    for st_obj, home_w in ((a_intern, wa), (a_mentor, wa), (a_dup, wa), (c_dup, wc)):
        assert (
            dh.post(
                f"/departments/{env['dept_id']}/support-wards",
                {
                    "staff_id": st_obj["id"],
                    "home_ward_id": str(home_w),
                    "support_ward_id": str(wb),
                },
            ).status_code
            == 201
        )

    assert (
        hb.put(
            f"/wards/{wb}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "need-2-a",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "每日至少2名正式白班",
                            "params": {
                                "shifts": {"codes": ["A"]},
                                "dates": {"dates": ["2026-12-07"]},
                                "min": 2,
                            },
                        }
                    }
                ],
            },
        ).status_code
        == 201
    )

    p_wb = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]

    # Seed a trusted parent joint_solve version on WB directly with the 3 scenarios to validate
    # via the public workbench validation endpoint (under head_nurse B's strict RLS scope).
    def _run_val(cells: dict[str, list[str]], assignments: list[dict]) -> dict:
        rv_id = uuid.uuid4()
        si_id = uuid.uuid4()
        ver_row = owner.execute(
            "SELECT coalesce(max(version), 0) + 1 FROM roster_version WHERE period_id = %s",
            (uuid.UUID(p_wb),),
        ).fetchone()
        assert ver_row is not None
        next_v = int(ver_row[0])
        owner.execute(
            "INSERT INTO solve_input (id, tenant_id, ward_id, period_id, fingerprint, problem, "
            "rule_set_version, config_version, requests_version) "
            "VALUES (%s, %s, %s, %s, 'fp', '{}'::jsonb, 1, 1, 0)",
            (si_id, env["tenant_id"], wb, uuid.UUID(p_wb)),
        )
        owner.execute(
            "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
            "cells, input_id, rule_set_version, config_version, requests_version, "
            "hard_violations, publishable, assignments, has_multi_assignments) "
            "VALUES (%s, %s, %s, %s, %s, 'joint_solve', %s::jsonb, %s, 1, 1, 0, 0, true, "
            "%s::jsonb, false)",
            (
                rv_id,
                env["tenant_id"],
                wb,
                uuid.UUID(p_wb),
                next_v,
                Jsonb(cells),
                si_id,
                Jsonb(assignments),
            ),
        )
        owner.execute(
            "UPDATE schedule_period SET roster_version = %s WHERE id = %s",
            (next_v, uuid.UUID(p_wb)),
        )
        r = hb.post(
            f"/wards/{wb}/periods/{p_wb}/rosters/validate",
            {"base_version": next_v, "assignments": assignments},
        )
        assert r.status_code == 200, r.text
        return r.json()

    # Case 6a: 1 local formal (B01) + 1 external intern (WA:S01) -> MUST fail T02 min=2!
    rest_days = [(date(2026, 12, 8) + timedelta(days=i)).isoformat() for i in range(6)]
    base_rest = [
        {"staff": st, "date": d, "slot": "primary", "shift_code": OFF_CODE, "is_night": False}
        for st in ("B_INT", "B01")
        for d in rest_days
    ]
    v_intern = _run_val(
        {"B_INT": [OFF_CODE] * 7, "B01": ["A"] + [OFF_CODE] * 6},
        [
            {
                "staff": "B_INT",
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": OFF_CODE,
                "is_night": False,
            },
            {
                "staff": "B01",
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "is_night": False,
            },
            *base_rest,
            {
                "staff": "S01",
                "staff_id": a_intern["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "is_night": False,
                "source": "joint_solve",
                "is_external_support": True,
                "home_ward_id": str(wa),
                "service_scope": {"level": "ward", "id": str(wb)},
            },
        ],
    )
    assert any(v["rule_id"] == "need-2-a" for v in v_intern["violations"]), v_intern

    # Case 6b: Local intern (B_INT) + formal (B01) + external mentor (WA:M01) -> 0 violations!
    v_mentor = _run_val(
        {"B_INT": ["A"] + [OFF_CODE] * 6, "B01": ["A"] + [OFF_CODE] * 6},
        [
            {
                "staff": "B_INT",
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "is_night": False,
            },
            {
                "staff": "B01",
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "is_night": False,
            },
            *base_rest,
            {
                "staff": "M01",
                "staff_id": a_mentor["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "is_night": False,
                "source": "joint_solve",
                "is_external_support": True,
                "home_ward_id": str(wa),
                "service_scope": {"level": "ward", "id": str(wb)},
            },
        ],
    )
    assert v_mentor["hard_violations"] == 0, v_mentor

    # Case 6c: Two external formal nurses with SAME code 'DUP' from WA & WC -> counted as 2!
    v_dup = _run_val(
        {"B_INT": [OFF_CODE] * 7, "B01": [OFF_CODE] * 7},
        [
            {
                "staff": "B_INT",
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": OFF_CODE,
                "is_night": False,
            },
            {
                "staff": "B01",
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": OFF_CODE,
                "is_night": False,
            },
            *base_rest,
            {
                "staff": "DUP",
                "staff_id": a_dup["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "is_night": False,
                "source": "joint_solve",
                "is_external_support": True,
                "home_ward_id": str(wa),
                "service_scope": {"level": "ward", "id": str(wb)},
            },
            {
                "staff": "DUP",
                "staff_id": c_dup["id"],
                "date": "2026-12-07",
                "slot": "primary",
                "shift_code": "A",
                "is_night": False,
                "source": "joint_solve",
                "is_external_support": True,
                "home_ward_id": str(wc),
                "service_scope": {"level": "ward", "id": str(wb)},
            },
        ],
    )
    assert v_dup["hard_violations"] == 0, v_dup


def test_p1_07_joint_same_code_diff_segments_private_shift_and_season_switch(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """P1-07: Fortnight joint solve preserves per-ward same-code shift definitions, ward-private
    shifts without 0-minute loss, and winter/summer seasonal transition across week 1 -> week 2."""
    env = _setup_org(owner, client, "P1-07换季同码医院")
    wa, wb = env["wa"], env["wb"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    # WA: 'D' winter 08:00-16:00, summer (05-01..09-30) 07:30-15:30, paid_minutes=480
    wa_d = {
        "code": "D",
        "display_name": "A区白班",
        "color": "#52c41a",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "summer_segments": [{"start": "07:30", "end": "15:30"}],
        "winter_summer_schedule": {
            "enabled": True,
            "summer_start_mmdd": "05-01",
            "summer_end_mmdd": "09-30",
        },
        "paid_minutes": 480,
        "tags": ["day"],
    }
    # WB: 'D' 09:00-17:30, paid_minutes=510 + private shift 'BPRIV' 10:00-18:00, paid_minutes=480
    wb_d = {
        "code": "D",
        "display_name": "B区白班",
        "color": "#1677ff",
        "state": "work",
        "segments": [{"start": "09:00", "end": "17:30"}],
        "paid_minutes": 510,
        "tags": ["day"],
    }
    wb_priv = {
        "code": "BPRIV",
        "display_name": "B区专班",
        "color": "#fa8c16",
        "state": "work",
        "segments": [{"start": "10:00", "end": "18:00"}],
        "paid_minutes": 480,
        "tags": ["day"],
    }

    for sh in (wa_d, OFF):
        assert ha.post(f"/wards/{wa}/shift-types", sh).status_code == 201
    for sh in (wb_d, wb_priv, OFF):
        assert hb.post(f"/wards/{wb}/shift-types", sh).status_code == 201

    sa1 = _add_staff(ha, wa, "SA1", "E-07-A1", "甲一")
    _add_staff(ha, wa, "SA2", "E-07-A2", "甲二")
    _add_staff(hb, wb, "SB1", "E-07-B1", "乙一")

    # SA1 supports WB so WB can satisfy both D (min=1) and BPRIV (min=1)
    assert (
        dh.post(
            f"/departments/{env['dept_id']}/support-wards",
            {"staff_id": sa1["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
        ).status_code
        == 201
    )

    assert (
        ha.put(
            f"/wards/{wa}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "wa-d",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "A区白班",
                            "params": {"shifts": {"codes": ["D"]}, "min": 1},
                        }
                    }
                ],
            },
        ).status_code
        == 201
    )
    assert (
        hb.put(
            f"/wards/{wb}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "wb-d",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "B区白班",
                            "params": {"shifts": {"codes": ["D"]}, "min": 1},
                        }
                    },
                    {
                        "rule": {
                            "id": "wb-priv",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "B区专班",
                            "params": {"shifts": {"codes": ["BPRIV"]}, "min": 1},
                        }
                    },
                ],
            },
        ).status_code
        == 201
    )

    # Fortnight crossing 2026-05-01 winter -> summer boundary:
    # W1: 2026-04-27..2026-05-03, W2: 2026-05-04..2026-05-10
    pa1 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-04-27", "end_date": "2026-05-03"}
    ).json()["id"]
    pa2 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-05-04", "end_date": "2026-05-10"}
    ).json()["id"]
    pb1 = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-04-27", "end_date": "2026-05-03"}
    ).json()["id"]
    pb2 = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-05-04", "end_date": "2026-05-10"}
    ).json()["id"]

    jj = dh.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {"ward_id": str(wa), "week1_period_id": pa1, "week2_period_id": pa2},
                {"ward_id": str(wb), "week1_period_id": pb1, "week2_period_id": pb2},
            ],
            "time_limit_s": 20,
        },
    )
    assert jj.status_code == 202, jj.text
    _run_worker_once(app_dsn)
    jstatus = dh.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{jj.json()['id']}").json()
    assert jstatus["status"] == "succeeded", jstatus
    assert jstatus.get("result_status") in ("optimal", "feasible"), jstatus
    assert all(w["adopted"] for w in jstatus["wards"]), jstatus

    r_wa1 = ha.get(f"/wards/{wa}/periods/{pa1}/rosters/1").json()
    r_wa2 = ha.get(f"/wards/{wa}/periods/{pa2}/rosters/1").json()
    r_wb1 = hb.get(f"/wards/{wb}/periods/{pb1}/rosters/1").json()
    r_wb2 = hb.get(f"/wards/{wb}/periods/{pb2}/rosters/1").json()

    for rv in (r_wa1, r_wa2, r_wb1, r_wb2):
        assert rv["hard_violations"] == 0, rv

    # 1. WB's 'D' kept 09:00-17:30 and paid_minutes=510 (NOT overwritten by WA!)
    wb_d_items = [
        a for a in (r_wb1["assignments"] + r_wb2["assignments"]) if a["shift_code"] == "D"
    ]
    assert len(wb_d_items) == 14
    for item in wb_d_items:
        assert item["paid_minutes"] == 510
        assert item["segments"][0]["start"] == "09:00"
        assert item["segments"][0]["end"] == "17:30"

    # 2. Private shift 'BPRIV' kept 10:00-18:00 and paid_minutes=480 (NOT 0 minutes!)
    wb_priv_items = [
        a for a in (r_wb1["assignments"] + r_wb2["assignments"]) if a["shift_code"] == "BPRIV"
    ]
    assert len(wb_priv_items) == 14
    for item in wb_priv_items:
        assert item["paid_minutes"] == 480
        assert item["segments"][0]["start"] == "10:00"
    wa_float_priv = [
        a for a in (r_wa1["assignments"] + r_wa2["assignments"]) if a["shift_code"] == "BPRIV"
    ]
    for item in wa_float_priv:
        assert item["paid_minutes"] == 480
        assert item["segments"][0]["start"] == "10:00"

    # 3. WA local 'D' switched from winter (08:00-16:00 <05-01) to summer (07:30-15:30 >=05-01)
    wa_local_d = [
        a
        for a in (r_wa1["assignments"] + r_wa2["assignments"])
        if a["shift_code"] == "D" and a["service_scope"]["id"] == str(wa)
    ]
    assert any(a["date"] < "2026-05-01" for a in wa_local_d)
    assert any(a["date"] >= "2026-05-01" for a in wa_local_d)
    for item in wa_local_d:
        if item["date"] < "2026-05-01":
            assert item["segments"][0]["start"] == "08:00"
        else:
            assert item["segments"][0]["start"] == "07:30"


def test_p1_08_identity_conflict_409_and_external_work_hours_attribution(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """P1-08: (a) Duplicate active employee_no across wards returns 409 in joint solve, HR sync,
    and attendance sync; (b) External support work hours in receiving ward attribute to true
    home-ward staff_id, never colliding with same-code local nurse."""
    env = _setup_org(owner, client, "P1-08身份工时医院")
    wa, wb = env["wa"], env["wb"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for wid, api in ((wa, ha), (wb, hb)):
        for sh in (A, OFF):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    # Part A: Same employee_no active in BOTH WA and WB -> 409 everywhere
    dup_a = _add_staff(ha, wa, "S01", "EMP-DUP-01", "重工号甲")
    dup_b = _add_staff(hb, wb, "S01", "EMP-DUP-01", "重工号甲副本")

    pa = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    pb = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]

    assert_problem(
        dh.post(
            f"/departments/{env['dept_id']}/joint-solve-jobs",
            {
                "ward_periods": [
                    {"ward_id": str(wa), "period_id": pa},
                    {"ward_id": str(wb), "period_id": pb},
                ]
            },
        ),
        409,
        "HR_IDENTITY_CONFLICT",
    )
    assert_problem(
        nd.post(
            "/integrations/hr/sync",
            {
                "delivery_id": "hr-dup-emp-1",
                "records": [
                    {
                        "external_emp_no": "EMP-DUP-01",
                        "name": "重工号甲",
                        "ward_code": "WA",
                    }
                ],
            },
        ),
        409,
        "HR_IDENTITY_CONFLICT",
    )
    assert_problem(
        nd.post(
            "/integrations/attendance/punches",
            {
                "delivery_id": "att-dup-emp-1",
                "punches": [
                    {
                        "external_punch_id": "P-DUP-1",
                        "external_emp_no": "EMP-DUP-01",
                        "punch_type": "work",
                        "clock_in_at": "2026-12-07T08:00:00+08:00",
                        "clock_out_at": "2026-12-07T16:00:00+08:00",
                    }
                ],
            },
        ),
        409,
        "ATTENDANCE_IDENTITY_CONFLICT",
    )

    # Part B: Fix duplicate employee_no on dup_b so they are 2 distinct people sharing code 'S01'!
    owner.execute(
        "UPDATE staff SET employee_no = 'EMP-WB-01' WHERE id = %s",
        (uuid.UUID(dup_b["id"]),),
    )
    _add_staff(ha, wa, "S02", "EMP-WA-02", "甲二")
    assert (
        dh.post(
            f"/departments/{env['dept_id']}/support-wards",
            {"staff_id": dup_a["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
        ).status_code
        == 201
    )
    assert (
        ha.put(
            f"/wards/{wa}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "wa-1",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "A区1人",
                            "params": {"shifts": {"codes": ["A"]}, "min": 1},
                        }
                    }
                ],
            },
        ).status_code
        == 201
    )
    assert (
        hb.put(
            f"/wards/{wb}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "wb-2",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "B区2人",
                            "params": {"shifts": {"codes": ["A"]}, "min": 2},
                        }
                    }
                ],
            },
        ).status_code
        == 201
    )

    jj = dh.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(wa), "period_id": pa},
                {"ward_id": str(wb), "period_id": pb},
            ],
            "time_limit_s": 15,
        },
    )
    assert jj.status_code == 202, jj.text
    _run_worker_once(app_dsn)

    # Publish WB -> check work_hour_entry for WB attributes external S01 to dup_a (home ward WA)!
    assert (
        hb.post(
            f"/wards/{wb}/periods/{pb}/publish", {"version": 1, "expected_version": 1}
        ).status_code
        == 200
    )
    entries = owner.execute(
        "SELECT staff_id, staff_ward_id, workload_minutes FROM work_hour_entry "
        "WHERE ward_id = %s AND caliber = 'plan' ORDER BY staff_ward_id",
        (wb,),
    ).fetchall()
    by_sid = {str(r[0]): (r[1], r[2]) for r in entries}
    assert dup_a["id"] in by_sid, by_sid
    assert dup_b["id"] in by_sid, by_sid
    assert by_sid[dup_a["id"]][0] == wa
    assert by_sid[dup_b["id"]][0] == wb
    assert by_sid[dup_a["id"]][1] > 0


def test_p1_09_support_revocation_rejects_adoption_and_blocks_publish(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """P1-09: Revoking a support authorization after joint enqueue causes worker stale_rejected;
    revoking after adoption blocks publish with 409 SUPPORT_AUTHORIZATION_REVOKED."""
    env = _setup_org(owner, client, "P1-09撤权拦截医院")
    wa, wb = env["wa"], env["wb"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for wid, api in ((wa, ha), (wb, hb)):
        for sh in (A, OFF):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    sa1 = _add_staff(ha, wa, "SA01", "E-09-A1", "甲一")
    _add_staff(ha, wa, "SA02", "E-09-A2", "甲二")
    _add_staff(hb, wb, "SB01", "E-09-B1", "乙一")

    assert (
        ha.put(
            f"/wards/{wa}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "wa-cov",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "A区白班",
                            "params": {"shifts": {"codes": ["A"]}, "min": 1},
                        }
                    }
                ],
            },
        ).status_code
        == 201
    )
    assert (
        hb.put(
            f"/wards/{wb}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "wb-cov",
                            "template": "T02",
                            "priority": "hard",
                            "business_label": "B区白班",
                            "params": {"shifts": {"codes": ["A"]}, "min": 2},
                        }
                    }
                ],
            },
        ).status_code
        == 201
    )

    pa = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    pb = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]

    # 1. Grant -> enqueue -> REVOKE before worker runs -> stale_rejected=True, adopted=False
    g1 = dh.post(
        f"/departments/{env['dept_id']}/support-wards",
        {"staff_id": sa1["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
    ).json()["id"]
    j1 = dh.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(wa), "period_id": pa},
                {"ward_id": str(wb), "period_id": pb},
            ],
            "time_limit_s": 15,
        },
    ).json()["id"]
    assert dh.delete(f"/departments/{env['dept_id']}/support-wards/{g1}").status_code == 200
    _run_worker_once(app_dsn)
    j1_done = dh.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{j1}").json()
    assert all(w["adopted"] is False and w["stale_rejected"] is True for w in j1_done["wards"])

    # 2. Re-grant -> run joint solve -> adopted -> REVOKE -> publish blocked with 409!
    g2 = dh.post(
        f"/departments/{env['dept_id']}/support-wards",
        {"staff_id": sa1["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
    ).json()["id"]
    j2 = dh.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(wa), "period_id": pa},
                {"ward_id": str(wb), "period_id": pb},
            ],
            "time_limit_s": 15,
        },
    ).json()["id"]
    _run_worker_once(app_dsn)
    j2_done = dh.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{j2}").json()
    assert all(w["adopted"] is True and w["stale_rejected"] is False for w in j2_done["wards"])
    ver_a = next(w["result_roster_version"] for w in j2_done["wards"] if w["ward_id"] == str(wa))
    ver_b = next(w["result_roster_version"] for w in j2_done["wards"] if w["ward_id"] == str(wb))

    # Revoke grant after adoption
    assert dh.delete(f"/departments/{env['dept_id']}/support-wards/{g2}").status_code == 200

    # Workbench validate flags unauthorized cross-ward support
    rv_b = hb.get(f"/wards/{wb}/periods/{pb}/rosters/{ver_b}").json()
    val_b = hb.post(
        f"/wards/{wb}/periods/{pb}/rosters/validate",
        {"base_version": ver_b, "assignments": rv_b["assignments"]},
    ).json()
    assert val_b["hard_violations"] >= 1

    # Publish on BOTH WB (receiving) and WA (float-out) returns 409 SUPPORT_AUTHORIZATION_REVOKED
    assert_problem(
        hb.post(
            f"/wards/{wb}/periods/{pb}/publish",
            {"version": ver_b, "expected_version": ver_b},
        ),
        409,
        "SUPPORT_AUTHORIZATION_REVOKED",
    )
    assert_problem(
        ha.post(
            f"/wards/{wa}/periods/{pa}/publish",
            {"version": ver_a, "expected_version": ver_a},
        ),
        409,
        "SUPPORT_AUTHORIZATION_REVOKED",
    )


def test_codex_golden_e2e_pregnant_transfer_fortnight_joint_oncall_lock_publish(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """Codex Golden E2E: Pregnant nurse HR transfer -> 14-day fortnight joint solve with
    mandatory tier-2 on-call -> split two-week readback / lock-and-resolve -> approval & publish,
    verifying identity, slots, segments, qualifications, nurse view, and 0 violations."""
    env = _setup_org(owner, client, "黄金贯通回归医院")
    wa, wb = env["wa"], env["wb"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for wid, api in ((wa, ha), (wb, hb)):
        for sh in (A, N, OFF, OC2_SHIFT):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    # Seed staff: N_PREG starts in WA with active pregnancy + mentor_qualified + bound nurse user
    st_preg = _add_staff(
        ha, wa, "SA_PREG", "EMP-GOLD-01", "黄金孕护", labels=["N3"], mentor_qualified=True
    )
    sa_sup = _add_staff(ha, wa, "SA01", "EMP-GOLD-02", "甲援", labels=["N2"])
    _add_staff(ha, wa, "SA02", "EMP-GOLD-03", "甲二", labels=["N2"])
    _add_staff(ha, wa, "SA03", "EMP-GOLD-04", "甲三", labels=["N2"])
    _add_staff(hb, wb, "SB01", "EMP-GOLD-05", "乙一", labels=["N2"])
    _add_staff(hb, wb, "SB02", "EMP-GOLD-06", "乙二", labels=["N2"])

    nurse_uid = admin.create_user(
        owner, env["tenant_id"], "黄金孕护", "nurse", [wa], staff_id=uuid.UUID(st_preg["id"])
    )
    nurse_api = Api(client, admin.issue_token(owner, nurse_uid))

    assert (
        ha.post(
            f"/wards/{wa}/staff/{st_preg['id']}/pregnancy-lactation",
            {"status_type": "pregnancy", "start_date": "2026-12-01", "end_date": "2027-03-31"},
        ).status_code
        == 201
    )

    # Step 1: HR transfer N_PREG WA -> WB (keeps pregnancy restriction, mentor & nurse binding)
    tr = nd.post(
        "/integrations/hr/sync",
        {
            "delivery_id": "hr-golden-transfer",
            "allow_cross_ward_transfer": True,
            "records": [
                {
                    "external_emp_no": "EMP-GOLD-01",
                    "name": "黄金孕护",
                    "ward_code": "WB",
                    "staff_code": "SB_PREG",
                    "staff_level": "N3",
                }
            ],
        },
    )
    assert tr.status_code == 200, tr.text
    new_preg_staff_id = tr.json()["records"][0]["staff_id"]

    # Step 2: Grant cross-ward support SA01 (WA -> WB) & configure mandatory N + OC2 + A
    assert (
        dh.post(
            f"/departments/{env['dept_id']}/support-wards",
            {"staff_id": sa_sup["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
        ).status_code
        == 201
    )
    for wid, api in ((wa, ha), (wb, hb)):
        assert (
            api.put(
                f"/wards/{wid}/rule-set",
                {
                    "expected_version": 0,
                    "rules": [
                        {
                            "rule": {
                                "id": "need-a",
                                "template": "T02",
                                "priority": "hard",
                                "business_label": "白班覆盖",
                                "params": {"shifts": {"codes": ["A"]}, "min": 1},
                            }
                        },
                        {
                            "rule": {
                                "id": "need-n",
                                "template": "T02",
                                "priority": "hard",
                                "business_label": "夜班覆盖",
                                "params": {"shifts": {"codes": ["N"]}, "min": 1},
                            }
                        },
                        {
                            "rule": {
                                "id": "need-oc2",
                                "template": "T02",
                                "priority": "hard",
                                "business_label": "强制二值",
                                "params": {"shifts": {"codes": ["OC2"]}, "min": 1, "max": 1},
                            }
                        },
                    ],
                },
            ).status_code
            == 201
        )

    # Step 3: 14-day fortnight_split joint solve (2026-12-07..2026-12-20)
    pa1 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    pa2 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()["id"]
    pb1 = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    pb2 = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()["id"]

    jj = dh.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {"ward_id": str(wa), "week1_period_id": pa1, "week2_period_id": pa2},
                {"ward_id": str(wb), "week1_period_id": pb1, "week2_period_id": pb2},
            ],
            "time_limit_s": 25,
        },
    )
    assert jj.status_code == 202, jj.text
    _run_worker_once(app_dsn)

    # Step 4: Verify all 4 split weekly rosters (zero violations, full OC2, SB_PREG zero N/OC2)
    wb_w1 = hb.get(f"/wards/{wb}/periods/{pb1}/rosters/1").json()
    wb_w2 = hb.get(f"/wards/{wb}/periods/{pb2}/rosters/1").json()
    wa_w1 = ha.get(f"/wards/{wa}/periods/{pa1}/rosters/1").json()
    wa_w2 = ha.get(f"/wards/{wa}/periods/{pa2}/rosters/1").json()

    for rv in (wa_w1, wa_w2, wb_w1, wb_w2):
        assert rv["hard_violations"] == 0, rv
        assert rv["has_multi_assignments"] is True
        oc_list = [a for a in rv["assignments"] if a["slot"] == "oncall_tier2"]
        assert len(oc_list) == 7, oc_list
        assert all(a["segments"] and a["shift_code"] == "OC2" for a in oc_list)

    for item in wb_w1["assignments"] + wb_w2["assignments"]:
        if item["staff"] == "SB_PREG" and not item.get("is_external_support"):
            assert item["shift_code"] != "N", item
            assert item["slot"] != "oncall_tier2", item

    # Step 5: Lock a Week 1 OC2 assignment in WB and re-solve single-ward -> lock preserved, 0 viol
    oc_day1 = next(
        a for a in wb_w1["assignments"] if a["slot"] == "oncall_tier2" and a["date"] == "2026-12-07"
    )
    lock_save = hb.post(
        f"/wards/{wb}/periods/{pb1}/rosters",
        {
            "expected_version": 1,
            "assignments": wb_w1["assignments"],
            "locks": [
                {
                    "staff": oc_day1["staff"],
                    "date": oc_day1["date"],
                    "slot": "oncall_tier2",
                    "assignment_id": oc_day1["assignment_id"],
                }
            ],
        },
    )
    assert lock_save.status_code == 201, lock_save.text
    re_job = hb.post(f"/wards/{wb}/periods/{pb1}/solve-jobs", {"time_limit_s": 20})
    assert re_job.status_code == 202, re_job.text
    _run_worker_once(app_dsn)
    wb_w1_v3 = hb.get(f"/wards/{wb}/periods/{pb1}/rosters/3").json()
    assert wb_w1_v3["hard_violations"] == 0
    assert any(
        a["slot"] == "oncall_tier2" and a["date"] == "2026-12-07" and a["staff"] == oc_day1["staff"]
        for a in wb_w1_v3["assignments"]
    )
    assert not any(
        a["staff"] == "SB_PREG" and (a["shift_code"] == "N" or a["slot"] == "oncall_tier2")
        for a in wb_w1_v3["assignments"]
    )

    # Step 6: Approve & publish WB Week 1 -> bound nurse verifies her published roster & restriction
    pub_res = _approve_and_publish(hb, dh, wb, pb1, 3)
    assert pub_res["published_version"] == 3

    me_body = nurse_api.get("/me").json()
    assert me_body["staff_id"] == new_preg_staff_id
    assert [w["id"] for w in me_body["wards"]] == [str(wb)]
    assert len(nurse_api.get("/me/restrictions").json()["pregnancy_lactation"]) == 1
    nurse_roster = nurse_api.get(f"/wards/{wb}/periods/{pb1}/rosters/3")
    assert nurse_roster.status_code == 200, nurse_roster.text
    assert "SB_PREG" in nurse_roster.json()["cells"]
    assert "N" not in nurse_roster.json()["cells"]["SB_PREG"]


def test_p0_security_definer_0023_blocks_null_empty_unauth_and_same_ward_transfer(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """Adversarial P0-A/P0-B/P2-C(a): Verify all three 0023 SECURITY DEFINER functions fail closed
    on empty/NULL/unauthorized roles, unauthorized wards, and same-ward transfers."""
    env = _setup_org(owner, client, "0023安全函数对抗医院")
    wa, wb, dept_id = env["wa"], env["wb"], env["dept_id"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for wid, api in ((wa, ha), (wb, hb)):
        for sh in (A, N, OFF):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    sa1 = _add_staff(ha, wa, "SA01", "EMP-SEC-1", "安一")
    sa2 = _add_staff(ha, wa, "SA02", "EMP-SEC-2", "安二")
    nurse_uid = admin.create_user(
        owner, env["tenant_id"], "安一账号", "nurse", [wa], staff_id=uuid.UUID(sa1["id"])
    )
    assert (
        dh.post(
            f"/departments/{dept_id}/support-wards",
            {"staff_id": sa1["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
        ).status_code
        == 201
    )

    # Publish a night shift in WA so published_external_night_assignments has real data
    p1 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p1}/rosters",
            {
                "expected_version": 0,
                "cells": {"SA01": ["N"] + [OFF_CODE] * 6, "SA02": [OFF_CODE] * 7},
            },
        ).status_code
        == 201
    )
    _approve_and_publish(ha, dh, wa, p1, 1)

    db = Database(app_dsn)
    db.open()
    try:
        # 1. Authorized manager sees rows from both read helpers
        with db.tx(
            env["tenant_id"],
            read_ward_ids=[wa, wb],
            write_ward_ids=[wa, wb],
            actor_role="head_nurse",
        ) as conn:
            nights = conn.execute(
                "SELECT * FROM public.published_external_night_assignments(%s, %s, %s)",
                (wa, date(2026, 12, 1), date(2026, 12, 31)),
            ).fetchall()
            assert len(nights) == 1
            profs = conn.execute(
                "SELECT * FROM public.external_support_staff_profiles(%s)",
                (wb,),
            ).fetchall()
            assert len(profs) == 1

        # 2. Empty role, NULL role, 'nurse', bogus role, or missing ward -> 0 rows on read helpers
        for bad_role, wards in (
            (None, [wa, wb]),
            ("", [wa, wb]),
            ("nurse", [wa, wb]),
            ("bogus_role", [wa, wb]),
            ("head_nurse", []),
        ):
            with db.tx(
                env["tenant_id"],
                read_ward_ids=wards,
                write_ward_ids=wards,
                actor_role=bad_role,
            ) as conn:
                assert (
                    conn.execute(
                        "SELECT * FROM public.published_external_night_assignments(%s, %s, %s)",
                        (wa, date(2026, 12, 1), date(2026, 12, 31)),
                    ).fetchall()
                    == []
                )
                assert (
                    conn.execute(
                        "SELECT * FROM public.external_support_staff_profiles(%s)",
                        (wb,),
                    ).fetchall()
                    == []
                )

        # 3. transfer_staff_continuations rejects NULL/empty/non-nursing_dept/missing-write-ward
        for bad_role, w_wards in (
            (None, [wa, wb]),
            ("", [wa, wb]),
            ("head_nurse", [wa, wb]),
            ("nursing_dept", [wa]),
        ):
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege),
                db.tx(
                    env["tenant_id"],
                    read_ward_ids=[wa, wb],
                    write_ward_ids=w_wards,
                    actor_role=bad_role,
                ) as conn,
            ):
                conn.execute(
                    "SELECT * FROM public.transfer_staff_continuations(%s, %s, %s, %s)",
                    (wa, uuid.UUID(sa1["id"]), wb, uuid.UUID(sa2["id"])),
                )

        # 4. Same-ward transfer (p_old_ward_id = p_new_ward_id) MUST raise 42501 and NOT drop
        # the nurse's user_ward membership!
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx(
                env["tenant_id"],
                read_ward_ids=[wa],
                write_ward_ids=[wa],
                actor_role="nursing_dept",
            ) as conn,
        ):
            conn.execute(
                "SELECT * FROM public.transfer_staff_continuations(%s, %s, %s, %s)",
                (wa, uuid.UUID(sa1["id"]), wa, uuid.UUID(sa2["id"])),
            )
    finally:
        db.close()

    # Verify nurse's user_ward binding in WA is still intact
    uw = owner.execute("SELECT ward_id FROM user_ward WHERE user_id = %s", (nurse_uid,)).fetchall()
    assert [r[0] for r in uw] == [wa]


def test_p1_rosters_rejects_forged_staff_id_duplicate_external_support(
    owner: psycopg.Connection, client
) -> None:
    """Adversarial P1-B/P2-C(b): Duplicating a trusted external support assignment with two
    different client-forged staff_id values must NOT bypass primary/slot deduplication."""
    env = _setup_org(owner, client, "伪造外援查重医院")
    wa, wb, dept_id = env["wa"], env["wb"], env["dept_id"]
    ha, hb, dh = env["ha"], env["hb"], env["dh"]

    for wid, api in ((wa, ha), (wb, hb)):
        for sh in (A, OFF):
            assert api.post(f"/wards/{wid}/shift-types", sh).status_code == 201

    s_ext = _add_staff(ha, wa, "EXT1", "EMP-DUP-1", "外援甲")
    _add_staff(hb, wb, "B01", "EMP-DUP-2", "本区乙")
    assert (
        dh.post(
            f"/departments/{dept_id}/support-wards",
            {"staff_id": s_ext["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
        ).status_code
        == 201
    )

    p_wb = hb.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    # Seed a trusted parent joint_solve version with one external support assignment on 12-07
    saved = hb.post(
        f"/wards/{wb}/periods/{p_wb}/rosters",
        {"expected_version": 0, "cells": {"B01": ["A"] + [OFF_CODE] * 6}},
    )
    assert saved.status_code == 201, saved.text
    v1_assigns = hb.get(f"/wards/{wb}/periods/{p_wb}/rosters/1").json()["assignments"]
    si_row = owner.execute(
        "SELECT input_id FROM roster_version WHERE period_id = %s AND version = 1",
        (uuid.UUID(p_wb),),
    ).fetchone()
    assert si_row is not None
    ext_item = {
        "assignment_id": str(uuid.uuid4()),
        "staff": "EXT1",
        "staff_id": s_ext["id"],
        "date": "2026-12-07",
        "slot": "primary",
        "shift_code": "A",
        "service_scope": {"level": "ward", "id": str(wb)},
        "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
        "paid_minutes": 480,
        "is_night": False,
        "source": "joint_solve",
        "is_external_support": True,
        "home_ward_id": str(wa),
    }
    base_assigns = v1_assigns + [ext_item]
    owner.execute(
        "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
        "cells, input_id, rule_set_version, config_version, requests_version, "
        "hard_violations, publishable, assignments, has_multi_assignments) "
        "VALUES (%s, %s, %s, %s, 2, 'joint_solve', %s::jsonb, %s, 0, 1, 0, 0, true, "
        "%s::jsonb, false)",
        (
            uuid.uuid4(),
            env["tenant_id"],
            wb,
            uuid.UUID(p_wb),
            Jsonb({"B01": ["A"] + [OFF_CODE] * 6}),
            si_row[0],
            Jsonb(base_assigns),
        ),
    )
    owner.execute("UPDATE schedule_period SET roster_version = 2 WHERE id = %s", (uuid.UUID(p_wb),))

    # Attacker duplicates ext_item with two distinct forged staff_id UUIDs
    forged_1 = dict(ext_item) | {"staff_id": str(uuid.uuid4())}
    forged_2 = dict(ext_item) | {"staff_id": str(uuid.uuid4())}
    attack_resp = hb.post(
        f"/wards/{wb}/periods/{p_wb}/rosters",
        {
            "expected_version": 2,
            "assignments": v1_assigns + [forged_1, forged_2],
        },
    )
    assert attack_resp.status_code == 422, attack_resp.text
    assert_problem(attack_resp, 422, "ASSIGNMENT_INVALID")


def test_p1_historical_day_shift_not_counted_as_night_after_template_mutated_to_night(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    """Adversarial P1-A/P2-C(c): A legacy published day shift (even without item_is_night on the
    assignment, recorded as day in solve_input) must NOT be counted as night after the same-code
    shift_type is later mutated into a night shift."""
    env = _setup_org(owner, client, "历史日班防误判医院")
    wa = env["wa"]
    ha, dh = env["ha"], env["dh"]

    day_d = {
        "code": "DM",
        "display_name": "可变白班",
        "color": "#52c41a",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "paid_minutes": 480,
        "tags": ["day"],
    }
    for sh in (day_d, OFF):
        assert ha.post(f"/wards/{wa}/shift-types", sh).status_code == 201
    _add_staff(ha, wa, "S01", "EMP-DAY-1", "白班甲")

    p1 = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-01", "end_date": "2026-12-07"}
    ).json()["id"]
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p1}/rosters",
            {"expected_version": 0, "cells": {"S01": ["DM"] + [OFF_CODE] * 6}},
        ).status_code
        == 201
    )
    _approve_and_publish(ha, dh, wa, p1, 1)

    # Simulate legacy published row without item_is_night (only solve_input records DM as day)
    owner.execute(
        """
        UPDATE roster_version
           SET assignments = (
               SELECT jsonb_agg(elem - 'is_night')
                 FROM jsonb_array_elements(assignments) AS elem
           )
         WHERE period_id = %s AND version = 1
        """,
        (uuid.UUID(p1),),
    )

    # Later mutate DM template into a night shift
    owner.execute(
        "UPDATE shift_type SET is_night = true, tags = ARRAY['night'], "
        "segments = %s::jsonb WHERE ward_id = %s AND code = 'DM'",
        ('[{"start":"22:00","end":"08:00","day_offset":0}]', wa),
    )

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env["tenant_id"],
            read_ward_ids=[wa],
            write_ward_ids=[wa],
            actor_role="head_nurse",
        ) as conn:
            rows = conn.execute(
                "SELECT * FROM public.published_external_night_assignments(%s, %s, %s)",
                (wa, date(2026, 12, 1), date(2026, 12, 31)),
            ).fetchall()
            assert rows == [], rows
    finally:
        db.close()


def test_p1_same_code_diff_segments_float_out_revalidation_detects_overlap(
    owner: psycopg.Connection, client
) -> None:
    """Adversarial P1-C/P2-C(d): When home-ward nurse floats out on a same-code shift whose
    target-ward segments are cross-midnight (22:00-08:00) while home-ward same code is day
    (08:00-16:00), home-ward revalidation must use frozen float-out segments and catch overlap."""
    env = _setup_org(owner, client, "同码外派重叠复验医院")
    wa, wb, dept_id = env["wa"], env["wb"], env["dept_id"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    # Enable governance so enforce_segment_overlap is active on WA
    assert (
        nd.put(
            f"/rule-governance/scopes/tenant/{env['tenant_id']}",
            {"expected_version": 0, "night_interval_hours": 48},
        ).status_code
        == 200
    )

    wa_d = {
        "code": "D",
        "display_name": "A区白班",
        "color": "#52c41a",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "paid_minutes": 480,
        "tags": ["day"],
    }
    wa_early = {
        "code": "DE",
        "display_name": "A区早班",
        "color": "#fa8c16",
        "state": "work",
        "segments": [{"start": "07:30", "end": "15:30"}],
        "paid_minutes": 480,
        "tags": ["day"],
    }
    for sh in (wa_d, wa_early, OFF):
        assert ha.post(f"/wards/{wa}/shift-types", sh).status_code == 201
    for sh in (OFF,):
        assert hb.post(f"/wards/{wb}/shift-types", sh).status_code == 201

    sa1 = _add_staff(ha, wa, "SA01", "EMP-FO-1", "外派甲")
    assert (
        dh.post(
            f"/departments/{dept_id}/support-wards",
            {"staff_id": sa1["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
        ).status_code
        == 201
    )

    p_wa = ha.post(
        f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()["id"]
    # Seed parent joint_solve version where SA01 floated to WB on 'D' with 22:00-08:00 on 12-07
    # and works local 'DE' (07:30-15:30) on 12-08 -> 30-min overlap!
    saved = ha.post(
        f"/wards/{wa}/periods/{p_wa}/rosters",
        {"expected_version": 0, "cells": {"SA01": [OFF_CODE] * 7}},
    )
    assert saved.status_code == 201, saved.text
    si_row = owner.execute(
        "SELECT input_id FROM roster_version WHERE period_id = %s AND version = 1",
        (uuid.UUID(p_wa),),
    ).fetchone()
    assert si_row is not None
    assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "SA01",
            "staff_id": sa1["id"],
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "D",
            "service_scope": {"level": "ward", "id": str(wb)},
            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
            "paid_minutes": 600,
            "is_night": True,
            "source": "joint_solve",
        },
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "SA01",
            "staff_id": sa1["id"],
            "date": "2026-12-08",
            "slot": "primary",
            "shift_code": "DE",
            "service_scope": {"level": "ward", "id": str(wa)},
            "segments": [{"start": "07:30", "end": "15:30", "day_offset": 0}],
            "paid_minutes": 480,
            "is_night": False,
            "source": "manual",
        },
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "SA01",
            "date": (date(2026, 12, 9) + timedelta(days=i)).isoformat(),
            "slot": "primary",
            "shift_code": OFF_CODE,
            "service_scope": {"level": "ward", "id": str(wa)},
            "segments": [],
            "paid_minutes": 0,
            "is_night": False,
            "source": "manual",
        }
        for i in range(5)
    ]
    owner.execute(
        "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
        "cells, input_id, rule_set_version, config_version, requests_version, "
        "hard_violations, publishable, assignments, has_multi_assignments) "
        "VALUES (%s, %s, %s, %s, 2, 'joint_solve', %s::jsonb, %s, 0, 1, 0, 0, true, "
        "%s::jsonb, false)",
        (
            uuid.uuid4(),
            env["tenant_id"],
            wa,
            uuid.UUID(p_wa),
            Jsonb({"SA01": ["D", "DE"] + [OFF_CODE] * 5}),
            si_row[0],
            Jsonb(assigns),
        ),
    )
    owner.execute("UPDATE schedule_period SET roster_version = 2 WHERE id = %s", (uuid.UUID(p_wa),))

    val_resp = ha.post(
        f"/wards/{wa}/periods/{p_wa}/rosters/validate",
        {"base_version": 2, "assignments": assigns},
    )
    assert val_resp.status_code == 200, val_resp.text
    vbody = val_resp.json()
    assert vbody["hard_violations"] >= 1, vbody
    assert any(v["rule_id"] == "route_a.overlap" for v in vbody["violations"]), vbody
