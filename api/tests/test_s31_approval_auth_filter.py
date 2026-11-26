"""S31 T3: five-role RBAC matrix, PC-only publish guard, approval filters, and audit trail."""

from __future__ import annotations

from typing import Any

import psycopg
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient
from wardkit import small_ward

from nsched_api import admin


def _seed_five_roles(owner: psycopg.Connection, client: TestClient, world: World) -> dict[str, Any]:
    dept_a = admin.create_department(owner, world.tenant, "D_A", "内科大科")
    dept_b = admin.create_department(owner, world.tenant, "D_B", "外科大科")
    owner.execute("UPDATE ward SET department_id = %s WHERE id = %s", (dept_a, world.ward))
    owner.execute("UPDATE ward SET department_id = %s WHERE id = %s", (dept_b, world.sibling_ward))

    specialist_id = admin.create_user(owner, world.tenant, "排班专员甲", "scheduler_specialist")
    admin.grant_org_scope(owner, world.tenant, specialist_id, "ward", world.ward, "write")
    dept_head_a_id = admin.create_user(owner, world.tenant, "内科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, world.tenant, dept_head_a_id, "department", dept_a, "write")

    dept_head_b_id = admin.create_user(owner, world.tenant, "外科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, world.tenant, dept_head_b_id, "department", dept_b, "write")

    nursing_dept_id = admin.create_user(owner, world.tenant, "护理部主任", "nursing_dept")

    return {
        "specialist": Api(client, admin.issue_token(owner, specialist_id)),
        "specialist_id": specialist_id,
        "dept_head_a": Api(client, admin.issue_token(owner, dept_head_a_id)),
        "dept_head_a_id": dept_head_a_id,
        "dept_head_b": Api(client, admin.issue_token(owner, dept_head_b_id)),
        "dept_head_b_id": dept_head_b_id,
        "nursing_dept": Api(client, admin.issue_token(owner, nursing_dept_id)),
        "nursing_dept_id": nursing_dept_id,
        "foreign": Api(client, world.foreign_token),
    }


def test_five_role_matrix_pc_guard_filters_and_audit(
    head: Api, nurse: Api, client: TestClient, owner: psycopg.Connection, world: World
) -> None:
    actors = _seed_five_roles(owner, client, world)
    specialist: Api = actors["specialist"]
    dept_head_a: Api = actors["dept_head_a"]
    dept_head_b: Api = actors["dept_head_b"]
    nursing_dept: Api = actors["nursing_dept"]
    foreign: Api = actors["foreign"]

    ward = small_ward(head, world, n_staff=4, rules=[])
    period = head.post(
        f"{ward.base}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13", "approval_required": True},
    ).json()
    base = f"{ward.base}/periods/{period['id']}"
    staff = [ward.code_of(i) for i in range(4)]
    cells = {s: ["A" if s == staff[0] else "休"] * 7 for s in staff}
    assert head.post(base + "/rosters", {"expected_version": 0, "cells": cells}).status_code == 201

    # 1) Nurse cannot submit, view period approvals, view global approvals, or see active_approval
    assert_problem(
        nurse.post(base + "/approvals/submit", {"expected_version": 1}), 403, "ROLE_FORBIDDEN"
    )
    assert_problem(nurse.get(base + "/approvals"), 403, "ROLE_FORBIDDEN")
    assert_problem(nurse.get("/approvals"), 403, "ROLE_FORBIDDEN")
    nurse_period = nurse.get(base).json()
    assert nurse_period["workflow_status"] == "draft"
    assert nurse_period["active_approval"] is None

    # 2) scheduler_specialist can submit & withdraw, but CANNOT approve/reject or publish
    sub = specialist.post(base + "/approvals/submit", {"expected_version": 1, "note": "专员送审"})
    assert sub.status_code == 201, sub.text
    a1_id = sub.json()["id"]

    # Nurse still sees workflow_status == "draft" (no side-channel leak of pending_approval)
    assert nurse.get(base).json()["workflow_status"] == "draft"
    assert nurse.get(base).json()["active_approval"] is None

    assert_problem(
        specialist.post(f"{base}/approvals/{a1_id}/approve", {"expected_version": 1}),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        head.post(f"{base}/approvals/{a1_id}/approve", {"expected_version": 1}),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        dept_head_b.post(f"{base}/approvals/{a1_id}/approve", {"expected_version": 1}),
        403,
        "WARD_FORBIDDEN",
    )
    assert_problem(
        foreign.post(f"{base}/approvals/{a1_id}/approve", {"expected_version": 1}),
        403,
        "WARD_FORBIDDEN",
    )

    # Withdraw by specialist succeeds
    assert (
        specialist.post(f"{base}/approvals/{a1_id}/withdraw", {"expected_version": 1}).status_code
        == 200
    )

    # Re-submit by head_nurse -> approve by dept_head_a
    a2 = head.post(base + "/approvals/submit", {"expected_version": 1}).json()
    appr = dept_head_a.post(
        f"{base}/approvals/{a2['id']}/approve",
        {"expected_version": 1, "note": "内科大科审批通过"},
    )
    assert appr.status_code == 200, appr.text

    # 3) scheduler_specialist CANNOT publish
    assert_problem(
        specialist.post(base + "/publish", {"expected_version": 1}),
        403,
        "ROLE_FORBIDDEN",
    )

    # 4) Mobile / miniprogram channel header blocked on publish
    for channel in ("mobile", "miniprogram"):
        headers = head.headers() | {"X-Client-Channel": channel}
        resp = client.post(
            "/api/v1" + base + "/publish",
            json={"expected_version": 1},
            headers=headers,
        )
        assert_problem(resp, 403, "PUBLISH_PC_ONLY")

    # 5) PC publish succeeds for head_nurse
    pub_resp = client.post(
        "/api/v1" + base + "/publish",
        json={"expected_version": 1},
        headers=head.headers() | {"X-Client-Channel": "pc"},
    )
    assert pub_resp.status_code == 200, pub_resp.text

    # 6) Nurse now sees published status
    assert nurse.get(base).json()["workflow_status"] == "published"

    # 7) Multi-filter GET /approvals & ward scoping
    all_nd = nursing_dept.get("/approvals").json()
    assert len(all_nd) == 2

    only_approved = nursing_dept.get(
        f"/approvals?status=approved&ward_id={world.ward}&period_id={period['id']}"
        f"&decided_by={actors['dept_head_a_id']}&submitted_by={world.head_nurse}"
    ).json()
    assert len(only_approved) == 1
    assert only_approved[0]["id"] == a2["id"]
    assert only_approved[0]["decided_by_name"] == "内科护士长"

    # dept_head_b has no access to world.ward -> sees 0 approvals
    assert dept_head_b.get("/approvals").json() == []
    # foreign tenant sees 0 approvals
    assert foreign.get("/approvals").json() == []

    # 8) Audit events recorded for every action
    actions = {
        r[0]
        for r in owner.execute(
            "SELECT action FROM audit_event WHERE tenant_id = %s AND ward_id = %s",
            (world.tenant, world.ward),
        ).fetchall()
    }
    assert {
        "roster.approval.submit",
        "roster.approval.withdraw",
        "roster.approval.approve",
        "roster.publish",
    } <= actions
