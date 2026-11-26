"""Weekly roster approval workflow state machine (S31 AC-01, AC-02, AC-04)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import TenantScope, WardScope
from nsched_api.db import Conn, trusted
from nsched_api.domain.rosters import load_version
from nsched_api.domain.week_dependency import raise_if_week1_dependency_stale
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

APPROVAL_SELECT = """
    SELECT a.id, a.tenant_id, a.ward_id, a.period_id, a.roster_version,
           a.rule_set_version, a.config_version, a.requests_version,
           a.depends_on_period_id, a.depends_on_version, a.depends_on_published_version,
           a.status, a.submitted_by, a.submitted_at, a.submit_note,
           a.decided_by, a.decided_at, a.decision_note,
           a.invalidated_reason, a.invalidated_at, a.version,
           sub.display_name AS submitted_by_name,
           dec.display_name AS decided_by_name,
           w.name AS ward_name,
           p.start_date AS period_start_date,
           p.end_date AS period_end_date
    FROM roster_approval a
    JOIN app_user sub ON sub.id = a.submitted_by
    LEFT JOIN app_user dec ON dec.id = a.decided_by
    JOIN ward w ON w.id = a.ward_id
    JOIN schedule_period p ON p.id = a.period_id
"""


def approval_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "ward_name": row.get("ward_name"),
        "period_id": str(row["period_id"]),
        "period_start_date": (
            row["period_start_date"].isoformat() if row.get("period_start_date") else None
        ),
        "period_end_date": (
            row["period_end_date"].isoformat() if row.get("period_end_date") else None
        ),
        "roster_version": row["roster_version"],
        "rule_set_version": row["rule_set_version"],
        "config_version": row["config_version"],
        "requests_version": row["requests_version"],
        "status": row["status"],
        "submitted_by": str(row["submitted_by"]),
        "submitted_by_name": row.get("submitted_by_name"),
        "submitted_at": row["submitted_at"].isoformat(),
        "submit_note": row["submit_note"],
        "decided_by": str(row["decided_by"]) if row["decided_by"] else None,
        "decided_by_name": row.get("decided_by_name"),
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
        "decision_note": row["decision_note"],
        "invalidated_reason": row["invalidated_reason"],
        "invalidated_at": row["invalidated_at"].isoformat() if row["invalidated_at"] else None,
        "version": row["version"],
    }


def derive_workflow_status(
    period: Mapping[str, Any],
    active_approval: Mapping[str, Any] | None,
    *,
    is_nurse: bool = False,
) -> Literal["draft", "pending_approval", "approved", "published"]:
    if is_nurse:
        return "published" if period.get("published_version") is not None else "draft"
    if (
        period.get("published_version") is not None
        and period["published_version"] == period["roster_version"]
    ):
        return "published"
    if (
        active_approval is not None
        and active_approval["roster_version"] == period["roster_version"]
    ):
        if active_approval["status"] == "pending_approval":
            return "pending_approval"
        if active_approval["status"] == "approved":
            return "approved"
    return "draft"


def _load_approval_view(conn: Conn, approval_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        trusted(f"{APPROVAL_SELECT} WHERE a.id = %s"),
        (approval_id,),
    ).fetchone()
    assert row is not None
    return row


def load_active_approval(conn: Conn, period_id: uuid.UUID) -> dict[str, Any] | None:
    return conn.execute(
        trusted(
            f"{APPROVAL_SELECT} "
            "WHERE a.period_id = %s AND a.status IN ('pending_approval', 'approved') "
            "LIMIT 1"
        ),
        (period_id,),
    ).fetchone()


def load_active_approvals_by_period(
    conn: Conn, period_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    if not period_ids:
        return {}
    rows = conn.execute(
        trusted(
            f"{APPROVAL_SELECT} "
            "WHERE a.period_id = ANY(%s) AND a.status IN ('pending_approval', 'approved')"
        ),
        (list(period_ids),),
    ).fetchall()
    return {row["period_id"]: row for row in rows}


def load_latest_approval_for_version(
    conn: Conn, period_id: uuid.UUID, version: int
) -> dict[str, Any] | None:
    return conn.execute(
        trusted(
            f"{APPROVAL_SELECT} "
            "WHERE a.period_id = %s AND a.roster_version = %s "
            "ORDER BY a.submitted_at DESC, a.id DESC LIMIT 1"
        ),
        (period_id, version),
    ).fetchone()


def _ward_versions(conn: Conn, ward_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        "SELECT rule_set_version, config_version FROM ward WHERE id = %s",
        (ward_id,),
    ).fetchone()
    assert row is not None
    return row


def has_input_drifted(
    conn: Conn,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
    approval: Mapping[str, Any],
) -> bool:
    ward = _ward_versions(conn, ward_id)
    return (
        ward["rule_set_version"] != approval["rule_set_version"]
        or ward["config_version"] != approval["config_version"]
        or period["requests_version"] != approval["requests_version"]
    )


def invalidate_active_approvals(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
    reason: str,
    actor_user_id: uuid.UUID | None = None,
    trace_id: str | None = None,
    request: Request | None = None,
    scope: WardScope | None = None,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        UPDATE roster_approval
           SET status = 'invalidated',
               invalidated_reason = %s,
               invalidated_at = now(),
               version = version + 1
         WHERE period_id = %s AND status IN ('pending_approval', 'approved')
        RETURNING id, roster_version
        """,
        (reason, period_id),
    ).fetchall()
    for row in rows:
        detail = {
            "period_id": str(period_id),
            "roster_version": row["roster_version"],
            "reason": reason,
        }
        if request is not None and scope is not None:
            audit.record(
                conn,
                request,
                scope,
                "roster.approval.invalidate",
                "roster_approval",
                str(row["id"]),
                detail,
            )
        else:
            conn.execute(
                """
                INSERT INTO audit_event
                    (id, tenant_id, ward_id, actor_user_id, action, target_type, target_id,
                     detail, trace_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    ward_id,
                    actor_user_id,
                    "roster.approval.invalidate",
                    "roster_approval",
                    str(row["id"]),
                    Jsonb(detail),
                    trace_id or "",
                ),
            )
    return rows


def invalidate_dependent_week_approvals(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    week1_period_id: uuid.UUID,
    new_published_version: int,
    actor_user_id: uuid.UUID | None = None,
    trace_id: str | None = None,
    request: Request | None = None,
    scope: WardScope | None = None,
) -> list[dict[str, Any]]:
    """Invalidate active week2 approvals whose week1 dependency no longer matches."""
    rows = conn.execute(
        """
        UPDATE roster_approval
           SET status = 'invalidated',
               invalidated_reason = 'week1_dependency_changed',
               invalidated_at = now(),
               version = version + 1
         WHERE tenant_id = %s
           AND ward_id = %s
           AND depends_on_period_id = %s
           AND status IN ('pending_approval', 'approved')
           AND coalesce(depends_on_published_version, depends_on_version) <> %s
        RETURNING id, period_id, roster_version
        """,
        (tenant_id, ward_id, week1_period_id, new_published_version),
    ).fetchall()
    for row in rows:
        detail = {
            "period_id": str(row["period_id"]),
            "roster_version": row["roster_version"],
            "reason": "week1_dependency_changed",
            "week1_period_id": str(week1_period_id),
            "new_week1_published_version": new_published_version,
        }
        if request is not None and scope is not None:
            audit.record(
                conn,
                request,
                scope,
                "roster.approval.invalidate",
                "roster_approval",
                str(row["id"]),
                detail,
            )
        else:
            conn.execute(
                """
                INSERT INTO audit_event
                    (id, tenant_id, ward_id, actor_user_id, action, target_type, target_id,
                     detail, trace_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    ward_id,
                    actor_user_id,
                    "roster.approval.invalidate",
                    "roster_approval",
                    str(row["id"]),
                    Jsonb(detail),
                    trace_id or "",
                ),
            )
    return rows


