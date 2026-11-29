"""Codex Independent Audit Remediation — Batch 3 (P2-01 ~ P2-05 Hardening & Evidence).

Covers all 5 remaining P2 defects:
- P2-01: Real-data positive control + 4-dimensional negative RLS isolation across core, privacy,
         oncall, hours/allowance/delta, and hospital-interface/performance tables.
- P2-02: Nurse period list/detail masks post-publish draft head versions (`roster_version`).
- P2-04: Attendance punch digest covers all billing/accounting fields; rejected punches do not
         occupy the external_punch_id unique key (0026 partial unique index); performance replay
         requires non-empty Idempotency-Key (400 IDEMPOTENCY_KEY_REQUIRED); all 5 .xlsx exports
         protect against Excel formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`) as text cells.
- P2-05: 0012 -> 0011 downgrade guard refuses dropping persistent native single-primary
         `assignment_id` rows even when `has_multi_assignments = false`.
"""

from __future__ import annotations

import hashlib
import io
import uuid

import openpyxl
import psycopg
import pytest
from alembic import command
from conftest import Api, assert_problem
from psycopg import sql
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.auth import load_principal
from nsched_api.db import Database
from nsched_api.domain.hours_payroll_export import build_deltas_workbook
from nsched_api.domain.monthly import export_monthly_workbook
from nsched_api.domain.oncall_export import build_oncall_events_workbook
from nsched_api.ids import uuid7
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster

API = "/api/v1"


