"""Two-level cross-ward support requests & approvals (S43 AC-07).

Same-department requests (``approval_level='department'``) may be approved/rejected by
``dept_head_nurse`` or ``nursing_dept``. Cross-department requests
(``approval_level='nursing_dept'``) may ONLY be approved/rejected by ``nursing_dept``;
``dept_head_nurse`` receives ``403 NURSING_DEPT_APPROVAL_REQUIRED``.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

import psycopg
from fastapi import Request

from nsched_api import audit
from nsched_api.auth import Principal, TenantScope, WardScope
from nsched_api.db import Conn
from nsched_api.domain.notifications import dispatch_support_request_bcc
from nsched_api.domain.wards import bump_config_version
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

SUPPORT_REQUEST_COLUMNS = (
    "r.id, r.tenant_id, r.staff_id, s.code AS staff_code, s.name AS staff_name, "
    "r.home_ward_id, hw.ward_code AS home_ward_code, hw.ward_name AS home_ward_name, "
    "r.home_department_id, hw.department_name AS home_department_name, "
    "r.support_ward_id, sw.ward_code AS support_ward_code, sw.ward_name AS support_ward_name, "
    "r.support_department_id, sw.department_name AS support_department_name, "
    "r.approval_level, r.status, r.note, "
    "r.requested_by, ru.display_name AS requested_by_name, r.requested_at, "
    "r.decided_by, du.display_name AS decided_by_name, r.decided_at, "
    "r.decision_note, r.grant_id, r.version"
)

SUPPORT_REQUEST_FROM = (
    "support_ward_request r "
    "LEFT JOIN staff s ON s.id = r.staff_id AND s.tenant_id = r.tenant_id "
    "LEFT JOIN tenant_ward_directory() hw ON hw.ward_id = r.home_ward_id "
    "LEFT JOIN tenant_ward_directory() sw ON sw.ward_id = r.support_ward_id "
    "LEFT JOIN app_user ru ON ru.id = r.requested_by AND ru.tenant_id = r.tenant_id "
    "LEFT JOIN app_user du ON du.id = r.decided_by AND du.tenant_id = r.tenant_id"
)


def support_request_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "staff_id": str(row["staff_id"]),
        "staff_code": row.get("staff_code"),
        "staff_name": row.get("staff_name"),
        "home_ward_id": str(row["home_ward_id"]),
        "home_ward_code": row.get("home_ward_code"),
        "home_ward_name": row.get("home_ward_name"),
        "home_department_id": str(row["home_department_id"]),
        "home_department_name": row.get("home_department_name"),
        "support_ward_id": str(row["support_ward_id"]),
        "support_ward_code": row.get("support_ward_code"),
        "support_ward_name": row.get("support_ward_name"),
        "support_department_id": str(row["support_department_id"]),
        "support_department_name": row.get("support_department_name"),
        "approval_level": row["approval_level"],
        "status": row["status"],
        "note": row["note"],
        "requested_by": str(row["requested_by"]),
        "requested_by_name": row.get("requested_by_name"),
        "requested_at": row["requested_at"].isoformat(),
        "decided_by": str(row["decided_by"]) if row["decided_by"] else None,
        "decided_by_name": row.get("decided_by_name"),
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
        "decision_note": row["decision_note"],
        "grant_id": str(row["grant_id"]) if row["grant_id"] else None,
        "version": int(row["version"]),
    }


def load_support_request_row(conn: Conn, request_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        f"SELECT {SUPPORT_REQUEST_COLUMNS} FROM {SUPPORT_REQUEST_FROM} WHERE r.id = %s",
        (request_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "SUPPORT_REQUEST_NOT_FOUND", "没有找到这条跨区支援申请")
    return row


def _assert_can_decide(principal: Principal, req: Mapping[str, Any]) -> None:
    if principal.role == "head_nurse":
        raise ApiError(403, "ROLE_FORBIDDEN", "病区护士长无权审批跨区支援申请")
    if principal.role not in ("dept_head_nurse", "nursing_dept"):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权审批跨区支援申请")

    level = str(req["approval_level"])
    if level == "nursing_dept" and principal.role != "nursing_dept":
        raise ApiError(
            403,
            "NURSING_DEPT_APPROVAL_REQUIRED",
            "跨大科支援申请仅允许护理部审批",
            "该申请涉及不同大科之间的病区支援，请由护理部执行终审",
        )

    home_ward_id: uuid.UUID = req["home_ward_id"]
    support_ward_id: uuid.UUID = req["support_ward_id"]
    home_dept_id: uuid.UUID = req["home_department_id"]

    if (
        home_ward_id not in principal.write_ward_ids
        or support_ward_id not in principal.write_ward_ids
    ):
        raise ApiError(403, "WARD_FORBIDDEN", "当前账号对所属病区或目标支援病区缺少写权限")
    if level == "department" and home_dept_id not in principal.write_department_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "当前账号对该大科缺少审批写权限")
    if level == "nursing_dept" and home_dept_id not in principal.write_department_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "当前账号对所属大科缺少审批写权限")


def create_support_request(
    conn: Conn,
    *,
    request: Request,
    principal: Principal,
    staff_id: uuid.UUID,
    home_ward_id: uuid.UUID,
    support_ward_id: uuid.UUID,
    note: str | None,
) -> dict[str, Any]:
    if not principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可发起跨区支援申请")
    if home_ward_id == support_ward_id:
        raise ApiError(422, "SUPPORT_WARD_INVALID", "支援病区不能与所属病区相同")
    if (
        home_ward_id not in principal.write_ward_ids
        and support_ward_id not in principal.write_ward_ids
    ):
        raise ApiError(403, "WARD_FORBIDDEN", "只能发起与本人管辖可写病区相关的支援申请")

    dir_rows = conn.execute(
        "SELECT ward_id, department_id FROM tenant_ward_directory() WHERE ward_id = ANY(%s)",
        ([home_ward_id, support_ward_id],),
    ).fetchall()
    dept_by_ward = {r["ward_id"]: r["department_id"] for r in dir_rows}
    if home_ward_id not in dept_by_ward or support_ward_id not in dept_by_ward:
        raise ApiError(404, "WARD_NOT_FOUND", "所属病区或目标支援病区不存在")

    home_dept_id = dept_by_ward[home_ward_id]
    support_dept_id = dept_by_ward[support_ward_id]
    if home_dept_id is None or support_dept_id is None:
        raise ApiError(
            422,
            "WARD_DEPARTMENT_REQUIRED",
            "所属病区与支援病区必须均已归属大科",
        )

    staff = conn.execute(
        "SELECT id FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
        (staff_id, home_ward_id),
    ).fetchone()
    if staff is None:
        raise ApiError(404, "STAFF_NOT_FOUND", "没有在所属病区找到该在册人员")

    existing_grant = conn.execute(
        "SELECT id FROM staff_support_ward "
        "WHERE staff_id = %s AND support_ward_id = %s AND revoked_at IS NULL",
        (staff_id, support_ward_id),
    ).fetchone()
    if existing_grant is not None:
        raise ApiError(409, "SUPPORT_ALREADY_GRANTED", "该人员已具备前往目标病区的有效支援授权")

    existing_pending = conn.execute(
        "SELECT id FROM support_ward_request "
        "WHERE staff_id = %s AND support_ward_id = %s AND status = 'pending'",
        (staff_id, support_ward_id),
    ).fetchone()
    if existing_pending is not None:
        raise ApiError(409, "SUPPORT_REQUEST_DUPLICATE", "该人员前往该目标病区已有待审批的支援申请")

    approval_level = "department" if home_dept_id == support_dept_id else "nursing_dept"
    req_id = uuid7()
    clean_note = note.strip() if note else None

    try:
        conn.execute(
            """
            INSERT INTO support_ward_request (
                id, tenant_id, staff_id, home_ward_id, home_department_id,
                support_ward_id, support_department_id, approval_level,
                status, note, requested_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s, %s)
            """,
            (
                req_id,
                principal.tenant_id,
                staff_id,
                home_ward_id,
                home_dept_id,
                support_ward_id,
                support_dept_id,
                approval_level,
                clean_note,
                principal.user_id,
            ),
        )
    except psycopg.errors.UniqueViolation as exc:
        raise ApiError(
            409, "SUPPORT_REQUEST_DUPLICATE", "该人员前往该目标病区已有待审批的支援申请"
        ) from exc

    row = load_support_request_row(conn, req_id)
    audit_scope: WardScope | TenantScope = (
        WardScope(principal, home_ward_id)
        if home_ward_id in principal.read_ward_ids
        else TenantScope(principal)
    )
    audit.record(
        conn,
        request,
        audit_scope,
        "support_ward_request.create",
        "support_ward_request",
        str(req_id),
        {
            "staff_id": str(staff_id),
            "home_ward_id": str(home_ward_id),
            "support_ward_id": str(support_ward_id),
            "approval_level": approval_level,
        },
    )
    return support_request_out(row)


def withdraw_support_request(
    conn: Conn,
    *,
    request: Request,
    principal: Principal,
    request_id: uuid.UUID,
    expected_version: int,
) -> dict[str, Any]:
    if not principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权撤回跨区支援申请")
    existing = conn.execute(
        "SELECT id, home_ward_id, requested_by, status, version FROM support_ward_request "
        "WHERE id = %s FOR UPDATE",
        (request_id,),
    ).fetchone()
    if existing is None:
        existing = conn.execute(
            "SELECT id, home_ward_id, requested_by, status, version FROM support_ward_request "
            "WHERE id = %s",
            (request_id,),
        ).fetchone()
    if existing is None:
        raise ApiError(404, "SUPPORT_REQUEST_NOT_FOUND", "没有找到这条跨区支援申请")
    if existing["requested_by"] != principal.user_id:
        raise ApiError(403, "FORBIDDEN", "仅发起人本人可撤回该跨区支援申请")
    if existing["status"] != "pending":
        raise ApiError(
            409,
            "REQUEST_STATE_CONFLICT",
            "仅待审批的跨区支援申请可以撤回",
            current_status=existing["status"],
        )
    if int(existing["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该申请已被修改，请刷新后重试",
            current_version=int(existing["version"]),
        )
    conn.execute(
        "UPDATE support_ward_request SET status = 'withdrawn', version = version + 1 "
        "WHERE id = %s AND version = %s",
        (request_id, expected_version),
    )
    row = load_support_request_row(conn, request_id)
    audit_scope: WardScope | TenantScope = (
        WardScope(principal, existing["home_ward_id"])
        if existing["home_ward_id"] in principal.read_ward_ids
        else TenantScope(principal)
    )
    audit.record(
        conn,
        request,
        audit_scope,
        "support_ward_request.withdraw",
        "support_ward_request",
        str(request_id),
        {},
    )
    return support_request_out(row)


def approve_support_request(
    conn: Conn,
    *,
    request: Request,
    principal: Principal,
    request_id: uuid.UUID,
    expected_version: int,
    note: str | None,
) -> dict[str, Any]:
    existing = conn.execute(
        "SELECT * FROM support_ward_request WHERE id = %s",
        (request_id,),
    ).fetchone()
    if existing is None:
        raise ApiError(404, "SUPPORT_REQUEST_NOT_FOUND", "没有找到这条跨区支援申请")
    _assert_can_decide(principal, existing)

    locked = conn.execute(
        "SELECT * FROM support_ward_request WHERE id = %s FOR UPDATE",
        (request_id,),
    ).fetchone()
    if locked is None:
        raise ApiError(404, "SUPPORT_REQUEST_NOT_FOUND", "没有找到这条跨区支援申请")
    if locked["status"] != "pending":
        raise ApiError(
            409,
            "REQUEST_STATE_CONFLICT",
            "该跨区支援申请已处理或已撤回，不能重复审批",
            current_status=locked["status"],
        )
    if int(locked["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该申请已被他人修改，请刷新后重试",
            current_version=int(locked["version"]),
        )

    dup = conn.execute(
        "SELECT id FROM staff_support_ward "
        "WHERE staff_id = %s AND support_ward_id = %s AND revoked_at IS NULL",
        (locked["staff_id"], locked["support_ward_id"]),
    ).fetchone()
    if dup is not None:
        raise ApiError(409, "SUPPORT_ALREADY_GRANTED", "该人员已具备前往目标病区的有效支援授权")

    grant_id = uuid7()
    try:
        conn.execute(
            """
            INSERT INTO staff_support_ward (
                id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                grant_id,
                principal.tenant_id,
                locked["home_department_id"],
                locked["staff_id"],
                locked["home_ward_id"],
                locked["support_ward_id"],
                principal.user_id,
            ),
        )
    except psycopg.errors.UniqueViolation as exc:
        raise ApiError(
            409, "SUPPORT_ALREADY_GRANTED", "该人员已具备前往目标病区的有效支援授权"
        ) from exc

    clean_note = note.strip() if note else None
    conn.execute(
        """
        UPDATE support_ward_request
           SET status = 'approved',
               decided_by = %s,
               decided_at = now(),
               decision_note = %s,
               grant_id = %s,
               version = version + 1
         WHERE id = %s AND version = %s
        """,
        (principal.user_id, clean_note, grant_id, request_id, expected_version),
    )

    for wid in sorted({locked["home_ward_id"], locked["support_ward_id"]}):
        bump_config_version(conn, wid)

    out_row = load_support_request_row(conn, request_id)
    audit.record(
        conn,
        request,
        WardScope(principal, locked["home_ward_id"]),
        "support_ward_request.approve",
        "support_ward_request",
        str(request_id),
        {
            "approval_level": locked["approval_level"],
            "grant_id": str(grant_id),
            "home_ward_id": str(locked["home_ward_id"]),
            "support_ward_id": str(locked["support_ward_id"]),
        },
    )
    dispatch_support_request_bcc(
        conn,
        tenant_id=principal.tenant_id,
        req_row=out_row,
        decision="approved",
        created_by=principal.user_id,
    )
    return support_request_out(out_row)


