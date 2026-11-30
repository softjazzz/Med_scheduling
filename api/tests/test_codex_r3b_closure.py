"""Codex Round-3 Batch R3-B closure regression suite.

Covers every remaining P1/P2 & forward-migration requirement:
1. Populated 0022 -> 0027 upgrade + legacy dept/campus delegation backfill + clean 0027 -> 0026
   downgrade + lossy downgrade refusal on coexisting active org_assignment & specialist_delegation.
2. Explicit department data scope separation (app_department_data_read_ids / write_ids):
   single-ward user keeps org-tree ancestor navigation but CANNOT read department-level rejected
   HR / attendance rows or department-scoped integration batches.
3. Staff POST create idempotent replay strips `phone` when caller loses manager privileges while
   retaining ward write scope.
4. External support Home-Ward A settled freeze lock: DB trigger blocks direct mutation when A is
   settled & B is open, and B's roster publication protects A's settled claim/source while routing
   exact net billing impact to A's next unsettled month via settlement_delta_record.
5. Intra-month legacy manual actual_attendance cross-midnight dedup (both default and custom
   idempotency_key) alongside published_plan counts as strictly 1 night shift (not 2).
6. Settled-month legacy 7-field gate punch linked only to settlement_delta_record rejects flipped
   `is_night` replay with 409 INTEGRATION_IDEMPOTENCY_CONFLICT.
7. explain.py mandatory-rest exemption matches checker.py (no false unmet preference on
   long-absence / outside-employment mandatory-rest days).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

import psycopg
import pytest
from alembic import command
from conftest import Api, assert_problem
from fastapi.testclient import TestClient
from nsched_engine.check import evaluate
from nsched_engine.problem.validate import parse_problem
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.auth import load_principal
from nsched_api.db import Database, connect_dicts
from nsched_api.domain.explain import explain
from nsched_api.domain.hospital_interfaces import _attendance_punch_digest_v1
from nsched_api.ids import uuid7
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster

API = "/api/v1"


def _hdr(token: str, *, idem: str | None = None, channel: str = "pc") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": channel}
    if idem is not None:
        h["Idempotency-Key"] = idem
    return h


def _seed_world(owner: psycopg.Connection, client: TestClient, name: str) -> dict:
    t = admin.create_tenant(owner, name)
    ca = admin.create_site(owner, t, "CA", "本部院区")
    cb = admin.create_site(owner, t, "CB", "分院院区")
    da = admin.create_department(owner, t, "DA", "内科大科", ca)
    db_d = admin.create_department(owner, t, "DB", "外科大科", cb)
    wa1 = admin.create_ward(owner, t, "WA1", "心内一区", [ca], department_id=da)
    wa2 = admin.create_ward(owner, t, "WA2", "心内二区", [ca], department_id=da)
    wb1 = admin.create_ward(owner, t, "WB1", "神外一区", [cb], department_id=db_d)

    nd = admin.create_user(owner, t, "全院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "tenant", t, "write")
    dh_a = admin.create_user(owner, t, "内科科护长", "dept_head_nurse")
    dh_a_grant = admin.grant_org_scope(owner, t, dh_a, "department", da, "write")
    ha1 = admin.create_user(owner, t, "心内一护长", "head_nurse", [wa1])
    ha2 = admin.create_user(owner, t, "心内二护长", "head_nurse", [wa2])
    hb1 = admin.create_user(owner, t, "神外一护长", "head_nurse", [wb1])

    nd_tok = admin.issue_token(owner, nd)
    dh_a_tok = admin.issue_token(owner, dh_a)
    ha1_tok = admin.issue_token(owner, ha1)
    ha2_tok = admin.issue_token(owner, ha2)
    hb1_tok = admin.issue_token(owner, hb1)

    nd_api = Api(client, nd_tok)
    dh_a_api = Api(client, dh_a_tok)
    ha1_api = Api(client, ha1_tok)
    ha2_api = Api(client, ha2_tok)
    hb1_api = Api(client, hb1_tok)

    night_shift = {
        **N,
        "is_night": True,
        "night_allowance_eligible": True,
    }
    for api_obj, wid in ((ha1_api, wa1), (ha2_api, wa2), (hb1_api, wb1)):
        for shift in (A, night_shift, OFF):
            r = api_obj.post(f"/wards/{wid}/shift-types", shift)
            assert r.status_code == 201, r.text

    sa1 = ha1_api.post(
        f"/wards/{wa1}/staff",
        {
            "code": "SA1",
            "employee_no": "EA001",
            "name": "陈心内一",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    sa2 = ha2_api.post(
        f"/wards/{wa2}/staff",
        {
            "code": "SA2",
            "employee_no": "EA002",
            "name": "林心内二",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    sb1 = hb1_api.post(
        f"/wards/{wb1}/staff",
        {
            "code": "SB1",
            "employee_no": "EB001",
            "name": "周神外一",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()

    return {
        "tenant": t,
        "ca": ca,
        "cb": cb,
        "da": da,
        "db": db_d,
        "wa1": wa1,
        "wa2": wa2,
        "wb1": wb1,
        "nd": nd,
        "dh_a": dh_a,
        "dh_a_grant": dh_a_grant,
        "ha1": ha1,
        "ha2": ha2,
        "hb1": hb1,
        "nd_tok": nd_tok,
        "dh_a_tok": dh_a_tok,
        "ha1_tok": ha1_tok,
        "ha2_tok": ha2_tok,
        "hb1_tok": hb1_tok,
        "nd_api": nd_api,
        "dh_a_api": dh_a_api,
        "ha1_api": ha1_api,
        "ha2_api": ha2_api,
        "hb1_api": hb1_api,
        "sa1_id": uuid.UUID(sa1["id"]),
        "sa2_id": uuid.UUID(sa2["id"]),
        "sb1_id": uuid.UUID(sb1["id"]),
    }


def test_r3b_0_populated_0022_to_0027_upgrade_backfill_and_0027_to_0026_downgrade(
    cluster: LocalCluster,
) -> None:
    """Item #0 & #1c: Populated 0022 -> 0027 upgrade backfills legacy dept/campus delegations
    held by dept_head_nurse without touching org_assignment; clean 0027 -> 0026 downgrade
    succeeds cleanly, while coexisting active org_assignment + specialist_delegation safely
    refuses lossy downgrade.
    """
    dbname = f"r3b_mig_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0022")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R3B升级迁移医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            cb = admin.create_site(conn, t, "CB", "分院院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            db_d = admin.create_department(conn, t, "DB", "外科大科", cb)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            wb = admin.create_ward(conn, t, "WB", "神外一区", [cb], department_id=db_d)

            nd = admin.create_user(conn, t, "全院护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            dh_a = admin.create_user(conn, t, "内科科护长", "dept_head_nurse")
            # Home org_assignment on Dept A
            dh_home_grant = admin.grant_org_scope(
                conn, t, dh_a, "department", da, "write", granted_by=nd
            )
            # Legacy campus delegation on Campus B (missed by 0024!)
            dh_campus_deleg = admin.grant_org_scope(
                conn, t, dh_a, "campus", cb, "write", granted_by=nd
            )
            # Legacy department delegation on Dept B recorded via specialist.grant audit event
            dh_dept_deleg = admin.grant_org_scope(
                conn, t, dh_a, "department", db_d, "write", granted_by=nd
            )
            conn.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'specialist.grant', 'user', %s, %s, 'r3b-trace-1')",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_a),
                    Jsonb({"grant_ids": [str(dh_dept_deleg)]}),
                ),
            )

        # Upgrade 0022 -> 0027
        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0027",)
            kinds = dict(
                conn.execute(
                    "SELECT id, grant_kind FROM user_org_scope WHERE id = ANY(%s)",
                    ([dh_home_grant, dh_campus_deleg, dh_dept_deleg],),
                ).fetchall()
            )
            assert kinds[dh_home_grant] == "org_assignment"
            assert kinds[dh_campus_deleg] == "specialist_delegation"
            assert kinds[dh_dept_deleg] == "specialist_delegation"

        # Verify dept_head_nurse A gets pregnancy read ONLY on Ward A, NOT Ward B
        db = Database(app_dsn)
        db.open()
        try:
            with db.tx() as c:
                p_dh = load_principal(c, dh_a)
            assert p_dh is not None
            assert wa in p_dh.pregnancy_read_ward_ids
            assert wb in p_dh.write_ward_ids
            assert wb not in p_dh.pregnancy_read_ward_ids
        finally:
            db.close()

        # Clean 0027 -> 0026 downgrade (no coexisting active duplicate rows) MUST succeed
        command.downgrade(migrate.config(owner_url), "0026")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0026",)
            dropped = conn.execute(
                "SELECT count(*) FROM pg_proc WHERE proname IN "
                "('app_department_data_read_ids', 'app_department_data_write_ids', "
                "'sync_external_support_published_hours')"
            ).fetchone()
            assert dropped == (0,)

        # Re-upgrade 0026 -> 0027 and insert coexisting org_assignment + specialist_delegation
        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, grant_kind, "
                "granted_by) VALUES (%s, %s, %s, 'department', %s, 'write', "
                "'specialist_delegation', %s)",
                (uuid7(), t, dh_a, da, nd),
            )

        # Downgrading with coexisting active rows MUST fail cleanly and stay at 0027
        with pytest.raises(Exception, match="0027->0026|coexisting"):
            command.downgrade(migrate.config(owner_url), "0026")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0027",)
    finally:
        cluster.drop_database(dbname)


def test_r3b_1b_single_ward_user_cannot_read_department_level_rejected_rows(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """Item #1b: Single-ward user keeps ancestor department in read_department_ids for org-tree
    navigation, has EMPTY department_data_read_ids, and CANNOT read department-level
    integration_delivery_batch or rejected HR/attendance rows (ward_id IS NULL).
    """
    env = _seed_world(owner, client, "R3B大科数据隔离医院")
    t, da, wa1 = env["tenant"], env["da"], env["wa1"]

    # Localized dept_head_nurse granted ONLY single ward WA1 (NOT department DA)
    dh_ward_only = admin.create_user(owner, t, "单病区科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_ward_only, "ward", wa1, "write")

    # Seed department-level integration batch + rejected HR row (target_ward_id IS NULL)
    # + rejected attendance row (ward_id IS NULL) under department DA
    dept_batch_hr = uuid7()
    dept_batch_att = uuid7()
    rej_hr_id = uuid7()
    rej_att_id = uuid7()
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, department_id, status, created_by) VALUES "
        "(%s, %s, 'hr_master_sync', 'inbound', 'dept-hr-rej-1', 'sha-hr', "
        "'department', %s, %s, 'partial_rejected', %s), "
        "(%s, %s, 'attendance_punch_sync', 'inbound', 'dept-att-rej-1', 'sha-att', "
        "'department', %s, %s, 'partial_rejected', %s)",
        (dept_batch_hr, t, da, da, env["nd"], dept_batch_att, t, da, da, env["nd"]),
    )
    owner.execute(
        "INSERT INTO hr_sync_record "
        "(id, tenant_id, batch_id, row_no, external_emp_no, target_ward_id, target_ward_code, "
        "action, reject_code, reject_reason) VALUES "
        "(%s, %s, %s, 1, 'E_UNKNOWN_DEPT', NULL, 'W_UNKNOWN', "
        "'rejected', 'UNKNOWN_WARD', '未知病区')",
        (rej_hr_id, t, dept_batch_hr),
    )
    owner.execute(
        "INSERT INTO attendance_punch_record "
        "(id, tenant_id, batch_id, external_punch_id, clock_in_at, clock_out_at, worked_minutes, "
        "attributed_work_date, settlement_month, payload_sha256, routing_mode, reject_code, "
        "reject_reason, created_by) VALUES "
        "(%s, %s, %s, 'P-DEPT-REJ-1', '2026-06-10T22:00:00+08:00', '2026-06-11T06:00:00+08:00', "
        "480, '2026-06-10', '2026-06', 'sha-r-att', 'rejected', 'UNKNOWN_STAFF', '未知工号', %s)",
        (rej_att_id, t, dept_batch_att, env["nd"]),
    )

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_ward_only = load_principal(conn, dh_ward_only)
            p_dept_explicit = load_principal(conn, env["dh_a"])
        assert p_ward_only is not None and p_dept_explicit is not None

        # Ancestor DA is present for org-tree navigation, but NOT in department_data_read_ids!
        assert da in p_ward_only.read_department_ids
        assert da not in p_ward_only.department_data_read_ids
        assert da in p_dept_explicit.department_data_read_ids

        # Single-ward user sees 0 department-level batches & rejected rows under RLS
        with db.tx_for_principal(p_ward_only) as conn:
            assert (
                conn.execute(
                    "SELECT id FROM integration_delivery_batch WHERE id = ANY(%s)",
                    ([dept_batch_hr, dept_batch_att],),
                ).fetchall()
                == []
            )
            assert (
                conn.execute("SELECT id FROM hr_sync_record WHERE id = %s", (rej_hr_id,)).fetchall()
                == []
            )
            assert (
                conn.execute(
                    "SELECT id FROM attendance_punch_record WHERE id = %s", (rej_att_id,)
                ).fetchall()
                == []
            )
            # Org-tree navigation STILL sees ancestor department DA
            dept_ids = {r["id"] for r in conn.execute("SELECT id FROM department").fetchall()}
            assert da in dept_ids

        # Explicit department-granted dept_head_nurse CAN read department-level rejected rows
        with db.tx_for_principal(p_dept_explicit) as conn:
            assert (
                len(
                    conn.execute(
                        "SELECT id FROM hr_sync_record WHERE id = %s", (rej_hr_id,)
                    ).fetchall()
                )
                == 1
            )
            assert (
                len(
                    conn.execute(
                        "SELECT id FROM attendance_punch_record WHERE id = %s", (rej_att_id,)
                    ).fetchall()
                )
                == 1
            )
    finally:
        db.close()


def test_r3b_2_staff_post_create_idempotent_replay_strips_phone_after_privilege_loss(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #2: POST /wards/{w}/staff caches response with phone for manager; after caller
    loses manager role (becomes scheduler_specialist retaining ward write), replaying same
    POST with same Idempotency-Key MUST strip `phone`.
    """
    env = _seed_world(owner, client, "R3B新增人员幂等脱敏医院")
    t, wa1 = env["tenant"], env["wa1"]

    user_id = admin.create_user(owner, t, "临时护长", "head_nurse", [wa1])
    admin.grant_org_scope(owner, t, user_id, "ward", wa1, "write")
    user_api = Api(client, admin.issue_token(owner, user_id))

    idem_key = f"staff-create-phone-{uuid.uuid4().hex[:8]}"
    payload = {
        "code": "S_PHONE_1",
        "employee_no": "E_PH_001",
        "name": "合成手机测试",
        "labels": ["N2"],
        "pools": ["rotating"],
        "phone": "13800001234",
    }
    r1 = user_api.post(f"/wards/{wa1}/staff", payload, key=idem_key)
    assert r1.status_code == 201, r1.text
    assert r1.json().get("phone") == "13800001234"

    # Demote caller from head_nurse to scheduler_specialist (retains ward write, loses phone read)
    owner.execute("UPDATE app_user SET role = 'scheduler_specialist' WHERE id = %s", (user_id,))

    r2 = user_api.post(f"/wards/{wa1}/staff", payload, key=idem_key)
    assert r2.status_code == 201, r2.text
    assert r2.json()["id"] == r1.json()["id"]
    assert "phone" not in r2.json()