def _hdr(token: str, *, idem: str | None = None, channel: str = "pc") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": channel}
    if idem is not None:
        h["Idempotency-Key"] = idem
    return h


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed_rls_world(owner: psycopg.Connection) -> dict:
    """Seed two tenants (A with Campus A/Ward A + Campus B/Ward B; B with Campus X/Ward X)
    and populate real rows across all business, privacy, oncall, finance, and interface tables
    in Tenant A / Campus A / Ward A.
    """
    ta = admin.create_tenant(owner, "P2-01医院A")
    ca = admin.create_site(owner, ta, "CA", "A本部院区")
    cb = admin.create_site(owner, ta, "CB", "A分院院区")
    da = admin.create_department(owner, ta, "DA", "A内科大科", ca)
    db_dept = admin.create_department(owner, ta, "DB", "A外科大科", cb)
    wa = admin.create_ward(owner, ta, "WA", "A心内一区", [ca], department_id=da)
    wa2 = admin.create_ward(owner, ta, "WA2", "A心内二区", [ca], department_id=da)
    wb = admin.create_ward(owner, ta, "WB", "A神外一区", [cb], department_id=db_dept)

    ha_uid = admin.create_user(owner, ta, "A心内护长", "head_nurse", [wa])
    hb_uid = admin.create_user(owner, ta, "A神外护长", "head_nurse", [wb])
    nd_ca_uid = admin.create_user(owner, ta, "A本部护理部", "nursing_dept")
    admin.grant_org_scope(owner, ta, nd_ca_uid, "campus", ca, "write")
    nd_wa1_uid = admin.create_user(owner, ta, "A心内一区单病区护理部", "nursing_dept")
    admin.grant_org_scope(owner, ta, nd_wa1_uid, "ward", wa, "write")
    nd_cb_uid = admin.create_user(owner, ta, "A分院护理部", "nursing_dept")
    admin.grant_org_scope(owner, ta, nd_cb_uid, "campus", cb, "write")

    tb = admin.create_tenant(owner, "P2-01医院B")
    cx = admin.create_site(owner, tb, "CX", "B院区")
    dx = admin.create_department(owner, tb, "DX", "B大科", cx)
    wx = admin.create_ward(owner, tb, "WX", "B一区", [cx], department_id=dx)
    hx_uid = admin.create_user(owner, tb, "B护长", "head_nurse", [wx])
    nd_b_uid = admin.create_user(owner, tb, "B护理部", "nursing_dept")
    admin.grant_org_scope(owner, tb, nd_b_uid, "tenant", tb, "write")

    # Core tables in Tenant A / Ward A
    staff_id = uuid7()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S001', 'EMP-RLS-01', '隔离测试护士01')",
        (staff_id, ta, wa),
    )
    shift_id = uuid7()
    owner.execute(
        "INSERT INTO shift_type (id, tenant_id, ward_id, code, display_name, color, state, "
        "paid_minutes, is_night) VALUES (%s, %s, %s, 'N', '夜班', '#2563EB', 'work', 480, true)",
        (shift_id, ta, wa),
    )
    period_id = uuid7()
    owner.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, "
        "roster_version, published_version) VALUES (%s, %s, %s, '2026-11-02', '2026-11-08', 1, 1)",
        (period_id, ta, wa),
    )
    rv_id = uuid7()
    owner.execute(
        "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, cells, "
        "rule_set_version, config_version, requests_version, hard_violations, publishable) "
        "VALUES (%s, %s, %s, %s, 1, 'manual', '{}', 1, 1, 0, 0, true)",
        (rv_id, ta, wa, period_id),
    )
    req_id = uuid7()
    owner.execute(
        "INSERT INTO period_request (id, tenant_id, ward_id, period_id, staff_id, kind, "
        "start_date, end_date, created_by) "
        "VALUES (%s, %s, %s, %s, %s, 'leave', '2026-11-03', '2026-11-03', %s)",
        (req_id, ta, wa, period_id, staff_id, ha_uid),
    )
    owner.execute(
        "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, created_by) "
        "VALUES (%s, %s, 1, '[]', %s)",
        (ta, wa, ha_uid),
    )

    # Privacy tables
    owner.execute(
        "INSERT INTO staff_pregnancy_lactation (id, tenant_id, ward_id, staff_id, status_type, "
        "start_date, end_date, recorded_by) "
        "VALUES (%s, %s, %s, %s, 'pregnancy', '2026-10-01', '2027-03-01', %s)",
        (uuid7(), ta, wa, staff_id, ha_uid),
    )
    ai_sess_id = uuid7()
    owner.execute(
        "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id) "
        "VALUES (%s, %s, %s, %s, 'rls-sess-01')",
        (ai_sess_id, ta, wa, ha_uid),
    )
    owner.execute(
        "INSERT INTO proposal (id, tenant_id, ward_id, ai_session_id, kind, target_rule_id, "
        "origin, quote, draft, base_version, preview, tool_call_id, expires_at) "
        "VALUES (%s, %s, %s, %s, 'rule.create', 'R1', 'interview', '隔离原话', '{}', 1, '{}', "
        "'tc1', now() + interval '7 days')",
        (uuid7(), ta, wa, ai_sess_id),
    )
    owner.execute(
        "INSERT INTO bcc_notification (id, tenant_id, ward_id, recipient_user_id, event_type, "
        "ref_type, ref_id, title, body, created_by) "
        "VALUES (%s, %s, %s, %s, 'manual_bcc', 'ward', %s, '私发通知', '仅收件人可见', %s)",
        (uuid7(), ta, wa, ha_uid, str(wa), ha_uid),
    )

    # Oncall tables (Campus A Tier-3 scope)
    oc_def_id = uuid7()
    owner.execute(
        "INSERT INTO oncall_definition (id, tenant_id, tier, scope_level, scope_id, campus_id, "
        "name, shift_code, created_by) "
        "VALUES (%s, %s, 'oncall_tier3', 'campus', %s, %s, '三值RLS', 'T3', %s)",
        (oc_def_id, ta, ca, ca, nd_ca_uid),
    )
    oc_sched_id = uuid7()
    owner.execute(
        "INSERT INTO oncall_schedule_entry (id, tenant_id, definition_id, tier, scope_level, "
        "scope_id, campus_id, duty_date, staff_id, staff_ward_id, shift_code, shift_start_at, "
        "shift_end_at, status, published_version, published_by, published_at, created_by) "
        "VALUES (%s, %s, %s, 'oncall_tier3', 'campus', %s, %s, '2026-11-05', %s, %s, 'T3', "
        "'2026-11-05T18:00:00+08:00', '2026-11-06T08:00:00+08:00', 'published', 1, %s, now(), %s)",
        (oc_sched_id, ta, oc_def_id, ca, ca, staff_id, wa, nd_ca_uid, nd_ca_uid),
    )
    owner.execute(
        "INSERT INTO oncall_event (id, tenant_id, tier, scope_level, scope_id, campus_id, "
        "source_kind, source_schedule_entry_id, staff_id, staff_ward_id, duty_date, shift_code, "
        "shift_start_at, shift_end_at, called_by, called_at, call_reason, status) "
        "VALUES (%s, %s, 'oncall_tier3', 'campus', %s, %s, 'tiered_oncall_schedule', %s, %s, %s, "
        "'2026-11-05', 'T3', '2026-11-05T18:00:00+08:00', '2026-11-06T08:00:00+08:00', "
        "%s, '2026-11-05T20:00:00+08:00', 'RLS呼叫', 'called')",
        (uuid7(), ta, ca, ca, oc_sched_id, staff_id, wa, nd_ca_uid),
    )

    # Hours / comp-leave / night allowance / delta tables (ward scope WA / campus CA)
    owner.execute(
        "INSERT INTO hours_comp_rule_config (id, tenant_id, scope_level, scope_id, ward_id, "
        "updated_by) VALUES (%s, %s, 'ward', %s, %s, %s)",
        (uuid7(), ta, wa, wa, ha_uid),
    )
    whe_id = uuid7()
    owner.execute(
        "INSERT INTO work_hour_entry (id, tenant_id, ward_id, staff_id, staff_ward_id, "
        "work_date, settlement_month, caliber, source_kind, source_entity_id, idempotency_key, "
        "shift_code, workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
        "created_by) VALUES (%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'actual', "
        "'actual_attendance', 'ent-rls-1', 'rls-whe-1', 'N', 480, 480, true, true, %s)",
        (whe_id, ta, wa, staff_id, wa, ha_uid),
    )
    owner.execute(
        "INSERT INTO comp_leave_ledger (id, tenant_id, ward_id, staff_id, staff_ward_id, "
        "settlement_month, entry_type, comp_mode, delta_minutes, delta_days, "
        "standard_day_minutes_snapshot, remaining_minutes, idempotency_key, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11', 'accrual', 'standard_hours', 240, 0.50, "
        "480, 240, 'rls-comp-1', %s)",
        (uuid7(), ta, wa, staff_id, wa, ha_uid),
    )
    std_id = uuid7()
    owner.execute(
        "INSERT INTO night_allowance_standard (id, tenant_id, scope_level, scope_id, campus_id, "
        "shift_code, unit_amount_cents, effective_from, created_by, updated_by) "
        "VALUES (%s, %s, 'campus', %s, %s, 'N', 10000, '2026-01-01', %s, %s)",
        (std_id, ta, ca, ca, nd_ca_uid, nd_ca_uid),
    )
    claim_id = uuid7()
    owner.execute(
        "INSERT INTO night_allowance_claim (id, tenant_id, ward_id, settlement_month, status, "
        "total_night_count, total_base_amount_cents, total_delta_amount_cents, "
        "total_payable_amount_cents, created_by) "
        "VALUES (%s, %s, %s, '2026-11', 'draft', 1, 10000, 0, 10000, %s)",
        (claim_id, ta, wa, ha_uid),
    )
    owner.execute(
        "INSERT INTO night_allowance_claim_item (id, tenant_id, ward_id, claim_id, "
        "settlement_month, staff_id, staff_ward_id, duty_date, shift_code, work_hour_entry_id, "
        "standard_id, standard_version, unit_amount_cents, amount_cents) "
        "VALUES (%s, %s, %s, %s, '2026-11', %s, %s, '2026-11-05', 'N', %s, %s, 1, 10000, 10000)",
        (uuid7(), ta, wa, claim_id, staff_id, wa, whe_id, std_id),
    )
    owner.execute(
        "INSERT INTO settlement_delta_record (id, tenant_id, ward_id, staff_id, staff_ward_id, "
        "original_month, target_month, original_record_id, original_record_kind, correction_key, "
        "delta_kind, delta_workload_minutes, delta_performance_minutes, delta_amount_cents, "
        "reason, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, 'work_hour_entry', "
        "'rls-delta-1', 'hours_and_allowance', 60, 60, 2000, 'RLS差额', %s)",
        (uuid7(), ta, wa, staff_id, wa, whe_id, ha_uid),
    )

    # Hospital interface & performance tables (Campus A / Ward A)
    deliv_id = uuid7()
    owner.execute(
        "INSERT INTO integration_delivery_batch (id, tenant_id, interface_kind, direction, "
        "delivery_id, payload_sha256, scope_level, scope_id, campus_id, status, created_by) "
        "VALUES (%s, %s, 'performance_push', 'outbound', 'rls-deliv-ca', %s, 'campus', %s, %s, "
        "'completed', %s)",
        (deliv_id, ta, _sha256("rls-deliv-ca"), ca, ca, nd_ca_uid),
    )
    owner.execute(
        "INSERT INTO hr_sync_record (id, tenant_id, batch_id, row_no, external_emp_no, "
        "staff_code, target_ward_id, target_ward_code, staff_id, staff_ward_id, action) "
        "VALUES (%s, %s, %s, 1, 'EMP-RLS-01', 'S001', %s, 'WA', %s, %s, 'create')",
        (uuid7(), ta, deliv_id, wa, staff_id, wa),
    )
    owner.execute(
        "INSERT INTO attendance_punch_record (id, tenant_id, batch_id, external_punch_id, "
        "external_emp_no, staff_code, staff_id, staff_ward_id, ward_id, punch_type, shift_code, "
        "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
        "payload_sha256, routing_mode, work_hour_entry_id, created_by) "
        "VALUES (%s, %s, %s, 'P-RLS-01', 'EMP-RLS-01', 'S001', %s, %s, %s, 'work', 'N', "
        "'2026-11-05T22:00:00+08:00', '2026-11-06T06:00:00+08:00', 480, '2026-11-05', '2026-11', "
        "%s, 'work_hour_entry', %s, %s)",
        (uuid7(), ta, deliv_id, staff_id, wa, wa, _sha256("P-RLS-01"), whe_id, nd_ca_uid),
    )
    pb_id = uuid7()
    owner.execute(
        "INSERT INTO performance_push_batch (id, tenant_id, delivery_batch_id, batch_key, "
        "scope_level, scope_id, campus_id, covered_ward_ids, settlement_month, caliber, "
        "push_mode, status, payload_sha256, created_by) "
        "VALUES (%s, %s, %s, 'rls-perf-ca', 'campus', %s, %s, %s, '2026-11', "
        "'actual_attendance', 'incremental_delta', 'pushed', %s, %s)",
        (pb_id, ta, deliv_id, ca, ca, [wa], _sha256("rls-perf-ca"), nd_ca_uid),
    )
    owner.execute(
        "INSERT INTO performance_push_item (id, tenant_id, push_batch_id, ward_id, staff_id, "
        "staff_ward_id, settlement_month, item_kind, source_record_id, record_fingerprint) "
        "VALUES (%s, %s, %s, %s, %s, %s, '2026-11', 'work_hours', %s, %s)",
        (uuid7(), ta, pb_id, wa, staff_id, wa, str(whe_id), _sha256("item-rls-1")),
    )

    # Rejected rows (ward_id IS NULL) in same-campus Campus A batch (for sibling ward A2)
    owner.execute(
        "INSERT INTO hr_sync_record (id, tenant_id, batch_id, row_no, external_emp_no, "
        "staff_code, target_ward_id, target_ward_code, action, reject_code, reject_reason) "
        "VALUES (%s, %s, %s, 2, 'EMP-REJ-A2', 'S999', NULL, 'WA2', 'rejected', "
        "'VALIDATION_FAILED', '同院区兄弟病区A2拒绝行')",
        (uuid7(), ta, deliv_id),
    )
    owner.execute(
        "INSERT INTO attendance_punch_record (id, tenant_id, batch_id, external_punch_id, "
        "external_emp_no, staff_code, staff_id, staff_ward_id, ward_id, punch_type, shift_code, "
        "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
        "payload_sha256, routing_mode, reject_code, reject_reason, created_by) "
        "VALUES (%s, %s, %s, 'P-RLS-REJ-A2', 'EMP-REJ-A2', 'S999', NULL, NULL, NULL, 'work', "
        "'N', '2026-11-05T22:00:00+08:00', '2026-11-06T06:00:00+08:00', 480, '2026-11-05', "
        "'2026-11', %s, 'rejected', 'VALIDATION_FAILED', '同院区兄弟病区A2拒绝打卡', %s)",
        (uuid7(), ta, deliv_id, _sha256("P-RLS-REJ-A2"), nd_ca_uid),
    )

    return {
        "ta": ta,
        "wa": wa,
        "wa2": wa2,
        "ha_uid": ha_uid,
        "hb_uid": hb_uid,
        "nd_ca_uid": nd_ca_uid,
        "nd_wa1_uid": nd_wa1_uid,
        "nd_cb_uid": nd_cb_uid,
        "hx_uid": hx_uid,
        "nd_b_uid": nd_b_uid,
    }


