"""S37 (4D): three-caliber work-hours ledger, auto-recording hooks, dual-caliber reconciliation,
comp-leave balance ledger (accrual/redeem/expire), and nurse desensitized summary.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import Principal, WardScope
from nsched_api.db import Conn, trusted
from nsched_api.domain.config import effective_shift_segments, load_shift_types, load_staff
from nsched_api.domain.hours_rules import (
    compute_comp_leave,
    minutes_to_days,
    resolve_effective_hours_rules,
)
from nsched_api.domain.rosters import period_dates, version_assignments
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def validate_month(month: str, field_name: str = "month") -> str:
    val = month.strip()
    if not MONTH_RE.match(val):
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "月份格式必须为 YYYY-MM",
            errors=[{"path": field_name, "message": f"非法月份格式：{month}"}],
        )
    return val


def next_month_str(month: str) -> str:
    year, mon = int(month[:4]), int(month[5:7])
    if mon == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{mon + 1:02d}"


def is_month_settled(conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID, month: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM night_allowance_claim "
        "WHERE tenant_id = %s AND ward_id = %s AND settlement_month = %s AND status = 'settled'",
        (tenant_id, ward_id, month),
    ).fetchone()
    return row is not None


def lock_ward_settlement_month(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID, settlement_month: str
) -> None:
    """Acquire shared ward+month advisory transaction lock (matches 0025 triggers & functions)."""
    m = settlement_month.strip()
    conn.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock("
        "pg_catalog.hashtextextended(%s::text || ':' || %s::text || ':' || %s, 0))",
        (str(tenant_id), str(ward_id), m),
    )


def find_next_unsettled_month(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID, original_month: str
) -> str:
    cand = next_month_str(original_month)
    for _ in range(36):
        if not is_month_settled(conn, tenant_id, ward_id, cand):
            return cand
        cand = next_month_str(cand)
    raise ApiError(409, "MONTH_ALREADY_SETTLED", "后续 36 个自然月均已结算，无法顺延入账")


def find_and_lock_next_unsettled_month(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID, original_month: str
) -> str:
    """Find the first unsettled month > original_month while holding its ward+month lock."""
    cand = next_month_str(original_month)
    for _ in range(36):
        lock_ward_settlement_month(conn, tenant_id, ward_id, cand)
        if not is_month_settled(conn, tenant_id, ward_id, cand):
            return cand
        cand = next_month_str(cand)
    raise ApiError(409, "MONTH_ALREADY_SETTLED", "后续 36 个自然月均已结算，无法顺延入账")


def _parse_hhmm_minutes(raw: str) -> int:
    parts = raw.strip().split(":")
    if len(parts) != 2:
        return 0
    return int(parts[0]) * 60 + int(parts[1])


def compute_segments_minutes(segments: Sequence[Mapping[str, Any]] | None) -> tuple[int, bool]:
    """Return (total_workload_minutes, is_cross_midnight) from shift segments."""
    if not segments:
        return 0, False
    total = 0
    cross_midnight = False
    for seg in segments:
        start_raw = seg.get("start")
        end_raw = seg.get("end")
        if not isinstance(start_raw, str) or not isinstance(end_raw, str):
            continue
        start_m = _parse_hhmm_minutes(start_raw)
        end_m = _parse_hhmm_minutes(end_raw)
        day_offset = int(seg.get("day_offset") or 0)
        if end_m <= start_m:
            end_m += 1440
            cross_midnight = True
        if day_offset > 0:
            cross_midnight = True
        total += max(0, end_m - start_m)
    return total, cross_midnight


def _attributed_work_date(
    duty_date: date, is_cross_midnight: bool, cross_midnight_attribution: str
) -> date:
    if is_cross_midnight and cross_midnight_attribution == "shift_end_date":
        return duty_date + timedelta(days=1)
    return duty_date


def _require_ward_read(principal: Principal, ward_id: uuid.UUID) -> None:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权查看病区工时与调休明细")
    if ward_id not in principal.read_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的访问权限")


def _require_ward_write(principal: Principal, ward_id: uuid.UUID) -> None:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权维护病区工时与调休记录")
    if ward_id not in principal.write_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的写权限")


def _lock_staff_comp(conn: Conn, staff_id: uuid.UUID) -> None:
    digest = hashlib.sha256(f"comp_leave:{staff_id}".encode()).digest()
    lock_key = int.from_bytes(digest[:8], "big", signed=True)
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key,))


def _entry_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "staff_id": str(row["staff_id"]),
        "staff_code": row.get("staff_code"),
        "staff_name": row.get("staff_name"),
        "work_date": row["work_date"].isoformat(),
        "settlement_month": str(row["settlement_month"]).strip(),
        "caliber": str(row["caliber"]),
        "source_kind": str(row["source_kind"]),
        "source_entity_id": str(row["source_entity_id"]),
        "source_version": int(row["source_version"]),
        "idempotency_key": str(row["idempotency_key"]),
        "shift_code": row.get("shift_code"),
        "shift_template_id": (
            str(row["shift_template_id"]) if row.get("shift_template_id") is not None else None
        ),
        "shift_template_version": (
            int(row["shift_template_version"])
            if row.get("shift_template_version") is not None
            else None
        ),
        "workload_minutes": int(row["workload_minutes"]),
        "performance_minutes": int(row["performance_minutes"]),
        "is_night": bool(row["is_night"]),
        "night_allowance_eligible": bool(row["night_allowance_eligible"]),
        "overtime_eligible": bool(row["overtime_eligible"]),
        "perf_eligible": bool(row["perf_eligible"]),
        "is_cross_midnight": bool(row["is_cross_midnight"]),
        "is_superseded": bool(row["is_superseded"]),
        "note": str(row["note"] or ""),
        "created_at": row["created_at"].isoformat(),
    }


def sync_published_period_hours(
    conn: Conn,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    *,
    respect_auto_switch: bool = True,
    skip_external_sync: bool = False,
) -> dict[str, Any]:
    """Idempotently record `plan` work_hour_entry rows from a published period snapshot.

    Never mutates settled months: any duty date falling in a settled month is skipped
    so cross-month week publication is never blocked by the 42501 freeze trigger.
    """
    effective_rules, _, _ = resolve_effective_hours_rules(conn, tenant_id, ward_id)
    if respect_auto_switch and not bool(effective_rules.get("auto_generate_shift_hours", True)):
        return {
            "period_id": str(period_id),
            "published_version": None,
            "created_count": 0,
            "existing_count": 0,
            "skipped_settled_count": 0,
            "skipped_auto_disabled": True,
        }

    period = conn.execute(
        "SELECT id, start_date, end_date, published_version "
        "FROM schedule_period WHERE tenant_id = %s AND ward_id = %s AND id = %s",
        (tenant_id, ward_id, period_id),
    ).fetchone()
    if period is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标排班周期")
    pub_ver = period["published_version"]
    if pub_ver is None:
        raise ApiError(409, "NO_ROSTER", "目标排班周期尚未发布")

    rv = conn.execute(
        "SELECT version, cells, assignments, input_id "
        "FROM roster_version WHERE tenant_id = %s AND period_id = %s AND version = %s",
        (tenant_id, period_id, pub_ver),
    ).fetchone()
    if rv is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到已发布班表版本")

    # Load immutable solve_input shift snapshots if present
    snapshot_shifts: dict[str, Mapping[str, Any]] = {}
    if rv.get("input_id") is not None:
        si = conn.execute(
            "SELECT problem FROM solve_input WHERE id = %s AND tenant_id = %s",
            (rv["input_id"], tenant_id),
        ).fetchone()
        if si and isinstance(si["problem"], Mapping):
            for st_item in si["problem"].get("shift_types") or []:
                if isinstance(st_item, Mapping) and st_item.get("code"):
                    snapshot_shifts[str(st_item["code"])] = st_item

    shift_rows = load_shift_types(conn, ward_id, include_archived=True)
    shift_by_code: dict[str, dict[str, Any]] = {str(s["code"]): s for s in shift_rows}
    staff_rows = load_staff(conn, ward_id, include_archived=True)
    staff_by_code: dict[str, dict[str, Any]] = {str(s["code"]): s for s in staff_rows}
    staff_by_id: dict[str, dict[str, Any]] = {str(s["id"]): s for s in staff_rows}
    ext_rows = conn.execute(
        "SELECT staff_id, home_ward_id, staff_code FROM external_support_staff_profiles(%s)",
        (ward_id,),
    ).fetchall()
    ext_by_id: dict[str, dict[str, Any]] = {str(r["staff_id"]): dict(r) for r in ext_rows}
    ext_by_ward_code: dict[tuple[str, str], dict[str, Any]] = {
        (str(r["home_ward_id"]), str(r["staff_code"])): dict(r) for r in ext_rows
    }

    dates = period_dates(period["start_date"], period["end_date"])
    assignments = version_assignments(rv, dates, ward_id, shift_by_code)

    winter_summer_enabled = bool(effective_rules.get("winter_summer_enabled", True))
    cross_attr = str(effective_rules.get("cross_midnight_attribution") or "shift_start_date")

    # Supersede older published versions' plan entries for this period in non-settled months
    settled_months_cache: dict[str, bool] = {}

    def _is_settled(m: str) -> bool:
        if m not in settled_months_cache:
            settled_months_cache[m] = is_month_settled(conn, tenant_id, ward_id, m)
        return settled_months_cache[m]

    old_rows = conn.execute(
        "SELECT DISTINCT staff_ward_id, settlement_month FROM work_hour_entry "
        "WHERE tenant_id = %s AND ward_id = %s AND caliber = 'plan' "
        "AND source_kind = 'published_plan' AND source_entity_id = %s "
        "AND source_version < %s AND NOT is_superseded",
        (tenant_id, ward_id, str(period_id), int(pub_ver)),
    ).fetchall()
    has_old_external = any(r["staff_ward_id"] != ward_id for r in old_rows)
    old_local_months: set[str] = {
        str(r["settlement_month"]).strip() for r in old_rows if r["staff_ward_id"] == ward_id
    }

    local_entries: list[dict[str, Any]] = []
    external_entries: list[dict[str, Any]] = []

    for item in assignments:
        staff_code = str(item.get("staff") or "")
        item_staff_id = str(item.get("staff_id") or "")
        if item.get("is_external_support"):
            ext_profile = ext_by_id.get(item_staff_id) if item_staff_id else None
            if ext_profile is None and item.get("home_ward_id"):
                ext_profile = ext_by_ward_code.get((str(item["home_ward_id"]), staff_code))
            if ext_profile is None:
                continue
            target_staff_id: uuid.UUID = ext_profile["staff_id"]
            target_staff_ward_id: uuid.UUID = ext_profile["home_ward_id"]
        else:
            staff_row = (
                staff_by_id.get(item_staff_id) if item_staff_id else None
            ) or staff_by_code.get(staff_code)
            if staff_row is None:
                continue
            target_staff_id = staff_row["id"]
            target_staff_ward_id = ward_id
        duty_date = date.fromisoformat(str(item["date"]))
        slot = str(item.get("slot") or "primary")
        shift_code = str(item.get("shift_code") or "")
        st_row = shift_by_code.get(shift_code)
        si_shift = snapshot_shifts.get(shift_code)

        state = str(
            (si_shift.get("state") if si_shift else None)
            or (st_row.get("state") if st_row else "work")
        )
        perf_eligible = bool(st_row["perf_eligible"]) if st_row is not None else True
        if isinstance(item.get("is_night"), bool):
            is_night = bool(item["is_night"])
        else:
            is_night = bool(st_row["is_night"]) if st_row is not None else False
        night_eligible = bool(st_row["night_allowance_eligible"]) if st_row is not None else False
        overtime_eligible = bool(st_row["overtime_eligible"]) if st_row is not None else False
        template_id = st_row.get("template_id") if st_row is not None else None
        template_version = st_row.get("template_version") if st_row is not None else None

        scope = item.get("service_scope")
        is_foreign_scope = (
            isinstance(scope, Mapping)
            and scope.get("level") == "ward"
            and str(scope.get("id") or "") not in ("", str(ward_id))
        )
        # P2-A: Prefer frozen item segments for cross-ward assignments or when winter/summer
        # dynamic scheduling is active; respect winter_summer_enabled=False for local shifts.
        if (bool(item.get("is_external_support")) or is_foreign_scope) and item.get("segments"):
            segs = list(item["segments"])
        elif st_row is not None and not winter_summer_enabled:
            segs = list(st_row.get("segments") or [])
            if not segs and item.get("segments"):
                segs = list(item["segments"])
        elif item.get("segments"):
            segs = list(item["segments"])
        elif st_row is not None:
            segs = effective_shift_segments(st_row, duty_date)
        elif si_shift and si_shift.get("segments"):
            segs = list(si_shift["segments"])
        else:
            segs = []

        seg_minutes, is_cross_midnight = compute_segments_minutes(segs)

        paid_minutes_raw = item.get("paid_minutes")
        if paid_minutes_raw is None and si_shift is not None:
            paid_minutes_raw = si_shift.get("paid_minutes")
        if paid_minutes_raw is None and st_row is not None:
            paid_minutes_raw = st_row.get("paid_minutes")
        paid_minutes = int(paid_minutes_raw or 0)

        # Spec §3.1: rest / leave / standby / oncall slots -> 0 workload & 0 performance
        if slot != "primary" or state != "work":
            workload_minutes = 0
            performance_minutes = 0
            night_eligible = False
            is_night = False
        else:
            workload_minutes = seg_minutes if seg_minutes > 0 else paid_minutes
            performance_minutes = paid_minutes if perf_eligible else 0

        attr_date = _attributed_work_date(duty_date, is_cross_midnight, cross_attr)
        s_month = attr_date.strftime("%Y-%m")

        assign_key = str(
            item.get("assignment_id") or f"{staff_code}:{duty_date.isoformat()}:{slot}"
        )
        idem_key = f"plan:{period_id}:v{pub_ver}:{assign_key}"
        entry_payload = {
            "staff_id": target_staff_id,
            "home_ward_id": target_staff_ward_id,
            "work_date": duty_date,
            "settlement_month": s_month,
            "idempotency_key": idem_key,
            "shift_code": shift_code,
            "shift_template_id": template_id,
            "shift_template_version": template_version,
            "workload_minutes": workload_minutes,
            "performance_minutes": performance_minutes,
            "is_night": is_night,
            "night_allowance_eligible": night_eligible,
            "overtime_eligible": overtime_eligible,
            "perf_eligible": perf_eligible,
            "is_cross_midnight": is_cross_midnight,
            "note": f"周发布 v{pub_ver} 自动落账",
        }
        if target_staff_ward_id != ward_id:
            external_entries.append(entry_payload)
        else:
            local_entries.append(entry_payload)

    # Acquire ALL involved (ward_id, month) advisory locks in global deterministic ascending
    # order across both host ward B and every floating nurse's home ward A (deadlock-free).
    ward_month_locks: set[tuple[uuid.UUID, str]] = set()
    for r in old_rows:
        m_old = str(r["settlement_month"]).strip()
        ward_month_locks.add((ward_id, m_old))
        ward_month_locks.add((r["staff_ward_id"], m_old))
    for d in dates:
        ward_month_locks.add((ward_id, d.strftime("%Y-%m")))
    if dates:
        ward_month_locks.add((ward_id, (dates[-1] + timedelta(days=1)).strftime("%Y-%m")))
    for ext_e in external_entries:
        ward_month_locks.add((ward_id, ext_e["settlement_month"]))
        ward_month_locks.add((ext_e["home_ward_id"], ext_e["settlement_month"]))
    for lock_ward, lock_month in sorted(
        ward_month_locks, key=lambda pair: f"{tenant_id}:{pair[0]}:{pair[1]}"
    ):
        lock_ward_settlement_month(conn, tenant_id, lock_ward, lock_month)

    for m_str in sorted(old_local_months):
        if not _is_settled(m_str):
            conn.execute(
                "UPDATE work_hour_entry SET is_superseded = true "
                "WHERE tenant_id = %s AND ward_id = %s AND staff_ward_id = %s "
                "AND caliber = 'plan' AND source_kind = 'published_plan' "
                "AND source_entity_id = %s AND source_version < %s "
                "AND settlement_month = %s AND NOT is_superseded",
                (tenant_id, ward_id, ward_id, str(period_id), int(pub_ver), m_str),
            )

    created_count = 0
    existing_count = 0
    skipped_settled_count = 0
    created_delta_count = 0
    existing_delta_count = 0

    for entry in local_entries:
        s_month = entry["settlement_month"]
        if _is_settled(s_month):
            skipped_settled_count += 1
            continue

        res = conn.execute(
            """
            INSERT INTO work_hour_entry (
                id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
                caliber, source_kind, source_entity_id, source_version, idempotency_key,
                shift_code, shift_template_id, shift_template_version,
                workload_minutes, performance_minutes, is_night, night_allowance_eligible,
                overtime_eligible, perf_eligible, is_cross_midnight, note, created_by
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                'plan', 'published_plan', %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s
            )
            ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
            RETURNING id
            """,
            (
                uuid7(),
                tenant_id,
                ward_id,
                entry["staff_id"],
                ward_id,
                entry["work_date"],
                s_month,
                str(period_id),
                int(pub_ver),
                entry["idempotency_key"],
                entry["shift_code"],
                entry["shift_template_id"],
                entry["shift_template_version"],
                entry["workload_minutes"],
                entry["performance_minutes"],
                entry["is_night"],
                entry["night_allowance_eligible"],
                entry["overtime_eligible"],
                entry["perf_eligible"],
                entry["is_cross_midnight"],
                entry["note"],
                actor_user_id,
            ),
        ).fetchone()
        if res is not None:
            created_count += 1
        else:
            existing_count += 1

    if not skip_external_sync and (external_entries or has_old_external or int(pub_ver) > 1):
        ext_json = [
            {
                "staff_id": str(e["staff_id"]),
                "home_ward_id": str(e["home_ward_id"]),
                "work_date": e["work_date"].isoformat(),
                "settlement_month": e["settlement_month"],
                "idempotency_key": e["idempotency_key"],
                "shift_code": e["shift_code"],
                "shift_template_id": (
                    str(e["shift_template_id"]) if e["shift_template_id"] is not None else None
                ),
                "shift_template_version": e["shift_template_version"],
                "workload_minutes": e["workload_minutes"],
                "performance_minutes": e["performance_minutes"],
                "is_night": e["is_night"],
                "night_allowance_eligible": e["night_allowance_eligible"],
                "overtime_eligible": e["overtime_eligible"],
                "perf_eligible": e["perf_eligible"],
                "is_cross_midnight": e["is_cross_midnight"],
                "note": e["note"],
            }
            for e in external_entries
        ]
        ext_res_row = conn.execute(
            "SELECT sync_external_support_published_hours(%s, %s, %s, %s) AS res",
            (ward_id, period_id, int(pub_ver), Jsonb(ext_json)),
        ).fetchone()
        ext_res = (
            dict(ext_res_row["res"])
            if ext_res_row is not None and isinstance(ext_res_row["res"], Mapping)
            else {}
        )
        created_count += int(ext_res.get("created_count") or 0)
        existing_count += int(ext_res.get("existing_count") or 0)
        skipped_settled_count += int(ext_res.get("skipped_settled_count") or 0)
        created_delta_count += int(ext_res.get("created_delta_count") or 0)
        existing_delta_count += int(ext_res.get("existing_delta_count") or 0)

    return {
        "period_id": str(period_id),
        "published_version": int(pub_ver),
        "created_count": created_count,
        "existing_count": existing_count,
        "skipped_settled_count": skipped_settled_count,
        "created_delta_count": created_delta_count,
        "existing_delta_count": existing_delta_count,
        "skipped_auto_disabled": False,
    }


def record_overtime_comp_hours(
    conn: Conn,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    req_row: Mapping[str, Any],
    actor_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Auto-record work hours or settled-month delta when S35 overtime_comp is approved."""
    req_id = req_row["id"]
    staff_id = req_row["requester_staff_id"]
    target_date: date = req_row["target_date"]
    payload = req_row.get("payload") or {}
    delta_minutes = int(payload.get("delta_minutes") or 0)
    comp_mode = str(payload.get("comp_mode") or "overtime")

    if comp_mode == "comp_off":
        workload_minutes = 0
        performance_minutes = 0
    else:
        workload_minutes = delta_minutes
        performance_minutes = delta_minutes

    s_month = target_date.strftime("%Y-%m")
    lock_ward_settlement_month(conn, tenant_id, ward_id, s_month)
    if not is_month_settled(conn, tenant_id, ward_id, s_month):
        idem_key = f"adj:cr:{req_id}"
        res = conn.execute(
            """
            INSERT INTO work_hour_entry (
                id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
                caliber, source_kind, source_entity_id, source_version, idempotency_key,
                shift_code, workload_minutes, performance_minutes, is_night,
                night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight,
                note, created_by
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                'adjusted', 'approved_adjustment', %s, 1, %s,
                NULL, %s, %s, false,
                false, %s, true, false,
                %s, %s
            )
            ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
            RETURNING id
            """,
            (
                uuid7(),
                tenant_id,
                ward_id,
                staff_id,
                ward_id,
                target_date,
                s_month,
                str(req_id),
                idem_key,
                workload_minutes,
                performance_minutes,
                delta_minutes > 0 and comp_mode != "comp_off",
                f"加减班申请审批自动落账 ({comp_mode})",
                actor_user_id,
            ),
        ).fetchone()
        return {
            "action": "created_entry" if res is not None else "existing_entry",
            "settlement_month": s_month,
            "workload_minutes": workload_minutes,
        }

    # Month is settled -> route to settlement_delta_record in next unsettled month
    target_month = find_and_lock_next_unsettled_month(conn, tenant_id, ward_id, s_month)
    draft_claim = conn.execute(
        "SELECT id FROM night_allowance_claim "
        "WHERE tenant_id = %s AND ward_id = %s AND settlement_month = %s "
        "AND status IN ('draft', 'rejected') FOR UPDATE",
        (tenant_id, ward_id, target_month),
    ).fetchone()
    target_claim_id = draft_claim["id"] if draft_claim is not None else None
    init_status = "included_in_claim" if draft_claim is not None else "pending"
    correction_key = f"overtime_comp_late:{req_id}"
    res = conn.execute(
        """
        INSERT INTO settlement_delta_record (
            id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month,
            target_claim_id, original_record_id, original_record_kind, correction_key, delta_kind,
            delta_workload_minutes, delta_performance_minutes, delta_night_count,
            delta_amount_cents, reason, status, created_by
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, 'change_request', %s, 'work_hours',
            %s, %s, 0,
            0, %s, %s, %s
        )
        ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
        RETURNING id
        """,
        (
            uuid7(),
            tenant_id,
            ward_id,
            staff_id,
            ward_id,
            s_month,
            target_month,
            target_claim_id,
            req_id,
            correction_key,
            workload_minutes,
            performance_minutes,
            f"加减班申请({comp_mode})补审自动顺延差额",
            init_status,
            actor_user_id,
        ),
    ).fetchone()
    return {
        "action": "created_delta" if res is not None else "existing_delta",
        "original_month": s_month,
        "target_month": target_month,
        "workload_minutes": workload_minutes,
    }


