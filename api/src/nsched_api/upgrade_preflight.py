"""Read-only upgrade preparation; no migration, maintenance or service control."""

from __future__ import annotations

import argparse
import json
import os
import re
import uuid
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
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
HEAD_REVISION = "0033"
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
        "0029",
        "0030",
        "0031",
        "0032",
        HEAD_REVISION,
    }
)
_REV_RE = re.compile(r"^(\d{4})(?:_[a-z0-9_]+)?$")
_MMDD_RE = re.compile(r"^\d{2}-\d{2}$")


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


def _has_ext_delta_provenance_or_single_rate(
    conn: Conn,
    *,
    tenant: uuid.UUID,
    ward: uuid.UUID,
    home_dept_id: uuid.UUID | None,
    home_campuses: list[uuid.UUID],
    has_claim_item: bool,
    has_roster_pub: bool,
    has_whe: bool,
    has_std: bool,
    row: dict[str, Any],
) -> bool | None:
    """Return True if an `ext_plan:*` delta has genuinely published provenance or a single
    unambiguous Home Ward rate, False if ambiguous/insufficient, or None if key is unparseable.
    """
    parts = str(row["correction_key"]).split(":")
    if len(parts) < 7 or not parts[6].startswith("v"):
        return None
    try:
        host_ward_id = uuid.UUID(parts[1])
        period_id = uuid.UUID(parts[2])
        work_date = date.fromisoformat(parts[4])
        pub_ver = int(parts[6][1:])
    except ValueError:
        return None

    staff_id: uuid.UUID = row["staff_id"]
    orig_month = str(row["orig_month"]).strip()
    staff_row = conn.execute(
        "SELECT code, labels FROM public.staff WHERE tenant_id = %s AND ward_id = %s AND id = %s",
        (tenant, ward, staff_id),
    ).fetchone()
    staff_code: str | None = staff_row["code"] if staff_row else None
    staff_level = "*"
    if staff_row and staff_row.get("labels"):
        for lbl in staff_row["labels"]:
            up = str(lbl).strip().upper()
            if up in ("N0", "N1", "N2", "N3", "N4"):
                staff_level = up
                break

    has_provenance = False
    if has_claim_item and has_whe:
        ci_row = conn.execute(
            """
            SELECT 1
              FROM public.night_allowance_claim c
              JOIN public.night_allowance_claim_item nci
                ON nci.tenant_id = c.tenant_id AND nci.claim_id = c.id
              JOIN public.work_hour_entry w
                ON w.tenant_id = nci.tenant_id AND w.id = nci.work_hour_entry_id
             WHERE c.tenant_id = %s
               AND c.ward_id = %s
               AND pg_catalog.btrim(c.settlement_month) = %s
               AND c.status = 'settled'
               AND w.ward_id = %s
               AND w.staff_id = %s
               AND w.staff_ward_id = %s
               AND w.work_date = %s
               AND w.source_kind = 'published_plan'
               AND w.source_entity_id = %s
               AND nullif(coalesce(nci.shift_code, ''), '') IS NOT NULL
             LIMIT 1
            """,
            (tenant, ward, orig_month, host_ward_id, staff_id, ward, work_date, str(period_id)),
        ).fetchone()
        if ci_row is not None:
            has_provenance = True

    if not has_provenance and _has_table(conn, "public.roster_version"):
        rv_row = conn.execute(
            """
            SELECT 1
              FROM public.roster_version rv
             CROSS JOIN LATERAL jsonb_array_elements(coalesce(rv.assignments, '[]'::jsonb)) AS a
             WHERE rv.tenant_id = %s
               AND rv.ward_id = %s
               AND rv.period_id = %s
               AND rv.version <= %s
               AND (
                   (%s AND EXISTS (
                       SELECT 1
                         FROM public.roster_publication rp
                        WHERE rp.tenant_id = rv.tenant_id
                          AND rp.ward_id = rv.ward_id
                          AND rp.period_id = rv.period_id
                          AND rp.version = rv.version
                   ))
                   OR EXISTS (
                       SELECT 1
                         FROM public.schedule_period sp
                        WHERE sp.tenant_id = rv.tenant_id
                          AND sp.ward_id = rv.ward_id
                          AND sp.id = rv.period_id
                          AND sp.published_version = rv.version
                   )
                   OR EXISTS (
                       SELECT 1
                         FROM public.audit_event ae
                        WHERE ae.tenant_id = rv.tenant_id
                          AND ae.action = 'roster.publish'
                          AND ae.target_type = 'roster_version'
                          AND ae.target_id = (rv.period_id::text || ':' || rv.version::text)
                   )
               )
               AND coalesce((a->>'is_external_support')::boolean, false) IS TRUE
               AND (a->>'date')::date = %s
               AND coalesce(a->>'shift_code', '') <> ''
               AND (
                   (a->>'staff_id') = %s
                   OR (
                       (a->>'home_ward_id') = %s
                       AND %s::text IS NOT NULL
                       AND (a->>'staff') = %s
                   )
               )
               AND (
                   coalesce((a->>'is_night')::boolean, false) IS TRUE
                   OR EXISTS (
                       SELECT 1
                         FROM public.shift_type st_chk
                        WHERE st_chk.tenant_id = %s
                          AND st_chk.ward_id = %s
                          AND st_chk.code = a->>'shift_code'
                          AND (
                              st_chk.night_allowance_eligible IS TRUE
                              OR st_chk.is_night IS TRUE
                          )
                   )
               )
             LIMIT 1
            """,
            (
                tenant,
                host_ward_id,
                period_id,
                pub_ver,
                has_roster_pub,
                work_date,
                str(staff_id),
                str(ward),
                staff_code,
                staff_code,
                tenant,
                host_ward_id,
            ),
        ).fetchone()
        if rv_row is not None:
            has_provenance = True

    if not has_provenance and has_whe:
        whe_row = conn.execute(
            """
            SELECT 1
              FROM public.work_hour_entry w
             WHERE w.tenant_id = %s
               AND w.ward_id = %s
               AND w.staff_id = %s
               AND w.staff_ward_id = %s
               AND w.work_date = %s
               AND w.source_kind = 'published_plan'
               AND w.source_entity_id = %s
               AND w.night_allowance_eligible IS TRUE
               AND nullif(coalesce(w.shift_code, ''), '') IS NOT NULL
             LIMIT 1
            """,
            (tenant, host_ward_id, staff_id, ward, work_date, str(period_id)),
        ).fetchone()
        if whe_row is not None:
            has_provenance = True

    if has_provenance:
        return True

    ws_enabled = True
    if _has_table(conn, "public.hours_comp_rule_config"):
        rule_rows = conn.execute(
            """
            SELECT r.scope_level, r.winter_summer_enabled, r.ward_overridable_keys
              FROM public.hours_comp_rule_config r
             WHERE r.tenant_id = %s
               AND (
                   (r.scope_level = 'tenant' AND r.scope_id = %s)
                   OR (r.scope_level = 'campus' AND r.scope_id = ANY(%s))
                   OR (%s::uuid IS NOT NULL
                       AND r.scope_level = 'department'
                       AND r.scope_id = %s)
                   OR (r.scope_level = 'ward' AND r.scope_id = %s)
               )
             ORDER BY
               CASE r.scope_level
                   WHEN 'tenant' THEN 1
                   WHEN 'campus' THEN 2
                   WHEN 'department' THEN 3
                   ELSE 4
               END ASC,
               r.scope_id::text ASC
            """,
            (tenant, tenant, home_campuses, home_dept_id, home_dept_id, ward),
        ).fetchall()
        overridable: list[str] = []
        for rr in rule_rows:
            if rr["scope_level"] != "ward":
                ws_enabled = bool(
                    True if rr["winter_summer_enabled"] is None else rr["winter_summer_enabled"]
                )
                overridable = list(rr.get("ward_overridable_keys") or [])
            elif not overridable or "winter_summer_enabled" in overridable:
                ws_enabled = bool(
                    True if rr["winter_summer_enabled"] is None else rr["winter_summer_enabled"]
                )

    has_st_ws = _has_column(conn, "shift_type", "winter_summer_schedule") and _has_column(
        conn, "shift_type", "summer_segments"
    )
    seen_rates: set[int] = set()
    if has_std:
        cand_rows = conn.execute(
            """
            SELECT DISTINCT code
              FROM (
                  SELECT st_h.code
                    FROM public.shift_type st_h
                   WHERE st_h.tenant_id = %s
                     AND st_h.ward_id = %s
                     AND st_h.archived_at IS NULL
                     AND (st_h.night_allowance_eligible IS TRUE OR st_h.is_night IS TRUE)
                  UNION
                  SELECT nas.shift_code AS code
                    FROM public.night_allowance_standard nas
                   WHERE nas.tenant_id = %s
                     AND nas.active IS TRUE
                     AND nas.effective_from <= %s
                     AND (nas.effective_to IS NULL OR %s <= nas.effective_to)
                     AND (
                         (%s::uuid IS NOT NULL
                          AND nas.scope_level = 'department'
                          AND nas.scope_id = %s)
                         OR (nas.scope_level = 'campus' AND nas.scope_id = ANY(%s))
                         OR (nas.scope_level = 'tenant' AND nas.scope_id = %s)
                     )
                     AND (nas.staff_level = %s OR nas.staff_level = '*')
              ) c
            """,
            (
                tenant,
                ward,
                tenant,
                work_date,
                work_date,
                home_dept_id,
                home_dept_id,
                home_campuses,
                tenant,
                staff_level,
            ),
        ).fetchall()
        for cand in cand_rows:
            std_row = conn.execute(
                """
                SELECT nas.unit_amount_cents, nas.summer_multiplier, nas.holiday_multiplier
                  FROM public.night_allowance_standard nas
                 WHERE nas.tenant_id = %s
                   AND nas.active IS TRUE
                   AND nas.shift_code = %s
                   AND nas.effective_from <= %s
                   AND (nas.effective_to IS NULL OR %s <= nas.effective_to)
                   AND (
                       (%s::uuid IS NOT NULL
                        AND nas.scope_level = 'department'
                        AND nas.scope_id = %s)
                       OR (nas.scope_level = 'campus' AND nas.scope_id = ANY(%s))
                       OR (nas.scope_level = 'tenant' AND nas.scope_id = %s)
                   )
                   AND (nas.staff_level = %s OR nas.staff_level = '*')
                 ORDER BY
                   CASE nas.scope_level
                       WHEN 'department' THEN 1
                       WHEN 'campus' THEN 2
                       ELSE 3
                   END ASC,
                   nas.scope_id::text ASC,
                   CASE WHEN nas.staff_level = %s AND %s <> '*' THEN 0 ELSE 1 END ASC,
                   nas.effective_from DESC,
                   nas.version DESC
                 LIMIT 1
                """,
                (
                    tenant,
                    cand["code"],
                    work_date,
                    work_date,
                    home_dept_id,
                    home_dept_id,
                    home_campuses,
                    tenant,
                    staff_level,
                    staff_level,
                    staff_level,
                ),
            ).fetchone()
            if not std_row:
                seen_rates.add(0)
                continue
            mult = Decimal("1.00")
            if has_st_ws:
                st_row = conn.execute(
                    """
                    SELECT st_h.tags, st_h.winter_summer_schedule, st_h.summer_segments
                      FROM public.shift_type st_h
                     WHERE st_h.tenant_id = %s
                       AND st_h.ward_id = %s
                       AND st_h.code = %s
                     ORDER BY (st_h.archived_at IS NULL) DESC, st_h.version DESC
                     LIMIT 1
                    """,
                    (tenant, ward, cand["code"]),
                ).fetchone()
            else:
                st_row = conn.execute(
                    """
                    SELECT st_h.tags
                      FROM public.shift_type st_h
                     WHERE st_h.tenant_id = %s
                       AND st_h.ward_id = %s
                       AND st_h.code = %s
                     ORDER BY (st_h.archived_at IS NULL) DESC, st_h.version DESC
                     LIMIT 1
                    """,
                    (tenant, ward, cand["code"]),
                ).fetchone()
            if st_row:
                is_summer = False
                ws_cfg = st_row.get("winter_summer_schedule") if has_st_ws else None
                sum_segs = st_row.get("summer_segments") if has_st_ws else None
                if (
                    ws_enabled
                    and isinstance(ws_cfg, dict)
                    and bool(ws_cfg.get("enabled", False))
                    and isinstance(sum_segs, list)
                    and len(sum_segs) > 0
                ):
                    s_mmdd = str(ws_cfg.get("summer_start_mmdd") or "")
                    e_mmdd = str(ws_cfg.get("summer_end_mmdd") or "")
                    if _MMDD_RE.match(s_mmdd) and _MMDD_RE.match(e_mmdd):
                        s_m, s_d = (int(x) for x in s_mmdd.split("-"))
                        e_m, e_d = (int(x) for x in e_mmdd.split("-"))
                        start_md = s_m * 100 + s_d
                        end_md = e_m * 100 + e_d
                        cur_md = work_date.month * 100 + work_date.day
                        if (start_md <= end_md and start_md <= cur_md <= end_md) or (
                            start_md > end_md and (cur_md >= start_md or cur_md <= end_md)
                        ):
                            is_summer = True
                if is_summer:
                    mult *= Decimal(str(std_row["summer_multiplier"]))
                if "holiday" in (st_row.get("tags") or []):
                    mult *= Decimal(str(std_row["holiday_multiplier"]))
            mult = mult.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            eff_cents = int(
                (Decimal(int(std_row["unit_amount_cents"])) * mult).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            seen_rates.add(eff_cents)
    return len(seen_rates) == 1 and 0 not in seen_rates


def _load_home_ward_org_parents(
    conn: Conn, tenant: uuid.UUID, ward: uuid.UUID
) -> tuple[uuid.UUID | None, list[uuid.UUID]]:
    ward_row = conn.execute(
        "SELECT department_id FROM public.ward WHERE tenant_id = %s AND id = %s",
        (tenant, ward),
    ).fetchone()
    home_dept_id: uuid.UUID | None = ward_row["department_id"] if ward_row else None
    home_campuses: list[uuid.UUID] = []
    if _has_table(conn, "public.department") and home_dept_id is not None:
        dep_row = conn.execute(
            "SELECT campus_id FROM public.department WHERE tenant_id = %s AND id = %s",
            (tenant, home_dept_id),
        ).fetchone()
        if dep_row and dep_row["campus_id"] is not None:
            home_campuses.append(dep_row["campus_id"])
    if _has_table(conn, "public.ward_site"):
        for ws_row in conn.execute(
            "SELECT site_id FROM public.ward_site WHERE tenant_id = %s AND ward_id = %s",
            (tenant, ward),
        ).fetchall():
            if ws_row["site_id"] not in home_campuses:
                home_campuses.append(ws_row["site_id"])
    return home_dept_id, home_campuses


def _count_ambiguous_0027_zero_amount_ext_deltas(
    conn: Conn, tenant: uuid.UUID, ward: uuid.UUID
) -> int:
    """Count uncompensated 0027 zero-amount `ext_plan:*` deltas whose pricing cannot be resolved
    from genuinely published provenance (`night_allowance_claim_item` / `roster_publication` /
    `schedule_period.published_version` / `audit_event('roster.publish')` / `work_hour_entry`
    `published_plan`) AND whose Home Ward has multiple distinct night-shift rates (or no rate).
    """
    if not _has_table(conn, "public.settlement_delta_record"):
        return 0
    rows = conn.execute(
        """
        SELECT d.id, d.staff_id, d.correction_key, pg_catalog.btrim(d.original_month) AS orig_month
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
    ).fetchall()
    if not rows:
        return 0

    has_claim_item = _has_table(conn, "public.night_allowance_claim_item")
    has_roster_pub = _has_table(conn, "public.roster_publication")
    has_whe = _has_table(conn, "public.work_hour_entry")
    has_std = _has_table(conn, "public.night_allowance_standard")
    home_dept_id, home_campuses = _load_home_ward_org_parents(conn, tenant, ward)

    ambiguous = 0
    for row in rows:
        resolved = _has_ext_delta_provenance_or_single_rate(
            conn,
            tenant=tenant,
            ward=ward,
            home_dept_id=home_dept_id,
            home_campuses=home_campuses,
            has_claim_item=has_claim_item,
            has_roster_pub=has_roster_pub,
            has_whe=has_whe,
            has_std=has_std,
            row=row,
        )
        if resolved is False:
            ambiguous += 1
    return ambiguous


def _count_ambiguous_settled_0029_ext_deltas(conn: Conn, tenant: uuid.UUID, ward: uuid.UUID) -> int:
    """Count already-settled/immutable `0027`/`0029` `ext_plan:*` deltas whose non-zero amount
    cannot be verified from genuinely published provenance on a multi-rate Home Ward (R7-B Item 7).
    """
    if not _has_table(conn, "public.settlement_delta_record"):
        return 0
    rows = conn.execute(
        """
        SELECT d.id,
               d.staff_id,
               d.correction_key,
               d.status,
               d.target_claim_id,
               pg_catalog.btrim(d.original_month) AS orig_month,
               pg_catalog.btrim(d.target_month) AS tgt_month
          FROM public.settlement_delta_record d
         WHERE d.tenant_id = %s
           AND d.ward_id = %s
           AND d.correction_key LIKE 'ext_plan:%%'
           AND d.original_record_kind = 'work_hour_entry'
           AND d.delta_night_count <> 0
           AND d.delta_amount_cents <> 0
           AND NOT EXISTS (
               SELECT 1
                 FROM public.settlement_delta_record comp
                WHERE comp.tenant_id = d.tenant_id
                  AND comp.ward_id = d.ward_id
                   AND comp.correction_key IN (
                       'ext_plan_0027_comp:' || d.id::text,
                       'ext_plan_0030_adj:' || d.id::text,
                       'ext_plan_0031_adj:' || d.id::text,
                       'ext_plan_0032_adj:' || d.id::text
                   )
           )
           AND NOT EXISTS (
               SELECT 1
                 FROM public.audit_event ae
                WHERE ae.tenant_id = d.tenant_id
                  AND ae.action = 'settlement_delta_record.reconcile_0029_pricing'
                  AND ae.target_type = 'settlement_delta_record'
                  AND ae.target_id = d.id::text
           )
        """,
        (tenant, ward),
    ).fetchall()
    if not rows:
        return 0

    has_claim = _has_table(conn, "public.night_allowance_claim")
    has_claim_item = _has_table(conn, "public.night_allowance_claim_item")
    has_roster_pub = _has_table(conn, "public.roster_publication")
    has_whe = _has_table(conn, "public.work_hour_entry")
    has_std = _has_table(conn, "public.night_allowance_standard")
    home_dept_id, home_campuses = _load_home_ward_org_parents(conn, tenant, ward)

    ambiguous = 0
    for row in rows:
        orig_claim_status: str | None = None
        target_settled = False
        if has_claim:
            if row["target_claim_id"] is not None:
                c_row = conn.execute(
                    "SELECT status FROM public.night_allowance_claim "
                    "WHERE tenant_id = %s AND id = %s",
                    (tenant, row["target_claim_id"]),
                ).fetchone()
                orig_claim_status = str(c_row["status"]) if c_row else None
            s_row = conn.execute(
                "SELECT 1 FROM public.night_allowance_claim "
                "WHERE tenant_id = %s AND ward_id = %s AND settlement_month = %s "
                "AND status = 'settled' LIMIT 1",
                (tenant, ward, row["tgt_month"]),
            ).fetchone()
            target_settled = s_row is not None
        d_mutable = not target_settled and (
            row["status"] == "pending"
            or (row["status"] == "included_in_claim" and orig_claim_status in ("draft", "rejected"))
        )
        if d_mutable:
            continue

        resolved = _has_ext_delta_provenance_or_single_rate(
            conn,
            tenant=tenant,
            ward=ward,
            home_dept_id=home_dept_id,
            home_campuses=home_campuses,
            has_claim_item=has_claim_item,
            has_roster_pub=has_roster_pub,
            has_whe=has_whe,
            has_std=has_std,
            row=row,
        )
        if resolved is False:
            ambiguous += 1
    return ambiguous


def find_ambiguous_manual_actual_attendance(
    conn: Conn, tenant: uuid.UUID, ward: uuid.UUID
) -> list[dict[str, Any]]:
    """Read-only inspection returning legacy manual cross-midnight `actual_attendance` rows
    requiring operator attribution reconciliation (R5-B P1-6 / R6-B P2-1).

    Rows already audited with `audit_event.action = 'work_hour_entry.reconcile_attribution'`
    are permanently cleared (including across future `VACUUM FREEZE`).
    """
    if not _has_table(conn, "public.work_hour_entry") or not _has_table(
        conn, "public.attendance_punch_record"
    ):
        return []
    has_wda = _has_column(conn, "work_hour_entry", "work_date_attributed")
    if has_wda:
        rows = conn.execute(
            """
            SELECT w.id, w.staff_id, w.work_date, pg_catalog.btrim(w.settlement_month) AS s_month,
                   w.shift_code, w.work_date_attributed, w.idempotency_key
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
                     FROM public.audit_event ae
                    WHERE ae.tenant_id = w.tenant_id
                      AND ae.action = 'work_hour_entry.reconcile_attribution'
                      AND ae.target_type = 'work_hour_entry'
                      AND ae.target_id = w.id::text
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
             ORDER BY w.work_date ASC, w.id ASC
            """,
            (tenant, ward),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT w.id, w.staff_id, w.work_date, pg_catalog.btrim(w.settlement_month) AS s_month,
                   w.shift_code, false AS work_date_attributed, w.idempotency_key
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
                     FROM public.audit_event ae
                    WHERE ae.tenant_id = w.tenant_id
                      AND ae.action = 'work_hour_entry.reconcile_attribution'
                      AND ae.target_type = 'work_hour_entry'
                      AND ae.target_id = w.id::text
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
             ORDER BY w.work_date ASC, w.id ASC
            """,
            (tenant, ward),
        ).fetchall()
    return [dict(r) for r in rows]


def _check_reconciliation_audits(
    conn: Conn, tenant: uuid.UUID, ward: uuid.UUID
) -> tuple[dict[str, int], list[str], list[dict[str, Any]]]:
    """Read-only reconciliation audit checks across 0007..HEAD for admin review (R5-B/R6-B/R7-B).

    Never returns PII or entity IDs — only fixed counts, warning codes, and role/remediation steps.
    """
    uncorroborated_dept_delegations = 0
    ambiguous_null_granted_by_dept_org_assignments = 0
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
                           s.grant_kind = 'org_assignment'
                           AND s.allow_cross_ward_copy IS FALSE
                           AND substring(s.id::text FROM 15 FOR 1) = '4'
                           AND EXISTS (
                               SELECT 1
                                 FROM public.user_org_scope sd
                                WHERE sd.tenant_id = s.tenant_id
                                  AND sd.user_id = s.user_id
                                  AND sd.scope_level = 'department'
                                  AND sd.scope_id = s.scope_id
                                  AND sd.grant_kind = 'specialist_delegation'
                                  AND (
                                      (
                                          sd.granted_by IS NOT DISTINCT FROM s.granted_by
                                          AND sd.granted_at = s.granted_at
                                      )
                                      OR (
                                          sd.granted_at > s.granted_at
                                          AND EXISTS (
                                              SELECT 1
                                                FROM public.audit_event ae
                                               WHERE ae.tenant_id = s.tenant_id
                                                 AND ae.action = 'specialist.grant'
                                                 AND (
                                                     (
                                                         ae.target_type = 'user'
                                                         AND ae.target_id = s.user_id::text
                                                         AND coalesce(
                                                             ae.detail->'grant_ids', '[]'::jsonb
                                                         ) ? sd.id::text
                                                     )
                                                     OR ae.target_id = sd.id::text
                                                 )
                                          )
                                      )
                                  )
                           )
                       )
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
            ambiguous_null_granted_by_dept_org_assignments = _count(
                conn,
                """
                SELECT count(*) AS n
                  FROM public.user_org_scope oa
                  JOIN public.app_user u
                    ON u.id = oa.user_id AND u.tenant_id = oa.tenant_id
                 WHERE oa.tenant_id = %s
                   AND u.role = 'dept_head_nurse'
                   AND oa.scope_level = 'department'
                   AND oa.grant_kind = 'org_assignment'
                   AND oa.granted_by IS NULL
                   AND oa.allow_cross_ward_copy IS FALSE
                   AND oa.revoked_at IS NULL
                   AND substring(oa.id::text FROM 15 FOR 1) = '4'
                   AND EXISTS (
                       SELECT 1
                         FROM public.user_org_scope sd
                        WHERE sd.tenant_id = oa.tenant_id
                          AND sd.user_id = oa.user_id
                          AND sd.scope_level = 'department'
                          AND sd.scope_id = oa.scope_id
                          AND sd.grant_kind = 'specialist_delegation'
                   )
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.user_org_scope sd
                        WHERE sd.tenant_id = oa.tenant_id
                          AND sd.user_id = oa.user_id
                          AND sd.scope_level = 'department'
                          AND sd.scope_id = oa.scope_id
                          AND sd.grant_kind = 'specialist_delegation'
                          AND (
                              (sd.granted_by IS NULL AND sd.granted_at = oa.granted_at)
                              OR (
                                  sd.granted_at > oa.granted_at
                                  AND EXISTS (
                                      SELECT 1
                                        FROM public.audit_event ae
                                       WHERE ae.tenant_id = oa.tenant_id
                                         AND ae.action = 'specialist.grant'
                                         AND (
                                             (
                                                 ae.target_type = 'user'
                                                 AND ae.target_id = oa.user_id::text
                                                 AND coalesce(
                                                     ae.detail->'grant_ids', '[]'::jsonb
                                                 ) ? sd.id::text
                                             )
                                             OR ae.target_id = sd.id::text
                                         )
                                  )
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
                              AND w.department_id = oa.scope_id
                       )
                   )
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.user_ward uw
                         JOIN public.ward w
                           ON w.id = uw.ward_id AND w.tenant_id = uw.tenant_id
                        WHERE uw.user_id = u.id
                          AND uw.tenant_id = u.tenant_id
                          AND w.department_id = oa.scope_id
                   )
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.audit_event ae
                        WHERE ae.tenant_id = oa.tenant_id
                          AND ae.action IN (
                              'org_assignment.grant',
                              'user_org_scope.grant',
                              'org_scope.grant',
                              'org.scope.grant'
                          )
                          AND coalesce(ae.detail->>'grant_kind', 'org_assignment')
                              = 'org_assignment'
                          AND (
                              (ae.target_type = 'user' AND ae.target_id = oa.user_id::text)
                              OR (ae.detail->>'user_id') = oa.user_id::text
                          )
                          AND (
                              (ae.detail->>'scope_level' = 'department'
                               AND ae.detail->>'scope_id' = oa.scope_id::text)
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
                                     AND sc->>'scope_id' = oa.scope_id::text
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

    ambiguous_0027_zero_amount_ext_deltas = _count_ambiguous_0027_zero_amount_ext_deltas(
        conn, tenant, ward
    )
    ambiguous_settled_0029_ext_deltas = _count_ambiguous_settled_0029_ext_deltas(conn, tenant, ward)
    ambiguous_manual_actual_attendance = len(
        find_ambiguous_manual_actual_attendance(conn, tenant, ward)
    )

    counts = {
        "uncorroborated_dept_delegations": uncorroborated_dept_delegations,
        "ambiguous_null_granted_by_dept_org_assignments": (
            ambiguous_null_granted_by_dept_org_assignments
        ),
        "legacy_0027_zero_amount_ext_deltas": legacy_0027_zero_amount_ext_deltas,
        "ambiguous_0027_zero_amount_ext_deltas": ambiguous_0027_zero_amount_ext_deltas,
        "ambiguous_settled_0029_ext_deltas": ambiguous_settled_0029_ext_deltas,
        "ambiguous_manual_actual_attendance": ambiguous_manual_actual_attendance,
    }
    warnings: list[str] = []
    actions: list[dict[str, Any]] = []
    if uncorroborated_dept_delegations > 0:
        warnings.append("RECONCILE_UNCORROBORATED_DEPT_DELEGATIONS")
        actions.append(
            {
                "code": "RECONCILE_UNCORROBORATED_DEPT_DELEGATIONS",
                "count": uncorroborated_dept_delegations,
                "blocked_operation": "advisory_auto_cleaned_on_upgrade_to_0032",
                "reconciler_role": "nursing_dept（护理部系统管理员）",
                "remediation": (
                    "核实涉事科护士长在该大科是否存在正式本岗任职；若仅属临时委派，"
                    "升级至 0032 自动清理或由护理部撤销多余授权后重跑 upgrade_preflight。"
                ),
            }
        )
    if ambiguous_null_granted_by_dept_org_assignments > 0:
        warnings.append("RECONCILE_AMBIGUOUS_NULL_GRANTED_BY_DEPT_ORG_ASSIGNMENTS")
        actions.append(
            {
                "code": "RECONCILE_AMBIGUOUS_NULL_GRANTED_BY_DEPT_ORG_ASSIGNMENTS",
                "count": ambiguous_null_granted_by_dept_org_assignments,
                "blocked_operation": (
                    "upgrade_to_0032 / auto_cleanup_null_granted_by_org_assignment / "
                    "dept_pregnancy_privacy_signoff"
                ),
                "reconciler_role": "nursing_dept（护理部系统管理员）",
                "remediation": (
                    "存在 granted_by 为空且为 UUIDv4、但与同大科 specialist_delegation "
                    "缺少匹配时间戳或 specialist.grant 审计关联的科护士长 org_assignment 行，"
                    "迁移 0031/0032 未自动删除。请护理部人工核实：若属正式本岗任命则补录 "
                    "org_assignment.grant 审计事件或绑定归属病区/人员档案；若属历史委派遗留副本"
                    "则撤销该 org_assignment 行后重跑 upgrade_preflight。"
                ),
            }
        )
    if legacy_0027_zero_amount_ext_deltas > 0:
        warnings.append("RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS")
    if ambiguous_0027_zero_amount_ext_deltas > 0:
        warnings.append("RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS_AMBIGUOUS")
        actions.append(
            {
                "code": "RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS_AMBIGUOUS",
                "count": ambiguous_0027_zero_amount_ext_deltas,
                "blocked_operation": "upgrade_to_0032 / night_allowance_claim_settlement",
                "reconciler_role": "nursing_dept（护理部 / 财务核算管理员）",
                "remediation": (
                    "核对归属病区历史夜班费标准与已发布班次后登记手工调整差额并重跑 "
                    "upgrade_preflight。"
                ),
            }
        )
    if ambiguous_settled_0029_ext_deltas > 0:
        warnings.append("RECONCILE_0029_SETTLED_EXT_DELTAS_AMBIGUOUS")
        actions.append(
            {
                "code": "RECONCILE_0029_SETTLED_EXT_DELTAS_AMBIGUOUS",
                "count": ambiguous_settled_0029_ext_deltas,
                "blocked_operation": "upgrade_to_0032 / night_allowance_claim_settlement",
                "reconciler_role": "nursing_dept（护理部 / 财务核算管理员）",
                "remediation": (
                    "核对归属病区历史夜班费标准与已发布班次后登记手工调整差额"
                    "（并写入 settlement_delta_record.reconcile_0029_pricing 审计记录）"
                    "并重跑 upgrade_preflight。"
                ),
            }
        )
    if ambiguous_manual_actual_attendance > 0:
        warnings.append("RECONCILE_AMBIGUOUS_MANUAL_ACTUAL_ATTENDANCE")
    return counts, warnings, actions


def normalize_revision(raw: str) -> str | None:
    """Normalize either a short revision ID ('0029') or slug ('0029_codex_audit_r5_final_closure')
    into its canonical 4-digit revision ID if known, else None.
    """
    match = _REV_RE.match(raw.strip())
    if not match:
        return None
    rev = match.group(1)
    return rev if rev in REVISIONS else None


def check_downgrade_preflight(conn: Conn, target_revision: str) -> dict[str, Any]:
    """Read-only supported downgrade preflight gate covering both 0031->0030 and 0030->0029.

    Historical migration 0030 is immutable and cannot carry a retrospective SQL guard for
    `ext_plan_0030_adj:%` rows; operators MUST run this gate before downgrading across 0030->0029
    or 0031->0030.
    """
    revisions = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    current = revisions[0]["version_num"] if len(revisions) == 1 else None
    current_known = current in REVISIONS
    target = normalize_revision(target_revision)

    blockers: list[str] = []
    counts: dict[str, int] = {}
    actions: list[dict[str, Any]] = []

    if not current_known:
        blockers.append("PREFLIGHT_SCHEMA_UNSUPPORTED")
    if target is None:
        blockers.append("DOWNGRADE_TARGET_UNSUPPORTED")
    if current_known and target is not None:
        assert current is not None
        cur_num = int(current)
        tgt_num = int(target)
        if tgt_num >= cur_num:
            blockers.append("DOWNGRADE_TARGET_NOT_OLDER")
        else:
            has_delta = _has_table(conn, "public.settlement_delta_record")
            has_billed = _has_table(conn, "public.external_support_billed_state")

            # Crossing 0033 -> 0032
            if cur_num >= 33 and tgt_num < 33:
                s43_rows = 0
                if _has_table(conn, "public.leave_request"):
                    s43_rows += _count(conn, "SELECT count(*) AS n FROM public.leave_request")
                if _has_table(conn, "public.support_ward_request"):
                    s43_rows += _count(
                        conn, "SELECT count(*) AS n FROM public.support_ward_request"
                    )
                if _has_column(conn, "app_user", "username"):
                    s43_rows += _count(
                        conn,
                        "SELECT count(*) AS n FROM public.app_user "
                        "WHERE username IS NOT NULL OR password_hash IS NOT NULL "
                        "OR password_updated_at IS NOT NULL OR failed_login_count > 0 "
                        "OR locked_until IS NOT NULL",
                    )
                if _has_column(conn, "ward", "swap_auto_approve_enabled"):
                    s43_rows += _count(
                        conn,
                        "SELECT count(*) AS n FROM public.ward "
                        "WHERE swap_auto_approve_enabled IS TRUE",
                    )
                if _has_column(conn, "schedule_change_request", "auto_approved"):
                    s43_rows += _count(
                        conn,
                        "SELECT count(*) AS n FROM public.schedule_change_request "
                        "WHERE status IN ('pending_peer', 'peer_declined') "
                        "OR peer_responded_by IS NOT NULL OR peer_responded_at IS NOT NULL "
                        "OR peer_note IS NOT NULL OR auto_approved IS TRUE",
                    )
                if _has_column(conn, "rule_governance_switch", "enforce_strict_monotonic"):
                    s43_rows += _count(
                        conn,
                        "SELECT count(*) AS n FROM public.rule_governance_switch "
                        "WHERE enforce_strict_monotonic IS NOT NULL",
                    )
                if _has_table(conn, "public.staff_support_ward"):
                    s43_rows += _count(
                        conn,
                        "SELECT count(*) AS n FROM public.staff_support_ward ssw "
                        "JOIN public.ward sw ON sw.id = ssw.support_ward_id "
                        "AND sw.tenant_id = ssw.tenant_id "
                        "WHERE sw.department_id IS DISTINCT FROM ssw.department_id",
                    )
                if _has_table(conn, "public.bcc_notification"):
                    s43_rows += _count(
                        conn,
                        "SELECT count(*) AS n FROM public.bcc_notification "
                        "WHERE event_type IN ("
                        "'leave_request_approved', 'leave_request_rejected', "
                        "'swap_peer_requested', 'swap_peer_accepted', "
                        "'swap_peer_declined', 'swap_auto_approved', "
                        "'support_request_approved', 'support_request_rejected'"
                        ")",
                    )
                counts["s43_stateful_rows"] = s43_rows
                if s43_rows > 0:
                    blockers.append("DOWNGRADE_0033_S43_DATA_EXISTS")
                    actions.append(
                        {
                            "code": "DOWNGRADE_0033_S43_DATA_EXISTS",
                            "count": s43_rows,
                            "blocked_operation": "alembic_downgrade_0033_to_0032",
                            "reconciler_role": "nursing_dept（护理部与数据库管理员）",
                            "remediation": (
                                "库中已存在 S43 业务数据（自助请假、跨区支援二级申请、账号密码、"
                                "换班对方同意/免审批或单调加严开关），降级至 0032 将导致数据丢失，"
                                "禁止降级；请保持 0033 或从升级前备份恢复。"
                            ),
                        }
                    )

            # Crossing 0032 -> 0031
            if cur_num >= 32 and tgt_num < 32:
                adj_32 = (
                    _count(
                        conn,
                        "SELECT count(*) AS n FROM public.settlement_delta_record "
                        "WHERE correction_key LIKE 'ext_plan_0032_adj:%%'",
                    )
                    if has_delta
                    else 0
                )
                multi_month_32 = (
                    _count(
                        conn,
                        "SELECT count(*) AS n FROM ("
                        "  SELECT 1 FROM public.external_support_billed_state "
                        "  GROUP BY tenant_id, home_ward_id, staff_id, source_ward_id, "
                        "           source_period_id, work_date "
                        "  HAVING count(*) > 1"
                        ") g",
                    )
                    if has_billed
                    else 0
                )
                counts["ext_plan_0032_adj_rows"] = adj_32
                counts["multi_month_billed_state_groups"] = multi_month_32
                if adj_32 > 0:
                    blockers.append("DOWNGRADE_0032_EXT_PLAN_ADJ_EXISTS")
                    actions.append(
                        {
                            "code": "DOWNGRADE_0032_EXT_PLAN_ADJ_EXISTS",
                            "count": adj_32,
                            "blocked_operation": "alembic_downgrade_0032_to_0031",
                            "reconciler_role": "nursing_dept（护理部 / 财务核算与数据库管理员）",
                            "remediation": (
                                "库中已存在 0032 补偿差额行（ext_plan_0032_adj:*），"
                                "降级至 0031 将导致后续重发漏算已补偿金额，禁止降级；"
                                "请保持 0032 或从升级前备份恢复。"
                            ),
                        }
                    )
                if multi_month_32 > 0:
                    blockers.append("DOWNGRADE_0032_MULTI_MONTH_BILLED_STATE_EXISTS")
                    actions.append(
                        {
                            "code": "DOWNGRADE_0032_MULTI_MONTH_BILLED_STATE_EXISTS",
                            "count": multi_month_32,
                            "blocked_operation": "alembic_downgrade_0032_to_0031",
                            "reconciler_role": "nursing_dept（护理部 / 财务核算与数据库管理员）",
                            "remediation": (
                                "库中 external_support_billed_state 存在同班次日期跨多归属月"
                                "（original_month）双分录记录，0031 六列主键无法容纳，禁止降级；"
                                "请保持 0032 或从升级前备份恢复。"
                            ),
                        }
                    )

            # Crossing 0031 -> 0030
            if cur_num >= 31 and tgt_num < 31:
                adj_31 = (
                    _count(
                        conn,
                        "SELECT count(*) AS n FROM public.settlement_delta_record "
                        "WHERE correction_key LIKE 'ext_plan_0031_adj:%%'",
                    )
                    if has_delta
                    else 0
                )
                zero_delta_31 = (
                    _count(
                        conn,
                        "SELECT count(*) AS n FROM public.external_support_billed_state "
                        "WHERE had_zero_delta_transition IS TRUE",
                    )
                    if has_billed
                    else 0
                )
                counts["ext_plan_0031_adj_rows"] = adj_31
                counts["zero_delta_transition_rows"] = zero_delta_31
                if adj_31 > 0:
                    blockers.append("DOWNGRADE_0031_EXT_PLAN_ADJ_EXISTS")
                    actions.append(
                        {
                            "code": "DOWNGRADE_0031_EXT_PLAN_ADJ_EXISTS",
                            "count": adj_31,
                            "blocked_operation": "alembic_downgrade_0031_to_0030",
                            "reconciler_role": "nursing_dept（护理部 / 财务核算与数据库管理员）",
                            "remediation": (
                                "库中已存在 0031 补偿差额行（ext_plan_0031_adj:*），"
                                "降级至 0030 将导致后续重发漏算已补偿金额，禁止降级；"
                                "请保持 0031 或从升级前备份恢复。"
                            ),
                        }
                    )
                if zero_delta_31 > 0:
                    blockers.append("DOWNGRADE_0031_ZERO_DELTA_TRANSITION_EXISTS")
                    actions.append(
                        {
                            "code": "DOWNGRADE_0031_ZERO_DELTA_TRANSITION_EXISTS",
                            "count": zero_delta_31,
                            "blocked_operation": "alembic_downgrade_0031_to_0030",
                            "reconciler_role": "nursing_dept（护理部 / 财务核算与数据库管理员）",
                            "remediation": (
                                "库中存在经 0031 记录的同价零差额换班状态"
                                "（external_support_billed_state."
                                "had_zero_delta_transition=true），"
                                "0030 无法还原该有效计价班次，禁止降级；"
                                "请保持 0031 或从升级前备份恢复。"
                            ),
                        }
                    )

            # Crossing 0030 -> 0029 (protects immutable historical migration 0030!)
            if cur_num >= 30 and tgt_num < 30:
                adj_30 = (
                    _count(
                        conn,
                        "SELECT count(*) AS n FROM public.settlement_delta_record "
                        "WHERE correction_key LIKE 'ext_plan_0030_adj:%%'",
                    )
                    if has_delta
                    else 0
                )
                counts["ext_plan_0030_adj_rows"] = adj_30
                if adj_30 > 0:
                    blockers.append("DOWNGRADE_0030_EXT_PLAN_ADJ_EXISTS")
                    actions.append(
                        {
                            "code": "DOWNGRADE_0030_EXT_PLAN_ADJ_EXISTS",
                            "count": adj_30,
                            "blocked_operation": "alembic_downgrade_0030_to_0029",
                            "reconciler_role": "nursing_dept（护理部 / 财务核算与数据库管理员）",
                            "remediation": (
                                "库中已存在 0030 纠偏差额行（ext_plan_0030_adj:*）；"
                                "因历史迁移 0030 不可原地修改、不内置 SQL 守卫，由本降级预检阻断"
                                "向 0029 的有损降级。请保持 >=0030 或从升级前备份恢复。"
                            ),
                        }
                    )

            # Crossing 0029 -> 0028
            if cur_num >= 29 and tgt_num < 29:
                comp_29 = (
                    _count(
                        conn,
                        "SELECT count(*) AS n FROM public.settlement_delta_record "
                        "WHERE original_record_kind = 'settlement_delta_record'",
                    )
                    if has_delta
                    else 0
                )
                counts["settlement_delta_comp_rows"] = comp_29
                if comp_29 > 0:
                    blockers.append("DOWNGRADE_0029_COMP_DELTA_EXISTS")

    can_downgrade = not blockers
    return {
        "schema": SCHEMA,
        "phase": "check-downgrade",
        "status": "ready" if can_downgrade else "blocked",
        "can_downgrade": can_downgrade,
        "current_revision": current if current_known else "unrecognized",
        "target_revision": target if target is not None else "unrecognized",
        "checked_at": datetime.now(UTC).isoformat(),
        "counts": counts,
        "blockers": blockers,
        "remediation_actions": actions,
    }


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
    parser.add_argument("phase", nargs="?", choices=("before-upgrade", "before-resume"))
    parser.add_argument("--tenant", type=uuid.UUID)
    parser.add_argument("--ward", type=uuid.UUID)
    parser.add_argument("--confirm-stopped", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--check-downgrade", default=None)
    try:
        args = parser.parse_args(argv)
        if args.check_downgrade is not None:
            if args.phase is not None:
                raise PreflightError("PREFLIGHT_ARGUMENTS_REQUIRED")
            if args.report is not None and args.report.exists():
                raise PreflightError("PREFLIGHT_REPORT_EXISTS")
            dsn = target_dsn()
            with (
                connect_dicts(
                    make_conninfo(
                        dsn, connect_timeout=5, application_name="nsched-upgrade-preflight"
                    )
                ) as conn,
                conn.transaction(),
            ):
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '5s'")
                dg_report = check_downgrade_preflight(conn, args.check_downgrade)
            if args.report is not None:
                with args.report.open("x", encoding="utf-8") as output:
                    json.dump(dg_report, output, ensure_ascii=False, indent=2)
                    output.write("\n")
            print(
                json.dumps(
                    {
                        "status": dg_report["status"],
                        "can_downgrade": dg_report["can_downgrade"],
                        "blockers": dg_report["blockers"],
                    }
                )
            )
            return 0 if dg_report["can_downgrade"] else 2

        if (
            args.phase is None
            or args.tenant is None
            or args.ward is None
            or not args.confirm_stopped
            or args.report is None
        ):
            raise PreflightError("PREFLIGHT_ARGUMENTS_REQUIRED")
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
                "AND usename IS NOT NULL AND pid<>pg_backend_pid()",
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
            reconciliation_counts, reconciliation_warnings, reconciliation_actions = (
                _check_reconciliation_audits(conn, args.tenant, args.ward)
                if known
                else ({}, [], [])
            )
            if reconciliation_counts.get("ambiguous_null_granted_by_dept_org_assignments", 0) > 0:
                blockers.append("PREFLIGHT_RECONCILIATION_BLOCKED_NULL_GRANTED_BY")
            if (
                reconciliation_counts.get("ambiguous_0027_zero_amount_ext_deltas", 0) > 0
                or reconciliation_counts.get("ambiguous_settled_0029_ext_deltas", 0) > 0
            ):
                blockers.append("PREFLIGHT_RECONCILIATION_BLOCKED_AMBIGUOUS_EXT_DELTAS")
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
                "reconciliation_actions": reconciliation_actions,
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