def test_p2_01_rls_positive_and_four_dimensional_negative_isolation(
    owner: psycopg.Connection,
    app_dsn: str,
) -> None:
    """P2-01: 25-table data-populated 4D RLS verification (16 ward-scoped + 9 campus/interface
    tables with positive control >= 1 row AND 4D negative controls: empty GUC, cross-tenant,
    same-tenant different ward/campus + same-campus sibling-ward rejected rows, revoked auth +
    direct SQL BCC revocation) paired with 51-table catalog-wide RLS metadata verification.
    """
    env = _seed_rls_world(owner)

    # 25 data-populated tables verified under head_nurse (Ward A) vs nursing_dept (Campus A)
    ward_head_tables = [
        "staff",
        "shift_type",
        "schedule_period",
        "roster_version",
        "period_request",
        "rule_set_version",
        "staff_pregnancy_lactation",
        "ai_session",
        "proposal",
        "bcc_notification",
        "hours_comp_rule_config",
        "work_hour_entry",
        "comp_leave_ledger",
        "night_allowance_claim",
        "night_allowance_claim_item",
        "settlement_delta_record",
    ]
    campus_nd_tables = [
        "oncall_definition",
        "oncall_schedule_entry",
        "oncall_event",
        "night_allowance_standard",
        "integration_delivery_batch",
        "hr_sync_record",
        "attendance_punch_record",
        "performance_push_batch",
        "performance_push_item",
    ]
    assert len(ward_head_tables) + len(campus_nd_tables) == 25

    # Catalog-wide RLS metadata check across all public business tables (51 RLS-enabled tables)
    rls_meta_rows = owner.execute(
        """
        SELECT c.relname, c.relrowsecurity
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public'
           AND c.relkind = 'r'
           AND c.relname NOT IN ('alembic_version', 'tenant', 'app_user', 'api_token', 'user_ward')
         ORDER BY c.relname
        """
    ).fetchall()
    assert len(rls_meta_rows) >= 50
    for relname, relrowsecurity in rls_meta_rows:
        assert relrowsecurity is True, f"Table public.{relname} must have RLS enabled"

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_ha = load_principal(conn, env["ha_uid"])
            p_hb = load_principal(conn, env["hb_uid"])
            p_hx = load_principal(conn, env["hx_uid"])
            p_nd_ca = load_principal(conn, env["nd_ca_uid"])
            p_nd_wa1 = load_principal(conn, env["nd_wa1_uid"])
            p_nd_cb = load_principal(conn, env["nd_cb_uid"])
            p_nd_b = load_principal(conn, env["nd_b_uid"])
        assert p_ha and p_hb and p_hx and p_nd_ca and p_nd_wa1 and p_nd_cb and p_nd_b

        def _count_as(principal, table: str) -> int:
            with db.tx_for_principal(principal) as c:
                row = c.execute(
                    sql.SQL("SELECT count(*) AS n FROM public.{}").format(sql.Identifier(table))
                ).fetchone()
                assert row is not None
                return int(row["n"])

        # 1. Positive controls (>= 1 row across all 25 data-populated tables)
        for tbl in ward_head_tables:
            assert _count_as(p_ha, tbl) >= 1, f"Positive control failed for {tbl} under head_nurse"
        for tbl in campus_nd_tables:
            assert _count_as(p_nd_ca, tbl) >= 1, (
                f"Positive control failed for {tbl} under campus-A nursing_dept"
            )

        # 1b. Same-campus single-ward A1 nursing_dept cannot see Campus A rejected rows (P1-06)
        with db.tx_for_principal(p_nd_ca) as c:
            r_hr_ca = c.execute(
                "SELECT count(*) AS n FROM public.hr_sync_record WHERE target_ward_id IS NULL"
            ).fetchone()
            assert r_hr_ca is not None and int(r_hr_ca["n"]) == 1
            r_att_ca = c.execute(
                "SELECT count(*) AS n FROM public.attendance_punch_record WHERE ward_id IS NULL"
            ).fetchone()
            assert r_att_ca is not None and int(r_att_ca["n"]) == 1
        with db.tx_for_principal(p_nd_wa1) as c:
            r_hr_wa1 = c.execute(
                "SELECT count(*) AS n FROM public.hr_sync_record WHERE target_ward_id IS NULL"
            ).fetchone()
            assert r_hr_wa1 is not None and int(r_hr_wa1["n"]) == 0, (
                "Single-ward A1 account leaked same-campus rejected hr_sync_record row"
            )
            r_att_wa1 = c.execute(
                "SELECT count(*) AS n FROM public.attendance_punch_record WHERE ward_id IS NULL"
            ).fetchone()
            assert r_att_wa1 is not None and int(r_att_wa1["n"]) == 0, (
                "Single-ward A1 account leaked same-campus rejected attendance_punch_record row"
            )

        # 2. Negative control (a): empty GUC context -> 0 rows for every table
        with psycopg.connect(app_dsn, autocommit=True) as raw_app:
            for tbl in ward_head_tables + campus_nd_tables:
                r = raw_app.execute(
                    sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(tbl))
                ).fetchone()
                assert r is not None and r[0] == 0, f"Empty-GUC leak on {tbl}: {r}"

        # 3. Negative control (b): cross-tenant context -> 0 rows
        for tbl in ward_head_tables:
            assert _count_as(p_hx, tbl) == 0, f"Cross-tenant leak on {tbl} (head_nurse)"
            assert _count_as(p_nd_b, tbl) == 0, f"Cross-tenant leak on {tbl} (nursing_dept)"
        for tbl in campus_nd_tables:
            assert _count_as(p_nd_b, tbl) == 0, f"Cross-tenant leak on {tbl}"

        # 4. Negative control (c): same-tenant different ward / different campus -> 0 rows
        for tbl in ward_head_tables:
            assert _count_as(p_hb, tbl) == 0, f"Same-tenant sibling-ward leak on {tbl}"
        for tbl in campus_nd_tables:
            assert _count_as(p_nd_cb, tbl) == 0, f"Same-tenant sibling-campus leak on {tbl}"

        # 5. Negative control (d): revoke authorization for ha_uid & nd_ca_uid -> 0 rows
        owner.execute("DELETE FROM user_ward WHERE user_id = %s", (env["ha_uid"],))
        owner.execute(
            "UPDATE user_org_scope SET revoked_at = now() WHERE user_id = %s",
            (env["nd_ca_uid"],),
        )
        with db.tx() as conn:
            p_ha_revoked = load_principal(conn, env["ha_uid"])
            p_nd_ca_revoked = load_principal(conn, env["nd_ca_uid"])
        assert p_ha_revoked is not None and p_nd_ca_revoked is not None
        for tbl in ward_head_tables:
            if tbl == "bcc_notification":
                continue
            assert _count_as(p_ha_revoked, tbl) == 0, f"Revoked-auth leak on {tbl}"
        for tbl in campus_nd_tables:
            assert _count_as(p_nd_ca_revoked, tbl) == 0, f"Revoked-auth leak on {tbl}"

        # Direct nsched_app SQL check on bcc_notification under cleared/revoked actor GUC
        # (even with tenant_id still populated, empty actor_user_id yields strictly 0 rows)
        with db.tx(env["ta"], actor_role="head_nurse", actor_user_id=None) as c:
            bcc_cleared = c.execute("SELECT count(*) AS n FROM public.bcc_notification").fetchone()
            assert bcc_cleared is not None and int(bcc_cleared["n"]) == 0
        # Account deactivation blocks principal loading completely
        owner.execute("UPDATE app_user SET active = false WHERE id = %s", (env["ha_uid"],))
        with db.tx() as conn:
            assert load_principal(conn, env["ha_uid"]) is None
    finally:
        db.close()


