"""S32 T3: joint solve lifecycle, cross-ward support, locks, drift guard, and rotation matrix."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.worker import Worker

POST_N = {
    "code": "夜下",
    "display_name": "夜下",
    "color": "#d3adf7",
    "state": "rest",
    "tags": ["post_night"],
}
BASE_SHIFTS = (A, N, POST_N, OFF)


def _add_staff(
    api: Api, base: str, code: str, name: str, *, labels: list[str], pools: list[str]
) -> str:
    r = api.post(
        f"{base}/staff",
        {
            "code": code,
            "employee_no": f"E{code}",
            "name": name,
            "labels": labels,
            "pools": pools,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _seed_joint_dept(
    owner: psycopg.Connection,
    client,
    *,
    wa_staff_count: int = 3,
    wb_staff_count: int = 1,
    wa_need: int = 2,
    wb_need: int = 2,
    days: int = 7,
) -> dict:
    t1 = admin.create_tenant(owner, "联合求解测试医院")
    dept_a = admin.create_department(owner, t1, "DEPT-A", "内科大科")
    wa = admin.create_ward(owner, t1, "W-A", "心内一区", department_id=dept_a)
    wb = admin.create_ward(owner, t1, "W-B", "心内二区", department_id=dept_a)

    dept_head_id = admin.create_user(owner, t1, "科护士长A", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_id, "department", dept_a, "write")
    head_a_id = admin.create_user(owner, t1, "护士长A", "head_nurse", [wa])
    head_b_id = admin.create_user(owner, t1, "护士长B", "head_nurse", [wb])

    dept_api = Api(client, admin.issue_token(owner, dept_head_id))
    head_a_api = Api(client, admin.issue_token(owner, head_a_id))
    head_b_api = Api(client, admin.issue_token(owner, head_b_id))

    start = date(2026, 12, 7)
    end = start + timedelta(days=days - 1)

    wa_staff_ids: list[str] = []
    wb_staff_ids: list[str] = []
    for wid, api, count, need, prefix, bucket in (
        (wa, head_a_api, wa_staff_count, wa_need, "SA", wa_staff_ids),
        (wb, head_b_api, wb_staff_count, wb_need, "SB", wb_staff_ids),
    ):
        base = f"/wards/{wid}"
        for shift in BASE_SHIFTS:
            r = api.post(f"{base}/shift-types", shift)
            assert r.status_code == 201, r.text
        for idx in range(1, count + 1):
            code = f"{prefix}{idx:02d}"
            sid = _add_staff(api, base, code, f"护士{code}", labels=["N2"], pools=["rotating"])
            bucket.append(sid)
        rules = [
            {
                "rule": {
                    "id": f"cov-{prefix.lower()}",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "白班覆盖",
                    "params": {"shifts": {"codes": ["A"]}, "min": need},
                }
            }
        ]
        r = api.put(f"{base}/rule-set", {"expected_version": 0, "rules": rules})
        assert r.status_code == 201, r.text

    pa = head_a_api.post(
        f"/wards/{wa}/periods",
        {"start_date": start.isoformat(), "end_date": end.isoformat()},
    )
    assert pa.status_code == 201, pa.text
    pb = head_b_api.post(
        f"/wards/{wb}/periods",
        {"start_date": start.isoformat(), "end_date": end.isoformat()},
    )
    assert pb.status_code == 201, pb.text

    return {
        "tenant_id": t1,
        "dept_id": dept_a,
        "wa": wa,
        "wb": wb,
        "pa": uuid.UUID(pa.json()["id"]),
        "pb": uuid.UUID(pb.json()["id"]),
        "dept_api": dept_api,
        "head_a_api": head_a_api,
        "head_b_api": head_b_api,
        "wa_staff_ids": wa_staff_ids,
        "wb_staff_ids": wb_staff_ids,
        "start": start,
        "end": end,
    }


def test_joint_solve_infeasible_without_support_then_feasible_with_one_support(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    env = _seed_joint_dept(owner, client, wa_staff_count=3, wb_staff_count=1, wa_need=2, wb_need=2)
    dept_api: Api = env["dept_api"]
    head_a_api: Api = env["head_a_api"]
    head_b_api: Api = env["head_b_api"]

    payload = {
        "ward_periods": [
            {"ward_id": str(env["wa"]), "period_id": str(env["pa"])},
            {"ward_id": str(env["wb"]), "period_id": str(env["pb"])},
        ],
        "department_load_balance_enabled": True,
        "time_limit_s": 20,
    }

    # 1. Without support grant -> infeasible
    r1 = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", payload)
    assert r1.status_code == 202, r1.text
    job1_id = r1.json()["id"]

    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == uuid.UUID(job1_id)
    finally:
        db.close()

    g1 = dept_api.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{job1_id}")
    assert g1.status_code == 200, g1.text
    body1 = g1.json()
    assert body1["status"] == "succeeded"
    assert body1["result_status"] == "infeasible"
    assert body1["publishable"] is False
    assert all(w["result_roster_version"] is None for w in body1["wards"])

    # Lock must be released after infeasible completion -> can grant support and re-run immediately
    grant = dept_api.post(
        f"/departments/{env['dept_id']}/support-wards",
        {
            "staff_id": env["wa_staff_ids"][2],
            "home_ward_id": str(env["wa"]),
            "support_ward_id": str(env["wb"]),
        },
    )
    assert grant.status_code == 201, grant.text

    # 2. With 1 nurse authorized to support W-B -> feasible & publishable
    r2 = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", payload)
    assert r2.status_code == 202, r2.text
    job2_id = r2.json()["id"]

    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == uuid.UUID(job2_id)
    finally:
        db.close()

    g2 = dept_api.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{job2_id}")
    assert g2.status_code == 200, g2.text
    body2 = g2.json()
    assert body2["status"] == "succeeded"
    assert body2["result_status"] in ("optimal", "feasible")
    assert body2["publishable"] is True
    assert len(body2["wards"]) == 2
    assert all(w["adopted"] is True and w["stale_rejected"] is False for w in body2["wards"])

    # Verify S32-Q4 cross-ward support storage & single-ward validation
    ver_a = head_a_api.get(f"/wards/{env['wa']}/periods/{env['pa']}/rosters/1").json()
    ver_b = head_b_api.get(f"/wards/{env['wb']}/periods/{env['pb']}/rosters/1").json()
    assert ver_a["source"] == "joint_solve"
    assert ver_b["source"] == "joint_solve"
    # SA03 floated out to W-B: in W-A cells has SA03, cell_sources marks joint_float_out
    assert "SA03" in ver_a["cells"]
    assert "SA03" in ver_a["cell_sources"]
    assert any(v == "joint_float_out" for v in ver_a["cell_sources"]["SA03"].values())
    # W-B cells must NOT contain SA03 (no T01 unknown staff), but assignments has external support
    assert "SA03" not in ver_b["cells"]
    ext_assignments = [a for a in ver_b["assignments"] if a.get("is_external_support")]
    assert len(ext_assignments) >= 7
    assert all(a["home_ward_id"] == str(env["wa"]) for a in ext_assignments)

    # Single-ward revalidation on W-A and W-B succeeds with 0 hard violations
    val_a = head_a_api.post(
        f"/wards/{env['wa']}/periods/{env['pa']}/rosters/validate",
        {"base_version": 1, "cells": ver_a["cells"], "assignments": ver_a["assignments"]},
    )
    assert val_a.status_code == 200, val_a.text
    assert val_a.json()["hard_violations"] == 0

    val_b = head_b_api.post(
        f"/wards/{env['wb']}/periods/{env['pb']}/rosters/validate",
        {"base_version": 1, "cells": ver_b["cells"], "assignments": ver_b["assignments"]},
    )
    assert val_b.status_code == 200, val_b.text
    assert val_b.json()["hard_violations"] == 0


def test_period_lock_mutual_exclusion_and_terminal_releases(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    env = _seed_joint_dept(owner, client, wa_staff_count=3, wb_staff_count=3, wa_need=2, wb_need=2)
    dept_api: Api = env["dept_api"]
    head_a_api: Api = env["head_a_api"]
    head_b_api: Api = env["head_b_api"]

    joint_payload = {
        "ward_periods": [
            {"ward_id": str(env["wa"]), "period_id": str(env["pa"])},
            {"ward_id": str(env["wb"]), "period_id": str(env["pb"])},
        ],
    }

    # Single job on W-A blocks overlapping joint job
    s1 = head_a_api.post(f"/wards/{env['wa']}/periods/{env['pa']}/solve-jobs", {})
    assert s1.status_code == 202, s1.text
    s1_id = s1.json()["id"]

    j_blocked = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", joint_payload)
    assert_problem(j_blocked, 409, "JOB_ALREADY_ACTIVE")

    # Disjoint single job on W-B succeeds concurrently
    s_disjoint = head_b_api.post(f"/wards/{env['wb']}/periods/{env['pb']}/solve-jobs", {})
    assert s_disjoint.status_code == 202, s_disjoint.text
    s_disjoint_id = s_disjoint.json()["id"]

    # Cancel both queued jobs -> locks released immediately
    assert head_a_api.post(f"/wards/{env['wa']}/solve-jobs/{s1_id}/cancel", {}).status_code == 200
    assert (
        head_b_api.post(f"/wards/{env['wb']}/solve-jobs/{s_disjoint_id}/cancel", {}).status_code
        == 200
    )

    # Joint job now succeeds and blocks single-ward jobs on both W-A and W-B
    j1 = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", joint_payload)
    assert j1.status_code == 202, j1.text
    j1_id = j1.json()["id"]

    assert_problem(
        head_a_api.post(f"/wards/{env['wa']}/periods/{env['pa']}/solve-jobs", {}),
        409,
        "JOB_ALREADY_ACTIVE",
    )
    assert_problem(
        head_b_api.post(f"/wards/{env['wb']}/periods/{env['pb']}/solve-jobs", {}),
        409,
        "JOB_ALREADY_ACTIVE",
    )

    # Cancel queued joint job -> locks released
    c1 = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs/{j1_id}/cancel", {})
    assert c1.status_code == 200, c1.text
    assert c1.json()["status"] == "cancelled"

    # Worker crash (_fail_joint) also releases locks
    j2 = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", joint_payload)
    assert j2.status_code == 202, j2.text

    def boom(_problem, _options):
        raise RuntimeError("synthetic crash")

    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db, solve_fn=boom)
        worker.run_once()
    finally:
        db.close()

    # Lock released after crash -> can start single job on W-A immediately
    s2 = head_a_api.post(f"/wards/{env['wa']}/periods/{env['pa']}/solve-jobs", {})
    assert s2.status_code == 202, s2.text


def test_joint_solve_drift_protection_and_approval_invalidation(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    env = _seed_joint_dept(owner, client, wa_staff_count=3, wb_staff_count=3, wa_need=2, wb_need=2)
    dept_api: Api = env["dept_api"]
    head_a_api: Api = env["head_a_api"]
    head_b_api: Api = env["head_b_api"]

    # Create a manual v1 on W-A and submit for approval (pending_approval)
    manual_cells = {f"SA{i:02d}": ["A"] * 7 for i in range(1, 4)}
    r_man = head_a_api.post(
        f"/wards/{env['wa']}/periods/{env['pa']}/rosters",
        {"expected_version": 0, "cells": manual_cells},
    )
    assert r_man.status_code == 201, r_man.text
    r_sub = head_a_api.post(
        f"/wards/{env['wa']}/periods/{env['pa']}/approvals/submit",
        {"expected_version": 1, "note": "送审"},
    )
    assert r_sub.status_code == 201, r_sub.text
    appr_id = r_sub.json()["id"]

    # Enqueue joint solve
    j = dept_api.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(env["wa"]), "period_id": str(env["pa"])},
                {"ward_id": str(env["wb"]), "period_id": str(env["pb"])},
            ]
        },
    )
    assert j.status_code == 202, j.text
    job_id = j.json()["id"]

    # While job is queued, W-B changes its rule_set (drifts rule_set_version)
    cur_rs = head_b_api.get(f"/wards/{env['wb']}/rule-set").json()
    upd = head_b_api.put(
        f"/wards/{env['wb']}/rule-set",
        {"expected_version": cur_rs["version"], "rules": cur_rs["rules"], "note": "drift"},
    )
    assert upd.status_code == 201, upd.text

    # Worker runs joint job
    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == uuid.UUID(job_id)
    finally:
        db.close()

    res = dept_api.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{job_id}").json()
    by_ward = {w["ward_id"]: w for w in res["wards"]}
    # W-A had no drift -> adopted=True, active approval invalidated
    assert by_ward[str(env["wa"])]["adopted"] is True
    assert by_ward[str(env["wa"])]["stale_rejected"] is False
    appr_row = owner.execute(
        "SELECT status FROM roster_approval WHERE id = %s", (uuid.UUID(appr_id),)
    ).fetchone()
    assert appr_row is not None and appr_row[0] == "invalidated"

    # W-B drifted -> saved as non-adopted candidate, head stays 0
    assert by_ward[str(env["wb"])]["adopted"] is False
    assert by_ward[str(env["wb"])]["stale_rejected"] is True
    assert by_ward[str(env["wb"])]["result_roster_version"] == 1
    pb_row = owner.execute(
        "SELECT roster_version FROM schedule_period WHERE id = %s", (env["pb"],)
    ).fetchone()
    assert pb_row is not None and pb_row[0] == 0


def test_single_ward_rotation_matrix_temporary_soft_rule(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    env = _seed_joint_dept(owner, client, wa_staff_count=4, wb_staff_count=1, wa_need=2, wb_need=1)
    head_a_api: Api = env["head_a_api"]
    before_rs = head_a_api.get(f"/wards/{env['wa']}/rule-set").json()["version"]

    r = head_a_api.post(
        f"/wards/{env['wa']}/periods/{env['pa']}/solve-jobs",
        {
            "time_limit_s": 15,
            "rotation_matrix": {"pattern": ["A", "N", "夜下", "休"], "group_mode": "stagger"},
        },
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]

    # Rule set version must NOT change (S05 AC-09)
    after_rs = head_a_api.get(f"/wards/{env['wa']}/rule-set").json()["version"]
    assert after_rs == before_rs

    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == uuid.UUID(job_id)
    finally:
        db.close()

    g = head_a_api.get(f"/wards/{env['wa']}/solve-jobs/{job_id}").json()
    assert g["status"] == "succeeded"
    assert g["result"]["status"] in ("optimal", "feasible")


def test_forged_joint_solve_scope_ghost_external_support_and_manual_save_float_out(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    env = _seed_joint_dept(owner, client, wa_staff_count=3, wb_staff_count=1, wa_need=2, wb_need=2)
    head_a_api: Api = env["head_a_api"]
    head_b_api: Api = env["head_b_api"]
    dept_api: Api = env["dept_api"]
    day0 = env["start"].isoformat()

    # 1. Forged source="joint_solve" with unauthorized cross-ward service_scope -> 403
    forged_scope = [
        {
            "staff": "SA01",
            "date": day0,
            "slot": "primary",
            "shift_code": "A",
            "source": "joint_solve",
            "service_scope": {"level": "ward", "id": str(env["wb"])},
        }
    ]
    assert_problem(
        head_a_api.post(
            f"/wards/{env['wa']}/periods/{env['pa']}/rosters/validate",
            {"base_version": 0, "assignments": forged_scope},
        ),
        403,
        "FORBIDDEN_SERVICE_SCOPE",
    )
    assert_problem(
        head_a_api.post(
            f"/wards/{env['wa']}/periods/{env['pa']}/rosters",
            {"expected_version": 0, "assignments": forged_scope},
        ),
        403,
        "FORBIDDEN_SERVICE_SCOPE",
    )

    # 2. Forged ghost external support on understaffed W-B -> 403
    ghost_ext = [
        {
            "staff": "SB01",
            "date": day0,
            "slot": "primary",
            "shift_code": "A",
            "service_scope": {"level": "ward", "id": str(env["wb"])},
        },
        {
            "staff": "GHOST-001",
            "date": day0,
            "slot": "primary",
            "shift_code": "A",
            "source": "joint_solve",
            "is_external_support": True,
            "home_ward_id": str(env["wa"]),
            "service_scope": {"level": "ward", "id": str(env["wb"])},
        },
    ]
    assert_problem(
        head_b_api.post(
            f"/wards/{env['wb']}/periods/{env['pb']}/rosters/validate",
            {"base_version": 0, "assignments": ghost_ext},
        ),
        403,
        "FORBIDDEN_EXTERNAL_SUPPORT",
    )
    assert_problem(
        head_b_api.post(
            f"/wards/{env['wb']}/periods/{env['pb']}/rosters",
            {"expected_version": 0, "assignments": ghost_ext},
        ),
        403,
        "FORBIDDEN_EXTERNAL_SUPPORT",
    )

    # 3. Genuine joint solve + manual edit on W-A must exclude SA03 float-out from W-A coverage
    grant = dept_api.post(
        f"/departments/{env['dept_id']}/support-wards",
        {
            "staff_id": env["wa_staff_ids"][2],
            "home_ward_id": str(env["wa"]),
            "support_ward_id": str(env["wb"]),
        },
    )
    assert grant.status_code == 201, grant.text
    j = dept_api.post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(env["wa"]), "period_id": str(env["pa"])},
                {"ward_id": str(env["wb"]), "period_id": str(env["pb"])},
            ]
        },
    )
    assert j.status_code == 202, j.text

    db = Database(app_dsn)
    db.open()
    try:
        Worker(db).run_once()
    finally:
        db.close()

    ver_a = head_a_api.get(f"/wards/{env['wa']}/periods/{env['pa']}/rosters/1").json()
    edited_assignments = []
    for item in ver_a["assignments"]:
        copy_item = dict(item)
        if copy_item["staff"] == "SA01" and copy_item["date"] == day0:
            copy_item["shift_code"] = "休"
        edited_assignments.append(copy_item)

    # With SA01 set to 休 and SA03 floated out to W-B, W-A only has 1 local nurse on day0 (< 2)
    saved = head_a_api.post(
        f"/wards/{env['wa']}/periods/{env['pa']}/rosters",
        {"expected_version": 1, "assignments": edited_assignments},
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["hard_violations"] >= 1
    assert saved.json()["publishable"] is False
