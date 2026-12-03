"""5-type schedule change requests with version-drift, PC-only, and hard-rule guards (S35 AC-02)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date
from typing import Any

from fastapi import Request

from nsched_api import audit
from nsched_api.auth import Principal, WardScope, require_pc_channel
from nsched_api.db import Conn, Database
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.notifications import dispatch_change_request_bcc, dispatch_swap_peer_bcc
from nsched_api.domain.publishing import publish_roster_mutation
from nsched_api.domain.rosters import (
    VALID_SLOTS,
    check_float_out_edit_consistency,
    has_mutated_cross_ward_assignments,
    load_version,
    period_dates,
    version_assignments,
)
from nsched_api.domain.wards import lock_config
from nsched_api.errors import ApiError
from nsched_api.routes.periods import ensure_planned, load_period

CHANGE_REQUEST_TYPES = frozenset(
    {"roster_change", "overtime_comp", "shift_swap", "oncall_swap", "standalone_oncall"}
)
ONCALL_SLOTS = frozenset({"standby", "oncall_tier2", "oncall_tier3"})
COMP_MODES = frozenset({"overtime", "undertime", "comp_off"})

CHANGE_REQUEST_COLUMNS = (
    "r.id, r.ward_id, r.period_id, r.request_type, r.requester_staff_id, "
    "rs.code AS requester_staff_code, rs.name AS requester_staff_name, "
    "r.target_staff_id, ts.code AS target_staff_code, ts.name AS target_staff_name, "
    "r.target_date, r.end_date, r.base_roster_version, r.payload, r.note, r.status, "
    "r.submitted_by, r.submitted_at, r.decided_by, r.decided_at, r.decision_note, "
    "r.peer_responded_by, r.peer_responded_at, r.peer_note, r.auto_approved, "
    "r.applied_roster_version, r.version"
)

CHANGE_REQUEST_FROM = (
    "schedule_change_request r "
    "JOIN staff rs ON rs.id = r.requester_staff_id "
    "LEFT JOIN staff ts ON ts.id = r.target_staff_id"
)


def change_request_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "period_id": str(row["period_id"]),
        "request_type": row["request_type"],
        "requester_staff_id": str(row["requester_staff_id"]),
        "requester_staff_code": row["requester_staff_code"],
        "requester_staff_name": row["requester_staff_name"],
        "target_staff_id": str(row["target_staff_id"]) if row["target_staff_id"] else None,
        "target_staff_code": row["target_staff_code"],
        "target_staff_name": row["target_staff_name"],
        "target_date": row["target_date"].isoformat(),
        "end_date": row["end_date"].isoformat() if row["end_date"] else None,
        "base_roster_version": row["base_roster_version"],
        "payload": dict(row["payload"] or {}),
        "note": row["note"],
        "status": row["status"],
        "submitted_by": str(row["submitted_by"]),
        "submitted_at": row["submitted_at"].isoformat(),
        "decided_by": str(row["decided_by"]) if row["decided_by"] else None,
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
        "decision_note": row["decision_note"],
        "peer_responded_by": (
            str(row["peer_responded_by"]) if row.get("peer_responded_by") else None
        ),
        "peer_responded_at": (
            row["peer_responded_at"].isoformat() if row.get("peer_responded_at") else None
        ),
        "peer_note": row.get("peer_note"),
        "auto_approved": bool(row.get("auto_approved", False)),
        "applied_roster_version": row["applied_roster_version"],
        "version": row["version"],
    }


def load_change_request_row(conn: Conn, request_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        f"SELECT {CHANGE_REQUEST_COLUMNS} FROM {CHANGE_REQUEST_FROM} WHERE r.id = %s",
        (request_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", "没有找到这条班表变更申请")
    return row


def validate_change_request_payload(
    conn: Conn,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
    *,
    request_type: str,
    requester_staff_id: uuid.UUID,
    target_staff_id: uuid.UUID | None,
    target_date: date,
    end_date: date | None,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate type-specific payload fields and return normalized payload."""
    errors: list[dict[str, str]] = []
    if request_type not in CHANGE_REQUEST_TYPES:
        errors.append({"path": "request_type", "message": f"不支持的申请类型：{request_type}"})

    p_start: date = period["start_date"]
    p_end: date = period["end_date"]
    if not (p_start <= target_date <= p_end):
        errors.append({"path": "target_date", "message": "目标日期必须在排班周期内"})
    if end_date is not None:
        if end_date < target_date:
            errors.append({"path": "end_date", "message": "结束日期不能早于目标日期"})
        if end_date > p_end:
            errors.append({"path": "end_date", "message": "结束日期必须在排班周期内"})

    active_staff = {s["id"]: s for s in load_staff(conn, ward_id, include_archived=False)}
    if requester_staff_id not in active_staff:
        errors.append({"path": "requester_staff_id", "message": "申请人不是本科室在册人员"})

    active_shifts = {s["code"]: s for s in load_shift_types(conn, ward_id, include_archived=False)}
    norm: dict[str, Any] = dict(payload)

    if norm.get("is_external_support"):
        raise ApiError(
            403,
            "FORBIDDEN_EXTERNAL_SUPPORT",
            "不允许通过变更申请伪造跨区支援记录",
        )

    if "service_scope" in norm and norm["service_scope"] is not None:
        raw_scope = norm["service_scope"]
        if not isinstance(raw_scope, Mapping):
            errors.append(
                {
                    "path": "payload.service_scope",
                    "message": "service_scope 必须为包含 level 与 id 的对象",
                }
            )
        else:
            lvl = str(raw_scope.get("level") or "")
            sid_raw = raw_scope.get("id")
            if lvl not in ("ward", "department", "campus"):
                errors.append(
                    {
                        "path": "payload.service_scope.level",
                        "message": "service_scope.level 必须为 ward / department / campus",
                    }
                )
            if not isinstance(sid_raw, str) or not sid_raw.strip():
                errors.append(
                    {
                        "path": "payload.service_scope.id",
                        "message": "service_scope.id 必须为非空 UUID 字符串",
                    }
                )
            else:
                try:
                    uuid.UUID(sid_raw.strip())
                except ValueError:
                    errors.append(
                        {
                            "path": "payload.service_scope.id",
                            "message": f"service_scope.id 不是合法 UUID：{sid_raw}",
                        }
                    )
                else:
                    norm["service_scope"] = {"level": lvl, "id": sid_raw.strip()}

    if request_type == "roster_change":
        code = str(norm.get("shift_code") or "").strip()
        slot = str(norm.get("slot") or "primary")
        if not code or code not in active_shifts:
            errors.append({"path": "payload.shift_code", "message": f"无效的班种：{code}"})
        if slot not in VALID_SLOTS:
            errors.append({"path": "payload.slot", "message": f"无效的岗位：{slot}"})
        norm["shift_code"] = code
        norm["slot"] = slot
    elif request_type == "overtime_comp":
        delta = norm.get("delta_minutes")
        comp_mode = str(norm.get("comp_mode") or "overtime")
        if (
            not isinstance(delta, int)
            or isinstance(delta, bool)
            or delta == 0
            or not (-720 <= delta <= 720)
        ):
            errors.append(
                {
                    "path": "payload.delta_minutes",
                    "message": "加减班时长必须为 -720 至 720 之间的非零整数（分钟）",
                }
            )
        if comp_mode not in COMP_MODES:
            errors.append({"path": "payload.comp_mode", "message": f"无效的调休类型：{comp_mode}"})
        norm["comp_mode"] = comp_mode
    elif request_type == "shift_swap":
        if target_staff_id is None or target_staff_id == requester_staff_id:
            errors.append({"path": "target_staff_id", "message": "换班必须指定本科室另一名人员"})
        elif target_staff_id not in active_staff:
            errors.append({"path": "target_staff_id", "message": "换班对象不是本科室在册人员"})
        if norm.get("target_date_b") is not None:
            try:
                tb = date.fromisoformat(str(norm["target_date_b"]))
            except ValueError:
                errors.append(
                    {"path": "payload.target_date_b", "message": "对方换班日期格式不合法"}
                )
            else:
                if not (p_start <= tb <= p_end):
                    errors.append(
                        {"path": "payload.target_date_b", "message": "对方换班日期必须在周期内"}
                    )
                norm["target_date_b"] = tb.isoformat()
    elif request_type == "oncall_swap":
        if target_staff_id is None or target_staff_id == requester_staff_id:
            errors.append(
                {"path": "target_staff_id", "message": "值班调换必须指定本科室另一名人员"}
            )
        elif target_staff_id not in active_staff:
            errors.append({"path": "target_staff_id", "message": "值班调换对象不是本科室在册人员"})
        slot = str(norm.get("slot") or "")
        if slot not in ONCALL_SLOTS:
            errors.append(
                {
                    "path": "payload.slot",
                    "message": "值班调换的 slot 必须为 standby / oncall_tier2 / oncall_tier3",
                }
            )
        norm["slot"] = slot
    elif request_type == "standalone_oncall":
        code = str(norm.get("shift_code") or "").strip()
        slot = str(norm.get("slot") or "standby")
        if not code or code not in active_shifts:
            errors.append({"path": "payload.shift_code", "message": f"无效的班种：{code}"})
        if slot not in VALID_SLOTS:
            errors.append({"path": "payload.slot", "message": f"无效的岗位：{slot}"})
        norm["shift_code"] = code
        norm["slot"] = slot

    if errors:
        raise ApiError(
            422, "VALIDATION_FAILED", "班表变更申请内容不符合要求", "请按提示修改", errors
        )

    # R8-A P1-1: Reject change requests targeting cross-ward float-out or external-support slots
    # at submit time so single-ward requests cannot silently desynchronize two wards.
    if (
        request_type in ("roster_change", "shift_swap", "oncall_swap", "standalone_oncall")
        and period.get("id") is not None
    ):
        base_ver = int(period.get("published_version") or period.get("roster_version") or 0)
        if base_ver >= 1:
            base_row = load_version(conn, period["id"], base_ver)
            dates = period_dates(p_start, p_end)
            base_assignments = version_assignments(
                base_row, dates, ward_id, active_shifts, conn=conn
            )
            req_staff = active_staff.get(requester_staff_id)
            tgt_staff = active_staff.get(target_staff_id) if target_staff_id is not None else None
            if req_staff is not None:
                raw_next, _ = _apply_change_to_assignments(
                    request_type=request_type,
                    req_code=str(req_staff["code"]),
                    req_staff_id=requester_staff_id,
                    target_code=str(tgt_staff["code"]) if tgt_staff is not None else None,
                    target_staff_id=target_staff_id,
                    target_date=target_date,
                    payload=norm,
                    base_assignments=base_assignments,
                    ward_id=ward_id,
                )
                if has_mutated_cross_ward_assignments(ward_id, base_assignments, raw_next):
                    raise ApiError(
                        409,
                        "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED",
                        "该班次涉及跨区外派或跨区入援安排，单病区变更申请无法同步两区班表，请通过大科联合排班或同步调整两区",
                    )

    return norm


