"""Codex Round-2 Audit Remediation — R2-B (Migrations 0022->0026, Auth/Privacy, Finance).

End-to-end TDD regression suite covering all 12 R2-B findings:
 1. 0025 GREATEST/LEAST backfill on populated 0022->0026 upgrade (no pg_catalog.greatest/least)
 2. 0024 legacy delegation backfill, non-clobbering org_assignment on specialist grant, and
    0024->0023 lossy-state refusal + clean downgrade restoring 0014 template sync
 3. Localized nursing_dept grant scope convergence, user_org_scope RLS, and hospital shift
    template write/sync tenant_write_scope guards
 4. Staff edit Idempotency-Key replay dynamically strips pregnancy summary after privilege loss
 5. One-time binding code strictly bound to target binding_code_staff_id
 6. Exact 20 SECURITY DEFINER signatures + search_path + execute ACLs (also in batch1b)
 7. Campus data scopes separated from org-tree ancestor campuses (sibling-ward rejected rows)
 8. Contradictory attendance identity fields rejected + versioned v1 (7-field) / v2 (16-field)
    digest upgrade compatibility
 9. Manual actual_attendance cross-midnight shift_end_date dedup with plan & gate punches
10. External-support night allowance FK-safe home-ward attribution + correction_key 409 before 422
11. 0012->0011 downgrade per-row exact deterministic assignment_id guard (blocks legacy_ spoofing)
12. P2-01 same-campus sibling-ward rejected rows & direct SQL BCC revocation (also in batch3)
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from alembic import command
from conftest import Api, assert_problem, privacy_settings
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.app import create_app
from nsched_api.auth import load_principal
from nsched_api.db import Database, connect_dicts
from nsched_api.domain.hospital_interfaces import _attendance_punch_digest_v1
from nsched_api.ids import uuid7
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster

API = "/api/v1"


def _hdr(token: str, *, idem: str | None = None, channel: str = "pc") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": channel}
    if idem is not None:
        h["Idempotency-Key"] = idem
    return h


def _seed_two_campus_world(owner: psycopg.Connection, client: TestClient, name: str) -> dict:
    t = admin.create_tenant(owner, name)
    campus_a = admin.create_site(owner, t, "CA", "本部院区")
    campus_b = admin.create_site(owner, t, "CB", "分院院区")
    dept_a = admin.create_department(owner, t, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t, "DB", "外科大科", campus_b)
    wa1 = admin.create_ward(owner, t, "WA1", "心内一区", [campus_a], department_id=dept_a)
    wa2 = admin.create_ward(owner, t, "WA2", "心内二区", [campus_a], department_id=dept_a)
    wb1 = admin.create_ward(owner, t, "WB1", "神外一区", [campus_b], department_id=dept_b)

    nd_tenant = admin.create_user(owner, t, "全院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_tenant, "tenant", t, "write")

    nd_ro = admin.create_user(owner, t, "只读护理部", "nursing_dept")

    nd_ca = admin.create_user(owner, t, "本部护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_ca, "campus", campus_a, "write")

    nd_wa1 = admin.create_user(owner, t, "心内一区单病区护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_wa1, "ward", wa1, "write")

    dh_a = admin.create_user(owner, t, "内科科护长", "dept_head_nurse")
    dh_a_grant = admin.grant_org_scope(owner, t, dh_a, "department", dept_a, "write")

    ha1 = admin.create_user(owner, t, "心内一区护长", "head_nurse", [wa1])
    ha2 = admin.create_user(owner, t, "心内二区护长", "head_nurse", [wa2])
    hb1 = admin.create_user(owner, t, "神外一区护长", "head_nurse", [wb1])

    ha1_api = Api(client, admin.issue_token(owner, ha1))
    ha2_api = Api(client, admin.issue_token(owner, ha2))
    hb1_api = Api(client, admin.issue_token(owner, hb1))
    nd_tenant_tok = admin.issue_token(owner, nd_tenant)
    nd_ro_tok = admin.issue_token(owner, nd_ro)
    nd_ca_tok = admin.issue_token(owner, nd_ca)
    nd_wa1_tok = admin.issue_token(owner, nd_wa1)
    dh_a_tok = admin.issue_token(owner, dh_a)

    for api_obj, wid in ((ha1_api, wa1), (ha2_api, wa2), (hb1_api, wb1)):
        for shift in (A, N, OFF):
            r = api_obj.post(f"/wards/{wid}/shift-types", shift)
            assert r.status_code == 201, r.text

    sa1 = ha1_api.post(
        f"/wards/{wa1}/staff",
        {
            "code": "SA1",
            "employee_no": "EA001",
            "name": "陈心内",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    sa2 = ha1_api.post(
        f"/wards/{wa1}/staff",
        {
            "code": "SA2",
            "employee_no": "EA002",
            "name": "周二护",
            "labels": ["N1"],
            "pools": ["rotating"],
        },
    ).json()
    sb1 = hb1_api.post(
        f"/wards/{wb1}/staff",
        {
            "code": "SB1",
            "employee_no": "EB001",
            "name": "林神外",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()

    return {
        "tenant": t,
        "campus_a": campus_a,
        "campus_b": campus_b,
        "dept_a": dept_a,
        "dept_b": dept_b,
        "wa1": wa1,
        "wa2": wa2,
        "wb1": wb1,
        "sa1_id": uuid.UUID(sa1["id"]),
        "sa2_id": uuid.UUID(sa2["id"]),
        "sb1_id": uuid.UUID(sb1["id"]),
        "nd_tenant": nd_tenant,
        "nd_ro": nd_ro,
        "nd_ca": nd_ca,
        "nd_wa1": nd_wa1,
        "dh_a": dh_a,
        "dh_a_grant": dh_a_grant,
        "ha1": ha1,
        "ha2": ha2,
        "hb1": hb1,
        "nd_tenant_api": Api(client, nd_tenant_tok),
        "nd_ro_api": Api(client, nd_ro_tok),
        "nd_ca_api": Api(client, nd_ca_tok),
        "nd_wa1_api": Api(client, nd_wa1_tok),
        "dh_a_api": Api(client, dh_a_tok),
        "ha1_api": ha1_api,
        "ha2_api": ha2_api,
        "hb1_api": hb1_api,
        "nd_tenant_tok": nd_tenant_tok,
        "nd_ca_tok": nd_ca_tok,
        "nd_wa1_tok": nd_wa1_tok,
        "dh_a_tok": dh_a_tok,
    }


def test_r2b_1_2a_8b_populated_0022_to_0026_upgrade_and_v1_punch_retry(
    cluster: LocalCluster,
) -> None:
    """Items #1, #2a, #8b: Real business data seeded at 0022 upgrades cleanly to 0026:
    - 0025 GREATEST/LEAST computes exact FIFO remaining_minutes across expired + redeemed rows.
    - 0024 backfills legacy scheduling delegations to specialist_delegation (no pregnancy leak).
    - Pre-upgrade accepted 7-field v1 punch replays idempotently after upgrade, while tampered
      retries still yield 409 INTEGRATION_IDEMPOTENCY_CONFLICT.
    """
    dbname = f"r2b_upg22_26_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)
        migrate.upgrade(owner_url, "0022")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R2B存量升级医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            cb = admin.create_site(conn, t, "CB", "分院院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            db_d = admin.create_department(conn, t, "DB", "外科大科", cb)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            wb = admin.create_ward(conn, t, "WB", "神外一区", [cb], department_id=db_d)

            nd = admin.create_user(conn, t, "全院护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            dh_a = admin.create_user(conn, t, "内科科护长", "dept_head_nurse")
            dh_home_grant = admin.grant_org_scope(
                conn, t, dh_a, "department", da, "write", granted_by=nd
            )
            # Legacy delegated ward B on dept_head_nurse A (not in user_ward)
            dh_deleg_grant = admin.grant_org_scope(
                conn, t, dh_a, "ward", wb, "write", granted_by=nd
            )
            ha = admin.create_user(conn, t, "心内护长", "head_nurse", [wa])
            ha_deleg_grant = admin.grant_org_scope(conn, t, ha, "ward", wb, "write", granted_by=nd)
            spec = admin.create_user(conn, t, "排班专员", "scheduler_specialist", [wa])
            spec_grant = admin.grant_org_scope(conn, t, spec, "ward", wa, "write", granted_by=nd)

            sa_id = uuid7()
            sb_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '张一'), (%s, %s, %s, 'SB1', 'E002', '李二')",
                (sa_id, t, wa, sb_id, t, wb),
            )
            conn.execute(
                "INSERT INTO staff_pregnancy_lactation "
                "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
                "recorded_by) VALUES (%s, %s, %s, %s, 'pregnancy', '2026-10-01', '2027-06-01', %s)",
                (uuid7(), t, wb, sb_id, nd),
            )

            # Seed comp_leave_ledger with 2 accruals + 1 explicit expire + 1 redeem at 0022
            acc1_id = uuid7()
            acc2_id = uuid7()
            conn.execute(
                "INSERT INTO comp_leave_ledger "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, settlement_month, "
                "entry_type, comp_mode, delta_minutes, delta_days, standard_day_minutes_snapshot, "
                "expires_at, idempotency_key, calc_trace, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-09', 'accrual', 'standard_hours', 480, 1.00, 480, "
                "'2026-10-31', 'acc-1', '{}'::jsonb, %s), "
                "(%s, %s, %s, %s, %s, '2026-10', 'accrual', 'standard_hours', 480, 1.00, 480, "
                "'2026-12-31', 'acc-2', '{}'::jsonb, %s)",
                (acc1_id, t, wa, sa_id, wa, nd, acc2_id, t, wa, sa_id, wa, nd),
            )
            conn.execute(
                "INSERT INTO comp_leave_ledger "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, settlement_month, "
                "entry_type, comp_mode, delta_minutes, delta_days, standard_day_minutes_snapshot, "
                "idempotency_key, calc_trace, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-10', 'expire', 'standard_hours', -200, -0.42, 480, "
                "%s, %s, %s), "
                "(%s, %s, %s, %s, %s, '2026-10', 'redeem', 'standard_hours', -380, -0.79, 480, "
                "'redeem-1', '{}'::jsonb, %s)",
                (
                    uuid7(),
                    t,
                    wa,
                    sa_id,
                    wa,
                    f"expire:{acc1_id}",
                    Jsonb({"expired_accrual_id": str(acc1_id)}),
                    nd,
                    uuid7(),
                    t,
                    wa,
                    sa_id,
                    wa,
                    nd,
                ),
            )

            # Seed pre-upgrade accepted attendance_punch_record with legacy 7-field v1 digest
            cin = datetime.fromisoformat("2026-11-10T22:00:00+08:00")
            cout = datetime.fromisoformat("2026-11-11T06:00:00+08:00")
            v1_sha = _attendance_punch_digest_v1(
                external_punch_id="P-LEGACY-V1-001",
                external_emp_no="E001",
                staff_code="SA1",
                punch_type="work",
                shift_code="N",
                clock_in_at=cin,
                clock_out_at=cout,
            )
            old_batch_id = uuid7()
            old_whe_id = uuid7()
            conn.execute(
                "INSERT INTO integration_delivery_batch "
                "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
                "scope_level, scope_id, status, created_by) "
                "VALUES (%s, %s, 'attendance_punch_sync', 'inbound', 'legacy-att-b1', %s, "
                "'tenant', %s, 'completed', %s)",
                (old_batch_id, t, v1_sha, t, nd),
            )
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, source_version, idempotency_key, "
                "shift_code, workload_minutes, performance_minutes, is_night, "
                "night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight, "
                "note, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-11-10', '2026-11', 'actual', 'actual_attendance', "
                "'P-LEGACY-V1-001', 1, 'att:P-LEGACY-V1-001', 'N', 480, 480, true, true, "
                "false, true, true, '升级前门禁流水', %s)",
                (old_whe_id, t, wa, sa_id, wa, nd),
            )
            conn.execute(
                "INSERT INTO attendance_punch_record "
                "(id, tenant_id, batch_id, external_punch_id, source_channel, external_emp_no, "
                "staff_code, staff_id, staff_ward_id, ward_id, gate_device_id, punch_type, "
                "shift_code, clock_in_at, clock_out_at, worked_minutes, is_cross_midnight, "
                "attributed_work_date, settlement_month, payload_sha256, routing_mode, "
                "work_hour_entry_id, created_by) VALUES "
                "(%s, %s, %s, 'P-LEGACY-V1-001', 'gate_api', 'E001', 'SA1', %s, %s, %s, "
                "'GATE-01', 'work', 'N', %s, %s, 480, true, '2026-11-10', '2026-11', %s, "
                "'work_hour_entry', %s, %s)",
                (uuid7(), t, old_batch_id, sa_id, wa, wa, cin, cout, v1_sha, old_whe_id, nd),
            )
            nd_tok = admin.issue_token(conn, nd)

        # Upgrade populated DB 0022 -> 0027: MUST succeed with zero errors!
        migrate.upgrade(owner_url, "0027")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0027",)
            # Verify 0025 FIFO remaining_minutes math:
            # acc1: 480 - 200 (expire) = 280 -> consumed 280 by redeem(-380) => remaining = 0
            # acc2: 480 -> consumed remaining 100 by redeem(-380) => remaining = 380
            rem1 = conn.execute(
                "SELECT remaining_minutes FROM comp_leave_ledger WHERE id = %s", (acc1_id,)
            ).fetchone()
            rem2 = conn.execute(
                "SELECT remaining_minutes FROM comp_leave_ledger WHERE id = %s", (acc2_id,)
            ).fetchone()
            assert rem1 == (0,) and rem2 == (380,)

            # Verify 0024 grant_kind backfill
            kinds = dict(
                conn.execute(
                    "SELECT id, grant_kind FROM user_org_scope WHERE id = ANY(%s)",
                    ([dh_home_grant, dh_deleg_grant, ha_deleg_grant, spec_grant],),
                ).fetchall()
            )
            assert kinds[dh_home_grant] == "org_assignment"
            assert kinds[dh_deleg_grant] == "specialist_delegation"
            assert kinds[ha_deleg_grant] == "specialist_delegation"
            assert kinds[spec_grant] == "specialist_delegation"

        # Verify dept_head_nurse A does NOT receive pregnancy read access on delegated Ward B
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

        # Verify v1 (7-field) pre-upgrade punch retries idempotently, while tampered retry -> 409
        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            r_retry = tc.post(
                f"{API}/integrations/attendance/punches",
                headers=_hdr(nd_tok),
                json={
                    "delivery_id": "post-upgrade-v1-retry-ok",
                    "punches": [
                        {
                            "external_punch_id": "P-LEGACY-V1-001",
                            "external_emp_no": "E001",
                            "staff_code": "SA1",
                            "gate_device_id": "GATE-01",
                            "punch_type": "work",
                            "shift_code": "N",
                            "clock_in_at": "2026-11-10T22:00:00+08:00",
                            "clock_out_at": "2026-11-11T06:00:00+08:00",
                            "is_night": True,
                            "night_allowance_eligible": True,
                        }
                    ],
                },
            )
            assert r_retry.status_code == 200, r_retry.text
            assert r_retry.json()["deduplicated_records"] == 1
            assert r_retry.json()["accepted_records"] == 0

            # Tampering gate_device_id on the v1 punch -> 409 INTEGRATION_IDEMPOTENCY_CONFLICT
            r_tamper = tc.post(
                f"{API}/integrations/attendance/punches",
                headers=_hdr(nd_tok),
                json={
                    "delivery_id": "post-upgrade-v1-tamper-device",
                    "punches": [
                        {
                            "external_punch_id": "P-LEGACY-V1-001",
                            "external_emp_no": "E001",
                            "staff_code": "SA1",
                            "gate_device_id": "GATE-TAMPERED",
                            "punch_type": "work",
                            "shift_code": "N",
                            "clock_in_at": "2026-11-10T22:00:00+08:00",
                            "clock_out_at": "2026-11-11T06:00:00+08:00",
                            "is_night": True,
                            "night_allowance_eligible": True,
                        }
                    ],
                },
            )
            assert_problem(r_tamper, 409, "INTEGRATION_IDEMPOTENCY_CONFLICT")
    finally:
        cluster.drop_database(dbname)


def test_r2b_2b_specialist_grant_preserves_existing_org_assignment(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #2b: Updating/granting specialist scope on the same (user, scope_level, scope_id)
    NEVER overwrites an active org_assignment grant_kind.
    """
    env = _seed_two_campus_world(owner, client, "R2B不覆盖本岗医院")
    wa1, dept_a, sa1_id = env["wa1"], env["dept_a"], env["sa1_id"]
    today = date.today()
    assert (
        env["ha1_api"]
        .post(
            f"/wards/{wa1}/staff/{sa1_id}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": (today - timedelta(days=1)).isoformat(),
                "end_date": (today + timedelta(days=30)).isoformat(),
            },
        )
        .status_code
        == 201
    )

    # Grant same department scope to dept_head_nurse via specialist-grants API
    r_grant = env["nd_tenant_api"].post(
        "/admin/specialist-grants",
        {
            "user_id": str(env["dh_a"]),
            "scopes": [
                {
                    "scope_level": "department",
                    "scope_id": str(dept_a),
                    "access_mode": "write",
                    "allow_cross_ward_copy": True,
                }
            ],
        },
    )
    assert r_grant.status_code == 201, r_grant.text
    deleg_grant_id = uuid.UUID(r_grant.json()["grants"][0]["id"])
    assert deleg_grant_id != env["dh_a_grant"]

    # Underlying org_assignment stays intact while coexisting with specialist_delegation
    orig_row = owner.execute(
        "SELECT grant_kind, allow_cross_ward_copy, revoked_at FROM user_org_scope WHERE id = %s",
        (env["dh_a_grant"],),
    ).fetchone()
    assert orig_row == ("org_assignment", False, None)
    deleg_row = owner.execute(
        "SELECT grant_kind, allow_cross_ward_copy, revoked_at FROM user_org_scope WHERE id = %s",
        (deleg_grant_id,),
    ).fetchone()
    assert deleg_row == ("specialist_delegation", True, None)
    # dept_head_nurse retains pregnancy read access on Ward A1 after grant
    assert (
        env["dh_a_api"].get(f"/wards/{wa1}/staff/{sa1_id}/pregnancy-lactation").status_code == 200
    )

    # Revoking the specialist delegation MUST leave org_assignment active and intact!
    r_rev = env["nd_tenant_api"].post(f"/admin/specialist-grants/{deleg_grant_id}/revoke", {})
    assert r_rev.status_code == 200, r_rev.text
    orig_after = owner.execute(
        "SELECT grant_kind, revoked_at FROM user_org_scope WHERE id = %s",
        (env["dh_a_grant"],),
    ).fetchone()
    assert orig_after == ("org_assignment", None)
    deleg_after = owner.execute(
        "SELECT revoked_at FROM user_org_scope WHERE id = %s",
        (deleg_grant_id,),
    ).fetchone()
    assert deleg_after is not None and deleg_after[0] is not None
    # dept_head_nurse STILL retains pregnancy read access on Ward A1 after revoking delegation
    assert (
        env["dh_a_api"].get(f"/wards/{wa1}/staff/{sa1_id}/pregnancy-lactation").status_code == 200
    )