def sync_oncall_handover_hours(conn: Conn, event_id: uuid.UUID) -> dict[str, Any]:
    """Invoke narrow SECURITY DEFINER function to sync an oncall handover event."""
    row = conn.execute("SELECT sync_oncall_handover_work_hours(%s) AS res", (event_id,)).fetchone()
    return dict(row["res"]) if row and isinstance(row["res"], Mapping) else {}


def sync_ward_month_oncall_hours(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    month: str,
) -> dict[str, Any]:
    _require_ward_write(principal, ward_id)
    m = validate_month(month)
    events = conn.execute(
        "SELECT id FROM oncall_event "
        "WHERE tenant_id = %s AND staff_ward_id = %s "
        "AND to_char(duty_date, 'YYYY-MM') = %s AND status = 'handed_over' "
        "ORDER BY duty_date, id",
        (principal.tenant_id, ward_id, m),
    ).fetchall()
    results = [sync_oncall_handover_hours(conn, ev["id"]) for ev in events]
    created_entries = sum(1 for r in results if r.get("action") == "created_entry")
    existing_entries = sum(1 for r in results if r.get("action") == "existing_entry")
    created_deltas = sum(1 for r in results if r.get("action") == "created_delta")
    existing_deltas = sum(1 for r in results if r.get("action") == "existing_delta")
    no_op_count = sum(1 for r in results if r.get("action") == "no_op")
    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.sync_oncall",
        "work_hour_entry",
        f"{ward_id}:{m}",
        {
            "month": m,
            "handed_over_events": len(events),
            "created_entries": created_entries,
            "created_deltas": created_deltas,
            "no_op_count": no_op_count,
        },
    )
    return {
        "ward_id": str(ward_id),
        "month": m,
        "handed_over_events": len(events),
        "created_entries": created_entries,
        "existing_entries": existing_entries,
        "created_deltas": created_deltas,
        "existing_deltas": existing_deltas,
        "no_op_count": no_op_count,
    }