def submit_approval(
    conn: Conn,
    request: Request,
    scope: WardScope,
    period: dict[str, Any],
    expected_version: int,
    note: str | None = None,
) -> dict[str, Any]:
    from nsched_api.domain.publishing import check_publishable

    if not scope.principal.can_submit_approval(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色不能发起审批送审")
    if period["roster_version"] != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "当前班表已被修改，请刷新后重试",
            current_version=period["roster_version"],
        )
    if expected_version < 1:
        raise ApiError(409, "NO_ROSTER", "这个周期还没有可送审的班表")
    if period.get("published_version") == expected_version:
        raise ApiError(409, "ALREADY_PUBLISHED", "这个版本已经发布，无需送审")

    existing = conn.execute(
        "SELECT id, status FROM roster_approval "
        "WHERE period_id = %s AND status IN ('pending_approval', 'approved')",
        (period["id"],),
    ).fetchone()
    if existing is not None:
        raise ApiError(409, "APPROVAL_ALREADY_ACTIVE", "该排班周期已有待审批或已审批的记录")

    row = load_version(conn, period["id"], expected_version)
    check_publishable(conn, scope.ward_id, period, row)
    dep_chk = raise_if_week1_dependency_stale(conn, scope.ward_id, row)

    dep_pid = row.get("depends_on_period_id")
    dep_ver = row.get("depends_on_version")
    dep_pub = row.get("depends_on_published_version")
    if dep_pid is not None and dep_pub is None and dep_chk.current_week1_version is not None:
        w1_pub_row = conn.execute(
            "SELECT published_version FROM schedule_period WHERE id = %s AND ward_id = %s",
            (dep_pid, scope.ward_id),
        ).fetchone()
        if w1_pub_row is not None and w1_pub_row["published_version"] is not None:
            dep_pub = int(w1_pub_row["published_version"])

    ward = _ward_versions(conn, scope.ward_id)
    approval_id = uuid7()
    cleaned_note = note.strip() if note and note.strip() else None
    conn.execute(
        """
        INSERT INTO roster_approval (
            id, tenant_id, ward_id, period_id, roster_version,
            rule_set_version, config_version, requests_version,
            depends_on_period_id, depends_on_version, depends_on_published_version,
            status, submitted_by, submit_note
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending_approval', %s, %s)
        """,
        (
            approval_id,
            scope.tenant_id,
            scope.ward_id,
            period["id"],
            expected_version,
            ward["rule_set_version"],
            ward["config_version"],
            period["requests_version"],
            dep_pid,
            dep_ver,
            dep_pub,
            scope.principal.user_id,
            cleaned_note,
        ),
    )
    audit.record(
        conn,
        request,
        scope,
        "roster.approval.submit",
        "roster_approval",
        str(approval_id),
        {"period_id": str(period["id"]), "roster_version": expected_version},
    )
    return approval_out(_load_approval_view(conn, approval_id))


