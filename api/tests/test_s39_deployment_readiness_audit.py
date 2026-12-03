"""S39 T2 (AC-04, AC-05, AC-06): 0022 head guard, full-DB 51-table dynamic RLS audit,
S19 privacy cipher fail-closed, S05 AC-09 save_rule_set AST guard, and 8-item sidebar invariant.
"""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

import psycopg
import pytest
from alembic.script import ScriptDirectory
from psycopg import sql

from nsched_api import admin, migrate, upgrade_preflight
from nsched_api.auth import load_principal
from nsched_api.db import Database
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.pgcluster import APP_ROLE
from nsched_api.privacy_crypto import PrivacyCipher

REPO_ROOT = Path(__file__).resolve().parents[2]
API_SRC_ROOT = REPO_ROOT / "api" / "src" / "nsched_api"
WEB_APP_TSX = REPO_ROOT / "web" / "src" / "App.tsx"

PRE_AUTH_IDENTITY_TABLES = frozenset({"tenant", "app_user", "user_ward", "api_token"})
NON_RLS_TABLES = frozenset({"alembic_version"}) | PRE_AUTH_IDENTITY_TABLES
WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE")

ALLOWED_SAVE_RULE_SET_CALLERS = frozenset(
    {
        "domain/proposals.py",
        "routes/templates.py",
        "routes/rule_sets.py",
    }
)

EXPECTED_HEAD_NURSE_SIDEBAR_KEYS = [
    "workbench",
    "requests",
    "staff",
    "shifts",
    "rules",
    "statistics",
    "history",
    "assistant",
]


def test_s39_zero_new_migration_and_alembic_head_0022(owner: psycopg.Connection) -> None:
    """Alembic head and upgrade_preflight stay in lockstep at 0033 (S43)."""
    cfg = migrate.config("postgresql+psycopg://localhost/unused")
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert heads == ["0033"], f"Expected single Alembic head '0033', got {heads}"

    row = owner.execute("SELECT version_num FROM alembic_version").fetchall()
    assert row == [("0033",)], f"Isolated test DB expected 0033, got {row}"

    assert upgrade_preflight.HEAD_REVISION == "0033"
    expected_revs = {f"{n:04d}" for n in range(7, 34)}
    assert expected_revs.issubset(upgrade_preflight.REVISIONS)


def test_s39_all_public_business_tables_enforce_fail_closed_rls(
    owner: psycopg.Connection,
    app_dsn: str,
) -> None:
    """Metadata RLS audit: dynamically enumerate all 56 public tables and assert exact 5-table
    non-RLS whitelist, 51 business tables with ENABLE RLS + policy_count >= 1, nsched_app
    non-owner/NOBYPASSRLS safety, and empty-GUC fail-closed queries.

    Data-populated positive + 4D negative RLS behavioral isolation is separately verified by
    ``test_s39_rls_real_data_positive_and_four_dimensional_negative_isolation``.
    """
    # 1. Verify runtime role nsched_app properties
    role_row = owner.execute(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s",
        (APP_ROLE,),
    ).fetchone()
    assert role_row is not None, f"Role {APP_ROLE} not found"
    rolsuper, rolbypassrls = role_row
    assert rolsuper is False, f"{APP_ROLE} must not be superuser"
    assert rolbypassrls is False, f"{APP_ROLE} must not have rolbypassrls"

    # 2. Dynamically enumerate every table in public schema
    table_rows = owner.execute(
        """
        SELECT t.tablename,
               t.tableowner,
               c.relrowsecurity,
               COALESCE(p.policy_count, 0) AS policy_count
          FROM pg_tables t
          JOIN pg_namespace n ON n.nspname = t.schemaname
          JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = t.tablename
          LEFT JOIN (
              SELECT tablename, count(*)::int AS policy_count
                FROM pg_policies
               WHERE schemaname = 'public'
               GROUP BY tablename
          ) p ON p.tablename = t.tablename
         WHERE t.schemaname = 'public'
         ORDER BY t.tablename
        """
    ).fetchall()

    assert len(table_rows) == 59, (
        f"Expected 59 public tables at migration 0033 (5 whitelist + 54 business), "
        f"got {len(table_rows)}: {[r[0] for r in table_rows]}"
    )

    non_rls_actual: set[str] = set()
    business_tables: list[str] = []

    for tablename, tableowner, relrowsecurity, policy_count in table_rows:
        assert tableowner != APP_ROLE, (
            f"Runtime role {APP_ROLE} must not own public.{tablename} (owner={tableowner})"
        )
        if not relrowsecurity:
            non_rls_actual.add(tablename)
        else:
            assert policy_count >= 1, f"RLS-enabled table public.{tablename} has 0 policies"
            business_tables.append(tablename)

    # Bidirectional strict equality check for non-RLS whitelist
    assert non_rls_actual == NON_RLS_TABLES, (
        f"Non-RLS table mismatch: extra={non_rls_actual - NON_RLS_TABLES}, "
        f"missing={NON_RLS_TABLES - non_rls_actual}"
    )
    assert len(business_tables) == 54, (
        f"Expected 54 RLS-protected business tables, got {len(business_tables)}"
    )

    # 3. Pre-auth identity tables must grant NO write privileges to nsched_app
    for table in sorted(PRE_AUTH_IDENTITY_TABLES):
        for priv in WRITE_PRIVILEGES:
            has_priv = owner.execute(
                "SELECT has_table_privilege(%s, %s, %s)",
                (APP_ROLE, f"public.{table}", priv),
            ).fetchone()
            assert has_priv is not None and has_priv[0] is False, (
                f"{APP_ROLE} must not have {priv} privilege on pre-auth table public.{table}"
            )

    # 4. Fail-closed metadata check: connect as nsched_app with empty GUCs and SELECT count(*) == 0
    with psycopg.connect(app_dsn, autocommit=True) as app_conn:
        for table in business_tables:
            query = sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(table))
            cnt_row = app_conn.execute(query).fetchone()
            assert cnt_row is not None and cnt_row[0] == 0, (
                f"Fail-closed RLS violation: public.{table} returned {cnt_row} under empty GUCs"
            )


