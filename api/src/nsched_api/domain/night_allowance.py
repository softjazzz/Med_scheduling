"""S37 (4D): versioned night allowance standards, monthly ward claims, nursing_dept review,
month-end settlement freeze, and concurrency-safe deduplicated correction deltas.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

import psycopg
from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import Principal, TenantScope, WardScope, require_pc_channel
from nsched_api.db import Conn, trusted
from nsched_api.domain.config import effective_shift_segments, load_shift_types
from nsched_api.domain.hours_rules import resolve_effective_hours_rules
from nsched_api.domain.org import verify_scope_in_tenant
from nsched_api.domain.work_hours import (
    find_and_lock_next_unsettled_month,
    is_month_settled,
    lock_ward_settlement_month,
    validate_month,
)
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

StandardScopeLevel = Literal["tenant", "campus", "department"]
CLAIM_WRITE_ROLES = frozenset({"head_nurse", "dept_head_nurse", "nursing_dept"})
STAFF_LEVEL_LABELS = frozenset({"N0", "N1", "N2", "N3", "N4"})


def _has_any_write_grant(principal: Principal) -> bool:
    return bool(
        principal.write_ward_ids or principal.write_department_ids or principal.write_campus_ids
    )


def _require_not_nurse(principal: Principal, msg: str = "当前角色无权访问夜班费与薪酬数据") -> None:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", msg)


def _require_claim_read(principal: Principal, ward_id: uuid.UUID) -> None:
    _require_not_nurse(principal)
    if ward_id not in principal.read_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的访问权限")


def _require_claim_write(principal: Principal, ward_id: uuid.UUID) -> None:
    _require_not_nurse(principal)
    if principal.role not in CLAIM_WRITE_ROLES:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权提交夜班费申报或发起财务差额更正")
    if ward_id not in principal.write_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的写权限")


def _require_nursing_dept_review(
    request: Request, principal: Principal, ward_id: uuid.UUID
) -> None:
    require_pc_channel(request)
    _require_not_nurse(principal)
    if principal.role != "nursing_dept":
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可执行夜班费审核与月结冻结")
    if ward_id not in principal.write_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的护理部写权限")


def _standard_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "scope_level": str(row["scope_level"]),
        "scope_id": str(row["scope_id"]),
        "shift_code": str(row["shift_code"]),
        "staff_level": str(row["staff_level"]),
        "unit_amount_cents": int(row["unit_amount_cents"]),
        "summer_multiplier": float(row["summer_multiplier"]),
        "holiday_multiplier": float(row["holiday_multiplier"]),
        "effective_from": row["effective_from"].isoformat(),
        "effective_to": row["effective_to"].isoformat()
        if row["effective_to"] is not None
        else None,
        "active": bool(row["active"]),
        "version": int(row["version"]),
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }


def list_night_standards(
    conn: Conn,
    principal: Principal,
    *,
    scope_level: StandardScopeLevel | None = None,
    scope_id: uuid.UUID | None = None,
    shift_code: str | None = None,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    _require_not_nurse(principal)
    if scope_id is not None:
        if scope_level == "tenant" and scope_id != principal.tenant_id:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "禁止跨租户查询夜班费标准")
        if scope_level == "campus" and scope_id not in principal.read_campus_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标院区的访问权限")
        if scope_level == "department" and scope_id not in principal.read_department_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标大科的访问权限")

    clauses = ["tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if scope_level:
        clauses.append("scope_level = %s")
        params.append(scope_level)
    if scope_id is not None:
        clauses.append("scope_id = %s")
        params.append(scope_id)
    if shift_code:
        clauses.append("shift_code = %s")
        params.append(shift_code.strip())
    if active_only:
        clauses.append("active = true")

    rows = conn.execute(
        trusted(
            f"SELECT * FROM night_allowance_standard WHERE {' AND '.join(clauses)} "
            "ORDER BY scope_level, shift_code, staff_level, effective_from DESC"
        ),
        tuple(params),
    ).fetchall()
    return [_standard_out(r) for r in rows]


def _validate_standard_write_scope(
    conn: Conn, principal: Principal, scope_level: StandardScopeLevel, scope_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    _require_not_nurse(principal)
    if principal.role != "nursing_dept":
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可配置或修改夜班费标准")
    if scope_level == "tenant":
        if scope_id != principal.tenant_id:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "禁止跨租户配置夜班费标准")
        if not principal.has_tenant_write_scope:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "仅持有全院写权的护理部可配置全院夜班费标准")
        return None, None
    if scope_level == "campus":
        if scope_id not in principal.write_campus_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标院区的写权限")
        verify_scope_in_tenant(conn, principal.tenant_id, "campus", scope_id)
        return scope_id, None
    if scope_level == "department":
        if scope_id not in principal.write_department_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标大科的写权限")
        verify_scope_in_tenant(conn, principal.tenant_id, "department", scope_id)
        return None, scope_id
    raise ApiError(422, "VALIDATION_FAILED", f"不支持的层级：{scope_level}")


def create_night_standard(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    scope_level: StandardScopeLevel,
    scope_id: uuid.UUID,
    shift_code: str,
    staff_level: str,
    unit_amount_cents: int,
    summer_multiplier: Decimal,
    holiday_multiplier: Decimal,
    effective_from: date,
    effective_to: date | None,
) -> dict[str, Any]:
    require_pc_channel(request)
    campus_id, dept_id = _validate_standard_write_scope(conn, principal, scope_level, scope_id)
    if unit_amount_cents < 0:
        raise ApiError(422, "VALIDATION_FAILED", "夜班费单价不能为负数")
    if summer_multiplier <= 0 or holiday_multiplier <= 0:
        raise ApiError(422, "VALIDATION_FAILED", "系数必须大于 0")
    if effective_to is not None and effective_to < effective_from:
        raise ApiError(422, "VALIDATION_FAILED", "失效日期不能早于生效日期")

    std_id = uuid7()
    try:
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO night_allowance_standard (
                    id, tenant_id, scope_level, scope_id, campus_id, department_id,
                    shift_code, staff_level, unit_amount_cents, summer_multiplier,
                    holiday_multiplier, effective_from, effective_to, active, version,
                    created_by, updated_by
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, true, 1,
                    %s, %s
                )
                RETURNING *
                """,
                (
                    std_id,
                    principal.tenant_id,
                    scope_level,
                    scope_id,
                    campus_id,
                    dept_id,
                    shift_code.strip(),
                    staff_level.strip() or "*",
                    unit_amount_cents,
                    summer_multiplier,
                    holiday_multiplier,
                    effective_from,
                    effective_to,
                    principal.user_id,
                    principal.user_id,
                ),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "同层级、同班种、同职级在同生效日期已存在启用标准",
        ) from exc
    assert row is not None
    audit.record(
        conn,
        request,
        TenantScope(principal),
        "hours_payroll.night_standard.create",
        "night_allowance_standard",
        str(std_id),
        {
            "scope_level": scope_level,
            "shift_code": shift_code.strip(),
            "staff_level": staff_level.strip() or "*",
            "unit_amount_cents": unit_amount_cents,
        },
    )
    return _standard_out(row)


