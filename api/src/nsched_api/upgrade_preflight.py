"""Read-only upgrade preparation; no migration, maintenance or service control."""

from __future__ import annotations

import argparse
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, LiteralString, NoReturn

import psycopg
from psycopg.conninfo import make_conninfo

from nsched_api.db import Conn, connect_dicts
from nsched_api.domain.message_previews import stored_context
from nsched_api.errors import ApiError
from nsched_api.privacy_crypto import PrivacyCipher
from nsched_api.privacy_maintenance import (
    MaintenanceError,
    check_target,
    inspect_storage,
    target_dsn,
)
from nsched_api.settings import parse_privacy_keys

SCHEMA = "nsched-upgrade-preflight/v1"
HEAD_REVISION = "0029"
REVISIONS = frozenset(
    {
        "0007",
        "0008",
        "0009",
        "0010",
        "0011",
        "0012",
        "0013",
        "0014",
        "0015",
        "0016",
        "0017",
        "0018",
        "0019",
        "0020",
        "0021",
        "0022",
        "0023",
        "0024",
        "0025",
        "0026",
        "0027",
        "0028",
        HEAD_REVISION,
    }
)


class PreflightError(Exception):
    """Only fixed codes may cross the CLI boundary."""


class SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise PreflightError("PREFLIGHT_ARGUMENTS_REQUIRED") from None


def _count(conn: Conn, query: LiteralString, params: tuple[Any, ...] = ()) -> int:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return int(row["n"])


