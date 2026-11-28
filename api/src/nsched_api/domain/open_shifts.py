"""4-state open shift claiming (open -> claimed -> approved -> closed) (S35 AC-04)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date
from typing import Any

import psycopg
from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import WardScope, require_pc_channel
from nsched_api.db import Conn
from nsched_api.domain.approvals import invalidate_dependent_week_approvals
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.notifications import dispatch_open_shift_bcc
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

OPEN_SHIFT_COLUMNS = (
    "o.id, o.ward_id, o.period_id, o.work_date, o.shift_code, o.slot, "
    "o.source_staff_id, ss.code AS source_staff_code, ss.name AS source_staff_name, "
    "o.base_roster_version, o.note, o.status, o.created_by, o.created_at, "
    "o.claimed_by_staff_id, cs.code AS claimed_by_staff_code, cs.name AS claimed_by_staff_name, "
    "o.claimed_by_user_id, o.claimed_at, o.approved_by, o.approved_at, "
    "o.applied_roster_version, o.closed_by, o.closed_at, o.close_reason, o.version"
)

OPEN_SHIFT_FROM = (
    "open_shift o "
    "LEFT JOIN staff ss ON ss.id = o.source_staff_id "
    "LEFT JOIN staff cs ON cs.id = o.claimed_by_staff_id"
)


def _transition_history(row: Mapping[str, Any]) -> list[str]:
    history = ["open"]
    if row.get("claimed_at") is not None or row["status"] in ("claimed", "approved"):
        history.append("claimed")
    if row.get("approved_at") is not None or row["status"] == "approved":
        history.append("approved")
    if row["status"] == "closed":
        history.append("closed")
    return history


def open_shift_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "period_id": str(row["period_id"]),
        "work_date": row["work_date"].isoformat(),
        "shift_code": row["shift_code"],
        "slot": row["slot"],
        "source_staff_id": str(row["source_staff_id"]) if row["source_staff_id"] else None,
        "source_staff_code": row["source_staff_code"],
        "source_staff_name": row["source_staff_name"],
        "base_roster_version": row["base_roster_version"],
        "note": row["note"],
        "status": row["status"],
        "created_by": str(row["created_by"]),
        "created_at": row["created_at"].isoformat(),
        "claimed_by_staff_id": (
            str(row["claimed_by_staff_id"]) if row["claimed_by_staff_id"] else None
        ),
        "claimed_by_staff_code": row["claimed_by_staff_code"],
        "claimed_by_staff_name": row["claimed_by_staff_name"],
        "claimed_at": row["claimed_at"].isoformat() if row["claimed_at"] else None,
        "approved_by": str(row["approved_by"]) if row["approved_by"] else None,
        "approved_at": row["approved_at"].isoformat() if row["approved_at"] else None,
        "applied_roster_version": row["applied_roster_version"],
        "closed_by": str(row["closed_by"]) if row["closed_by"] else None,
        "closed_at": row["closed_at"].isoformat() if row["closed_at"] else None,
        "close_reason": row["close_reason"],
        "version": row["version"],
        "transition_history": _transition_history(row),
    }


def load_open_shift_row(conn: Conn, open_shift_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        f"SELECT {OPEN_SHIFT_COLUMNS} FROM {OPEN_SHIFT_FROM} WHERE o.id = %s",
        (open_shift_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "OPEN_SHIFT_NOT_FOUND", "没有找到这条开放班记录")
    return row


def create_open_shift(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    work_date: date,
    shift_code: str,
    slot: str,
    source_staff_id: uuid.UUID | None,
    note: str | None,
) -> dict[str, Any]:
    period = load_period(conn, scope.ward_id, period_id, lock=True)
    ensure_planned(period)
    base_ver = int(period["published_version"] or period["roster_version"] or 0)
    if base_ver < 1:
        raise ApiError(409, "NO_ROSTER", "该排班周期尚未生成班表，暂不能发布开放班")

    errors: list[dict[str, str]] = []
    if not (period["start_date"] <= work_date <= period["end_date"]):
        errors.append({"path": "work_date", "message": "开放班日期必须在排班周期内"})
    if slot not in VALID_SLOTS:
        errors.append({"path": "slot", "message": f"不支持的岗位：{slot}"})
    active_shifts = {
        s["code"] for s in load_shift_types(conn, scope.ward_id, include_archived=False)
    }
    if shift_code not in active_shifts:
        errors.append({"path": "shift_code", "message": f"未知班种：{shift_code}"})
    if source_staff_id is not None:
        active_staff_ids = {
            s["id"] for s in load_staff(conn, scope.ward_id, include_archived=False)
        }
        if source_staff_id not in active_staff_ids:
            errors.append({"path": "source_staff_id", "message": "原班次人员不在本科室在册名单中"})
    if errors:
        raise ApiError(422, "VALIDATION_FAILED", "开放班信息不符合要求", "请按提示修改", errors)

    open_shift_id = uuid7()
    try:
        conn.execute(
            """
            INSERT INTO open_shift
                (id, tenant_id, ward_id, period_id, work_date, shift_code, slot,
                 source_staff_id, base_roster_version, note, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                open_shift_id,
                scope.tenant_id,
                scope.ward_id,
                period_id,
                work_date,
                shift_code,
                slot,
                source_staff_id,
                base_ver,
                note,
                scope.principal.user_id,
            ),
        )
    except psycopg.errors.UniqueViolation as exc:
        raise ApiError(
            409,
            "OPEN_SHIFT_DUPLICATE",
            "该日期班次岗位已存在未关闭的开放班",
            "请勿重复发布同一空缺开放班",
        ) from exc

    row = load_open_shift_row(conn, open_shift_id)
    audit.record(
        conn,
        request,
        scope,
        "open_shift.create",
        "open_shift",
        str(open_shift_id),
        {"work_date": work_date.isoformat(), "shift_code": shift_code, "slot": slot},
    )
    return open_shift_out(row)