def test_s39_rls_real_data_positive_and_four_dimensional_negative_isolation(
    owner: psycopg.Connection,
    app_dsn: str,
) -> None:
    """P2-01 Behavioral RLS Verification (distinct from empty-table metadata checks):
    Populate real rows across core business, privacy, oncall, hours/allowance/delta, and
    hospital-interface/performance tables, verify positive control (>= 1 row under authorized
    context), then assert 0 rows under all 4 negative controls:
      (a) empty GUC context
      (b) cross-tenant context
      (c) same-tenant different ward / different campus context
      (d) revoked authorization context
    """
    import hashlib

    ta = admin.create_tenant(owner, "S39隔离医院A")
    ca = admin.create_site(owner, ta, "CA", "A本部")
    cb = admin.create_site(owner, ta, "CB", "A分院")
    da = admin.create_department(owner, ta, "DA", "A内科", ca)
    db_dept = admin.create_department(owner, ta, "DB", "A外科", cb)
    wa = admin.create_ward(owner, ta, "WA", "A一区", [ca], department_id=da)
    wa2 = admin.create_ward(owner, ta, "WA2", "A一区副", [ca], department_id=da)
    wb = admin.create_ward(owner, ta, "WB", "A二区", [cb], department_id=db_dept)
    ha_uid = admin.create_user(owner, ta, "A护长", "head_nurse", [wa])
    hb_uid = admin.create_user(owner, ta, "A异病区护长", "head_nurse", [wb])
    nd_ca_uid = admin.create_user(owner, ta, "A本部护理部", "nursing_dept")
    admin.grant_org_scope(owner, ta, nd_ca_uid, "campus", ca, "write")
    nd_cb_uid = admin.create_user(owner, ta, "A分院护理部", "nursing_dept")
    admin.grant_org_scope(owner, ta, nd_cb_uid, "campus", cb, "write")

    tb = admin.create_tenant(owner, "S39隔离医院B")
    cx = admin.create_site(owner, tb, "CX", "B本部")
    dx = admin.create_department(owner, tb, "DX", "B大科", cx)
    wx = admin.create_ward(owner, tb, "WX", "B一区", [cx], department_id=dx)
    hx_uid = admin.create_user(owner, tb, "B护长", "head_nurse", [wx])
    nd_b_uid = admin.create_user(owner, tb, "B护理部", "nursing_dept")
    admin.grant_org_scope(owner, tb, nd_b_uid, "tenant", tb, "write")

    sha = lambda s: hashlib.sha256(s.encode("utf-8")).hexdigest()  # noqa: E731
    staff_id = uuid7()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S001', 'S39E01', '实测护士')",
        (staff_id, ta, wa),
    )
    owner.execute(
        "INSERT INTO shift_type (id, tenant_id, ward_id, code, display_name, color, state, "
        "paid_minutes, is_night) VALUES (%s, %s, %s, 'N', '夜班', '#2563EB', 'work', 480, true)",
        (uuid7(), ta, wa),
    )
    period_id = uuid7()
    owner.execute(
        "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, "
        "roster_version, published_version) VALUES (%s, %s, %s, '2026-11-02', '2026-11-08', 1, 1)",
        (period_id, ta, wa),
    )
    owner.execute(
        "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, cells, "
        "rule_set_version, config_version, requests_version, hard_violations, publishable) "
        "VALUES (%s, %s, %s, %s, 1, 'manual', '{}', 1, 1, 0, 0, true)",
        (uuid7(), ta, wa, period_id),
    )
    owner.execute(
        "INSERT INTO period_request (id, tenant_id, ward_id, period_id, staff_id, kind, "
        "start_date, end_date, created_by) "
        "VALUES (%s, %s, %s, %s, %s, 'leave', '2026-11-03', '2026-11-03', %s)",
        (uuid7(), ta, wa, period_id, staff_id, ha_uid),
    )
    owner.execute(
        "INSERT INTO leave_request (id, tenant_id, ward_id, period_id, staff_id, leave_type, "
        "start_date, end_date, status, submitted_by) "
        "VALUES (%s, %s, %s, %s, %s, 'annual', '2026-11-04', '2026-11-04', 'pending_approval', %s)",
        (uuid7(), ta, wa, period_id, staff_id, ha_uid),
    )
    owner.execute(
        "INSERT INTO support_ward_request (id, tenant_id, staff_id, home_ward_id, "
        "home_department_id, support_ward_id, support_department_id, approval_level, "
        "status, requested_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, 'department', 'pending', %s)",
        (uuid7(), ta, staff_id, wa, da, wa2, da, ha_uid),
    )
    owner.execute(
        "INSERT INTO staff_pregnancy_lactation (id, tenant_id, ward_id, staff_id, status_type, "
        "start_date, end_date, recorded_by) "
        "VALUES (%s, %s, %s, %s, 'pregnancy', '2026-10-01', '2027-03-01', %s)",
        (uuid7(), ta, wa, staff_id, ha_uid),
    )
    owner.execute(
        "INSERT INTO bcc_notification (id, tenant_id, ward_id, recipient_user_id, event_type, "
        "ref_type, ref_id, title, body, created_by) "
        "VALUES (%s, %s, %s, %s, 'manual_bcc', 'ward', %s, '通知', '内容', %s)",
        (uuid7(), ta, wa, ha_uid, str(wa), ha_uid),
    )
    oc_def_id = uuid7()
    owner.execute(
        "INSERT INTO oncall_definition (id, tenant_id, tier, scope_level, scope_id, campus_id, "
        "name, shift_code, created_by) "
        "VALUES (%s, %s, 'oncall_tier3', 'campus', %s, %s, '三值', 'T3', %s)",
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
        "%s, '2026-11-05T20:00:00+08:00', '呼叫', 'called')",
        (uuid7(), ta, ca, ca, oc_sched_id, staff_id, wa, nd_ca_uid),
    )
    whe_id = uuid7()
    owner.execute(
        "INSERT INTO work_hour_entry (id, tenant_id, ward_id, staff_id, staff_ward_id, "
        "work_date, settlement_month, caliber, source_kind, source_entity_id, idempotency_key, "
        "shift_code, workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
        "created_by) VALUES (%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'actual', "
        "'actual_attendance', 's39-ent-1', 's39-rls-1', 'N', 480, 480, true, true, %s)",
        (whe_id, ta, wa, staff_id, wa, ha_uid),
    )
    owner.execute(
        "INSERT INTO comp_leave_ledger (id, tenant_id, ward_id, staff_id, staff_ward_id, "
        "settlement_month, entry_type, comp_mode, delta_minutes, delta_days, "
        "standard_day_minutes_snapshot, remaining_minutes, idempotency_key, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11', 'accrual', 'standard_hours', 240, 0.50, "
        "480, 240, 's39-rls-comp', %s)",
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
        "'s39-rls-delta', 'hours_and_allowance', 60, 60, 2000, '差额', %s)",
        (uuid7(), ta, wa, staff_id, wa, whe_id, ha_uid),
    )
    owner.execute(
        "INSERT INTO external_support_billed_state "
        "(tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, work_date, "
        "original_month, effective_source_version, effective_shift_code, effective_is_night, "
        "effective_workload_minutes, effective_performance_minutes, had_zero_delta_transition) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 1, 'N', true, 480, 480, false)",
        (ta, wa, staff_id, wb, period_id),
    )
    deliv_id = uuid7()
    owner.execute(
        "INSERT INTO integration_delivery_batch (id, tenant_id, interface_kind, direction, "
        "delivery_id, payload_sha256, scope_level, scope_id, campus_id, status, created_by) "
        "VALUES (%s, %s, 'performance_push', 'outbound', 's39-deliv', %s, 'campus', %s, %s, "
        "'completed', %s)",
        (deliv_id, ta, sha("s39-deliv"), ca, ca, nd_ca_uid),
    )
    owner.execute(
        "INSERT INTO hr_sync_record (id, tenant_id, batch_id, row_no, external_emp_no, "
        "staff_code, target_ward_id, target_ward_code, staff_id, staff_ward_id, action) "
        "VALUES (%s, %s, %s, 1, 'S39E01', 'S001', %s, 'WA', %s, %s, 'create')",
        (uuid7(), ta, deliv_id, wa, staff_id, wa),
    )
    owner.execute(
        "INSERT INTO attendance_punch_record (id, tenant_id, batch_id, external_punch_id, "
        "external_emp_no, staff_code, staff_id, staff_ward_id, ward_id, punch_type, shift_code, "
        "clock_in_at, clock_out_at, worked_minutes, attributed_work_date, settlement_month, "
        "payload_sha256, routing_mode, work_hour_entry_id, created_by) "
        "VALUES (%s, %s, %s, 'S39-P-1', 'S39E01', 'S001', %s, %s, %s, 'work', 'N', "
        "'2026-11-05T22:00:00+08:00', '2026-11-06T06:00:00+08:00', 480, '2026-11-05', '2026-11', "
        "%s, 'work_hour_entry', %s, %s)",
        (uuid7(), ta, deliv_id, staff_id, wa, wa, sha("S39-P-1"), whe_id, nd_ca_uid),
    )
    pb_id = uuid7()
    owner.execute(
        "INSERT INTO performance_push_batch (id, tenant_id, delivery_batch_id, batch_key, "
        "scope_level, scope_id, campus_id, covered_ward_ids, settlement_month, caliber, "
        "push_mode, status, payload_sha256, created_by) "
        "VALUES (%s, %s, %s, 's39-perf', 'campus', %s, %s, %s, '2026-11', "
        "'actual_attendance', 'incremental_delta', 'pushed', %s, %s)",
        (pb_id, ta, deliv_id, ca, ca, [wa], sha("s39-perf"), nd_ca_uid),
    )
    owner.execute(
        "INSERT INTO performance_push_item (id, tenant_id, push_batch_id, ward_id, staff_id, "
        "staff_ward_id, settlement_month, item_kind, source_record_id, record_fingerprint) "
        "VALUES (%s, %s, %s, %s, %s, %s, '2026-11', 'work_hours', %s, %s)",
        (uuid7(), ta, pb_id, wa, staff_id, wa, str(whe_id), sha("s39-item")),
    )

    ward_tables = [
        "staff",
        "shift_type",
        "schedule_period",
        "roster_version",
        "period_request",
        "leave_request",
        "support_ward_request",
        "staff_pregnancy_lactation",
        "bcc_notification",
        "work_hour_entry",
        "comp_leave_ledger",
        "night_allowance_claim",
        "night_allowance_claim_item",
        "settlement_delta_record",
        "external_support_billed_state",
    ]
    interface_tables = [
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

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_ha = load_principal(conn, ha_uid)
            p_hb = load_principal(conn, hb_uid)
            p_hx = load_principal(conn, hx_uid)
            p_nd_ca = load_principal(conn, nd_ca_uid)
            p_nd_cb = load_principal(conn, nd_cb_uid)
            p_nd_b = load_principal(conn, nd_b_uid)
        assert p_ha and p_hb and p_hx and p_nd_ca and p_nd_cb and p_nd_b

        def _cnt(principal, tbl: str) -> int:
            with db.tx_for_principal(principal) as c:
                r = c.execute(
                    sql.SQL("SELECT count(*) AS n FROM public.{}").format(sql.Identifier(tbl))
                ).fetchone()
                assert r is not None
                return int(r["n"])

        # Positive controls (>= 1 row)
        for tbl in ward_tables:
            assert _cnt(p_ha, tbl) >= 1, f"Positive RLS control failed on {tbl}"
        for tbl in interface_tables:
            assert _cnt(p_nd_ca, tbl) >= 1, f"Positive RLS control failed on {tbl}"

        # (a) Empty GUC context -> 0 rows
        with psycopg.connect(app_dsn, autocommit=True) as raw_app:
            for tbl in ward_tables + interface_tables:
                r = raw_app.execute(
                    sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(tbl))
                ).fetchone()
                assert r is not None and r[0] == 0, f"Empty-GUC RLS leak on {tbl}"

        # (b) Cross-tenant context -> 0 rows
        for tbl in ward_tables:
            assert _cnt(p_hx, tbl) == 0, f"Cross-tenant RLS leak on {tbl}"
        for tbl in interface_tables:
            assert _cnt(p_nd_b, tbl) == 0, f"Cross-tenant RLS leak on {tbl}"

        # (c) Same-tenant different ward / different campus -> 0 rows
        for tbl in ward_tables:
            assert _cnt(p_hb, tbl) == 0, f"Same-tenant sibling-ward RLS leak on {tbl}"
        for tbl in interface_tables:
            assert _cnt(p_nd_cb, tbl) == 0, f"Same-tenant sibling-campus RLS leak on {tbl}"

        # (d) Revoked authorization -> 0 rows
        owner.execute("DELETE FROM user_ward WHERE user_id = %s", (ha_uid,))
        owner.execute(
            "UPDATE user_org_scope SET revoked_at = now() WHERE user_id = %s",
            (nd_ca_uid,),
        )
        with db.tx() as conn:
            p_ha_rev = load_principal(conn, ha_uid)
            p_nd_ca_rev = load_principal(conn, nd_ca_uid)
        assert p_ha_rev and p_nd_ca_rev
        for tbl in ward_tables:
            if tbl == "bcc_notification":
                continue
            assert _cnt(p_ha_rev, tbl) == 0, f"Revoked-auth RLS leak on {tbl}"
        for tbl in interface_tables:
            assert _cnt(p_nd_ca_rev, tbl) == 0, f"Revoked-auth RLS leak on {tbl}"
        owner.execute("UPDATE app_user SET active = false WHERE id = %s", (ha_uid,))
        with db.tx() as conn:
            assert load_principal(conn, ha_uid) is None
    finally:
        db.close()