def _has_table(conn: Conn, name: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS present", (name,)).fetchone()
    return bool(row and row["present"])


def _has_column(conn: Conn, table: str, column: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        (table, column),
    ).fetchone()
    return row is not None


def _check_reconciliation_audits(
    conn: Conn, tenant: uuid.UUID, ward: uuid.UUID
) -> tuple[dict[str, int], list[str]]:
    """Read-only reconciliation audit checks across 0007..HEAD for admin review (R5-B P1-1/5/6).

    Never returns PII or entity IDs — only fixed counts and reconciliation warning codes.
    """
    uncorroborated_dept_delegations = 0
    if _has_table(conn, "public.user_org_scope") and _has_table(conn, "public.department"):
        has_grant_kind = _has_column(conn, "user_org_scope", "grant_kind")
        if has_grant_kind:
            uncorroborated_dept_delegations = _count(
                conn,
                """
                SELECT count(*) AS n
                  FROM public.user_org_scope s
                  JOIN public.app_user u
                    ON u.id = s.user_id AND u.tenant_id = s.tenant_id
                 WHERE s.tenant_id = %s
                   AND u.role = 'dept_head_nurse'
                   AND s.scope_level = 'department'
                   AND s.revoked_at IS NULL
                   AND (
                       s.grant_kind = 'specialist_delegation'
                       OR (s.granted_by IS NOT NULL AND s.allow_cross_ward_copy IS TRUE)
                       OR (
                           s.granted_by IS NOT NULL
                           AND EXISTS (
                               SELECT 1
                                 FROM public.audit_event ae
                                WHERE ae.tenant_id = s.tenant_id
                                  AND ae.action = 'specialist.grant'
                                  AND ae.target_type = 'user'
                                  AND ae.target_id = s.user_id::text
                                  AND coalesce(ae.detail->'grant_ids', '[]'::jsonb) ? s.id::text
                           )
                       )
                   )
                   AND NOT (
                       u.staff_id IS NOT NULL
                       AND EXISTS (
                           SELECT 1
                             FROM public.staff st
                             JOIN public.ward w
                               ON w.id = st.ward_id AND w.tenant_id = st.tenant_id
                            WHERE st.id = u.staff_id
                              AND st.tenant_id = u.tenant_id
                              AND w.department_id = s.scope_id
                       )
                   )
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.user_ward uw
                         JOIN public.ward w
                           ON w.id = uw.ward_id AND w.tenant_id = uw.tenant_id
                        WHERE uw.user_id = u.id
                          AND uw.tenant_id = u.tenant_id
                          AND w.department_id = s.scope_id
                   )
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.audit_event ae
                        WHERE ae.tenant_id = s.tenant_id
                          AND ae.action IN (
                              'org_assignment.grant',
                              'user_org_scope.grant',
                              'org_scope.grant',
                              'org.scope.grant'
                          )
                          AND coalesce(ae.detail->>'grant_kind', 'org_assignment')
                              = 'org_assignment'
                          AND (
                              (ae.target_type = 'user' AND ae.target_id = s.user_id::text)
                              OR (ae.detail->>'user_id') = s.user_id::text
                          )
                          AND (
                              (ae.detail->>'scope_level' = 'department'
                               AND ae.detail->>'scope_id' = s.scope_id::text)
                              OR EXISTS (
                                  SELECT 1
                                    FROM jsonb_array_elements(
                                        CASE
                                            WHEN jsonb_typeof(ae.detail->'scopes') = 'array'
                                            THEN ae.detail->'scopes'
                                            ELSE '[]'::jsonb
                                        END
                                    ) AS sc
                                   WHERE sc->>'scope_level' = 'department'
                                     AND sc->>'scope_id' = s.scope_id::text
                              )
                          )
                   )
                """,
                (tenant,),
            )
        else:
            uncorroborated_dept_delegations = _count(
                conn,
                """
                SELECT count(*) AS n
                  FROM public.user_org_scope s
                  JOIN public.app_user u
                    ON u.id = s.user_id AND u.tenant_id = s.tenant_id
                 WHERE s.tenant_id = %s
                   AND u.role = 'dept_head_nurse'
                   AND s.scope_level = 'department'
                   AND s.revoked_at IS NULL
                   AND (
                       (s.granted_by IS NOT NULL AND s.allow_cross_ward_copy IS TRUE)
                       OR (
                           s.granted_by IS NOT NULL
                           AND EXISTS (
                               SELECT 1
                                 FROM public.audit_event ae
                                WHERE ae.tenant_id = s.tenant_id
                                  AND ae.action = 'specialist.grant'
                                  AND ae.target_type = 'user'
                                  AND ae.target_id = s.user_id::text
                                  AND coalesce(ae.detail->'grant_ids', '[]'::jsonb) ? s.id::text
                           )
                       )
                   )
                   AND NOT (
                       u.staff_id IS NOT NULL
                       AND EXISTS (
                           SELECT 1
                             FROM public.staff st
                             JOIN public.ward w
                               ON w.id = st.ward_id AND w.tenant_id = st.tenant_id
                            WHERE st.id = u.staff_id
                              AND st.tenant_id = u.tenant_id
                              AND w.department_id = s.scope_id
                       )
                   )
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.user_ward uw
                         JOIN public.ward w
                           ON w.id = uw.ward_id AND w.tenant_id = uw.tenant_id
                        WHERE uw.user_id = u.id
                          AND uw.tenant_id = u.tenant_id
                          AND w.department_id = s.scope_id
                   )
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.audit_event ae
                        WHERE ae.tenant_id = s.tenant_id
                          AND ae.action IN (
                              'org_assignment.grant',
                              'user_org_scope.grant',
                              'org_scope.grant',
                              'org.scope.grant'
                          )
                          AND coalesce(ae.detail->>'grant_kind', 'org_assignment')
                              = 'org_assignment'
                          AND (
                              (ae.target_type = 'user' AND ae.target_id = s.user_id::text)
                              OR (ae.detail->>'user_id') = s.user_id::text
                          )
                          AND (
                              (ae.detail->>'scope_level' = 'department'
                               AND ae.detail->>'scope_id' = s.scope_id::text)
                              OR EXISTS (
                                  SELECT 1
                                    FROM jsonb_array_elements(
                                        CASE
                                            WHEN jsonb_typeof(ae.detail->'scopes') = 'array'
                                            THEN ae.detail->'scopes'
                                            ELSE '[]'::jsonb
                                        END
                                    ) AS sc
                                   WHERE sc->>'scope_level' = 'department'
                                     AND sc->>'scope_id' = s.scope_id::text
                              )
                          )
                   )
                """,
                (tenant,),
            )

    legacy_0027_zero_amount_ext_deltas = 0
    if _has_table(conn, "public.settlement_delta_record"):
        legacy_0027_zero_amount_ext_deltas = _count(
            conn,
            """
            SELECT count(*) AS n
              FROM public.settlement_delta_record d
             WHERE d.tenant_id = %s
               AND d.ward_id = %s
               AND d.correction_key LIKE 'ext_plan:%%'
               AND d.delta_night_count <> 0
               AND d.delta_amount_cents = 0
               AND NOT EXISTS (
                   SELECT 1
                     FROM public.settlement_delta_record comp
                    WHERE comp.tenant_id = d.tenant_id
                      AND comp.ward_id = d.ward_id
                      AND comp.correction_key = ('ext_plan_0027_comp:' || d.id::text)
               )
            """,
            (tenant, ward),
        )

    ambiguous_manual_actual_attendance = 0
    if _has_table(conn, "public.work_hour_entry"):
        has_punch_table = _has_table(conn, "public.attendance_punch_record")
        if has_punch_table:
            has_wda = _has_column(conn, "work_hour_entry", "work_date_attributed")
            if has_wda:
                ambiguous_manual_actual_attendance = _count(
                    conn,
                    """
                    SELECT count(*) AS n
                      FROM public.work_hour_entry w
                     WHERE w.tenant_id = %s
                       AND w.staff_ward_id = %s
                       AND w.source_kind = 'actual_attendance'
                       AND w.is_cross_midnight IS TRUE
                       AND NOT w.is_superseded
                       AND pg_catalog.to_char(w.work_date, 'YYYY-MM')
                           = pg_catalog.btrim(w.settlement_month)
                       AND w.idempotency_key NOT LIKE 'att:%%'
                       AND w.idempotency_key NOT LIKE (
                           '%%:' || pg_catalog.to_char(w.work_date - 1, 'YYYY-MM-DD')
                       )
                       AND NOT EXISTS (
                           SELECT 1
                             FROM public.attendance_punch_record apr
                            WHERE apr.tenant_id = w.tenant_id
                              AND apr.work_hour_entry_id = w.id
                       )
                       AND EXISTS (
                           SELECT 1
                             FROM public.work_hour_entry p
                            WHERE p.tenant_id = w.tenant_id
                              AND p.staff_id = w.staff_id
                              AND p.settlement_month = w.settlement_month
                              AND NOT p.is_superseded
                              AND p.is_cross_midnight IS TRUE
                              AND p.source_kind <> 'actual_attendance'
                              AND p.work_date = w.work_date - 1
                       )
                       AND (
                           w.xmin::text = '2'
                           OR EXISTS (
                               SELECT 1
                                 FROM pg_catalog.pg_class tbl
                                WHERE tbl.oid = 'public.work_hour_entry'::regclass
                                  AND pg_catalog.age(w.xmin) > pg_catalog.age(tbl.relfrozenxid)
                           )
                           OR NOT EXISTS (
                               SELECT 1
                                 FROM pg_catalog.pg_class c
                                 JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                                WHERE n.nspname = 'public'
                                  AND c.relname
                                      = 'attendance_punch_record_active_external_punch_uidx'
                           )
                           OR EXISTS (
                               SELECT 1
                                 FROM pg_catalog.pg_class c
                                 JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                                 JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
                                 JOIN pg_catalog.pg_class idx_cat
                                   ON idx_cat.oid = 'pg_catalog.pg_index'::regclass
                                WHERE n.nspname = 'public'
                                  AND c.relname
                                      = 'attendance_punch_record_active_external_punch_uidx'
                                  AND (
                                      i.xmin::text = '2'
                                      OR pg_catalog.age(i.xmin)
                                         > pg_catalog.age(idx_cat.relfrozenxid)
                                  )
                           )
                           OR (
                               NOT EXISTS (
                                   SELECT 1
                                     FROM pg_catalog.pg_proc fn
                                     JOIN pg_catalog.pg_namespace fn_ns
                                       ON fn_ns.oid = fn.pronamespace
                                    WHERE fn_ns.nspname = 'public'
                                      AND fn.proname
                                          = 'float_out_target_ward_night_governance'
                               )
                               AND EXISTS (
                                   SELECT 1
                                     FROM pg_catalog.pg_class c
                                     JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                                     JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
                                    WHERE n.nspname = 'public'
                                      AND c.relname
                                          = 'attendance_punch_record_active_external_punch_uidx'
                                      AND i.xmin::text <> '2'
                                      AND w.xmin::text <> '2'
                                      AND pg_catalog.age(i.xmin) <= pg_catalog.age(w.xmin)
                               )
                               AND (
                                   NOT EXISTS (
                                       SELECT 1
                                         FROM public.work_hour_entry p2
                                        WHERE p2.tenant_id = w.tenant_id
                                          AND p2.staff_id = w.staff_id
                                          AND p2.settlement_month = w.settlement_month
                                          AND NOT p2.is_superseded
                                          AND p2.is_cross_midnight IS TRUE
                                          AND p2.source_kind <> 'actual_attendance'
                                          AND p2.work_date = w.work_date
                                   )
                                   OR NOT EXISTS (
                                       SELECT 1
                                         FROM public.work_hour_entry a_prev
                                        WHERE a_prev.tenant_id = w.tenant_id
                                          AND a_prev.staff_id = w.staff_id
                                          AND a_prev.settlement_month = w.settlement_month
                                          AND NOT a_prev.is_superseded
                                          AND a_prev.is_cross_midnight IS TRUE
                                          AND a_prev.source_kind = 'actual_attendance'
                                          AND a_prev.work_date = w.work_date - 1
                                   )
                               )
                           )
                           OR (
                               w.work_date_attributed IS TRUE
                               AND EXISTS (
                                   SELECT 1
                                     FROM pg_catalog.pg_proc fn
                                     JOIN pg_catalog.pg_namespace fn_ns
                                       ON fn_ns.oid = fn.pronamespace
                                     JOIN pg_catalog.pg_class c
                                       ON c.relname
                                          = 'attendance_punch_record_active_external_punch_uidx'
                                     JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                                     JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
                                    WHERE fn_ns.nspname = 'public'
                                      AND fn.proname
                                          = 'float_out_target_ward_night_governance'
                                      AND n.nspname = 'public'
                                      AND fn.xmin::text <> '2'
                                      AND i.xmin::text <> '2'
                                      AND w.xmin = fn.xmin
                                      AND pg_catalog.age(i.xmin) > pg_catalog.age(fn.xmin)
                               )
                               AND (
                                   NOT EXISTS (
                                       SELECT 1
                                         FROM public.work_hour_entry p2
                                        WHERE p2.tenant_id = w.tenant_id
                                          AND p2.staff_id = w.staff_id
                                          AND p2.settlement_month = w.settlement_month
                                          AND NOT p2.is_superseded
                                          AND p2.is_cross_midnight IS TRUE
                                          AND p2.source_kind <> 'actual_attendance'
                                          AND p2.work_date = w.work_date
                                   )
                                   OR NOT EXISTS (
                                       SELECT 1
                                         FROM public.work_hour_entry a_prev
                                        WHERE a_prev.tenant_id = w.tenant_id
                                          AND a_prev.staff_id = w.staff_id
                                          AND a_prev.settlement_month = w.settlement_month
                                          AND NOT a_prev.is_superseded
                                          AND a_prev.is_cross_midnight IS TRUE
                                          AND a_prev.source_kind = 'actual_attendance'
                                          AND a_prev.work_date = w.work_date - 1
                                   )
                               )
                           )
                       )
                    """,
                    (tenant, ward),
                )
            else:
                ambiguous_manual_actual_attendance = _count(
                    conn,
                    """
                    SELECT count(*) AS n
                      FROM public.work_hour_entry w
                     WHERE w.tenant_id = %s
                       AND w.staff_ward_id = %s
                       AND w.source_kind = 'actual_attendance'
                       AND w.is_cross_midnight IS TRUE
                       AND NOT w.is_superseded
                       AND pg_catalog.to_char(w.work_date, 'YYYY-MM')
                           = pg_catalog.btrim(w.settlement_month)
                       AND w.idempotency_key NOT LIKE 'att:%%'
                       AND w.idempotency_key NOT LIKE (
                           '%%:' || pg_catalog.to_char(w.work_date - 1, 'YYYY-MM-DD')
                       )
                       AND NOT EXISTS (
                           SELECT 1
                             FROM public.attendance_punch_record apr
                            WHERE apr.tenant_id = w.tenant_id
                              AND apr.work_hour_entry_id = w.id
                       )
                       AND EXISTS (
                           SELECT 1
                             FROM public.work_hour_entry p
                            WHERE p.tenant_id = w.tenant_id
                              AND p.staff_id = w.staff_id
                              AND p.settlement_month = w.settlement_month
                              AND NOT p.is_superseded
                              AND p.is_cross_midnight IS TRUE
                              AND p.source_kind <> 'actual_attendance'
                              AND p.work_date = w.work_date - 1
                       )
                       AND (
                           w.xmin::text = '2'
                           OR EXISTS (
                               SELECT 1
                                 FROM pg_catalog.pg_class tbl
                                WHERE tbl.oid = 'public.work_hour_entry'::regclass
                                  AND pg_catalog.age(w.xmin) > pg_catalog.age(tbl.relfrozenxid)
                           )
                           OR NOT EXISTS (
                               SELECT 1
                                 FROM pg_catalog.pg_class c
                                 JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                                WHERE n.nspname = 'public'
                                  AND c.relname
                                      = 'attendance_punch_record_active_external_punch_uidx'
                           )
                           OR EXISTS (
                               SELECT 1
                                 FROM pg_catalog.pg_class c
                                 JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                                 JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
                                 JOIN pg_catalog.pg_class idx_cat
                                   ON idx_cat.oid = 'pg_catalog.pg_index'::regclass
                                WHERE n.nspname = 'public'
                                  AND c.relname
                                      = 'attendance_punch_record_active_external_punch_uidx'
                                  AND (
                                      i.xmin::text = '2'
                                      OR pg_catalog.age(i.xmin)
                                         > pg_catalog.age(idx_cat.relfrozenxid)
                                  )
                           )
                           OR (
                               EXISTS (
                                   SELECT 1
                                     FROM pg_catalog.pg_class c
                                     JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                                     JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
                                    WHERE n.nspname = 'public'
                                      AND c.relname
                                          = 'attendance_punch_record_active_external_punch_uidx'
                                      AND i.xmin::text <> '2'
                                      AND w.xmin::text <> '2'
                                      AND pg_catalog.age(i.xmin) <= pg_catalog.age(w.xmin)
                               )
                               AND (
                                   NOT EXISTS (
                                       SELECT 1
                                         FROM public.work_hour_entry p2
                                        WHERE p2.tenant_id = w.tenant_id
                                          AND p2.staff_id = w.staff_id
                                          AND p2.settlement_month = w.settlement_month
                                          AND NOT p2.is_superseded
                                          AND p2.is_cross_midnight IS TRUE
                                          AND p2.source_kind <> 'actual_attendance'
                                          AND p2.work_date = w.work_date
                                   )
                                   OR NOT EXISTS (
                                       SELECT 1
                                         FROM public.work_hour_entry a_prev
                                        WHERE a_prev.tenant_id = w.tenant_id
                                          AND a_prev.staff_id = w.staff_id
                                          AND a_prev.settlement_month = w.settlement_month
                                          AND NOT a_prev.is_superseded
                                          AND a_prev.is_cross_midnight IS TRUE
                                          AND a_prev.source_kind = 'actual_attendance'
                                          AND a_prev.work_date = w.work_date - 1
                                   )
                               )
                           )
                       )
                    """,
                    (tenant, ward),
                )

    counts = {
        "uncorroborated_dept_delegations": uncorroborated_dept_delegations,
        "legacy_0027_zero_amount_ext_deltas": legacy_0027_zero_amount_ext_deltas,
        "ambiguous_manual_actual_attendance": ambiguous_manual_actual_attendance,
    }
    warnings: list[str] = []
    if uncorroborated_dept_delegations > 0:
        warnings.append("RECONCILE_UNCORROBORATED_DEPT_DELEGATIONS")
    if legacy_0027_zero_amount_ext_deltas > 0:
        warnings.append("RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS")
    if ambiguous_manual_actual_attendance > 0:
        warnings.append("RECONCILE_AMBIGUOUS_MANUAL_ACTUAL_ATTENDANCE")
    return counts, warnings


def _check_previews(conn: Conn, tenant: uuid.UUID, ward: uuid.UUID) -> tuple[dict[str, int], int]:
    """Open every reviewed and frozen send envelope of the scope with the configured keyring.

    The maintenance scan does not cover previews. Plaintext never leaves this function;
    an unconfirmed dispatch must be recovered by retrying the same preview, never resent.
    """
    rows = conn.execute(
        "SELECT * FROM ai_message_preview WHERE tenant_id = %s AND ward_id = %s",
        (tenant, ward),
    ).fetchall()
    unreadable = pending = 0
    for row in rows:
        try:
            conn.privacy.open_json(row["payload"], stored_context(row))
            if row["dispatch_payload"] is not None:
                conn.privacy.open_json(
                    row["dispatch_payload"], stored_context(row, "dispatch_payload")
                )
        except ApiError:
            unreadable += 1
        if row["send_started_at"] is not None and row["confirmed_at"] is None:
            pending += 1
    return {"checked": len(rows), "unreadable": unreadable}, pending


def main(argv: list[str] | None = None) -> int:
    parser = SafeParser(description=__doc__)
    parser.add_argument("phase", choices=("before-upgrade", "before-resume"))
    parser.add_argument("--tenant", required=True, type=uuid.UUID)
    parser.add_argument("--ward", required=True, type=uuid.UUID)
    parser.add_argument("--confirm-stopped", required=True, action="store_true")
    parser.add_argument("--report", required=True, type=Path)
    try:
        args = parser.parse_args(argv)
        # Earlier evidence is never replaced; the final exclusive create still guards races.
        if args.report.exists():
            raise PreflightError("PREFLIGHT_REPORT_EXISTS")
        dsn = target_dsn()
        cipher = PrivacyCipher(
            active_key_id=os.environ.get("NSCHED_PRIVACY_ACTIVE_KEY_ID"),
            keys=parse_privacy_keys(os.environ.get("NSCHED_PRIVACY_KEYS_JSON")),
        )
        cipher.assert_can_seal()
        with (
            connect_dicts(
                make_conninfo(dsn, connect_timeout=5, application_name="nsched-upgrade-preflight"),
                privacy=cipher,
            ) as conn,
            conn.transaction(),
        ):
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '5s'")
            check_target(conn, args.tenant, args.ward)
            revisions = conn.execute("SELECT version_num FROM alembic_version").fetchall()
            revision = revisions[0]["version_num"] if len(revisions) == 1 else None
            known = revision in REVISIONS
            blockers = [] if known else ["PREFLIGHT_SCHEMA_UNSUPPORTED"]
            other_clients = _count(
                conn,
                "SELECT count(*) AS n FROM pg_stat_activity WHERE datname=current_database() "
                "AND pid<>pg_backend_pid()",
            )
            if other_clients:
                blockers.append("PREFLIGHT_CONNECTIONS_ACTIVE")
            # Whole database: one worker serves every ward. Reported, never cancelled.
            active_jobs = _count(
                conn, "SELECT count(*) AS n FROM solve_job WHERE status IN ('queued', 'running')"
            )
            has_joint_table = conn.execute(
                "SELECT to_regclass('public.joint_solve_job') IS NOT NULL AS present"
            ).fetchone()
            if has_joint_table and has_joint_table["present"]:
                active_jobs += _count(
                    conn,
                    "SELECT count(*) AS n FROM joint_solve_job "
                    "WHERE status IN ('queued', 'running')",
                )
            if active_jobs:
                blockers.append("PREFLIGHT_JOBS_ACTIVE")
            privacy_checked = False
            counts: dict[str, int] = {}
            previews: dict[str, int] = {}
            dispatch_pending = legacy_sessions = 0
            if args.phase == "before-resume" and known:
                if revision != HEAD_REVISION:
                    blockers.append("PREFLIGHT_SCHEMA_UPGRADE_REQUIRED")
                else:
                    inspection = inspect_storage(conn, args.tenant, args.ward)
                    privacy_checked = True
                    counts = inspection["counts"]
                    if counts["convertible"]:
                        blockers.append("PRIVACY_MAINTENANCE_REQUIRED")
                    if counts["blocked"]:
                        blockers.append("PRIVACY_REVIEW_REQUIRED")
                    previews, dispatch_pending = _check_previews(conn, args.tenant, args.ward)
                    if previews["unreadable"]:
                        blockers.append("PRIVACY_DATA_UNAVAILABLE")
                    if dispatch_pending:
                        blockers.append("PREFLIGHT_SEND_RECOVERY_REQUIRED")
                    legacy_sessions = _count(
                        conn,
                        "SELECT count(*) AS n FROM ai_session "
                        "WHERE tenant_id = %s AND ward_id = %s AND privacy_version = 0",
                        (args.tenant, args.ward),
                    )
            reconciliation_counts, reconciliation_warnings = (
                _check_reconciliation_audits(conn, args.tenant, args.ward) if known else ({}, [])
            )
            ready = not blockers
            report = {
                "schema": SCHEMA,
                "phase": args.phase,
                "status": "ready" if ready else "blocked",
                "revision": revision if known else "unrecognized",
                "tenant": str(args.tenant),
                "ward": str(args.ward),
                "checked_at": datetime.now(UTC).isoformat(),
                "can_upgrade": ready and args.phase == "before-upgrade",
                "can_resume": ready and args.phase == "before-resume",
                "privacy_checked": privacy_checked,
                "counts": counts,
                "previews": previews,
                "dispatch_pending": dispatch_pending,
                "legacy_sessions": legacy_sessions,
                "other_clients": other_clients,
                "active_jobs": active_jobs,
                "blockers": blockers,
                "reconciliation_counts": reconciliation_counts,
                "reconciliation_warnings": reconciliation_warnings,
                "all_copies_clean": False,
            }
        with args.report.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (PreflightError, MaintenanceError) as error:
        print(json.dumps({"status": "rejected", "code": str(error)}))
        return 2
    except ApiError as error:
        print(json.dumps({"status": "rejected", "code": error.code}))
        return 2
    except (OSError, ValueError, RuntimeError, psycopg.Error):
        print(json.dumps({"status": "rejected", "code": "PREFLIGHT_FAILED"}))
        return 2
    print(json.dumps({"status": report["status"], "blockers": report["blockers"]}))
    return 0 if report["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