def test_r3b_3a_external_support_home_ward_settled_freeze_lock_and_delta_routing(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """Item #3a: When Home Ward A month is settled and Host Ward B month is open:
    1. Direct SQL mutation on work_hour_entry (ward_id=B, staff_ward_id=A) raises 42501.
    2. Host Ward B publishing a roster with Ward A's floating nurse on a night shift protects
       Ward A's settled work_hour_entry/claim and routes exact net delta into Ward A's next
       unsettled month via settlement_delta_record.
    3. Unauthorized callers to sync_external_support_published_hours receive 42501.
    """
    env = _seed_world(owner, client, "R3B外援冻结医院")
    t, da, wa1, wb1 = env["tenant"], env["da"], env["wa1"], env["wa2"]
    sa1_id = env["sa1_id"]
    ha1_api: Api = env["ha1_api"]
    hb1_api: Api = env["ha2_api"]
    hb1_user = env["ha2"]
    nd_api: Api = env["nd_api"]

    # Configure night allowance standard at tenant level
    r_std = client.post(
        f"{API}/hours-payroll/night-standards",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={
            "scope_level": "tenant",
            "scope_id": str(t),
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 12000,
            "effective_from": "2026-01-01",
        },
    )
    assert r_std.status_code == 201, r_std.text

    # Grant cross-ward support for SA1 (home=WA1) to support Host Ward B (WA2, same dept DA)
    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, da, sa1_id, wa1, wb1, env["nd"]),
    )

    # Settle Home Ward A (wa1) for 2026-08 (Host Ward B wb1 remains OPEN!)
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-08-05', '2026-08', 'plan', 'published_plan', 'seed-a', "
        "'seed-a-1', 'N', 480, 480, true, true, %s)",
        (uuid7(), t, wa1, sa1_id, wa1, env["ha1"]),
    )
    claim_a = ha1_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa1), "settlement_month": "2026-08"},
    )
    assert claim_a.status_code == 200, claim_a.text
    claim_a_id = claim_a.json()["id"]
    assert claim_a.json()["total_night_count"] == 1
    assert (
        ha1_api.post(
            f"/hours-payroll/night-claims/{claim_a_id}/submit", {"expected_version": 1}
        ).status_code
        == 200
    )
    assert (
        nd_api.post(
            f"/hours-payroll/night-claims/{claim_a_id}/approve",
            {"expected_version": 2},
        ).status_code
        == 200
    )
    assert (
        nd_api.post(
            f"/hours-payroll/night-claims/{claim_a_id}/settle", {"expected_version": 3}
        ).status_code
        == 200
    )

    # 1. Direct DB trigger test: inserting work_hour_entry in OPEN Ward B for settled Home Ward A
    #    MUST fail 42501 (guard_settled_work_hour_immutability checks ward_id & staff_ward_id)
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_trig,
        owner.transaction(),
    ):
        owner.execute(
            "INSERT INTO work_hour_entry "
            "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
            "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
            "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
            "created_by) "
            "VALUES (%s, %s, %s, %s, %s, '2026-08-10', '2026-08', 'plan', 'published_plan', "
            "'ext-direct', 'ext-direct-1', 'N', 480, 480, true, true, %s)",
            (uuid7(), t, wb1, sa1_id, wa1, hb1_user),
        )
    assert exc_trig.value.sqlstate == "42501"

    # 2. Host Ward B publishes a 2026-08 joint-solve roster scheduling SA1 (floating from
    #    settled Ward A) on a night shift -> succeeds WITHOUT mutating Ward A's settled
    #    work_hour_entry, and creates a settlement_delta_record in Ward A's next unsettled
    #    month (2026-09)!
    p_b = hb1_api.post(
        f"/wards/{wb1}/periods",
        {"start_date": "2026-08-10", "end_date": "2026-08-16"},
    ).json()
    p_b_id = uuid.UUID(p_b["id"])
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) VALUES "
        "(%s, %s, %s, %s, 1, 'joint_solve', %s, %s, 0, 0, 0, 0, true, %s)",
        (
            uuid7(),
            t,
            wb1,
            p_b_id,
            Jsonb({"SA2": ["A", "OFF", "OFF", "OFF", "OFF", "OFF", "OFF"]}),
            Jsonb(
                [
                    {
                        "assignment_id": "js-local-sa2-0810",
                        "staff": "SA2",
                        "date": "2026-08-10",
                        "slot": "primary",
                        "shift_code": "A",
                        "paid_minutes": 480,
                        "segments": [{"start": "08:00", "end": "16:00"}],
                    },
                    *[
                        {
                            "assignment_id": f"js-local-sa2-08{day:02d}",
                            "staff": "SA2",
                            "date": f"2026-08-{day:02d}",
                            "slot": "primary",
                            "shift_code": "OFF",
                            "paid_minutes": 0,
                            "segments": [],
                        }
                        for day in range(11, 17)
                    ],
                    {
                        "assignment_id": "js-ext-sa1-0810",
                        "staff": "SA1",
                        "staff_id": str(sa1_id),
                        "home_ward_id": str(wa1),
                        "is_external_support": True,
                        "date": "2026-08-10",
                        "slot": "primary",
                        "shift_code": "N",
                        "is_night": True,
                        "paid_minutes": 480,
                        "segments": [{"start": "22:00", "end": "06:00"}],
                    },
                ]
            ),
            hb1_user,
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, version = 2 WHERE id = %s",
        (p_b_id,),
    )
    pub_b = hb1_api.post(
        f"/wards/{wb1}/periods/{p_b['id']}/publish",
        {"expected_version": 1, "version": 1},
    )
    assert pub_b.status_code == 200, pub_b.text

    # Ward A's settled 2026-08 work_hour_entry set is completely untouched (still only seed-a-1)
    a_aug_entries = owner.execute(
        "SELECT idempotency_key FROM work_hour_entry "
        "WHERE tenant_id = %s AND staff_ward_id = %s AND settlement_month = '2026-08' "
        "AND NOT is_superseded",
        (t, wa1),
    ).fetchall()
    assert a_aug_entries == [("seed-a-1",)]

    # Ward A received a settlement_delta_record for 2026-09 capturing the floating night shift!
    deltas = owner.execute(
        "SELECT original_month, target_month, staff_id, delta_workload_minutes, "
        "delta_night_count, status "
        "FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s",
        (t, wa1),
    ).fetchall()
    assert len(deltas) == 1
    assert deltas[0] == ("2026-08", "2026-09", sa1_id, 480, 1, "pending")

    # 3. Adversarial SECURITY DEFINER check: empty/unauthorized role calling
    #    sync_external_support_published_hours raises 42501
    with connect_dicts(app_dsn) as app_conn:
        for role_val in ("", "nurse"):
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_sec,
                app_conn.transaction(),
            ):
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', %s, true), "
                    "set_config('app.actor_user_id', %s, true), "
                    "set_config('app.write_ward_ids', %s, true)",
                    (str(t), role_val, str(hb1_user), str(wb1)),
                )
                app_conn.execute(
                    "SELECT sync_external_support_published_hours(%s, %s, 1, '[]'::jsonb)",
                    (wb1, uuid.UUID(p_b["id"])),
                )
            assert exc_sec.value.sqlstate == "42501"