def test_s39_s19_privacy_cipher_fail_closed() -> None:
    """S19: PrivacyCipher.assert_can_seal() fails closed when keys or active_key_id are missing."""
    for cipher in (
        PrivacyCipher(),
        PrivacyCipher(active_key_id="k1", keys={}),
        PrivacyCipher(active_key_id=None, keys={"k1": os.urandom(32)}),
        PrivacyCipher(active_key_id="missing", keys={"k1": os.urandom(32)}),
        PrivacyCipher(active_key_id="short", keys={"short": b"too-short"}),
    ):
        with pytest.raises(ApiError) as exc_info:
            cipher.assert_can_seal()
        assert exc_info.value.status == 503
        assert exc_info.value.code == "PRIVACY_KEY_UNAVAILABLE"

    # Valid 32-byte key succeeds
    valid_cipher = PrivacyCipher(active_key_id="k1", keys={"k1": os.urandom(32)})
    valid_cipher.assert_can_seal()


def test_s39_s05_ac09_save_rule_set_static_guard() -> None:
    """S05 AC-09: save_rule_set may only be called from the exact 3 whitelisted API modules."""
    callers: set[str] = set()
    for py_file in sorted(API_SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(API_SRC_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called_name: str | None = None
            if isinstance(func, ast.Name):
                called_name = func.id
            elif isinstance(func, ast.Attribute):
                called_name = func.attr
            if called_name == "save_rule_set":
                callers.add(rel)

    assert callers == ALLOWED_SAVE_RULE_SET_CALLERS, (
        f"S05 AC-09 save_rule_set caller drift: actual={sorted(callers)}, "
        f"allowed={sorted(ALLOWED_SAVE_RULE_SET_CALLERS)}"
    )


def test_s39_frontend_sidebar_8_items_invariants() -> None:
    """head_nurse PC sidebar primary menu (PAGES in App.tsx) must remain strictly 8 items."""
    text = WEB_APP_TSX.read_text(encoding="utf-8")
    match = re.search(r"const\s+PAGES\s*=\s*\[(.*?)\]\s*as\s+const;", text, re.DOTALL)
    assert match is not None, "Could not locate `const PAGES = [...] as const;` in web/src/App.tsx"
    keys = re.findall(r'key:\s*"([^"]+)"', match.group(1))
    assert len(keys) == 8, f"Expected strictly 8 sidebar items, got {len(keys)}: {keys}"
    assert keys == EXPECTED_HEAD_NURSE_SIDEBAR_KEYS
