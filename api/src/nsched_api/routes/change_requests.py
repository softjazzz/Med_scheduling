"""Schedule change request routes (5 types, S35 AC-02)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, ReadScope, WriteScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.change_requests import (
    CHANGE_REQUEST_COLUMNS,
    CHANGE_REQUEST_FROM,
    approve_change_request,
    change_request_out,
    load_change_request_row,
    validate_change_request_payload,
)
from nsched_api.domain.notifications import dispatch_change_request_bcc
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7
from nsched_api.routes.periods import ensure_planned, load_period

router = APIRouter(tags=["change-requests"])


class ChangeRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_type: Literal[
        "roster_change", "overtime_comp", "shift_swap", "oncall_swap", "standalone_oncall"
    ]
    requester_staff_id: uuid.UUID | None = None
    target_staff_id: uuid.UUID | None = None
    target_date: date
    end_date: date | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    note: str | None = Field(default=None, max_length=300)


class ChangeRequestWithdraw(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class ChangeRequestApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=300)


class ChangeRequestReject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str = Field(max_length=300)


@router.get("/wards/{ward_id}/periods/{period_id}/change-requests")
def list_period_change_requests(
    scope: ReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    request_type: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        clauses = ["r.period_id = %s", "r.ward_id = %s"]
        params: list[Any] = [period_id, scope.ward_id]
        if request_type:
            clauses.append("r.request_type = %s")
            params.append(request_type)
        if status:
            clauses.append("r.status = %s")
            params.append(status)
        sql = (
            f"SELECT {CHANGE_REQUEST_COLUMNS} FROM {CHANGE_REQUEST_FROM} "
            f"WHERE {' AND '.join(clauses)} ORDER BY r.submitted_at DESC, r.id DESC"
        )
        rows = conn.execute(trusted(sql), tuple(params)).fetchall()
    return [change_request_out(r) for r in rows]


@router.get("/change-requests")
def list_global_change_requests(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    request_type: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    submitted_from: Annotated[datetime | None, Query()] = None,
    submitted_to: Annotated[datetime | None, Query()] = None,
    decided_from: Annotated[datetime | None, Query()] = None,
    decided_to: Annotated[datetime | None, Query()] = None,
) -> list[dict[str, Any]]:
    if ward_id is not None and ward_id not in principal.read_ward_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    with db.tx_for_principal(principal) as conn:
        clauses = ["r.tenant_id = %s"]
        params: list[Any] = [principal.tenant_id]
        if ward_id is not None:
            clauses.append("r.ward_id = %s")
            params.append(ward_id)
        if request_type:
            clauses.append("r.request_type = %s")
            params.append(request_type)
        if status:
            clauses.append("r.status = %s")
            params.append(status)
        if submitted_from is not None:
            clauses.append("r.submitted_at >= %s")
            params.append(submitted_from)
        if submitted_to is not None:
            clauses.append("r.submitted_at <= %s")
            params.append(submitted_to)
        if decided_from is not None:
            clauses.append("r.decided_at >= %s")
            params.append(decided_from)
        if decided_to is not None:
            clauses.append("r.decided_at <= %s")
            params.append(decided_to)
        sql = (
            f"SELECT {CHANGE_REQUEST_COLUMNS} FROM {CHANGE_REQUEST_FROM} "
            f"WHERE {' AND '.join(clauses)} ORDER BY r.submitted_at DESC, r.id DESC LIMIT 500"
        )
        rows = conn.execute(trusted(sql), tuple(params)).fetchall()
    return [change_request_out(r) for r in rows]


@router.post("/wards/{ward_id}/periods/{period_id}/change-requests", status_code=201)
def create_change_request(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: ChangeRequestCreate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(
                    403,
                    "STAFF_BINDING_REQUIRED",
                    "请先完成本人实名绑定后再提交申请",
                )
            requester_id = body.requester_staff_id or scope.principal.staff_id
            if requester_id != scope.principal.staff_id:
                raise ApiError(403, "FORBIDDEN", "不能代他人提交班表变更申请")
            period = load_period(conn, scope.ward_id, period_id, lock=False)
        else:
            if not scope.principal.can_write_ward(scope.ward_id):
                raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能提交申请")
            if body.requester_staff_id is None:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "请指定申请人",
                    errors=[{"path": "requester_staff_id", "message": "管理角色必须指定申请人"}],
                )
            requester_id = body.requester_staff_id
            period = load_period(conn, scope.ward_id, period_id, lock=True)

        ensure_planned(period)
        base_ver = int(period["published_version"] or period["roster_version"] or 0)
        if base_ver < 1:
            raise ApiError(409, "NO_ROSTER", "该排班周期尚未生成班表，暂不能发起变更申请")

        norm_payload = validate_change_request_payload(
            conn,
            scope.ward_id,
            period,
            request_type=body.request_type,
            requester_staff_id=requester_id,
            target_staff_id=body.target_staff_id,
            target_date=body.target_date,
            end_date=body.end_date,
            payload=body.payload,
        )

        req_id = uuid7()
        conn.execute(
            """
            INSERT INTO schedule_change_request
                (id, tenant_id, ward_id, period_id, request_type, requester_staff_id,
                 target_staff_id, target_date, end_date, base_roster_version, payload,
                 note, submitted_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                req_id,
                scope.tenant_id,
                scope.ward_id,
                period_id,
                body.request_type,
                requester_id,
                body.target_staff_id,
                body.target_date,
                body.end_date,
                base_ver,
                Jsonb(norm_payload),
                body.note,
                scope.principal.user_id,
            ),
        )
        row = load_change_request_row(conn, req_id)
        audit.record(
            conn,
            request,
            scope,
            "change_request.create",
            "schedule_change_request",
            str(req_id),
            {"request_type": body.request_type, "base_roster_version": base_ver},
        )
        return 201, change_request_out(row)

    def _auth_create(_conn: Conn) -> None:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成实名绑定")
        elif not scope.principal.can_write_ward(scope.ward_id):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能代提交变更申请")

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth_create,
    )