def test_r3b_3b_intra_month_legacy_manual_actual_attendance_cross_midnight_dedup(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #3b: Intra-month cross-midnight legacy manual actual_attendance (stored with
    start-date work_date=2026-06-10 in settlement_month='2026-06' under shift_end_date)
    alongside published_plan on 2026-06-10 MUST count as strictly 1 night shift (NOT 2),
    for both default and custom idempotency keys.
    """
    env = _seed_world(owner, client, "R3B月内跨午夜去重医院")
    t, wa1, sa1_id = env["tenant"], env["wa1"], env["sa1_id"]
    ha1_api: Api = env["ha1_api"]

    # Configure shift_end_date & night standard
    assert (
        client.put(
            f"{API}/hours-payroll/rules",
            headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t),
                "standard_day_minutes": 480,
                "comp_mode": "standard_hours",
                "cross_midnight_attribution": "shift_end_date",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"{API}/hours-payroll/night-standards",
            headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t),
                "shift_code": "N",
                "staff_level": "*",
                "unit_amount_cents": 12000,
                "effective_from": "2026-01-01",
            },
        ).status_code
        == 201
    )

    # 1. Published plan for 2026-06-10 cross-midnight night shift (intra-month 2026-06)
    #    plus legacy pre-R2B manual actual_attendance stored at start-date 2026-06-10
    #    with a custom idempotency key AND another night on 2026-06-14 with default key
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
        "is_cross_midnight, created_by) VALUES "
        "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'plan', 'published_plan', 'p-jun', "
        "'plan:p-jun:v1:SA1:2026-06-10', 'N', 480, 480, true, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'actual', 'actual_attendance', 'leg-1', "
        "'legacy-custom-key-0610', 'N', 480, 480, true, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-06-14', '2026-06', 'plan', 'published_plan', 'p-jun', "
        "'plan:p-jun:v1:SA1:2026-06-14', 'N', 480, 480, true, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-06-14', '2026-06', 'actual', 'actual_attendance', 'leg-2', "
        "%s, 'N', 480, 480, true, true, true, %s)",
        (
            uuid7(),
            t,
            wa1,
            sa1_id,
            wa1,
            env["ha1"],
            uuid7(),
            t,
            wa1,
            sa1_id,
            wa1,
            env["ha1"],
            uuid7(),
            t,
            wa1,
            sa1_id,
            wa1,
            env["ha1"],
            uuid7(),
            t,
            wa1,
            sa1_id,
            wa1,
            f"actual:actual_attendance:leg-2:{sa1_id}:2026-06-14",
            env["ha1"],
        ),
    )

    claim = ha1_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa1), "settlement_month": "2026-06"},
    )
    assert claim.status_code == 200, claim.text
    # Strictly 2 nights total (1 for 06-10, 1 for 06-14), NEVER 4!
    assert claim.json()["total_night_count"] == 2
    assert claim.json()["total_base_amount_cents"] == 24000


def test_r3b_4_settled_month_legacy_gate_punch_checks_delta_night_count(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #4: Pre-upgrade 7-field settled-month gate punch linked ONLY to
    settlement_delta_record accepts identical replay and returns 409 when replayed with
    flipped `is_night`.
    """
    env = _seed_world(owner, client, "R3B遗留打卡夜班标志医院")
    t, wa1, sa1_id = env["tenant"], env["wa1"], env["sa1_id"]

    cin = datetime.fromisoformat("2026-05-10T22:00:00+08:00")
    cout = datetime.fromisoformat("2026-05-11T06:00:00+08:00")
    v1_sha = _attendance_punch_digest_v1(
        external_punch_id="P-SETTLED-V1-001",
        external_emp_no="EA001",
        staff_code="SA1",
        punch_type="work",
        shift_code="N",
        clock_in_at=cin,
        clock_out_at=cout,
    )
    batch_id = uuid7()
    punch_id = uuid7()
    delta_id = uuid7()

    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, status, created_by) VALUES "
        "(%s, %s, 'attendance_punch_sync', 'inbound', 'legacy-settled-b1', %s, "
        "'tenant', %s, 'completed', %s)",
        (batch_id, t, v1_sha, t, env["nd"]),
    )
    owner.execute(
        "INSERT INTO settlement_delta_record "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
        "original_record_id, original_record_kind, correction_key, delta_kind, "
        "delta_workload_minutes, delta_performance_minutes, delta_night_count, "
        "delta_amount_cents, reason, status, created_by) VALUES "
        "(%s, %s, %s, %s, %s, '2026-05', '2026-06', %s, 'attendance_punch', "
        "'att_late:P-SETTLED-V1-001', 'work_hours', 480, 480, 1, 0, '历史顺延', 'pending', %s)",
        (delta_id, t, wa1, sa1_id, wa1, punch_id, env["nd"]),
    )
    owner.execute(
        "INSERT INTO attendance_punch_record "
        "(id, tenant_id, batch_id, external_punch_id, source_channel, external_emp_no, "
        "staff_code, staff_id, staff_ward_id, ward_id, gate_device_id, punch_type, shift_code, "
        "clock_in_at, clock_out_at, worked_minutes, is_cross_midnight, attributed_work_date, "
        "settlement_month, payload_sha256, routing_mode, work_hour_entry_id, "
        "settlement_delta_id, created_by) VALUES "
        "(%s, %s, %s, 'P-SETTLED-V1-001', 'gate_api', 'EA001', 'SA1', %s, %s, %s, 'GATE-01', "
        "'work', 'N', %s, %s, 480, true, '2026-05-10', '2026-05', %s, 'settled_month_delta', "
        "NULL, %s, %s)",
        (punch_id, t, batch_id, sa1_id, wa1, wa1, cin, cout, v1_sha, delta_id, env["nd"]),
    )

    base_punch = {
        "external_punch_id": "P-SETTLED-V1-001",
        "external_emp_no": "EA001",
        "staff_code": "SA1",
        "gate_device_id": "GATE-01",
        "punch_type": "work",
        "shift_code": "N",
        "clock_in_at": "2026-05-10T22:00:00+08:00",
        "clock_out_at": "2026-05-11T06:00:00+08:00",
    }

    # Identical is_night=True (matches delta_night_count=1) -> 200 deduplicated
    r_ok = client.post(
        f"{API}/integrations/attendance/punches",
        headers=_hdr(env["nd_tok"]),
        json={
            "delivery_id": "settled-v1-replay-ok",
            "punches": [{**base_punch, "is_night": True}],
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["deduplicated_records"] == 1

    # Flipped is_night=False (mismatches delta_night_count=1) -> 409!
    r_bad = client.post(
        f"{API}/integrations/attendance/punches",
        headers=_hdr(env["nd_tok"]),
        json={
            "delivery_id": "settled-v1-replay-flip-night",
            "punches": [{**base_punch, "is_night": False}],
        },
    )
    assert_problem(r_bad, 409, "INTEGRATION_IDEMPOTENCY_CONFLICT")


def test_r3b_5_explain_mandatory_rest_exemption_matches_checker() -> None:
    """Item #5: explain() must NOT report a `prefer` preference as unmet on a mandatory-rest
    day (e.g. long_absences / outside employment), matching checker._preference().
    """
    d1 = date(2026, 7, 1)
    d2 = date(2026, 7, 2)
    parsed = parse_problem(
        {
            "schema_version": "nsched-problem/v1",
            "horizon": {"start": d1.isoformat(), "end": d2.isoformat()},
            "shift_types": [
                {
                    "code": "A",
                    "display_name": "白班",
                    "state": "work",
                    "segments": [{"start": "08:00", "end": "16:00"}],
                    "paid_minutes": 480,
                    "tags": ["day"],
                },
                {
                    "code": "OFF",
                    "display_name": "休",
                    "state": "rest",
                    "segments": [],
                    "paid_minutes": 0,
                    "tags": ["off"],
                },
            ],
            "staff": [
                {
                    "id": "S1",
                    "pools": ["rotating"],
                    "long_absences": [{"start": d1.isoformat(), "end": d1.isoformat()}],
                },
                {"id": "S2", "pools": ["rotating"]},
            ],
            "rules": [
                {
                    "id": "pref-s1-day",
                    "template": "T11",
                    "priority": "high",
                    "weight": 10,
                    "business_label": "希望上白班",
                    "params": {
                        "staff": {"ids": ["S1"]},
                        "dates": {},
                        "shifts": {"codes": ["A"]},
                        "kind": "prefer",
                    },
                }
            ],
        }
    )
    assert parsed.ok and parsed.problem is not None, parsed.issues
    problem = parsed.problem
    roster = {
        ("S1", d1): "OFF",  # mandatory rest due to long_absences -> exempted!
        ("S1", d2): "OFF",  # available day, wish NOT met!
        ("S2", d1): "A",
        ("S2", d2): "A",
    }

    # Verify checker.py itself exempts d1 and flags only d2
    ev = evaluate(problem, roster)
    pref_viols = list(ev.breaches.get("pref-s1-day", ()))
    assert [(v.staff_id, v.dates) for v in pref_viols] == [("S1", (d2,))]

    # explain() on mandatory-rest day d1 MUST NOT report unmet preference
    exp_d1 = explain(problem, roster, "S1", d1)
    assert all(r["kind"] != "preference" for r in exp_d1["reasons"]), exp_d1

    # explain() on available day d2 MUST report unmet preference
    exp_d2 = explain(problem, roster, "S1", d2)
    assert any(
        r["kind"] == "preference" and r["rule_id"] == "pref-s1-day" for r in exp_d2["reasons"]
    ), exp_d2


def _settle_ward_month(
    owner: psycopg.Connection,
    ward_api: Api,
    nd_api: Api,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID,
    actor_id: uuid.UUID,
    month: str,
    seed_date: str,
    seed_key: str,
) -> None:
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, 'plan', 'published_plan', 'seed-settle', "
        "%s, 'N', 480, 480, true, true, %s)",
        (uuid7(), tenant_id, ward_id, staff_id, ward_id, seed_date, month, seed_key, actor_id),
    )
    claim = ward_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(ward_id), "settlement_month": month},
    )
    assert claim.status_code == 200, claim.text
    cid = claim.json()["id"]
    assert (
        ward_api.post(
            f"/hours-payroll/night-claims/{cid}/submit", {"expected_version": 1}
        ).status_code
        == 200
    )
    assert (
        nd_api.post(
            f"/hours-payroll/night-claims/{cid}/approve", {"expected_version": 2}
        ).status_code
        == 200
    )
    assert (
        nd_api.post(
            f"/hours-payroll/night-claims/{cid}/settle", {"expected_version": 3}
        ).status_code
        == 200
    )