def claim_open_shift(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    expected_version: int,
) -> dict[str, Any]:
    if not scope.principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅在册护士可自助认领开放班")
    if scope.principal.staff_id is None:
        raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成实名绑定后再认领开放班")

    period = load_period(conn, scope.ward_id, period_id, lock=False)
    ensure_planned(period)

    active_staff = conn.execute(
        "SELECT 1 FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
        (scope.principal.staff_id, scope.ward_id),
    ).fetchone()
    if active_staff is None:
        raise ApiError(403, "FORBIDDEN", "您不在本科室在册名单中，不能认领开放班")

    existing = conn.execute(
        "SELECT status, version FROM open_shift WHERE id = %s AND period_id = %s FOR UPDATE",
        (open_shift_id, period_id),
    ).fetchone()
    if existing is None:
        # Re-read without FOR UPDATE (SELECT RLS) to distinguish concurrent claim from 404
        existing = conn.execute(
            "SELECT status, version FROM open_shift WHERE id = %s AND period_id = %s",
            (open_shift_id, period_id),
        ).fetchone()
    if existing is None:
        raise ApiError(404, "OPEN_SHIFT_NOT_FOUND", "没有找到这条开放班记录")
    if existing["status"] != "open":
        raise ApiError(
            409,
            "OPEN_SHIFT_ALREADY_CLAIMED",
            "该开放班已被他人认领或已关闭",
            current_status=existing["status"],
        )
    if existing["version"] != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "开放班状态已更新，请刷新后重试",
            current_version=existing["version"],
        )

    updated = conn.execute(
        """
        UPDATE open_shift
           SET status = 'claimed',
               claimed_by_staff_id = %s,
               claimed_by_user_id = %s,
               claimed_at = now(),
               version = version + 1
         WHERE id = %s AND period_id = %s AND status = 'open' AND version = %s
         RETURNING id
        """,
        (
            scope.principal.staff_id,
            scope.principal.user_id,
            open_shift_id,
            period_id,
            expected_version,
        ),
    ).fetchone()
    if updated is None:
        raise ApiError(409, "OPEN_SHIFT_ALREADY_CLAIMED", "该开放班已被他人认领")

    row = load_open_shift_row(conn, open_shift_id)
    audit.record(
        conn,
        request,
        scope,
        "open_shift.claim",
        "open_shift",
        str(open_shift_id),
        {"claimed_by_staff_id": str(scope.principal.staff_id)},
    )
    return open_shift_out(row)