def reject_support_request(
    conn: Conn,
    *,
    request: Request,
    principal: Principal,
    request_id: uuid.UUID,
    expected_version: int,
    note: str,
) -> dict[str, Any]:
    clean_note = note.strip()
    if not clean_note:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "驳回跨区支援申请必须填写原因",
            errors=[{"path": "note", "message": "驳回原因不能为空"}],
        )

    existing = conn.execute(
        "SELECT * FROM support_ward_request WHERE id = %s",
        (request_id,),
    ).fetchone()
    if existing is None:
        raise ApiError(404, "SUPPORT_REQUEST_NOT_FOUND", "没有找到这条跨区支援申请")
    _assert_can_decide(principal, existing)

    locked = conn.execute(
        "SELECT * FROM support_ward_request WHERE id = %s FOR UPDATE",
        (request_id,),
    ).fetchone()
    if locked is None:
        raise ApiError(404, "SUPPORT_REQUEST_NOT_FOUND", "没有找到这条跨区支援申请")
    if locked["status"] != "pending":
        raise ApiError(
            409,
            "REQUEST_STATE_CONFLICT",
            "该跨区支援申请已处理或已撤回，不能驳回",
            current_status=locked["status"],
        )
    if int(locked["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该申请已被他人修改，请刷新后重试",
            current_version=int(locked["version"]),
        )

    conn.execute(
        """
        UPDATE support_ward_request
           SET status = 'rejected',
               decided_by = %s,
               decided_at = now(),
               decision_note = %s,
               version = version + 1
         WHERE id = %s AND version = %s
        """,
        (principal.user_id, clean_note, request_id, expected_version),
    )

    out_row = load_support_request_row(conn, request_id)
    audit.record(
        conn,
        request,
        WardScope(principal, locked["home_ward_id"]),
        "support_ward_request.reject",
        "support_ward_request",
        str(request_id),
        {"approval_level": locked["approval_level"], "decision_note": clean_note},
    )
    dispatch_support_request_bcc(
        conn,
        tenant_id=principal.tenant_id,
        req_row=out_row,
        decision="rejected",
        created_by=principal.user_id,
    )
    return support_request_out(out_row)