def create_supplement_or_actual_entry(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID,
    work_date: date,
    caliber: str,
    source_kind: str,
    source_entity_id: str,
    workload_minutes: int,
    performance_minutes: int,
    shift_code: str | None = None,
    is_night: bool = False,
    night_allowance_eligible: bool = False,
    overtime_eligible: bool = False,
    perf_eligible: bool = True,
    is_cross_midnight: bool = False,
    note: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    _require_ward_write(principal, ward_id)
    if caliber == "adjusted" and source_kind != "manual_supplement":
        raise ApiError(422, "VALIDATION_FAILED", "adjusted 口径补录仅支持 manual_supplement")
    if caliber == "actual" and source_kind not in ("actual_attendance", "manual_supplement"):
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "actual 口径补录仅支持 actual_attendance 或 manual_supplement",
        )
    if caliber not in ("adjusted", "actual"):
        raise ApiError(422, "VALIDATION_FAILED", "补录口径仅支持 adjusted 或 actual")

    staff_row = conn.execute(
        "SELECT id, ward_id, code, name FROM staff "
        "WHERE tenant_id = %s AND ward_id = %s AND id = %s",
        (principal.tenant_id, ward_id, staff_id),
    ).fetchone()
    if staff_row is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到该病区人员")

    effective_rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, ward_id)
    cross_attr = str(effective_rules.get("cross_midnight_attribution") or "shift_start_date")
    attr_date = _attributed_work_date(work_date, is_cross_midnight, cross_attr)
    s_month = attr_date.strftime("%Y-%m")

    lock_ward_settlement_month(conn, principal.tenant_id, ward_id, s_month)
    if is_month_settled(conn, principal.tenant_id, ward_id, s_month):
        raise ApiError(
            409,
            "MONTH_ALREADY_SETTLED",
            f"自然月 {s_month} 已月结冻结，不可直接补录工时",
            "请通过已结算月份更正差额接口"
            "（POST /api/v1/hours-payroll/deltas/correction）入账至后续未结算月",
        )

    eff_perf_min = performance_minutes if perf_eligible else 0
    # P1-12 / R3-Fix 4: Align manual actual_attendance work_date with gate actual_attendance
    # and mark work_date_attributed=true so night dedup never guesses via adjacency.
    is_attributed = source_kind == "actual_attendance"
    stored_work_date = attr_date if is_attributed else work_date
    idem = (
        idempotency_key.strip()
        if idempotency_key and idempotency_key.strip()
        else f"{caliber}:{source_kind}:{source_entity_id}:{staff_id}:{work_date.isoformat()}"
    )

    row = conn.execute(
        """
        INSERT INTO work_hour_entry (
            id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
            caliber, source_kind, source_entity_id, source_version, idempotency_key,
            shift_code, workload_minutes, performance_minutes, is_night,
            night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight,
            work_date_attributed, note, created_by
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, 1, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s
        )
        ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
        RETURNING *
        """,
        (
            uuid7(),
            principal.tenant_id,
            ward_id,
            staff_id,
            ward_id,
            stored_work_date,
            s_month,
            caliber,
            source_kind,
            source_entity_id.strip(),
            idem,
            shift_code,
            workload_minutes,
            eff_perf_min,
            is_night,
            night_allowance_eligible,
            overtime_eligible,
            perf_eligible,
            is_cross_midnight,
            is_attributed,
            note.strip(),
            principal.user_id,
        ),
    ).fetchone()

    deduplicated = False
    if row is None:
        deduplicated = True
        row = conn.execute(
            "SELECT * FROM work_hour_entry "
            "WHERE tenant_id = %s AND ward_id = %s AND idempotency_key = %s",
            (principal.tenant_id, ward_id, idem),
        ).fetchone()
    assert row is not None
    enriched = dict(row)
    enriched["staff_code"] = staff_row["code"]
    enriched["staff_name"] = staff_row["name"]
    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.entry.supplement",
        "work_hour_entry",
        str(row["id"]),
        {
            "caliber": caliber,
            "source_kind": source_kind,
            "settlement_month": s_month,
            "deduplicated": deduplicated,
        },
    )
    out = _entry_out(enriched)
    out["deduplicated"] = deduplicated
    return out