def withdraw_open_shift_claim(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    expected_version: int,
) -> dict[str, Any]:
    if scope.principal.is_nurse:
        if scope.principal.staff_id is None:
            raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成实名绑定")
        period = load_period(conn, scope.ward_id, period_id, lock=False)
    else:
        if not scope.principal.can_write_ward(scope.ward_id):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能释放认领")
        period = load_period(conn, scope.ward_id, period_id, lock=True)
    ensure_planned(period)

    existing = conn.execute(
        "SELECT status, version, claimed_by_staff_id FROM open_shift "
        "WHERE id = %s AND period_id = %s FOR UPDATE",
        (open_shift_id, period_id),
    ).fetchone()
    if existing is None:
        existing = conn.execute(
            "SELECT status, version, claimed_by_staff_id FROM open_shift "
            "WHERE id = %s AND period_id = %s",
            (open_shift_id, period_id),
        ).fetchone()
    if existing is None:
        raise ApiError(404, "OPEN_SHIFT_NOT_FOUND", "没有找到这条开放班记录")
    if existing["status"] != "claimed":
        raise ApiError(
            409,
            "OPEN_SHIFT_STATE_CONFLICT",
            "只有已认领状态的开放班可以撤回认领",
            current_status=existing["status"],
        )
    if scope.principal.is_nurse and existing["claimed_by_staff_id"] != scope.principal.staff_id:
        raise ApiError(403, "FORBIDDEN", "只能撤回本人认领的开放班")
    if existing["version"] != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "开放班状态已更新，请刷新后重试",
            current_version=existing["version"],
        )

    conn.execute(
        """
        UPDATE open_shift
           SET status = 'open',
               claimed_by_staff_id = NULL,
               claimed_by_user_id = NULL,
               claimed_at = NULL,
               version = version + 1
         WHERE id = %s AND period_id = %s AND status = 'claimed' AND version = %s
        """,
        (open_shift_id, period_id, expected_version),
    )
    row = load_open_shift_row(conn, open_shift_id)
    audit.record(
        conn,
        request,
        scope,
        "open_shift.withdraw_claim",
        "open_shift",
        str(open_shift_id),
    )
    return open_shift_out(row)


