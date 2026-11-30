"""S36 T1 (AC-06): migration 0020, composite FKs, dual-layer fail-closed RLS,
nurse anti-tampering trigger, cross-tier/cross-ward conflict SECURITY DEFINER,
stateful downgrade guard 0020->0019, S23 preflight sync, and S05 AC-09 static guard.
"""

from __future__ import annotations

import ast
import uuid
from datetime import UTC, datetime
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
    t = admin.create_tenant(owner, "S36迁移测试医院")
    campus_a = admin.create_site(owner, t, "CA", "本部院区")
    campus_b = admin.create_site(owner, t, "CB", "分院院区")
    dept_a = admin.create_department(owner, t, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t, "DB", "外科大科", campus_b)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus_a], department_id=dept_a)
    w2 = admin.create_ward(owner, t, "W2", "神外一区", [campus_b], department_id=dept_b)

    nd_rw = admin.create_user(owner, t, "护理部读写", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_rw, "campus", campus_a, "write")
    nd_ro = admin.create_user(owner, t, "护理部只读", "nursing_dept")
    dh_a = admin.create_user(owner, t, "内科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_a, "department", dept_a, "write")
    hn_w1 = admin.create_user(owner, t, "心内护长", "head_nurse", [w1])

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
        "nd_ro": nd_ro,
        "dh_a": dh_a,
        "hn_w1": hn_w1,
        "s1": s1,
        "s2": s2,
        "nurse1": nurse1,
        "nurse2": nurse2,
    }