def list_work_hour_entries(
    conn: Conn,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    month: str | None = None,
    caliber: str | None = None,
    source_kind: str | None = None,
    staff_id: uuid.UUID | None = None,
    include_superseded: bool = False,
) -> list[dict[str, Any]]:
    _require_ward_read(principal, ward_id)
    clauses = ["e.tenant_id = %s", "e.ward_id = %s"]
    params: list[Any] = [principal.tenant_id, ward_id]
    if month:
        clauses.append("e.settlement_month = %s")
        params.append(validate_month(month))
    if caliber:
        clauses.append("e.caliber = %s")
        params.append(caliber)
    if source_kind:
        clauses.append("e.source_kind = %s")
        params.append(source_kind)
    if staff_id is not None:
        clauses.append("e.staff_id = %s")
        params.append(staff_id)
    if not include_superseded:
        clauses.append("NOT e.is_superseded")

    rows = conn.execute(
        trusted(
            "SELECT e.*, s.code AS staff_code, s.name AS staff_name "
            "FROM work_hour_entry e "
            "JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY e.work_date ASC, s.code ASC, e.caliber ASC, e.created_at ASC"
        ),
        tuple(params),
    ).fetchall()
    return [_entry_out(r) for r in rows]


def reconcile_work_hours(
    conn: Conn,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    month: str,
) -> dict[str, Any]:
    """Dual-caliber (workload vs performance) across plan/adjusted/actual reconciliation."""
    _require_ward_read(principal, ward_id)
    m = validate_month(month)

    rows = conn.execute(
        """
        SELECT e.staff_id, s.code AS staff_code, s.name AS staff_name,
               e.caliber, e.workload_minutes, e.performance_minutes,
               e.night_allowance_eligible
          FROM work_hour_entry e
          JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id
         WHERE e.tenant_id = %s AND e.ward_id = %s
           AND e.settlement_month = %s AND NOT e.is_superseded
         ORDER BY s.code ASC, e.work_date ASC
        """,
        (principal.tenant_id, ward_id, m),
    ).fetchall()

    by_staff: dict[uuid.UUID, dict[str, Any]] = {}
    totals: dict[str, dict[str, int]] = {
        "plan": {"workload_minutes": 0, "performance_minutes": 0},
        "adjusted": {"workload_minutes": 0, "performance_minutes": 0},
        "actual": {"workload_minutes": 0, "performance_minutes": 0},
    }
    total_night = 0

    for r in rows:
        sid = r["staff_id"]
        rec = by_staff.setdefault(
            sid,
            {
                "staff_id": str(sid),
                "staff_code": str(r["staff_code"]),
                "staff_name": str(r["staff_name"]),
                "plan": {"workload_minutes": 0, "performance_minutes": 0},
                "adjusted": {"workload_minutes": 0, "performance_minutes": 0},
                "actual": {"workload_minutes": 0, "performance_minutes": 0},
                "night_count": 0,
                "entry_count": 0,
            },
        )
        cal = str(r["caliber"])
        wm = int(r["workload_minutes"])
        pm = int(r["performance_minutes"])
        rec[cal]["workload_minutes"] += wm
        rec[cal]["performance_minutes"] += pm
        rec["entry_count"] += 1
        totals[cal]["workload_minutes"] += wm
        totals[cal]["performance_minutes"] += pm
        if r["night_allowance_eligible"]:
            rec["night_count"] += 1
            total_night += 1

    def _diffs(bucket: Mapping[str, Mapping[str, int]]) -> dict[str, int]:
        pw, pp = bucket["plan"]["workload_minutes"], bucket["plan"]["performance_minutes"]
        aw, ap = bucket["adjusted"]["workload_minutes"], bucket["adjusted"]["performance_minutes"]
        tw, tp = bucket["actual"]["workload_minutes"], bucket["actual"]["performance_minutes"]
        return {
            "adjusted_minus_plan_workload": aw - pw,
            "adjusted_minus_plan_performance": ap - pp,
            "actual_minus_adjusted_workload": tw - aw,
            "actual_minus_adjusted_performance": tp - ap,
            "workload_minus_performance_plan": pw - pp,
            "workload_minus_performance_adjusted": aw - ap,
            "workload_minus_performance_actual": tw - tp,
        }

    items: list[dict[str, Any]] = []
    for rec in sorted(by_staff.values(), key=lambda x: x["staff_code"]):
        rec["diffs"] = _diffs(rec)
        items.append(rec)

    return {
        "ward_id": str(ward_id),
        "month": m,
        "settled": is_month_settled(conn, principal.tenant_id, ward_id, m),
        "totals": {
            "plan": totals["plan"],
            "adjusted": totals["adjusted"],
            "actual": totals["actual"],
            "night_count": total_night,
            "diffs": _diffs(totals),
        },
        "staff": items,
    }