@router.post("/wards/{ward_id}/periods/{period_id}/change-requests/{request_id}/withdraw")
def withdraw_change_request(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    request_id: uuid.UUID,
    body: ChangeRequestWithdraw,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成实名绑定")
            load_period(conn, scope.ward_id, period_id, lock=False)
        else:
            if not scope.principal.can_write_ward(scope.ward_id):
                raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能撤回申请")
            load_period(conn, scope.ward_id, period_id, lock=True)

        existing = conn.execute(
            "SELECT requester_staff_id, status, version FROM schedule_change_request "
            "WHERE id = %s AND period_id = %s FOR UPDATE",
            (request_id, period_id),
        ).fetchone()
        if existing is None:
            # Re-read without FOR UPDATE (SELECT RLS) to distinguish state/owner conflict from 404
            existing = conn.execute(
                "SELECT requester_staff_id, status, version FROM schedule_change_request "
                "WHERE id = %s AND period_id = %s",
                (request_id, period_id),
            ).fetchone()
        if existing is None:
            raise ApiError(404, "REQUEST_NOT_FOUND", "没有找到这条班表变更申请")
        if scope.principal.is_nurse and existing["requester_staff_id"] != scope.principal.staff_id:
            raise ApiError(403, "FORBIDDEN", "仅可撤回本人发起的申请")
        if existing["status"] != "pending":
            raise ApiError(
                409,
                "REQUEST_STATE_CONFLICT",
                "仅待审批的申请可以撤回",
                current_status=existing["status"],
            )
        if existing["version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "该申请已被他人修改，请刷新后重试",
                current_version=existing["version"],
            )
        conn.execute(
            "UPDATE schedule_change_request SET status = 'withdrawn', version = version + 1 "
            "WHERE id = %s AND version = %s",
            (request_id, body.expected_version),
        )
        row = load_change_request_row(conn, request_id)
        audit.record(
            conn,
            request,
            scope,
            "change_request.withdraw",
            "schedule_change_request",
            str(request_id),
        )
        return 200, change_request_out(row)

    def _auth_withdraw(_conn: Conn) -> None:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成实名绑定")
        elif not scope.principal.can_write_ward(scope.ward_id):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能撤回申请")

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth_withdraw,
    )


@router.post("/wards/{ward_id}/periods/{period_id}/change-requests/{request_id}/approve")
def approve_change_request_route(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    request_id: uuid.UUID,
    body: ChangeRequestApprove,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, approve_change_request(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            request_id=request_id,
            expected_version=body.expected_version,
            note=body.note,
        )

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/periods/{period_id}/change-requests/{request_id}/reject")
def reject_change_request(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    request_id: uuid.UUID,
    body: ChangeRequestReject,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        clean_note = body.note.strip()
        if not clean_note:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "驳回申请必须填写原因",
                errors=[{"path": "note", "message": "驳回原因不能为空"}],
            )
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        existing = conn.execute(
            "SELECT status, version FROM schedule_change_request "
            "WHERE id = %s AND period_id = %s FOR UPDATE",
            (request_id, period_id),
        ).fetchone()
        if existing is None:
            raise ApiError(404, "REQUEST_NOT_FOUND", "没有找到这条班表变更申请")
        if existing["status"] != "pending":
            raise ApiError(
                409,
                "REQUEST_STATE_CONFLICT",
                "该申请已处理或已撤回，不能驳回",
                current_status=existing["status"],
            )
        if existing["version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "该申请已被他人修改，请刷新后重试",
                current_version=existing["version"],
            )
        conn.execute(
            """
            UPDATE schedule_change_request
               SET status = 'rejected', decided_by = %s, decided_at = now(),
                   decision_note = %s, version = version + 1
             WHERE id = %s AND version = %s
            """,
            (scope.principal.user_id, clean_note, request_id, body.expected_version),
        )
        row = load_change_request_row(conn, request_id)
        audit.record(
            conn,
            request,
            scope,
            "change_request.reject",
            "schedule_change_request",
            str(request_id),
            {"decision_note": clean_note},
        )
        dispatch_change_request_bcc(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            req_row=row,
            decision="rejected",
            created_by=scope.principal.user_id,
        )
        return 200, change_request_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