def test_0020_schema_constraints_unique_index_and_preflight_sync(owner: psycopg.Connection) -> None:
    assert upgrade_preflight.HEAD_REVISION >= "0020"
    assert "0020" in upgrade_preflight.REVISIONS

    tables = {
        r[0]
        for r in owner.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    }
    assert {
        "oncall_definition",
        "oncall_rotation_member",
        "oncall_schedule_entry",
        "oncall_event",
    } <= tables

    env = _seed_org(owner)
    t, w1, dept_a, campus_a = env["tenant"], env["w1"], env["dept_a"], env["campus_a"]
    s1, hn_w1, dh_a = env["s1"], env["hn_w1"], env["dh_a"]

    # Tier/scope binding CHECK: standby cannot bind to department
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO oncall_definition "
            "(id, tenant_id, tier, scope_level, scope_id, department_id, name, "
            "shift_code, created_by) "
            "VALUES (%s, %s, 'standby', 'department', %s, %s, '错绑', 'SB', %s)",
            (uuid.uuid4(), t, dept_a, dept_a, dh_a),
        )

    # Valid tier2 definition & schedule entry
    def2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_definition "
        "(id, tenant_id, tier, scope_level, scope_id, department_id, name, shift_code, created_by) "
        "VALUES (%s, %s, 'oncall_tier2', 'department', %s, %s, '内科二值', 'OC2', %s)",
        (def2, t, dept_a, dept_a, dh_a),
    )
    sched_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_schedule_entry "
        "(id, tenant_id, definition_id, tier, scope_level, scope_id, department_id, "
        "duty_date, staff_id, staff_ward_id, shift_code, shift_start_at, shift_end_at, "
        "status, published_version, published_by, published_at, created_by) "
        "VALUES (%s, %s, %s, 'oncall_tier2', 'department', %s, %s, '2026-12-14', %s, %s, 'OC2', "
        "'2026-12-14T22:00:00+08:00', '2026-12-15T08:00:00+08:00', 'published', 1, %s, now(), %s)",
        (sched_id, t, def2, dept_a, dept_a, s1, w1, dh_a, dh_a),
    )

    # actual_on_duty_minutes CHECK rejects wrong calculation
    ev1 = uuid.uuid4()
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO oncall_event "
            "(id, tenant_id, tier, scope_level, scope_id, department_id, staff_id, staff_ward_id, "
            "duty_date, source_kind, source_schedule_entry_id, shift_code, "
            "shift_start_at, shift_end_at, status, called_by, called_at, "
            "arrived_by, arrived_at, handed_over_by, handed_over_at, actual_on_duty_minutes) "
            "VALUES (%s, %s, 'oncall_tier2', 'department', %s, %s, %s, %s, '2026-12-14', "
            "'tiered_oncall_schedule', %s, 'OC2', '2026-12-14T22:00:00+08:00', "
            "'2026-12-15T08:00:00+08:00', 'handed_over', %s, '2026-12-14T23:30:00+08:00', "
            "%s, '2026-12-15T00:15:00+08:00', %s, '2026-12-15T02:30:00+08:00', 999)",
            (ev1, t, dept_a, dept_a, s1, w1, sched_id, dh_a, dh_a, dh_a),
        )

    # Partial unique index blocks 2nd arrived event for same staff
    ev_a1 = uuid.uuid4()
    ev_a2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, department_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_schedule_entry_id, shift_code, "
        "shift_start_at, shift_end_at, status, called_by, called_at, arrived_by, arrived_at) "
        "VALUES (%s, %s, 'oncall_tier2', 'department', %s, %s, %s, %s, '2026-12-14', "
        "'tiered_oncall_schedule', %s, 'OC2', '2026-12-14T22:00:00+08:00', "
        "'2026-12-15T08:00:00+08:00', 'arrived', %s, '2026-12-14T23:30:00+08:00', "
        "%s, '2026-12-15T00:15:00+08:00')",
        (ev_a1, t, dept_a, dept_a, s1, w1, sched_id, dh_a, dh_a),
    )
    with pytest.raises(psycopg.errors.UniqueViolation) as exc_info:
        owner.execute(
            "INSERT INTO oncall_event "
            "(id, tenant_id, tier, scope_level, scope_id, department_id, staff_id, staff_ward_id, "
            "duty_date, source_kind, source_schedule_entry_id, shift_code, "
            "shift_start_at, shift_end_at, status, called_by, called_at, arrived_by, arrived_at) "
            "VALUES (%s, %s, 'oncall_tier2', 'department', %s, %s, %s, %s, '2026-12-14', "
            "'tiered_oncall_schedule', %s, 'OC2', '2026-12-14T22:00:00+08:00', "
            "'2026-12-15T08:00:00+08:00', 'arrived', %s, '2026-12-14T23:35:00+08:00', "
            "%s, '2026-12-15T00:20:00+08:00')",
            (ev_a2, t, dept_a, dept_a, s1, w1, sched_id, dh_a, dh_a),
        )
    assert exc_info.value.diag.constraint_name == "oncall_event_staff_active_arrived_uniq"
    assert campus_a and hn_w1