def test_p2_02_nurse_period_masks_draft_head_versions(
    owner: psycopg.Connection,
    client,
) -> None:
    """P2-02(a): Nurse GET /periods and GET /periods/{id} mask draft roster_version so nurses
    cannot tell whether drafts were created before publish or edited after publish.
    """
    t = admin.create_tenant(owner, "P2-02周期隐私医院")
    site = admin.create_site(owner, t, "MAIN", "本部")
    ward = admin.create_ward(owner, t, "W1", "心内一区", [site])
    head_uid = admin.create_user(owner, t, "护长", "head_nurse", [ward])
    nurse_uid = admin.create_user(owner, t, "护士", "nurse", [ward])
    head_api = Api(client, admin.issue_token(owner, head_uid))
    nurse_api = Api(client, admin.issue_token(owner, nurse_uid))

    for s in (A, N, OFF):
        assert head_api.post(f"/wards/{ward}/shift-types", json=s).status_code == 201
    st_r = head_api.post(
        f"/wards/{ward}/staff",
        json={"code": "S001", "employee_no": "E001", "name": "护士甲"},
    )
    assert st_r.status_code == 201
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s",
        (uuid.UUID(st_r.json()["id"]), nurse_uid),
    )

    p = head_api.post(
        f"/wards/{ward}/periods",
        json={"start_date": "2026-12-07", "end_date": "2026-12-13", "holidays": []},
    ).json()
    pid = p["id"]

    # Save draft v1 and draft v2 (unpublished)
    c_a, c_n, c_off = A["code"], N["code"], OFF["code"]
    cells_v1 = {"S001": [c_a, c_a, c_a, c_a, c_a, c_off, c_off]}
    r1 = head_api.post(
        f"/wards/{ward}/periods/{pid}/rosters",
        json={"expected_version": 0, "cells": cells_v1, "locks": []},
    )
    assert r1.status_code == 201, r1.text
    cells_v2 = {"S001": [c_a, c_a, c_n, c_off, c_a, c_off, c_off]}
    r2 = head_api.post(
        f"/wards/{ward}/periods/{pid}/rosters",
        json={"expected_version": 1, "cells": cells_v2, "locks": []},
    )
    assert r2.status_code == 201, r2.text

    # Before publish: head sees roster_version=2, nurse MUST see roster_version=0
    head_det = head_api.get(f"/wards/{ward}/periods/{pid}").json()
    assert head_det["roster_version"] == 2
    assert head_det["published_version"] is None

    nurse_det = nurse_api.get(f"/wards/{ward}/periods/{pid}").json()
    nurse_list = nurse_api.get(f"/wards/{ward}/periods").json()
    assert nurse_det["roster_version"] == 0
    assert nurse_det["published_version"] is None
    assert nurse_det["workflow_status"] == "draft"
    assert nurse_list[0]["roster_version"] == 0

    # Publish v2
    pub = head_api.post(
        f"/wards/{ward}/periods/{pid}/publish",
        json={"expected_version": 2, "note": "首次发布"},
    )
    assert pub.status_code == 200, pub.text

    # Save post-publish drafts v3 and v4 (with unlock_reason for published cells)
    r3 = head_api.post(
        f"/wards/{ward}/periods/{pid}/rosters",
        json={
            "expected_version": 2,
            "cells": cells_v1,
            "locks": [],
            "unlock_reason": "护长调整草稿v3",
        },
    )
    assert r3.status_code == 201, r3.text
    r4 = head_api.post(
        f"/wards/{ward}/periods/{pid}/rosters",
        json={
            "expected_version": 3,
            "cells": cells_v2,
            "locks": [],
            "unlock_reason": "护长调整草稿v4",
        },
    )
    assert r4.status_code == 201, r4.text

    # Head sees roster_version=4, published_version=2; nurse MUST ONLY see roster_version=2!
    head_after = head_api.get(f"/wards/{ward}/periods/{pid}").json()
    assert head_after["roster_version"] == 4
    assert head_after["published_version"] == 2

    nurse_after_det = nurse_api.get(f"/wards/{ward}/periods/{pid}").json()
    nurse_after_list = nurse_api.get(f"/wards/{ward}/periods").json()
    assert nurse_after_det["roster_version"] == 2
    assert nurse_after_det["published_version"] == 2
    assert nurse_after_det["workflow_status"] == "published"
    assert nurse_after_list[0]["roster_version"] == 2
    assert nurse_after_list[0]["published_version"] == 2