def update_night_standard(
    conn: Conn,
    request: Request,
    principal: Principal,
    standard_id: uuid.UUID,
    *,
    expected_version: int,
    unit_amount_cents: int | None = None,
    summer_multiplier: Decimal | None = None,
    holiday_multiplier: Decimal | None = None,
    effective_to: date | None = None,
    active: bool | None = None,
) -> dict[str, Any]:
    require_pc_channel(request)
    _require_not_nurse(principal)
    if principal.role != "nursing_dept":
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可修改夜班费标准")

    row = conn.execute(
        "SELECT * FROM night_allowance_standard WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (standard_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标夜班费标准")
    _validate_standard_write_scope(conn, principal, row["scope_level"], row["scope_id"])
    if int(row["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "夜班费标准已被他人修改，请刷新后重试",
            current_version=int(row["version"]),
        )

    new_amt = row["unit_amount_cents"] if unit_amount_cents is None else unit_amount_cents
    new_sum = row["summer_multiplier"] if summer_multiplier is None else summer_multiplier
    new_hol = row["holiday_multiplier"] if holiday_multiplier is None else holiday_multiplier
    new_to = row["effective_to"] if effective_to is None else effective_to
    new_act = row["active"] if active is None else active

    if new_amt < 0:
        raise ApiError(422, "VALIDATION_FAILED", "夜班费单价不能为负数")
    if new_sum <= 0 or new_hol <= 0:
        raise ApiError(422, "VALIDATION_FAILED", "系数必须大于 0")
    if new_to is not None and new_to < row["effective_from"]:
        raise ApiError(422, "VALIDATION_FAILED", "失效日期不能早于生效日期")

    updated = conn.execute(
        """
        UPDATE night_allowance_standard
           SET unit_amount_cents = %s,
               summer_multiplier = %s,
               holiday_multiplier = %s,
               effective_to = %s,
               active = %s,
               version = version + 1,
               updated_by = %s,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        RETURNING *
        """,
        (
            new_amt,
            new_sum,
            new_hol,
            new_to,
            new_act,
            principal.user_id,
            standard_id,
            principal.tenant_id,
        ),
    ).fetchone()
    assert updated is not None
    audit.record(
        conn,
        request,
        TenantScope(principal),
        "hours_payroll.night_standard.update",
        "night_allowance_standard",
        str(standard_id),
        {
            "version": int(updated["version"]),
            "unit_amount_cents": int(updated["unit_amount_cents"]),
        },
    )
    return _standard_out(updated)


def _ward_org_parents(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID
) -> tuple[uuid.UUID | None, set[uuid.UUID]]:
    row = conn.execute(
        """
        SELECT w.department_id, d.campus_id AS dept_campus_id
          FROM ward w
          LEFT JOIN department d ON d.id = w.department_id AND d.tenant_id = w.tenant_id
         WHERE w.id = %s AND w.tenant_id = %s
        """,
        (ward_id, tenant_id),
    ).fetchone()
    dept_id = row["department_id"] if row else None
    campuses: set[uuid.UUID] = set()
    if row and row["dept_campus_id"] is not None:
        campuses.add(row["dept_campus_id"])
    for sr in conn.execute(
        "SELECT site_id FROM ward_site WHERE tenant_id = %s AND ward_id = %s",
        (tenant_id, ward_id),
    ).fetchall():
        campuses.add(sr["site_id"])
    return dept_id, campuses


def _staff_level_from_labels(labels: Sequence[str] | None) -> str:
    for lbl in labels or ():
        up = str(lbl).strip().upper()
        if up in STAFF_LEVEL_LABELS:
            return up
    return "*"


def _resolve_standard_for_duty(
    standards: Sequence[Mapping[str, Any]],
    *,
    dept_id: uuid.UUID | None,
    campuses: set[uuid.UUID],
    tenant_id: uuid.UUID,
    shift_code: str,
    staff_level: str,
    duty_date: date,
) -> Mapping[str, Any] | None:
    """Resolve best matching active standard: department > campus > tenant; exact level > '*'."""
    scope_priority: list[tuple[str, uuid.UUID]] = []
    if dept_id is not None:
        scope_priority.append(("department", dept_id))
    for cid in sorted(campuses, key=str):
        scope_priority.append(("campus", cid))
    scope_priority.append(("tenant", tenant_id))

    for level_name, sid in scope_priority:
        for target_lvl in (staff_level, "*") if staff_level != "*" else ("*",):
            matches = [
                s
                for s in standards
                if s["active"]
                and s["scope_level"] == level_name
                and s["scope_id"] == sid
                and s["shift_code"] == shift_code
                and s["staff_level"] == target_lvl
                and s["effective_from"] <= duty_date
                and (s["effective_to"] is None or duty_date <= s["effective_to"])
            ]
            if matches:
                matches.sort(key=lambda s: (s["effective_from"], int(s["version"])), reverse=True)
                return matches[0]
    return None


def _is_summer_duty(shift_row: Mapping[str, Any] | None, duty_date: date, enabled: bool) -> bool:
    if not enabled or shift_row is None:
        return False
    ws = shift_row.get("winter_summer_schedule")
    summer = shift_row.get("summer_segments")
    if not isinstance(ws, Mapping) or not ws.get("enabled") or not summer:
        return False
    return effective_shift_segments(shift_row, duty_date) == list(summer)


def _claim_item_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "claim_id": str(row["claim_id"]),
        "settlement_month": str(row["settlement_month"]).strip(),
        "staff_id": str(row["staff_id"]),
        "staff_code": row.get("staff_code"),
        "staff_name": row.get("staff_name"),
        "duty_date": row["duty_date"].isoformat(),
        "shift_code": str(row["shift_code"]),
        "work_hour_entry_id": str(row["work_hour_entry_id"]),
        "standard_id": str(row["standard_id"]),
        "standard_version": int(row["standard_version"]),
        "unit_amount_cents": int(row["unit_amount_cents"]),
        "applied_multiplier": float(row["applied_multiplier"]),
        "amount_cents": int(row["amount_cents"]),
        "is_cross_midnight": bool(row["is_cross_midnight"]),
        "created_at": row["created_at"].isoformat(),
    }


def _delta_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "ward_name": row.get("ward_name"),
        "staff_id": str(row["staff_id"]),
        "staff_code": row.get("staff_code"),
        "staff_name": row.get("staff_name"),
        "original_month": str(row["original_month"]).strip(),
        "target_month": str(row["target_month"]).strip(),
        "target_claim_id": (
            str(row["target_claim_id"]) if row.get("target_claim_id") is not None else None
        ),
        "original_record_id": str(row["original_record_id"]),
        "original_record_kind": str(row["original_record_kind"]),
        "correction_key": str(row["correction_key"]),
        "delta_kind": str(row["delta_kind"]),
        "delta_workload_minutes": int(row["delta_workload_minutes"]),
        "delta_performance_minutes": int(row["delta_performance_minutes"]),
        "delta_night_count": int(row["delta_night_count"]),
        "delta_amount_cents": int(row["delta_amount_cents"]),
        "reason": str(row["reason"]),
        "status": str(row["status"]),
        "created_at": row["created_at"].isoformat(),
    }


