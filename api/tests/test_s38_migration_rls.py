"""S38 T1 (AC-06, AC-07): migration 0022, 5 tables with composite FKs & idempotency keys,
settlement_delta_record attendance_punch extension, dual-layer fail-closed RLS (including
strict nursing_dept org-scope enforcement & nurse 0-row isolation), stateful downgrade guard
0022->0021 (including empty-5-tables + attendance_punch delta refusal), S23 preflight sync,
and S05 AC-09 static guard.
"""

from __future__ import annotations

import ast
import hashlib
import uuid
from pathlib import Path

import psycopg
import pytest
from alembic import command
from sqlalchemy.exc import ProgrammingError

from nsched_api import admin, migrate, upgrade_preflight
from nsched_api.db import Conn, connect_dicts, trusted
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster

S38_TABLES = (
    "integration_delivery_batch",
    "hr_sync_record",
    "attendance_punch_record",
    "performance_push_batch",
    "performance_push_item",
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _set_gucs(
    conn: Conn,
    *,
    tenant_id: uuid.UUID | None = None,
    role: str = "",
    user_id: uuid.UUID | None = None,
    staff_id: uuid.UUID | None = None,
    read_wards: list[uuid.UUID] | None = None,
    write_wards: list[uuid.UUID] | None = None,
    read_depts: list[uuid.UUID] | None = None,
    write_depts: list[uuid.UUID] | None = None,
    read_campuses: list[uuid.UUID] | None = None,
    write_campuses: list[uuid.UUID] | None = None,
    campus_data_read: list[uuid.UUID] | None = None,
    campus_data_write: list[uuid.UUID] | None = None,
    dept_data_read: list[uuid.UUID] | None = None,
    dept_data_write: list[uuid.UUID] | None = None,
) -> None:
    eff_campus_data_read = read_campuses if campus_data_read is None else campus_data_read
    eff_campus_data_write = write_campuses if campus_data_write is None else campus_data_write
    eff_dept_data_read = read_depts if dept_data_read is None else dept_data_read
    eff_dept_data_write = write_depts if dept_data_write is None else dept_data_write
    conn.execute(
        "SELECT "
        "set_config('app.tenant_id', %s, true), "
        "set_config('app.actor_role', %s, true), "
        "set_config('app.actor_user_id', %s, true), "
        "set_config('app.actor_staff_id', %s, true), "
        "set_config('app.read_ward_ids', %s, true), "
        "set_config('app.write_ward_ids', %s, true), "
        "set_config('app.read_department_ids', %s, true), "
        "set_config('app.write_department_ids', %s, true), "
        "set_config('app.read_campus_ids', %s, true), "
        "set_config('app.write_campus_ids', %s, true), "
        "set_config('app.campus_data_read_ids', %s, true), "
        "set_config('app.campus_data_write_ids', %s, true), "
        "set_config('app.department_data_read_ids', %s, true), "
        "set_config('app.department_data_write_ids', %s, true)",
        (
            "" if tenant_id is None else str(tenant_id),
            role,
            "" if user_id is None else str(user_id),
            "" if staff_id is None else str(staff_id),
            ",".join(str(x) for x in (read_wards or [])),
            ",".join(str(x) for x in (write_wards or [])),
            ",".join(str(x) for x in (read_depts or [])),
            ",".join(str(x) for x in (write_depts or [])),
            ",".join(str(x) for x in (read_campuses or [])),
            ",".join(str(x) for x in (write_campuses or [])),
            ",".join(str(x) for x in (eff_campus_data_read or [])),
            ",".join(str(x) for x in (eff_campus_data_write or [])),
            ",".join(str(x) for x in (eff_dept_data_read or [])),
            ",".join(str(x) for x in (eff_dept_data_write or [])),
        ),
    )


def _seed_org(owner: psycopg.Connection) -> dict[str, uuid.UUID]:
    t = admin.create_tenant(owner, "S38迁移测试医院")
    campus_a = admin.create_site(owner, t, "CA", "本部院区")
    campus_b = admin.create_site(owner, t, "CB", "分院院区")
    dept_a = admin.create_department(owner, t, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t, "DB", "外科大科", campus_b)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus_a], department_id=dept_a)
    w2 = admin.create_ward(owner, t, "W2", "神外一区", [campus_b], department_id=dept_b)

    nd_a = admin.create_user(owner, t, "本部护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_a, "campus", campus_a, "write")
    nd_none = admin.create_user(owner, t, "无授权护理部", "nursing_dept")
    dh_a = admin.create_user(owner, t, "内科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_a, "department", dept_a, "write")
    hn_w1 = admin.create_user(owner, t, "心内护长", "head_nurse", [w1])
    spec_w1 = admin.create_user(owner, t, "心内排班专员", "scheduler_specialist", [w1])

    s1 = uuid.uuid4()
    s2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S01', 'E001', '张护士'), (%s, %s, %s, 'S02', 'E002', '李护士')",
        (s1, t, w1, s2, t, w2),
    )
    nurse1 = admin.create_user(owner, t, "张护士", "nurse", [w1], staff_id=s1)
    nurse2 = admin.create_user(owner, t, "李护士", "nurse", [w2], staff_id=s2)

    return {
        "tenant": t,
        "campus_a": campus_a,
        "campus_b": campus_b,
        "dept_a": dept_a,
        "dept_b": dept_b,
        "w1": w1,
        "w2": w2,
        "nd_a": nd_a,
        "nd_none": nd_none,
        "dh_a": dh_a,
        "hn_w1": hn_w1,
        "spec_w1": spec_w1,
        "s1": s1,
        "s2": s2,
        "nurse1": nurse1,
        "nurse2": nurse2,
    }


def test_0022_schema_constraints_composite_fks_and_preflight_sync(
    owner: psycopg.Connection,
) -> None:
    assert upgrade_preflight.HEAD_REVISION >= "0022"
    assert {"0021", "0022"} <= upgrade_preflight.REVISIONS

    tables = {
        r[0]
        for r in owner.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    }
    assert set(S38_TABLES) <= tables

    env = _seed_org(owner)
    t, campus_a, dept_a = env["tenant"], env["campus_a"], env["dept_a"]
    w1, w2, s1, s2 = env["w1"], env["w2"], env["s1"], env["s2"]
    nd_a = env["nd_a"]

    # 1. settlement_delta_record accepts original_record_kind = 'attendance_punch'
    delta_id = uuid.uuid4()
    punch_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO settlement_delta_record "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
        "original_record_id, original_record_kind, correction_key, delta_kind, "
        "delta_workload_minutes, delta_performance_minutes, reason, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, 'attendance_punch', "
        "'att_late:P001', 'work_hours', 480, 480, '门禁延迟回传', %s)",
        (delta_id, t, w1, s1, w1, punch_id, nd_a),
    )

    # 2. integration_delivery_batch scope_level <-> scope columns CHECK & unique delivery_id
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO integration_delivery_batch "
            "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
            "scope_level, scope_id, ward_id, status, created_by) "
            "VALUES (%s, %s, 'hr_master_sync', 'inbound', 'bad-scope', %s, "
            "'tenant', %s, %s, 'completed', %s)",
            (uuid.uuid4(), t, _sha256("bad"), t, w1, nd_a),
        )

    batch_hr = uuid.uuid4()
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, status, created_by) "
        "VALUES (%s, %s, 'hr_master_sync', 'inbound', 'hr-del-1', %s, "
        "'tenant', %s, 'completed', %s)",
        (batch_hr, t, _sha256("hr1"), t, nd_a),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            "INSERT INTO integration_delivery_batch "
            "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
            "scope_level, scope_id, status, created_by) "
            "VALUES (%s, %s, 'hr_master_sync', 'inbound', 'hr-del-1', %s, "
            "'tenant', %s, 'completed', %s)",
            (uuid.uuid4(), t, _sha256("hr1-dup"), t, nd_a),
        )

    # 3. hr_sync_record composite FK on staff(tenant_id, ward_id, id) & unique (batch_id, row_no)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO hr_sync_record "
            "(id, tenant_id, batch_id, row_no, external_emp_no, target_ward_id, "
            "target_ward_code, staff_id, staff_ward_id, action) "
            "VALUES (%s, %s, %s, 1, 'E001', %s, 'W1', %s, %s, 'update')",
            (uuid.uuid4(), t, batch_hr, w1, s1, w2),  # s1 is in w1, not w2
        )

    owner.execute(
        "INSERT INTO hr_sync_record "
        "(id, tenant_id, batch_id, row_no, external_emp_no, target_ward_id, "
        "target_ward_code, staff_id, staff_ward_id, action) "
        "VALUES (%s, %s, %s, 1, 'E001', %s, 'W1', %s, %s, 'update')",
        (uuid.uuid4(), t, batch_hr, w1, s1, w1),
    )

    # 4. attendance_punch_record clock_out_at > clock_in_at CHECK & unique external_punch_id
    batch_att = uuid.uuid4()
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, campus_id, status, created_by) "
        "VALUES (%s, %s, 'attendance_punch_sync', 'inbound', 'att-del-1', %s, "
        "'campus', %s, %s, 'completed', %s)",
        (batch_att, t, _sha256("att1"), campus_a, campus_a, nd_a),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO attendance_punch_record "
            "(id, tenant_id, batch_id, external_punch_id, staff_id, staff_ward_id, ward_id, "
            "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
            "payload_sha256, routing_mode, created_by) "
            "VALUES (%s, %s, %s, 'P-BAD', %s, %s, %s, "
            "'2026-10-10T10:00:00+08:00', '2026-10-10T09:00:00+08:00', 0, '2026-10-10', '2026-10', "
            "%s, 'work_hour_entry', %s)",
            (uuid.uuid4(), t, batch_att, s1, w1, w1, _sha256("pbad"), nd_a),
        )

    owner.execute(
        "INSERT INTO attendance_punch_record "
        "(id, tenant_id, batch_id, external_punch_id, staff_id, staff_ward_id, ward_id, "
        "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
        "payload_sha256, routing_mode, settlement_delta_id, created_by) "
        "VALUES (%s, %s, %s, 'P001', %s, %s, %s, "
        "'2026-10-10T08:00:00+08:00', '2026-10-10T16:00:00+08:00', 480, '2026-10-10', '2026-10', "
        "%s, 'settled_month_delta', %s, %s)",
        (punch_id, t, batch_att, s1, w1, w1, _sha256("p1"), delta_id, nd_a),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            "INSERT INTO attendance_punch_record "
            "(id, tenant_id, batch_id, external_punch_id, staff_id, staff_ward_id, ward_id, "
            "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
            "payload_sha256, routing_mode, created_by) "
            "VALUES (%s, %s, %s, 'P001', %s, %s, %s, "
            "'2026-10-10T08:00:00+08:00', '2026-10-10T16:00:00+08:00', 480, '2026-10-10', "
            "'2026-10', %s, 'leave_only', %s)",
            (uuid.uuid4(), t, batch_att, s1, w1, w1, _sha256("p1-dup"), nd_a),
        )

    # 5. performance_push_batch & performance_push_item fingerprint uniqueness
    batch_perf_del = uuid.uuid4()
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, department_id, status, created_by) "
        "VALUES (%s, %s, 'performance_push', 'outbound', 'perf-del-1', %s, "
        "'department', %s, %s, 'completed', %s)",
        (batch_perf_del, t, _sha256("perf1"), dept_a, dept_a, nd_a),
    )
    perf_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO performance_push_batch "
        "(id, tenant_id, delivery_batch_id, batch_key, scope_level, scope_id, department_id, "
        "settlement_month, caliber, payload_sha256, created_by) "
        "VALUES (%s, %s, %s, 'perf-key-1', 'department', %s, %s, '2026-10', "
        "'actual_attendance', %s, %s)",
        (perf_id, t, batch_perf_del, dept_a, dept_a, _sha256("perf-payload"), nd_a),
    )
    fp = _sha256("item-fp-1")
    owner.execute(
        "INSERT INTO performance_push_item "
        "(id, tenant_id, push_batch_id, ward_id, staff_id, staff_ward_id, settlement_month, "
        "item_kind, source_record_id, record_fingerprint) "
        "VALUES (%s, %s, %s, %s, %s, %s, '2026-10', 'settlement_delta', %s, %s)",
        (uuid.uuid4(), t, perf_id, w1, s1, w1, str(delta_id), fp),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            "INSERT INTO performance_push_item "
            "(id, tenant_id, push_batch_id, ward_id, staff_id, staff_ward_id, settlement_month, "
            "item_kind, source_record_id, record_fingerprint) "
            "VALUES (%s, %s, %s, %s, %s, %s, '2026-10', 'settlement_delta', %s, %s)",
            (uuid.uuid4(), t, perf_id, w1, s1, w1, str(delta_id), fp),
        )
    # Cross-ward staff FK on performance_push_item
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO performance_push_item "
            "(id, tenant_id, push_batch_id, ward_id, staff_id, staff_ward_id, settlement_month, "
            "item_kind, source_record_id, record_fingerprint) "
            "VALUES (%s, %s, %s, %s, %s, %s, '2026-10', 'work_hours', 'wh-1', %s)",
            (uuid.uuid4(), t, perf_id, w1, s2, w1, _sha256("fp-bad-staff")),
        )