def _insert_and_publish_host_version(
    owner: psycopg.Connection,
    host_api: Api,
    *,
    tenant_id: uuid.UUID,
    host_ward_id: uuid.UUID,
    period_id: uuid.UUID,
    version: int,
    actor_id: uuid.UUID,
    sa2_shift_day0: str,
    ext_assignment: dict | None,
) -> None:
    assignments: list[dict] = [
        {
            "assignment_id": f"js-local-sa2-v{version}-0810",
            "staff": "SA2",
            "date": "2026-08-10",
            "slot": "primary",
            "shift_code": sa2_shift_day0,
            "paid_minutes": 480 if sa2_shift_day0 != "OFF" else 0,
            "segments": ([{"start": "08:00", "end": "16:00"}] if sa2_shift_day0 != "OFF" else []),
        },
        *[
            {
                "assignment_id": f"js-local-sa2-v{version}-08{day:02d}",
                "staff": "SA2",
                "date": f"2026-08-{day:02d}",
                "slot": "primary",
                "shift_code": "OFF",
                "paid_minutes": 0,
                "segments": [],
            }
            for day in range(11, 17)
        ],
    ]
    if ext_assignment is not None:
        assignments.append(ext_assignment)

    auth = (
        Jsonb(
            {
                "base_version": version - 1,
                "assignments": [
                    {"staff": "SA1", "date": "2026-08-10", "slot": "primary"},
                    {"staff": "SA2", "date": "2026-08-10", "slot": "primary"},
                ],
            }
        )
        if version > 1
        else None
    )
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, change_authorization, created_by) VALUES "
        "(%s, %s, %s, %s, %s, 'joint_solve', %s, %s, 0, 0, 0, 0, true, %s, %s)",
        (
            uuid7(),
            tenant_id,
            host_ward_id,
            period_id,
            version,
            Jsonb({"SA2": [sa2_shift_day0, "OFF", "OFF", "OFF", "OFF", "OFF", "OFF"]}),
            Jsonb(assignments),
            auth,
            actor_id,
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = %s, version = version + 1 WHERE id = %s",
        (version, period_id),
    )
    pub = host_api.post(
        f"/wards/{host_ward_id}/periods/{period_id}/publish",
        {"expected_version": version, "version": version},
    )
    assert pub.status_code == 200, pub.text


