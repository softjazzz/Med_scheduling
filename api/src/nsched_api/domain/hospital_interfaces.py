"""S38 (4E): Hospital interface contracts — HR master data sync, gate attendance punches
(with settled-month delta fallback), unified delivery batch ledger, and performance push/replay.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

import psycopg
from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import Principal, TenantScope, WardScope, require_pc_channel
from nsched_api.db import Conn, trusted
from nsched_api.domain.excel_safe import append_safe_row
from nsched_api.domain.hours_rules import resolve_effective_hours_rules
from nsched_api.domain.wards import bump_config_version
from nsched_api.domain.work_hours import (
    find_and_lock_next_unsettled_month,
    is_month_settled,
    lock_ward_settlement_month,
)
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

SHANGHAI_TZ = timezone(timedelta(hours=8))
VALID_STAFF_LEVELS = frozenset({"N0", "N1", "N2", "N3", "N4"})
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
STAFF_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
BATCH_VIEW_ROLES = frozenset({"nursing_dept", "dept_head_nurse", "head_nurse"})
EXCEL_WRITE_ROLES = frozenset({"nursing_dept", "dept_head_nurse", "head_nurse"})

ContractMode = Literal["synthetic_contract", "hospital_live"]


def canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _mask_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    if len(phone) == 11:
        return f"{phone[:3]}****{phone[-4:]}"
    return "***"


def extract_staff_level(labels: Sequence[str] | None) -> str | None:
    for lbl in labels or ():
        if lbl in VALID_STAFF_LEVELS:
            return str(lbl)
    return None


def _merge_level_into_labels(
    existing_labels: Sequence[str] | None,
    staff_level: str | None,
    explicit_labels: Sequence[str] | None = None,
) -> list[str]:
    base = list(explicit_labels) if explicit_labels is not None else list(existing_labels or ())
    if staff_level is not None:
        base = [x for x in base if x not in VALID_STAFF_LEVELS]
        if staff_level:
            base.insert(0, staff_level)
    seen: set[str] = set()
    out: list[str] = []
    for item in base:
        val = str(item).strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _desensitized_staff_snapshot(
    row: Mapping[str, Any], ward_code: str, *, archived: bool = False
) -> dict[str, Any]:
    emp_start = row.get("employment_start")
    emp_end = row.get("employment_end")
    return {
        "staff_id": str(row["id"]),
        "staff_code": str(row["code"]),
        "ward_id": str(row["ward_id"]),
        "ward_code": ward_code,
        "staff_level": extract_staff_level(row.get("labels")),
        "job_title": row.get("job_title"),
        "phone_masked": _mask_phone(row.get("phone")),
        "employment_start": emp_start.isoformat() if isinstance(emp_start, date) else emp_start,
        "employment_end": emp_end.isoformat() if isinstance(emp_end, date) else emp_end,
        "archived": archived,
    }


def _next_staff_code(conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID) -> str:
    rows = conn.execute(
        "SELECT code FROM staff WHERE tenant_id = %s AND ward_id = %s",
        (tenant_id, ward_id),
    ).fetchall()
    used = {str(r["code"]) for r in rows}
    max_num = 0
    for code in used:
        if code.startswith("S") and code[1:].isdigit():
            max_num = max(max_num, int(code[1:]))
    candidate_num = max_num + 1
    while f"S{candidate_num:03d}" in used:
        candidate_num += 1
    return f"S{candidate_num:03d}"


def _audit_scope(principal: Principal, ward_id: uuid.UUID | None = None) -> WardScope | TenantScope:
    if ward_id is not None:
        return WardScope(principal, ward_id)
    if principal.role in ("head_nurse", "scheduler_specialist"):
        wards = sorted(principal.write_ward_ids or principal.read_ward_ids)
        if wards:
            return WardScope(principal, wards[0])
    return TenantScope(principal)


def _has_any_write_grant(principal: Principal) -> bool:
    return bool(
        principal.write_ward_ids or principal.write_department_ids or principal.write_campus_ids
    )


def _require_nursing_dept_pc(request: Request, principal: Principal, action_label: str) -> None:
    require_pc_channel(request)
    if principal.role != "nursing_dept":
        raise ApiError(403, "ROLE_FORBIDDEN", f"仅护理部可执行{action_label}")
    if not (principal.has_tenant_write_scope or _has_any_write_grant(principal)):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前账号没有有效的组织写权限")


def _resolve_inbound_batch_scope(
    principal: Principal, forced_ward_id: uuid.UUID | None
) -> tuple[str, uuid.UUID, uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    """Bind inbound HR/attendance batches to the caller's exact trusted authority scope (P1-06)."""
    if forced_ward_id is not None:
        return "ward", forced_ward_id, None, None, forced_ward_id
    if principal.has_tenant_write_scope:
        return "tenant", principal.tenant_id, None, None, None
    if len(principal.write_campus_ids) == 1:
        cid = next(iter(principal.write_campus_ids))
        return "campus", cid, cid, None, None
    if len(principal.write_department_ids) == 1 and not principal.write_campus_ids:
        did = next(iter(principal.write_department_ids))
        return "department", did, None, did, None
    if (
        len(principal.write_ward_ids) == 1
        and not principal.write_campus_ids
        and not principal.write_department_ids
    ):
        wid = next(iter(principal.write_ward_ids))
        return "ward", wid, None, None, wid
    raise ApiError(
        403,
        "ORG_SCOPE_FORBIDDEN",
        "当前护理部账号缺少全院写权或单一院区/大科写权，无法发起批量接口同步",
    )


def _batch_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "batch_id": str(row["id"]),
        "interface_kind": str(row["interface_kind"]),
        "direction": str(row["direction"]),
        "contract_mode": str(row["contract_mode"]),
        "delivery_id": str(row["delivery_id"]),
        "payload_sha256": str(row["payload_sha256"]),
        "scope_level": str(row["scope_level"]),
        "scope_id": str(row["scope_id"]),
        "status": str(row["status"]),
        "total_records": int(row["total_records"]),
        "accepted_records": int(row["accepted_records"]),
        "deduplicated_records": int(row["deduplicated_records"]),
        "delta_routed_records": int(row["delta_routed_records"]),
        "rejected_records": int(row["rejected_records"]),
        "replayed_from_batch_id": (
            str(row["replayed_from_batch_id"])
            if row.get("replayed_from_batch_id") is not None
            else None
        ),
        "summary": dict(row.get("summary_json") or {}),
        "created_at": row["created_at"].isoformat(),
    }


def _hr_record_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "row_no": int(row["row_no"]),
        "external_emp_no": str(row["external_emp_no"]),
        "staff_code": row.get("staff_code"),
        "target_ward_id": str(row["target_ward_id"]) if row.get("target_ward_id") else None,
        "target_ward_code": str(row["target_ward_code"]),
        "staff_id": str(row["staff_id"]) if row.get("staff_id") else None,
        "action": str(row["action"]),
        "changed_fields": list(row.get("changed_fields") or []),
        "before_snapshot": dict(row.get("before_snapshot") or {}),
        "after_snapshot": dict(row.get("after_snapshot") or {}),
        "reject_code": row.get("reject_code"),
        "reject_reason": row.get("reject_reason"),
    }


def _punch_record_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "external_punch_id": str(row["external_punch_id"]),
        "source_channel": str(row["source_channel"]),
        "external_emp_no": row.get("external_emp_no"),
        "staff_code": row.get("staff_code"),
        "staff_id": str(row["staff_id"]) if row.get("staff_id") else None,
        "ward_id": str(row["ward_id"]) if row.get("ward_id") else None,
        "gate_device_id": str(row.get("gate_device_id") or ""),
        "punch_type": str(row["punch_type"]),
        "shift_code": row.get("shift_code"),
        "clock_in_at": row["clock_in_at"].isoformat(),
        "clock_out_at": row["clock_out_at"].isoformat(),
        "worked_minutes": int(row["worked_minutes"]),
        "is_cross_midnight": bool(row["is_cross_midnight"]),
        "attributed_work_date": row["attributed_work_date"].isoformat(),
        "settlement_month": str(row["settlement_month"]).strip(),
        "routing_mode": str(row["routing_mode"]),
        "work_hour_entry_id": (
            str(row["work_hour_entry_id"]) if row.get("work_hour_entry_id") else None
        ),
        "settlement_delta_id": (
            str(row["settlement_delta_id"]) if row.get("settlement_delta_id") else None
        ),
        "reject_code": row.get("reject_code"),
        "reject_reason": row.get("reject_reason"),
    }


def _claim_or_dedup_delivery_batch(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    interface_kind: str,
    direction: str,
    contract_mode: str,
    delivery_id: str,
    payload_sha256: str,
    scope_level: str,
    scope_id: uuid.UUID,
    campus_id: uuid.UUID | None,
    department_id: uuid.UUID | None,
    ward_id: uuid.UUID | None,
    status: str,
    created_by: uuid.UUID,
    replayed_from_batch_id: uuid.UUID | None = None,
) -> tuple[dict[str, Any], bool]:
    """Insert a delivery batch inside a SAVEPOINT; on duplicate delivery_id check payload hash."""
    batch_id = uuid7()
    try:
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO integration_delivery_batch (
                    id, tenant_id, interface_kind, direction, contract_mode, delivery_id,
                    payload_sha256, scope_level, scope_id, campus_id, department_id, ward_id,
                    status, replayed_from_batch_id, created_by
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    batch_id,
                    tenant_id,
                    interface_kind,
                    direction,
                    contract_mode,
                    delivery_id,
                    payload_sha256,
                    scope_level,
                    scope_id,
                    campus_id,
                    department_id,
                    ward_id,
                    status,
                    replayed_from_batch_id,
                    created_by,
                ),
            ).fetchone()
            assert row is not None
            return dict(row), False
    except psycopg.errors.UniqueViolation:
        existing = conn.execute(
            "SELECT * FROM integration_delivery_batch "
            "WHERE tenant_id = %s AND interface_kind = %s AND delivery_id = %s",
            (tenant_id, interface_kind, delivery_id),
        ).fetchone()
        if existing is None:
            raise ApiError(
                409,
                "INTEGRATION_IDEMPOTENCY_CONFLICT",
                "投递批次键冲突，且原批次不在当前权限范围内",
            ) from None
        if str(existing["payload_sha256"]) != payload_sha256:
            raise ApiError(
                409,
                "INTEGRATION_IDEMPOTENCY_CONFLICT",
                f"投递批次键 {delivery_id} 已存在但载荷不一致，拒绝重复写入",
            ) from None
        return dict(existing), True


# ---------------------------------------------------------------------------
# Delivery batch queries
# ---------------------------------------------------------------------------