def _matches_local_staff_slot(
    item: Mapping[str, Any],
    *,
    staff_code: str,
    staff_id: uuid.UUID | None,
    day_iso: str,
    slot: str,
) -> bool:
    """Match a local-ward assignment by true identity, never touching external support."""
    if item.get("is_external_support"):
        return False
    if str(item["date"]) != day_iso or str(item.get("slot", "primary")) != slot:
        return False
    item_sid = item.get("staff_id")
    if staff_id is not None and item_sid is not None:
        return str(item_sid) == str(staff_id)
    return str(item["staff"]) == staff_code


def _apply_change_to_assignments(
    *,
    request_type: str,
    req_code: str,
    req_staff_id: uuid.UUID | None = None,
    target_code: str | None,
    target_staff_id: uuid.UUID | None = None,
    target_date: date,
    payload: Mapping[str, Any],
    base_assignments: list[dict[str, Any]],
    ward_id: uuid.UUID,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Return (candidate_raw_assignments, affected_slots_for_auth) preserving all other slots."""
    day_iso = target_date.isoformat()
    items = [dict(a) for a in base_assignments]
    affected: list[dict[str, str]] = []

    if request_type == "roster_change":
        slot = str(payload.get("slot") or "primary")
        shift_code = str(payload["shift_code"])
        items = [
            a
            for a in items
            if not _matches_local_staff_slot(
                a, staff_code=req_code, staff_id=req_staff_id, day_iso=day_iso, slot=slot
            )
        ]
        new_entry: dict[str, Any] = {
            "staff": req_code,
            "date": day_iso,
            "slot": slot,
            "shift_code": shift_code,
            "service_scope": payload.get("service_scope") or {"level": "ward", "id": str(ward_id)},
        }
        if req_staff_id is not None:
            new_entry["staff_id"] = str(req_staff_id)
        items.append(new_entry)
        affected.append({"staff": req_code, "date": day_iso, "slot": slot})

    elif request_type == "shift_swap":
        assert target_code is not None
        day_b_iso = str(payload.get("target_date_b") or day_iso)
        a_item = next(
            (
                a
                for a in items
                if _matches_local_staff_slot(
                    a, staff_code=req_code, staff_id=req_staff_id, day_iso=day_iso, slot="primary"
                )
            ),
            None,
        )
        b_item = next(
            (
                a
                for a in items
                if _matches_local_staff_slot(
                    a,
                    staff_code=target_code,
                    staff_id=target_staff_id,
                    day_iso=day_b_iso,
                    slot="primary",
                )
            ),
            None,
        )
        items = [
            a
            for a in items
            if not (
                _matches_local_staff_slot(
                    a, staff_code=req_code, staff_id=req_staff_id, day_iso=day_iso, slot="primary"
                )
                or _matches_local_staff_slot(
                    a,
                    staff_code=target_code,
                    staff_id=target_staff_id,
                    day_iso=day_b_iso,
                    slot="primary",
                )
            )
        ]
        if b_item is not None:
            swapped_a: dict[str, Any] = {
                "staff": req_code,
                "date": day_iso,
                "slot": "primary",
                "shift_code": str(b_item["shift_code"]),
                "service_scope": b_item.get("service_scope")
                or {"level": "ward", "id": str(ward_id)},
            }
            if req_staff_id is not None:
                swapped_a["staff_id"] = str(req_staff_id)
            items.append(swapped_a)
        if a_item is not None:
            swapped_b: dict[str, Any] = {
                "staff": target_code,
                "date": day_b_iso,
                "slot": "primary",
                "shift_code": str(a_item["shift_code"]),
                "service_scope": a_item.get("service_scope")
                or {"level": "ward", "id": str(ward_id)},
            }
            if target_staff_id is not None:
                swapped_b["staff_id"] = str(target_staff_id)
            items.append(swapped_b)
        affected.append({"staff": req_code, "date": day_iso, "slot": "primary"})
        affected.append({"staff": target_code, "date": day_b_iso, "slot": "primary"})

    elif request_type == "oncall_swap":
        assert target_code is not None
        slot = str(payload["slot"])
        a_items = [
            a
            for a in items
            if _matches_local_staff_slot(
                a, staff_code=req_code, staff_id=req_staff_id, day_iso=day_iso, slot=slot
            )
        ]
        b_items = [
            a
            for a in items
            if _matches_local_staff_slot(
                a, staff_code=target_code, staff_id=target_staff_id, day_iso=day_iso, slot=slot
            )
        ]
        items = [
            a
            for a in items
            if not (
                _matches_local_staff_slot(
                    a, staff_code=req_code, staff_id=req_staff_id, day_iso=day_iso, slot=slot
                )
                or _matches_local_staff_slot(
                    a, staff_code=target_code, staff_id=target_staff_id, day_iso=day_iso, slot=slot
                )
            )
        ]
        for b_it in b_items:
            oc_a: dict[str, Any] = {
                "staff": req_code,
                "date": day_iso,
                "slot": slot,
                "shift_code": str(b_it["shift_code"]),
                "service_scope": b_it.get("service_scope") or {"level": "ward", "id": str(ward_id)},
            }
            if req_staff_id is not None:
                oc_a["staff_id"] = str(req_staff_id)
            items.append(oc_a)
        for a_it in a_items:
            oc_b: dict[str, Any] = {
                "staff": target_code,
                "date": day_iso,
                "slot": slot,
                "shift_code": str(a_it["shift_code"]),
                "service_scope": a_it.get("service_scope") or {"level": "ward", "id": str(ward_id)},
            }
            if target_staff_id is not None:
                oc_b["staff_id"] = str(target_staff_id)
            items.append(oc_b)
        affected.append({"staff": req_code, "date": day_iso, "slot": slot})
        affected.append({"staff": target_code, "date": day_iso, "slot": slot})

    elif request_type == "standalone_oncall":
        slot = str(payload.get("slot") or "standby")
        shift_code = str(payload["shift_code"])
        items = [
            a
            for a in items
            if not _matches_local_staff_slot(
                a, staff_code=req_code, staff_id=req_staff_id, day_iso=day_iso, slot=slot
            )
        ]
        standalone_entry: dict[str, Any] = {
            "staff": req_code,
            "date": day_iso,
            "slot": slot,
            "shift_code": shift_code,
            "service_scope": payload.get("service_scope") or {"level": "ward", "id": str(ward_id)},
        }
        if req_staff_id is not None:
            standalone_entry["staff_id"] = str(req_staff_id)
        items.append(standalone_entry)
        affected.append({"staff": req_code, "date": day_iso, "slot": slot})

    return items, affected


def approve_change_request(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    request_id: uuid.UUID,
    expected_version: int,
    note: str | None,
) -> dict[str, Any]:
    """Approve a pending change request with version-drift, PC-only, and hard-rule checks."""
    lock_config(conn, scope.ward_id)
    period = load_period(conn, scope.ward_id, period_id, lock=True)
    ensure_planned(period)

    req = conn.execute(
        "SELECT * FROM schedule_change_request WHERE id = %s AND period_id = %s FOR UPDATE",
        (request_id, period_id),
    ).fetchone()
    if req is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", "没有找到这条班表变更申请")
    if req["status"] == "pending_peer":
        raise ApiError(
            409,
            "PEER_CONSENT_REQUIRED",
            "该换班申请尚未获得对方同事同意，暂不能审批",
            current_status=req["status"],
        )
    if req["status"] != "pending":
        raise ApiError(
            409,
            "REQUEST_STATE_CONFLICT",
            "该申请已处理或已撤回，不能重复审批",
            current_status=req["status"],
        )
    if req["version"] != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该申请已被他人修改，请刷新后重试",
            current_version=req["version"],
        )

    req_type = str(req["request_type"])

    # overtime_comp does not mutate roster cells: exempt from drift and PC-only checks
    if req_type == "overtime_comp":
        conn.execute(
            """
            UPDATE schedule_change_request
               SET status = 'approved', decided_by = %s, decided_at = now(),
                   decision_note = %s, version = version + 1
             WHERE id = %s AND version = %s
            """,
            (scope.principal.user_id, note, request_id, expected_version),
        )
        out = load_change_request_row(conn, request_id)
        audit.record(
            conn,
            request,
            scope,
            "change_request.approve",
            "schedule_change_request",
            str(request_id),
            {"request_type": req_type, "applied_roster_version": None},
        )
        dispatch_change_request_bcc(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            req_row=out,
            decision="approved",
            created_by=scope.principal.user_id,
        )
        from nsched_api.domain.work_hours import record_overtime_comp_hours

        record_overtime_comp_hours(
            conn,
            scope.tenant_id,
            scope.ward_id,
            out,
            scope.principal.user_id,
        )
        return change_request_out(out)

    # 4 roster-mutating types
    was_published = period["published_version"] is not None
    if was_published:
        require_pc_channel(request)
        if not scope.principal.can_publish_ward(scope.ward_id):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权审批已发布班表的变更申请")
        if period["roster_version"] != period["published_version"]:
            raise ApiError(
                409,
                "UNPUBLISHED_CHANGES",
                "当前有未发布的修改，请先处理后再审批",
                current_version=period["roster_version"],
            )

    auth_version = int(period["published_version"] or period["roster_version"] or 0)
    if auth_version < 1:
        raise ApiError(409, "NO_ROSTER", "这个周期还没有班表")
    if auth_version != int(req["base_roster_version"]):
        raise ApiError(
            409,
            "ROSTER_VERSION_DRIFT",
            "审批期间班表权威版本已变化，不能基于旧版本生效",
            "请确认最新班表后重新提交申请",
            base_roster_version=int(req["base_roster_version"]),
            current_version=auth_version,
        )

    base_row = load_version(conn, period_id, auth_version)
    dates = period_dates(period["start_date"], period["end_date"])
    active_staff = load_staff(conn, scope.ward_id, include_archived=False)
    staff_by_id = {s["id"]: s for s in active_staff}
    staff_codes = {s["code"] for s in active_staff}
    shift_by_code = {
        s["code"]: s for s in load_shift_types(conn, scope.ward_id, include_archived=False)
    }

    req_staff = staff_by_id.get(req["requester_staff_id"])
    if req_staff is None:
        raise ApiError(422, "VALIDATION_FAILED", "申请人已不在本科室在册名单中")
    target_code = None
    if req["target_staff_id"] is not None:
        tgt_staff = staff_by_id.get(req["target_staff_id"])
        if tgt_staff is None:
            raise ApiError(422, "VALIDATION_FAILED", "换班对象已不在本科室在册名单中")
        target_code = str(tgt_staff["code"])

    base_assignments = version_assignments(base_row, dates, scope.ward_id, shift_by_code, conn=conn)
    raw_next_assignments, affected_slots = _apply_change_to_assignments(
        request_type=req_type,
        req_code=str(req_staff["code"]),
        req_staff_id=req["requester_staff_id"],
        target_code=target_code,
        target_staff_id=req["target_staff_id"],
        target_date=req["target_date"],
        payload=req["payload"] or {},
        base_assignments=base_assignments,
        ward_id=scope.ward_id,
    )
    check_float_out_edit_consistency(
        conn,
        ward_id=scope.ward_id,
        principal=scope.principal,
        parent_assignments=base_assignments,
        incoming_assignments=raw_next_assignments,
        staff_id_by_code={str(s["code"]): s["id"] for s in active_staff},
    )

    version_source = "swap" if req_type in ("shift_swap", "oncall_swap") else "manual"
    new_version, _, _ = publish_roster_mutation(
        conn,
        request,
        scope,
        period=period,
        base_row=base_row,
        base_assignments=base_assignments,
        raw_next_assignments=raw_next_assignments,
        affected_slots=affected_slots,
        dates=dates,
        staff_codes=staff_codes,
        shift_by_code=shift_by_code,
        version_source=version_source,
        was_published=was_published,
        auth_version=auth_version,
        note=note or req["note"],
        rule_violation_code="CHANGE_RULE_VIOLATION",
        rule_violation_message="该变更申请生效后会违反排班硬规则",
        invalidation_reason="change_request_applied",
    )

    conn.execute(
        """
        UPDATE schedule_change_request
           SET status = 'approved', decided_by = %s, decided_at = now(),
               decision_note = %s, applied_roster_version = %s, version = version + 1
         WHERE id = %s AND version = %s
        """,
        (scope.principal.user_id, note, new_version, request_id, expected_version),
    )
    out = load_change_request_row(conn, request_id)
    audit.record(
        conn,
        request,
        scope,
        "change_request.approve",
        "schedule_change_request",
        str(request_id),
        {"request_type": req_type, "applied_roster_version": new_version},
    )
    dispatch_change_request_bcc(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        req_row=out,
        decision="approved",
        created_by=scope.principal.user_id,
    )
    return change_request_out(out)


class _AutoApproveFallback(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def attempt_auto_approve_swap(
    db: Database,
    *,
    request: Request,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
    request_id: uuid.UUID,
    expected_version: int,
    actor_user_id: uuid.UUID,
    actor_display_name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Attempt controlled worker-tx auto-approval of a peer-accepted shift_swap (S43 AC-02).

    Returns ``(approved_body, None)`` on clean 0-violation auto-apply, or
    ``(None, fallback_reason)`` after rolling back the worker tx so the request stays ``pending``.
    """
    worker_principal = Principal(
        user_id=actor_user_id,
        tenant_id=tenant_id,
        role="worker",
        display_name=actor_display_name,
        read_ward_ids=frozenset({ward_id}),
        write_ward_ids=frozenset({ward_id}),
    )
    worker_scope = WardScope(worker_principal, ward_id)

    try:
        with db.tx(
            tenant_id,
            read_ward_ids=(ward_id,),
            write_ward_ids=(ward_id,),
            actor_role="worker",
            actor_user_id=actor_user_id,
        ) as wconn:
            lock_config(wconn, ward_id)
            ward_row = wconn.execute(
                "SELECT swap_auto_approve_enabled FROM ward WHERE id = %s",
                (ward_id,),
            ).fetchone()
            if ward_row is None or not ward_row["swap_auto_approve_enabled"]:
                raise _AutoApproveFallback("病区未开启合规换班免审批，已转交护士长人工审批")

            period = load_period(wconn, ward_id, period_id, lock=True)
            ensure_planned(period)

            req = wconn.execute(
                "SELECT * FROM schedule_change_request WHERE id = %s AND period_id = %s FOR UPDATE",
                (request_id, period_id),
            ).fetchone()
            if (
                req is None
                or req["request_type"] != "shift_swap"
                or req["status"] != "pending"
                or req["peer_responded_by"] is None
                or int(req["version"]) != expected_version
            ):
                raise _AutoApproveFallback("换班申请状态已变更，已转交护士长人工审批")

            was_published = period["published_version"] is not None
            if was_published and period["roster_version"] != period["published_version"]:
                raise _AutoApproveFallback("当前存在未发布的班表草稿，已转交护士长人工审批")

            auth_version = int(period["published_version"] or period["roster_version"] or 0)
            if auth_version < 1:
                raise _AutoApproveFallback("该周期尚未生成班表，已转交护士长人工审批")
            if auth_version != int(req["base_roster_version"]):
                raise _AutoApproveFallback("班表权威版本已变化，已转交护士长人工审批")

            base_row = load_version(wconn, period_id, auth_version)
            dates = period_dates(period["start_date"], period["end_date"])
            active_staff = load_staff(wconn, ward_id, include_archived=False)
            staff_by_id = {s["id"]: s for s in active_staff}
            staff_codes = {s["code"] for s in active_staff}
            shift_by_code = {
                s["code"]: s for s in load_shift_types(wconn, ward_id, include_archived=False)
            }

            req_staff = staff_by_id.get(req["requester_staff_id"])
            tgt_staff = staff_by_id.get(req["target_staff_id"]) if req["target_staff_id"] else None
            if req_staff is None or tgt_staff is None:
                raise _AutoApproveFallback("换班人员在册状态已变化，已转交护士长人工审批")

            base_assignments = version_assignments(
                base_row, dates, ward_id, shift_by_code, conn=wconn
            )
            raw_next_assignments, affected_slots = _apply_change_to_assignments(
                request_type="shift_swap",
                req_code=str(req_staff["code"]),
                req_staff_id=req["requester_staff_id"],
                target_code=str(tgt_staff["code"]),
                target_staff_id=req["target_staff_id"],
                target_date=req["target_date"],
                payload=req["payload"] or {},
                base_assignments=base_assignments,
                ward_id=ward_id,
            )

            if has_mutated_cross_ward_assignments(ward_id, base_assignments, raw_next_assignments):
                raise _AutoApproveFallback(
                    "涉及跨区外派或跨区入援班次，不能自动生效，已转交护士长人工审批"
                )

            try:
                new_version, _, _ = publish_roster_mutation(
                    wconn,
                    request,
                    worker_scope,
                    period=period,
                    base_row=base_row,
                    base_assignments=base_assignments,
                    raw_next_assignments=raw_next_assignments,
                    affected_slots=affected_slots,
                    dates=dates,
                    staff_codes=staff_codes,
                    shift_by_code=shift_by_code,
                    version_source="swap",
                    was_published=was_published,
                    auth_version=auth_version,
                    note=req["peer_note"] or req["note"] or "合规换班自动生效",
                    rule_violation_code="CHANGE_RULE_VIOLATION",
                    rule_violation_message="换班后会违反排班硬规则",
                    invalidation_reason="swap_auto_approved",
                    skip_external_sync=True,
                )
            except ApiError as exc:
                reason = exc.title
                if exc.code == "CHANGE_RULE_VIOLATION":
                    reason = "换班后存在排班硬规则违规，已自动降级为待护士长人工审批"
                elif exc.code == "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED":
                    reason = "涉及跨区外派或跨区入援班次，已自动降级为待护士长人工审批"
                elif exc.code == "SUPPORT_AUTHORIZATION_REVOKED":
                    reason = "存在失效的跨区支援授权，已自动降级为待护士长人工审批"
                elif exc.code == "WEEK1_DEPENDENCY_STALE":
                    reason = "前置周班表已更新，已自动降级为待护士长人工审批"
                raise _AutoApproveFallback(reason) from exc

            wconn.execute(
                """
                UPDATE schedule_change_request
                   SET status = 'approved',
                       auto_approved = true,
                       decided_at = now(),
                       decision_note = '合规换班自动生效',
                       applied_roster_version = %s,
                       version = version + 1
                 WHERE id = %s AND version = %s
                """,
                (new_version, request_id, expected_version),
            )
            out = load_change_request_row(wconn, request_id)
            audit.record(
                wconn,
                request,
                worker_scope,
                "change_request.auto_approve",
                "schedule_change_request",
                str(request_id),
                {"request_type": "shift_swap", "applied_roster_version": new_version},
            )
            dispatch_swap_peer_bcc(
                wconn,
                tenant_id=tenant_id,
                ward_id=ward_id,
                req_row=out,
                event_type="swap_auto_approved",
                created_by=actor_user_id,
            )
            return change_request_out(out) | {"auto_approve_fallback_reason": None}, None
    except _AutoApproveFallback as fb:
        return None, fb.reason