def _seed_interface_env(owner: psycopg.Connection) -> dict:
    t = admin.create_tenant(owner, "P2-04接口安全医院")
    ca = admin.create_site(owner, t, "CA", "本部院区")
    da = admin.create_department(owner, t, "DA", "内科大科", ca)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [ca], department_id=da)
    w2 = admin.create_ward(owner, t, "W2", "心内二区", [ca], department_id=da)
    nd_uid = admin.create_user(owner, t, "护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_uid, "tenant", t, "write")
    nd_tok = admin.issue_token(owner, nd_uid)
    s1 = uuid7()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S001', 'EMP001', '张三')",
        (s1, t, w1),
    )
    return {
        "t": t,
        "ca": ca,
        "da": da,
        "w1": w1,
        "w2": w2,
        "nd_uid": nd_uid,
        "nd_tok": nd_tok,
        "s1": s1,
    }


def test_p2_04a_and_b_punch_digest_and_rejected_resubmit(
    owner: psycopg.Connection,
    client,
) -> None:
    """P2-04(a)+(b):
    - Rejected punch (missing HR staff) does NOT occupy external_punch_id unique key; after HR sync,
      resubmitting the exact same external_punch_id succeeds and lands in work_hour_entry.
    - Once accepted, replaying identical payload deduplicates, while mutating ANY billing field
      (is_night, night_allowance_eligible, ward_code, shift_code, clock_out_at/duration) raises
      409 INTEGRATION_IDEMPOTENCY_CONFLICT.
    """
    env = _seed_interface_env(owner)
    nd_tok = env["nd_tok"]

    # 1. Submit punch for not-yet-synced employee with atomic=False -> rejected
    r_rej = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-missing-hr-01",
            "atomic": False,
            "punches": [
                {
                    "external_punch_id": "PUNCH-LATE-HR-001",
                    "external_emp_no": "EMP-LATE-01",
                    "ward_code": "W1",
                    "punch_type": "work",
                    "shift_code": "N",
                    "clock_in_at": "2026-11-10T22:00:00+08:00",
                    "clock_out_at": "2026-11-11T06:00:00+08:00",
                    "is_night": True,
                    "night_allowance_eligible": True,
                }
            ],
        },
        headers=_hdr(nd_tok),
    )
    assert r_rej.status_code == 200, r_rej.text
    assert r_rej.json()["rejected_records"] == 1
    assert r_rej.json()["accepted_records"] == 0

    # 2. Sync HR master to add EMP-LATE-01
    r_hr = client.post(
        f"{API}/integrations/hr/sync",
        json={
            "delivery_id": "hr-add-late-01",
            "records": [
                {
                    "external_emp_no": "EMP-LATE-01",
                    "name": "补齐档案护士",
                    "ward_code": "W1",
                    "staff_level": "N2",
                }
            ],
        },
        headers=_hdr(nd_tok),
    )
    assert r_hr.status_code == 200, r_hr.text
    assert r_hr.json()["accepted_records"] == 1

    # 3. Resubmit EXACT SAME external_punch_id under a new delivery_id -> MUST SUCCEED!
    base_punch = {
        "external_punch_id": "PUNCH-LATE-HR-001",
        "external_emp_no": "EMP-LATE-01",
        "ward_code": "W1",
        "punch_type": "work",
        "shift_code": "N",
        "clock_in_at": "2026-11-10T22:00:00+08:00",
        "clock_out_at": "2026-11-11T06:00:00+08:00",
        "is_night": True,
        "night_allowance_eligible": True,
    }
    r_ok = client.post(
        f"{API}/integrations/attendance/punches",
        json={"delivery_id": "att-resubmit-ok-01", "atomic": True, "punches": [base_punch]},
        headers=_hdr(nd_tok),
    )
    assert r_ok.status_code == 200, r_ok.text
    body_ok = r_ok.json()
    assert body_ok["accepted_records"] == 1
    assert body_ok["records"][0]["routing_mode"] == "work_hour_entry"
    assert body_ok["records"][0]["work_hour_entry_id"] is not None

    # 4. Exact replay under new delivery_id -> deduplicated
    r_dup = client.post(
        f"{API}/integrations/attendance/punches",
        json={"delivery_id": "att-resubmit-dup-02", "atomic": True, "punches": [base_punch]},
        headers=_hdr(nd_tok),
    )
    assert r_dup.status_code == 200, r_dup.text
    assert r_dup.json()["deduplicated_records"] == 1
    assert r_dup.json()["accepted_records"] == 0

    # 5. Mutating ANY billing/accounting field with same external_punch_id -> 409 conflict
    mutations = [
        ("is_night", {**base_punch, "is_night": False}),
        ("night_allowance_eligible", {**base_punch, "night_allowance_eligible": False}),
        ("ward_code", {**base_punch, "ward_code": "W2"}),
        ("clock_out_at", {**base_punch, "clock_out_at": "2026-11-11T07:00:00+08:00"}),
        ("shift_code", {**base_punch, "shift_code": "A"}),
    ]
    for idx, (label, mutated) in enumerate(mutations, start=1):
        r_mut = client.post(
            f"{API}/integrations/attendance/punches",
            json={"delivery_id": f"att-mut-{idx}-{label}", "atomic": True, "punches": [mutated]},
            headers=_hdr(nd_tok),
        )
        assert_problem(r_mut, 409, "INTEGRATION_IDEMPOTENCY_CONFLICT")