def test_r3_fix1_external_support_multi_republish_delta_accounting(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """R3-Fix 1 [P0]: Verify all 4 multi-republish scenarios when Home Ward A is settled:
    1. v1 before A settles -> A settles -> v2 removes nurse (-v1) -> v3 unrelated edit (0 delta!)
    2. A settles -> v1 (N, +480m/+1n) -> v2 (A, 480m/0n) -> emits 0m/-1n (net +480m/0n)
    3. A settles -> v1 (N, +480m/+1n) -> v2 removes nurse -> emits -480m/-1n (net 0m/0n)
    4. v1 (D_SHORT 360m/0n) before A settles -> A settles -> v2 (N 480m/1n, +120m/+1n)
       -> v3 reverts to D_SHORT -> emits -120m/-1n (net back to v1: 360m/0n)
    """

    def _setup_pair(tag: str) -> dict:
        env = _seed_world(owner, client, f"R3多版本差额_{tag}")
        t, da, wa1, wb1 = env["tenant"], env["da"], env["wa1"], env["wa2"]
        # Add a 360-minute day shift D_SHORT on Host Ward B for Scenario 4
        r_ds = env["ha2_api"].post(
            f"/wards/{wb1}/shift-types",
            {
                "code": "DS",
                "display_name": "短白班",
                "color": "#1677ff",
                "state": "work",
                "segments": [{"start": "08:00", "end": "14:00"}],
                "paid_minutes": 360,
                "tags": ["day"],
            },
        )
        assert r_ds.status_code == 201, r_ds.text
        assert (
            client.post(
                f"{API}/hours-payroll/night-standards",
                headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
                json={
                    "scope_level": "tenant",
                    "scope_id": str(t),
                    "shift_code": "N",
                    "staff_level": "*",
                    "unit_amount_cents": 12000,
                    "effective_from": "2026-01-01",
                },
            ).status_code
            == 201
        )
        owner.execute(
            "INSERT INTO staff_support_ward "
            "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (uuid7(), t, da, env["sa1_id"], wa1, wb1, env["nd"]),
        )
        p_b = (
            env["ha2_api"]
            .post(
                f"/wards/{wb1}/periods",
                {"start_date": "2026-08-10", "end_date": "2026-08-16"},
            )
            .json()
        )
        env["wb1"] = wb1
        env["p_b_id"] = uuid.UUID(p_b["id"])
        return env

    def _ext_n(env: dict, tag: str) -> dict:
        return {
            "assignment_id": f"ext-n-{tag}",
            "staff": "SA1",
            "staff_id": str(env["sa1_id"]),
            "home_ward_id": str(env["wa1"]),
            "is_external_support": True,
            "date": "2026-08-10",
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "paid_minutes": 480,
            "segments": [{"start": "22:00", "end": "06:00"}],
        }

    def _ext_a(env: dict, tag: str) -> dict:
        return {
            "assignment_id": f"ext-a-{tag}",
            "staff": "SA1",
            "staff_id": str(env["sa1_id"]),
            "home_ward_id": str(env["wa1"]),
            "is_external_support": True,
            "date": "2026-08-10",
            "slot": "primary",
            "shift_code": "A",
            "is_night": False,
            "paid_minutes": 480,
            "segments": [{"start": "08:00", "end": "16:00"}],
        }

    def _ext_ds(env: dict, tag: str) -> dict:
        return {
            "assignment_id": f"ext-ds-{tag}",
            "staff": "SA1",
            "staff_id": str(env["sa1_id"]),
            "home_ward_id": str(env["wa1"]),
            "is_external_support": True,
            "date": "2026-08-10",
            "slot": "primary",
            "shift_code": "DS",
            "is_night": False,
            "paid_minutes": 360,
            "segments": [{"start": "08:00", "end": "14:00"}],
        }

    def _deltas(env: dict) -> list[tuple[int, int, int]]:
        return owner.execute(
            "SELECT delta_workload_minutes, delta_performance_minutes, delta_night_count "
            "FROM settlement_delta_record "
            "WHERE tenant_id = %s AND ward_id = %s ORDER BY created_at ASC, id ASC",
            (env["tenant"], env["wa1"]),
        ).fetchall()

    # Scenario 1: v1 before A settles -> A settles -> v2 removes nurse -> v3 unrelated edit
    e1 = _setup_pair("s1")
    _insert_and_publish_host_version(
        owner,
        e1["ha2_api"],
        tenant_id=e1["tenant"],
        host_ward_id=e1["wb1"],
        period_id=e1["p_b_id"],
        version=1,
        actor_id=e1["ha2"],
        sa2_shift_day0="A",
        ext_assignment=_ext_n(e1, "v1"),
    )
    _settle_ward_month(
        owner,
        e1["ha1_api"],
        e1["nd_api"],
        tenant_id=e1["tenant"],
        ward_id=e1["wa1"],
        staff_id=e1["sa1_id"],
        actor_id=e1["ha1"],
        month="2026-08",
        seed_date="2026-08-05",
        seed_key="s1-seed",
    )
    _insert_and_publish_host_version(
        owner,
        e1["ha2_api"],
        tenant_id=e1["tenant"],
        host_ward_id=e1["wb1"],
        period_id=e1["p_b_id"],
        version=2,
        actor_id=e1["ha2"],
        sa2_shift_day0="A",
        ext_assignment=None,
    )
    assert _deltas(e1) == [(-480, -480, -1)], _deltas(e1)
    # v3 unrelated edit (SA2 changes A -> OFF, SA1 still absent) MUST emit 0 additional deltas!
    _insert_and_publish_host_version(
        owner,
        e1["ha2_api"],
        tenant_id=e1["tenant"],
        host_ward_id=e1["wb1"],
        period_id=e1["p_b_id"],
        version=3,
        actor_id=e1["ha2"],
        sa2_shift_day0="OFF",
        ext_assignment=None,
    )
    assert _deltas(e1) == [(-480, -480, -1)], _deltas(e1)

    # Scenario 2: A settles -> v1 (N, +480m/+1n) -> v2 (A, 480m/0n) => emits 0m/-1n (net +480m/0n)
    e2 = _setup_pair("s2")
    _settle_ward_month(
        owner,
        e2["ha1_api"],
        e2["nd_api"],
        tenant_id=e2["tenant"],
        ward_id=e2["wa1"],
        staff_id=e2["sa1_id"],
        actor_id=e2["ha1"],
        month="2026-08",
        seed_date="2026-08-05",
        seed_key="s2-seed",
    )
    _insert_and_publish_host_version(
        owner,
        e2["ha2_api"],
        tenant_id=e2["tenant"],
        host_ward_id=e2["wb1"],
        period_id=e2["p_b_id"],
        version=1,
        actor_id=e2["ha2"],
        sa2_shift_day0="A",
        ext_assignment=_ext_n(e2, "v1"),
    )
    assert _deltas(e2) == [(480, 480, 1)], _deltas(e2)
    _insert_and_publish_host_version(
        owner,
        e2["ha2_api"],
        tenant_id=e2["tenant"],
        host_ward_id=e2["wb1"],
        period_id=e2["p_b_id"],
        version=2,
        actor_id=e2["ha2"],
        sa2_shift_day0="A",
        ext_assignment=_ext_a(e2, "v2"),
    )
    d2 = _deltas(e2)
    assert d2 == [(480, 480, 1), (0, 0, -1)], d2
    assert (sum(x[0] for x in d2), sum(x[1] for x in d2), sum(x[2] for x in d2)) == (480, 480, 0)

    # Scenario 3: A settles -> v1 (N, +480m/+1n) -> v2 removes nurse => emits -480m/-1n (net 0/0)
    e3 = _setup_pair("s3")
    _settle_ward_month(
        owner,
        e3["ha1_api"],
        e3["nd_api"],
        tenant_id=e3["tenant"],
        ward_id=e3["wa1"],
        staff_id=e3["sa1_id"],
        actor_id=e3["ha1"],
        month="2026-08",
        seed_date="2026-08-05",
        seed_key="s3-seed",
    )
    _insert_and_publish_host_version(
        owner,
        e3["ha2_api"],
        tenant_id=e3["tenant"],
        host_ward_id=e3["wb1"],
        period_id=e3["p_b_id"],
        version=1,
        actor_id=e3["ha2"],
        sa2_shift_day0="A",
        ext_assignment=_ext_n(e3, "v1"),
    )
    assert _deltas(e3) == [(480, 480, 1)], _deltas(e3)
    _insert_and_publish_host_version(
        owner,
        e3["ha2_api"],
        tenant_id=e3["tenant"],
        host_ward_id=e3["wb1"],
        period_id=e3["p_b_id"],
        version=2,
        actor_id=e3["ha2"],
        sa2_shift_day0="A",
        ext_assignment=None,
    )
    d3 = _deltas(e3)
    assert d3 == [(480, 480, 1), (-480, -480, -1)], d3
    assert (sum(x[0] for x in d3), sum(x[1] for x in d3), sum(x[2] for x in d3)) == (0, 0, 0)

    # Scenario 4: v1 (DS 360m/0n) before A settles -> A settles -> v2 (N 480m/1n) -> v3 reverts DS
    e4 = _setup_pair("s4")
    _insert_and_publish_host_version(
        owner,
        e4["ha2_api"],
        tenant_id=e4["tenant"],
        host_ward_id=e4["wb1"],
        period_id=e4["p_b_id"],
        version=1,
        actor_id=e4["ha2"],
        sa2_shift_day0="A",
        ext_assignment=_ext_ds(e4, "v1"),
    )
    _settle_ward_month(
        owner,
        e4["ha1_api"],
        e4["nd_api"],
        tenant_id=e4["tenant"],
        ward_id=e4["wa1"],
        staff_id=e4["sa1_id"],
        actor_id=e4["ha1"],
        month="2026-08",
        seed_date="2026-08-05",
        seed_key="s4-seed",
    )
    _insert_and_publish_host_version(
        owner,
        e4["ha2_api"],
        tenant_id=e4["tenant"],
        host_ward_id=e4["wb1"],
        period_id=e4["p_b_id"],
        version=2,
        actor_id=e4["ha2"],
        sa2_shift_day0="A",
        ext_assignment=_ext_n(e4, "v2"),
    )
    assert _deltas(e4) == [(120, 120, 1)], _deltas(e4)
    _insert_and_publish_host_version(
        owner,
        e4["ha2_api"],
        tenant_id=e4["tenant"],
        host_ward_id=e4["wb1"],
        period_id=e4["p_b_id"],
        version=3,
        actor_id=e4["ha2"],
        sa2_shift_day0="A",
        ext_assignment=_ext_ds(e4, "v3"),
    )
    d4 = _deltas(e4)
    assert d4 == [(120, 120, 1), (-120, -120, -1)], d4
    assert (sum(x[0] for x in d4), sum(x[1] for x in d4), sum(x[2] for x in d4)) == (0, 0, 0)


def test_r3_fix2_external_support_sync_security_definer_hardening(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """R3-Fix 2 [P1]: Direct SQL Ward B caller passing wrong p_pub_ver, out-of-range date,
    mismatched month, or fabricated/tampered entry not matching published roster_version MUST
    raise 42501 and insert 0 rows into Home Ward A.
    """
    env = _seed_world(owner, client, "R3外援安全加固医院")
    t, da, wa1, wb1 = env["tenant"], env["da"], env["wa1"], env["wa2"]
    sa1_id, hb1_user = env["sa1_id"], env["ha2"]

    assert (
        client.post(
            f"{API}/hours-payroll/night-standards",
            headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t),
                "shift_code": "N",
                "staff_level": "*",
                "unit_amount_cents": 12000,
                "effective_from": "2026-01-01",
            },
        ).status_code
        == 201
    )
    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, da, sa1_id, wa1, wb1, env["nd"]),
    )
    _settle_ward_month(
        owner,
        env["ha1_api"],
        env["nd_api"],
        tenant_id=t,
        ward_id=wa1,
        staff_id=sa1_id,
        actor_id=env["ha1"],
        month="2026-08",
        seed_date="2026-08-05",
        seed_key="sec-seed",
    )

    p_b = (
        env["ha2_api"]
        .post(
            f"/wards/{wb1}/periods",
            {"start_date": "2026-08-10", "end_date": "2026-08-16"},
        )
        .json()
    )
    p_b_id = uuid.UUID(p_b["id"])
    # Publish v1 WITHOUT any external support nurse SA1!
    _insert_and_publish_host_version(
        owner,
        env["ha2_api"],
        tenant_id=t,
        host_ward_id=wb1,
        period_id=p_b_id,
        version=1,
        actor_id=hb1_user,
        sa2_shift_day0="A",
        ext_assignment=None,
    )

    base_forged_entry = {
        "staff_id": str(sa1_id),
        "home_ward_id": str(wa1),
        "work_date": "2026-08-10",
        "settlement_month": "2026-08",
        "idempotency_key": f"plan:{p_b_id}:v1:forged-1",
        "shift_code": "N",
        "workload_minutes": 480,
        "performance_minutes": 480,
        "is_night": True,
        "night_allowance_eligible": True,
        "overtime_eligible": False,
        "perf_eligible": True,
        "is_cross_midnight": True,
        "note": "forged",
    }

    bad_cases = [
        # 1. Wrong p_pub_ver (published_version is 1, caller passes 99)
        (99, []),
        # 2. Out-of-range work_date (2026-08-25 outside 2026-08-10..2026-08-16)
        (1, [{**base_forged_entry, "work_date": "2026-08-25"}]),
        # 3. Mismatched settlement_month (2026-10 for work_date 2026-08-10)
        (1, [{**base_forged_entry, "settlement_month": "2026-10"}]),
        # 4. Fabricated entry inside period range that does NOT exist in roster_version v1
        (1, [base_forged_entry]),
    ]

    with connect_dicts(app_dsn) as app_conn:
        for pub_ver, entries in bad_cases:
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_bad,
                app_conn.transaction(),
            ):
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', 'head_nurse', true), "
                    "set_config('app.actor_user_id', %s, true), "
                    "set_config('app.write_ward_ids', %s, true)",
                    (str(t), str(hb1_user), str(wb1)),
                )
                app_conn.execute(
                    "SELECT sync_external_support_published_hours(%s, %s, %s, %s)",
                    (wb1, p_b_id, pub_ver, Jsonb(entries)),
                )
            assert exc_bad.value.sqlstate == "42501"

    # Zero deltas and zero external work_hour_entry rows were inserted into Home Ward A!
    assert owner.execute(
        "SELECT count(*) FROM settlement_delta_record WHERE tenant_id = %s AND ward_id = %s",
        (t, wa1),
    ).fetchone() == (0,)
    assert owner.execute(
        "SELECT count(*) FROM work_hour_entry "
        "WHERE tenant_id = %s AND ward_id = %s AND staff_ward_id = %s",
        (t, wb1, wa1),
    ).fetchone() == (0,)

    # Also test tampered figures & omitted active external entry against published v2 with SA1 on N!
    _insert_and_publish_host_version(
        owner,
        env["ha2_api"],
        tenant_id=t,
        host_ward_id=wb1,
        period_id=p_b_id,
        version=2,
        actor_id=hb1_user,
        sa2_shift_day0="A",
        ext_assignment={
            "assignment_id": "sec-real-sa1-v2",
            "staff": "SA1",
            "staff_id": str(sa1_id),
            "home_ward_id": str(wa1),
            "is_external_support": True,
            "date": "2026-08-10",
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "paid_minutes": 480,
            "segments": [{"start": "22:00", "end": "06:00"}],
        },
    )
    deltas_before = owner.execute(
        "SELECT count(*) FROM settlement_delta_record WHERE tenant_id = %s AND ward_id = %s",
        (t, wa1),
    ).fetchone()
    assert deltas_before == (1,)

    v2_valid_entry = {
        **base_forged_entry,
        "idempotency_key": f"plan:{p_b_id}:v2:sec-real-sa1-v2",
    }
    v2_bad_cases = [
        # 5. Tampered workload_minutes (960 instead of 480)
        (
            2,
            [
                {
                    **base_forged_entry,
                    "idempotency_key": f"plan:{p_b_id}:v2:tamper",
                    "workload_minutes": 960,
                }
            ],
        ),
        # 6. Omitting existing active external assignment from v2 ('[]') to forge reversal
        (2, []),
        # 7a. Duplicate valid entry with identical idempotency_key (2x amplification attempt)
        (2, [v2_valid_entry, v2_valid_entry]),
        # 7b. Duplicate valid entry with distinct idempotency_keys (3x amplification attempt)
        (
            2,
            [
                {**v2_valid_entry, "idempotency_key": f"plan:{p_b_id}:v2:amp-1"},
                {**v2_valid_entry, "idempotency_key": f"plan:{p_b_id}:v2:amp-2"},
                {**v2_valid_entry, "idempotency_key": f"plan:{p_b_id}:v2:amp-3"},
            ],
        ),
    ]
    with connect_dicts(app_dsn) as app_conn:
        for pub_ver, entries in v2_bad_cases:
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_bad2,
                app_conn.transaction(),
            ):
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', 'head_nurse', true), "
                    "set_config('app.actor_user_id', %s, true), "
                    "set_config('app.write_ward_ids', %s, true)",
                    (str(t), str(hb1_user), str(wb1)),
                )
                app_conn.execute(
                    "SELECT sync_external_support_published_hours(%s, %s, %s, %s)",
                    (wb1, p_b_id, pub_ver, Jsonb(entries)),
                )
            assert exc_bad2.value.sqlstate == "42501"
    assert owner.execute(
        "SELECT count(*), coalesce(sum(delta_workload_minutes), 0), "
        "coalesce(sum(delta_night_count), 0) "
        "FROM settlement_delta_record WHERE tenant_id = %s AND ward_id = %s",
        (t, wa1),
    ).fetchone() == (1, 480, 1)

    # 8. Historical resync after support grant revocation MUST succeed (not crash 42501):
    #    revoke SA1's support grant to wb1, then call /hours-payroll/entries/sync-published on v2.
    owner.execute(
        "UPDATE staff_support_ward SET revoked_at = now() "
        "WHERE tenant_id = %s AND staff_id = %s AND support_ward_id = %s",
        (t, sa1_id, wb1),
    )
    r_resync = env["ha2_api"].post(
        "/hours-payroll/entries/sync-published",
        {"ward_id": str(wb1), "period_id": str(p_b_id)},
    )
    assert r_resync.status_code == 200, r_resync.text
    assert r_resync.json()["published_version"] == 2
    # Idempotent historical resync does not duplicate deltas
    assert owner.execute(
        "SELECT count(*), coalesce(sum(delta_workload_minutes), 0), "
        "coalesce(sum(delta_night_count), 0) "
        "FROM settlement_delta_record WHERE tenant_id = %s AND ward_id = %s",
        (t, wa1),
    ).fetchone() == (1, 480, 1)