# ---------------------------------------------------------------------------
# T3: Comp-leave balance ledger (accrue / redeem / expire / balances)
# ---------------------------------------------------------------------------


def _ledger_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "staff_id": str(row["staff_id"]),
        "staff_code": row.get("staff_code"),
        "staff_name": row.get("staff_name"),
        "settlement_month": str(row["settlement_month"]).strip(),
        "entry_type": str(row["entry_type"]),
        "comp_mode": str(row["comp_mode"]),
        "delta_minutes": int(row["delta_minutes"]),
        "delta_days": float(row["delta_days"]),
        "standard_day_minutes_snapshot": int(row["standard_day_minutes_snapshot"]),
        "source_work_hour_entry_id": (
            str(row["source_work_hour_entry_id"])
            if row.get("source_work_hour_entry_id") is not None
            else None
        ),
        "source_change_request_id": (
            str(row["source_change_request_id"])
            if row.get("source_change_request_id") is not None
            else None
        ),
        "expires_at": row["expires_at"].isoformat() if row.get("expires_at") is not None else None,
        "calc_trace": dict(row["calc_trace"] or {}),
        "note": str(row["note"] or ""),
        "created_at": row["created_at"].isoformat(),
    }


def _staff_comp_balance(conn: Conn, tenant_id: uuid.UUID, staff_id: uuid.UUID) -> int:
    row = conn.execute(
        "SELECT coalesce(sum(delta_minutes), 0) AS bal "
        "FROM comp_leave_ledger WHERE tenant_id = %s AND staff_id = %s",
        (tenant_id, staff_id),
    ).fetchone()
    return int(row["bal"]) if row else 0