def list_delivery_batches(
    conn: Conn,
    principal: Principal,
    *,
    interface_kind: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    if principal.role not in BATCH_VIEW_ROLES:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权查看院内接口投递台账")
    clauses = ["tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if interface_kind:
        clauses.append("interface_kind = %s")
        params.append(interface_kind)
    if status:
        clauses.append("status = %s")
        params.append(status)
    params.append(min(max(limit, 1), 200))
    rows = conn.execute(
        trusted(
            f"SELECT * FROM integration_delivery_batch WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC LIMIT %s"
        ),
        tuple(params),
    ).fetchall()
    return [_batch_out(r) for r in rows]


def get_delivery_batch_detail(
    conn: Conn, principal: Principal, batch_id: uuid.UUID
) -> dict[str, Any]:
    if principal.role not in BATCH_VIEW_ROLES:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权查看院内接口投递批次详情")
    batch = conn.execute(
        "SELECT * FROM integration_delivery_batch WHERE tenant_id = %s AND id = %s",
        (principal.tenant_id, batch_id),
    ).fetchone()
    if batch is None:
        raise ApiError(404, "INTEGRATION_BATCH_NOT_FOUND", "未找到指定的院内接口投递批次")
    out = _batch_out(batch)
    kind = str(batch["interface_kind"])
    hr_rows = conn.execute(
        "SELECT * FROM hr_sync_record WHERE tenant_id = %s AND batch_id = %s ORDER BY row_no",
        (principal.tenant_id, batch_id),
    ).fetchall()
    punch_rows = conn.execute(
        "SELECT * FROM attendance_punch_record WHERE tenant_id = %s AND batch_id = %s "
        "ORDER BY created_at, id",
        (principal.tenant_id, batch_id),
    ).fetchall()
    if hr_rows:
        out["records"] = [_hr_record_out(r) for r in hr_rows]
    elif punch_rows:
        out["records"] = [_punch_record_out(r) for r in punch_rows]
    elif kind == "performance_push":
        pb = conn.execute(
            "SELECT id, batch_key, settlement_month, caliber, push_mode, status, item_count, "
            "skipped_already_pushed_count, replay_count FROM performance_push_batch "
            "WHERE tenant_id = %s AND delivery_batch_id = %s",
            (principal.tenant_id, batch_id),
        ).fetchone()
        out["records"] = [dict(pb)] if pb is not None else []
    else:
        out["records"] = []
    return out


# ---------------------------------------------------------------------------
# HR Master Data Sync (T2 / AC-02)
# ---------------------------------------------------------------------------


def sync_hr_master(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    delivery_id: str,
    records: Sequence[Mapping[str, Any]],
    contract_mode: ContractMode = "synthetic_contract",
    dry_run: bool = False,
    atomic: bool = True,
    allow_cross_ward_transfer: bool = False,
    interface_kind: str = "hr_master_sync",
    direction: str = "inbound",
    forced_ward_id: uuid.UUID | None = None,
    allow_ward_managers: bool = False,
) -> dict[str, Any]:
    if not dry_run:
        require_pc_channel(request)
    if allow_ward_managers:
        if principal.role not in EXCEL_WRITE_ROLES:
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权执行临时人员异动补录")
        if forced_ward_id is None or forced_ward_id not in principal.write_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的写权限")
    else:
        _require_nursing_dept_pc(request, principal, "HR 主数据同步")

    if not records:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "HR 同步记录不能为空",
            errors=[{"path": "records", "message": "至少需要 1 条记录"}],
        )

    canonical_records = [
        {
            "external_emp_no": str(r["external_emp_no"]).strip(),
            "staff_code": (
                str(r["staff_code"]).strip() if r.get("staff_code") not in (None, "") else None
            ),
            "name": str(r["name"]).strip(),
            "ward_code": str(r["ward_code"]).strip(),
            "staff_level": (
                str(r["staff_level"]).strip() if r.get("staff_level") not in (None, "") else None
            ),
            "job_title": (
                str(r["job_title"]).strip() if r.get("job_title") not in (None, "") else None
            ),
            "phone": str(r["phone"]).strip() if r.get("phone") not in (None, "") else None,
            "employment_start": (
                r["employment_start"].isoformat()
                if isinstance(r.get("employment_start"), date)
                else r.get("employment_start")
            ),
            "employment_end": (
                r["employment_end"].isoformat()
                if isinstance(r.get("employment_end"), date)
                else r.get("employment_end")
            ),
            "labels": list(r["labels"]) if r.get("labels") is not None else None,
        }
        for r in records
    ]
    payload_sha = canonical_sha256(
        {
            "contract_mode": contract_mode,
            "allow_cross_ward_transfer": allow_cross_ward_transfer,
            "records": canonical_records,
        }
    )

    scope_level, scope_id, batch_campus_id, batch_dept_id, batch_ward_id = (
        _resolve_inbound_batch_scope(principal, forced_ward_id)
    )

    # Check idempotency before mutation (when not dry_run)
    batch_row: dict[str, Any] | None = None
    if not dry_run:
        batch_row, deduplicated = _claim_or_dedup_delivery_batch(
            conn,
            tenant_id=principal.tenant_id,
            interface_kind=interface_kind,
            direction=direction,
            contract_mode=contract_mode,
            delivery_id=delivery_id,
            payload_sha256=payload_sha,
            scope_level=scope_level,
            scope_id=scope_id,
            campus_id=batch_campus_id,
            department_id=batch_dept_id,
            ward_id=batch_ward_id,
            status="completed",
            created_by=principal.user_id,
        )
        if deduplicated:
            existing_recs = conn.execute(
                "SELECT * FROM hr_sync_record WHERE tenant_id = %s AND batch_id = %s "
                "ORDER BY row_no",
                (principal.tenant_id, batch_row["id"]),
            ).fetchall()
            out = _batch_out(batch_row)
            out["deduplicated"] = True
            out["records"] = [_hr_record_out(r) for r in existing_recs]
            return out

    # Load ward map in tenant (accessible wards via RLS)
    ward_rows = conn.execute(
        "SELECT id, code FROM ward WHERE tenant_id = %s",
        (principal.tenant_id,),
    ).fetchall()
    ward_by_code = {str(w["code"]): w["id"] for w in ward_rows}
    ward_code_by_id = {w["id"]: str(w["code"]) for w in ward_rows}

    # Load active staff in accessible wards
    staff_rows = conn.execute(
        "SELECT id, ward_id, code, employee_no, name, labels, pools, sites, "
        "job_title, phone, employment_start, employment_end, target_minutes, "
        "long_absences, mentor_qualified "
        "FROM staff WHERE tenant_id = %s AND archived_at IS NULL",
        (principal.tenant_id,),
    ).fetchall()
    staff_by_emp_all: dict[str, list[dict[str, Any]]] = {}
    staff_by_ward_code: dict[tuple[uuid.UUID, str], dict[str, Any]] = {}
    staff_by_code_all: dict[str, list[dict[str, Any]]] = {}
    for sr in staff_rows:
        d = dict(sr)
        norm_emp = str(d.get("employee_no") or "").strip()
        if norm_emp:
            staff_by_emp_all.setdefault(norm_emp, []).append(d)
        staff_by_ward_code[(d["ward_id"], str(d["code"]))] = d
        staff_by_code_all.setdefault(str(d["code"]), []).append(d)

    seen_emp_nos: set[str] = set()
    planned: list[dict[str, Any]] = []
    validation_errors: list[dict[str, Any]] = []
    conflict_error: ApiError | None = None
    forbidden_error: ApiError | None = None

    for idx, rec in enumerate(canonical_records, start=1):
        emp_no = rec["external_emp_no"]
        staff_code = rec["staff_code"]
        ward_code = rec["ward_code"]
        level = rec["staff_level"]
        phone = rec["phone"]
        emp_start = (
            date.fromisoformat(rec["employment_start"])
            if isinstance(rec["employment_start"], str)
            else None
        )
        emp_end = (
            date.fromisoformat(rec["employment_end"])
            if isinstance(rec["employment_end"], str)
            else None
        )

        row_reject_code: str | None = None
        row_reject_reason: str | None = None
        target_ward_id = ward_by_code.get(ward_code)

        if not emp_no or len(emp_no) > 32:
            row_reject_code, row_reject_reason = "VALIDATION_FAILED", "工号不能为空且不超过 32 字符"
        elif emp_no in seen_emp_nos:
            row_reject_code, row_reject_reason = (
                "VALIDATION_FAILED",
                f"同一批次内工号 {emp_no} 重复",
            )
        elif not rec["name"] or len(rec["name"]) > 32:
            row_reject_code, row_reject_reason = "VALIDATION_FAILED", "姓名不能为空且不超过 32 字符"
        elif staff_code and not STAFF_CODE_RE.match(staff_code):
            row_reject_code, row_reject_reason = "VALIDATION_FAILED", f"非法人员代号：{staff_code}"
        elif target_ward_id is None:
            row_reject_code, row_reject_reason = (
                "VALIDATION_FAILED",
                f"未知病区编码：{ward_code}",
            )
        elif forced_ward_id is not None and target_ward_id != forced_ward_id:
            row_reject_code, row_reject_reason = (
                "ORG_SCOPE_FORBIDDEN",
                f"病区编码 {ward_code} 与当前补录病区不一致",
            )
            forbidden_error = forbidden_error or ApiError(
                403, "ORG_SCOPE_FORBIDDEN", row_reject_reason
            )
        elif target_ward_id not in principal.write_ward_ids:
            row_reject_code, row_reject_reason = (
                "ORG_SCOPE_FORBIDDEN",
                f"没有病区 {ward_code} 的写权限",
            )
            forbidden_error = forbidden_error or ApiError(
                403, "ORG_SCOPE_FORBIDDEN", row_reject_reason
            )
        elif level is not None and level not in VALID_STAFF_LEVELS:
            row_reject_code, row_reject_reason = (
                "VALIDATION_FAILED",
                f"非法护士职级：{level}（仅支持 N0–N4）",
            )
        elif phone is not None and not PHONE_RE.fullmatch(phone):
            row_reject_code, row_reject_reason = (
                "VALIDATION_FAILED",
                "手机号格式不正确（需 11 位中国大陆手机号）",
            )
        elif emp_start is not None and emp_end is not None and emp_end < emp_start:
            row_reject_code, row_reject_reason = (
                "VALIDATION_FAILED",
                "在册结束日期不能早于在册开始日期",
            )

        seen_emp_nos.add(emp_no)

        matched: dict[str, Any] | None = None
        if row_reject_code is None:
            assert target_ward_id is not None
            emp_cands = staff_by_emp_all.get(emp_no, [])
            if len(emp_cands) > 1:
                row_reject_code = "HR_IDENTITY_CONFLICT"
                row_reject_reason = (
                    f"工号 {emp_no} 匹配到 {len(emp_cands)} 条在册人员档案，"
                    "存在身份冲突，请转人工核对"
                )
                conflict_error = conflict_error or ApiError(
                    409, "HR_IDENTITY_CONFLICT", row_reject_reason
                )
            else:
                by_emp = emp_cands[0] if len(emp_cands) == 1 else None
                by_code: dict[str, Any] | None = None
                if staff_code:
                    by_code = staff_by_ward_code.get((target_ward_id, staff_code))
                    if by_code is None:
                        cands = staff_by_code_all.get(staff_code, [])
                        if len(cands) == 1:
                            by_code = cands[0]
                if by_emp is not None and by_code is not None and by_emp["id"] != by_code["id"]:
                    row_reject_code = "HR_IDENTITY_CONFLICT"
                    row_reject_reason = (
                        f"工号 {emp_no} 与代号 {staff_code} 分别指向不同人员，存在身份冲突"
                    )
                    conflict_error = conflict_error or ApiError(
                        409, "HR_IDENTITY_CONFLICT", row_reject_reason
                    )
                else:
                    matched = by_emp or by_code
                    if matched is not None and matched["ward_id"] != target_ward_id:
                        if not allow_cross_ward_transfer:
                            row_reject_code = "HR_IDENTITY_CONFLICT"
                            row_reject_reason = (
                                f"人员 {emp_no} 当前归属其他病区，默认禁止跨病区移动；"
                                "如需调动请显式开启 allow_cross_ward_transfer=true"
                            )
                            conflict_error = conflict_error or ApiError(
                                409, "HR_IDENTITY_CONFLICT", row_reject_reason
                            )
                        elif matched["ward_id"] not in principal.write_ward_ids:
                            row_reject_code = "ORG_SCOPE_FORBIDDEN"
                            row_reject_reason = "没有原病区的写权限，无法归档原档案完成跨病区调动"
                            forbidden_error = forbidden_error or ApiError(
                                403, "ORG_SCOPE_FORBIDDEN", row_reject_reason
                            )

        if row_reject_code is not None:
            validation_errors.append(
                {
                    "path": f"records[{idx - 1}]",
                    "row": idx,
                    "code": row_reject_code,
                    "message": row_reject_reason,
                }
            )
            planned.append(
                {
                    "row_no": idx,
                    "rec": rec,
                    "target_ward_id": target_ward_id,
                    "matched": None,
                    "action": "rejected",
                    "reject_code": row_reject_code,
                    "reject_reason": row_reject_reason,
                    "emp_start": emp_start,
                    "emp_end": emp_end,
                }
            )
            continue

        assert target_ward_id is not None
        if matched is None:
            action = "create"
        elif matched["ward_id"] != target_ward_id:
            action = "transfer"
        else:
            action = "update"
        planned.append(
            {
                "row_no": idx,
                "rec": rec,
                "target_ward_id": target_ward_id,
                "matched": matched,
                "action": action,
                "reject_code": None,
                "reject_reason": None,
                "emp_start": emp_start,
                "emp_end": emp_end,
            }
        )

    if atomic and not dry_run and validation_errors:
        if forbidden_error is not None:
            raise forbidden_error
        if conflict_error is not None:
            raise conflict_error
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            f"HR 主数据同步校验失败（共 {len(validation_errors)} 行存在错误）",
            errors=validation_errors,
        )

    if dry_run:
        return {
            "batch_id": None,
            "interface_kind": interface_kind,
            "direction": direction,
            "contract_mode": contract_mode,
            "delivery_id": delivery_id,
            "status": "dry_run",
            "deduplicated": False,
            "total_records": len(planned),
            "accepted_records": sum(1 for p in planned if p["action"] != "rejected"),
            "deduplicated_records": 0,
            "delta_routed_records": 0,
            "rejected_records": len(validation_errors),
            "errors": validation_errors,
            "records": [
                {
                    "row_no": p["row_no"],
                    "external_emp_no": p["rec"]["external_emp_no"],
                    "staff_code": p["rec"]["staff_code"],
                    "target_ward_code": p["rec"]["ward_code"],
                    "action": p["action"],
                    "reject_code": p["reject_code"],
                    "reject_reason": p["reject_reason"],
                }
                for p in planned
            ],
        }

    assert batch_row is not None
    batch_id = batch_row["id"]
    touched_wards: set[uuid.UUID] = set()
    accepted = 0
    rejected = 0
    record_outputs: list[dict[str, Any]] = []

    for item in planned:
        rec = item["rec"]
        row_no = item["row_no"]
        target_ward_id = item["target_ward_id"]
        action = item["action"]
        matched = item["matched"]
        emp_start = item["emp_start"]
        emp_end = item["emp_end"]

        if action == "rejected":
            rejected += 1
            rec_row = conn.execute(
                """
                INSERT INTO hr_sync_record (
                    id, tenant_id, batch_id, row_no, external_emp_no, staff_code,
                    target_ward_id, target_ward_code, action, reject_code, reject_reason
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'rejected', %s, %s)
                RETURNING *
                """,
                (
                    uuid7(),
                    principal.tenant_id,
                    batch_id,
                    row_no,
                    rec["external_emp_no"],
                    rec["staff_code"],
                    target_ward_id,
                    rec["ward_code"],
                    item["reject_code"],
                    item["reject_reason"],
                ),
            ).fetchone()
            assert rec_row is not None
            record_outputs.append(_hr_record_out(rec_row))
            continue

        assert target_ward_id is not None
        if action == "create":
            new_id = uuid7()
            code = rec["staff_code"] or _next_staff_code(conn, principal.tenant_id, target_ward_id)
            labels = _merge_level_into_labels([], rec["staff_level"], rec["labels"])
            created_staff = conn.execute(
                """
                INSERT INTO staff (
                    id, tenant_id, ward_id, code, employee_no, name, labels,
                    job_title, phone, employment_start, employment_end
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, ward_id, code, employee_no, labels, job_title, phone,
                          employment_start, employment_end
                """,
                (
                    new_id,
                    principal.tenant_id,
                    target_ward_id,
                    code,
                    rec["external_emp_no"],
                    rec["name"],
                    labels,
                    rec["job_title"],
                    rec["phone"],
                    emp_start,
                    emp_end,
                ),
            ).fetchone()
            assert created_staff is not None
            touched_wards.add(target_ward_id)
            accepted += 1
            after_snap = _desensitized_staff_snapshot(created_staff, rec["ward_code"])
            rec_row = conn.execute(
                """
                INSERT INTO hr_sync_record (
                    id, tenant_id, batch_id, row_no, external_emp_no, staff_code,
                    target_ward_id, target_ward_code, staff_id, staff_ward_id,
                    action, changed_fields, before_snapshot, after_snapshot
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'create', %s, %s, %s)
                RETURNING *
                """,
                (
                    uuid7(),
                    principal.tenant_id,
                    batch_id,
                    row_no,
                    rec["external_emp_no"],
                    code,
                    target_ward_id,
                    rec["ward_code"],
                    new_id,
                    target_ward_id,
                    ["employee_no", "name", "labels", "job_title", "phone"],
                    Jsonb({}),
                    Jsonb(after_snap),
                ),
            ).fetchone()
            assert rec_row is not None
            record_outputs.append(_hr_record_out(rec_row))
            continue

        assert matched is not None
        if action == "transfer":
            # NEVER UPDATE staff SET ward_id (17 composite FKs). Archive old & create in target.
            old_ward_id = matched["ward_id"]
            old_ward_code = ward_code_by_id.get(old_ward_id, "")
            before_snap = _desensitized_staff_snapshot(matched, old_ward_code, archived=True)
            claimed = conn.execute(
                "UPDATE staff SET archived_at = now(), updated_at = now() "
                "WHERE tenant_id = %s AND ward_id = %s AND id = %s AND archived_at IS NULL "
                "RETURNING id",
                (principal.tenant_id, old_ward_id, matched["id"]),
            ).fetchone()
            if claimed is None:
                raise ApiError(
                    409,
                    "HR_CONCURRENT_TRANSFER",
                    f"工号 {rec['external_emp_no']} 的原档案已被并发调动归档，请刷新后核对",
                )
            new_id = uuid7()
            new_code = rec["staff_code"] or _next_staff_code(
                conn, principal.tenant_id, target_ward_id
            )
            new_labels = _merge_level_into_labels(
                matched.get("labels"), rec["staff_level"], rec["labels"]
            )
            new_job_title = (
                rec["job_title"] if rec["job_title"] is not None else matched.get("job_title")
            )
            new_phone = rec["phone"] if rec["phone"] is not None else matched.get("phone")
            new_start = emp_start if emp_start is not None else matched.get("employment_start")
            new_end = emp_end if emp_end is not None else matched.get("employment_end")
            created_staff = conn.execute(
                """
                INSERT INTO staff (
                    id, tenant_id, ward_id, code, employee_no, name, labels, pools, sites,
                    job_title, phone, employment_start, employment_end, target_minutes,
                    long_absences, mentor_qualified
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, ward_id, code, employee_no, labels, job_title, phone,
                          employment_start, employment_end
                """,
                (
                    new_id,
                    principal.tenant_id,
                    target_ward_id,
                    new_code,
                    rec["external_emp_no"],
                    rec["name"],
                    new_labels,
                    list(matched.get("pools") or []),
                    list(matched.get("sites") or []),
                    new_job_title,
                    new_phone,
                    new_start,
                    new_end,
                    matched.get("target_minutes"),
                    Jsonb(list(matched.get("long_absences") or [])),
                    bool(matched.get("mentor_qualified", False)),
                ),
            ).fetchone()
            assert created_staff is not None
            # Atomically carry over active pregnancy/lactation restrictions & rebind nurse account
            conn.execute(
                "SELECT copied_restrictions, rebound_users "
                "FROM transfer_staff_continuations(%s, %s, %s, %s)",
                (old_ward_id, matched["id"], target_ward_id, new_id),
            ).fetchone()
            touched_wards.add(old_ward_id)
            touched_wards.add(target_ward_id)
            accepted += 1
            after_snap = _desensitized_staff_snapshot(created_staff, rec["ward_code"])
            rec_row = conn.execute(
                """
                INSERT INTO hr_sync_record (
                    id, tenant_id, batch_id, row_no, external_emp_no, staff_code,
                    target_ward_id, target_ward_code, staff_id, staff_ward_id,
                    action, changed_fields, before_snapshot, after_snapshot
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'transfer', %s, %s, %s)
                RETURNING *
                """,
                (
                    uuid7(),
                    principal.tenant_id,
                    batch_id,
                    row_no,
                    rec["external_emp_no"],
                    new_code,
                    target_ward_id,
                    rec["ward_code"],
                    new_id,
                    target_ward_id,
                    ["ward_id", "labels", "job_title", "phone"],
                    Jsonb(before_snap),
                    Jsonb(after_snap),
                ),
            ).fetchone()
            assert rec_row is not None
            record_outputs.append(_hr_record_out(rec_row))
            continue

        # Same-ward update
        before_snap = _desensitized_staff_snapshot(matched, rec["ward_code"])
        new_labels = _merge_level_into_labels(
            matched.get("labels"), rec["staff_level"], rec["labels"]
        )
        new_job_title = (
            rec["job_title"] if rec["job_title"] is not None else matched.get("job_title")
        )
        new_phone = rec["phone"] if rec["phone"] is not None else matched.get("phone")
        new_start = emp_start if emp_start is not None else matched.get("employment_start")
        new_end = emp_end if emp_end is not None else matched.get("employment_end")
        new_emp_no = rec["external_emp_no"]

        changed_fields: list[str] = []
        if str(matched.get("employee_no") or "") != new_emp_no:
            changed_fields.append("employee_no")
        if str(matched.get("name") or "") != rec["name"]:
            changed_fields.append("name")
        if list(matched.get("labels") or []) != new_labels:
            changed_fields.append("labels")
        if matched.get("job_title") != new_job_title:
            changed_fields.append("job_title")
        if matched.get("phone") != new_phone:
            changed_fields.append("phone")
        if matched.get("employment_start") != new_start:
            changed_fields.append("employment_start")
        if matched.get("employment_end") != new_end:
            changed_fields.append("employment_end")

        if changed_fields:
            updated_staff = conn.execute(
                """
                UPDATE staff
                   SET employee_no = %s,
                       name = %s,
                       labels = %s,
                       job_title = %s,
                       phone = %s,
                       employment_start = %s,
                       employment_end = %s,
                       updated_at = now()
                 WHERE tenant_id = %s AND ward_id = %s AND id = %s
                RETURNING id, ward_id, code, employee_no, labels, job_title, phone,
                          employment_start, employment_end
                """,
                (
                    new_emp_no,
                    rec["name"],
                    new_labels,
                    new_job_title,
                    new_phone,
                    new_start,
                    new_end,
                    principal.tenant_id,
                    target_ward_id,
                    matched["id"],
                ),
            ).fetchone()
            assert updated_staff is not None
            touched_wards.add(target_ward_id)
            after_snap = _desensitized_staff_snapshot(updated_staff, rec["ward_code"])
            final_action = "update"
        else:
            after_snap = before_snap
            final_action = "unchanged"

        accepted += 1
        rec_row = conn.execute(
            """
            INSERT INTO hr_sync_record (
                id, tenant_id, batch_id, row_no, external_emp_no, staff_code,
                target_ward_id, target_ward_code, staff_id, staff_ward_id,
                action, changed_fields, before_snapshot, after_snapshot
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                uuid7(),
                principal.tenant_id,
                batch_id,
                row_no,
                rec["external_emp_no"],
                str(matched["code"]),
                target_ward_id,
                rec["ward_code"],
                matched["id"],
                target_ward_id,
                final_action,
                changed_fields,
                Jsonb(before_snap),
                Jsonb(after_snap),
            ),
        ).fetchone()
        assert rec_row is not None
        record_outputs.append(_hr_record_out(rec_row))

    for wid in sorted(touched_wards):
        bump_config_version(conn, wid)

    final_status = (
        "completed" if rejected == 0 else ("partial_rejected" if accepted > 0 else "rejected")
    )
    updated_batch = conn.execute(
        """
        UPDATE integration_delivery_batch
           SET status = %s,
               total_records = %s,
               accepted_records = %s,
               rejected_records = %s,
               summary_json = %s
         WHERE tenant_id = %s AND id = %s
        RETURNING *
        """,
        (
            final_status,
            len(planned),
            accepted,
            rejected,
            Jsonb({"accepted": accepted, "rejected": rejected, "contract_mode": contract_mode}),
            principal.tenant_id,
            batch_id,
        ),
    ).fetchone()
    assert updated_batch is not None

    audit.record(
        conn,
        request,
        _audit_scope(principal, forced_ward_id),
        "integration.hr_master_sync",
        "integration_delivery_batch",
        str(batch_id),
        {
            "delivery_id": delivery_id,
            "contract_mode": contract_mode,
            "total_records": len(planned),
            "accepted_records": accepted,
            "rejected_records": rejected,
        },
    )

    out = _batch_out(updated_batch)
    out["deduplicated"] = False
    out["records"] = record_outputs
    return out


# ---------------------------------------------------------------------------
# Gate Attendance Punches (T2 / AC-03)
# ---------------------------------------------------------------------------


def _to_shanghai(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI_TZ)
    return dt.astimezone(SHANGHAI_TZ)


def _infer_is_night(
    in_sh: datetime,
    is_cross_midnight: bool,
    shift_code: str | None,
    explicit: bool | None,
) -> bool:
    if explicit is not None:
        return explicit
    if is_cross_midnight:
        return True
    if shift_code and shift_code.upper().startswith("N"):
        return True
    return in_sh.hour >= 20 or in_sh.hour < 5


def _attendance_punch_digest_v1(
    *,
    external_punch_id: str,
    external_emp_no: str | None,
    staff_code: str | None,
    punch_type: str,
    shift_code: str | None,
    clock_in_at: datetime,
    clock_out_at: datetime,
) -> str:
    """Legacy 7-field SHA-256 digest used before P2-04 (for upgrade-compatible idempotency)."""
    return canonical_sha256(
        {
            "external_punch_id": external_punch_id,
            "external_emp_no": external_emp_no,
            "staff_code": staff_code,
            "punch_type": punch_type,
            "shift_code": shift_code,
            "clock_in_at": clock_in_at.isoformat(),
            "clock_out_at": clock_out_at.isoformat(),
        }
    )


def _attendance_punch_digest(
    *,
    external_punch_id: str,
    external_emp_no: str | None,
    staff_code: str | None,
    ward_code: str | None,
    ward_id: str | None,
    gate_device_id: str,
    punch_type: str,
    shift_code: str | None,
    clock_in_at: datetime,
    clock_out_at: datetime,
    duration_minutes: int,
    is_cross_midnight: bool,
    work_date: date,
    settlement_month: str,
    is_night: bool,
    night_allowance_eligible: bool,
) -> str:
    """Canonical SHA-256 digest covering every billing/accounting field of a gate punch (P2-04)."""
    return canonical_sha256(
        {
            "external_punch_id": external_punch_id,
            "employee_no": external_emp_no,
            "staff_code": staff_code,
            "ward_code": ward_code,
            "ward_id": ward_id,
            "gate_device_id": gate_device_id,
            "punch_type": punch_type,
            "shift_code": shift_code,
            "punch_in": clock_in_at.isoformat(),
            "punch_out": clock_out_at.isoformat(),
            "duration_minutes": duration_minutes,
            "is_cross_midnight": is_cross_midnight,
            "work_date": work_date.isoformat(),
            "settlement_month": settlement_month,
            "is_night": is_night,
            "night_allowance_eligible": night_allowance_eligible,
        }
    )


def _matches_existing_punch(
    conn: Conn,
    ex: Mapping[str, Any],
    *,
    tenant_id: uuid.UUID,
    punch_sha: str,
    punch_sha_v1: str,
    staff_id: uuid.UUID,
    ward_id: uuid.UUID,
    gate_device_id: str,
    worked_minutes: int,
    is_cross: bool,
    attr_date: date,
    settle_month: str,
    is_night_flag: bool,
    night_elig: bool,
) -> bool:
    """Match an incoming punch against an accepted row (v2 16-field OR legacy v1 7-field)."""
    stored = str(ex["payload_sha256"])
    if stored == punch_sha:
        return True
    if stored != punch_sha_v1:
        return False
    # Legacy v1 7-field row matched; verify all remaining persisted accounting fields too
    # so tampering with gate_device_id/ward/is_night/night_allowance_eligible still yields 409.
    if (
        ex.get("staff_id") != staff_id
        or ex.get("ward_id") != ward_id
        or str(ex.get("gate_device_id") or "") != gate_device_id
        or int(ex["worked_minutes"]) != worked_minutes
        or bool(ex["is_cross_midnight"]) != is_cross
        or ex["attributed_work_date"] != attr_date
        or str(ex["settlement_month"]).strip() != settle_month
    ):
        return False
    whe_id = ex.get("work_hour_entry_id")
    if whe_id is not None:
        whe = conn.execute(
            "SELECT is_night, night_allowance_eligible FROM work_hour_entry "
            "WHERE tenant_id = %s AND id = %s",
            (tenant_id, whe_id),
        ).fetchone()
        if whe is not None and (
            bool(whe["is_night"]) != is_night_flag
            or bool(whe["night_allowance_eligible"]) != night_elig
        ):
            return False
    delta_id = ex.get("settlement_delta_id")
    if delta_id is not None:
        delta = conn.execute(
            "SELECT delta_night_count FROM settlement_delta_record "
            "WHERE tenant_id = %s AND id = %s",
            (tenant_id, delta_id),
        ).fetchone()
        if delta is not None and (int(delta["delta_night_count"]) > 0) != is_night_flag:
            return False
    return True


def ingest_attendance_punches(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    delivery_id: str,
    punches: Sequence[Mapping[str, Any]],
    contract_mode: ContractMode = "synthetic_contract",
    dry_run: bool = False,
    atomic: bool = True,
    source_channel: Literal["gate_api", "excel_supplement"] = "gate_api",
    interface_kind: str = "attendance_punch_sync",
    direction: str = "inbound",
    forced_ward_id: uuid.UUID | None = None,
    allow_ward_managers: bool = False,
) -> dict[str, Any]:
    if not dry_run:
        require_pc_channel(request)
    if allow_ward_managers:
        if principal.role not in EXCEL_WRITE_ROLES:
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权执行临时考勤补录")
        if forced_ward_id is None or forced_ward_id not in principal.write_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的写权限")
    else:
        _require_nursing_dept_pc(request, principal, "门禁实际考勤接入")

    if not punches:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "考勤打卡记录不能为空",
            errors=[{"path": "punches", "message": "至少需要 1 条记录"}],
        )

    canonical_punches = []
    for p in punches:
        cin = p["clock_in_at"]
        cout = p["clock_out_at"]
        cin_dt = datetime.fromisoformat(cin) if isinstance(cin, str) else cin
        cout_dt = datetime.fromisoformat(cout) if isinstance(cout, str) else cout
        canonical_punches.append(
            {
                "external_punch_id": str(p["external_punch_id"]).strip(),
                "external_emp_no": (
                    str(p["external_emp_no"]).strip()
                    if p.get("external_emp_no") not in (None, "")
                    else None
                ),
                "staff_code": (
                    str(p["staff_code"]).strip() if p.get("staff_code") not in (None, "") else None
                ),
                "ward_code": (
                    str(p["ward_code"]).strip() if p.get("ward_code") not in (None, "") else None
                ),
                "gate_device_id": str(p.get("gate_device_id") or "").strip(),
                "punch_type": str(p.get("punch_type") or "work").strip(),
                "shift_code": (
                    str(p["shift_code"]).strip() if p.get("shift_code") not in (None, "") else None
                ),
                "clock_in_at": _to_shanghai(cin_dt),
                "clock_out_at": _to_shanghai(cout_dt),
                "is_night": p.get("is_night"),
                "night_allowance_eligible": p.get("night_allowance_eligible"),
            }
        )

    batch_payload_sha = canonical_sha256(
        {
            "contract_mode": contract_mode,
            "source_channel": source_channel,
            "punches": [
                {
                    **cp,
                    "clock_in_at": cp["clock_in_at"].isoformat(),
                    "clock_out_at": cp["clock_out_at"].isoformat(),
                }
                for cp in canonical_punches
            ],
        }
    )

    scope_level, scope_id, batch_campus_id, batch_dept_id, batch_ward_id = (
        _resolve_inbound_batch_scope(principal, forced_ward_id)
    )

    batch_row: dict[str, Any] | None = None
    if not dry_run:
        batch_row, deduplicated = _claim_or_dedup_delivery_batch(
            conn,
            tenant_id=principal.tenant_id,
            interface_kind=interface_kind,
            direction=direction,
            contract_mode=contract_mode,
            delivery_id=delivery_id,
            payload_sha256=batch_payload_sha,
            scope_level=scope_level,
            scope_id=scope_id,
            campus_id=batch_campus_id,
            department_id=batch_dept_id,
            ward_id=batch_ward_id,
            status="completed",
            created_by=principal.user_id,
        )
        if deduplicated:
            existing_recs = conn.execute(
                "SELECT * FROM attendance_punch_record WHERE tenant_id = %s AND batch_id = %s "
                "ORDER BY created_at, id",
                (principal.tenant_id, batch_row["id"]),
            ).fetchall()
            out = _batch_out(batch_row)
            out["deduplicated"] = True
            out["records"] = [_punch_record_out(r) for r in existing_recs]
            return out

    # Load wards and active staff
    ward_rows = conn.execute(
        "SELECT id, code FROM ward WHERE tenant_id = %s", (principal.tenant_id,)
    ).fetchall()
    ward_by_code = {str(w["code"]): w["id"] for w in ward_rows}

    staff_rows = conn.execute(
        "SELECT id, ward_id, code, employee_no FROM staff "
        "WHERE tenant_id = %s AND archived_at IS NULL",
        (principal.tenant_id,),
    ).fetchall()
    staff_by_emp_all: dict[str, list[dict[str, Any]]] = {}
    staff_by_ward_code: dict[tuple[uuid.UUID, str], dict[str, Any]] = {}
    staff_by_code_all: dict[str, list[dict[str, Any]]] = {}
    for sr in staff_rows:
        d = dict(sr)
        norm_emp = str(d.get("employee_no") or "").strip()
        if norm_emp:
            staff_by_emp_all.setdefault(norm_emp, []).append(d)
        staff_by_ward_code[(d["ward_id"], str(d["code"]))] = d
        staff_by_code_all.setdefault(str(d["code"]), []).append(d)

    # Cache effective cross_midnight_attribution per ward
    ward_cross_midnight_cache: dict[uuid.UUID, str] = {}

    def _get_cross_midnight_attr(wid: uuid.UUID) -> str:
        if wid not in ward_cross_midnight_cache:
            rules, _, _ = resolve_effective_hours_rules(conn, principal.tenant_id, wid)
            ward_cross_midnight_cache[wid] = str(
                rules.get("cross_midnight_attribution") or "shift_start_date"
            )
        return ward_cross_midnight_cache[wid]

    planned: list[dict[str, Any]] = []
    validation_errors: list[dict[str, Any]] = []
    forbidden_error: ApiError | None = None
    conflict_error: ApiError | None = None
    seen_punch_ids: set[str] = set()

    for idx, p in enumerate(canonical_punches, start=1):
        ext_pid = p["external_punch_id"]
        in_sh: datetime = p["clock_in_at"]
        out_sh: datetime = p["clock_out_at"]
        diff_sec = (out_sh - in_sh).total_seconds()
        worked_minutes = int(round(diff_sec / 60.0)) if diff_sec > 0 else 0
        is_cross = out_sh.date() > in_sh.date()
        is_night_flag = _infer_is_night(in_sh, is_cross, p["shift_code"], p["is_night"])
        night_elig = (
            bool(p["night_allowance_eligible"])
            if p["night_allowance_eligible"] is not None
            else (is_night_flag and p["punch_type"] != "leave")
        )

        reject_code: str | None = None
        reject_reason: str | None = None
        matched_staff: dict[str, Any] | None = None

        if not ext_pid:
            reject_code, reject_reason = "VALIDATION_FAILED", "external_punch_id 不能为空"
        elif ext_pid in seen_punch_ids:
            reject_code, reject_reason = (
                "VALIDATION_FAILED",
                f"同一批次内打卡流水号 {ext_pid} 重复",
            )
        elif p["punch_type"] not in ("work", "leave", "overtime"):
            reject_code, reject_reason = (
                "VALIDATION_FAILED",
                f"非法打卡类型：{p['punch_type']}",
            )
        elif diff_sec <= 0 or worked_minutes <= 0:
            reject_code, reject_reason = "VALIDATION_FAILED", "下班打卡时间必须晚于上班打卡时间"
        elif worked_minutes > 1440:
            reject_code, reject_reason = "VALIDATION_FAILED", "单次打卡时长不能超过 24 小时"
        else:
            hint_ward_id = forced_ward_id
            if hint_ward_id is None and p["ward_code"]:
                hint_ward_id = ward_by_code.get(p["ward_code"])
                if hint_ward_id is None:
                    reject_code, reject_reason = (
                        "VALIDATION_FAILED",
                        f"未知病区编码：{p['ward_code']}",
                    )
            if reject_code is None:
                if p["external_emp_no"]:
                    emp_cands = staff_by_emp_all.get(p["external_emp_no"], [])
                    if len(emp_cands) > 1:
                        reject_code = "ATTENDANCE_IDENTITY_CONFLICT"
                        reject_reason = (
                            f"工号 {p['external_emp_no']} 匹配到 {len(emp_cands)} 条在册人员档案，"
                            "存在身份冲突，请人工核对后再接入"
                        )
                        conflict_error = conflict_error or ApiError(
                            409, "ATTENDANCE_IDENTITY_CONFLICT", reject_reason
                        )
                    elif len(emp_cands) == 1:
                        cand = emp_cands[0]
                        if p["staff_code"] and str(cand["code"]) != p["staff_code"]:
                            reject_code = "ATTENDANCE_IDENTITY_CONFLICT"
                            reject_reason = (
                                f"工号 {p['external_emp_no']} 对应人员代号为 {cand['code']}，"
                                f"与请求 staff_code={p['staff_code']} 矛盾"
                            )
                            conflict_error = conflict_error or ApiError(
                                409, "ATTENDANCE_IDENTITY_CONFLICT", reject_reason
                            )
                        elif p["ward_code"] and (
                            ward_by_code.get(p["ward_code"]) != cand["ward_id"]
                        ):
                            reject_code = "ATTENDANCE_IDENTITY_CONFLICT"
                            reject_reason = (
                                f"工号 {p['external_emp_no']} 所属病区与请求 "
                                f"ward_code={p['ward_code']} 矛盾"
                            )
                            conflict_error = conflict_error or ApiError(
                                409, "ATTENDANCE_IDENTITY_CONFLICT", reject_reason
                            )
                        else:
                            matched_staff = cand
                if reject_code is None and matched_staff is None and p["staff_code"]:
                    if hint_ward_id is not None:
                        matched_staff = staff_by_ward_code.get((hint_ward_id, p["staff_code"]))
                    else:
                        cands = staff_by_code_all.get(p["staff_code"], [])
                        if len(cands) > 1:
                            reject_code = "ATTENDANCE_IDENTITY_CONFLICT"
                            reject_reason = (
                                f"人员代号 {p['staff_code']} 在多个病区匹配到"
                                f" {len(cands)} 条在册档案，请补充病区编码或工号后重试"
                            )
                            conflict_error = conflict_error or ApiError(
                                409, "ATTENDANCE_IDENTITY_CONFLICT", reject_reason
                            )
                        elif len(cands) == 1:
                            matched_staff = cands[0]
                if reject_code is None and matched_staff is None:
                    emp_label = p["external_emp_no"] or "-"
                    code_label = p["staff_code"] or "-"
                    reject_code, reject_reason = (
                        "VALIDATION_FAILED",
                        f"未匹配到在册人员（工号={emp_label}，代号={code_label}）",
                    )
                elif (
                    reject_code is None
                    and matched_staff is not None
                    and forced_ward_id is not None
                    and matched_staff["ward_id"] != forced_ward_id
                ):
                    reject_code, reject_reason = (
                        "ORG_SCOPE_FORBIDDEN",
                        "人员不属于当前补录病区",
                    )
                    forbidden_error = forbidden_error or ApiError(
                        403, "ORG_SCOPE_FORBIDDEN", reject_reason
                    )
                elif (
                    reject_code is None
                    and matched_staff is not None
                    and matched_staff["ward_id"] not in principal.write_ward_ids
                ):
                    reject_code, reject_reason = (
                        "ORG_SCOPE_FORBIDDEN",
                        "没有该人员所属病区的写权限",
                    )
                    forbidden_error = forbidden_error or ApiError(
                        403, "ORG_SCOPE_FORBIDDEN", reject_reason
                    )

        seen_punch_ids.add(ext_pid)

        # Resolve attribution date and compute full billing-field digest before dedup check (P2-04)
        if reject_code is None and matched_staff is not None:
            attr_mode = _get_cross_midnight_attr(matched_staff["ward_id"])
            attr_date = (
                out_sh.date() if (is_cross and attr_mode == "shift_end_date") else in_sh.date()
            )
            settle_month = attr_date.strftime("%Y-%m")
            digest_ward_id: str | None = str(matched_staff["ward_id"])
        else:
            attr_date = in_sh.date()
            settle_month = attr_date.strftime("%Y-%m")
            digest_ward_id = None

        punch_sha = _attendance_punch_digest(
            external_punch_id=ext_pid,
            external_emp_no=p["external_emp_no"],
            staff_code=p["staff_code"],
            ward_code=p["ward_code"],
            ward_id=digest_ward_id,
            gate_device_id=p["gate_device_id"],
            punch_type=p["punch_type"],
            shift_code=p["shift_code"],
            clock_in_at=in_sh,
            clock_out_at=out_sh,
            duration_minutes=worked_minutes,
            is_cross_midnight=is_cross,
            work_date=attr_date,
            settlement_month=settle_month,
            is_night=is_night_flag,
            night_allowance_eligible=night_elig,
        )
        punch_sha_v1 = _attendance_punch_digest_v1(
            external_punch_id=ext_pid,
            external_emp_no=p["external_emp_no"],
            staff_code=p["staff_code"],
            punch_type=p["punch_type"],
            shift_code=p["shift_code"],
            clock_in_at=in_sh,
            clock_out_at=out_sh,
        )

        # Check existing non-rejected punch by external_punch_id (P2-04: rejected rows never block).
        # If an accepted row already exists with this external_punch_id, a mutated payload
        # (including mutated ward_code/staff_code) is an idempotency conflict (409).
        existing_punch: dict[str, Any] | None = None
        if ext_pid and (reject_code is None or reject_code == "ATTENDANCE_IDENTITY_CONFLICT"):
            ex = conn.execute(
                "SELECT * FROM attendance_punch_record "
                "WHERE tenant_id = %s AND external_punch_id = %s "
                "AND routing_mode <> 'rejected'",
                (principal.tenant_id, ext_pid),
            ).fetchone()
            if ex is not None:
                if (
                    reject_code is not None
                    or matched_staff is None
                    or not _matches_existing_punch(
                        conn,
                        ex,
                        tenant_id=principal.tenant_id,
                        punch_sha=punch_sha,
                        punch_sha_v1=punch_sha_v1,
                        staff_id=matched_staff["id"],
                        ward_id=matched_staff["ward_id"],
                        gate_device_id=p["gate_device_id"],
                        worked_minutes=worked_minutes,
                        is_cross=is_cross,
                        attr_date=attr_date,
                        settle_month=settle_month,
                        is_night_flag=is_night_flag,
                        night_elig=night_elig,
                    )
                ):
                    reject_code = "INTEGRATION_IDEMPOTENCY_CONFLICT"
                    reject_reason = f"打卡流水号 {ext_pid} 已存在但载荷不一致"
                    conflict_error = ApiError(
                        409, "INTEGRATION_IDEMPOTENCY_CONFLICT", reject_reason
                    )
                else:
                    existing_punch = dict(ex)

        if reject_code is not None:
            validation_errors.append(
                {
                    "path": f"punches[{idx - 1}]",
                    "row": idx,
                    "external_punch_id": ext_pid,
                    "code": reject_code,
                    "message": reject_reason,
                }
            )
            planned.append(
                {
                    "row_no": idx,
                    "punch": p,
                    "punch_sha": punch_sha,
                    "punch_sha_v1": punch_sha_v1,
                    "worked_minutes": worked_minutes,
                    "is_cross": is_cross,
                    "attributed_date": attr_date,
                    "settlement_month": settle_month,
                    "staff": None,
                    "existing_punch": None,
                    "will_route_to_delta": False,
                    "reject_code": reject_code,
                    "reject_reason": reject_reason,
                }
            )
            continue

        assert matched_staff is not None
        ward_id = matched_staff["ward_id"]
        will_delta = (
            p["punch_type"] != "leave"
            and existing_punch is None
            and is_month_settled(conn, principal.tenant_id, ward_id, settle_month)
        )
        planned.append(
            {
                "row_no": idx,
                "punch": p,
                "punch_sha": punch_sha,
                "punch_sha_v1": punch_sha_v1,
                "worked_minutes": worked_minutes,
                "is_cross": is_cross,
                "attributed_date": attr_date,
                "settlement_month": settle_month,
                "staff": matched_staff,
                "existing_punch": existing_punch,
                "will_route_to_delta": will_delta,
                "reject_code": None,
                "reject_reason": None,
            }
        )

    if atomic and not dry_run and validation_errors:
        if forbidden_error is not None:
            raise forbidden_error
        if conflict_error is not None:
            raise conflict_error
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            f"门禁考勤接入校验失败（共 {len(validation_errors)} 条异常记录）",
            errors=validation_errors,
        )

    if dry_run:
        return {
            "batch_id": None,
            "interface_kind": interface_kind,
            "direction": direction,
            "contract_mode": contract_mode,
            "delivery_id": delivery_id,
            "status": "dry_run",
            "deduplicated": False,
            "total_records": len(planned),
            "accepted_records": sum(
                1
                for item in planned
                if item["reject_code"] is None
                and item["existing_punch"] is None
                and not item["will_route_to_delta"]
            ),
            "deduplicated_records": sum(
                1 for item in planned if item["existing_punch"] is not None
            ),
            "delta_routed_records": sum(1 for item in planned if item["will_route_to_delta"]),
            "rejected_records": len(validation_errors),
            "errors": validation_errors,
            "records": [
                {
                    "row_no": item["row_no"],
                    "external_punch_id": item["punch"]["external_punch_id"],
                    "attributed_work_date": item["attributed_date"].isoformat(),
                    "settlement_month": item["settlement_month"],
                    "worked_minutes": item["worked_minutes"],
                    "is_cross_midnight": item["is_cross"],
                    "will_route_to_delta": item["will_route_to_delta"],
                    "deduplicated": item["existing_punch"] is not None,
                    "reject_code": item["reject_code"],
                    "reject_reason": item["reject_reason"],
                }
                for item in planned
            ],
        }

    assert batch_row is not None
    batch_id = batch_row["id"]
    accepted = 0
    dedup_cnt = 0
    delta_cnt = 0
    rejected = 0
    record_outputs: list[dict[str, Any]] = []

    # P1-14: Pre-acquire ward+month advisory locks in strict global (ward_id, month) ascending
    # order before the write loop to guarantee zero AB-BA deadlocks across multi-ward/out-of-order
    # attendance batches and concurrent settlement or rollover transactions.
    ward_months_to_lock: dict[uuid.UUID, set[str]] = {}
    for item in planned:
        if (
            item["reject_code"] is None
            and item["existing_punch"] is None
            and item["punch"]["punch_type"] != "leave"
            and item["staff"] is not None
        ):
            ward_months_to_lock.setdefault(item["staff"]["ward_id"], set()).add(
                str(item["settlement_month"]).strip()
            )
    for lock_wid in sorted(ward_months_to_lock, key=str):
        for lock_sm in sorted(ward_months_to_lock[lock_wid]):
            lock_ward_settlement_month(conn, principal.tenant_id, lock_wid, lock_sm)
            if is_month_settled(conn, principal.tenant_id, lock_wid, lock_sm):
                find_and_lock_next_unsettled_month(conn, principal.tenant_id, lock_wid, lock_sm)

    for item in planned:
        p = item["punch"]
        ext_pid = p["external_punch_id"]
        if item["reject_code"] is not None:
            rejected += 1
            safe_punch_type = (
                p["punch_type"] if p["punch_type"] in ("work", "leave", "overtime") else "work"
            )
            try:
                with conn.transaction():
                    rec_row = conn.execute(
                        """
                        INSERT INTO attendance_punch_record (
                            id, tenant_id, batch_id, external_punch_id, source_channel,
                            external_emp_no, staff_code, gate_device_id, punch_type, shift_code,
                            clock_in_at, clock_out_at, worked_minutes, is_cross_midnight,
                            attributed_work_date, settlement_month, payload_sha256,
                            routing_mode, reject_code, reject_reason, created_by
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            'rejected', %s, %s, %s
                        )
                        RETURNING *
                        """,
                        (
                            uuid7(),
                            principal.tenant_id,
                            batch_id,
                            ext_pid,
                            source_channel,
                            p["external_emp_no"],
                            p["staff_code"],
                            p["gate_device_id"],
                            safe_punch_type,
                            p["shift_code"],
                            p["clock_in_at"],
                            p["clock_out_at"],
                            item["worked_minutes"],
                            item["is_cross"],
                            item["attributed_date"],
                            item["settlement_month"],
                            item["punch_sha"],
                            item["reject_code"],
                            item["reject_reason"],
                            principal.user_id,
                        ),
                    ).fetchone()
                    assert rec_row is not None
                    record_outputs.append(_punch_record_out(rec_row))
            except psycopg.errors.UniqueViolation:
                record_outputs.append(
                    {
                        "id": None,
                        "external_punch_id": ext_pid,
                        "source_channel": source_channel,
                        "external_emp_no": p["external_emp_no"],
                        "staff_code": p["staff_code"],
                        "staff_id": None,
                        "ward_id": None,
                        "gate_device_id": str(p.get("gate_device_id") or ""),
                        "punch_type": safe_punch_type,
                        "shift_code": p["shift_code"],
                        "clock_in_at": p["clock_in_at"].isoformat(),
                        "clock_out_at": p["clock_out_at"].isoformat(),
                        "worked_minutes": int(item["worked_minutes"]),
                        "is_cross_midnight": bool(item["is_cross"]),
                        "attributed_work_date": item["attributed_date"].isoformat(),
                        "settlement_month": str(item["settlement_month"]).strip(),
                        "routing_mode": "rejected",
                        "work_hour_entry_id": None,
                        "settlement_delta_id": None,
                        "reject_code": item["reject_code"],
                        "reject_reason": item["reject_reason"],
                    }
                )
            continue

        if item["existing_punch"] is not None:
            dedup_cnt += 1
            record_outputs.append(_punch_record_out(item["existing_punch"]))
            continue

        staff = item["staff"]
        assert staff is not None
        ward_id = staff["ward_id"]
        staff_id = staff["id"]
        worked_minutes = item["worked_minutes"]
        is_cross = item["is_cross"]
        attr_date = item["attributed_date"]
        settle_month = item["settlement_month"]
        is_night_flag = _infer_is_night(p["clock_in_at"], is_cross, p["shift_code"], p["is_night"])
        night_elig = (
            bool(p["night_allowance_eligible"])
            if p["night_allowance_eligible"] is not None
            else (is_night_flag and p["punch_type"] != "leave")
        )

        # Write with FK-safe ordering inside SAVEPOINT for concurrent punch deduplication
        try:
            with conn.transaction():
                if p["punch_type"] == "leave":
                    rec_row = conn.execute(
                        """
                        INSERT INTO attendance_punch_record (
                            id, tenant_id, batch_id, external_punch_id, source_channel,
                            external_emp_no, staff_code, staff_id, staff_ward_id, ward_id,
                            gate_device_id, punch_type, shift_code, clock_in_at, clock_out_at,
                            worked_minutes, is_cross_midnight, attributed_work_date,
                            settlement_month, payload_sha256, routing_mode, created_by
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, 'leave_only', %s
                        )
                        RETURNING *
                        """,
                        (
                            uuid7(),
                            principal.tenant_id,
                            batch_id,
                            ext_pid,
                            source_channel,
                            p["external_emp_no"],
                            staff["code"],
                            staff_id,
                            ward_id,
                            ward_id,
                            p["gate_device_id"],
                            "leave",
                            p["shift_code"],
                            p["clock_in_at"],
                            p["clock_out_at"],
                            worked_minutes,
                            is_cross,
                            attr_date,
                            settle_month,
                            item["punch_sha"],
                            principal.user_id,
                        ),
                    ).fetchone()
                    assert rec_row is not None
                    accepted += 1
                    record_outputs.append(_punch_record_out(rec_row))
                else:
                    # P1-14: Lock ward+month BEFORE checking settled state so concurrent
                    # settlement cannot race past punch ingestion.
                    lock_ward_settlement_month(conn, principal.tenant_id, ward_id, settle_month)
                    settled_now = is_month_settled(conn, principal.tenant_id, ward_id, settle_month)
                    if settled_now:
                        # Settled month: pre-generate punch_id, lock target_month, insert delta
                        punch_id = uuid7()
                        target_month = find_and_lock_next_unsettled_month(
                            conn, principal.tenant_id, ward_id, settle_month
                        )
                        draft_claim = conn.execute(
                            "SELECT id FROM night_allowance_claim "
                            "WHERE tenant_id = %s AND ward_id = %s AND settlement_month = %s "
                            "AND status IN ('draft', 'rejected') FOR UPDATE",
                            (principal.tenant_id, ward_id, target_month),
                        ).fetchone()
                        target_claim_id = draft_claim["id"] if draft_claim is not None else None
                        init_status = "included_in_claim" if draft_claim is not None else "pending"
                        corr_key = f"att_late:{ext_pid}"
                        delta_row = conn.execute(
                            """
                            INSERT INTO settlement_delta_record (
                                id, tenant_id, ward_id, staff_id, staff_ward_id,
                                original_month, target_month, target_claim_id, original_record_id,
                                original_record_kind, correction_key, delta_kind,
                                delta_workload_minutes, delta_performance_minutes,
                                delta_night_count, delta_amount_cents, reason, status, created_by
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, %s, %s, %s, 'attendance_punch', %s,
                                'work_hours', %s, %s, %s, 0, %s, %s, %s
                            )
                            ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
                            RETURNING id
                            """,
                            (
                                uuid7(),
                                principal.tenant_id,
                                ward_id,
                                staff_id,
                                ward_id,
                                settle_month,
                                target_month,
                                target_claim_id,
                                punch_id,
                                corr_key,
                                worked_minutes,
                                worked_minutes,
                                1 if is_night_flag else 0,
                                f"门禁考勤命中已冻结月 {settle_month} 自动顺延至 {target_month}",
                                init_status,
                                principal.user_id,
                            ),
                        ).fetchone()
                        if delta_row is None:
                            delta_row = conn.execute(
                                "SELECT id FROM settlement_delta_record "
                                "WHERE tenant_id = %s AND ward_id = %s AND correction_key = %s",
                                (principal.tenant_id, ward_id, corr_key),
                            ).fetchone()
                        assert delta_row is not None
                        delta_id = delta_row["id"]

                        rec_row = conn.execute(
                            """
                            INSERT INTO attendance_punch_record (
                                id, tenant_id, batch_id, external_punch_id, source_channel,
                                external_emp_no, staff_code, staff_id, staff_ward_id, ward_id,
                                gate_device_id, punch_type, shift_code, clock_in_at, clock_out_at,
                                worked_minutes, is_cross_midnight, attributed_work_date,
                                settlement_month, payload_sha256, routing_mode,
                                settlement_delta_id, created_by
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, 'settled_month_delta', %s, %s
                            )
                            RETURNING *
                            """,
                            (
                                punch_id,
                                principal.tenant_id,
                                batch_id,
                                ext_pid,
                                source_channel,
                                p["external_emp_no"],
                                staff["code"],
                                staff_id,
                                ward_id,
                                ward_id,
                                p["gate_device_id"],
                                p["punch_type"],
                                p["shift_code"],
                                p["clock_in_at"],
                                p["clock_out_at"],
                                worked_minutes,
                                is_cross,
                                attr_date,
                                settle_month,
                                item["punch_sha"],
                                delta_id,
                                principal.user_id,
                            ),
                        ).fetchone()
                        assert rec_row is not None
                        delta_cnt += 1
                        record_outputs.append(_punch_record_out(rec_row))
                    else:
                        # Unsettled month: insert work_hour_entry first, then attendance_punch
                        idem_key = f"att:{ext_pid}"
                        whe_row = conn.execute(
                            """
                            INSERT INTO work_hour_entry (
                                id, tenant_id, ward_id, staff_id, staff_ward_id, work_date,
                                settlement_month, caliber, source_kind, source_entity_id,
                                source_version, idempotency_key, shift_code,
                                workload_minutes, performance_minutes, is_night,
                                night_allowance_eligible, overtime_eligible, perf_eligible,
                                is_cross_midnight, work_date_attributed, note, created_by
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, %s, 'actual', 'actual_attendance',
                                %s, 1, %s, %s, %s, %s, %s, %s, %s, true, %s, true, %s, %s
                            )
                            ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
                            RETURNING id
                            """,
                            (
                                uuid7(),
                                principal.tenant_id,
                                ward_id,
                                staff_id,
                                ward_id,
                                attr_date,
                                settle_month,
                                ext_pid,
                                idem_key,
                                p["shift_code"],
                                worked_minutes,
                                worked_minutes,
                                is_night_flag,
                                night_elig,
                                p["punch_type"] == "overtime",
                                is_cross,
                                "门禁实际考勤自动落账"
                                if source_channel == "gate_api"
                                else "Excel 临时考勤补录",
                                principal.user_id,
                            ),
                        ).fetchone()
                        if whe_row is None:
                            whe_row = conn.execute(
                                "SELECT id FROM work_hour_entry "
                                "WHERE tenant_id = %s AND ward_id = %s AND idempotency_key = %s",
                                (principal.tenant_id, ward_id, idem_key),
                            ).fetchone()
                        assert whe_row is not None
                        whe_id = whe_row["id"]

                        rec_row = conn.execute(
                            """
                            INSERT INTO attendance_punch_record (
                                id, tenant_id, batch_id, external_punch_id, source_channel,
                                external_emp_no, staff_code, staff_id, staff_ward_id, ward_id,
                                gate_device_id, punch_type, shift_code, clock_in_at, clock_out_at,
                                worked_minutes, is_cross_midnight, attributed_work_date,
                                settlement_month, payload_sha256, routing_mode,
                                work_hour_entry_id, created_by
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, 'work_hour_entry', %s, %s
                            )
                            RETURNING *
                            """,
                            (
                                uuid7(),
                                principal.tenant_id,
                                batch_id,
                                ext_pid,
                                source_channel,
                                p["external_emp_no"],
                                staff["code"],
                                staff_id,
                                ward_id,
                                ward_id,
                                p["gate_device_id"],
                                p["punch_type"],
                                p["shift_code"],
                                p["clock_in_at"],
                                p["clock_out_at"],
                                worked_minutes,
                                is_cross,
                                attr_date,
                                settle_month,
                                item["punch_sha"],
                                whe_id,
                                principal.user_id,
                            ),
                        ).fetchone()
                        assert rec_row is not None
                        accepted += 1
                        record_outputs.append(_punch_record_out(rec_row))
        except psycopg.errors.UniqueViolation:
            ex = conn.execute(
                "SELECT * FROM attendance_punch_record "
                "WHERE tenant_id = %s AND external_punch_id = %s "
                "AND routing_mode <> 'rejected'",
                (principal.tenant_id, ext_pid),
            ).fetchone()
            if ex is None or not _matches_existing_punch(
                conn,
                ex,
                tenant_id=principal.tenant_id,
                punch_sha=item["punch_sha"],
                punch_sha_v1=item["punch_sha_v1"],
                staff_id=staff_id,
                ward_id=ward_id,
                gate_device_id=p["gate_device_id"],
                worked_minutes=worked_minutes,
                is_cross=is_cross,
                attr_date=attr_date,
                settle_month=settle_month,
                is_night_flag=is_night_flag,
                night_elig=night_elig,
            ):
                raise ApiError(
                    409,
                    "INTEGRATION_IDEMPOTENCY_CONFLICT",
                    f"打卡流水号 {ext_pid} 并发写入冲突",
                ) from None
            dedup_cnt += 1
            record_outputs.append(_punch_record_out(ex))

    final_status = (
        "completed"
        if rejected == 0
        else ("partial_rejected" if (accepted + delta_cnt + dedup_cnt) > 0 else "rejected")
    )
    updated_batch = conn.execute(
        """
        UPDATE integration_delivery_batch
           SET status = %s,
               total_records = %s,
               accepted_records = %s,
               deduplicated_records = %s,
               delta_routed_records = %s,
               rejected_records = %s,
               summary_json = %s
         WHERE tenant_id = %s AND id = %s
        RETURNING *
        """,
        (
            final_status,
            len(planned),
            accepted,
            dedup_cnt,
            delta_cnt,
            rejected,
            Jsonb(
                {
                    "accepted": accepted,
                    "deduplicated": dedup_cnt,
                    "delta_routed": delta_cnt,
                    "rejected": rejected,
                    "contract_mode": contract_mode,
                }
            ),
            principal.tenant_id,
            batch_id,
        ),
    ).fetchone()
    assert updated_batch is not None

    audit.record(
        conn,
        request,
        _audit_scope(principal, forced_ward_id),
        "integration.attendance_punch_sync",
        "integration_delivery_batch",
        str(batch_id),
        {
            "delivery_id": delivery_id,
            "source_channel": source_channel,
            "contract_mode": contract_mode,
            "total_records": len(planned),
            "accepted_records": accepted,
            "deduplicated_records": dedup_cnt,
            "delta_routed_records": delta_cnt,
            "rejected_records": rejected,
        },
    )

    out = _batch_out(updated_batch)
    out["deduplicated"] = False
    out["records"] = record_outputs
    return out


# ---------------------------------------------------------------------------
# Performance System Push / Incremental Delta / Replay / Export (T3 / AC-04)
# ---------------------------------------------------------------------------

PerformanceCaliber = Literal["published_plan", "approved_adjusted", "actual_attendance"]
PerformancePushMode = Literal["incremental_delta", "full_snapshot"]
ScopeLevel = Literal["tenant", "campus", "department", "ward"]


def _resolve_perf_scope_wards(
    conn: Conn,
    principal: Principal,
    scope_level: ScopeLevel,
    scope_id: uuid.UUID,
) -> tuple[list[uuid.UUID], uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    if scope_level == "tenant":
        if scope_id != principal.tenant_id:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "禁止跨租户推送绩效数据")
        if not principal.has_tenant_write_scope:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "仅持有全院写权的护理部可推送全院绩效数据")
        return sorted(principal.write_ward_ids), None, None, None
    if scope_level == "campus":
        if scope_id not in principal.write_campus_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标院区的写权限")
        rows = conn.execute(
            """
            SELECT DISTINCT wid AS ward_id
              FROM (
                  SELECT ws.ward_id AS wid
                    FROM ward_site ws
                   WHERE ws.tenant_id = %s AND ws.site_id = %s
                  UNION
                  SELECT w.id AS wid
                    FROM ward w
                    JOIN department d
                      ON d.tenant_id = w.tenant_id AND d.id = w.department_id
                   WHERE w.tenant_id = %s AND d.campus_id = %s
              ) cw
            """,
            (principal.tenant_id, scope_id, principal.tenant_id, scope_id),
        ).fetchall()
        wards = sorted(w["ward_id"] for w in rows if w["ward_id"] in principal.write_ward_ids)
        return wards, scope_id, None, None
    if scope_level == "department":
        if scope_id not in principal.write_department_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标大科的写权限")
        rows = conn.execute(
            "SELECT id FROM ward WHERE tenant_id = %s AND department_id = %s",
            (principal.tenant_id, scope_id),
        ).fetchall()
        wards = sorted(w["id"] for w in rows if w["id"] in principal.write_ward_ids)
        return wards, None, scope_id, None
    if scope_id not in principal.write_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的写权限")
    return [scope_id], None, None, scope_id


def _can_access_perf_batch(
    principal: Principal, row: Mapping[str, Any], *, write: bool = False
) -> bool:
    if principal.role != "nursing_dept":
        return False
    if write:
        if principal.has_tenant_write_scope:
            return True
        if str(row["scope_level"]) == "tenant":
            return False
        covered = set(row.get("covered_ward_ids") or ())
        return bool(covered) and covered.issubset(principal.write_ward_ids)
    if principal.has_tenant_read_scope:
        return True
    if str(row["scope_level"]) == "tenant":
        return False
    covered = set(row.get("covered_ward_ids") or ())
    return bool(covered) and covered.issubset(principal.read_ward_ids)


def _perf_batch_out(row: Mapping[str, Any], *, deduplicated: bool = False) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "delivery_batch_id": str(row["delivery_batch_id"]),
        "batch_key": str(row["batch_key"]),
        "contract_mode": str(row["contract_mode"]),
        "scope_level": str(row["scope_level"]),
        "scope_id": str(row["scope_id"]),
        "covered_ward_ids": [str(x) for x in (row.get("covered_ward_ids") or ())],
        "settlement_month": str(row["settlement_month"]).strip(),
        "caliber": str(row["caliber"]),
        "push_mode": str(row["push_mode"]),
        "status": str(row["status"]),
        "item_count": int(row["item_count"]),
        "skipped_already_pushed_count": int(row["skipped_already_pushed_count"]),
        "total_workload_minutes": int(row["total_workload_minutes"]),
        "total_performance_minutes": int(row["total_performance_minutes"]),
        "total_allowance_cents": int(row["total_allowance_cents"]),
        "total_delta_cents": int(row["total_delta_cents"]),
        "payload_sha256": str(row["payload_sha256"]),
        "payload": dict(row.get("payload_json") or {}),
        "replay_count": int(row["replay_count"]),
        "last_replayed_at": (
            row["last_replayed_at"].isoformat() if row.get("last_replayed_at") else None
        ),
        "created_at": row["created_at"].isoformat(),
        "deduplicated": deduplicated,
    }


def _collect_performance_candidates(
    conn: Conn,
    tenant_id: uuid.UUID,
    ward_ids: Sequence[uuid.UUID],
    month: str,
    caliber: PerformanceCaliber,
) -> list[dict[str, Any]]:
    if not ward_ids:
        return []

    caliber_filter = (
        ("plan",)
        if caliber == "published_plan"
        else (("plan", "adjusted") if caliber == "approved_adjusted" else ("actual",))
    )

    # 1. Work hour entries
    whe_rows = conn.execute(
        """
        SELECT e.id, e.ward_id, e.staff_id, e.staff_ward_id, e.work_date, e.caliber,
               e.source_kind, e.shift_code, e.workload_minutes, e.performance_minutes,
               e.is_night, s.code AS staff_code, w.code AS ward_code
          FROM work_hour_entry e
          JOIN staff s
            ON s.tenant_id = e.tenant_id
           AND s.ward_id = e.staff_ward_id
           AND s.id = e.staff_id
          JOIN ward w ON w.tenant_id = e.tenant_id AND w.id = e.ward_id
         WHERE e.tenant_id = %s
           AND e.ward_id = ANY(%s)
           AND e.settlement_month = %s
           AND e.caliber = ANY(%s)
           AND NOT e.is_superseded
         ORDER BY e.work_date, e.id
        """,
        (tenant_id, list(ward_ids), month, list(caliber_filter)),
    ).fetchall()

    # 2. Night allowance claim items
    claim_statuses = (
        ["approved", "settled"]
        if caliber == "actual_attendance"
        else ["draft", "submitted", "approved", "settled"]
    )
    claim_rows = conn.execute(
        """
        SELECT ci.id, ci.ward_id, ci.staff_id, ci.staff_ward_id, ci.duty_date, ci.shift_code,
               ci.unit_amount_cents, ci.amount_cents, c.status AS claim_status,
               s.code AS staff_code, w.code AS ward_code
          FROM night_allowance_claim_item ci
          JOIN night_allowance_claim c
            ON c.tenant_id = ci.tenant_id AND c.ward_id = ci.ward_id
           AND c.settlement_month = ci.settlement_month AND c.id = ci.claim_id
          JOIN staff s
            ON s.tenant_id = ci.tenant_id
           AND s.ward_id = ci.staff_ward_id
           AND s.id = ci.staff_id
          JOIN ward w ON w.tenant_id = ci.tenant_id AND w.id = ci.ward_id
         WHERE ci.tenant_id = %s
           AND ci.ward_id = ANY(%s)
           AND ci.settlement_month = %s
           AND c.status = ANY(%s)
         ORDER BY ci.duty_date, ci.id
        """,
        (tenant_id, list(ward_ids), month, claim_statuses),
    ).fetchall()

    # 3. Settlement delta records targeting this month
    delta_rows = conn.execute(
        """
        SELECT d.id, d.ward_id, d.staff_id, d.staff_ward_id, d.original_month, d.target_month,
               d.original_record_kind, d.correction_key, d.delta_kind,
               d.delta_workload_minutes, d.delta_performance_minutes, d.delta_night_count,
               d.delta_amount_cents, d.status, s.code AS staff_code, w.code AS ward_code
          FROM settlement_delta_record d
          JOIN staff s
            ON s.tenant_id = d.tenant_id
           AND s.ward_id = d.staff_ward_id
           AND s.id = d.staff_id
          JOIN ward w ON w.tenant_id = d.tenant_id AND w.id = d.ward_id
         WHERE d.tenant_id = %s
           AND d.ward_id = ANY(%s)
           AND d.target_month = %s
         ORDER BY d.created_at, d.id
        """,
        (tenant_id, list(ward_ids), month),
    ).fetchall()

    candidates: list[dict[str, Any]] = []
    staff_agg: dict[tuple[uuid.UUID, uuid.UUID], dict[str, Any]] = {}

    for r in whe_rows:
        payload = {
            "ward_code": str(r["ward_code"]),
            "staff_code": str(r["staff_code"]),
            "work_date": r["work_date"].isoformat(),
            "caliber": str(r["caliber"]),
            "source_kind": str(r["source_kind"]),
            "shift_code": r["shift_code"],
            "workload_minutes": int(r["workload_minutes"]),
            "performance_minutes": int(r["performance_minutes"]),
            "is_night": bool(r["is_night"]),
        }
        candidates.append(
            {
                "item_kind": "work_hours",
                "source_record_id": str(r["id"]),
                "ward_id": r["ward_id"],
                "staff_id": r["staff_id"],
                "staff_ward_id": r["staff_ward_id"],
                "workload_minutes": int(r["workload_minutes"]),
                "performance_minutes": int(r["performance_minutes"]),
                "allowance_cents": 0,
                "delta_cents": 0,
                "payload": payload,
                "record_fingerprint": canonical_sha256({"kind": "work_hours", **payload}),
            }
        )
        key = (r["ward_id"], r["staff_id"])
        agg = staff_agg.setdefault(
            key,
            {
                "ward_id": r["ward_id"],
                "staff_id": r["staff_id"],
                "staff_ward_id": r["staff_ward_id"],
                "ward_code": str(r["ward_code"]),
                "staff_code": str(r["staff_code"]),
                "shift_count": 0,
                "night_shifts": 0,
                "workload_minutes": 0,
                "performance_minutes": 0,
                "allowance_cents": 0,
                "delta_cents": 0,
            },
        )
        agg["shift_count"] += 1
        if r["is_night"]:
            agg["night_shifts"] += 1
        agg["workload_minutes"] += int(r["workload_minutes"])
        agg["performance_minutes"] += int(r["performance_minutes"])

    for r in claim_rows:
        payload = {
            "ward_code": str(r["ward_code"]),
            "staff_code": str(r["staff_code"]),
            "duty_date": r["duty_date"].isoformat(),
            "shift_code": str(r["shift_code"]),
            "unit_amount_cents": int(r["unit_amount_cents"]),
            "amount_cents": int(r["amount_cents"]),
            "claim_status": str(r["claim_status"]),
        }
        candidates.append(
            {
                "item_kind": "night_allowance_item",
                "source_record_id": str(r["id"]),
                "ward_id": r["ward_id"],
                "staff_id": r["staff_id"],
                "staff_ward_id": r["staff_ward_id"],
                "workload_minutes": 0,
                "performance_minutes": 0,
                "allowance_cents": int(r["amount_cents"]),
                "delta_cents": 0,
                "payload": payload,
                "record_fingerprint": canonical_sha256({"kind": "night_allowance_item", **payload}),
            }
        )
        key = (r["ward_id"], r["staff_id"])
        agg = staff_agg.setdefault(
            key,
            {
                "ward_id": r["ward_id"],
                "staff_id": r["staff_id"],
                "staff_ward_id": r["staff_ward_id"],
                "ward_code": str(r["ward_code"]),
                "staff_code": str(r["staff_code"]),
                "shift_count": 0,
                "night_shifts": 0,
                "workload_minutes": 0,
                "performance_minutes": 0,
                "allowance_cents": 0,
                "delta_cents": 0,
            },
        )
        agg["allowance_cents"] += int(r["amount_cents"])

    for r in delta_rows:
        payload = {
            "ward_code": str(r["ward_code"]),
            "staff_code": str(r["staff_code"]),
            "original_month": str(r["original_month"]).strip(),
            "target_month": str(r["target_month"]).strip(),
            "original_record_kind": str(r["original_record_kind"]),
            "correction_key": str(r["correction_key"]),
            "delta_kind": str(r["delta_kind"]),
            "delta_workload_minutes": int(r["delta_workload_minutes"]),
            "delta_performance_minutes": int(r["delta_performance_minutes"]),
            "delta_night_count": int(r["delta_night_count"]),
            "delta_amount_cents": int(r["delta_amount_cents"]),
        }
        candidates.append(
            {
                "item_kind": "settlement_delta",
                "source_record_id": str(r["id"]),
                "ward_id": r["ward_id"],
                "staff_id": r["staff_id"],
                "staff_ward_id": r["staff_ward_id"],
                "workload_minutes": int(r["delta_workload_minutes"]),
                "performance_minutes": int(r["delta_performance_minutes"]),
                "allowance_cents": 0,
                "delta_cents": int(r["delta_amount_cents"]),
                "payload": payload,
                "record_fingerprint": canonical_sha256({"kind": "settlement_delta", **payload}),
            }
        )
        key = (r["ward_id"], r["staff_id"])
        agg = staff_agg.setdefault(
            key,
            {
                "ward_id": r["ward_id"],
                "staff_id": r["staff_id"],
                "staff_ward_id": r["staff_ward_id"],
                "ward_code": str(r["ward_code"]),
                "staff_code": str(r["staff_code"]),
                "shift_count": 0,
                "night_shifts": 0,
                "workload_minutes": 0,
                "performance_minutes": 0,
                "allowance_cents": 0,
                "delta_cents": 0,
            },
        )
        agg["delta_cents"] += int(r["delta_amount_cents"])

    for (_, _), agg in sorted(
        staff_agg.items(), key=lambda kv: (kv[1]["ward_code"], kv[1]["staff_code"])
    ):
        summary_payload = {
            "ward_code": agg["ward_code"],
            "staff_code": agg["staff_code"],
            "settlement_month": month,
            "caliber": caliber,
            "shift_count": agg["shift_count"],
            "night_shifts": agg["night_shifts"],
            "workload_minutes": agg["workload_minutes"],
            "performance_minutes": agg["performance_minutes"],
            "allowance_cents": agg["allowance_cents"],
            "delta_cents": agg["delta_cents"],
        }
        candidates.append(
            {
                "item_kind": "roster_summary",
                "source_record_id": f"{agg['ward_id']}:{agg['staff_id']}:{month}:{caliber}",
                "ward_id": agg["ward_id"],
                "staff_id": agg["staff_id"],
                "staff_ward_id": agg["staff_ward_id"],
                "workload_minutes": 0,
                "performance_minutes": 0,
                "allowance_cents": 0,
                "delta_cents": 0,
                "payload": summary_payload,
                "record_fingerprint": canonical_sha256(
                    {"kind": "roster_summary", **summary_payload}
                ),
            }
        )

    return candidates


def push_performance_batch(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    batch_key: str,
    settlement_month: str,
    scope_level: ScopeLevel = "tenant",
    scope_id: uuid.UUID | None = None,
    caliber: PerformanceCaliber = "actual_attendance",
    push_mode: PerformancePushMode = "incremental_delta",
    contract_mode: ContractMode = "synthetic_contract",
) -> dict[str, Any]:
    from nsched_api.domain.work_hours import validate_month

    _require_nursing_dept_pc(request, principal, "绩效系统推送")
    month = validate_month(settlement_month, "settlement_month")
    eff_scope_id = scope_id or principal.tenant_id
    ward_ids, campus_id, department_id, ward_id = _resolve_perf_scope_wards(
        conn, principal, scope_level, eff_scope_id
    )

    request_sha = canonical_sha256(
        {
            "scope_level": scope_level,
            "scope_id": str(eff_scope_id),
            "settlement_month": month,
            "caliber": caliber,
            "push_mode": push_mode,
            "contract_mode": contract_mode,
        }
    )

    # P1-16: Serialize concurrent performance pushes per tenant via transaction-scoped
    # advisory lock and atomically claim performance_push_item rows BEFORE computing totals/payload.
    conn.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock("
        "pg_catalog.hashtextextended(%s::text || ':perf_push', 0))",
        (str(principal.tenant_id),),
    )

    delivery_row, deduplicated = _claim_or_dedup_delivery_batch(
        conn,
        tenant_id=principal.tenant_id,
        interface_kind="performance_push",
        direction="outbound",
        contract_mode=contract_mode,
        delivery_id=batch_key,
        payload_sha256=request_sha,
        scope_level=scope_level,
        scope_id=eff_scope_id,
        campus_id=campus_id,
        department_id=department_id,
        ward_id=ward_id,
        status="completed",
        created_by=principal.user_id,
    )
    if deduplicated:
        existing_pb = conn.execute(
            "SELECT * FROM performance_push_batch WHERE tenant_id = %s AND batch_key = %s",
            (principal.tenant_id, batch_key),
        ).fetchone()
        if existing_pb is None:
            raise ApiError(409, "INTEGRATION_IDEMPOTENCY_CONFLICT", "绩效批次键已存在但记录不可见")
        return _perf_batch_out(existing_pb, deduplicated=True)

    candidates = _collect_performance_candidates(
        conn, principal.tenant_id, ward_ids, month, caliber
    )

    # Create parent batch header inside this transaction so performance_push_item FK is satisfied,
    # then atomically claim items and finalize exact counts/totals/payload/hash from claimed rows.
    pb_id = uuid7()
    conn.execute(
        """
        INSERT INTO performance_push_batch (
            id, tenant_id, delivery_batch_id, batch_key, contract_mode,
            scope_level, scope_id, campus_id, department_id, ward_id,
            covered_ward_ids, settlement_month, caliber, push_mode, status, item_count,
            skipped_already_pushed_count, total_workload_minutes,
            total_performance_minutes, total_allowance_cents, total_delta_cents,
            payload_sha256, payload_json, created_by
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pushed', 0,
            0, 0, 0, 0, 0, '', '{}'::jsonb, %s
        )
        """,
        (
            pb_id,
            principal.tenant_id,
            delivery_row["id"],
            batch_key,
            contract_mode,
            scope_level,
            eff_scope_id,
            campus_id,
            department_id,
            ward_id,
            sorted(set(ward_ids)),
            month,
            caliber,
            push_mode,
            principal.user_id,
        ),
    )

    selected: list[dict[str, Any]] = []
    skipped = 0
    for c in candidates:
        claimed_row = conn.execute(
            """
            INSERT INTO performance_push_item (
                id, tenant_id, push_batch_id, ward_id, staff_id, staff_ward_id,
                settlement_month, item_kind, source_record_id, record_fingerprint, payload_json
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, item_kind, source_record_id, record_fingerprint) DO NOTHING
            RETURNING id
            """,
            (
                uuid7(),
                principal.tenant_id,
                pb_id,
                c["ward_id"],
                c["staff_id"],
                c["staff_ward_id"],
                month,
                c["item_kind"],
                c["source_record_id"],
                c["record_fingerprint"],
                Jsonb(c["payload"]),
            ),
        ).fetchone()
        if push_mode == "incremental_delta":
            if claimed_row is not None:
                selected.append(c)
            else:
                skipped += 1
        else:
            selected.append(c)

    total_workload = sum(int(c["workload_minutes"]) for c in selected)
    total_perf = sum(int(c["performance_minutes"]) for c in selected)
    total_allowance = sum(int(c["allowance_cents"]) for c in selected)
    total_delta = sum(int(c["delta_cents"]) for c in selected)

    payload_obj = {
        "batch_key": batch_key,
        "contract_mode": contract_mode,
        "settlement_month": month,
        "caliber": caliber,
        "push_mode": push_mode,
        "items": [
            {
                "item_kind": c["item_kind"],
                "source_record_id": c["source_record_id"],
                "record_fingerprint": c["record_fingerprint"],
                "payload": c["payload"],
            }
            for c in selected
        ],
    }
    payload_sha = canonical_sha256(payload_obj)
    pb_status = (
        "empty_no_delta" if (push_mode == "incremental_delta" and not selected) else "pushed"
    )
    covered_ward_ids = sorted(set(ward_ids) | {c["ward_id"] for c in selected})

    pb_row = conn.execute(
        """
        UPDATE performance_push_batch
           SET covered_ward_ids = %s,
               status = %s,
               item_count = %s,
               skipped_already_pushed_count = %s,
               total_workload_minutes = %s,
               total_performance_minutes = %s,
               total_allowance_cents = %s,
               total_delta_cents = %s,
               payload_sha256 = %s,
               payload_json = %s
         WHERE id = %s AND tenant_id = %s
         RETURNING *
        """,
        (
            covered_ward_ids,
            pb_status,
            len(selected),
            skipped,
            total_workload,
            total_perf,
            total_allowance,
            total_delta,
            payload_sha,
            Jsonb(payload_obj),
            pb_id,
            principal.tenant_id,
        ),
    ).fetchone()
    assert pb_row is not None

    conn.execute(
        """
        UPDATE integration_delivery_batch
           SET total_records = %s,
               accepted_records = %s,
               deduplicated_records = %s,
               summary_json = %s
         WHERE tenant_id = %s AND id = %s
        """,
        (
            len(candidates),
            len(selected),
            skipped,
            Jsonb(
                {
                    "performance_batch_id": str(pb_id),
                    "settlement_month": month,
                    "push_mode": push_mode,
                    "status": pb_status,
                    "contract_mode": contract_mode,
                }
            ),
            principal.tenant_id,
            delivery_row["id"],
        ),
    )

    audit.record(
        conn,
        request,
        _audit_scope(principal, ward_id),
        "integration.performance_push",
        "performance_push_batch",
        str(pb_id),
        {
            "batch_key": batch_key,
            "settlement_month": month,
            "caliber": caliber,
            "push_mode": push_mode,
            "item_count": len(selected),
            "skipped_already_pushed_count": skipped,
        },
    )
    return _perf_batch_out(pb_row, deduplicated=False)


def list_performance_batches(
    conn: Conn,
    principal: Principal,
    *,
    settlement_month: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    if principal.role != "nursing_dept":
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可查看绩效推送批次")
    clauses = ["tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if settlement_month:
        clauses.append("settlement_month = %s")
        params.append(settlement_month)
    params.append(min(max(limit, 1), 200))
    rows = conn.execute(
        trusted(
            f"SELECT * FROM performance_push_batch WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC LIMIT %s"
        ),
        tuple(params),
    ).fetchall()
    return [_perf_batch_out(r) for r in rows if _can_access_perf_batch(principal, r, write=False)]


def get_performance_batch(conn: Conn, principal: Principal, batch_id: uuid.UUID) -> dict[str, Any]:
    if principal.role != "nursing_dept":
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可查看绩效推送批次详情")
    row = conn.execute(
        "SELECT * FROM performance_push_batch WHERE tenant_id = %s AND id = %s",
        (principal.tenant_id, batch_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "INTEGRATION_BATCH_NOT_FOUND", "未找到指定的绩效推送批次")
    if not _can_access_perf_batch(principal, row, write=False):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前账号无权查看该范围的绩效推送批次")
    return _perf_batch_out(row)


def replay_performance_batch(
    conn: Conn,
    request: Request,
    principal: Principal,
    batch_id: uuid.UUID,
    *,
    replay_delivery_id: str | None = None,
) -> dict[str, Any]:
    _require_nursing_dept_pc(request, principal, "绩效批次重放")
    orig = conn.execute(
        "SELECT * FROM performance_push_batch WHERE tenant_id = %s AND id = %s FOR UPDATE",
        (principal.tenant_id, batch_id),
    ).fetchone()
    if orig is None:
        raise ApiError(404, "INTEGRATION_BATCH_NOT_FOUND", "未找到指定的绩效推送批次")
    if not _can_access_perf_batch(principal, orig, write=True):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前账号无权重放该范围的绩效推送批次")

    del_id = (replay_delivery_id or "").strip()
    if not del_id:
        raise ApiError(
            400,
            "IDEMPOTENCY_KEY_REQUIRED",
            "绩效批次重放需要 Idempotency-Key 请求头",
            "每次显式重放请生成一个新的 Idempotency-Key",
        )
    next_count = int(orig["replay_count"]) + 1
    replay_batch, deduplicated = _claim_or_dedup_delivery_batch(
        conn,
        tenant_id=principal.tenant_id,
        interface_kind="performance_push",
        direction="outbound",
        contract_mode=str(orig["contract_mode"]),
        delivery_id=del_id,
        payload_sha256=str(orig["payload_sha256"]),
        scope_level=str(orig["scope_level"]),
        scope_id=orig["scope_id"],
        campus_id=orig["campus_id"],
        department_id=orig["department_id"],
        ward_id=orig["ward_id"],
        status="replayed",
        created_by=principal.user_id,
        replayed_from_batch_id=orig["delivery_batch_id"],
    )
    if deduplicated:
        return _perf_batch_out(orig, deduplicated=True)

    conn.execute(
        """
        UPDATE integration_delivery_batch
           SET total_records = %s, accepted_records = %s, summary_json = %s
         WHERE tenant_id = %s AND id = %s
        """,
        (
            int(orig["item_count"]),
            int(orig["item_count"]),
            Jsonb({"replayed_performance_batch_id": str(batch_id), "replay_no": next_count}),
            principal.tenant_id,
            replay_batch["id"],
        ),
    )

    updated = conn.execute(
        """
        UPDATE performance_push_batch
           SET replay_count = replay_count + 1,
               last_replayed_at = now(),
               status = 'replayed'
         WHERE tenant_id = %s AND id = %s
        RETURNING *
        """,
        (principal.tenant_id, batch_id),
    ).fetchone()
    assert updated is not None

    audit.record(
        conn,
        request,
        _audit_scope(principal, orig["ward_id"]),
        "integration.performance_replay",
        "performance_push_batch",
        str(batch_id),
        {
            "batch_key": str(orig["batch_key"]),
            "replay_delivery_id": del_id,
            "replay_count": int(updated["replay_count"]),
            "payload_sha256": str(updated["payload_sha256"]),
        },
    )
    return _perf_batch_out(updated, deduplicated=False)


def export_performance_batch_xlsx(
    conn: Conn, request: Request, principal: Principal, batch_id: uuid.UUID
) -> tuple[bytes, str]:
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    batch = get_performance_batch(conn, principal, batch_id)
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "绩效推送明细"

    headers = [
        "批次键",
        "结算月",
        "取数口径",
        "明细类型",
        "源记录 ID",
        "病区编码",
        "护士代号",
        "记录指纹",
        "明细载荷",
    ]
    append_safe_row(ws, headers)
    fill = PatternFill("solid", fgColor="E6F4FF")
    for idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=idx)
        c.font = Font(bold=True)
        c.fill = fill
        c.alignment = Alignment(horizontal="center")

    items = batch["payload"].get("items") or []
    for it in items:
        p = it.get("payload") or {}
        append_safe_row(
            ws,
            [
                batch["batch_key"],
                batch["settlement_month"],
                batch["caliber"],
                it["item_kind"],
                it["source_record_id"],
                p.get("ward_code", ""),
                p.get("staff_code", ""),
                it["record_fingerprint"],
                json.dumps(p, ensure_ascii=False, sort_keys=True),
            ],
        )

    ws_sum = wb.create_sheet("批次汇总")
    append_safe_row(ws_sum, ["指标", "数值"])
    append_safe_row(ws_sum, ["批次键", batch["batch_key"]])
    append_safe_row(ws_sum, ["合约模式", batch["contract_mode"]])
    append_safe_row(ws_sum, ["结算月", batch["settlement_month"]])
    append_safe_row(ws_sum, ["推送模式", batch["push_mode"]])
    append_safe_row(ws_sum, ["本次推送条数", batch["item_count"]])
    append_safe_row(ws_sum, ["已跳过重复条数", batch["skipped_already_pushed_count"]])
    append_safe_row(ws_sum, ["人力工时合计(分)", batch["total_workload_minutes"]])
    append_safe_row(ws_sum, ["绩效工时合计(分)", batch["total_performance_minutes"]])
    append_safe_row(ws_sum, ["基础夜班费合计(分)", batch["total_allowance_cents"]])
    append_safe_row(ws_sum, ["更正差额合计(分)", batch["total_delta_cents"]])
    append_safe_row(ws_sum, ["重放次数", batch["replay_count"]])
    append_safe_row(ws_sum, ["载荷指纹", batch["payload_sha256"]])

    buf = io.BytesIO()
    wb.save(buf)

    audit.record(
        conn,
        request,
        _audit_scope(principal),
        "integration.performance_export_xlsx",
        "performance_push_batch",
        str(batch_id),
        {"batch_key": batch["batch_key"], "item_count": batch["item_count"]},
    )
    filename = f"performance-{batch['settlement_month']}-{batch['batch_key']}.xlsx"
    return buf.getvalue(), filename