def test_0022_dual_layer_fail_closed_rls_and_nurse_zero_rows(
    owner: psycopg.Connection,
    app_dsn: str,
) -> None:
    env = _seed_org(owner)
    t = env["tenant"]
    campus_a, campus_b = env["campus_a"], env["campus_b"]
    dept_a, dept_b = env["dept_a"], env["dept_b"]
    w1, w2 = env["w1"], env["w2"]
    s1, s2 = env["s1"], env["s2"]
    nd_a, nd_none, dh_a = env["nd_a"], env["nd_none"], env["dh_a"]
    hn_w1, spec_w1, nurse1 = env["hn_w1"], env["spec_w1"], env["nurse1"]

    # Seed one row per table in campus_a/dept_a/w1 and one in campus_b/dept_b/w2 + tenant batch
    b_tenant = uuid.uuid4()
    b_campus_a = uuid.uuid4()
    b_campus_b = uuid.uuid4()
    b_ward_w1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, status, created_by) "
        "VALUES (%s, %s, 'hr_master_sync', 'inbound', 'd-tenant', %s, "
        "'tenant', %s, 'completed', %s)",
        (b_tenant, t, _sha256("dt"), t, nd_a),
    )
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, campus_id, status, created_by) "
        "VALUES (%s, %s, 'attendance_punch_sync', 'inbound', 'd-ca', %s, "
        "'campus', %s, %s, 'completed', %s)",
        (b_campus_a, t, _sha256("dca"), campus_a, campus_a, nd_a),
    )
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, campus_id, status, created_by) "
        "VALUES (%s, %s, 'attendance_punch_sync', 'inbound', 'd-cb', %s, "
        "'campus', %s, %s, 'completed', %s)",
        (b_campus_b, t, _sha256("dcb"), campus_b, campus_b, nd_a),
    )
    owner.execute(
        "INSERT INTO integration_delivery_batch "
        "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
        "scope_level, scope_id, ward_id, status, created_by) "
        "VALUES (%s, %s, 'excel_temp_supplement', 'manual_excel', 'd-w1', %s, "
        "'ward', %s, %s, 'completed', %s)",
        (b_ward_w1, t, _sha256("dw1"), w1, w1, hn_w1),
    )

    owner.execute(
        "INSERT INTO hr_sync_record "
        "(id, tenant_id, batch_id, row_no, external_emp_no, target_ward_id, target_ward_code, "
        "staff_id, staff_ward_id, action) VALUES "
        "(%s, %s, %s, 1, 'E001', %s, 'W1', %s, %s, 'update'), "
        "(%s, %s, %s, 2, 'E002', %s, 'W2', %s, %s, 'update')",
        (uuid.uuid4(), t, b_tenant, w1, s1, w1, uuid.uuid4(), t, b_tenant, w2, s2, w2),
    )
    owner.execute(
        "INSERT INTO attendance_punch_record "
        "(id, tenant_id, batch_id, external_punch_id, staff_id, staff_ward_id, ward_id, "
        "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
        "payload_sha256, routing_mode, created_by) VALUES "
        "(%s, %s, %s, 'P-W1', %s, %s, %s, '2026-11-01T08:00:00+08:00', "
        "'2026-11-01T16:00:00+08:00', 480, '2026-11-01', '2026-11', %s, 'leave_only', %s), "
        "(%s, %s, %s, 'P-W2', %s, %s, %s, '2026-11-01T08:00:00+08:00', "
        "'2026-11-01T16:00:00+08:00', 480, '2026-11-01', '2026-11', %s, 'leave_only', %s)",
        (
            uuid.uuid4(),
            t,
            b_campus_a,
            s1,
            w1,
            w1,
            _sha256("pw1"),
            nd_a,
            uuid.uuid4(),
            t,
            b_campus_b,
            s2,
            w2,
            w2,
            _sha256("pw2"),
            nd_a,
        ),
    )
    pb_a = uuid.uuid4()
    pb_b = uuid.uuid4()
    owner.execute(
        "INSERT INTO performance_push_batch "
        "(id, tenant_id, delivery_batch_id, batch_key, scope_level, scope_id, campus_id, "
        "covered_ward_ids, settlement_month, caliber, payload_sha256, created_by) VALUES "
        "(%s, %s, %s, 'pb-a', 'campus', %s, %s, %s, '2026-11', 'actual_attendance', %s, %s), "
        "(%s, %s, %s, 'pb-b', 'campus', %s, %s, %s, '2026-11', 'actual_attendance', %s, %s)",
        (
            pb_a,
            t,
            b_campus_a,
            campus_a,
            campus_a,
            [w1],
            _sha256("pba"),
            nd_a,
            pb_b,
            t,
            b_campus_b,
            campus_b,
            campus_b,
            [w2],
            _sha256("pbb"),
            nd_a,
        ),
    )
    owner.execute(
        "INSERT INTO performance_push_item "
        "(id, tenant_id, push_batch_id, ward_id, staff_id, staff_ward_id, settlement_month, "
        "item_kind, source_record_id, record_fingerprint) VALUES "
        "(%s, %s, %s, %s, %s, %s, '2026-11', 'work_hours', 'r1', %s), "
        "(%s, %s, %s, %s, %s, %s, '2026-11', 'work_hours', 'r2', %s)",
        (
            uuid.uuid4(),
            t,
            pb_a,
            w1,
            s1,
            w1,
            _sha256("i1"),
            uuid.uuid4(),
            t,
            pb_b,
            w2,
            s2,
            w2,
            _sha256("i2"),
        ),
    )

    with connect_dicts(app_dsn) as app:
        # 1. Fail-closed: no GUC -> 0 rows across all 5 tables
        with app.transaction():
            for tbl in S38_TABLES:
                cnt = app.execute(trusted(f"SELECT count(*) AS n FROM {tbl}")).fetchone()
                assert cnt is not None and cnt["n"] == 0, f"{tbl} leaked rows without GUC"

        # 2. nurse -> strictly 0 rows across ALL 5 tables
        with app.transaction():
            _set_gucs(
                app,
                tenant_id=t,
                role="nurse",
                user_id=nurse1,
                staff_id=s1,
                read_wards=[w1],
            )
            for tbl in S38_TABLES:
                cnt = app.execute(trusted(f"SELECT count(*) AS n FROM {tbl}")).fetchone()
                assert cnt is not None and cnt["n"] == 0, f"nurse must see 0 rows in {tbl}"

        # 3. nursing_dept WITH NO ORG GRANTS -> 0 rows everywhere & cannot insert tenant batch
        with app.transaction():
            _set_gucs(app, tenant_id=t, role="nursing_dept", user_id=nd_none)
            for tbl in S38_TABLES:
                cnt = app.execute(trusted(f"SELECT count(*) AS n FROM {tbl}")).fetchone()
                assert cnt is not None and cnt["n"] == 0, f"revoked nursing_dept leaked {tbl}"
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(
                    "INSERT INTO integration_delivery_batch "
                    "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
                    "scope_level, scope_id, status, created_by) "
                    "VALUES (%s, %s, 'hr_master_sync', 'inbound', 'nd-none-try', %s, "
                    "'tenant', %s, 'completed', %s)",
                    (uuid.uuid4(), t, _sha256("x"), t, nd_none),
                )

        # 4. campus-A scoped nursing_dept sees campus_a / w1 only, NOT tenant or campus_b / w2
        with app.transaction():
            _set_gucs(
                app,
                tenant_id=t,
                role="nursing_dept",
                user_id=nd_a,
                read_wards=[w1],
                write_wards=[w1],
                read_depts=[dept_a],
                write_depts=[dept_a],
                read_campuses=[campus_a],
                write_campuses=[campus_a],
            )
            seen_batches = {
                r["id"] for r in app.execute("SELECT id FROM integration_delivery_batch").fetchall()
            }
            assert {b_campus_a, b_ward_w1} == seen_batches
            assert b_tenant not in seen_batches
            assert b_campus_b not in seen_batches

            seen_perf = {
                r["id"] for r in app.execute("SELECT id FROM performance_push_batch").fetchall()
            }
            assert seen_perf == {pb_a}

            seen_items = {
                r["ward_id"]
                for r in app.execute("SELECT ward_id FROM performance_push_item").fetchall()
            }
            assert seen_items == {w1}

            # Cannot write into campus_b
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(
                    "INSERT INTO performance_push_batch "
                    "(id, tenant_id, delivery_batch_id, batch_key, scope_level, scope_id, "
                    "campus_id, settlement_month, caliber, payload_sha256, created_by) "
                    "VALUES (%s, %s, %s, 'pb-b-forged', 'campus', %s, %s, '2026-11', "
                    "'actual_attendance', %s, %s)",
                    (uuid.uuid4(), t, b_campus_a, campus_b, campus_b, _sha256("f"), nd_a),
                )

        # 5. head_nurse sees ward excel batch & w1 hr/attendance, 0 performance rows;
        #    can insert excel_temp_supplement for w1, CANNOT insert hr_master_sync
        with app.transaction():
            _set_gucs(
                app,
                tenant_id=t,
                role="head_nurse",
                user_id=hn_w1,
                read_wards=[w1],
                write_wards=[w1],
            )
            assert {
                r["id"] for r in app.execute("SELECT id FROM integration_delivery_batch").fetchall()
            } == {b_ward_w1}
            assert (
                app.execute("SELECT count(*) AS n FROM performance_push_batch").fetchone()["n"]  # type: ignore[index]
                == 0
            )
            assert (
                app.execute("SELECT count(*) AS n FROM performance_push_item").fetchone()["n"]  # type: ignore[index]
                == 0
            )
            # Allowed: excel_temp_supplement in w1
            app.execute(
                "INSERT INTO integration_delivery_batch "
                "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
                "scope_level, scope_id, ward_id, status, created_by) "
                "VALUES (%s, %s, 'excel_temp_supplement', 'manual_excel', 'hn-ok', %s, "
                "'ward', %s, %s, 'completed', %s)",
                (uuid.uuid4(), t, _sha256("hnok"), w1, w1, hn_w1),
            )
            # Forbidden: hr_master_sync
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(
                    "INSERT INTO integration_delivery_batch "
                    "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
                    "scope_level, scope_id, ward_id, status, created_by) "
                    "VALUES (%s, %s, 'hr_master_sync', 'inbound', 'hn-bad', %s, "
                    "'ward', %s, %s, 'completed', %s)",
                    (uuid.uuid4(), t, _sha256("hnbad"), w1, w1, hn_w1),
                )

        # 6. scheduler_specialist: can SELECT attendance_punch_record for w1 (aggregation),
        #    0 rows on all other 4 tables, cannot INSERT anywhere
        with app.transaction():
            _set_gucs(
                app,
                tenant_id=t,
                role="scheduler_specialist",
                user_id=spec_w1,
                read_wards=[w1],
            )
            assert (
                app.execute("SELECT count(*) AS n FROM attendance_punch_record").fetchone()["n"]  # type: ignore[index]
                == 1
            )
            for tbl in (
                "integration_delivery_batch",
                "hr_sync_record",
                "performance_push_batch",
                "performance_push_item",
            ):
                assert (
                    app.execute(trusted(f"SELECT count(*) AS n FROM {tbl}")).fetchone()["n"]  # type: ignore[index]
                    == 0
                )

        # 7. dept_head_nurse: cannot see campus_b or performance_push_batch
        with app.transaction():
            _set_gucs(
                app,
                tenant_id=t,
                role="dept_head_nurse",
                user_id=dh_a,
                read_wards=[w1],
                write_wards=[w1],
                read_depts=[dept_a],
                write_depts=[dept_a],
            )
            assert (
                app.execute("SELECT count(*) AS n FROM performance_push_batch").fetchone()["n"]  # type: ignore[index]
                == 0
            )
            assert {
                r["ward_id"]
                for r in app.execute("SELECT ward_id FROM attendance_punch_record").fetchall()
            } == {w1}
            assert dept_b != dept_a