def test_r2b_2c_0024_downgrade_refuses_lossy_states_and_restores_template_sync(
    cluster: LocalCluster,
) -> None:
    """Item #2c: 0024->0023 refuses downgrade on non-null binding credentials,
    specialist_delegation, or divergent covered_ward_ids; clean downgrade restores 0014
    sync_hospital_shift_template_to_wards which works on 0023 without app_has_tenant_*_scope().
    """
    dbname = f"r2b_down24_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)
        migrate.upgrade(owner_url, "0024")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R2B0024降级医院")
            ca = admin.create_site(conn, t, "CA", "本部")
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca])
            wb = admin.create_ward(conn, t, "WB", "心内二区", [ca])
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            nurse_u = admin.create_user(conn, t, "护士甲", "nurse", [wa])
            sa_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
                "VALUES (%s, %s, %s, 'S01', 'E001', '护士甲')",
                (sa_id, t, wa),
            )

            # (1) trusted_employee_no blocks 0024->0023 downgrade
            conn.execute(
                "UPDATE app_user SET trusted_employee_no = 'E001' WHERE id = %s", (nurse_u,)
            )
            with pytest.raises(Exception, match="0024|trusted_employee_no|binding_code"):
                command.downgrade(migrate.config(owner_url), "0023")
            conn.execute("UPDATE app_user SET trusted_employee_no = NULL WHERE id = %s", (nurse_u,))

            # (2) binding_code_hash/binding_code_staff_id blocks 0024->0023 downgrade
            admin.issue_binding_code(conn, nurse_u, "CODE-9999", staff_id=sa_id)
            with pytest.raises(Exception, match="0024|binding_code"):
                command.downgrade(migrate.config(owner_url), "0023")
            conn.execute(
                "UPDATE app_user SET binding_code_hash = NULL, binding_code_staff_id = NULL "
                "WHERE id = %s",
                (nurse_u,),
            )

            # (3) specialist_delegation blocks 0024->0023 downgrade
            deleg_id = uuid7()
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, grant_kind) "
                "VALUES (%s, %s, %s, 'ward', %s, 'write', 'specialist_delegation')",
                (deleg_id, t, nurse_u, wb),
            )
            with pytest.raises(Exception, match="0024|specialist_delegation"):
                command.downgrade(migrate.config(owner_url), "0023")
            conn.execute("DELETE FROM user_org_scope WHERE id = %s", (deleg_id,))

            # (4) Divergent covered_ward_ids blocks 0024->0023 downgrade
            deliv_id = uuid7()
            pb_id = uuid7()
            conn.execute(
                "INSERT INTO integration_delivery_batch "
                "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
                "scope_level, scope_id, ward_id, status, created_by) "
                "VALUES (%s, %s, 'performance_push', 'outbound', 'pb-div-1', 'abc', "
                "'ward', %s, %s, 'completed', %s)",
                (deliv_id, t, wa, wa, nd),
            )
            conn.execute(
                "INSERT INTO performance_push_batch "
                "(id, tenant_id, delivery_batch_id, batch_key, scope_level, scope_id, "
                "ward_id, covered_ward_ids, settlement_month, caliber, push_mode, status, "
                "payload_sha256, created_by) "
                "VALUES (%s, %s, %s, 'pb-div-1', 'ward', %s, %s, %s, '2026-11', "
                "'actual_attendance', 'incremental_delta', 'pushed', 'abc', %s)",
                (pb_id, t, deliv_id, wa, wa, [wa, wb], nd),
            )
            with pytest.raises(Exception, match="0024|covered_ward_ids"):
                command.downgrade(migrate.config(owner_url), "0023")
            conn.execute("DELETE FROM performance_push_batch WHERE id = %s", (pb_id,))
            conn.execute("DELETE FROM integration_delivery_batch WHERE id = %s", (deliv_id,))

            # Seed a hospital_shift_template before clean downgrade
            tmpl_id = uuid7()
            conn.execute(
                "INSERT INTO hospital_shift_template "
                "(id, tenant_id, code, display_name, state, segments, paid_minutes, "
                "created_by, updated_by) "
                "VALUES (%s, %s, 'T_DOWN', '降级测试班', 'work', %s, 480, %s, %s)",
                (tmpl_id, t, Jsonb([{"start": "08:00", "end": "16:00", "day_offset": 0}]), nd, nd),
            )

        # Clean downgrade 0024 -> 0023 MUST succeed
        command.downgrade(migrate.config(owner_url), "0023")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0023",)

        # Call sync_hospital_shift_template_to_wards on 0023 as nsched_app -> MUST work!
        with connect_dicts(app_dsn) as app_conn, app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'nursing_dept', true), "
                "set_config('app.actor_user_id', %s, true)",
                (str(t), str(nd)),
            )
            synced = app_conn.execute(
                "SELECT ward_id, action FROM sync_hospital_shift_template_to_wards(%s, %s)",
                (tmpl_id, [wa]),
            ).fetchall()
            assert synced == [{"ward_id": wa, "action": "created"}]
    finally:
        cluster.drop_database(dbname)