def test_r3_fix4_consecutive_nights_not_collapsed_and_legacy_dedups(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """R3-Fix 4 [P1]:
    1. shift_end_date: planned night June 11 + unplanned cross-midnight manual actual_attendance
       (custom key) for June 10 created via current API -> MUST count as 2 nights (NOT 1).
    2. shift_start_date: planned night June 10 + unplanned manual actual_attendance (custom key)
       for June 11 created via current API -> MUST count as 2 nights (NOT 1).
    3. Legacy pre-0027 manual actual_attendance (work_date_attributed=false) for June 10
       (intra-month) AND May 31 (cross-month into 2026-06) + published_plan under shift_end_date
       -> MUST deduplicate to 1 night each!
    """
    # --- Case 1 & 3: shift_end_date ---
    env1 = _seed_world(owner, client, "R3连续夜班EndDate医院")
    t1, wa1, sa1_id = env1["tenant"], env1["wa1"], env1["sa1_id"]
    ha1_api: Api = env1["ha1_api"]
    assert (
        client.put(
            f"{API}/hours-payroll/rules",
            headers=_hdr(env1["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t1),
                "standard_day_minutes": 480,
                "comp_mode": "standard_hours",
                "cross_midnight_attribution": "shift_end_date",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"{API}/hours-payroll/night-standards",
            headers=_hdr(env1["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t1),
                "shift_code": "N",
                "staff_level": "*",
                "unit_amount_cents": 12000,
                "effective_from": "2026-01-01",
            },
        ).status_code
        == 201
    )

    # Planned night on June 11 (attributed to June 12 under shift_end_date)
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
        "is_cross_midnight, created_by) VALUES "
        "(%s, %s, %s, %s, %s, '2026-06-11', '2026-06', 'plan', 'published_plan', 'p-jun', "
        "'plan:p-jun:v1:SA1:2026-06-11', 'N', 480, 480, true, true, true, %s)",
        (uuid7(), t1, wa1, sa1_id, wa1, env1["ha1"]),
    )
    # Unplanned cross-midnight manual actual_attendance (custom key) for June 10 via current API
    r_man10 = ha1_api.post(
        "/hours-payroll/entries/supplement",
        {
            "ward_id": str(wa1),
            "staff_id": str(sa1_id),
            "work_date": "2026-06-10",
            "caliber": "actual",
            "source_kind": "actual_attendance",
            "source_entity_id": "manual-unplanned-0610",
            "shift_code": "N",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "is_night": True,
            "night_allowance_eligible": True,
            "is_cross_midnight": True,
            "idempotency_key": "custom-unplanned-night-0610",
        },
    )
    assert r_man10.status_code == 201, r_man10.text
    # Current API stores work_date = attr_date = 2026-06-11
    assert r_man10.json()["work_date"] == "2026-06-11"

    c1 = ha1_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa1), "settlement_month": "2026-06"},
    )
    assert c1.status_code == 200, c1.text
    # MUST count BOTH consecutive nights (June 10 unplanned + June 11 planned = 2)!
    assert c1.json()["total_night_count"] == 2, c1.json()
    assert c1.json()["total_base_amount_cents"] == 24000

    # Also verify legacy pre-0027 manual actual_attendance (work_date_attributed=false):
    # (a) intra-month June 20 + published_plan June 20 -> dedups to 1
    # (b) cross-month May 31 + published_plan May 31 (both in 2026-06) -> dedups to 1
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
        "is_cross_midnight, created_by) VALUES "
        "(%s, %s, %s, %s, %s, '2026-06-20', '2026-06', 'plan', 'published_plan', 'p-jun', "
        "'plan:p-jun:v1:SA1:2026-06-20', 'N', 480, 480, true, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-06-20', '2026-06', 'actual', 'actual_attendance', 'leg-20', "
        "'legacy-manual-0620', 'N', 480, 480, true, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-05-31', '2026-06', 'plan', 'published_plan', 'p-may', "
        "'plan:p-may:v1:SA1:2026-05-31', 'N', 480, 480, true, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-05-31', '2026-06', 'actual', 'actual_attendance', 'leg-531', "
        "'legacy-manual-0531', 'N', 480, 480, true, true, true, %s)",
        (
            uuid7(),
            t1,
            wa1,
            sa1_id,
            wa1,
            env1["ha1"],
            uuid7(),
            t1,
            wa1,
            sa1_id,
            wa1,
            env1["ha1"],
            uuid7(),
            t1,
            wa1,
            sa1_id,
            wa1,
            env1["ha1"],
            uuid7(),
            t1,
            wa1,
            sa1_id,
            wa1,
            env1["ha1"],
        ),
    )
    c1b = ha1_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa1), "settlement_month": "2026-06"},
    )
    assert c1b.status_code == 200, c1b.text
    # Total = 2 (June 10 & 11) + 1 (June 20 deduped) + 1 (May 31 deduped) = 4!
    assert c1b.json()["total_night_count"] == 4, c1b.json()

    # --- Case 2: shift_start_date ---
    env2 = _seed_world(owner, client, "R3连续夜班StartDate医院")
    t2, wa2, sa2_home_id = env2["tenant"], env2["wa1"], env2["sa1_id"]
    ha2_home_api: Api = env2["ha1_api"]
    assert (
        client.put(
            f"{API}/hours-payroll/rules",
            headers=_hdr(env2["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t2),
                "standard_day_minutes": 480,
                "comp_mode": "standard_hours",
                "cross_midnight_attribution": "shift_start_date",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"{API}/hours-payroll/night-standards",
            headers=_hdr(env2["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t2),
                "shift_code": "N",
                "staff_level": "*",
                "unit_amount_cents": 12000,
                "effective_from": "2026-01-01",
            },
        ).status_code
        == 201
    )

    # Planned night on June 10
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
        "is_cross_midnight, created_by) VALUES "
        "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'plan', 'published_plan', 'p-jun', "
        "'plan:p-jun:v1:SA1:2026-06-10', 'N', 480, 480, true, true, true, %s)",
        (uuid7(), t2, wa2, sa2_home_id, wa2, env2["ha1"]),
    )
    # Unplanned manual actual_attendance (custom key) for June 11 via current API
    r_man11 = ha2_home_api.post(
        "/hours-payroll/entries/supplement",
        {
            "ward_id": str(wa2),
            "staff_id": str(sa2_home_id),
            "work_date": "2026-06-11",
            "caliber": "actual",
            "source_kind": "actual_attendance",
            "source_entity_id": "manual-unplanned-0611",
            "shift_code": "N",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "is_night": True,
            "night_allowance_eligible": True,
            "is_cross_midnight": True,
            "idempotency_key": "custom-unplanned-night-0611",
        },
    )
    assert r_man11.status_code == 201, r_man11.text

    c2 = ha2_home_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa2), "settlement_month": "2026-06"},
    )
    assert c2.status_code == 200, c2.text
    # MUST count BOTH consecutive nights (June 10 planned + June 11 unplanned = 2)!
    assert c2.json()["total_night_count"] == 2, c2.json()
    assert c2.json()["total_base_amount_cents"] == 24000