def accrue_comp_leave(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID,
    settlement_month: str,
    excess_minutes: int,
    source_work_hour_entry_id: uuid.UUID | None = None,
    source_change_request_id: uuid.UUID | None = None,
    as_of_date: date | None = None,
    note: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    _require_ward_write(principal, ward_id)
    m = validate_month(settlement_month, "settlement_month")
    staff_row = conn.execute(
        "SELECT id, code, name FROM staff WHERE tenant_id = %s AND ward_id = %s AND id = %s",
        (principal.tenant_id, ward_id, staff_id),
    ).fetchone()
    if staff_row is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到该病区人员")

    rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, ward_id)
    std_day = int(rules["standard_day_minutes"])
    mode = str(rules["comp_mode"])
    calc = compute_comp_leave(
        mode=mode,
        params=rules.get("comp_mode_params"),
        excess_minutes=excess_minutes,
        standard_day_minutes=std_day,
        rounding_unit_minutes=int(rules["comp_rounding_unit_minutes"]),
        rounding_mode=str(rules["comp_rounding_mode"]),
    )

    if calc.granted_minutes <= 0:
        return {
            "accrued": False,
            "granted_minutes": 0,
            "granted_days": 0.0,
            "calc_trace": calc.calc_trace,
            "entry": None,
            "balance_minutes": _staff_comp_balance(conn, principal.tenant_id, staff_id),
        }

    expiry_days = rules.get("comp_expiry_days")
    base_day = as_of_date or date.fromisoformat(f"{m}-01")
    expires_at = base_day + timedelta(days=int(expiry_days)) if expiry_days is not None else None
    idem = (
        idempotency_key.strip()
        if idempotency_key and idempotency_key.strip()
        else f"accrue:{staff_id}:{m}:{source_work_hour_entry_id or uuid7()}"
    )

    _lock_staff_comp(conn, staff_id)
    row = conn.execute(
        """
        INSERT INTO comp_leave_ledger (
            id, tenant_id, ward_id, staff_id, staff_ward_id, settlement_month,
            entry_type, comp_mode, delta_minutes, remaining_minutes, delta_days,
            standard_day_minutes_snapshot, source_work_hour_entry_id,
            source_change_request_id, expires_at, calc_trace, idempotency_key,
            note, created_by
        ) VALUES (
            %s, %s, %s, %s, %s, %s,
            'accrual', %s, %s, %s, %s,
            %s, %s,
            %s, %s, %s, %s,
            %s, %s
        )
        ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
        RETURNING *
        """,
        (
            uuid7(),
            principal.tenant_id,
            ward_id,
            staff_id,
            ward_id,
            m,
            mode,
            calc.granted_minutes,
            calc.granted_minutes,
            calc.granted_days,
            std_day,
            source_work_hour_entry_id,
            source_change_request_id,
            expires_at,
            Jsonb(calc.calc_trace),
            idem,
            note.strip(),
            principal.user_id,
        ),
    ).fetchone()
    deduplicated = False
    if row is None:
        deduplicated = True
        row = conn.execute(
            "SELECT * FROM comp_leave_ledger "
            "WHERE tenant_id = %s AND ward_id = %s AND idempotency_key = %s",
            (principal.tenant_id, ward_id, idem),
        ).fetchone()
    assert row is not None
    enriched = dict(row)
    enriched["staff_code"] = staff_row["code"]
    enriched["staff_name"] = staff_row["name"]
    bal = _staff_comp_balance(conn, principal.tenant_id, staff_id)
    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.comp_leave.accrue",
        "comp_leave_ledger",
        str(row["id"]),
        {
            "settlement_month": m,
            "comp_mode": mode,
            "granted_minutes": calc.granted_minutes,
            "deduplicated": deduplicated,
        },
    )
    return {
        "accrued": True,
        "deduplicated": deduplicated,
        "granted_minutes": int(row["delta_minutes"]),
        "granted_days": float(row["delta_days"]),
        "calc_trace": dict(row["calc_trace"] or {}),
        "entry": _ledger_out(enriched),
        "balance_minutes": bal,
        "balance_days": float(minutes_to_days(bal, std_day)),
    }


def redeem_comp_leave(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID,
    settlement_month: str,
    redeem_minutes: int,
    source_work_hour_entry_id: uuid.UUID | None = None,
    source_change_request_id: uuid.UUID | None = None,
    note: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    _require_ward_write(principal, ward_id)
    m = validate_month(settlement_month, "settlement_month")
    if redeem_minutes <= 0:
        raise ApiError(422, "VALIDATION_FAILED", "核销分钟数必须大于 0")
    staff_row = conn.execute(
        "SELECT id, code, name FROM staff WHERE tenant_id = %s AND ward_id = %s AND id = %s",
        (principal.tenant_id, ward_id, staff_id),
    ).fetchone()
    if staff_row is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到该病区人员")

    rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, ward_id)
    std_day = int(rules["standard_day_minutes"])
    mode = str(rules["comp_mode"])
    idem = (
        idempotency_key.strip()
        if idempotency_key and idempotency_key.strip()
        else f"redeem:{staff_id}:{m}:{uuid7()}"
    )

    _lock_staff_comp(conn, staff_id)
    existing = conn.execute(
        "SELECT * FROM comp_leave_ledger "
        "WHERE tenant_id = %s AND ward_id = %s AND idempotency_key = %s",
        (principal.tenant_id, ward_id, idem),
    ).fetchone()
    if existing is not None:
        enriched = dict(existing)
        enriched["staff_code"] = staff_row["code"]
        enriched["staff_name"] = staff_row["name"]
        bal = _staff_comp_balance(conn, principal.tenant_id, staff_id)
        return {
            "deduplicated": True,
            "entry": _ledger_out(enriched),
            "balance_minutes": bal,
            "balance_days": float(minutes_to_days(bal, std_day)),
        }

    current_bal = _staff_comp_balance(conn, principal.tenant_id, staff_id)
    if current_bal < redeem_minutes:
        raise ApiError(
            409,
            "COMP_BALANCE_INSUFFICIENT",
            "可用调休余额不足，无法核销",
            f"当前可用 {current_bal} 分钟，申请核销 {redeem_minutes} 分钟",
        )

    # P1-15(b): Consume accrual batches FIFO using remaining_minutes (skipping already-expired 0s)
    accrual_batches = conn.execute(
        """
        SELECT id, remaining_minutes
          FROM comp_leave_ledger
         WHERE tenant_id = %s AND ward_id = %s AND staff_id = %s
           AND entry_type = 'accrual' AND coalesce(remaining_minutes, 0) > 0
         ORDER BY (expires_at IS NULL) ASC, expires_at ASC, created_at ASC, id ASC
         FOR UPDATE
        """,
        (principal.tenant_id, ward_id, staff_id),
    ).fetchall()
    rem_to_consume = redeem_minutes
    allocated_batches: list[dict[str, Any]] = []
    for batch in accrual_batches:
        if rem_to_consume <= 0:
            break
        avail = int(batch["remaining_minutes"])
        take = min(avail, rem_to_consume)
        conn.execute(
            "UPDATE comp_leave_ledger SET remaining_minutes = remaining_minutes - %s "
            "WHERE id = %s AND tenant_id = %s",
            (take, batch["id"], principal.tenant_id),
        )
        allocated_batches.append({"accrual_id": str(batch["id"]), "minutes": take})
        rem_to_consume -= take

    delta_min = -redeem_minutes
    delta_days = -minutes_to_days(redeem_minutes, std_day)
    row = conn.execute(
        """
        INSERT INTO comp_leave_ledger (
            id, tenant_id, ward_id, staff_id, staff_ward_id, settlement_month,
            entry_type, comp_mode, delta_minutes, remaining_minutes, delta_days,
            standard_day_minutes_snapshot, source_work_hour_entry_id,
            source_change_request_id, expires_at, calc_trace, idempotency_key,
            note, created_by
        ) VALUES (
            %s, %s, %s, %s, %s, %s,
            'redeem', %s, %s, NULL, %s,
            %s, %s,
            %s, NULL, %s, %s,
            %s, %s
        )
        RETURNING *
        """,
        (
            uuid7(),
            principal.tenant_id,
            ward_id,
            staff_id,
            ward_id,
            m,
            mode,
            delta_min,
            delta_days,
            std_day,
            source_work_hour_entry_id,
            source_change_request_id,
            Jsonb(
                {
                    "action": "redeem",
                    "balance_before": current_bal,
                    "allocated_accruals": allocated_batches,
                }
            ),
            idem,
            note.strip(),
            principal.user_id,
        ),
    ).fetchone()
    assert row is not None
    enriched = dict(row)
    enriched["staff_code"] = staff_row["code"]
    enriched["staff_name"] = staff_row["name"]
    new_bal = _staff_comp_balance(conn, principal.tenant_id, staff_id)
    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.comp_leave.redeem",
        "comp_leave_ledger",
        str(row["id"]),
        {"settlement_month": m, "redeem_minutes": redeem_minutes, "balance_after": new_bal},
    )
    return {
        "deduplicated": False,
        "entry": _ledger_out(enriched),
        "balance_minutes": new_bal,
        "balance_days": float(minutes_to_days(new_bal, std_day)),
    }