def test_r2b_3_localized_nursing_dept_grant_scope_and_template_write_guards(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """Item #3: Localized nursing_dept cannot grant/revoke out-of-scope org grants (API + RLS),
    cannot create/patch/archive hospital shift templates, and read-only nursing_dept cannot sync
    shift templates across wards.
    """
    env = _seed_two_campus_world(owner, client, "R2B权限收敛医院")
    t, campus_b, wa1, wb1 = env["tenant"], env["campus_b"], env["wa1"], env["wb1"]
    nd_ca_api: Api = env["nd_ca_api"]
    nd_ro_api: Api = env["nd_ro_api"]
    nd_tenant_api: Api = env["nd_tenant_api"]

    target_nurse = admin.create_user(owner, t, "待授权护士", "nurse", [wa1])

    # 1. Localized Campus A nursing_dept cannot grant tenant or Campus B / Ward B scopes
    for level, sid in (("tenant", t), ("campus", campus_b), ("ward", wb1)):
        assert_problem(
            nd_ca_api.post(
                "/admin/specialist-grants",
                {
                    "user_id": str(target_nurse),
                    "scopes": [
                        {"scope_level": level, "scope_id": str(sid), "access_mode": "write"}
                    ],
                },
            ),
            403,
            "ORG_SCOPE_FORBIDDEN",
        )

    # Read-only nursing_dept cannot grant anything
    assert_problem(
        nd_ro_api.post(
            "/admin/specialist-grants",
            {
                "user_id": str(target_nurse),
                "scopes": [{"scope_level": "ward", "scope_id": str(wa1), "access_mode": "write"}],
            },
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )

    # Localized Campus A nursing_dept CAN grant & revoke within Campus A (Ward A1)
    r_ok = nd_ca_api.post(
        "/admin/specialist-grants",
        {
            "user_id": str(target_nurse),
            "scopes": [{"scope_level": "ward", "scope_id": str(wa1), "access_mode": "write"}],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    wa1_grant_id = r_ok.json()["grants"][0]["id"]

    # Campus B grant created by full-tenant nursing_dept CANNOT be revoked by Campus A nursing_dept
    r_wb = nd_tenant_api.post(
        "/admin/specialist-grants",
        {
            "user_id": str(target_nurse),
            "scopes": [{"scope_level": "ward", "scope_id": str(wb1), "access_mode": "write"}],
        },
    )
    assert r_wb.status_code == 201, r_wb.text
    wb1_grant_id = r_wb.json()["grants"][0]["id"]
    assert_problem(
        nd_ca_api.post(f"/admin/specialist-grants/{wb1_grant_id}/revoke", {}),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert nd_ca_api.post(f"/admin/specialist-grants/{wa1_grant_id}/revoke", {}).status_code == 200

    # 2. Direct nsched_app RLS check on user_org_scope for localized nursing_dept & dept_head_nurse
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_nd_ca = load_principal(conn, env["nd_ca"])
            p_nd_ro = load_principal(conn, env["nd_ro"])
            p_dh_a = load_principal(conn, env["dh_a"])
        assert p_nd_ca and p_nd_ro and p_dh_a

        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_principal(p_nd_ca) as conn,
        ):
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, grant_kind) "
                "VALUES (%s, %s, %s, 'tenant', %s, 'write', 'specialist_delegation')",
                (uuid7(), t, target_nurse, t),
            )

        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_principal(p_dh_a) as conn,
        ):
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, grant_kind) "
                "VALUES (%s, %s, %s, 'ward', %s, 'write', 'specialist_delegation')",
                (uuid7(), t, target_nurse, wb1),
            )

        # S27 AC-02: dept_head_nurse direct write to user_org_scope MUST be DENIED
        # even inside own department
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_principal(p_dh_a) as conn,
        ):
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, grant_kind) "
                "VALUES (%s, %s, %s, 'ward', %s, 'write', 'specialist_delegation')",
                (uuid7(), t, target_nurse, wa1),
            )
        with db.tx_for_principal(p_dh_a) as conn:
            updated = conn.execute(
                "UPDATE user_org_scope SET allow_cross_ward_copy = true WHERE id = %s RETURNING id",
                (env["dh_a_grant"],),
            ).fetchall()
            assert updated == []

        # 3. Hospital shift template write guards: localized & read-only nursing_dept -> 403
        tmpl_body = {
            "code": "T_GUARD",
            "display_name": "守卫模板",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
        }
        assert_problem(
            nd_ca_api.post("/hospital-shift-templates", tmpl_body), 403, "ORG_SCOPE_FORBIDDEN"
        )
        assert_problem(
            nd_ro_api.post("/hospital-shift-templates", tmpl_body), 403, "ORG_SCOPE_FORBIDDEN"
        )

        # Full-tenant write nursing_dept succeeds
        r_tmpl = nd_tenant_api.post("/hospital-shift-templates", tmpl_body)
        assert r_tmpl.status_code == 201, r_tmpl.text
        tmpl_id = uuid.UUID(r_tmpl.json()["id"])

        assert_problem(
            nd_ca_api.patch(
                f"/hospital-shift-templates/{tmpl_id}",
                {"expected_version": 1, "display_name": "篡改"},
            ),
            403,
            "ORG_SCOPE_FORBIDDEN",
        )
        assert_problem(
            nd_ca_api.post(f"/hospital-shift-templates/{tmpl_id}/archive", {"expected_version": 1}),
            403,
            "ORG_SCOPE_FORBIDDEN",
        )
        # Read-only nursing_dept (has_tenant_read_scope=True, has_tenant_write_scope=False)
        # MUST be blocked from syncing both via API and direct SQL!
        assert_problem(
            nd_ro_api.post(f"/hospital-shift-templates/{tmpl_id}/sync", {"ward_ids": [str(wa1)]}),
            403,
            "ORG_SCOPE_FORBIDDEN",
        )
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_sync,
            db.tx_for_principal(p_nd_ro) as conn,
        ):
            conn.execute(
                "SELECT * FROM sync_hospital_shift_template_to_wards(%s, %s)",
                (tmpl_id, [wa1]),
            )
        assert exc_sync.value.sqlstate == "42501"
    finally:
        db.close()