def test_p2_04c_performance_replay_requires_idempotency_key(
    owner: psycopg.Connection,
    client,
) -> None:
    """P2-04(c): POST /integrations/performance/batches/{id}/replay requires non-empty
    Idempotency-Key (400 IDEMPOTENCY_KEY_REQUIRED), and deduplicates identical keys.
    """
    env = _seed_interface_env(owner)
    nd_tok = env["nd_tok"]

    r_push = client.post(
        f"{API}/integrations/performance/push",
        json={
            "batch_key": "perf-p2-04c-001",
            "settlement_month": "2026-11",
            "scope_level": "tenant",
            "caliber": "actual_attendance",
            "push_mode": "incremental_delta",
        },
        headers=_hdr(nd_tok),
    )
    assert r_push.status_code == 200, r_push.text
    batch_id = r_push.json()["id"]

    # Missing Idempotency-Key -> 400 IDEMPOTENCY_KEY_REQUIRED
    r_missing = client.post(
        f"{API}/integrations/performance/batches/{batch_id}/replay",
        json={},
        headers=_hdr(nd_tok),
    )
    assert_problem(r_missing, 400, "IDEMPOTENCY_KEY_REQUIRED")

    # Whitespace-only Idempotency-Key -> 400 IDEMPOTENCY_KEY_REQUIRED
    r_blank = client.post(
        f"{API}/integrations/performance/batches/{batch_id}/replay",
        json={},
        headers=_hdr(nd_tok, idem="   "),
    )
    assert_problem(r_blank, 400, "IDEMPOTENCY_KEY_REQUIRED")

    # Valid Idempotency-Key -> 200 replay_count == 1
    r_rep1 = client.post(
        f"{API}/integrations/performance/batches/{batch_id}/replay",
        json={},
        headers=_hdr(nd_tok, idem="replay-key-p2-04c-1"),
    )
    assert r_rep1.status_code == 200, r_rep1.text
    assert r_rep1.json()["replay_count"] == 1
    assert r_rep1.json()["deduplicated"] is False

    # Same Idempotency-Key -> deduplicated, replay_count remains 1
    r_rep2 = client.post(
        f"{API}/integrations/performance/batches/{batch_id}/replay",
        json={},
        headers=_hdr(nd_tok, idem="replay-key-p2-04c-1"),
    )
    assert r_rep2.status_code == 200, r_rep2.text
    assert r_rep2.json()["replay_count"] == 1
    assert r_rep2.json()["deduplicated"] is True