def _claim_out(
    row: Mapping[str, Any],
    *,
    items: Sequence[Mapping[str, Any]] | None = None,
    deltas: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "ward_name": row.get("ward_name"),
        "settlement_month": str(row["settlement_month"]).strip(),
        "status": str(row["status"]),
        "total_night_count": int(row["total_night_count"]),
        "total_base_amount_cents": int(row["total_base_amount_cents"]),
        "total_delta_amount_cents": int(row["total_delta_amount_cents"]),
        "total_payable_amount_cents": int(row["total_payable_amount_cents"]),
        "standard_snapshot": dict(row["standard_snapshot"] or {}),
        "submitted_by": str(row["submitted_by"]) if row.get("submitted_by") else None,
        "submitted_at": row["submitted_at"].isoformat() if row.get("submitted_at") else None,
        "reviewed_by": str(row["reviewed_by"]) if row.get("reviewed_by") else None,
        "reviewed_at": row["reviewed_at"].isoformat() if row.get("reviewed_at") else None,
        "review_note": row.get("review_note"),
        "settled_by": str(row["settled_by"]) if row.get("settled_by") else None,
        "settled_at": row["settled_at"].isoformat() if row.get("settled_at") else None,
        "version": int(row["version"]),
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }
    if items is not None:
        out["items"] = [_claim_item_out(i) for i in items]
    if deltas is not None:
        out["deltas"] = [_delta_out(d) for d in deltas]
    return out


def _load_claim_detail(conn: Conn, tenant_id: uuid.UUID, claim_id: uuid.UUID) -> dict[str, Any]:
    claim = conn.execute(
        "SELECT c.*, w.name AS ward_name FROM night_allowance_claim c "
        "JOIN ward w ON w.id = c.ward_id AND w.tenant_id = c.tenant_id "
        "WHERE c.id = %s AND c.tenant_id = %s",
        (claim_id, tenant_id),
    ).fetchone()
    if claim is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标夜班费申报单")
    items = conn.execute(
        "SELECT i.*, s.code AS staff_code, s.name AS staff_name "
        "FROM night_allowance_claim_item i "
        "JOIN staff s ON s.id = i.staff_id AND s.tenant_id = i.tenant_id "
        "WHERE i.claim_id = %s AND i.tenant_id = %s "
        "ORDER BY i.duty_date ASC, s.code ASC, i.id ASC",
        (claim_id, tenant_id),
    ).fetchall()
    deltas = conn.execute(
        "SELECT d.*, s.code AS staff_code, s.name AS staff_name, w.name AS ward_name "
        "FROM settlement_delta_record d "
        "JOIN staff s ON s.id = d.staff_id AND s.tenant_id = d.tenant_id "
        "JOIN ward w ON w.id = d.ward_id AND w.tenant_id = d.tenant_id "
        "WHERE d.target_claim_id = %s AND d.tenant_id = %s "
        "ORDER BY d.original_month ASC, d.created_at ASC, d.id ASC",
        (claim_id, tenant_id),
    ).fetchall()
    return _claim_out(claim, items=items, deltas=deltas)


