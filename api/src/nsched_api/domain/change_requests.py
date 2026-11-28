"""5-type schedule change requests with version-drift, PC-only, and hard-rule guards (S35 AC-02)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date
from typing import Any

from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import WardScope, require_pc_channel
from nsched_api.db import Conn
from nsched_api.domain.approvals import invalidate_dependent_week_approvals
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.notifications import dispatch_change_request_bcc
from nsched_api.domain.org import ward_topology, writable_ward_departments
from nsched_api.domain.publishing import (
    changes_between,
    changes_between_assignments,
    check_publishable,
)
from nsched_api.domain.rosters import (
    VALID_SLOTS,
    cells_to_roster,
    has_non_primary_or_multi,
    insert_version,
    load_version,
    move_head,
    period_dates,
    project_primary_cells,
    resolve_assignments,
    version_assignments,
)
from nsched_api.domain.snapshot import build
from nsched_api.domain.wards import lock_config
from nsched_api.domain.week_dependency import (
    raise_if_week1_dependency_stale,
    resolve_prev_week_dependency,
)
from nsched_api.domain.workbench import validation
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.jobs import store_input, validated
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
    return norm


def _apply_change_to_assignments(
    *,
    request_type: str,
    req_code: str,
    target_code: str | None,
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
            if not (
                str(a["staff"]) == req_code
                and str(a["date"]) == day_iso
                and str(a.get("slot", "primary")) == slot
            )
        ]
        items.append(
            {
                "staff": req_code,
                "date": day_iso,
                "slot": slot,
                "shift_code": shift_code,
                "service_scope": payload.get("service_scope")
                or {"level": "ward", "id": str(ward_id)},
            }
        )
        affected.append({"staff": req_code, "date": day_iso, "slot": slot})

    elif request_type == "shift_swap":
        assert target_code is not None
        day_b_iso = str(payload.get("target_date_b") or day_iso)
        a_item = next(
            (
                a
                for a in items
                if str(a["staff"]) == req_code
                and str(a["date"]) == day_iso
                and str(a.get("slot", "primary")) == "primary"
            ),
            None,
        )
        b_item = next(
            (
                a
                for a in items
                if str(a["staff"]) == target_code
                and str(a["date"]) == day_b_iso
                and str(a.get("slot", "primary")) == "primary"
            ),
            None,
        )
        items = [
            a
            for a in items
            if not (
                (
                    str(a["staff"]) == req_code
                    and str(a["date"]) == day_iso
                    and str(a.get("slot", "primary")) == "primary"
                )
                or (
                    str(a["staff"]) == target_code
                    and str(a["date"]) == day_b_iso
                    and str(a.get("slot", "primary")) == "primary"
                )
            )
        ]
        if b_item is not None:
            items.append(
                {
                    "staff": req_code,
                    "date": day_iso,
                    "slot": "primary",
                    "shift_code": str(b_item["shift_code"]),
                    "service_scope": b_item.get("service_scope")
                    or {"level": "ward", "id": str(ward_id)},
                }
            )
        if a_item is not None:
            items.append(
                {
                    "staff": target_code,
                    "date": day_b_iso,
                    "slot": "primary",
                    "shift_code": str(a_item["shift_code"]),
                    "service_scope": a_item.get("service_scope")
                    or {"level": "ward", "id": str(ward_id)},
                }
            )
        affected.append({"staff": req_code, "date": day_iso, "slot": "primary"})
        affected.append({"staff": target_code, "date": day_b_iso, "slot": "primary"})

    elif request_type == "oncall_swap":
        assert target_code is not None
        slot = str(payload["slot"])
        a_items = [
            a
            for a in items
            if str(a["staff"]) == req_code
            and str(a["date"]) == day_iso
            and str(a.get("slot", "primary")) == slot
        ]
        b_items = [
            a
            for a in items
            if str(a["staff"]) == target_code
            and str(a["date"]) == day_iso
            and str(a.get("slot", "primary")) == slot
        ]
        items = [
            a
            for a in items
            if not (
                str(a["date"]) == day_iso
                and str(a.get("slot", "primary")) == slot
                and str(a["staff"]) in (req_code, target_code)
            )
        ]
        for b_it in b_items:
            items.append(
                {
                    "staff": req_code,
                    "date": day_iso,
                    "slot": slot,
                    "shift_code": str(b_it["shift_code"]),
                    "service_scope": b_it.get("service_scope")
                    or {"level": "ward", "id": str(ward_id)},
                }
            )
        for a_it in a_items:
            items.append(
                {
                    "staff": target_code,
                    "date": day_iso,
                    "slot": slot,
                    "shift_code": str(a_it["shift_code"]),
                    "service_scope": a_it.get("service_scope")
                    or {"level": "ward", "id": str(ward_id)},
                }
            )
        affected.append({"staff": req_code, "date": day_iso, "slot": slot})
        affected.append({"staff": target_code, "date": day_iso, "slot": slot})

    elif request_type == "standalone_oncall":
        slot = str(payload.get("slot") or "standby")
        shift_code = str(payload["shift_code"])
        items = [
            a
            for a in items
            if not (
                str(a["staff"]) == req_code
                and str(a["date"]) == day_iso
                and str(a.get("slot", "primary")) == slot
            )
        ]
        items.append(
            {
                "staff": req_code,
                "date": day_iso,
                "slot": slot,
                "shift_code": shift_code,
                "service_scope": payload.get("service_scope")
                or {"level": "ward", "id": str(ward_id)},
            }
        )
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

    base_assignments = version_assignments(base_row, dates, scope.ward_id, shift_by_code)
    raw_next_assignments, affected_slots = _apply_change_to_assignments(
        request_type=req_type,
        req_code=str(req_staff["code"]),
        target_code=target_code,
        target_date=req["target_date"],
        payload=req["payload"] or {},
        base_assignments=base_assignments,
        ward_id=scope.ward_id,
    )

    version_source = "swap" if req_type in ("shift_swap", "oncall_swap") else "manual"
    topology = ward_topology(conn, scope.ward_id)
    ward_depts = writable_ward_departments(conn, scope.principal)
    resolved_assignments = resolve_assignments(
        raw_next_assignments,
        ward_id=scope.ward_id,
        dates=dates,
        staff_codes=staff_codes,
        shift_by_code=shift_by_code,
        principal=scope.principal,
        topology=topology,
        ward_departments=ward_depts,
        parent_assignments=base_assignments,
        source=version_source,
        period_start=period["start_date"],
    )
    candidate_cells = project_primary_cells(
        resolved_assignments, dates, staff_codes=sorted(set(base_row["cells"]) | staff_codes)
    )

    # Full independent hard-rule check (pregnancy, 48h night interval, monthly night cap, etc.)
    try:
        check_publishable(
            conn, scope.ward_id, period, candidate_cells, assignments=resolved_assignments
        )
    except ApiError as exc:
        if exc.code == "PUBLISH_BLOCKED":
            raise ApiError(
                422,
                "CHANGE_RULE_VIOLATION",
                "该变更申请生效后会违反排班硬规则",
                exc.detail,
                errors=exc.errors,
            ) from exc
        raise

    raise_if_week1_dependency_stale(conn, scope.ward_id, base_row, None)

    snap = build(conn, scope.ward_id, period)
    problem = validated(snap, "请先修正配置")
    input_row = store_input(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        period_id=period_id,
        snap=snap,
        detail="请先修正配置",
    )
    checked = validation(
        problem,
        cells_to_roster(candidate_cells, period["start_date"]),
        assignments=resolved_assignments,
        ward_id=scope.ward_id,
        conn=conn,
    )
    dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
    sources = {s: dict(d) for s, d in (base_row.get("cell_sources") or {}).items()}
    for aff in affected_slots:
        if aff["slot"] == "primary":
            sources.setdefault(aff["staff"], {})[aff["date"]] = version_source

    new_version = insert_version(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        period_id=period_id,
        source=version_source,
        cells=candidate_cells,
        input_row=input_row,
        hard_violations=checked["hard_violations"],
        parent_version=auth_version,
        cell_sources=sources,
        locks=base_row["locks"],
        created_by=scope.principal.user_id,
        note=note or req["note"],
        change_authorization={
            "base_version": auth_version,
            "assignments": affected_slots,
        },
        assignments=resolved_assignments,
        has_multi_assignments=has_non_primary_or_multi(resolved_assignments),
        depends_on_period_id=dep.period_id if dep is not None else None,
        depends_on_version=dep.version if dep is not None else None,
        depends_on_published_version=dep.published_version if dep is not None else None,
        depends_on_fingerprint=dep.fingerprint if dep is not None else None,
    )
    assert move_head(conn, period_id, int(period["roster_version"]), new_version)

    if was_published:
        if base_row.get("assignments") is not None:
            changes = changes_between_assignments(base_assignments, resolved_assignments)
        else:
            changes = changes_between(period["start_date"], base_row["cells"], candidate_cells)
        notify = sorted({c["staff"] for c in changes})
        pub_kind = "swap" if version_source == "swap" else "change"
        conn.execute(
            """
            INSERT INTO roster_publication
                (id, tenant_id, ward_id, period_id, version, kind, previous_version,
                 changes, notify, note, published_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                period_id,
                new_version,
                pub_kind,
                auth_version,
                Jsonb(changes),
                notify,
                note or req["note"],
                scope.principal.user_id,
            ),
        )
        conn.execute(
            "UPDATE schedule_period SET published_version = %s WHERE id = %s",
            (new_version, period_id),
        )
        invalidate_dependent_week_approvals(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            week1_period_id=period_id,
            new_published_version=new_version,
            request=request,
            scope=scope,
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