def _assert_safe_excel_text(wb: openpyxl.Workbook, payload: str) -> None:
    """Locate payload inside workbook read back by openpyxl and verify safe text storage."""
    found = False
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is None:
                    continue
                val = str(cell.value)
                if payload in val:
                    found = True
                    assert cell.data_type == "s", (
                        f"Cell {ws.title}!{cell.coordinate} must have data_type='s', "
                        f"got {cell.data_type!r} for value {cell.value!r}"
                    )
                    assert val.startswith("'"), (
                        f"Formula payload in {ws.title}!{cell.coordinate} was not escaped: "
                        f"{cell.value!r}"
                    )
    assert found, f"Injected payload {payload!r} not found in exported workbook"


def test_p2_04d_excel_formula_injection_protection_all_5_exports(
    owner: psycopg.Connection,
    client,
) -> None:
    """P2-04(d): All 5 .xlsx exports escape leading =, +, -, @, \\t, \\r and store as string
    cells (`data_type == 's'`), while keeping numeric columns numeric (`data_type == 'n'`).
    """
    payloads = [
        "=CMD|' /C calc'!A0",
        "+SUM(1,2)",
        "-1+1",
        "@SUM(A1:A2)",
        '\t=HYPERLINK("http://evil")',
        "\r=1+1",
    ]

    # 1. hours_payroll_export.py (settlement deltas)
    delta_rows = [
        {
            "id": str(uuid7()),
            "ward_name": payloads[0],
            "staff_code": payloads[1],
            "staff_name": "张三",
            "original_month": "2026-10",
            "target_month": "2026-11",
            "original_record_kind": "work_hour_entry",
            "original_record_id": str(uuid7()),
            "correction_key": payloads[2],
            "delta_kind": "hours_and_allowance",
            "delta_workload_minutes": -120,
            "delta_performance_minutes": -120,
            "delta_night_count": -1,
            "delta_amount_cents": -5000,
            "reason": payloads[3],
            "status": "pending",
            "created_at": "2026-11-01T10:00:00+08:00",
        }
    ]
    wb_delta = openpyxl.load_workbook(io.BytesIO(build_deltas_workbook(delta_rows)))
    for p in payloads[:4]:
        _assert_safe_excel_text(wb_delta, p)
    # Numeric negative values stay numeric!
    ws_d = wb_delta.worksheets[0]
    assert ws_d.cell(row=2, column=10).data_type == "n"
    assert ws_d.cell(row=2, column=10).value == -120

    # 2. oncall_export.py
    oc_rows = [
        {
            "tier": "standby",
            "scope_name": payloads[0],
            "duty_date": "2026-11-05",
            "staff_name": payloads[1],
            "staff_code": "S001",
            "shift_code": "SB",
            "shift_start_at": "2026-11-05T18:00:00+08:00",
            "shift_end_at": "2026-11-06T08:00:00+08:00",
            "called_at": "2026-11-05T20:00:00+08:00",
            "arrived_at": "2026-11-05T20:15:00+08:00",
            "handed_over_at": "2026-11-05T22:15:00+08:00",
            "actual_on_duty_minutes": 120,
            "status": "handed_over",
            "call_reason": payloads[4],
            "handover_note": payloads[5],
        }
    ]
    wb_oc = openpyxl.load_workbook(io.BytesIO(build_oncall_events_workbook(oc_rows)))
    for p in (payloads[0], payloads[1], payloads[4], "=1+1"):
        _assert_safe_excel_text(wb_oc, p)
    assert wb_oc.worksheets[0].cell(row=2, column=10).data_type == "n"

    # 3. monthly.py
    monthly_data = {
        "ward_name": payloads[0],
        "month": "2026-11",
        "dates": ["2026-11-02"],
        "holidays": [],
        "has_draft_weeks": False,
        "periods": [],
        "staff": [{"code": "S001", "name": payloads[2]}],
        "cells": {"S001": ["A"]},
        "assignments": [],
        "staff_summary": {
            "S001": {
                "work_days": 1,
                "rest_days": 0,
                "nights": 0,
                "weekends": 0,
                "holidays": 0,
                "paid_minutes": 480,
                "scheduled_minutes": 480,
                "shift_counts": {"A": 1},
            }
        },
        "_shift_colors": {},
    }
    monthly_bytes, _ = export_monthly_workbook(monthly_data, is_nurse=False)
    wb_mon = openpyxl.load_workbook(io.BytesIO(monthly_bytes))
    _assert_safe_excel_text(wb_mon, payloads[0])
    _assert_safe_excel_text(wb_mon, payloads[2])

    # 4 & 5. org_reports.py + hospital_interfaces.py (live API end-to-end)
    env = _seed_interface_env(owner)
    nd_tok = env["nd_tok"]
    # Rename ward to formula payload & add work_hour_entry so group_label begins with '=CMD...'
    owner.execute("UPDATE ward SET name = %s WHERE id = %s", (payloads[0], env["w1"]))
    owner.execute(
        "INSERT INTO work_hour_entry (id, tenant_id, ward_id, staff_id, staff_ward_id, "
        "work_date, settlement_month, caliber, source_kind, source_entity_id, idempotency_key, "
        "shift_code, workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
        "created_by) VALUES (%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'actual', "
        "'actual_attendance', 'ent-xl-1', 'ref-xl-1', 'N', 480, 480, true, true, %s)",
        (uuid7(), env["t"], env["w1"], env["s1"], env["w1"], env["nd_uid"]),
    )
    r_org = client.get(
        f"{API}/org-reports/export.xlsx?month=2026-11&group_by=ward",
        headers=_hdr(nd_tok),
    )
    assert r_org.status_code == 200, r_org.text
    wb_org = openpyxl.load_workbook(io.BytesIO(r_org.content))
    _assert_safe_excel_text(wb_org, payloads[0])

    # Performance batch with formula batch_key
    r_push = client.post(
        f"{API}/integrations/performance/push",
        json={
            "batch_key": "=CMD('perf')",
            "settlement_month": "2026-11",
            "scope_level": "tenant",
            "caliber": "actual_attendance",
            "push_mode": "incremental_delta",
        },
        headers=_hdr(nd_tok),
    )
    assert r_push.status_code == 200, r_push.text
    r_px = client.get(
        f"{API}/integrations/performance/batches/{r_push.json()['id']}/export.xlsx",
        headers=_hdr(nd_tok),
    )
    assert r_px.status_code == 200, r_px.text
    wb_perf = openpyxl.load_workbook(io.BytesIO(r_px.content))
    _assert_safe_excel_text(wb_perf, "=CMD('perf')")


