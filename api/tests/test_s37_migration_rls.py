"""S37 T1 (AC-06, AC-07): migration 0021, 7 tables with composite FKs, dual-layer fail-closed RLS,
4 freeze-month immutability triggers (BEFORE INSERT/UPDATE/DELETE -> 42501),
narrow SECURITY DEFINER sync_oncall_handover_work_hours, stateful downgrade guard 0021->0020,
S23 preflight sync, and S05 AC-09 static guard.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import psycopg
import pytest
from alembic import command
from psycopg.types.json import Jsonb
from sqlalchemy.exc import ProgrammingError

from nsched_api import admin, migrate, upgrade_preflight
from nsched_api.db import Conn, connect_dicts, trusted
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster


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
) -> None:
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
        "set_config('app.write_campus_ids', %s, true)",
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
        ),
    )


def _seed_org(owner: psycopg.Connection) -> dict[str, uuid.UUID]:
    t = admin.create_tenant(owner, "S37迁移测试医院")
    campus_a = admin.create_site(owner, t, "CA", "本部院区")
    campus_b = admin.create_site(owner, t, "CB", "分院院区")
    dept_a = admin.create_department(owner, t, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t, "DB", "外科大科", campus_b)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus_a], department_id=dept_a)
    w2 = admin.create_ward(owner, t, "W2", "神外一区", [campus_b], department_id=dept_b)

    nd_rw = admin.create_user(owner, t, "护理部读写", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_rw, "campus", campus_a, "write")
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
        "nd_rw": nd_rw,
        "dh_a": dh_a,
        "hn_w1": hn_w1,
        "spec_w1": spec_w1,
        "s1": s1,
        "s2": s2,
        "nurse1": nurse1,
        "nurse2": nurse2,
    }


def test_0021_schema_constraints_composite_fks_and_preflight_sync(
    owner: psycopg.Connection,
) -> None:
    assert upgrade_preflight.HEAD_REVISION == "0021"
    assert "0021" in upgrade_preflight.REVISIONS

    tables = {
        r[0]
        for r in owner.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    }
    assert {
        "hours_comp_rule_config",
        "work_hour_entry",
        "comp_leave_ledger",
        "night_allowance_standard",
        "night_allowance_claim",
        "night_allowance_claim_item",
        "settlement_delta_record",
    } <= tables

    env = _seed_org(owner)
    t, w1, w2 = env["tenant"], env["w1"], env["w2"]
    s1, hn_w1, nd_rw = env["s1"], env["hn_w1"], env["nd_rw"]

    # 1. caliber <-> source_kind CHECK
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO work_hour_entry "
            "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
            "caliber, source_kind, source_entity_id, idempotency_key, workload_minutes, "
            "performance_minutes, created_by) "
            "VALUES (%s, %s, %s, %s, %s, '2026-11-10', '2026-11', "
            "'plan', 'oncall_actual', 'ev1', 'bad:1', 120, 120, %s)",
            (uuid.uuid4(), t, w1, s1, w1, hn_w1),
        )

    # 2. perf_eligible=false -> performance_minutes must be 0
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO work_hour_entry "
            "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
            "caliber, source_kind, source_entity_id, idempotency_key, workload_minutes, "
            "performance_minutes, perf_eligible, created_by) "
            "VALUES (%s, %s, %s, %s, %s, '2026-11-10', '2026-11', "
            "'plan', 'published_plan', 'p1', 'bad:2', 480, 480, false, %s)",
            (uuid.uuid4(), t, w1, s1, w1, hn_w1),
        )

    # 3. Valid work_hour_entry, standard, claim, claim_item, and cross-month composite FK check
    whe1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11-10', '2026-11', 'plan', 'published_plan', "
        "'p1', 'ok:1', 'N', 480, 480, true, true, %s)",
        (whe1, t, w1, s1, w1, hn_w1),
    )

    std_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_standard "
        "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, unit_amount_cents, "
        "effective_from, created_by, updated_by) "
        "VALUES (%s, %s, 'tenant', %s, 'N', '*', 12000, '2026-01-01', %s, %s)",
        (std_id, t, t, nd_rw, nd_rw),
    )

    claim_nov = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
        "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
        "created_by) VALUES (%s, %s, %s, '2026-11', 'draft', 1, 12000, 0, 12000, %s)",
        (claim_nov, t, w1, hn_w1),
    )

    # Cross-month FK violation: claim is 2026-11, item claims 2026-12
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO night_allowance_claim_item "
            "(id, tenant_id, ward_id, claim_id, settlement_month, staff_id, staff_ward_id, "
            "duty_date, shift_code, work_hour_entry_id, standard_id, standard_version, "
            "unit_amount_cents, amount_cents) "
            "VALUES (%s, %s, %s, %s, '2026-12', %s, %s, '2026-11-10', 'N', %s, %s, 1, "
            "12000, 12000)",
            (uuid.uuid4(), t, w1, claim_nov, s1, w1, whe1, std_id),
        )

    # Cross-ward FK violation on claim_item
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO night_allowance_claim_item "
            "(id, tenant_id, ward_id, claim_id, settlement_month, staff_id, staff_ward_id, "
            "duty_date, shift_code, work_hour_entry_id, standard_id, standard_version, "
            "unit_amount_cents, amount_cents) "
            "VALUES (%s, %s, %s, %s, '2026-11', %s, %s, '2026-11-10', 'N', %s, %s, 1, "
            "12000, 12000)",
            (uuid.uuid4(), t, w2, claim_nov, s1, w1, whe1, std_id),
        )

    # 4. settlement_delta_record target_month > original_month CHECK & unique correction_key
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO settlement_delta_record "
            "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
            "original_record_id, original_record_kind, correction_key, delta_kind, reason, "
            "created_by) VALUES (%s, %s, %s, %s, %s, '2026-11', '2026-11', %s, "
            "'work_hour_entry', 'ck:bad', 'work_hours', 'same month', %s)",
            (uuid.uuid4(), t, w1, s1, w1, whe1, hn_w1),
        )

    owner.execute(
        "INSERT INTO settlement_delta_record "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
        "original_record_id, original_record_kind, correction_key, delta_kind, "
        "delta_amount_cents, reason, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11', '2026-12', %s, 'work_hour_entry', "
        "'ck:dup', 'night_allowance', 12000, '补发夜班费', %s)",
        (uuid.uuid4(), t, w1, s1, w1, whe1, hn_w1),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            "INSERT INTO settlement_delta_record "
            "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
            "original_record_id, original_record_kind, correction_key, delta_kind, "
            "delta_amount_cents, reason, created_by) "
            "VALUES (%s, %s, %s, %s, %s, '2026-11', '2026-12', %s, 'work_hour_entry', "
            "'ck:dup', 'night_allowance', 12000, '重复补发', %s)",
            (uuid.uuid4(), t, w1, s1, w1, whe1, hn_w1),
        )


def test_0021_fail_closed_rls_freeze_triggers_and_oncall_sync_fn(
    owner: psycopg.Connection,
    app_dsn: str,
) -> None:
    env = _seed_org(owner)
    t, w1, w2 = env["tenant"], env["w1"], env["w2"]
    campus_a, dept_a = env["campus_a"], env["dept_a"]
    s1, s2 = env["s1"], env["s2"]
    nd_rw, hn_w1, spec_w1 = env["nd_rw"], env["hn_w1"], env["spec_w1"]
    nurse1, nurse2 = env["nurse1"], env["nurse2"]

    # Seed data across all 7 tables
    rule_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO hours_comp_rule_config "
        "(id, tenant_id, scope_level, scope_id, updated_by) "
        "VALUES (%s, %s, 'tenant', %s, %s)",
        (rule_id, t, t, nd_rw),
    )
    whe1 = uuid.uuid4()
    whe2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES "
        "(%s, %s, %s, %s, %s, '2026-10-15', '2026-10', 'plan', 'published_plan', 'p1', "
        "'k1', 'N', 480, 480, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-10-15', '2026-10', 'plan', 'published_plan', 'p2', "
        "'k2', 'N', 480, 480, true, true, %s)",
        (whe1, t, w1, s1, w1, hn_w1, whe2, t, w2, s2, w2, hn_w1),
    )
    cll1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO comp_leave_ledger "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, settlement_month, entry_type, "
        "comp_mode, delta_minutes, delta_days, standard_day_minutes_snapshot, "
        "source_work_hour_entry_id, idempotency_key, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-10', 'accrual', 'standard_hours', 240, 0.50, 480, "
        "%s, 'cl:1', %s)",
        (cll1, t, w1, s1, w1, whe1, hn_w1),
    )
    std_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_standard "
        "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, unit_amount_cents, "
        "effective_from, created_by, updated_by) "
        "VALUES (%s, %s, 'tenant', %s, 'N', '*', 12000, '2026-01-01', %s, %s)",
        (std_id, t, t, nd_rw, nd_rw),
    )
    claim_oct = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
        "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
        "created_by) VALUES (%s, %s, %s, '2026-10', 'draft', 1, 12000, 0, 12000, %s)",
        (claim_oct, t, w1, hn_w1),
    )
    item_oct = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim_item "
        "(id, tenant_id, ward_id, claim_id, settlement_month, staff_id, staff_ward_id, "
        "duty_date, shift_code, work_hour_entry_id, standard_id, standard_version, "
        "unit_amount_cents, amount_cents) "
        "VALUES (%s, %s, %s, %s, '2026-10', %s, %s, '2026-10-15', 'N', %s, %s, 1, 12000, 12000)",
        (item_oct, t, w1, claim_oct, s1, w1, whe1, std_id),
    )
    delta_oct = uuid.uuid4()
    owner.execute(
        "INSERT INTO settlement_delta_record "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
        "target_claim_id, original_record_id, original_record_kind, correction_key, delta_kind, "
        "delta_amount_cents, reason, status, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-09', '2026-10', %s, %s, 'work_hour_entry', "
        "'ck:oct', 'night_allowance', 5000, '九月差额', 'included_in_claim', %s)",
        (delta_oct, t, w1, s1, w1, claim_oct, whe1, hn_w1),
    )

    all_tables = (
        "hours_comp_rule_config",
        "work_hour_entry",
        "comp_leave_ledger",
        "night_allowance_standard",
        "night_allowance_claim",
        "night_allowance_claim_item",
        "settlement_delta_record",
    )

    # 1. Fail-closed: no GUCs -> 0 rows on all 7 tables
    with connect_dicts(app_dsn) as app_conn:
        with app_conn.transaction():
            for tbl in all_tables:
                cnt = app_conn.execute(trusted(f"SELECT count(*) AS n FROM {tbl}")).fetchone()
                assert cnt is not None and cnt["n"] == 0, tbl

        # 2. Nurse: sees 0 rows on night allowance/delta/rules; ONLY own work_hour & comp_leave
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nurse",
                user_id=nurse1,
                staff_id=s1,
                read_wards=[w1],
            )
            for tbl in (
                "hours_comp_rule_config",
                "night_allowance_standard",
                "night_allowance_claim",
                "night_allowance_claim_item",
                "settlement_delta_record",
            ):
                cnt = app_conn.execute(trusted(f"SELECT count(*) AS n FROM {tbl}")).fetchone()
                assert cnt is not None and cnt["n"] == 0, f"nurse must see 0 in {tbl}"

            own_whe = app_conn.execute("SELECT id FROM work_hour_entry").fetchall()
            assert [r["id"] for r in own_whe] == [whe1]
            own_cll = app_conn.execute("SELECT id FROM comp_leave_ledger").fetchall()
            assert [r["id"] for r in own_cll] == [cll1]

        # 3. scheduler_specialist: reads standard & claim, CANNOT insert claim or delta
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="scheduler_specialist",
                user_id=spec_w1,
                read_wards=[w1],
                write_wards=[w1],
            )
            stds = app_conn.execute("SELECT id FROM night_allowance_standard").fetchall()
            assert len(stds) == 1
            claims = app_conn.execute("SELECT id FROM night_allowance_claim").fetchall()
            assert len(claims) == 1
            with pytest.raises(psycopg.errors.InsufficientPrivilege), app_conn.transaction():
                app_conn.execute(
                    "INSERT INTO night_allowance_claim "
                    "(id, tenant_id, ward_id, settlement_month, created_by) "
                    "VALUES (%s, %s, %s, '2026-12', %s)",
                    (uuid.uuid4(), t, w1, spec_w1),
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege), app_conn.transaction():
                app_conn.execute(
                    "INSERT INTO settlement_delta_record "
                    "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, "
                    "target_month, original_record_id, original_record_kind, correction_key, "
                    "delta_kind, reason, created_by) "
                    "VALUES (%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, "
                    "'work_hour_entry', 'ck:spec', 'work_hours', 'nope', %s)",
                    (uuid.uuid4(), t, w1, s1, w1, whe1, spec_w1),
                )

    # 4. Freeze 2026-10 in strict settle order: delta -> settled, then claim -> settled
    owner.execute(
        "UPDATE settlement_delta_record SET status = 'settled' WHERE id = %s",
        (delta_oct,),
    )
    owner.execute(
        "UPDATE night_allowance_claim "
        "SET status = 'settled', settled_by = %s, settled_at = now() WHERE id = %s",
        (nd_rw, claim_oct),
    )

    # Verify all 4 freeze triggers block nsched_app with SQLSTATE 42501
    with connect_dicts(app_dsn) as app_conn, app_conn.transaction():
        _set_gucs(
            app_conn,
            tenant_id=t,
            role="nursing_dept",
            user_id=nd_rw,
            read_wards=[w1],
            write_wards=[w1],
            read_depts=[dept_a],
            write_depts=[dept_a],
            read_campuses=[campus_a],
            write_campuses=[campus_a],
        )
        # Trigger 1: update settled claim
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as e1,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "UPDATE night_allowance_claim SET status = 'approved' WHERE id = %s",
                (claim_oct,),
            )
        assert e1.value.sqlstate == "42501"

        # Trigger 2: insert/update/delete claim_item on settled claim
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as e2,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "UPDATE night_allowance_claim_item SET amount_cents = 999 WHERE id = %s",
                (item_oct,),
            )
        assert e2.value.sqlstate == "42501"
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as e2d,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "DELETE FROM night_allowance_claim_item WHERE id = %s",
                (item_oct,),
            )
        assert e2d.value.sqlstate == "42501"

        # Trigger 3: insert/update work_hour_entry in settled month 2026-10
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as e3i,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, "
                "settlement_month, caliber, source_kind, source_entity_id, "
                "idempotency_key, workload_minutes, performance_minutes, created_by) "
                "VALUES (%s, %s, %s, %s, %s, '2026-10-20', '2026-10', 'actual', "
                "'manual_supplement', 'm1', 'm:frozen', 60, 60, %s)",
                (uuid.uuid4(), t, w1, s1, w1, nd_rw),
            )
        assert e3i.value.sqlstate == "42501"
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as e3u,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "UPDATE work_hour_entry SET workload_minutes = 999 WHERE id = %s",
                (whe1,),
            )
        assert e3u.value.sqlstate == "42501"

        # Trigger 4: update settled delta or insert new delta targeting settled 2026-10
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as e4u,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "UPDATE settlement_delta_record SET delta_amount_cents = 1 WHERE id = %s",
                (delta_oct,),
            )
        assert e4u.value.sqlstate == "42501"
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as e4i,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, "
                "target_month, original_record_id, original_record_kind, correction_key, "
                "delta_kind, reason, created_by) "
                "VALUES (%s, %s, %s, %s, %s, '2026-09', '2026-10', %s, "
                "'work_hour_entry', 'ck:frozen_target', 'work_hours', 'frozen', %s)",
                (uuid.uuid4(), t, w1, s1, w1, whe1, nd_rw),
            )
        assert e4i.value.sqlstate == "42501"

    # 5. Narrow SECURITY DEFINER sync_oncall_handover_work_hours:
    #    - nurse self handover in open month (2026-11) -> inserts work_hour_entry
    #    - nurse self handover in settled month (2026-10) -> delta record (2026-11)
    #    - other nurse -> 42501
    def2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_definition "
        "(id, tenant_id, tier, scope_level, scope_id, department_id, name, shift_code, created_by) "
        "VALUES (%s, %s, 'oncall_tier2', 'department', %s, %s, '内科二值', 'OC2', %s)",
        (def2, t, dept_a, dept_a, nd_rw),
    )
    sched_open = uuid.uuid4()
    sched_frozen = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_schedule_entry "
        "(id, tenant_id, definition_id, tier, scope_level, scope_id, department_id, duty_date, "
        "staff_id, staff_ward_id, shift_code, segments, shift_start_at, shift_end_at, status, "
        "published_version, published_by, published_at, created_by) VALUES "
        "(%s, %s, %s, 'oncall_tier2', 'department', %s, %s, '2026-11-12', %s, %s, 'OC2', %s, "
        "'2026-11-12T18:00:00+08:00', '2026-11-13T08:00:00+08:00', 'published', 1, %s, now(), %s), "
        "(%s, %s, %s, 'oncall_tier2', 'department', %s, %s, '2026-10-28', %s, %s, 'OC2', %s, "
        "'2026-10-28T18:00:00+08:00', '2026-10-29T08:00:00+08:00', 'published', 1, %s, now(), %s)",
        (
            sched_open,
            t,
            def2,
            dept_a,
            dept_a,
            s1,
            w1,
            Jsonb([{"start": "18:00", "end": "08:00", "day_offset": 0}]),
            nd_rw,
            nd_rw,
            sched_frozen,
            t,
            def2,
            dept_a,
            dept_a,
            s1,
            w1,
            Jsonb([{"start": "18:00", "end": "08:00", "day_offset": 0}]),
            nd_rw,
            nd_rw,
        ),
    )
    ev_open = uuid.uuid4()
    ev_frozen = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, department_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_schedule_entry_id, shift_code, shift_start_at, "
        "shift_end_at, status, called_by, called_at, arrived_by, arrived_at, handed_over_by, "
        "handed_over_at, actual_on_duty_minutes) VALUES "
        "(%s, %s, 'oncall_tier2', 'department', %s, %s, %s, %s, '2026-11-12', "
        "'tiered_oncall_schedule', %s, 'OC2', '2026-11-12T18:00:00+08:00', "
        "'2026-11-13T08:00:00+08:00', 'handed_over', %s, '2026-11-12T20:00:00+08:00', "
        "%s, '2026-11-12T20:15:00+08:00', %s, '2026-11-12T22:30:00+08:00', 135), "
        "(%s, %s, 'oncall_tier2', 'department', %s, %s, %s, %s, '2026-10-28', "
        "'tiered_oncall_schedule', %s, 'OC2', '2026-10-28T18:00:00+08:00', "
        "'2026-10-29T08:00:00+08:00', 'handed_over', %s, '2026-10-28T20:00:00+08:00', "
        "%s, '2026-10-28T20:15:00+08:00', %s, '2026-10-28T21:45:00+08:00', 90)",
        (
            ev_open,
            t,
            dept_a,
            dept_a,
            s1,
            w1,
            sched_open,
            nd_rw,
            nurse1,
            nurse1,
            ev_frozen,
            t,
            dept_a,
            dept_a,
            s1,
            w1,
            sched_frozen,
            nd_rw,
            nurse1,
            nurse1,
        ),
    )

    with connect_dicts(app_dsn) as app_conn:
        # Other nurse -> 42501
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nurse",
                user_id=nurse2,
                staff_id=s2,
                read_wards=[w2],
            )
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege) as e_other,
                app_conn.transaction(),
            ):
                app_conn.execute(
                    "SELECT sync_oncall_handover_work_hours(%s) AS res", (ev_open,)
                ).fetchone()
            assert e_other.value.sqlstate == "42501"

        # Nurse1 self handover in open month -> created_entry (135 min), replay -> existing_entry
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nurse",
                user_id=nurse1,
                staff_id=s1,
                read_wards=[w1],
            )
            r1 = app_conn.execute(
                "SELECT sync_oncall_handover_work_hours(%s) AS res", (ev_open,)
            ).fetchone()
            assert r1 is not None
            assert r1["res"]["action"] == "created_entry"
            assert r1["res"]["minutes"] == 135

            r1_dup = app_conn.execute(
                "SELECT sync_oncall_handover_work_hours(%s) AS res", (ev_open,)
            ).fetchone()
            assert r1_dup is not None
            assert r1_dup["res"]["action"] == "existing_entry"

            # Nurse1 self handover in settled month 2026-10 -> created_delta targeting 2026-11
            r2 = app_conn.execute(
                "SELECT sync_oncall_handover_work_hours(%s) AS res", (ev_frozen,)
            ).fetchone()
            assert r2 is not None
            assert r2["res"]["action"] == "created_delta"
            assert r2["res"]["original_month"] == "2026-10"
            assert r2["res"]["target_month"] == "2026-11"
            assert r2["res"]["minutes"] == 90


def test_0021_stateful_downgrade_refused_and_clean_downgrade_succeeds(
    cluster: LocalCluster,
) -> None:
    db_name = f"s37_down_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    url = cluster.url(OWNER_ROLE, db_name)
    dsn = cluster.dsn(OWNER_ROLE, db_name)
    migrate.upgrade(url, "0021")

    # Clean DB downgrades cleanly to 0020 and re-upgrades to 0021
    command.downgrade(migrate.config(url), "0020")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0020",)
    migrate.upgrade(url, "0021")

    # Seed S37 data -> 0021->0020 must be refused and data preserved
    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "S37降级测试医院")
        w = admin.create_ward(conn, t, "W1", "心内一区")
        u = admin.create_user(conn, t, "护长", "head_nurse", [w])
        rule_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO hours_comp_rule_config "
            "(id, tenant_id, scope_level, scope_id, ward_id, updated_by) "
            "VALUES (%s, %s, 'ward', %s, %s, %s)",
            (rule_id, t, w, w, u),
        )

    with pytest.raises(ProgrammingError, match="Cannot downgrade 0021->0020"):
        command.downgrade(migrate.config(url), "0020")

    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0021",)
        assert conn.execute(
            "SELECT count(*) FROM hours_comp_rule_config WHERE id = %s", (rule_id,)
        ).fetchone() == (1,)


def test_s05_ac09_save_rule_set_static_guard() -> None:
    """S05 AC-09: save_rule_set( may only be called in allowed modules."""
    root = Path(__file__).resolve().parents[1] / "src" / "nsched_api"
    allowed = {
        root / "domain" / "rules.py",
        root / "domain" / "proposals.py",
        root / "routes" / "templates.py",
        root / "routes" / "rule_sets.py",
    }
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path in allowed:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else (func.attr if isinstance(func, ast.Attribute) else None)
                )
                if name == "save_rule_set":
                    violations.append(f"{path}:{node.lineno}")
    assert violations == [], f"S05 AC-09 violation: {violations}"