def withdraw_approval(
    conn: Conn,
    request: Request,
    scope: WardScope,
    period: dict[str, Any],
    approval_id: uuid.UUID,
    expected_version: int,
    note: str | None = None,
) -> dict[str, Any]:
    if not scope.principal.can_submit_approval(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色不能撤回送审")
    approval = conn.execute(
        "SELECT id, roster_version, status FROM roster_approval "
        "WHERE id = %s AND period_id = %s AND ward_id = %s FOR UPDATE",
        (approval_id, period["id"], scope.ward_id),
    ).fetchone()
    if approval is None:
        raise ApiError(404, "APPROVAL_NOT_FOUND", "没有找到这条审批记录")
    if approval["status"] == "invalidated":
        raise ApiError(409, "APPROVAL_INVALIDATED", "审批期间班表已变更，原审批已自动失效")
    if approval["status"] != "pending_approval":
        raise ApiError(409, "APPROVAL_STATE_CONFLICT", "当前审批状态不允许撤回")
    if (
        period["roster_version"] != expected_version
        or approval["roster_version"] != expected_version
    ):
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "当前班表版本已变更，请刷新后重试",
            current_version=period["roster_version"],
        )

    cleaned_note = note.strip() if note and note.strip() else None
    conn.execute(
        """
        UPDATE roster_approval
           SET status = 'withdrawn',
               decided_by = %s,
               decided_at = now(),
               decision_note = %s,
               version = version + 1
         WHERE id = %s
        """,
        (scope.principal.user_id, cleaned_note, approval_id),
    )
    audit.record(
        conn,
        request,
        scope,
        "roster.approval.withdraw",
        "roster_approval",
        str(approval_id),
        {"period_id": str(period["id"]), "roster_version": expected_version},
    )
    return approval_out(_load_approval_view(conn, approval_id))


