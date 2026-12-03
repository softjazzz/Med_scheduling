"""S43 comprehensive backend acceptance tests covering AC-01..AC-09.

Tests:
- Migration 0033 <-> 0032 clean & stateful downgrade guards + upgrade_preflight
- Pre-auth identity table 0-write invariant + nurse anti-tamper RLS/triggers
- Cap 5: scrypt password login, 5-fail/15m lockout, logout, change-password, role-scoped credentials
- Cap 1: nurse self-service leave requests, validated attachments, embargo/min-on-duty, H5 approve
- Cap 2: nurse masked swap-candidates (pregnancy/cross-ward safe), peer consent & auto-approve
- Cap 3: H5 manager approvals & strict 403 PUBLISH_PC_ONLY enforcement
- Cap 6: two-level cross-ward support requests & strict monotonic governance + upper-rule lock
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import psycopg
import pytest
from alembic import command
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError

from nsched_api import admin, migrate, upgrade_preflight
from nsched_api.db import connect_dicts
from nsched_api.ids import uuid7
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
PDF_BYTES = b"%PDF-1.4\n%synthetic\n%%EOF\n"


def _seed_shift_types(api: Api, ward_id: uuid.UUID) -> None:
    shifts = [
        {
            "code": "A",
            "display_name": "白班",
            "color": "#4096ff",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "P",
            "display_name": "小夜班",
            "color": "#fa8c16",
            "state": "work",
            "segments": [{"start": "16:00", "end": "23:59"}],
            "paid_minutes": 480,
            "tags": ["evening"],
        },
        {
            "code": "N",
            "display_name": "大夜班",
            "color": "#722ed1",
            "state": "work",
            "segments": [{"start": "00:00", "end": "08:00"}],
            "paid_minutes": 480,
            "tags": ["night"],
            "is_night": True,
        },
        {
            "code": "OFF",
            "display_name": "休",
            "color": "#e8e8e8",
            "state": "rest",
            "tags": ["off"],
        },
    ]
    for sh in shifts:
        r = api.post(f"/wards/{ward_id}/shift-types", sh)
        assert r.status_code == 201, r.text


def _seed_staff(api: Api, ward_id: uuid.UUID, *, count: int = 4) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for i in range(count):
        r = api.post(
            f"/wards/{ward_id}/staff",
            {
                "employee_no": f"S43E{i + 1:03d}",
                "name": f"S43护士{i + 1:02d}",
                "labels": ["N3" if i < 2 else "N2"],
                "mentor_qualified": i < 2,
                "target_minutes": 2400,
            },
        )
        assert r.status_code == 201, r.text
        rows.append(r.json())
    return rows


def _setup_published_ward(
    client: TestClient,
    owner: psycopg.Connection,
    world: World,
    head: Api,
    *,
    num_staff: int = 4,
    start: date = date(2027, 5, 3),
    with_hard_night_rule: bool = False,
) -> dict[str, Any]:
    _seed_shift_types(head, world.ward)
    staff_rows = _seed_staff(head, world.ward, count=num_staff)
    if with_hard_night_rule:
        rules = [
            {
                "rule": {
                    "id": "s43-no-a-after-n",
                    "template": "T05",
                    "priority": "hard",
                    "business_label": "大夜班次日不上白班",
                    "params": {
                        "kind": "forbid",
                        "from_shifts": {"codes": ["N"]},
                        "to_shifts": {"codes": ["A"]},
                    },
                },
                "meta": {"source_level": "ward", "reason": "测试夜班次日禁白班"},
            }
        ]
        r_rs = head.put(
            f"/wards/{world.ward}/rule-set",
            {"expected_version": 0, "rules": rules, "note": "s43 test rules"},
        )
        assert r_rs.status_code == 201, r_rs.text

    end = start + timedelta(days=6)
    p_resp = head.post(
        f"/wards/{world.ward}/periods",
        {"start_date": start.isoformat(), "end_date": end.isoformat()},
    )
    assert p_resp.status_code == 201, p_resp.text
    period_id = p_resp.json()["id"]

    # Create a clean 7-day draft roster and publish it
    codes = [s["code"] for s in staff_rows]
    cells: dict[str, list[str]] = {}
    for idx, code in enumerate(codes):
        if idx == 0:
            cells[code] = ["A", "A", "A", "A", "A", "OFF", "OFF"]
        elif idx == 1:
            cells[code] = ["P", "P", "P", "P", "P", "OFF", "OFF"]
        elif idx == 2:
            cells[code] = ["N", "OFF", "N", "OFF", "A", "A", "A"]
        else:
            cells[code] = ["OFF", "A", "P", "A", "P", "P", "P"]

    save_r = head.post(
        f"/wards/{world.ward}/periods/{period_id}/rosters",
        {"expected_version": 0, "cells": cells, "note": "initial"},
    )
    assert save_r.status_code == 201, save_r.text
    pub_r = head.post(
        f"/wards/{world.ward}/periods/{period_id}/publish",
        {"expected_version": 1, "note": "initial publish"},
    )
    assert pub_r.status_code == 200, pub_r.text

    # Bind nurses for staff[0], staff[1], staff[2]
    nurses: list[tuple[uuid.UUID, str, Api]] = []
    for idx in range(min(3, len(staff_rows))):
        sid = uuid.UUID(staff_rows[idx]["id"])
        uid = admin.create_user(
            owner,
            world.tenant,
            f"绑定护士{idx + 1}",
            "nurse",
            [world.ward],
            staff_id=sid,
            employee_no=staff_rows[idx]["employee_no"],
        )
        tok = admin.issue_token(owner, uid)
        nurses.append((uid, tok, Api(client, tok)))

    return {
        "period_id": period_id,
        "start": start,
        "end": end,
        "staff": staff_rows,
        "nurses": nurses,
    }


# ---------------------------------------------------------------------------
# 1. Migration 0033 <-> 0032, upgrade_preflight, and RLS/security invariants
# ---------------------------------------------------------------------------


def test_0033_clean_downgrade_and_stateful_refusal(cluster: LocalCluster) -> None:
    dbname = f"s43_mig_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "head")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0033",)
            assert conn.execute("SELECT to_regclass('public.leave_request')").fetchone() == (
                "leave_request",
            )
            assert conn.execute("SELECT to_regclass('public.support_ward_request')").fetchone() == (
                "support_ward_request",
            )

        # Clean downgrade 0033 -> 0032 -> 0033
        with connect_dicts(owner_dsn) as dconn:
            pf_ok = upgrade_preflight.check_downgrade_preflight(dconn, "0032")
            assert pf_ok["can_downgrade"] is True, pf_ok
            assert pf_ok["current_revision"] == "0033"

        command.downgrade(migrate.config(owner_url), "0032")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0032",)
            assert conn.execute("SELECT to_regclass('public.leave_request')").fetchone() == (None,)
            assert conn.execute("SELECT to_regclass('public.support_ward_request')").fetchone() == (
                None,
            )

        migrate.upgrade(owner_url, "head")

        # Seed S43 data and verify BOTH preflight and 0033.downgrade refuse
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "S43降级医院")
            w = admin.create_ward(conn, t, "W1", "一区")
            u = admin.create_user(conn, t, "护士长", "head_nurse", [w], username="s43_dg_user")
            assert u
            conn.execute("UPDATE ward SET swap_auto_approve_enabled = true WHERE id = %s", (w,))

        with connect_dicts(owner_dsn) as dconn:
            pf_blk = upgrade_preflight.check_downgrade_preflight(dconn, "0032")
            assert pf_blk["can_downgrade"] is False
            assert "DOWNGRADE_0033_S43_DATA_EXISTS" in pf_blk["blockers"]

        with pytest.raises(DBAPIError, match="Cannot downgrade 0033->0032 while S43 data exists"):
            command.downgrade(migrate.config(owner_url), "0032")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0033",)
    finally:
        cluster.drop_database(dbname)


def test_0033_pre_auth_zero_write_and_nurse_anti_tamper_triggers(
    owner: psycopg.Connection,
    app_dsn: str,
    world: World,
) -> None:
    # 1. Verify nsched_app retains 0 write privileges on pre-auth tables
    for tbl in ("tenant", "app_user", "user_ward", "api_token"):
        for priv in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            row = owner.execute(
                "SELECT has_table_privilege(%s, %s, %s)", (APP_ROLE, f"public.{tbl}", priv)
            ).fetchone()
            assert row == (False,), f"{APP_ROLE} gained {priv} on {tbl}"

    # 2. Verify nurse anti-tamper triggers on leave_request & schedule_change_request
    sid = uuid7()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S01', 'E01', '护士甲')",
        (sid, world.tenant, world.ward),
    )
    sid2 = uuid7()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S02', 'E02', '护士乙')",
        (sid2, world.tenant, world.ward),
    )
    nurse_uid = admin.create_user(
        owner, world.tenant, "护士甲", "nurse", [world.ward], staff_id=sid
    )
    pid = uuid7()
    owner.execute(
        "INSERT INTO schedule_period "
        "(id, tenant_id, ward_id, start_date, end_date, roster_version) "
        "VALUES (%s, %s, %s, '2027-05-03', '2027-05-09', 1)",
        (pid, world.tenant, world.ward),
    )
    lr_id = uuid7()
    owner.execute(
        "INSERT INTO leave_request (id, tenant_id, ward_id, period_id, staff_id, leave_type, "
        "start_date, end_date, status, submitted_by) "
        "VALUES (%s, %s, %s, %s, %s, 'annual', '2027-05-04', '2027-05-04', 'pending_approval', %s)",
        (lr_id, world.tenant, world.ward, pid, sid, nurse_uid),
    )
    cr_id = uuid7()
    owner.execute(
        "INSERT INTO schedule_change_request (id, tenant_id, ward_id, period_id, request_type, "
        "requester_staff_id, target_staff_id, target_date, base_roster_version, status, "
        "submitted_by) "
        "VALUES (%s, %s, %s, %s, 'shift_swap', %s, %s, '2027-05-04', 1, 'pending_peer', %s)",
        (cr_id, world.tenant, world.ward, pid, sid, sid2, nurse_uid),
    )

    with psycopg.connect(app_dsn) as conn:
        conn.execute(
            "SELECT set_config('app.tenant_id', %s, true), "
            "set_config('app.read_ward_ids', %s, true), "
            "set_config('app.actor_role', 'nurse', true), "
            "set_config('app.actor_user_id', %s, true), "
            "set_config('app.actor_staff_id', %s, true)",
            (str(world.tenant), str(world.ward), str(nurse_uid), str(sid)),
        )
        # Attempt to tamper end_date during withdraw -> blocked by trigger
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "UPDATE leave_request SET status = 'withdrawn', end_date = '2027-05-05', "
                "version = version + 1 WHERE id = %s",
                (lr_id,),
            )
        conn.rollback()

        conn.execute(
            "SELECT set_config('app.tenant_id', %s, true), "
            "set_config('app.read_ward_ids', %s, true), "
            "set_config('app.actor_role', 'nurse', true), "
            "set_config('app.actor_user_id', %s, true), "
            "set_config('app.actor_staff_id', %s, true)",
            (str(world.tenant), str(world.ward), str(nurse_uid), str(sid)),
        )
        # Attempt to forge approved on change_request -> blocked by trigger/RLS
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "UPDATE schedule_change_request SET status = 'approved', auto_approved = true, "
                "version = version + 1 WHERE id = %s",
                (cr_id,),
            )
        conn.rollback()


# ---------------------------------------------------------------------------
# 2. Cap 5: Password Auth, Lockout, Logout, Change Password, Role Credentials
# ---------------------------------------------------------------------------


def test_cap5_password_login_lockout_logout_and_change_password(
    client: TestClient,
    owner: psycopg.Connection,
    world: World,
) -> None:
    admin.set_user_credentials(
        owner, world.head_nurse, username="HeadUser01", password="InitPass123"
    )
    unset_uid = admin.create_user(owner, world.tenant, "未设密护士", "nurse", [world.ward])
    assert unset_uid

    # Uniform 401 on unknown user & wrong password
    assert_problem(
        client.post(
            "/api/v1/auth/login", json={"username": "no_such_user", "password": "InitPass123"}
        ),
        401,
        "INVALID_CREDENTIALS",
    )

    # 4 failures -> 401; 5th failure -> 429 ACCOUNT_LOCKED
    for i in range(4):
        assert_problem(
            client.post(
                "/api/v1/auth/login", json={"username": "headuser01", "password": f"Wrong{i}99"}
            ),
            401,
            "INVALID_CREDENTIALS",
        )
    lock_err = assert_problem(
        client.post("/api/v1/auth/login", json={"username": "headuser01", "password": "Wrong499"}),
        429,
        "ACCOUNT_LOCKED",
    )
    assert lock_err["locked_until"]

    # Even correct password is blocked while locked
    assert_problem(
        client.post(
            "/api/v1/auth/login", json={"username": "HeadUser01", "password": "InitPass123"}
        ),
        429,
        "ACCOUNT_LOCKED",
    )

    # Admin reset unlocks and allows case-insensitive username login
    admin.set_user_credentials(owner, world.head_nurse, password="ResetPass123")
    login_r = client.post(
        "/api/v1/auth/login", json={"username": "headuser01", "password": "ResetPass123"}
    )
    assert login_r.status_code == 200, login_r.text
    login_data = login_r.json()
    assert login_data["token"].startswith("nst_")
    assert login_data["user"]["username"] == "HeadUser01"
    assert login_data["role"] == "head_nurse"

    session_api = Api(client, login_data["token"])
    me_r = session_api.get("/me")
    assert me_r.status_code == 200
    assert me_r.json()["user"]["username"] == "HeadUser01"

    # Change password: weak rejected, wrong current rejected, valid succeeds
    assert_problem(
        session_api.post(
            "/auth/change-password",
            {"current_password": "ResetPass123", "new_password": "short"},
        ),
        422,
        "WEAK_PASSWORD",
    )
    assert_problem(
        session_api.post(
            "/auth/change-password",
            {"current_password": "WrongCurrent1", "new_password": "NewStrong99"},
        ),
        401,
        "INVALID_CREDENTIALS",
    )
    ch_r = session_api.post(
        "/auth/change-password",
        {"current_password": "ResetPass123", "new_password": "NewStrong99"},
    )
    assert ch_r.status_code == 200, ch_r.text
    assert ch_r.json() == {"changed": True}

    # Verify audit event stores zero plaintext password
    audits = owner.execute(
        "SELECT detail::text FROM audit_event WHERE action = 'auth.change_password'"
    ).fetchall()
    assert len(audits) == 1
    assert "NewStrong99" not in audits[0][0]
    assert "ResetPass123" not in audits[0][0]

    # Old password rejected, new password succeeds
    assert_problem(
        client.post(
            "/api/v1/auth/login", json={"username": "headuser01", "password": "ResetPass123"}
        ),
        401,
        "INVALID_CREDENTIALS",
    )
    assert (
        client.post(
            "/api/v1/auth/login", json={"username": "headuser01", "password": "NewStrong99"}
        ).status_code
        == 200
    )

    # Logout revokes token
    lo_r = session_api.post("/auth/logout", key=None)
    assert lo_r.status_code == 200
    assert lo_r.json() == {"revoked": True}
    assert_problem(session_api.get("/me"), 401, "UNAUTHENTICATED")


def test_cap5_admin_users_and_role_scoped_credentials(
    client: TestClient,
    owner: psycopg.Connection,
    world: World,
    head: Api,
    nurse: Api,
) -> None:
    dept = admin.create_department(owner, world.tenant, "D_AUTH", "认证大科")
    owner.execute("UPDATE ward SET department_id = %s WHERE id = %s", (dept, world.ward))
    dept_head_uid = admin.create_user(owner, world.tenant, "科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, world.tenant, dept_head_uid, "department", dept, "write")
    dept_head = Api(client, admin.issue_token(owner, dept_head_uid))

    nd_uid = admin.create_user(owner, world.tenant, "护理部", "nursing_dept")
    admin.grant_org_scope(owner, world.tenant, nd_uid, "tenant", world.tenant, "write")
    nursing = Api(client, admin.issue_token(owner, nd_uid))

    spec_uid = admin.create_user(
        owner, world.tenant, "排班专员", "scheduler_specialist", [world.ward]
    )
    spec = Api(client, admin.issue_token(owner, spec_uid))

    own_nurse_uid = admin.create_user(owner, world.tenant, "本区护士", "nurse", [world.ward])
    sib_nurse_uid = admin.create_user(
        owner, world.tenant, "外区护士", "nurse", [world.sibling_ward]
    )

    # Non-managers rejected
    for non_mgr in (nurse, spec):
        assert_problem(non_mgr.get("/admin/users"), 403, "ROLE_FORBIDDEN")
        assert_problem(
            non_mgr.post(
                f"/admin/users/{own_nurse_uid}/credentials",
                {"username": "try_set_1", "password": "ValidPass123"},
            ),
            403,
            "ROLE_FORBIDDEN",
        )

    # head_nurse sees only own-ward nurses & can set own-ward nurse credentials
    hn_list = head.get("/admin/users")
    assert hn_list.status_code == 200
    hn_ids = {u["id"] for u in hn_list.json()}
    assert str(own_nurse_uid) in hn_ids
    assert str(sib_nurse_uid) not in hn_ids
    assert str(world.head_nurse) not in hn_ids

    r_ok = head.post(
        f"/admin/users/{own_nurse_uid}/credentials",
        {"username": "nurse_own_01", "password": "NursePass123"},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["username"] == "nurse_own_01"
    assert r_ok.json()["has_password"] is True

    # head_nurse cannot set sibling-ward nurse (403) or specialist (403)
    assert_problem(
        head.post(
            f"/admin/users/{sib_nurse_uid}/credentials",
            {"username": "nurse_sib_01", "password": "NursePass123"},
        ),
        403,
        "WARD_FORBIDDEN",
    )
    assert_problem(
        head.post(
            f"/admin/users/{spec_uid}/credentials",
            {"username": "spec_user_01", "password": "SpecPass123"},
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # dept_head_nurse can set head_nurse & specialist in dept, cannot set nursing_dept
    assert (
        dept_head.post(
            f"/admin/users/{world.head_nurse}/credentials",
            {"username": "hn_dept_01", "password": "HeadPass123"},
        ).status_code
        == 200
    )
    assert_problem(
        dept_head.post(
            f"/admin/users/{nd_uid}/credentials",
            {"username": "nd_try_01", "password": "AdminPass123"},
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # Duplicate username (case-insensitive) -> 409 USERNAME_TAKEN
    assert_problem(
        nursing.post(
            f"/admin/users/{sib_nurse_uid}/credentials",
            {"username": "NURSE_OWN_01", "password": "NursePass123"},
        ),
        409,
        "USERNAME_TAKEN",
    )

    # nursing_dept can set sibling-ward nurse & login works
    assert (
        nursing.post(
            f"/admin/users/{sib_nurse_uid}/credentials",
            {"username": "nurse_sib_01", "password": "NursePass123"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/auth/login", json={"username": "nurse_sib_01", "password": "NursePass123"}
        ).status_code
        == 200
    )


# ---------------------------------------------------------------------------
# 3. Cap 1: Nurse Self-Service Leave Requests, Attachments & H5 Approval
# ---------------------------------------------------------------------------


def test_cap1_leave_request_attachments_coverage_privacy_and_h5(
    client: TestClient,
    owner: psycopg.Connection,
    world: World,
    head: Api,
    nurse: Api,
) -> None:
    env = _setup_published_ward(client, owner, world, head, num_staff=4)
    pid = env["period_id"]
    start: date = env["start"]
    n1_uid, n1_tok, n1_api = env["nurses"][0]
    _n2_uid, _n2_tok, n2_api = env["nurses"][1]
    assert n1_uid

    spec_uid = admin.create_user(owner, world.tenant, "专员", "scheduler_specialist", [world.ward])
    admin.grant_org_scope(owner, world.tenant, spec_uid, "ward", world.ward, "write")
    spec_api = Api(client, admin.issue_token(owner, spec_uid))
    foreign_api = Api(client, world.foreign_token)

    # Unbound nurse -> 403 STAFF_BINDING_REQUIRED
    assert_problem(
        nurse.post(
            f"/wards/{world.ward}/periods/{pid}/leave-requests",
            {
                "leave_type": "annual",
                "start_date": start.isoformat(),
                "end_date": start.isoformat(),
            },
        ),
        403,
        "STAFF_BINDING_REQUIRED",
    )

    # Submitting for another staff_id -> 403 FORBIDDEN
    assert_problem(
        n1_api.post(
            f"/wards/{world.ward}/periods/{pid}/leave-requests",
            {
                "staff_id": env["staff"][1]["id"],
                "leave_type": "annual",
                "start_date": start.isoformat(),
                "end_date": start.isoformat(),
            },
        ),
        403,
        "FORBIDDEN",
    )

    # Invalid attachment magic / MIME / >2MiB
    assert_problem(
        client.post(
            f"/api/v1/wards/{world.ward}/periods/{pid}/leave-requests",
            headers=n1_api.headers(),
            data={
                "leave_type": "sick",
                "start_date": start.isoformat(),
                "end_date": start.isoformat(),
            },
            files={"attachment": ("fake.png", b"NOT_A_PNG", "image/png")},
        ),
        422,
        "INVALID_ATTACHMENT_TYPE",
    )
    assert_problem(
        client.post(
            f"/api/v1/wards/{world.ward}/periods/{pid}/leave-requests",
            headers=n1_api.headers(),
            data={
                "leave_type": "sick",
                "start_date": start.isoformat(),
                "end_date": start.isoformat(),
            },
            files={"attachment": ("evil.html", b"<html></html>", "text/html")},
        ),
        422,
        "INVALID_ATTACHMENT_TYPE",
    )
    assert_problem(
        client.post(
            f"/api/v1/wards/{world.ward}/periods/{pid}/leave-requests",
            headers=n1_api.headers(),
            data={
                "leave_type": "sick",
                "start_date": start.isoformat(),
                "end_date": start.isoformat(),
            },
            files={
                "attachment": (
                    "huge.pdf",
                    PDF_BYTES + b"0" * (2 * 1024 * 1024 + 10),
                    "application/pdf",
                )
            },
        ),
        413,
        "ATTACHMENT_TOO_LARGE",
    )

    # Valid multipart PNG upload -> 201 pending_approval, NOT in period_request
    day1 = (start + timedelta(days=1)).isoformat()
    r_create = client.post(
        f"/api/v1/wards/{world.ward}/periods/{pid}/leave-requests",
        headers=n1_api.headers(),
        data={
            "leave_type": "sick",
            "start_date": day1,
            "end_date": day1,
            "note": "门诊复查",
        },
        files={"attachment": ("../../clinic_note.png", PNG_BYTES, "image/png")},
    )
    assert r_create.status_code == 201, r_create.text
    lr = r_create.json()
    assert lr["status"] == "pending_approval"
    assert lr["has_attachment"] is True
    assert lr["attachment_filename"] == "clinic_note.png"
    assert lr["attachment_content_type"] == "image/png"
    assert lr["period_request_id"] is None

    # Must NOT be in period_request yet
    pr_before = head.get(f"/wards/{world.ward}/periods/{pid}/requests").json()
    assert [p for p in pr_before if p["kind"] == "leave"] == []

    # Privacy isolation on list & attachment download
    assert n2_api.get(f"/wards/{world.ward}/periods/{pid}/leave-requests").json() == []
    assert (
        n2_api.get(
            f"/wards/{world.ward}/periods/{pid}/leave-requests/{lr['id']}/attachment"
        ).status_code
        == 404
    )
    assert_problem(
        spec_api.get(f"/wards/{world.ward}/periods/{pid}/leave-requests/{lr['id']}/attachment"),
        403,
        "ROLE_FORBIDDEN",
    )
    assert (
        foreign_api.get(
            f"/wards/{world.ward}/periods/{pid}/leave-requests/{lr['id']}/attachment"
        ).status_code
        == 403
    )

    # Self & head_nurse can download with nosniff + attachment Content-Disposition
    for dl_api in (n1_api, head):
        dl = dl_api.get(f"/wards/{world.ward}/periods/{pid}/leave-requests/{lr['id']}/attachment")
        assert dl.status_code == 200
        assert dl.content == PNG_BYTES
        assert dl.headers["x-content-type-options"] == "nosniff"
        assert dl.headers["content-disposition"].startswith("attachment;")

    # Add embargo covering day1 -> approve blocked (422 LEAVE_EMBARGO_BLOCKED) and stays pending
    emb_r = head.post(
        f"/wards/{world.ward}/leave-coverage-rules",
        {
            "rule_kind": "embargo",
            "name": "演练禁休期",
            "start_date": day1,
            "end_date": day1,
        },
    )
    assert emb_r.status_code == 201, emb_r.text
    emb_id = emb_r.json()["id"]
    assert_problem(
        head.post(
            f"/wards/{world.ward}/periods/{pid}/leave-requests/{lr['id']}/approve",
            {"expected_version": 1, "note": "尝试批准"},
        ),
        422,
        "LEAVE_EMBARGO_BLOCKED",
    )
    # Deactivate embargo, test H5 approve succeeds!
    assert (
        head.patch(
            f"/wards/{world.ward}/leave-coverage-rules/{emb_id}",
            {"expected_version": 1, "active": False},
        ).status_code
        == 200
    )
    # scheduler_specialist cannot approve
    assert_problem(
        spec_api.post(
            f"/wards/{world.ward}/periods/{pid}/leave-requests/{lr['id']}/approve",
            {"expected_version": 1},
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    h5_headers = head.headers() | {"X-Client-Channel": "h5"}
    app_r = client.post(
        f"/api/v1/wards/{world.ward}/periods/{pid}/leave-requests/{lr['id']}/approve",
        headers=h5_headers,
        json={"expected_version": 1, "note": "移动端已核准"},
    )
    assert app_r.status_code == 200, app_r.text
    approved = app_r.json()
    assert approved["status"] == "approved"
    assert approved["period_request_id"] is not None

    # period_request now contains the approved leave & requests_version bumped
    pr_after = head.get(f"/wards/{world.ward}/periods/{pid}/requests").json()
    assert any(p["id"] == approved["period_request_id"] and p["kind"] == "leave" for p in pr_after)
    assert head.get(f"/wards/{world.ward}/periods/{pid}").json()["requests_version"] >= 1

    # BCC notification received by n1
    notifs = n1_api.get("/notifications").json()["items"]
    assert any(n["event_type"] == "leave_request_approved" for n in notifs)

    # Nurse withdraw flow & H5 reject flow
    day2 = (start + timedelta(days=2)).isoformat()
    r_w = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/leave-requests",
        {"leave_type": "annual", "start_date": day2, "end_date": day2},
    )
    assert r_w.status_code == 201
    w_id = r_w.json()["id"]
    wd = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/leave-requests/{w_id}/withdraw",
        {"expected_version": 1},
    )
    assert wd.status_code == 200 and wd.json()["status"] == "withdrawn"
    assert_problem(
        n1_api.post(
            f"/wards/{world.ward}/periods/{pid}/leave-requests/{w_id}/withdraw",
            {"expected_version": 2},
        ),
        409,
        "REQUEST_STATE_CONFLICT",
    )

    r_rej_src = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/leave-requests",
        {"leave_type": "personal", "start_date": day2, "end_date": day2},
    )
    assert r_rej_src.status_code == 201
    rej_id = r_rej_src.json()["id"]
    assert_problem(
        head.post(
            f"/wards/{world.ward}/periods/{pid}/leave-requests/{rej_id}/reject",
            {"expected_version": 1, "note": "   "},
        ),
        422,
        "VALIDATION_FAILED",
    )
    rej_r = client.post(
        f"/api/v1/wards/{world.ward}/periods/{pid}/leave-requests/{rej_id}/reject",
        headers=head.headers() | {"X-Client-Channel": "h5"},
        json={"expected_version": 1, "note": "当日人员紧张"},
    )
    assert rej_r.status_code == 200 and rej_r.json()["status"] == "rejected"
    assert any(
        n["event_type"] == "leave_request_rejected"
        for n in n1_api.get("/notifications").json()["items"]
    )

    # Legacy direct endpoint still forbids nurse kind='leave' and allows head_nurse
    assert_problem(
        n1_api.post(
            f"/wards/{world.ward}/periods/{pid}/requests",
            {"kind": "leave", "start_date": day2, "end_date": day2},
        ),
        403,
        "FORBIDDEN",
    )
    assert (
        head.post(
            f"/wards/{world.ward}/periods/{pid}/requests",
            {
                "staff_id": env["staff"][2]["id"],
                "kind": "leave",
                "start_date": day2,
                "end_date": day2,
            },
        ).status_code
        == 201
    )


# ---------------------------------------------------------------------------
# 4. Cap 2 & Cap 3: Swap Candidates, Peer Consent, Auto-Approve & H5 Guards
# ---------------------------------------------------------------------------


def test_cap2_and_cap3_swap_loop_auto_approve_fallback_and_h5_guards(
    client: TestClient,
    owner: psycopg.Connection,
    world: World,
    head: Api,
) -> None:
    env = _setup_published_ward(client, owner, world, head, num_staff=4, with_hard_night_rule=True)
    pid = env["period_id"]
    start: date = env["start"]
    _n1_uid, _n1_tok, n1_api = env["nurses"][0]
    _n2_uid, _n2_tok, n2_api = env["nurses"][1]
    _n3_uid, _n3_tok, n3_api = env["nurses"][2]

    # 1. Nurse masked swap-candidates on published period
    sc_r = n1_api.get(
        f"/wards/{world.ward}/periods/{pid}/swap-candidates",
        params={"date": start.isoformat()},
    )
    assert sc_r.status_code == 200, sc_r.text
    sc_body = sc_r.json()
    assert sc_body["staff"] == env["staff"][0]["code"]
    assert sc_body["my_shift"] == "A"
    assert len(sc_body["candidates"]) >= 1
    first_cand = sc_body["candidates"][0]
    assert {"staff", "staff_id", "staff_name", "their_shift", "my_shift"} <= set(first_cand)
    assert (
        "labels" not in first_cand and "employee_no" not in first_cand and "phone" not in first_cand
    )

    # Nurse querying another staff code -> 403 FORBIDDEN
    assert_problem(
        n1_api.get(
            f"/wards/{world.ward}/periods/{pid}/swap-candidates",
            params={"date": start.isoformat(), "staff": env["staff"][1]["code"]},
        ),
        403,
        "FORBIDDEN",
    )

    # 2. Backward-compat: require_peer_consent omitted -> pending directly
    legacy_r = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests",
        {
            "request_type": "shift_swap",
            "target_staff_id": env["staff"][1]["id"],
            "target_date": start.isoformat(),
        },
    )
    assert legacy_r.status_code == 201 and legacy_r.json()["status"] == "pending"
    assert (
        n1_api.post(
            f"/wards/{world.ward}/periods/{pid}/change-requests/{legacy_r.json()['id']}/withdraw",
            {"expected_version": 1},
        ).status_code
        == 200
    )

    # 3. Peer consent flow: pending_peer -> peer_declined
    swap_dec = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests",
        {
            "request_type": "shift_swap",
            "target_staff_id": env["staff"][1]["id"],
            "target_date": start.isoformat(),
            "require_peer_consent": True,
            "note": "想换早班",
        },
    )
    assert swap_dec.status_code == 201, swap_dec.text
    sd = swap_dec.json()
    assert sd["status"] == "pending_peer"
    assert any(
        n["event_type"] == "swap_peer_requested"
        for n in n2_api.get("/notifications").json()["items"]
    )

    # Manager cannot approve while pending_peer -> 409 PEER_CONSENT_REQUIRED
    assert_problem(
        head.post(
            f"/wards/{world.ward}/periods/{pid}/change-requests/{sd['id']}/approve",
            {"expected_version": 1},
        ),
        409,
        "PEER_CONSENT_REQUIRED",
    )
    # Non-target nurse cannot peer-decline
    assert (
        n3_api.post(
            f"/wards/{world.ward}/periods/{pid}/change-requests/{sd['id']}/peer-decline",
            {"expected_version": 1, "note": "冒充"},
        ).status_code
        == 404
    )
    # Target declines -> peer_declined + BCC
    dec_r = n2_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests/{sd['id']}/peer-decline",
        {"expected_version": 1, "note": "那天有安排"},
    )
    assert dec_r.status_code == 200 and dec_r.json()["status"] == "peer_declined"
    assert any(
        n["event_type"] == "swap_peer_declined"
        for n in n1_api.get("/notifications").json()["items"]
    )

    # 4. Manual mode (swap_auto_approve_enabled=False): peer-accept -> pending
    swap_man = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests",
        {
            "request_type": "shift_swap",
            "target_staff_id": env["staff"][1]["id"],
            "target_date": start.isoformat(),
            "require_peer_consent": True,
        },
    ).json()
    acc_man = n2_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests/{swap_man['id']}/peer-accept",
        {"expected_version": 1, "note": "同意换班"},
    )
    assert acc_man.status_code == 200, acc_man.text
    assert acc_man.json()["status"] == "pending"
    assert acc_man.json()["auto_approved"] is False

    # Cap 3 H5 guard: approving published roster-mutating change on H5 -> 403 PUBLISH_PC_ONLY
    assert_problem(
        client.post(
            f"/api/v1/wards/{world.ward}/periods/{pid}/change-requests/{swap_man['id']}/approve",
            headers=head.headers() | {"X-Client-Channel": "h5"},
            json={"expected_version": 2},
        ),
        403,
        "PUBLISH_PC_ONLY",
    )
    # H5 reject on published change request is ALLOWED
    assert (
        client.post(
            f"/api/v1/wards/{world.ward}/periods/{pid}/change-requests/{swap_man['id']}/reject",
            headers=head.headers() | {"X-Client-Channel": "h5"},
            json={"expected_version": 2, "note": "移动端驳回"},
        ).status_code
        == 200
    )
    # H5 publish -> 403 PUBLISH_PC_ONLY
    assert_problem(
        client.post(
            f"/api/v1/wards/{world.ward}/periods/{pid}/publish",
            headers=head.headers() | {"X-Client-Channel": "h5"},
            json={"expected_version": 1},
        ),
        403,
        "PUBLISH_PC_ONLY",
    )

    # 5. Enable ward swap_auto_approve_enabled=True
    ward_cur = head.get(f"/wards/{world.ward}").json()
    assert ward_cur["swap_auto_approve_enabled"] is False
    assert_problem(
        n1_api.patch(
            f"/wards/{world.ward}/swap-settings",
            {"swap_auto_approve_enabled": True, "expected_version": ward_cur["config_version"]},
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    ws_r = head.patch(
        f"/wards/{world.ward}/swap-settings",
        {"swap_auto_approve_enabled": True, "expected_version": ward_cur["config_version"]},
    )
    assert ws_r.status_code == 200 and ws_r.json()["swap_auto_approve_enabled"] is True

    # 6. Clean auto-approve on H5: staff[0](A) <-> staff[1](P) on day0!
    swap_auto = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests",
        {
            "request_type": "shift_swap",
            "target_staff_id": env["staff"][1]["id"],
            "target_date": start.isoformat(),
            "require_peer_consent": True,
        },
    ).json()
    auto_key = str(uuid.uuid4())
    auto_r = client.post(
        f"/api/v1/wards/{world.ward}/periods/{pid}/change-requests/{swap_auto['id']}/peer-accept",
        headers=n2_api.headers(auto_key) | {"X-Client-Channel": "h5"},
        json={"expected_version": 1, "note": "H5同意并自动生效"},
    )
    assert auto_r.status_code == 200, auto_r.text
    auto_body = auto_r.json()
    assert auto_body["status"] == "approved"
    assert auto_body["auto_approved"] is True
    assert auto_body["applied_roster_version"] == 2
    assert auto_body["auto_approve_fallback_reason"] is None

    # Idempotency replay returns exact same auto-approved body
    replay_r = client.post(
        f"/api/v1/wards/{world.ward}/periods/{pid}/change-requests/{swap_auto['id']}/peer-accept",
        headers=n2_api.headers(auto_key),
        json={"expected_version": 1, "note": "H5同意并自动生效"},
    )
    assert replay_r.status_code == 200
    assert replay_r.headers.get("Idempotent-Replayed") == "true"
    assert replay_r.json()["status"] == "approved"
    assert replay_r.json()["auto_approved"] is True

    # Verify published_version advanced to 2 and BOTH received swap_auto_approved BCC
    assert head.get(f"/wards/{world.ward}/periods/{pid}").json()["published_version"] == 2
    assert any(
        n["event_type"] == "swap_auto_approved"
        for n in n1_api.get("/notifications").json()["items"]
    )
    assert any(
        n["event_type"] == "swap_auto_approved"
        for n in n2_api.get("/notifications").json()["items"]
    )

    # 7. Auto-approve fallback on hard violation (N -> A forbidden):
    # staff[2] has N on day0 and OFF on day1; staff[0] has A on day1.
    # Swapping staff[2] day1(OFF) with staff[0] day1(A) puts A after N for staff[2]!
    swap_viol = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests",
        {
            "request_type": "shift_swap",
            "target_staff_id": env["staff"][2]["id"],
            "target_date": (start + timedelta(days=1)).isoformat(),
            "require_peer_consent": True,
        },
    ).json()
    viol_r = n3_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests/{swap_viol['id']}/peer-accept",
        {"expected_version": 1},
    )
    assert viol_r.status_code == 200, viol_r.text
    assert viol_r.json()["status"] == "pending"
    assert viol_r.json()["auto_approved"] is False
    assert viol_r.json()["auto_approve_fallback_reason"]
    assert head.get(f"/wards/{world.ward}/periods/{pid}").json()["published_version"] == 2

    # 8. Auto-approve fallback on version drift:
    swap_drift = n1_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests",
        {
            "request_type": "shift_swap",
            "target_staff_id": env["staff"][1]["id"],
            "target_date": (start + timedelta(days=2)).isoformat(),
            "require_peer_consent": True,
        },
    ).json()
    # Advance published roster to v3 before peer accepts
    assert (
        head.post(
            f"/wards/{world.ward}/periods/{pid}/swaps",
            {
                "staff_a": env["staff"][0]["code"],
                "staff_b": env["staff"][1]["code"],
                "date": (start + timedelta(days=3)).isoformat(),
                "expected_version": 2,
            },
        ).status_code
        == 200
    )
    fb_r = n2_api.post(
        f"/wards/{world.ward}/periods/{pid}/change-requests/{swap_drift['id']}/peer-accept",
        {"expected_version": 1},
    )
    assert fb_r.status_code == 200, fb_r.text
    fb_body = fb_r.json()
    assert fb_body["status"] == "pending"
    assert fb_body["auto_approved"] is False
    assert fb_body["auto_approve_fallback_reason"]
    assert head.get(f"/wards/{world.ward}/periods/{pid}").json()["published_version"] == 3


# ---------------------------------------------------------------------------
# 5. Cap 6: Two-Level Support Ward Requests & Strict Monotonic Governance
# ---------------------------------------------------------------------------


def test_cap6_support_ward_requests_two_level_and_atomic_grant(
    client: TestClient,
    owner: psycopg.Connection,
    world: World,
    nurse: Api,
) -> None:
    campus = admin.create_site(owner, world.tenant, "C_SUP", "支援院区")
    dept_a = admin.create_department(owner, world.tenant, "DEPT_A", "内科大科", campus_id=campus)
    dept_b = admin.create_department(owner, world.tenant, "DEPT_B", "外科大科", campus_id=campus)
    w_a1 = admin.create_ward(owner, world.tenant, "WA1", "内科一区", [campus], department_id=dept_a)
    w_a2 = admin.create_ward(owner, world.tenant, "WA2", "内科二区", [campus], department_id=dept_a)
    w_b1 = admin.create_ward(owner, world.tenant, "WB1", "外科一区", [campus], department_id=dept_b)

    ha_uid = admin.create_user(owner, world.tenant, "内一护长", "head_nurse", [w_a1])
    dha_uid = admin.create_user(owner, world.tenant, "内科科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, world.tenant, dha_uid, "department", dept_a, "write")
    nd_uid = admin.create_user(owner, world.tenant, "护理部主任", "nursing_dept")
    admin.grant_org_scope(owner, world.tenant, nd_uid, "tenant", world.tenant, "write")
    spec_uid = admin.create_user(owner, world.tenant, "专员", "scheduler_specialist", [w_a1])

    ha = Api(client, admin.issue_token(owner, ha_uid))
    dha = Api(client, admin.issue_token(owner, dha_uid))
    nd = Api(client, admin.issue_token(owner, nd_uid))
    spec = Api(client, admin.issue_token(owner, spec_uid))

    staff_rows = _seed_staff(ha, w_a1, count=2)
    s1_id = staff_rows[0]["id"]
    s2_id = staff_rows[1]["id"]

    # Non-managers rejected
    for bad in (nurse, spec):
        assert_problem(bad.get("/support-ward-requests"), 403, "ROLE_FORBIDDEN")

    # head_nurse can see target-wards directory across hospital
    tw_r = ha.get("/support-ward-requests/target-wards")
    assert tw_r.status_code == 200
    tw_ids = {w["ward_id"] for w in tw_r.json()}
    assert {str(w_a1), str(w_a2), str(w_b1)} <= tw_ids

    # 1. Same-department request (w_a1 -> w_a2): approval_level = 'department'
    same_r = ha.post(
        "/support-ward-requests",
        {
            "staff_id": s1_id,
            "home_ward_id": str(w_a1),
            "support_ward_id": str(w_a2),
            "note": "同大科支援",
        },
    )
    assert same_r.status_code == 201, same_r.text
    same_req = same_r.json()
    assert same_req["approval_level"] == "department"
    assert same_req["status"] == "pending"

    # head_nurse cannot approve
    assert_problem(
        ha.post(f"/support-ward-requests/{same_req['id']}/approve", {"expected_version": 1}),
        403,
        "ROLE_FORBIDDEN",
    )

    # dept_head_nurse approves -> atomically inserts staff_support_ward & bumps both config_version
    v_a1_before = dha.get(f"/wards/{w_a1}").json()["config_version"]
    v_a2_before = dha.get(f"/wards/{w_a2}").json()["config_version"]
    same_app = dha.post(
        f"/support-ward-requests/{same_req['id']}/approve",
        {"expected_version": 1, "note": "同意同科支援"},
    )
    assert same_app.status_code == 200, same_app.text
    assert same_app.json()["status"] == "approved"
    assert same_app.json()["grant_id"] is not None
    assert dha.get(f"/wards/{w_a1}").json()["config_version"] == v_a1_before + 1
    assert dha.get(f"/wards/{w_a2}").json()["config_version"] == v_a2_before + 1

    # Existing direct grants list shows the created grant
    grants = dha.get(f"/departments/{dept_a}/support-wards").json()
    assert any(g["id"] == same_app.json()["grant_id"] for g in grants)

    # Re-requesting already granted support -> 409 SUPPORT_ALREADY_GRANTED
    assert_problem(
        ha.post(
            "/support-ward-requests",
            {"staff_id": s1_id, "home_ward_id": str(w_a1), "support_ward_id": str(w_a2)},
        ),
        409,
        "SUPPORT_ALREADY_GRANTED",
    )

    # 2. Cross-department request (w_a1 -> w_b1): approval_level = 'nursing_dept'
    cross_r = ha.post(
        "/support-ward-requests",
        {
            "staff_id": s2_id,
            "home_ward_id": str(w_a1),
            "support_ward_id": str(w_b1),
            "note": "跨大科应急支援",
        },
    )
    assert cross_r.status_code == 201, cross_r.text
    cross_req = cross_r.json()
    assert cross_req["approval_level"] == "nursing_dept"
    assert cross_req["support_ward_name"] == "外科一区"

    # dept_head_nurse cannot approve or reject cross-dept -> 403 NURSING_DEPT_APPROVAL_REQUIRED
    assert_problem(
        dha.post(f"/support-ward-requests/{cross_req['id']}/approve", {"expected_version": 1}),
        403,
        "NURSING_DEPT_APPROVAL_REQUIRED",
    )
    assert_problem(
        dha.post(
            f"/support-ward-requests/{cross_req['id']}/reject",
            {"expected_version": 1, "note": "试图越级驳回"},
        ),
        403,
        "NURSING_DEPT_APPROVAL_REQUIRED",
    )

    # nursing_dept approves cross-dept -> atomically inserts staff_support_ward
    cross_app = nd.post(
        f"/support-ward-requests/{cross_req['id']}/approve",
        {"expected_version": 1, "note": "护理部终审通过"},
    )
    assert cross_app.status_code == 200, cross_app.text
    assert cross_app.json()["status"] == "approved"
    assert cross_app.json()["grant_id"] is not None

    # Verify BCC notification delivered to head_nurse requester
    ha_notifs = ha.get("/notifications").json()["items"]
    assert any(n["event_type"] == "support_request_approved" for n in ha_notifs)


def test_cap6_strict_monotonic_governance_and_upper_rule_lock(
    client: TestClient,
    owner: psycopg.Connection,
    world: World,
    head: Api,
) -> None:
    nd_uid = admin.create_user(owner, world.tenant, "护理部", "nursing_dept")
    admin.grant_org_scope(owner, world.tenant, nd_uid, "tenant", world.tenant, "write")
    nd = Api(client, admin.issue_token(owner, nd_uid))

    _seed_shift_types(head, world.ward)
    _seed_staff(head, world.ward, count=4)

    # Cannot delegate enforce_strict_monotonic to wards
    assert_problem(
        nd.put(
            f"/rule-governance/scopes/tenant/{world.tenant}",
            {
                "expected_version": 0,
                "ward_overridable_keys": ["enforce_strict_monotonic"],
            },
        ),
        422,
        "VALIDATION_FAILED",
    )

    # Enable enforce_strict_monotonic=True on tenant and delegate numeric/bool keys to ward
    t_resp = nd.put(
        f"/rule-governance/scopes/tenant/{world.tenant}",
        {
            "expected_version": 0,
            "enforce_strict_monotonic": True,
            "night_interval_hours": 48,
            "monthly_night_max": 8,
            "daily_work_minutes_max": 720,
            "consecutive_night_max": 3,
            "mentor_capacity": 2,
            "department_load_balance_enabled": True,
            "ward_overridable_keys": [
                "night_interval_hours",
                "monthly_night_max",
                "daily_work_minutes_max",
                "consecutive_night_max",
                "mentor_capacity",
                "department_load_balance_enabled",
            ],
        },
    )
    assert t_resp.status_code == 200, t_resp.text
    assert t_resp.json()["strict_monotonic_enforced"] is True

    # Ward GET exposes strict_monotonic_enforced & strict_bounds
    w_gov = head.get(f"/wards/{world.ward}/rule-governance").json()
    assert w_gov["strict_monotonic_enforced"] is True
    assert w_gov["strict_bounds"]["night_interval_hours"]["limit"] == 48
    assert w_gov["strict_bounds"]["monthly_night_max"]["limit"] == 8

    # Lower-layer loosening rejected with 422 GOVERNANCE_CANNOT_LOOSEN
    for looser_payload in (
        {"expected_version": 0, "night_interval_hours": 36},
        {"expected_version": 0, "monthly_night_max": 10},
        {"expected_version": 0, "daily_work_minutes_max": 780},
        {"expected_version": 0, "consecutive_night_max": 4},
        {"expected_version": 0, "mentor_capacity": 3},
        {"expected_version": 0, "department_load_balance_enabled": False},
    ):
        assert_problem(
            head.put(f"/rule-governance/scopes/ward/{world.ward}", looser_payload),
            422,
            "GOVERNANCE_CANNOT_LOOSEN",
        )

    # Stricter values succeed (200), and null restores inheritance (200)
    tight_r = head.put(
        f"/rule-governance/scopes/ward/{world.ward}",
        {"expected_version": 0, "night_interval_hours": 60, "monthly_night_max": 6},
    )
    assert tight_r.status_code == 200, tight_r.text
    assert tight_r.json()["values"]["night_interval_hours"] == 60
    assert tight_r.json()["values"]["monthly_night_max"] == 6

    clear_r = head.put(
        f"/rule-governance/scopes/ward/{world.ward}",
        {"expected_version": 1, "night_interval_hours": None},
    )
    assert clear_r.status_code == 200 and clear_r.json()["values"]["night_interval_hours"] is None

    # Upper-layer rule lock: nursing_dept saves national + hospital rules on ward
    nat_rule = {
        "rule": {
            "id": "nat-cov-a",
            "template": "T02",
            "priority": "hard",
            "business_label": "国家规范：白班至少 1 人",
            "params": {"shifts": {"codes": ["A"]}, "min": 1},
        },
        "meta": {"source_level": "national", "reason": "国家护理规范"},
    }
    hosp_rule = {
        "rule": {
            "id": "hosp-cov-p",
            "template": "T02",
            "priority": "hard",
            "business_label": "院级规范：小夜班至少 1 人",
            "params": {"shifts": {"codes": ["P"]}, "min": 1},
        },
        "meta": {"source_level": "hospital", "reason": "院级排班规范"},
    }
    assert (
        nd.put(
            f"/wards/{world.ward}/rule-set",
            {"expected_version": 0, "rules": [nat_rule, hosp_rule], "note": "上层规则"},
        ).status_code
        == 201
    )

    # head_nurse deleting national rule -> 403 UPPER_RULE_LOCKED
    assert_problem(
        head.put(
            f"/wards/{world.ward}/rule-set",
            {"expected_version": 1, "rules": [hosp_rule], "note": "删国家规则"},
        ),
        403,
        "UPPER_RULE_LOCKED",
    )

    # head_nurse downgrading priority of hospital rule -> 403 UPPER_RULE_LOCKED
    tampered_hosp = {
        "rule": dict(hosp_rule["rule"]) | {"priority": "medium"},
        "meta": hosp_rule["meta"],
    }
    assert_problem(
        head.put(
            f"/wards/{world.ward}/rule-set",
            {"expected_version": 1, "rules": [nat_rule, tampered_hosp], "note": "降级院级规则"},
        ),
        403,
        "UPPER_RULE_LOCKED",
    )

    # head_nurse adding a stricter ward rule while keeping upper rules intact -> 201
    ward_rule = {
        "rule": {
            "id": "ward-cov-a-2",
            "template": "T02",
            "priority": "hard",
            "business_label": "病区加严：白班至少 2 人",
            "params": {"shifts": {"codes": ["A"]}, "min": 2},
        },
        "meta": {"source_level": "ward", "reason": "病区加严"},
    }
    assert (
        head.put(
            f"/wards/{world.ward}/rule-set",
            {
                "expected_version": 1,
                "rules": [nat_rule, hosp_rule, ward_rule],
                "note": "病区加严",
            },
        ).status_code
        == 201
    )

    # nursing_dept CAN still modify upper rules -> 201
    assert (
        nd.put(
            f"/wards/{world.ward}/rule-set",
            {"expected_version": 2, "rules": [nat_rule, ward_rule], "note": "护理部调整"},
        ).status_code
        == 201
    )