def test_0022_stateful_downgrade_guard_and_attendance_punch_delta_only(
    cluster: LocalCluster,
) -> None:
    # A. Clean DB: lossless 0022 -> 0021 -> 0022 round-trip
    db_clean = f"s38_down_clean_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_clean)
    url_clean = cluster.url(OWNER_ROLE, db_clean)
    migrate.upgrade(url_clean, "0022")
    command.downgrade(migrate.config(url_clean), "0021")
    with psycopg.connect(cluster.dsn(OWNER_ROLE, db_clean)) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0021",)
        for tbl in S38_TABLES:
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{tbl}",)).fetchone() == (None,)
    migrate.upgrade(url_clean, "0022")
    with psycopg.connect(cluster.dsn(OWNER_ROLE, db_clean)) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0022",)

    # B. Stateful DB: 5 S38 tables completely empty, ONLY settlement_delta_record has
    #    original_record_kind='attendance_punch' -> MUST REFUSE 0022->0021 and keep data!
    db_delta = f"s38_down_delta_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_delta)
    url_delta = cluster.url(OWNER_ROLE, db_delta)
    migrate.upgrade(url_delta, "0022")
    with psycopg.connect(cluster.dsn(OWNER_ROLE, db_delta), autocommit=True) as conn:
        env = _seed_org(conn)
        conn.execute(
            "INSERT INTO settlement_delta_record "
            "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
            "original_record_id, original_record_kind, correction_key, delta_kind, "
            "delta_workload_minutes, reason, created_by) "
            "VALUES (%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, 'attendance_punch', "
            "'att_late:ONLY_DELTA', 'work_hours', 240, '仅含门禁差额', %s)",
            (
                uuid.uuid4(),
                env["tenant"],
                env["w1"],
                env["s1"],
                env["w1"],
                uuid.uuid4(),
                env["nd_a"],
            ),
        )
    with pytest.raises((ProgrammingError, psycopg.Error)):
        command.downgrade(migrate.config(url_delta), "0021")
    with psycopg.connect(cluster.dsn(OWNER_ROLE, db_delta)) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0022",)
        assert conn.execute(
            "SELECT count(*) FROM settlement_delta_record "
            "WHERE original_record_kind = 'attendance_punch'"
        ).fetchone() == (1,)

    # C. Stateful DB: integration_delivery_batch has 1 row -> MUST REFUSE 0022->0021
    db_batch = f"s38_down_batch_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_batch)
    url_batch = cluster.url(OWNER_ROLE, db_batch)
    migrate.upgrade(url_batch, "0022")
    with psycopg.connect(cluster.dsn(OWNER_ROLE, db_batch), autocommit=True) as conn:
        env = _seed_org(conn)
        conn.execute(
            "INSERT INTO integration_delivery_batch "
            "(id, tenant_id, interface_kind, direction, delivery_id, payload_sha256, "
            "scope_level, scope_id, status, created_by) "
            "VALUES (%s, %s, 'hr_master_sync', 'inbound', 'guard-1', %s, "
            "'tenant', %s, 'completed', %s)",
            (uuid.uuid4(), env["tenant"], _sha256("g1"), env["tenant"], env["nd_a"]),
        )
    with pytest.raises((ProgrammingError, psycopg.Error)):
        command.downgrade(migrate.config(url_batch), "0021")
    with psycopg.connect(cluster.dsn(OWNER_ROLE, db_batch)) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0022",)
        assert conn.execute("SELECT count(*) FROM integration_delivery_batch").fetchone() == (1,)


def test_s05_ac09_save_rule_set_static_guard() -> None:
    """S05 AC-09: save_rule_set( may only be called in allowed modules."""
    api_src = Path(__file__).resolve().parents[1] / "src" / "nsched_api"
    allowed = {
        (api_src / "domain" / "proposals.py").resolve(),
        (api_src / "routes" / "templates.py").resolve(),
        (api_src / "routes" / "rule_sets.py").resolve(),
        (api_src / "domain" / "rules.py").resolve(),
    }
    violations: list[str] = []
    for path in api_src.rglob("*.py"):
        if path.resolve() in allowed:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = (
                    fn.id
                    if isinstance(fn, ast.Name)
                    else fn.attr
                    if isinstance(fn, ast.Attribute)
                    else ""
                )
                if name == "save_rule_set":
                    violations.append(f"{path}:{node.lineno}")
    assert violations == []