def decide_approval(
    conn: Conn,
    request: Request,
    scope: WardScope,
    period: dict[str, Any],
    approval_id: uuid.UUID,
    decision: Literal["approve", "reject"],
    expected_version: int,
    note: str | None = None,
) -> dict[str, Any]:
    from nsched_api.domain.publishing import check_publishable

    if not scope.principal.can_decide_approval(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "仅科护士长或护理部可执行审批操作")
    approval = conn.execute(
        "SELECT id, roster_version, rule_set_version, config_version, requests_version, "
        "depends_on_period_id, depends_on_version, depends_on_published_version, "
        "status, invalidated_reason "
        "FROM roster_approval "
        "WHERE id = %s AND period_id = %s AND ward_id = %s FOR UPDATE",
        (approval_id, period["id"], scope.ward_id),
    ).fetchone()
    if approval is None:
        raise ApiError(404, "APPROVAL_NOT_FOUND", "没有找到这条审批记录")
    if approval["status"] == "invalidated":
        if (
            decision == "approve"
            and approval.get("invalidated_reason") == "week1_dependency_changed"
            and period["roster_version"] == expected_version
            and approval["roster_version"] == expected_version
        ):
            row = load_version(conn, period["id"], expected_version)
            check_publishable(conn, scope.ward_id, period, row)
            raise_if_week1_dependency_stale(conn, scope.ward_id, row, approval)
        raise ApiError(409, "APPROVAL_INVALIDATED", "审批期间班表已变更，原审批已自动失效")
    if approval["status"] != "pending_approval":
        raise ApiError(409, "APPROVAL_STATE_CONFLICT", "当前审批状态不允许再次审批或驳回")
    if (
        period["roster_version"] != expected_version
        or approval["roster_version"] != expected_version
    ):
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "当前班表版本已变更，请刷新后重试",
            current_version=period["roster_version"],
        )

    cleaned_note = note.strip() if note and note.strip() else None
    if decision == "reject":
        if not cleaned_note:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "驳回审批必须填写原因",
                errors=[{"path": "note", "message": "请填写驳回原因"}],
            )
        conn.execute(
            """
            UPDATE roster_approval
               SET status = 'rejected',
                   decided_by = %s,
                   decided_at = now(),
                   decision_note = %s,
                   version = version + 1
             WHERE id = %s
            """,
            (scope.principal.user_id, cleaned_note, approval_id),
        )
        audit.record(
            conn,
            request,
            scope,
            "roster.approval.reject",
            "roster_approval",
            str(approval_id),
            {"period_id": str(period["id"]), "roster_version": expected_version},
        )
        return approval_out(_load_approval_view(conn, approval_id))

    # Approve path: 1. hard-rule check (422) -> 2. week1 dependency stale (409) -> 3. input drift
    row = load_version(conn, period["id"], expected_version)
    check_publishable(conn, scope.ward_id, period, row)
    raise_if_week1_dependency_stale(conn, scope.ward_id, row, approval)
    if has_input_drifted(conn, scope.ward_id, period, approval):
        raise ApiError(
            409,
            "APPROVAL_STALE_REVALIDATE_REQUIRED",
            "送审后规则、人员配置或请假意愿已变化，请重新校验并送审",
        )
    conn.execute(
        """
        UPDATE roster_approval
           SET status = 'approved',
               decided_by = %s,
               decided_at = now(),
               decision_note = %s,
               version = version + 1
         WHERE id = %s
        """,
        (scope.principal.user_id, cleaned_note, approval_id),
    )
    audit.record(
        conn,
        request,
        scope,
        "roster.approval.approve",
        "roster_approval",
        str(approval_id),
        {"period_id": str(period["id"]), "roster_version": expected_version},
    )
    return approval_out(_load_approval_view(conn, approval_id))


def list_period_approvals(conn: Conn, period_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = conn.execute(
        trusted(
            f"{APPROVAL_SELECT} WHERE a.period_id = %s ORDER BY a.submitted_at DESC, a.id DESC"
        ),
        (period_id,),
    ).fetchall()
    return [approval_out(r) for r in rows]


def list_tenant_approvals(
    conn: Conn,
    scope: TenantScope,
    *,
    status: str | None = None,
    ward_id: uuid.UUID | None = None,
    period_id: uuid.UUID | None = None,
    decided_by: uuid.UUID | None = None,
    submitted_by: uuid.UUID | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    read_wards = list(scope.principal.read_ward_ids)
    if not read_wards:
        return []
    clauses = ["a.ward_id = ANY(%s)"]
    params: list[Any] = [read_wards]
    if status is not None:
        clauses.append("a.status = %s")
        params.append(status)
    if ward_id is not None:
        clauses.append("a.ward_id = %s")
        params.append(ward_id)
    if period_id is not None:
        clauses.append("a.period_id = %s")
        params.append(period_id)
    if decided_by is not None:
        clauses.append("a.decided_by = %s")
        params.append(decided_by)
    if submitted_by is not None:
        clauses.append("a.submitted_by = %s")
        params.append(submitted_by)
    params.append(limit)
    where = " AND ".join(clauses)
    rows = conn.execute(
        trusted(
            f"{APPROVAL_SELECT} WHERE {where} ORDER BY a.submitted_at DESC, a.id DESC LIMIT %s"
        ),
        tuple(params),
    ).fetchall()
    return [approval_out(r) for r in rows]