def approve_open_shift(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    expected_version: int,
    auto_close: bool = True,
    note: str | None = None,
    service_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    lock_config(conn, scope.ward_id)
    period = load_period(conn, scope.ward_id, period_id, lock=True)
    ensure_planned(period)

    os_row = conn.execute(
        "SELECT * FROM open_shift WHERE id = %s AND period_id = %s FOR UPDATE",
        (open_shift_id, period_id),
    ).fetchone()
    if os_row is None:
        raise ApiError(404, "OPEN_SHIFT_NOT_FOUND", "没有找到这条开放班记录")
    if os_row["status"] != "claimed" or os_row["claimed_by_staff_id"] is None:
        raise ApiError(
            409,
            "OPEN_SHIFT_STATE_CONFLICT",
            "仅已认领状态的开放班可以审批通过",
            current_status=os_row["status"],
        )
    if os_row["version"] != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "开放班状态已更新，请刷新后重试",
            current_version=os_row["version"],
        )

    was_published = period["published_version"] is not None
    if was_published:
        require_pc_channel(request)
        if not scope.principal.can_publish_ward(scope.ward_id):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权审批已发布班表的开放班认领")
        if period["roster_version"] != period["published_version"]:
            raise ApiError(
                409,
                "UNPUBLISHED_CHANGES",
                "当前有未发布的修改，请先处理后再审批开放班",
                current_version=period["roster_version"],
            )

    auth_version = int(period["published_version"] or period["roster_version"] or 0)
    if auth_version < 1:
        raise ApiError(409, "NO_ROSTER", "这个周期还没有班表")
    if auth_version != int(os_row["base_roster_version"]):
        raise ApiError(
            409,
            "ROSTER_VERSION_DRIFT",
            "审批期间班表权威版本已变化，请确认最新班表后重新处理",
            base_roster_version=int(os_row["base_roster_version"]),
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

    claimant = staff_by_id.get(os_row["claimed_by_staff_id"])
    if claimant is None:
        raise ApiError(422, "VALIDATION_FAILED", "认领人员已不在本科室在册名单中")
    claimant_code = str(claimant["code"])
    day_iso = os_row["work_date"].isoformat()
    slot = str(os_row["slot"])
    shift_code = str(os_row["shift_code"])

    base_assignments = version_assignments(base_row, dates, scope.ward_id, shift_by_code)
    next_raw = [
        dict(a)
        for a in base_assignments
        if not (
            str(a["staff"]) == claimant_code
            and str(a["date"]) == day_iso
            and str(a.get("slot", "primary")) == slot
        )
    ]
    next_raw.append(
        {
            "staff": claimant_code,
            "date": day_iso,
            "slot": slot,
            "shift_code": shift_code,
            "service_scope": dict(service_scope)
            if service_scope is not None
            else {"level": "ward", "id": str(scope.ward_id)},
        }
    )

    topology = ward_topology(conn, scope.ward_id)
    ward_depts = writable_ward_departments(conn, scope.principal)
    resolved_assignments = resolve_assignments(
        next_raw,
        ward_id=scope.ward_id,
        dates=dates,
        staff_codes=staff_codes,
        shift_by_code=shift_by_code,
        principal=scope.principal,
        topology=topology,
        ward_departments=ward_depts,
        parent_assignments=base_assignments,
        source="manual",
        period_start=period["start_date"],
    )
    candidate_cells = project_primary_cells(
        resolved_assignments, dates, staff_codes=sorted(set(base_row["cells"]) | staff_codes)
    )

    try:
        check_publishable(
            conn, scope.ward_id, period, candidate_cells, assignments=resolved_assignments
        )
    except ApiError as exc:
        if exc.code == "PUBLISH_BLOCKED":
            raise ApiError(
                422,
                "OPEN_SHIFT_RULE_VIOLATION",
                "认领该开放班会违反排班硬规则，审批已拦截",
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
    if slot == "primary":
        sources.setdefault(claimant_code, {})[day_iso] = "manual"

    new_version = insert_version(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        period_id=period_id,
        source="manual",
        cells=candidate_cells,
        input_row=input_row,
        hard_violations=checked["hard_violations"],
        parent_version=auth_version,
        cell_sources=sources,
        locks=base_row["locks"],
        created_by=scope.principal.user_id,
        note=note or os_row["note"],
        change_authorization={
            "base_version": auth_version,
            "assignments": [{"staff": claimant_code, "date": day_iso, "slot": slot}],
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
        conn.execute(
            """
            INSERT INTO roster_publication
                (id, tenant_id, ward_id, period_id, version, kind, previous_version,
                 changes, notify, note, published_by)
            VALUES (%s, %s, %s, %s, %s, 'change', %s, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                period_id,
                new_version,
                auth_version,
                Jsonb(changes),
                notify,
                note or os_row["note"],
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

    if auto_close:
        conn.execute(
            """
            UPDATE open_shift
               SET status = 'closed',
                   approved_by = %s,
                   approved_at = now(),
                   applied_roster_version = %s,
                   closed_by = %s,
                   closed_at = now(),
                   close_reason = 'approved_applied',
                   version = version + 1
             WHERE id = %s AND version = %s
            """,
            (
                scope.principal.user_id,
                new_version,
                scope.principal.user_id,
                open_shift_id,
                expected_version,
            ),
        )
    else:
        conn.execute(
            """
            UPDATE open_shift
               SET status = 'approved',
                   approved_by = %s,
                   approved_at = now(),
                   applied_roster_version = %s,
                   version = version + 1
             WHERE id = %s AND version = %s
            """,
            (scope.principal.user_id, new_version, open_shift_id, expected_version),
        )

    row = load_open_shift_row(conn, open_shift_id)
    audit.record(
        conn,
        request,
        scope,
        "open_shift.approve",
        "open_shift",
        str(open_shift_id),
        {"applied_roster_version": new_version, "auto_close": auto_close},
    )
    dispatch_open_shift_bcc(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        os_row=row,
        event_type="open_shift_approved",
        created_by=scope.principal.user_id,
    )
    return open_shift_out(row)


def close_open_shift(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    expected_version: int,
    close_reason: str | None = None,
) -> dict[str, Any]:
    period = load_period(conn, scope.ward_id, period_id, lock=True)
    ensure_planned(period)

    existing = conn.execute(
        "SELECT status, version FROM open_shift WHERE id = %s AND period_id = %s FOR UPDATE",
        (open_shift_id, period_id),
    ).fetchone()
    if existing is None:
        # Re-read without FOR UPDATE (SELECT RLS) to distinguish concurrent claim from 404
        existing = conn.execute(
            "SELECT status, version FROM open_shift WHERE id = %s AND period_id = %s",
            (open_shift_id, period_id),
        ).fetchone()
    if existing is None:
        raise ApiError(404, "OPEN_SHIFT_NOT_FOUND", "没有找到这条开放班记录")
    if existing["status"] not in ("open", "approved"):
        raise ApiError(
            409,
            "OPEN_SHIFT_STATE_CONFLICT",
            "只有开放中或已审批的开放班可以直接关闭",
            current_status=existing["status"],
        )
    if existing["version"] != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "开放班状态已更新，请刷新后重试",
            current_version=existing["version"],
        )

    reason = (close_reason or "").strip() or "manual_close"
    conn.execute(
        """
        UPDATE open_shift
           SET status = 'closed',
               closed_by = %s,
               closed_at = now(),
               close_reason = %s,
               version = version + 1
         WHERE id = %s AND version = %s
        """,
        (scope.principal.user_id, reason, open_shift_id, expected_version),
    )
    row = load_open_shift_row(conn, open_shift_id)
    audit.record(
        conn,
        request,
        scope,
        "open_shift.close",
        "open_shift",
        str(open_shift_id),
        {"close_reason": reason},
    )
    return open_shift_out(row)