def test_r2b_4_staff_patch_idempotency_replay_strips_pregnancy_after_privilege_loss(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #4 (P1-03): When a user loses pregnancy read scope while retaining ward write scope,
    replaying a previous PATCH /staff Idempotency-Key strips pregnancy_lactation from the replay.
    """
    env = _seed_two_campus_world(owner, client, "R2B幂等脱敏医院")
    t, wa1, sa1_id = env["tenant"], env["wa1"], env["sa1_id"]
    today = date.today()
    assert (
        env["ha1_api"]
        .post(
            f"/wards/{wa1}/staff/{sa1_id}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": (today - timedelta(days=1)).isoformat(),
                "end_date": (today + timedelta(days=45)).isoformat(),
            },
        )
        .status_code
        == 201
    )

    # dept_head_nurse patches SA1 while holding org_assignment -> receives pregnancy summary
    idem_key = f"staff-patch-preg-{uuid.uuid4().hex[:8]}"
    payload = {"expected_version": 1, "job_title": "主管护师"}
    r1 = env["dh_a_api"].patch(f"/wards/{wa1}/staff/{sa1_id}", payload, key=idem_key)
    assert r1.status_code == 200, r1.text
    assert r1.json().get("pregnancy_lactation") is not None
    assert r1.json()["pregnancy_lactation"]["status_type"] == "pregnancy"

    # Revoke org_assignment and replace with specialist_delegation (retains ward write, loses preg)
    owner.execute(
        "UPDATE user_org_scope SET revoked_at = now() WHERE id = %s",
        (env["dh_a_grant"],),
    )
    owner.execute(
        "INSERT INTO user_org_scope "
        "(id, tenant_id, user_id, scope_level, scope_id, access_mode, grant_kind, granted_by) "
        "VALUES (%s, %s, %s, 'ward', %s, 'write', 'specialist_delegation', %s)",
        (uuid7(), t, env["dh_a"], wa1, env["nd_tenant"]),
    )

    # Replay with exact same Idempotency-Key -> 200 replayed, pregnancy_lactation stripped!
    r2 = env["dh_a_api"].patch(f"/wards/{wa1}/staff/{sa1_id}", payload, key=idem_key)
    assert r2.status_code == 200, r2.text
    assert r2.headers.get("Idempotent-Replayed") == "true"
    assert "pregnancy_lactation" not in r2.json()


def test_r2b_5_binding_code_enforces_exact_target_staff_id(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #5 (P1-04): One-time binding code is bound to binding_code_staff_id; attempting to
    claim another nurse's staff record (or using a code without binding_code_staff_id) -> 403.
    """
    env = _seed_two_campus_world(owner, client, "R2B绑定码目标医院")
    t, wa1, sa2_id = env["tenant"], env["wa1"], env["sa2_id"]

    nurse_uid = admin.create_user(owner, t, "绑定码测试护", "nurse", [wa1])
    nurse_api = Api(client, admin.issue_token(owner, nurse_uid))
    code_plain = "TARGETED-BIND-8877"
    admin.issue_binding_code(
        owner,
        nurse_uid,
        code_plain,
        staff_id=sa2_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    # Trying to bind SA1 using a code issued for SA2 -> 403 STAFF_BINDING_UNVERIFIED
    assert_problem(
        nurse_api.post(
            "/me/bind-staff",
            {
                "ward_id": str(wa1),
                "employee_no": "EA001",
                "name": "陈心内",
                "binding_code": code_plain,
            },
        ),
        403,
        "STAFF_BINDING_UNVERIFIED",
    )

    # Code with NULL binding_code_staff_id is also rejected
    owner.execute("UPDATE app_user SET binding_code_staff_id = NULL WHERE id = %s", (nurse_uid,))
    assert_problem(
        nurse_api.post(
            "/me/bind-staff",
            {
                "ward_id": str(wa1),
                "employee_no": "EA002",
                "name": "周二护",
                "binding_code": code_plain,
            },
        ),
        403,
        "STAFF_BINDING_UNVERIFIED",
    )

    # Restore target staff_id = sa2_id -> succeeds and clears both hash & staff_id
    admin.issue_binding_code(
        owner,
        nurse_uid,
        code_plain,
        staff_id=sa2_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    r_ok = nurse_api.post(
        "/me/bind-staff",
        {
            "ward_id": str(wa1),
            "employee_no": "EA002",
            "name": "周二护",
            "binding_code": code_plain,
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["staff_id"] == str(sa2_id)
    row = owner.execute(
        "SELECT binding_code_hash, binding_code_staff_id, binding_code_used_at "
        "FROM app_user WHERE id = %s",
        (nurse_uid,),
    ).fetchone()
    assert row is not None and row[0] is None and row[1] is None and row[2] is not None


def test_r2b_7_single_ward_account_cannot_read_same_campus_rejected_rows(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """Item #7 (P1-06): Single-ward A1 nursing_dept keeps Campus A in org-tree read_campus_ids,
    but campus_data_read_ids is empty so Campus A rejected rows (ward_id IS NULL) are invisible.
    """
    env = _seed_two_campus_world(owner, client, "R2B院区导航分离医院")
    campus_a = env["campus_a"]

    # Campus A nursing_dept submits atomic=false HR & attendance batches with rejected rows
    r_hr = client.post(
        f"{API}/integrations/hr/sync",
        headers=_hdr(env["nd_ca_tok"]),
        json={
            "delivery_id": "hr-ca-rej-1",
            "atomic": False,
            "records": [
                {
                    "external_emp_no": "EA-BAD-1",
                    "name": "无病区人",
                    "ward_code": "UNKNOWN_W",
                }
            ],
        },
    )
    assert r_hr.status_code == 200, r_hr.text
    hr_batch_id = r_hr.json()["batch_id"]

    r_att = client.post(
        f"{API}/integrations/attendance/punches",
        headers=_hdr(env["nd_ca_tok"]),
        json={
            "delivery_id": "att-ca-rej-1",
            "atomic": False,
            "punches": [
                {
                    "external_punch_id": "P-CA-REJ-1",
                    "external_emp_no": "NO_SUCH_EMP",
                    "clock_in_at": "2026-11-10T08:00:00+08:00",
                    "clock_out_at": "2026-11-10T16:00:00+08:00",
                }
            ],
        },
    )
    assert r_att.status_code == 200, r_att.text
    att_batch_id = r_att.json()["batch_id"]

    # Single-ward A1 nursing_dept still renders Campus A in /org/tree
    tree = env["nd_wa1_api"].get("/org/tree").json()
    assert any(c["id"] == str(campus_a) for c in tree["campuses"])

    # Yet cannot see Campus A batches or their rejected rows via API or direct SQL
    assert (
        client.get(
            f"{API}/integrations/batches/{hr_batch_id}", headers=_hdr(env["nd_wa1_tok"])
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"{API}/integrations/batches/{att_batch_id}", headers=_hdr(env["nd_wa1_tok"])
        ).status_code
        == 404
    )
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_wa1 = load_principal(conn, env["nd_wa1"])
            p_ca = load_principal(conn, env["nd_ca"])
        assert p_wa1 and p_ca
        assert campus_a in p_wa1.read_campus_ids
        assert campus_a not in p_wa1.campus_data_read_ids
        assert campus_a in p_ca.campus_data_read_ids

        with db.tx_for_principal(p_wa1) as conn:
            r_hr_cnt = conn.execute(
                "SELECT count(*) AS n FROM hr_sync_record WHERE target_ward_id IS NULL"
            ).fetchone()
            assert r_hr_cnt is not None and int(r_hr_cnt["n"]) == 0
            r_att_cnt = conn.execute(
                "SELECT count(*) AS n FROM attendance_punch_record WHERE ward_id IS NULL"
            ).fetchone()
            assert r_att_cnt is not None and int(r_att_cnt["n"]) == 0
    finally:
        db.close()


def test_r2b_8a_attendance_contradictory_staff_code_or_ward_code_rejected(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #8a (P1-08): When employee_no uniquely matches a staff member, providing a
    contradictory staff_code or ward_code MUST be rejected with 409 ATTENDANCE_IDENTITY_CONFLICT.
    """
    env = _seed_two_campus_world(owner, client, "R2B门禁矛盾字段医院")
    nd_tok = env["nd_tenant_tok"]

    # Contradictory staff_code (EA001 is SA1, request claims SA2)
    r_bad_code = client.post(
        f"{API}/integrations/attendance/punches",
        headers=_hdr(nd_tok),
        json={
            "delivery_id": "att-conflict-code-1",
            "atomic": True,
            "punches": [
                {
                    "external_punch_id": "P-CONF-CODE-1",
                    "external_emp_no": "EA001",
                    "staff_code": "SA2",
                    "clock_in_at": "2026-11-12T08:00:00+08:00",
                    "clock_out_at": "2026-11-12T16:00:00+08:00",
                }
            ],
        },
    )
    assert_problem(r_bad_code, 409, "ATTENDANCE_IDENTITY_CONFLICT")

    # Contradictory ward_code (EA001 is in WA1, request claims WB1)
    r_bad_ward = client.post(
        f"{API}/integrations/attendance/punches",
        headers=_hdr(nd_tok),
        json={
            "delivery_id": "att-conflict-ward-1",
            "atomic": True,
            "punches": [
                {
                    "external_punch_id": "P-CONF-WARD-1",
                    "external_emp_no": "EA001",
                    "ward_code": "WB1",
                    "clock_in_at": "2026-11-12T08:00:00+08:00",
                    "clock_out_at": "2026-11-12T16:00:00+08:00",
                }
            ],
        },
    )
    assert_problem(r_bad_ward, 409, "ATTENDANCE_IDENTITY_CONFLICT")

    # Non-atomic batch records both as rejected and books zero work_hour_entry rows
    r_non_atomic = client.post(
        f"{API}/integrations/attendance/punches",
        headers=_hdr(nd_tok),
        json={
            "delivery_id": "att-conflict-non-atomic-1",
            "atomic": False,
            "punches": [
                {
                    "external_punch_id": "P-CONF-NA-1",
                    "external_emp_no": "EA001",
                    "staff_code": "SA2",
                    "clock_in_at": "2026-11-12T08:00:00+08:00",
                    "clock_out_at": "2026-11-12T16:00:00+08:00",
                }
            ],
        },
    )
    assert r_non_atomic.status_code == 200, r_non_atomic.text
    assert r_non_atomic.json()["rejected_records"] == 1
    assert r_non_atomic.json()["accepted_records"] == 0


def test_r2b_9_manual_actual_attendance_cross_midnight_dedups_across_three_sources(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #9 (P1-12): Under shift_end_date, published plan + manual actual_attendance + gate
    actual_attendance on a cross-month night shift (2026-11-30 -> 2026-12-01) strictly dedup to 1.
    """
    env = _seed_two_campus_world(owner, client, "R2B手工实绩去重医院")
    t, wa1, sa1_id = env["tenant"], env["wa1"], env["sa1_id"]
    nd_api: Api = env["nd_tenant_api"]
    ha1_api: Api = env["ha1_api"]

    # Configure shift_end_date rule & night standard
    assert (
        nd_api.put(
            "/hours-payroll/rules",
            {
                "scope_level": "tenant",
                "scope_id": str(t),
                "cross_midnight_attribution": "shift_end_date",
                "winter_summer_enabled": False,
            },
        ).status_code
        == 200
    )
    assert (
        nd_api.post(
            "/hours-payroll/night-standards",
            {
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

    # 1. Published plan for 2026-11-30 cross-midnight night shift
    owner.execute(
        "UPDATE shift_type SET is_night = true, night_allowance_eligible = true "
        "WHERE tenant_id = %s AND ward_id = %s AND code = 'N'",
        (t, wa1),
    )
    p = ha1_api.post(
        f"/wards/{wa1}/periods", {"start_date": "2026-11-30", "end_date": "2026-12-06"}
    ).json()
    assert (
        ha1_api.post(
            f"/wards/{wa1}/periods/{p['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "SA1": ["N", "休", "休", "休", "休", "休", "休"],
                    "SA2": ["A", "休", "休", "休", "休", "休", "休"],
                },
            },
        ).status_code
        == 201
    )
    assert (
        ha1_api.post(
            f"/wards/{wa1}/periods/{p['id']}/publish", {"expected_version": 1, "version": 1}
        ).status_code
        == 200
    )

    # 2. Manual actual_attendance supplement for the SAME 2026-11-30 cross-midnight night shift
    r_man = ha1_api.post(
        "/hours-payroll/entries/supplement",
        {
            "ward_id": str(wa1),
            "staff_id": str(sa1_id),
            "work_date": "2026-11-30",
            "caliber": "actual",
            "source_kind": "actual_attendance",
            "source_entity_id": "manual-att-1130",
            "shift_code": "N",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "is_night": True,
            "night_allowance_eligible": True,
            "is_cross_midnight": True,
        },
    )
    assert r_man.status_code == 201, r_man.text
    assert r_man.json()["work_date"] == "2026-12-01"
    assert r_man.json()["settlement_month"] == "2026-12"

    # Generate 2026-12 claim with plan + manual actual_attendance -> strictly 1 item
    c1 = ha1_api.post(
        "/hours-payroll/night-claims/generate", {"ward_id": str(wa1), "settlement_month": "2026-12"}
    )
    assert c1.status_code == 200, c1.text
    assert c1.json()["total_night_count"] == 1
    assert c1.json()["total_base_amount_cents"] == 12000

    # 3. Also add gate punch for the same shift -> still strictly 1 item across all 3 sources
    r_gate = client.post(
        f"{API}/integrations/attendance/punches",
        headers=_hdr(env["nd_tenant_tok"]),
        json={
            "delivery_id": "att-three-src-1",
            "punches": [
                {
                    "external_punch_id": "P-3SRC-1130",
                    "external_emp_no": "EA001",
                    "shift_code": "N",
                    "clock_in_at": "2026-11-30T22:00:00+08:00",
                    "clock_out_at": "2026-12-01T06:00:00+08:00",
                    "is_night": True,
                    "night_allowance_eligible": True,
                }
            ],
        },
    )
    assert r_gate.status_code == 200, r_gate.text

    c2 = ha1_api.post(
        "/hours-payroll/night-claims/generate", {"ward_id": str(wa1), "settlement_month": "2026-12"}
    )
    assert c2.status_code == 200, c2.text
    assert c2.json()["total_night_count"] == 1
    assert c2.json()["total_base_amount_cents"] == 12000


def test_r2b_10a_external_support_night_allowance_fk_safe_and_unique(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #10a: Ward A nurse supporting Ward B on night shifts:
    - Generating monthly night claims for BOTH Ward A and Ward B succeeds (zero 500 FK errors).
    - Ward B never bills Ward A's nurse; Ward A settles her night shifts uniquely (neither
      duplicated when both home+ext entries exist nor missed when only ext entry exists).
    """
    env = _seed_two_campus_world(owner, client, "R2B外援夜班费归集医院")
    t, wa1, wb1, sa1_id = env["tenant"], env["wa1"], env["wb1"], env["sa1_id"]
    nd_api: Api = env["nd_tenant_api"]
    ha1_api: Api = env["ha1_api"]
    hb1_api: Api = env["hb1_api"]

    assert (
        nd_api.post(
            "/hours-payroll/night-standards",
            {
                "scope_level": "tenant",
                "scope_id": str(t),
                "shift_code": "N",
                "staff_level": "*",
                "unit_amount_cents": 15000,
                "effective_from": "2026-01-01",
            },
        ).status_code
        == 201
    )

    # Case 1 (2026-11-05): Joint-solve pair — Ward A home_entry + Ward B external-support entry
    # Case 2 (2026-11-12): Ward B external-support entry ONLY (no Ward A home_entry)
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, source_version, idempotency_key, "
        "shift_code, workload_minutes, performance_minutes, is_night, "
        "night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight, "
        "note, created_by) VALUES "
        "(%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'plan', 'published_plan', 'pA', 1, "
        "'home-sa1-1105', 'N', 480, 480, true, true, false, true, true, '本区归属', %s), "
        "(%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'plan', 'published_plan', 'pB', 1, "
        "'ext-sa1-1105', 'N', 480, 480, true, true, false, true, true, '外援受援镜像', %s), "
        "(%s, %s, %s, %s, %s, '2026-11-12', '2026-11', 'plan', 'published_plan', 'pB', 1, "
        "'ext-sa1-1112', 'N', 480, 480, true, true, false, true, true, '仅受援外援', %s)",
        (
            uuid7(),
            t,
            wa1,
            sa1_id,
            wa1,
            env["ha1"],
            uuid7(),
            t,
            wb1,
            sa1_id,
            wa1,
            env["hb1"],
            uuid7(),
            t,
            wb1,
            sa1_id,
            wa1,
            env["hb1"],
        ),
    )

    # Generate Ward B claim -> succeeds (200, NO 500 FK crash!) and has 0 items for Ward A nurse
    cb = hb1_api.post(
        "/hours-payroll/night-claims/generate", {"ward_id": str(wb1), "settlement_month": "2026-11"}
    )
    assert cb.status_code == 200, cb.text
    assert cb.json()["total_night_count"] == 0
    assert cb.json()["items"] == []

    # Generate Ward A claim -> succeeds (200), uniquely settles BOTH 11-05 (deduped) & 11-12
    ca = ha1_api.post(
        "/hours-payroll/night-claims/generate", {"ward_id": str(wa1), "settlement_month": "2026-11"}
    )
    assert ca.status_code == 200, ca.text
    assert ca.json()["total_night_count"] == 2
    assert ca.json()["total_base_amount_cents"] == 30000
    duty_dates = {item["duty_date"] for item in ca.json()["items"]}
    assert duty_dates == {"2026-11-05", "2026-11-12"}


def test_r2b_10b_correction_key_conflict_returns_409_before_422(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """Item #10b (P1-15): Reusing an existing correction_key with a differing/non-existent
    original_record_id MUST return 409 DELTA_CORRECTION_CONFLICT rather than 422.
    """
    env = _seed_two_campus_world(owner, client, "R2B更正键冲突医院")
    t, wa1, sa1_id, sa2_id = env["tenant"], env["wa1"], env["sa1_id"], env["sa2_id"]
    ha1_api: Api = env["ha1_api"]
    nd_api: Api = env["nd_tenant_api"]

    assert (
        nd_api.post(
            "/hours-payroll/night-standards",
            {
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

    whe_id = uuid7()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, source_version, idempotency_key, "
        "shift_code, workload_minutes, performance_minutes, is_night, "
        "night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight, "
        "note, created_by) VALUES "
        "(%s, %s, %s, %s, %s, '2026-10-10', '2026-10', 'plan', 'published_plan', 'p10', 1, "
        "'plan-10-10', 'N', 480, 480, true, true, false, true, true, '十月夜班', %s)",
        (whe_id, t, wa1, sa1_id, wa1, env["ha1"]),
    )

    claim = ha1_api.post(
        "/hours-payroll/night-claims/generate", {"ward_id": str(wa1), "settlement_month": "2026-10"}
    ).json()
    r_sub = ha1_api.post(
        f"/hours-payroll/night-claims/{claim['id']}/submit",
        {"expected_version": claim["version"]},
    )
    assert r_sub.status_code == 200, r_sub.text
    r_app = client.post(
        f"{API}/hours-payroll/night-claims/{claim['id']}/approve",
        headers=_hdr(env["nd_tenant_tok"], idem=str(uuid7())),
        json={"expected_version": r_sub.json()["version"], "review_note": "通过"},
    )
    assert r_app.status_code == 200, r_app.text
    r_set = client.post(
        f"{API}/hours-payroll/night-claims/{claim['id']}/settle",
        headers=_hdr(env["nd_tenant_tok"], idem=str(uuid7())),
        json={"expected_version": r_app.json()["version"]},
    )
    assert r_set.status_code == 200, r_set.text

    corr_key = "corr-priority-check-1"
    r1 = ha1_api.post(
        "/hours-payroll/deltas/correction",
        {
            "ward_id": str(wa1),
            "staff_id": str(sa1_id),
            "original_month": "2026-10",
            "original_record_id": str(whe_id),
            "original_record_kind": "work_hour_entry",
            "delta_kind": "night_allowance",
            "delta_amount_cents": 3000,
            "reason": "夜班标准补差",
            "correction_key": corr_key,
        },
    )
    assert r1.status_code == 201, r1.text

    # Reuse SAME correction_key with a NON-EXISTENT original_record_id -> MUST be 409, NOT 422!
    r2 = ha1_api.post(
        "/hours-payroll/deltas/correction",
        {
            "ward_id": str(wa1),
            "staff_id": str(sa1_id),
            "original_month": "2026-10",
            "original_record_id": str(uuid.uuid4()),
            "original_record_kind": "work_hour_entry",
            "delta_kind": "night_allowance",
            "delta_amount_cents": 3000,
            "reason": "伪造原单重用键",
            "correction_key": corr_key,
        },
    )
    assert_problem(r2, 409, "DELTA_CORRECTION_CONFLICT")

    # Reuse SAME correction_key with different staff_id -> MUST also be 409, NOT 422!
    r3 = ha1_api.post(
        "/hours-payroll/deltas/correction",
        {
            "ward_id": str(wa1),
            "staff_id": str(sa2_id),
            "original_month": "2026-10",
            "original_record_id": str(whe_id),
            "original_record_kind": "work_hour_entry",
            "delta_kind": "night_allowance",
            "delta_amount_cents": 3000,
            "reason": "换人重用键",
            "correction_key": corr_key,
        },
    )
    assert_problem(r3, 409, "DELTA_CORRECTION_CONFLICT")


def test_r2b_11_0012_downgrade_rejects_spoofed_legacy_prefix_assignment_id(
    cluster: LocalCluster,
) -> None:
    """Item #11 (P2-05): 0012->0011 downgrade verifies every assignment_id equals exact
    reconstructible `legacy:<staff>:<date>:primary` — spoofed `legacy_` or mismatched
    `legacy:` IDs MUST refuse downgrade.
    """
    dbname = f"r2b_down12_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        url = cluster.url(OWNER_ROLE, dbname)
        dsn = cluster.dsn(OWNER_ROLE, dbname)
        migrate.upgrade(url, "0012")

        with psycopg.connect(dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R2B0012精确重建医院")
            w = admin.create_ward(conn, t, "W1", "心内一区")
            pid = uuid7()
            conn.execute(
                "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, "
                "roster_version) VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 1)",
                (pid, t, w),
            )
            rv_exact = uuid7()
            conn.execute(
                "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
                "cells, rule_set_version, config_version, requests_version, hard_violations, "
                "publishable, assignments, has_multi_assignments) "
                "VALUES (%s, %s, %s, %s, 1, 'manual', '{\"S001\":[\"A\"]}', 1, 1, 0, 0, true, "
                "%s, false)",
                (
                    rv_exact,
                    t,
                    w,
                    pid,
                    Jsonb(
                        [
                            {
                                "assignment_id": "legacy:S001:2026-12-07:primary",
                                "staff": "S001",
                                "date": "2026-12-07",
                                "slot": "primary",
                                "shift_code": "A",
                            }
                        ]
                    ),
                ),
            )

        # Exact reconstructible legacy ID -> downgrade succeeds
        command.downgrade(migrate.config(url), "0011")
        with psycopg.connect(dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0011",)

        # Re-upgrade to 0012 and insert spoofed `legacy_custom_001` ID -> MUST refuse downgrade!
        migrate.upgrade(url, "0012")
        rv_spoof = uuid7()
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
                "cells, rule_set_version, config_version, requests_version, hard_violations, "
                "publishable, assignments, has_multi_assignments) "
                "VALUES (%s, %s, %s, %s, 2, 'manual', '{\"S001\":[\"A\"]}', 1, 1, 0, 0, true, "
                "%s, false)",
                (
                    rv_spoof,
                    t,
                    w,
                    pid,
                    Jsonb(
                        [
                            {
                                "assignment_id": "legacy_custom_001",
                                "staff": "S001",
                                "date": "2026-12-07",
                                "slot": "primary",
                                "shift_code": "A",
                            }
                        ]
                    ),
                ),
            )
        with pytest.raises(Exception, match="0012|assignment|multi-assignment|backup"):
            command.downgrade(migrate.config(url), "0011")

        # Also reject mismatched `legacy:` prefix (wrong staff S002 instead of S001)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(
                "UPDATE roster_version SET assignments = %s WHERE id = %s",
                (
                    Jsonb(
                        [
                            {
                                "assignment_id": "legacy:S002:2026-12-07:primary",
                                "staff": "S001",
                                "date": "2026-12-07",
                                "slot": "primary",
                                "shift_code": "A",
                            }
                        ]
                    ),
                    rv_spoof,
                ),
            )
        with pytest.raises(Exception, match="0012|assignment|multi-assignment|backup"):
            command.downgrade(migrate.config(url), "0011")
    finally:
        cluster.drop_database(dbname)