def test_0020_fail_closed_rls_nurse_guard_trigger_and_conflict_fn(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    env = _seed_org(owner)
    t, campus_a, dept_a, w1, w2 = (
        env["tenant"],
        env["campus_a"],
        env["dept_a"],
        env["w1"],
        env["w2"],
    )
    nd_rw, nd_ro, dh_a, hn_w1 = env["nd_rw"], env["nd_ro"], env["dh_a"], env["hn_w1"]
    s1, nurse1, nurse2 = env["s1"], env["nurse1"], env["nurse2"]

    def3 = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_definition "
        "(id, tenant_id, tier, scope_level, scope_id, campus_id, name, shift_code, created_by) "
        "VALUES (%s, %s, 'oncall_tier3', 'campus', %s, %s, '本部三值', 'OC3', %s)",
        (def3, t, campus_a, campus_a, nd_rw),
    )
    sched3 = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_schedule_entry "
        "(id, tenant_id, definition_id, tier, scope_level, scope_id, campus_id, "
        "duty_date, staff_id, staff_ward_id, shift_code, shift_start_at, shift_end_at, "
        "status, published_version, published_by, published_at, created_by) "
        "VALUES (%s, %s, %s, 'oncall_tier3', 'campus', %s, %s, '2026-12-14', %s, %s, 'OC3', "
        "'2026-12-14T22:00:00+08:00', '2026-12-15T08:00:00+08:00', 'published', 1, %s, now(), %s)",
        (sched3, t, def3, campus_a, campus_a, s1, w1, nd_rw, nd_rw),
    )
    ev3 = uuid.uuid4()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, campus_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_schedule_entry_id, shift_code, "
        "shift_start_at, shift_end_at, status, called_by, called_at) "
        "VALUES (%s, %s, 'oncall_tier3', 'campus', %s, %s, %s, %s, '2026-12-14', "
        "'tiered_oncall_schedule', %s, 'OC3', '2026-12-14T22:00:00+08:00', "
        "'2026-12-15T08:00:00+08:00', 'called', %s, '2026-12-14T23:30:00+08:00')",
        (ev3, t, campus_a, campus_a, s1, w1, sched3, nd_rw),
    )

    with connect_dicts(app_dsn) as app_conn:
        # 1. Fail-closed with unset GUCs: 0 rows
        with app_conn.transaction():
            assert app_conn.execute("SELECT id FROM oncall_definition").fetchall() == []
            assert app_conn.execute("SELECT id FROM oncall_event").fetchall() == []

        # 2. Read-only nursing_dept (empty write_campus_ids) cannot insert campus definition
        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nursing_dept",
                user_id=nd_ro,
                read_campuses=[campus_a],
                write_campuses=[],
            )
            app_conn.execute(
                "INSERT INTO oncall_definition "
                "(id, tenant_id, tier, scope_level, scope_id, campus_id, name, "
                "shift_code, created_by) "
                "VALUES (%s, %s, 'oncall_tier3', 'campus', %s, %s, '越权三值', 'OC3X', %s)",
                (uuid.uuid4(), t, campus_a, campus_a, nd_ro),
            )

        # 3. Read-only nursing_dept still cannot insert bcc_notification
        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nursing_dept",
                user_id=nd_ro,
                read_wards=[w1],
                write_wards=[],
            )
            app_conn.execute(
                "INSERT INTO bcc_notification "
                "(id, tenant_id, ward_id, recipient_user_id, recipient_staff_id, "
                "event_type, ref_type, ref_id, title, body, created_by) "
                "VALUES (%s, %s, %s, %s, %s, 'oncall_called', 'oncall_event', %s, 't', 'b', %s)",
                (uuid.uuid4(), t, w1, nurse1, s1, str(ev3), nd_ro),
            )

        # 4. dept_head_nurse can insert/select own ward_id IS NULL audit_event
        audit_dh = uuid.uuid4()
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="dept_head_nurse",
                user_id=dh_a,
                read_depts=[dept_a],
                write_depts=[dept_a],
            )
            app_conn.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, ward_id, actor_user_id, action, target_type, "
                "target_id, detail, trace_id) "
                "VALUES (%s, %s, NULL, %s, 'oncall.definition.create', "
                "'oncall_definition', %s, '{}', 'tr')",
                (audit_dh, t, dh_a, str(def3)),
            )
            rows = app_conn.execute(
                "SELECT id FROM audit_event WHERE id = %s", (audit_dh,)
            ).fetchall()
            assert [r["id"] for r in rows] == [audit_dh]

        # 5. Nurse anti-tampering trigger blocks duty_date/shift_code/version tampering
        for bad_sql, params in [
            (
                "UPDATE oncall_event SET status = 'arrived', arrived_by = %s, "
                "arrived_at = '2026-12-15T00:15:00+08:00', duty_date = '2026-12-15', "
                "version = version + 1 WHERE id = %s",
                (nurse1, ev3),
            ),
            (
                "UPDATE oncall_event SET status = 'arrived', arrived_by = %s, "
                "arrived_at = '2026-12-15T00:15:00+08:00', shift_code = 'HACK', "
                "version = version + 1 WHERE id = %s",
                (nurse1, ev3),
            ),
            (
                "UPDATE oncall_event SET status = 'arrived', arrived_by = %s, "
                "arrived_at = '2026-12-15T00:15:00+08:00' WHERE id = %s",
                (nurse1, ev3),
            ),
        ]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), app_conn.transaction():
                _set_gucs(
                    app_conn,
                    tenant_id=t,
                    role="nurse",
                    user_id=nurse1,
                    staff_id=s1,
                    read_wards=[w1],
                )
                app_conn.execute(trusted(bad_sql), params)

        # 6. Nurse valid called -> arrived + self bcc insert
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nurse",
                user_id=nurse1,
                staff_id=s1,
                read_wards=[w1],
            )
            app_conn.execute(
                "UPDATE oncall_event SET status = 'arrived', arrived_by = %s, "
                "arrived_at = '2026-12-15T00:15:00+08:00', arrival_note = '已到岗', "
                "version = version + 1, updated_at = now() WHERE id = %s",
                (nurse1, ev3),
            )
            app_conn.execute(
                "INSERT INTO bcc_notification "
                "(id, tenant_id, ward_id, recipient_user_id, recipient_staff_id, "
                "event_type, ref_type, ref_id, title, body, created_by) "
                "VALUES (%s, %s, %s, %s, %s, 'oncall_arrived', 'oncall_event', %s, "
                "'到岗回执', '已到岗', %s)",
                (uuid.uuid4(), t, w1, nurse1, s1, str(ev3), nurse1),
            )

        # 7. Cross-tier conflict SECURITY DEFINER detects conflict despite RLS
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="head_nurse",
                user_id=hn_w1,
                read_wards=[w1],
                write_wards=[w1],
            )
            assert (
                app_conn.execute("SELECT id FROM oncall_event WHERE id = %s", (ev3,)).fetchone()
                is None
            )
            res = app_conn.execute(
                "SELECT check_staff_oncall_duty_conflict(%s, %s::timestamptz, NULL) AS conflict",
                (s1, "2026-12-15T01:00:00+08:00"),
            ).fetchone()
            assert res is not None and res["conflict"] is not None
            assert res["conflict"]["conflict_kind"] == "active_oncall_event"
            assert res["conflict"]["tier"] == "oncall_tier3"

        # 8. Unauthorized nurse2 cannot call check_staff_oncall_duty_conflict for s1
        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nurse",
                user_id=nurse2,
                staff_id=env["s2"],
                read_wards=[w2],
            )
            app_conn.execute(
                "SELECT check_staff_oncall_duty_conflict(%s, %s::timestamptz, NULL)",
                (s1, "2026-12-15T01:00:00+08:00"),
            )

        # 9. Nurse valid arrived -> handed_over with exact actual_on_duty_minutes = 135
        with app_conn.transaction():
            _set_gucs(
                app_conn,
                tenant_id=t,
                role="nurse",
                user_id=nurse1,
                staff_id=s1,
                read_wards=[w1],
            )
            app_conn.execute(
                "UPDATE oncall_event SET status = 'handed_over', handed_over_by = %s, "
                "handed_over_at = '2026-12-15T02:30:00+08:00', actual_on_duty_minutes = 135, "
                "handover_note = '交接完毕', version = version + 1, updated_at = now() "
                "WHERE id = %s",
                (nurse1, ev3),
            )

    # 10. Cross-ward published primary shift conflict (including overnight shift & ward redaction)
    period_w2 = uuid.uuid4()
    rv_w2 = uuid.uuid4()
    st_n = uuid.uuid4()
    # Link w2 staff as s1's predecessor via previous_staff_id (Codex R5 P1-2 lineage)
    s1_support = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S01SUP', 'E001', '张护士支援')",
        (s1_support, t, w2),
    )
    owner.execute(
        "UPDATE staff SET previous_staff_id = %s WHERE id = %s",
        (s1_support, s1),
    )
    owner.execute(
        "INSERT INTO shift_type "
        "(id, tenant_id, ward_id, code, display_name, color, state, paid_minutes, "
        "is_night, segments) "
        "VALUES (%s, %s, %s, 'N', '夜班', '#1D4ED8', 'work', 600, true, %s)",
        (st_n, t, w2, Jsonb([{"start": "22:00", "end": "08:00", "day_offset": 0}])),
    )
    owner.execute(
        "INSERT INTO schedule_period "
        "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
        "VALUES (%s, %s, %s, '2026-12-14', '2026-12-20', 1, 1)",
        (period_w2, t, w2),
    )
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
        "rule_set_version, config_version, requests_version, hard_violations, publishable) "
        "VALUES (%s, %s, %s, %s, 1, 'manual', '{}', %s, 1, 1, 0, 0, true)",
        (
            rv_w2,
            t,
            w2,
            period_w2,
            Jsonb(
                [
                    {
                        "assignment_id": "a-night-1",
                        "staff": "S01SUP",
                        "date": "2026-12-16",
                        "shift_code": "N",
                        "slot": "primary",
                        "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                    }
                ]
            ),
        ),
    )
    with connect_dicts(app_dsn) as app_conn, app_conn.transaction():
        _set_gucs(
            app_conn,
            tenant_id=t,
            role="head_nurse",
            user_id=hn_w1,
            read_wards=[w1],
            write_wards=[w1],
        )
        res = app_conn.execute(
            "SELECT check_staff_oncall_duty_conflict(%s, %s::timestamptz, NULL) AS conflict",
            (s1, "2026-12-17T03:00:00+08:00"),
        ).fetchone()
        assert res is not None and res["conflict"] is not None
        c = res["conflict"]
        assert c["conflict_kind"] == "published_primary_shift"
        assert c["date"] == "2026-12-16"
        assert c["shift_code"] == "N"
        # w2 is NOT in hn_w1's read_wards -> ward_id/period_id/roster_version must be omitted
        assert "ward_id" not in c
        assert "period_id" not in c
        # At 08:00 (end of half-open interval), no conflict!
        res_after = app_conn.execute(
            "SELECT check_staff_oncall_duty_conflict(%s, %s::timestamptz, NULL) AS conflict",
            (s1, "2026-12-17T08:00:00+08:00"),
        ).fetchone()
        assert res_after is not None and res_after["conflict"] is None