def list_night_claims(
    conn: Conn,
    principal: Principal,
    *,
    ward_id: uuid.UUID | None = None,
    settlement_month: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    _require_not_nurse(principal)
    if ward_id is not None:
        _require_claim_read(principal, ward_id)
    clauses = ["c.tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if ward_id is not None:
        clauses.append("c.ward_id = %s")
        params.append(ward_id)
    if settlement_month:
        clauses.append("c.settlement_month = %s")
        params.append(validate_month(settlement_month, "settlement_month"))
    if status:
        clauses.append("c.status = %s")
        params.append(status)

    rows = conn.execute(
        trusted(
            "SELECT c.*, w.name AS ward_name FROM night_allowance_claim c "
            "JOIN ward w ON w.id = c.ward_id AND w.tenant_id = c.tenant_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY c.settlement_month DESC, w.name ASC"
        ),
        tuple(params),
    ).fetchall()
    return [_claim_out(r) for r in rows]


def get_night_claim(conn: Conn, principal: Principal, claim_id: uuid.UUID) -> dict[str, Any]:
    _require_not_nurse(principal)
    return _load_claim_detail(conn, principal.tenant_id, claim_id)


CALIBER_SETTLEMENT_PRIORITY: dict[str, int] = {
    "actual": 3,
    "adjusted": 2,
    "plan": 1,
}
SOURCE_KIND_SETTLEMENT_PRIORITY: dict[str, int] = {
    "actual_attendance": 3,
    "oncall_actual": 2,
    "manual_supplement": 1,
    "approved_adjustment": 1,
    "published_plan": 0,
}


def _select_deduplicated_night_entries(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    settlement_month: str,
    cross_midnight_attribution: str,
) -> list[dict[str, Any]]:
    """Select eligible night work_hour_entry rows deduplicated per (staff_id, attributed_date).

    P1-12: Preserves all three calibers (plan/adjusted/actual) in ``work_hour_entry`` for
    reconciliation, while ensuring night allowance billing picks strictly ONE winning row
    per nurse per night duty (priority: actual > adjusted > plan).
    """
    raw_entries = conn.execute(
        """
        SELECT e.id, e.ward_id, e.staff_id, e.staff_ward_id, e.work_date, e.shift_code,
               e.is_cross_midnight, e.work_date_attributed, e.caliber, e.source_kind,
               e.idempotency_key, e.created_at, s.labels,
               EXISTS (
                   SELECT 1
                     FROM attendance_punch_record apr
                    WHERE apr.tenant_id = e.tenant_id
                      AND apr.work_hour_entry_id = e.id
               ) AS has_punch_record
          FROM work_hour_entry e
          JOIN staff s
            ON s.id = e.staff_id
           AND s.tenant_id = e.tenant_id
           AND s.ward_id = e.staff_ward_id
         WHERE e.tenant_id = %s AND e.staff_ward_id = %s
           AND e.settlement_month = %s
           AND NOT e.is_superseded
           AND e.night_allowance_eligible = true
         ORDER BY e.work_date ASC, e.staff_id ASC, e.id ASC
        """,
        (tenant_id, ward_id, settlement_month),
    ).fetchall()

    non_actual_cross_starts: dict[uuid.UUID, set[date]] = {}
    unattributed_actual_cross_dates: dict[uuid.UUID, set[date]] = {}
    for row in raw_entries:
        if not bool(row["is_cross_midnight"]):
            continue
        sk = str(row["source_kind"])
        if sk != "actual_attendance":
            non_actual_cross_starts.setdefault(row["staff_id"], set()).add(row["work_date"])
        else:
            idem_pre = str(row.get("idempotency_key") or "")
            explicit_attr = (
                bool(row.get("work_date_attributed"))
                or bool(row.get("has_punch_record"))
                or idem_pre.startswith("att:")
            )
            if not explicit_attr:
                unattributed_actual_cross_dates.setdefault(row["staff_id"], set()).add(
                    row["work_date"]
                )

    grouped: dict[tuple[uuid.UUID, date], list[dict[str, Any]]] = {}
    for row in raw_entries:
        wdate: date = row["work_date"]
        source_kind = str(row["source_kind"])
        idem = str(row.get("idempotency_key") or "")
        # R3-Fix 4 / R4-B P1-2: Explicit attribution-date marker eliminates fragile adjacency
        # guessing:
        # - Non-actual_attendance rows (published_plan, manual_supplement, etc.) store shift
        #   start date, so shift_end_date cross-midnight shifts advance by +1 day.
        # - actual_attendance rows with work_date_attributed=true (all post-0027 API manual rows
        #   regardless of default/custom idempotency_key, 0028-backfilled 0026/fede21b rows, plus
        #   gate/Excel punches) ALREADY store the authoritative attributed date and are NEVER
        #   shifted onto an adjacent night.
        # - Pre-0027 unflagged (work_date_attributed=false) manual actual_attendance rows:
        #   * Structural fallback if work_date falls in settlement_month and matches a non-actual
        #     cross-midnight shift at work_date - 1 (when either no non-actual starts on work_date
        #     or no unattributed actual occupies work_date - 1), or work_date + 1 leaves
        #     settlement_month -> treat as already attributed so it never double-shifts.
        #   * True pre-fede21b (0022/0025) rows stored shift start date and advance by +1 day
        #     under shift_end_date to deduplicate cleanly with published_plan.
        is_attributed = source_kind == "actual_attendance" and (
            bool(row.get("work_date_attributed"))
            or bool(row.get("has_punch_record"))
            or idem.startswith("att:")
        )
        if (
            not is_attributed
            and source_kind == "actual_attendance"
            and bool(row["is_cross_midnight"])
            and cross_midnight_attribution == "shift_end_date"
            and wdate.strftime("%Y-%m") == settlement_month
        ):
            starts = non_actual_cross_starts.get(row["staff_id"], set())
            actual_dates = unattributed_actual_cross_dates.get(row["staff_id"], set())
            prev_day = wdate - timedelta(days=1)
            if (prev_day in starts and (wdate not in starts or prev_day not in actual_dates)) or (
                wdate + timedelta(days=1)
            ).strftime("%Y-%m") != settlement_month:
                is_attributed = True
        if (
            bool(row["is_cross_midnight"])
            and cross_midnight_attribution == "shift_end_date"
            and not is_attributed
        ):
            dedup_date = wdate + timedelta(days=1)
        else:
            dedup_date = wdate
        grouped.setdefault((row["staff_id"], dedup_date), []).append(dict(row))

    winners: list[dict[str, Any]] = []
    for key in sorted(grouped, key=lambda k: (k[1], str(k[0]))):
        candidates = grouped[key]
        candidates.sort(
            key=lambda r: (
                CALIBER_SETTLEMENT_PRIORITY.get(str(r["caliber"]), 0),
                SOURCE_KIND_SETTLEMENT_PRIORITY.get(str(r["source_kind"]), 0),
                1 if r["ward_id"] == ward_id else 0,
                r["created_at"],
                str(r["id"]),
            ),
            reverse=True,
        )
        winner = dict(candidates[0])
        if not str(winner.get("shift_code") or "").strip():
            for fallback in candidates[1:]:
                fb_code = str(fallback.get("shift_code") or "").strip()
                if fb_code:
                    winner["shift_code"] = fb_code
                    break
        winners.append(winner)

    winners.sort(key=lambda r: (r["work_date"], str(r["staff_id"]), str(r["id"])))
    return winners


def generate_night_claim(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    settlement_month: str,
) -> dict[str, Any]:
    _require_claim_write(principal, ward_id)
    m = validate_month(settlement_month, "settlement_month")
    lock_ward_settlement_month(conn, principal.tenant_id, ward_id, m)

    existing = conn.execute(
        "SELECT * FROM night_allowance_claim "
        "WHERE tenant_id = %s AND ward_id = %s AND settlement_month = %s FOR UPDATE",
        (principal.tenant_id, ward_id, m),
    ).fetchone()
    if existing is not None:
        if existing["status"] == "settled":
            raise ApiError(409, "MONTH_ALREADY_SETTLED", f"{m} 已月结冻结，不可重新生成申报单")
        if existing["status"] in ("submitted", "approved"):
            raise ApiError(
                409,
                "CLAIM_INVALID_STATE_TRANSITION",
                "已提交或已审核的申报单不可重新生成，请先由护理部退回",
            )

    rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, ward_id)
    ws_enabled = bool(rules.get("winter_summer_enabled", True))
    cross_attr = str(rules.get("cross_midnight_attribution") or "shift_start_date")
    dept_id, campuses = _ward_org_parents(conn, principal.tenant_id, ward_id)
    shift_by_code = {
        str(s["code"]): s for s in load_shift_types(conn, ward_id, include_archived=True)
    }

    standards = conn.execute(
        "SELECT * FROM night_allowance_standard WHERE tenant_id = %s AND active = true",
        (principal.tenant_id,),
    ).fetchall()

    entries = _select_deduplicated_night_entries(
        conn,
        tenant_id=principal.tenant_id,
        ward_id=ward_id,
        settlement_month=m,
        cross_midnight_attribution=cross_attr,
    )

    computed_items: list[dict[str, Any]] = []
    std_snapshot: dict[str, dict[str, Any]] = {}
    total_base_cents = 0

    for e in entries:
        scode = str(e["shift_code"] or "")
        slevel = _staff_level_from_labels(e["labels"])
        std = _resolve_standard_for_duty(
            standards,
            dept_id=dept_id,
            campuses=campuses,
            tenant_id=principal.tenant_id,
            shift_code=scode,
            staff_level=slevel,
            duty_date=e["work_date"],
        )
        if std is None:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                f"班种 {scode}（职级 {slevel}，日期 {e['work_date'].isoformat()}）"
                "未配置生效夜班费标准",
            )
        st_row = shift_by_code.get(scode)
        mult = Decimal("1.00")
        if _is_summer_duty(st_row, e["work_date"], ws_enabled):
            mult *= Decimal(str(std["summer_multiplier"]))
        if st_row and "holiday" in (st_row.get("tags") or []):
            mult *= Decimal(str(std["holiday_multiplier"]))
        mult = mult.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        unit_cents = int(std["unit_amount_cents"])
        amt_cents = int((Decimal(unit_cents) * mult).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        total_base_cents += amt_cents
        std_snapshot[str(std["id"])] = {
            "scope_level": str(std["scope_level"]),
            "shift_code": str(std["shift_code"]),
            "staff_level": str(std["staff_level"]),
            "unit_amount_cents": unit_cents,
            "version": int(std["version"]),
        }
        computed_items.append(
            {
                "staff_id": e["staff_id"],
                "staff_ward_id": e["staff_ward_id"],
                "duty_date": e["work_date"],
                "shift_code": scode,
                "work_hour_entry_id": e["id"],
                "standard_id": std["id"],
                "standard_version": int(std["version"]),
                "unit_amount_cents": unit_cents,
                "applied_multiplier": mult,
                "amount_cents": amt_cents,
                "is_cross_midnight": bool(e["is_cross_midnight"]),
            }
        )

    deltas = conn.execute(
        "SELECT id, delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND target_month = %s "
        "AND status IN ('pending', 'included_in_claim') FOR UPDATE",
        (principal.tenant_id, ward_id, m),
    ).fetchall()
    total_delta_cents = sum(int(d["delta_amount_cents"]) for d in deltas)
    total_payable_cents = total_base_cents + total_delta_cents

    if existing is None:
        claim_id = uuid7()
        conn.execute(
            """
            INSERT INTO night_allowance_claim (
                id, tenant_id, ward_id, settlement_month, status,
                total_night_count, total_base_amount_cents, total_delta_amount_cents,
                total_payable_amount_cents, standard_snapshot, version, created_by
            ) VALUES (%s, %s, %s, %s, 'draft', %s, %s, %s, %s, %s, 1, %s)
            """,
            (
                claim_id,
                principal.tenant_id,
                ward_id,
                m,
                len(computed_items),
                total_base_cents,
                total_delta_cents,
                total_payable_cents,
                Jsonb(std_snapshot),
                principal.user_id,
            ),
        )
    else:
        claim_id = existing["id"]
        conn.execute(
            "DELETE FROM night_allowance_claim_item WHERE claim_id = %s AND tenant_id = %s",
            (claim_id, principal.tenant_id),
        )
        conn.execute(
            """
            UPDATE night_allowance_claim
               SET status = 'draft',
                   total_night_count = %s,
                   total_base_amount_cents = %s,
                   total_delta_amount_cents = %s,
                   total_payable_amount_cents = %s,
                   standard_snapshot = %s,
                   version = version + 1,
                   updated_at = now()
             WHERE id = %s AND tenant_id = %s
            """,
            (
                len(computed_items),
                total_base_cents,
                total_delta_cents,
                total_payable_cents,
                Jsonb(std_snapshot),
                claim_id,
                principal.tenant_id,
            ),
        )

    for item in computed_items:
        conn.execute(
            """
            INSERT INTO night_allowance_claim_item (
                id, tenant_id, ward_id, claim_id, settlement_month, staff_id, staff_ward_id,
                duty_date, shift_code, work_hour_entry_id, standard_id, standard_version,
                unit_amount_cents, applied_multiplier, amount_cents, is_cross_midnight
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                principal.tenant_id,
                ward_id,
                claim_id,
                m,
                item["staff_id"],
                item["staff_ward_id"],
                item["duty_date"],
                item["shift_code"],
                item["work_hour_entry_id"],
                item["standard_id"],
                item["standard_version"],
                item["unit_amount_cents"],
                item["applied_multiplier"],
                item["amount_cents"],
                item["is_cross_midnight"],
            ),
        )

    if deltas:
        conn.execute(
            "UPDATE settlement_delta_record "
            "SET target_claim_id = %s, status = 'included_in_claim' "
            "WHERE tenant_id = %s AND ward_id = %s AND target_month = %s "
            "AND status IN ('pending', 'included_in_claim')",
            (claim_id, principal.tenant_id, ward_id, m),
        )

    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.night_claim.generate",
        "night_allowance_claim",
        str(claim_id),
        {
            "settlement_month": m,
            "night_count": len(computed_items),
            "delta_count": len(deltas),
            "total_payable_amount_cents": total_payable_cents,
        },
    )
    return _load_claim_detail(conn, principal.tenant_id, claim_id)


def _notify_claim_submitter(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    claim_id: uuid.UUID,
    recipient_user_id: uuid.UUID | None,
    event_type: str,
    title: str,
    body: str,
    created_by: uuid.UUID,
) -> None:
    if recipient_user_id is None:
        return
    # Never send payroll notifications to nurse role
    user_row = conn.execute(
        "SELECT role FROM app_user WHERE id = %s AND tenant_id = %s",
        (recipient_user_id, tenant_id),
    ).fetchone()
    if user_row is None or user_row["role"] == "nurse":
        return
    conn.execute(
        """
        INSERT INTO bcc_notification (
            id, tenant_id, ward_id, recipient_user_id, event_type, ref_type, ref_id,
            title, body, payload, created_by
        ) VALUES (%s, %s, %s, %s, %s, 'night_allowance_claim', %s, %s, %s, %s, %s)
        """,
        (
            uuid7(),
            tenant_id,
            ward_id,
            recipient_user_id,
            event_type,
            str(claim_id),
            title,
            body,
            Jsonb({"claim_id": str(claim_id)}),
            created_by,
        ),
    )


def submit_night_claim(
    conn: Conn,
    request: Request,
    principal: Principal,
    claim_id: uuid.UUID,
    *,
    expected_version: int,
) -> dict[str, Any]:
    _require_not_nurse(principal)
    claim = conn.execute(
        "SELECT * FROM night_allowance_claim WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (claim_id, principal.tenant_id),
    ).fetchone()
    if claim is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标夜班费申报单")
    _require_claim_write(principal, claim["ward_id"])
    if claim["status"] == "settled":
        raise ApiError(409, "MONTH_ALREADY_SETTLED", "该月申报单已月结冻结")
    if claim["status"] not in ("draft", "rejected"):
        raise ApiError(409, "CLAIM_INVALID_STATE_TRANSITION", "仅草稿或已退回的申报单可提交审核")
    if int(claim["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "申报单版本已变化，请刷新后重试",
            current_version=int(claim["version"]),
        )

    conn.execute(
        """
        UPDATE night_allowance_claim
           SET status = 'submitted',
               submitted_by = %s,
               submitted_at = now(),
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        """,
        (principal.user_id, claim_id, principal.tenant_id),
    )
    audit.record(
        conn,
        request,
        WardScope(principal, claim["ward_id"]),
        "hours_payroll.night_claim.submit",
        "night_allowance_claim",
        str(claim_id),
        {"settlement_month": str(claim["settlement_month"]).strip()},
    )
    return _load_claim_detail(conn, principal.tenant_id, claim_id)


def approve_night_claim(
    conn: Conn,
    request: Request,
    principal: Principal,
    claim_id: uuid.UUID,
    *,
    expected_version: int,
    review_note: str | None = None,
) -> dict[str, Any]:
    require_pc_channel(request)
    _require_not_nurse(principal)
    claim = conn.execute(
        "SELECT * FROM night_allowance_claim WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (claim_id, principal.tenant_id),
    ).fetchone()
    if claim is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标夜班费申报单")
    _require_nursing_dept_review(request, principal, claim["ward_id"])
    if claim["status"] == "settled":
        raise ApiError(409, "MONTH_ALREADY_SETTLED", "该月申报单已月结冻结")
    if claim["status"] != "submitted":
        raise ApiError(409, "CLAIM_INVALID_STATE_TRANSITION", "仅已提交的申报单可执行审核通过")
    if int(claim["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "申报单版本已变化，请刷新后重试",
            current_version=int(claim["version"]),
        )

    conn.execute(
        """
        UPDATE night_allowance_claim
           SET status = 'approved',
               reviewed_by = %s,
               reviewed_at = now(),
               review_note = %s,
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        """,
        (principal.user_id, review_note, claim_id, principal.tenant_id),
    )
    m = str(claim["settlement_month"]).strip()
    _notify_claim_submitter(
        conn,
        tenant_id=principal.tenant_id,
        ward_id=claim["ward_id"],
        claim_id=claim_id,
        recipient_user_id=claim["submitted_by"],
        event_type="night_claim_approved",
        title=f"{m} 夜班费申报已审核通过",
        body=f"病区 {m} 夜班费申报单已由护理部审核通过，等待月结冻结。",
        created_by=principal.user_id,
    )
    audit.record(
        conn,
        request,
        WardScope(principal, claim["ward_id"]),
        "hours_payroll.night_claim.approve",
        "night_allowance_claim",
        str(claim_id),
        {"settlement_month": m},
    )
    return _load_claim_detail(conn, principal.tenant_id, claim_id)


def reject_night_claim(
    conn: Conn,
    request: Request,
    principal: Principal,
    claim_id: uuid.UUID,
    *,
    expected_version: int,
    review_note: str,
) -> dict[str, Any]:
    require_pc_channel(request)
    _require_not_nurse(principal)
    claim = conn.execute(
        "SELECT * FROM night_allowance_claim WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (claim_id, principal.tenant_id),
    ).fetchone()
    if claim is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标夜班费申报单")
    _require_nursing_dept_review(request, principal, claim["ward_id"])
    if claim["status"] == "settled":
        raise ApiError(409, "MONTH_ALREADY_SETTLED", "该月申报单已月结冻结，不可退回")
    if claim["status"] not in ("submitted", "approved"):
        raise ApiError(409, "CLAIM_INVALID_STATE_TRANSITION", "仅已提交或已审核的申报单可退回修改")
    if int(claim["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "申报单版本已变化，请刷新后重试",
            current_version=int(claim["version"]),
        )

    conn.execute(
        """
        UPDATE night_allowance_claim
           SET status = 'rejected',
               reviewed_by = %s,
               reviewed_at = now(),
               review_note = %s,
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        """,
        (principal.user_id, review_note.strip(), claim_id, principal.tenant_id),
    )
    m = str(claim["settlement_month"]).strip()
    _notify_claim_submitter(
        conn,
        tenant_id=principal.tenant_id,
        ward_id=claim["ward_id"],
        claim_id=claim_id,
        recipient_user_id=claim["submitted_by"],
        event_type="night_claim_rejected",
        title=f"{m} 夜班费申报已退回",
        body=f"病区 {m} 夜班费申报单被护理部退回，原因：{review_note.strip()}",
        created_by=principal.user_id,
    )
    audit.record(
        conn,
        request,
        WardScope(principal, claim["ward_id"]),
        "hours_payroll.night_claim.reject",
        "night_allowance_claim",
        str(claim_id),
        {"settlement_month": m},
    )
    return _load_claim_detail(conn, principal.tenant_id, claim_id)


def settle_night_claim(
    conn: Conn,
    request: Request,
    principal: Principal,
    claim_id: uuid.UUID,
    *,
    expected_version: int,
) -> dict[str, Any]:
    """Irreversible month-end freeze: STRICTLY lock ward+month, verify completeness,
    and settle deltas BEFORE settling the claim (P1-14)."""
    require_pc_channel(request)
    _require_not_nurse(principal)
    meta = conn.execute(
        "SELECT ward_id, settlement_month FROM night_allowance_claim "
        "WHERE id = %s AND tenant_id = %s",
        (claim_id, principal.tenant_id),
    ).fetchone()
    if meta is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标夜班费申报单")

    m = str(meta["settlement_month"]).strip()
    ward_id = meta["ward_id"]
    # Acquire unified ward+month advisory lock BEFORE any row locks (matches 0025 triggers)
    lock_ward_settlement_month(conn, principal.tenant_id, ward_id, m)

    claim = conn.execute(
        "SELECT * FROM night_allowance_claim WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (claim_id, principal.tenant_id),
    ).fetchone()
    if claim is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标夜班费申报单")
    _require_nursing_dept_review(request, principal, ward_id)
    if claim["status"] == "settled":
        raise ApiError(409, "MONTH_ALREADY_SETTLED", "该月申报单已完成月结冻结")
    if claim["status"] != "approved":
        raise ApiError(409, "CLAIM_INVALID_STATE_TRANSITION", "仅审核通过的申报单可执行月结冻结")
    if int(claim["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "申报单版本已变化，请刷新后重试",
            current_version=int(claim["version"]),
        )

    # P1-14(b): Reject silent close if any unattached/pending deltas exist for this ward+month
    unattached_deltas = conn.execute(
        """
        SELECT count(*) AS n
          FROM settlement_delta_record
         WHERE tenant_id = %s
           AND ward_id = %s
           AND target_month = %s
           AND status <> 'settled'
           AND (status = 'pending' OR target_claim_id IS NULL OR target_claim_id <> %s)
        """,
        (principal.tenant_id, ward_id, m, claim_id),
    ).fetchone()
    if unattached_deltas is not None and int(unattached_deltas["n"]) > 0:
        raise ApiError(
            409,
            "CLAIM_STALE_NEEDS_REGENERATE",
            "该结算月存在未纳入本申报单的待结算差额，不能直接月结",
            "请先退回申报单并重新生成以归集全部待结算差额后再月结",
        )

    # Verify attached delta amount matches claim header total_delta_amount_cents
    delta_sum_row = conn.execute(
        "SELECT coalesce(sum(delta_amount_cents), 0) AS s "
        "FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND target_claim_id = %s",
        (principal.tenant_id, ward_id, claim_id),
    ).fetchone()
    attached_delta_sum = int(delta_sum_row["s"]) if delta_sum_row else 0
    if attached_delta_sum != int(claim["total_delta_amount_cents"]):
        raise ApiError(
            409,
            "CLAIM_STALE_NEEDS_REGENERATE",
            "该结算月关联差额合计已变化，请退回并重新生成申报单后再月结",
        )

    # Verify effective deduplicated night work-hour entries match claim items
    rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, ward_id)
    cross_attr = str(rules.get("cross_midnight_attribution") or "shift_start_date")
    expected_entries = _select_deduplicated_night_entries(
        conn,
        tenant_id=principal.tenant_id,
        ward_id=ward_id,
        settlement_month=m,
        cross_midnight_attribution=cross_attr,
    )
    expected_ids = {e["id"] for e in expected_entries}
    claim_item_rows = conn.execute(
        "SELECT work_hour_entry_id FROM night_allowance_claim_item "
        "WHERE tenant_id = %s AND claim_id = %s",
        (principal.tenant_id, claim_id),
    ).fetchall()
    claimed_ids = {r["work_hour_entry_id"] for r in claim_item_rows}
    if expected_ids != claimed_ids:
        raise ApiError(
            409,
            "CLAIM_STALE_NEEDS_REGENERATE",
            "该结算月存在新增或变更的有效夜班工时记录，请退回并重新生成申报单后再月结",
        )

    # Step 1: Settle associated deltas FIRST (before claim becomes 'settled')
    conn.execute(
        "UPDATE settlement_delta_record SET status = 'settled' "
        "WHERE tenant_id = %s AND ward_id = %s AND target_claim_id = %s AND status <> 'settled'",
        (principal.tenant_id, ward_id, claim_id),
    )

    # Step 2: Transition claim to immutable 'settled' terminal state
    conn.execute(
        """
        UPDATE night_allowance_claim
           SET status = 'settled',
               settled_by = %s,
               settled_at = now(),
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        """,
        (principal.user_id, claim_id, principal.tenant_id),
    )

    _notify_claim_submitter(
        conn,
        tenant_id=principal.tenant_id,
        ward_id=ward_id,
        claim_id=claim_id,
        recipient_user_id=claim["submitted_by"],
        event_type="night_claim_settled",
        title=f"{m} 夜班费已完成月结冻结",
        body=f"病区 {m} 夜班费已完成月结冻结，后续更正将自动顺延至首个未结算自然月差额台账。",
        created_by=principal.user_id,
    )
    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.night_claim.settle",
        "night_allowance_claim",
        str(claim_id),
        {
            "settlement_month": m,
            "total_payable_amount_cents": int(claim["total_payable_amount_cents"]),
        },
    )
    return _load_claim_detail(conn, principal.tenant_id, claim_id)


# ---------------------------------------------------------------------------
# Settled-month correction delta (9-field comparison + SAVEPOINT concurrency)
# ---------------------------------------------------------------------------


def _delta_signature(data: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        str(data["staff_id"]),
        str(data["original_month"]).strip(),
        str(data["original_record_id"]),
        str(data["original_record_kind"]),
        str(data["delta_kind"]),
        int(data["delta_workload_minutes"]),
        int(data["delta_performance_minutes"]),
        int(data["delta_night_count"]),
        int(data["delta_amount_cents"]),
    )


def _fetch_delta_enriched(conn: Conn, tenant_id: uuid.UUID, delta_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        "SELECT d.*, s.code AS staff_code, s.name AS staff_name, w.name AS ward_name "
        "FROM settlement_delta_record d "
        "JOIN staff s ON s.id = d.staff_id AND s.tenant_id = d.tenant_id "
        "JOIN ward w ON w.id = d.ward_id AND w.tenant_id = d.tenant_id "
        "WHERE d.id = %s AND d.tenant_id = %s",
        (delta_id, tenant_id),
    ).fetchone()
    assert row is not None
    return _delta_out(row)


def _verify_original_record_exists(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID,
    original_month: str,
    original_record_kind: str,
    original_record_id: uuid.UUID,
) -> None:
    """P1-15(a): Verify original_record_id exists in its source table and belongs to the
    exact (tenant_id, ward_id, staff_id, original_month)."""
    found: dict[str, Any] | None = None
    if original_record_kind == "work_hour_entry":
        found = conn.execute(
            "SELECT 1 FROM work_hour_entry "
            "WHERE id = %s AND tenant_id = %s AND ward_id = %s "
            "AND staff_id = %s AND settlement_month = %s",
            (original_record_id, tenant_id, ward_id, staff_id, original_month),
        ).fetchone()
    elif original_record_kind in ("night_allowance_item", "night_allowance_claim_item"):
        found = conn.execute(
            "SELECT 1 FROM night_allowance_claim_item "
            "WHERE id = %s AND tenant_id = %s AND ward_id = %s "
            "AND staff_id = %s AND settlement_month = %s",
            (original_record_id, tenant_id, ward_id, staff_id, original_month),
        ).fetchone()
    elif original_record_kind == "oncall_event":
        found = conn.execute(
            "SELECT 1 FROM oncall_event "
            "WHERE id = %s AND tenant_id = %s "
            "AND (staff_ward_id = %s OR ward_id = %s) "
            "AND staff_id = %s AND to_char(duty_date, 'YYYY-MM') = %s",
            (original_record_id, tenant_id, ward_id, ward_id, staff_id, original_month),
        ).fetchone()
    elif original_record_kind == "change_request":
        found = conn.execute(
            "SELECT 1 FROM schedule_change_request "
            "WHERE id = %s AND tenant_id = %s AND ward_id = %s "
            "AND (requester_staff_id = %s OR target_staff_id = %s) "
            "AND to_char(target_date, 'YYYY-MM') = %s",
            (original_record_id, tenant_id, ward_id, staff_id, staff_id, original_month),
        ).fetchone()
    elif original_record_kind == "attendance_punch":
        found = conn.execute(
            "SELECT 1 FROM attendance_punch_record "
            "WHERE id = %s AND tenant_id = %s AND ward_id = %s "
            "AND staff_id = %s AND settlement_month = %s",
            (original_record_id, tenant_id, ward_id, staff_id, original_month),
        ).fetchone()

    if found is None:
        raise ApiError(
            422,
            "INVALID_ORIGINAL_RECORD",
            "原始凭据记录不存在，或与病区、人员、原始结算月不匹配",
            f"kind={original_record_kind}, id={original_record_id}, month={original_month}",
        )


def create_settled_month_correction(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID,
    original_month: str,
    original_record_id: uuid.UUID,
    original_record_kind: str,
    delta_kind: str,
    delta_workload_minutes: int = 0,
    delta_performance_minutes: int = 0,
    delta_night_count: int = 0,
    delta_amount_cents: int = 0,
    reason: str,
    correction_key: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Create a deduplicated correction delta for a settled month.

    Returns ``(body, status_code)`` where status_code is 201 on first creation or
    200 on exact 9-field idempotent retry; raises 409 DELTA_CORRECTION_CONFLICT
    if same correction_key carries any differing field among the 9 identity+delta fields.
    """
    _require_claim_write(principal, ward_id)
    orig_m = validate_month(original_month, "original_month")
    lock_ward_settlement_month(conn, principal.tenant_id, ward_id, orig_m)

    eff_key = (
        correction_key.strip()
        if correction_key and correction_key.strip()
        else f"{orig_m}:{original_record_kind}:{original_record_id}:{delta_kind}"
    )
    expected_sig = _delta_signature(
        {
            "staff_id": staff_id,
            "original_month": orig_m,
            "original_record_id": original_record_id,
            "original_record_kind": original_record_kind,
            "delta_kind": delta_kind,
            "delta_workload_minutes": delta_workload_minutes,
            "delta_performance_minutes": delta_performance_minutes,
            "delta_night_count": delta_night_count,
            "delta_amount_cents": delta_amount_cents,
        }
    )

    # Check existing correction_key BEFORE original-record validation so conflicting
    # retries on an existing correction_key always return 409 DELTA_CORRECTION_CONFLICT
    # rather than masking the conflict behind 422 INVALID_ORIGINAL_RECORD (P1-15).
    existing_delta = conn.execute(
        "SELECT * FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND correction_key = %s",
        (principal.tenant_id, ward_id, eff_key),
    ).fetchone()
    if existing_delta is not None:
        if _delta_signature(existing_delta) != expected_sig:
            raise ApiError(
                409,
                "DELTA_CORRECTION_CONFLICT",
                f"更正键 {eff_key} 已存在但差额字段或原始凭据标识不一致，拒绝重复提交",
            )
        return {
            "delta": _fetch_delta_enriched(conn, principal.tenant_id, existing_delta["id"]),
            "deduplicated": True,
        }, 200

    if not is_month_settled(conn, principal.tenant_id, ward_id, orig_m):
        raise ApiError(
            409,
            "CLAIM_INVALID_STATE_TRANSITION",
            f"原结算月 {orig_m} 尚未月结冻结，请直接在原月修订并重新生成申报单",
        )

    staff_row = conn.execute(
        "SELECT id FROM staff WHERE tenant_id = %s AND ward_id = %s AND id = %s",
        (principal.tenant_id, ward_id, staff_id),
    ).fetchone()
    if staff_row is None:
        raise ApiError(404, "HOURS_PAYROLL_NOT_FOUND", "未找到目标病区人员")

    _verify_original_record_exists(
        conn,
        tenant_id=principal.tenant_id,
        ward_id=ward_id,
        staff_id=staff_id,
        original_month=orig_m,
        original_record_kind=original_record_kind,
        original_record_id=original_record_id,
    )

    target_month = find_and_lock_next_unsettled_month(conn, principal.tenant_id, ward_id, orig_m)
    delta_id = uuid7()

    # Check if target_month already has a mutable draft/rejected claim to attach to
    draft_claim = conn.execute(
        "SELECT id, total_base_amount_cents FROM night_allowance_claim "
        "WHERE tenant_id = %s AND ward_id = %s AND settlement_month = %s "
        "AND status IN ('draft', 'rejected') FOR UPDATE",
        (principal.tenant_id, ward_id, target_month),
    ).fetchone()
    target_claim_id = draft_claim["id"] if draft_claim is not None else None
    init_status = "included_in_claim" if draft_claim is not None else "pending"

    try:
        with conn.transaction():
            inserted = conn.execute(
                """
                INSERT INTO settlement_delta_record (
                    id, tenant_id, ward_id, staff_id, staff_ward_id,
                    original_month, target_month, target_claim_id,
                    original_record_id, original_record_kind, correction_key,
                    delta_kind, delta_workload_minutes, delta_performance_minutes,
                    delta_night_count, delta_amount_cents, reason, status, created_by
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
                RETURNING id
                """,
                (
                    delta_id,
                    principal.tenant_id,
                    ward_id,
                    staff_id,
                    ward_id,
                    orig_m,
                    target_month,
                    target_claim_id,
                    original_record_id,
                    original_record_kind,
                    eff_key,
                    delta_kind,
                    delta_workload_minutes,
                    delta_performance_minutes,
                    delta_night_count,
                    delta_amount_cents,
                    reason.strip(),
                    init_status,
                    principal.user_id,
                ),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        existing = conn.execute(
            "SELECT * FROM settlement_delta_record "
            "WHERE tenant_id = %s AND ward_id = %s AND correction_key = %s",
            (principal.tenant_id, ward_id, eff_key),
        ).fetchone()
        if existing is None:
            raise
        if _delta_signature(existing) != expected_sig:
            raise ApiError(
                409,
                "DELTA_CORRECTION_CONFLICT",
                "同一更正幂等键已存在不同差额载荷，拒绝重复入账",
                f"correction_key={eff_key}",
            ) from exc
        return {
            "delta": _fetch_delta_enriched(conn, principal.tenant_id, existing["id"]),
            "deduplicated": True,
        }, 200

    assert inserted is not None

    # If attached to an existing draft/rejected claim in target_month, recompute totals
    if draft_claim is not None:
        sum_row = conn.execute(
            "SELECT coalesce(sum(delta_amount_cents), 0) AS s "
            "FROM settlement_delta_record "
            "WHERE tenant_id = %s AND target_claim_id = %s",
            (principal.tenant_id, target_claim_id),
        ).fetchone()
        new_delta_sum = int(sum_row["s"]) if sum_row else 0
        new_payable = int(draft_claim["total_base_amount_cents"]) + new_delta_sum
        conn.execute(
            """
            UPDATE night_allowance_claim
               SET total_delta_amount_cents = %s,
                   total_payable_amount_cents = %s,
                   version = version + 1,
                   updated_at = now()
             WHERE id = %s AND tenant_id = %s
            """,
            (new_delta_sum, new_payable, target_claim_id, principal.tenant_id),
        )

    audit.record(
        conn,
        request,
        WardScope(principal, ward_id),
        "hours_payroll.delta.create",
        "settlement_delta_record",
        str(delta_id),
        {
            "original_month": orig_m,
            "target_month": target_month,
            "original_record_kind": original_record_kind,
            "delta_kind": delta_kind,
            "delta_amount_cents": delta_amount_cents,
            "correction_key": eff_key,
        },
    )
    return {
        "delta": _fetch_delta_enriched(conn, principal.tenant_id, delta_id),
        "deduplicated": False,
    }, 201


def list_settlement_deltas(
    conn: Conn,
    principal: Principal,
    *,
    ward_id: uuid.UUID | None = None,
    target_month: str | None = None,
    original_month: str | None = None,
    delta_kind: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    _require_not_nurse(principal)
    if ward_id is not None:
        _require_claim_read(principal, ward_id)

    clauses = ["d.tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if ward_id is not None:
        clauses.append("d.ward_id = %s")
        params.append(ward_id)
    if target_month:
        clauses.append("d.target_month = %s")
        params.append(validate_month(target_month, "target_month"))
    if original_month:
        clauses.append("d.original_month = %s")
        params.append(validate_month(original_month, "original_month"))
    if delta_kind:
        clauses.append("d.delta_kind = %s")
        params.append(delta_kind)
    if status:
        clauses.append("d.status = %s")
        params.append(status)

    rows = conn.execute(
        trusted(
            "SELECT d.*, s.code AS staff_code, s.name AS staff_name, w.name AS ward_name "
            "FROM settlement_delta_record d "
            "JOIN staff s ON s.id = d.staff_id AND s.tenant_id = d.tenant_id "
            "JOIN ward w ON w.id = d.ward_id AND w.tenant_id = d.tenant_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY d.target_month DESC, d.original_month DESC, d.created_at DESC, d.id DESC"
        ),
        tuple(params),
    ).fetchall()
    return [_delta_out(r) for r in rows]