def expire_comp_leave(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    as_of_date: date,
    staff_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Idempotent FIFO expiry batch for accrued comp leave past ``as_of_date``."""
    _require_ward_write(principal, ward_id)
    rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, ward_id)
    std_day = int(rules["standard_day_minutes"])
    mode = str(rules["comp_mode"])

    clauses = ["tenant_id = %s", "ward_id = %s"]
    params: list[Any] = [principal.tenant_id, ward_id]
    if staff_id is not None:
        clauses.append("staff_id = %s")
        params.append(staff_id)

    staff_ids = [
        r["staff_id"]
        for r in conn.execute(
            trusted(
                f"SELECT DISTINCT staff_id FROM comp_leave_ledger WHERE {' AND '.join(clauses)} "
                "ORDER BY staff_id ASC"
            ),
            tuple(params),
        ).fetchall()
    ]

    expired_entries: list[dict[str, Any]] = []
    total_expired_minutes = 0
    s_month = as_of_date.strftime("%Y-%m")

    for sid in staff_ids:
        _lock_staff_comp(conn, sid)
        # P1-15(b): Expire strictly from per-batch remaining_minutes so expired batches are
        # zeroed out and never absorb later redemptions or double-expire new batches below zero.
        expirable_accruals = conn.execute(
            """
            SELECT *
              FROM comp_leave_ledger
             WHERE tenant_id = %s AND ward_id = %s AND staff_id = %s
               AND entry_type = 'accrual'
               AND expires_at IS NOT NULL
               AND expires_at <= %s
               AND coalesce(remaining_minutes, 0) > 0
             ORDER BY expires_at ASC, created_at ASC, id ASC
             FOR UPDATE
            """,
            (principal.tenant_id, ward_id, sid, as_of_date),
        ).fetchall()

        for acc in expirable_accruals:
            acc_min = int(acc["delta_minutes"])
            unconsumed = int(acc["remaining_minutes"])
            used = acc_min - unconsumed
            exp_date: date = acc["expires_at"]
            exp_key = f"expire:{acc['id']}"
            delta_min = -unconsumed
            delta_days = -minutes_to_days(unconsumed, int(acc["standard_day_minutes_snapshot"]))
            ins = conn.execute(
                """
                INSERT INTO comp_leave_ledger (
                    id, tenant_id, ward_id, staff_id, staff_ward_id, settlement_month,
                    entry_type, comp_mode, delta_minutes, remaining_minutes, delta_days,
                    standard_day_minutes_snapshot, source_work_hour_entry_id, expires_at,
                    calc_trace, idempotency_key, note, created_by
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    'expire', %s, %s, NULL, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s
                )
                ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
                RETURNING *
                """,
                (
                    uuid7(),
                    principal.tenant_id,
                    ward_id,
                    sid,
                    ward_id,
                    s_month,
                    mode,
                    delta_min,
                    delta_days,
                    std_day,
                    acc["source_work_hour_entry_id"],
                    exp_date,
                    Jsonb(
                        {
                            "expired_accrual_id": str(acc["id"]),
                            "expires_at": exp_date.isoformat(),
                            "as_of_date": as_of_date.isoformat(),
                            "original_minutes": acc_min,
                            "consumed_before_expiry": used,
                        }
                    ),
                    exp_key,
                    f"调休超期自动扣减（到期日 {exp_date.isoformat()}）",
                    principal.user_id,
                ),
            ).fetchone()
            conn.execute(
                "UPDATE comp_leave_ledger SET remaining_minutes = 0 "
                "WHERE id = %s AND tenant_id = %s",
                (acc["id"], principal.tenant_id),
            )
            if ins is not None:
                expired_entries.append(_ledger_out(ins))
                total_expired_minutes += unconsumed

    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.comp_leave.expire",
        "comp_leave_ledger",
        f"{ward_id}:{as_of_date.isoformat()}",
        {
            "as_of_date": as_of_date.isoformat(),
            "expired_count": len(expired_entries),
            "total_expired_minutes": total_expired_minutes,
        },
    )
    return {
        "ward_id": str(ward_id),
        "as_of_date": as_of_date.isoformat(),
        "expired_count": len(expired_entries),
        "total_expired_minutes": total_expired_minutes,
        "entries": expired_entries,
    }


def list_comp_leave_balances(
    conn: Conn,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    _require_ward_read(principal, ward_id)
    rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, ward_id)
    std_day = int(rules["standard_day_minutes"])

    clauses = ["l.tenant_id = %s", "l.ward_id = %s"]
    params: list[Any] = [principal.tenant_id, ward_id]
    if staff_id is not None:
        clauses.append("l.staff_id = %s")
        params.append(staff_id)

    rows = conn.execute(
        trusted(
            "SELECT l.*, s.code AS staff_code, s.name AS staff_name "
            "FROM comp_leave_ledger l "
            "JOIN staff s ON s.id = l.staff_id AND s.tenant_id = l.tenant_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY l.created_at DESC, l.id DESC"
        ),
        tuple(params),
    ).fetchall()

    by_staff: dict[uuid.UUID, dict[str, Any]] = {}
    for r in rows:
        sid = r["staff_id"]
        rec = by_staff.setdefault(
            sid,
            {
                "staff_id": str(sid),
                "staff_code": str(r["staff_code"]),
                "staff_name": str(r["staff_name"]),
                "balance_minutes": 0,
                "accrued_minutes": 0,
                "redeemed_minutes": 0,
                "expired_minutes": 0,
                "entries": [],
            },
        )
        dm = int(r["delta_minutes"])
        rec["balance_minutes"] += dm
        if r["entry_type"] == "accrual":
            rec["accrued_minutes"] += dm
        elif r["entry_type"] == "redeem":
            rec["redeemed_minutes"] += -dm
        elif r["entry_type"] == "expire":
            rec["expired_minutes"] += -dm
        rec["entries"].append(_ledger_out(r))

    balances = []
    for rec in sorted(by_staff.values(), key=lambda x: x["staff_code"]):
        rec["balance_days"] = float(minutes_to_days(rec["balance_minutes"], std_day))
        balances.append(rec)

    return {
        "ward_id": str(ward_id),
        "standard_day_minutes": std_day,
        "comp_mode": str(rules["comp_mode"]),
        "balances": balances,
    }


def my_hours_comp_summary(
    conn: Conn,
    principal: Principal,
    *,
    month: str | None = None,
) -> dict[str, Any]:
    """Strictly desensitized self-service summary for nurse (AC-06).

    NEVER returns performance_minutes, paid_minutes, unit_amount_cents, amount_cents,
    night allowance data, other staff data, phone, or labels.
    """
    if principal.staff_id is None:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前账号未绑定护士档案")

    eff_month = validate_month(month) if month else date.today().strftime("%Y-%m")
    entries = conn.execute(
        """
        SELECT id, work_date, settlement_month, caliber, source_kind, shift_code,
               workload_minutes, is_cross_midnight, note
          FROM work_hour_entry
         WHERE tenant_id = %s AND staff_id = %s
           AND settlement_month = %s AND NOT is_superseded
         ORDER BY work_date ASC, caliber ASC, created_at ASC
        """,
        (principal.tenant_id, principal.staff_id, eff_month),
    ).fetchall()

    by_caliber: dict[str, int] = {"plan": 0, "adjusted": 0, "actual": 0}
    safe_entries: list[dict[str, Any]] = []
    for e in entries:
        cal = str(e["caliber"])
        wm = int(e["workload_minutes"])
        by_caliber[cal] = by_caliber.get(cal, 0) + wm
        safe_entries.append(
            {
                "id": str(e["id"]),
                "work_date": e["work_date"].isoformat(),
                "settlement_month": str(e["settlement_month"]).strip(),
                "caliber": cal,
                "source_kind": str(e["source_kind"]),
                "shift_code": e["shift_code"],
                "workload_minutes": wm,
                "is_cross_midnight": bool(e["is_cross_midnight"]),
                "note": str(e["note"] or ""),
            }
        )

    ledger_rows = conn.execute(
        """
        SELECT id, settlement_month, entry_type, comp_mode, delta_minutes, delta_days,
               standard_day_minutes_snapshot, source_work_hour_entry_id, expires_at,
               note, created_at
          FROM comp_leave_ledger
         WHERE tenant_id = %s AND staff_id = %s
         ORDER BY created_at DESC, id DESC
         LIMIT 100
        """,
        (principal.tenant_id, principal.staff_id),
    ).fetchall()

    bal_row = conn.execute(
        "SELECT coalesce(sum(delta_minutes), 0) AS bal "
        "FROM comp_leave_ledger WHERE tenant_id = %s AND staff_id = %s",
        (principal.tenant_id, principal.staff_id),
    ).fetchone()
    bal_min = int(bal_row["bal"]) if bal_row else 0
    std_day = int(ledger_rows[0]["standard_day_minutes_snapshot"]) if ledger_rows else 480

    safe_ledger = [
        {
            "id": str(r["id"]),
            "settlement_month": str(r["settlement_month"]).strip(),
            "entry_type": str(r["entry_type"]),
            "comp_mode": str(r["comp_mode"]),
            "delta_minutes": int(r["delta_minutes"]),
            "delta_days": float(r["delta_days"]),
            "source_work_hour_entry_id": (
                str(r["source_work_hour_entry_id"])
                if r["source_work_hour_entry_id"] is not None
                else None
            ),
            "expires_at": r["expires_at"].isoformat() if r["expires_at"] is not None else None,
            "note": str(r["note"] or ""),
            "created_at": r["created_at"].isoformat(),
        }
        for r in ledger_rows
    ]

    return {
        "staff_id": str(principal.staff_id),
        "month": eff_month,
        "by_caliber": by_caliber,
        "total_workload_minutes": sum(by_caliber.values()),
        "entries": safe_entries,
        "comp_balance_minutes": bal_min,
        "comp_balance_days": float(minutes_to_days(bal_min, std_day)),
        "comp_ledger": safe_ledger,
    }


def reconcile_manual_actual_attendance_attribution(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    entry_id: uuid.UUID,
    work_date_attributed: bool,
    actor_user_id: uuid.UUID,
    reason: str = "",
) -> dict[str, Any]:
    """Auditably reconcile `work_hour_entry.work_date_attributed` for a flagged legacy manual
    cross-midnight `actual_attendance` row (R6-B P2-1).

    Never mutates settled months: acquires the ward+month advisory lock, verifies the settlement
    month is not settled, updates `work_date_attributed`, and records an immutable `audit_event`
    (`work_hour_entry.reconcile_attribution`) so `upgrade_preflight` clears the reconciliation
    warning permanently (including across future `VACUUM FREEZE`).
    """
    row = conn.execute(
        """
        SELECT id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
               source_kind, is_cross_midnight, is_superseded, work_date_attributed,
               idempotency_key, shift_code
          FROM work_hour_entry
         WHERE tenant_id = %s
           AND staff_ward_id = %s
           AND id = %s
        """,
        (tenant_id, ward_id, entry_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到待核对的工时记录")
    if (
        str(row["source_kind"]) != "actual_attendance"
        or not bool(row["is_cross_midnight"])
        or bool(row["is_superseded"])
    ):
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "仅支持对未替代的跨零点实际考勤记录进行归属日核对",
        )

    s_month = str(row["settlement_month"]).strip()
    lock_ward_settlement_month(conn, tenant_id, ward_id, s_month)
    if is_month_settled(conn, tenant_id, ward_id, s_month):
        raise ApiError(409, "MONTH_ALREADY_SETTLED", f"{s_month} 已月结冻结，禁止直接改写工时记录")

    prev_val = bool(row["work_date_attributed"])
    updated = conn.execute(
        """
        UPDATE work_hour_entry
           SET work_date_attributed = %s
         WHERE id = %s
           AND tenant_id = %s
        RETURNING id, work_date, settlement_month, work_date_attributed
        """,
        (work_date_attributed, entry_id, tenant_id),
    ).fetchone()
    assert updated is not None

    conn.execute(
        """
        INSERT INTO audit_event
            (id, tenant_id, ward_id, actor_user_id, action, target_type, target_id,
             detail, trace_id)
        VALUES (%s, %s, NULL, %s, 'work_hour_entry.reconcile_attribution',
                'work_hour_entry', %s, %s, %s)
        """,
        (
            uuid7(),
            tenant_id,
            actor_user_id,
            str(entry_id),
            Jsonb(
                {
                    "ward_id": str(ward_id),
                    "work_date": row["work_date"].isoformat(),
                    "settlement_month": s_month,
                    "shift_code": row["shift_code"],
                    "previous_work_date_attributed": prev_val,
                    "work_date_attributed": bool(updated["work_date_attributed"]),
                    "reason": reason.strip(),
                }
            ),
            f"reconcile:{entry_id}",
        ),
    )

    return {
        "entry_id": str(updated["id"]),
        "ward_id": str(ward_id),
        "work_date": updated["work_date"].isoformat(),
        "settlement_month": s_month,
        "previous_work_date_attributed": prev_val,
        "work_date_attributed": bool(updated["work_date_attributed"]),
    }