def test_0020_stateful_downgrade_refused_and_clean_downgrade_succeeds(
    cluster: LocalCluster,
) -> None:
    dbname = f"s36_down_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    url = cluster.url(OWNER_ROLE, dbname)
    dsn = cluster.dsn(OWNER_ROLE, dbname)
    migrate.upgrade(url, "0020")

    # Clean DB downgrades cleanly to 0019 and re-upgrades to 0020
    command.downgrade(migrate.config(url), "0019")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0019",)
    migrate.upgrade(url, "0020")

    # Seed S36 data -> 0020->0019 must be refused and data preserved
    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "降级测试院")
        w = admin.create_ward(conn, t, "WD", "测试病区")
        u = admin.create_user(conn, t, "护长", "head_nurse", [w])
        did = uuid.uuid4()
        conn.execute(
            "INSERT INTO oncall_definition "
            "(id, tenant_id, tier, scope_level, scope_id, ward_id, name, shift_code, created_by) "
            "VALUES (%s, %s, 'standby', 'ward', %s, %s, '备班1', 'SB', %s)",
            (did, t, w, w, u),
        )
    with pytest.raises(ProgrammingError, match="Cannot downgrade 0020->0019"):
        command.downgrade(migrate.config(url), "0019")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0020",)
        assert conn.execute(
            "SELECT id FROM oncall_definition WHERE id = %s", (did,)
        ).fetchone() == (did,)


def test_s05_ac09_save_rule_set_static_guard() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "nsched_api"
    allowed = {
        "domain/proposals.py",
        "routes/templates.py",
        "routes/rule_sets.py",
    }
    violations: list[str] = []
    for path in src_root.rglob("*.py"):
        rel = path.relative_to(src_root).as_posix()
        if rel in allowed or rel == "domain/rules.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else (func.attr if isinstance(func, ast.Attribute) else None)
                )
                if name == "save_rule_set":
                    violations.append(f"{rel}:{node.lineno}")
    assert violations == [], f"S05 AC-09 violations: {violations}"
    assert datetime.now(UTC) is not None