def test_p2_05_downgrade_0012_refuses_single_primary_persistent_assignment_id(
    cluster: LocalCluster,
) -> None:
    """P2-05: 0012 -> 0011 downgrade MUST refuse when a roster_version has native single-primary
    assignments with persistent non-legacy assignment_id (even with has_multi_assignments = false).
    """
    db_name = f"p2_05_down12_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    url = cluster.url(OWNER_ROLE, db_name)
    dsn = cluster.dsn(OWNER_ROLE, db_name)

    migrate.upgrade(url, "0012")
    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "P2-05降级保护医院")
        w = admin.create_ward(conn, t, "W1", "心内一区")
        pid = uuid7()
        conn.execute(
            "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, "
            "roster_version) VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 1)",
            (pid, t, w),
        )
        # First verify a legacy-only row (assignments IS NULL) CAN downgrade 0012 -> 0011
        legacy_rv_id = uuid7()
        conn.execute(
            "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
            "cells, rule_set_version, config_version, requests_version, hard_violations, "
            "publishable, assignments, has_multi_assignments) "
            "VALUES (%s, %s, %s, %s, 1, 'manual', '{\"S001\":[\"A\"]}', 1, 1, 0, 0, true, "
            "NULL, false)",
            (legacy_rv_id, t, w, pid),
        )
    command.downgrade(migrate.config(url), "0011")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0011",)

    # Re-upgrade to 0012 and insert a native single-primary row with persistent UUID7 assignment_id
    migrate.upgrade(url, "0012")
    native_aid = str(uuid7())
    native_rv_id = uuid7()
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
            "cells, rule_set_version, config_version, requests_version, hard_violations, "
            "publishable, assignments, has_multi_assignments) "
            "VALUES (%s, %s, %s, %s, 2, 'manual', '{\"S001\":[\"A\"]}', 1, 1, 0, 0, true, "
            "%s, false)",
            (
                native_rv_id,
                t,
                w,
                pid,
                Jsonb(
                    [
                        {
                            "assignment_id": native_aid,
                            "staff": "S001",
                            "date": "2026-12-07",
                            "slot": "primary",
                            "shift_code": "A",
                        }
                    ]
                ),
            ),
        )

    # Downgrade 0012 -> 0011 MUST be refused and keep version 0012 + persistent assignment_id intact
    with pytest.raises(Exception, match="0012|assignment|multi-assignment|backup"):
        command.downgrade(migrate.config(url), "0011")

    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0012",)
        kept = conn.execute(
            "SELECT assignments FROM roster_version WHERE id = %s",
            (native_rv_id,),
        ).fetchone()
        assert kept is not None
        assert kept[0][0]["assignment_id"] == native_aid


def test_p2_04b_migration_0026_downgrade_lossless_and_duplicate_guard(
    cluster: LocalCluster,
) -> None:
    """P2-04(b): 0026 -> 0025 downgrade is lossless when no duplicate external_punch_id rows
    exist, and refuses with a clear error when rejected + accepted duplicates exist.
    """
    db_name = f"p2_04b_down26_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    url = cluster.url(OWNER_ROLE, db_name)
    dsn = cluster.dsn(OWNER_ROLE, db_name)

    migrate.upgrade(url, "0026")
    # Clean DB: 0026 -> 0025 lossless
    command.downgrade(migrate.config(url), "0025")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0025",)
        con = conn.execute(
            "SELECT conname FROM pg_constraint "
            "WHERE conname = 'attendance_punch_record_tenant_id_external_punch_id_key'"
        ).fetchone()
        assert con is not None

    # Re-upgrade to 0026 and insert a rejected + accepted pair sharing external_punch_id
    migrate.upgrade(url, "0026")
    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "P2-04B降级测试医院")
        w = admin.create_ward(conn, t, "W1", "一区")
        u = admin.create_user(conn, t, "护长", "head_nurse", [w])
        b1, b2 = uuid7(), uuid7()
        for bid, did in ((b1, "d1"), (b2, "d2")):
            conn.execute(
                "INSERT INTO integration_delivery_batch (id, tenant_id, interface_kind, "
                "direction, delivery_id, payload_sha256, scope_level, scope_id, ward_id, "
                "status, created_by) VALUES (%s, %s, 'excel_temp_supplement', 'manual_excel', "
                "%s, %s, 'ward', %s, %s, 'completed', %s)",
                (bid, t, did, _sha256(did), w, w, u),
            )
        conn.execute(
            "INSERT INTO attendance_punch_record (id, tenant_id, batch_id, external_punch_id, "
            "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
            "payload_sha256, routing_mode, created_by) "
            "VALUES (%s, %s, %s, 'DUP-PUNCH-1', '2026-11-10T08:00:00+08:00', "
            "'2026-11-10T16:00:00+08:00', 480, '2026-11-10', '2026-11', %s, 'rejected', %s)",
            (uuid7(), t, b1, _sha256("rej"), u),
        )
        conn.execute(
            "INSERT INTO attendance_punch_record (id, tenant_id, batch_id, external_punch_id, "
            "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
            "payload_sha256, routing_mode, created_by) "
            "VALUES (%s, %s, %s, 'DUP-PUNCH-1', '2026-11-10T08:00:00+08:00', "
            "'2026-11-10T16:00:00+08:00', 480, '2026-11-10', '2026-11', %s, 'leave_only', %s)",
            (uuid7(), t, b2, _sha256("acc"), u),
        )

    with pytest.raises(Exception, match="0026->0025|duplicate"):
        command.downgrade(migrate.config(url), "0025")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0026",)
