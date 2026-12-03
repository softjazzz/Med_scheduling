"""Two-level cross-ward support request routes (S43 AC-07)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.auth import CurrentPrincipal, TenantScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.support_requests import (
    SUPPORT_REQUEST_COLUMNS,
    SUPPORT_REQUEST_FROM,
    approve_support_request,
    create_support_request,
    reject_support_request,
    support_request_out,
    withdraw_support_request,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

router = APIRouter(tags=["support-ward-requests"])


class SupportRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_id: uuid.UUID
    home_ward_id: uuid.UUID
    support_ward_id: uuid.UUID
    note: str | None = Field(default=None, max_length=300)


class SupportRequestWithdraw(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class SupportRequestApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=300)


class SupportRequestReject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str = Field(max_length=300)


@router.get("/support-ward-requests/target-wards")
def list_support_target_wards(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
) -> list[dict[str, Any]]:
    """Safe same-hospital ward directory for selecting cross-ward support targets."""
    if not principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅管理者可查看跨区支援目标病区目录")
    with db.tx_for_principal(principal) as conn:
        rows = conn.execute(
            "SELECT ward_id, ward_code, ward_name, department_id, department_code, department_name "
            "FROM tenant_ward_directory()"
        ).fetchall()
    return [
        {
            "ward_id": str(r["ward_id"]),
            "ward_code": r["ward_code"],
            "ward_name": r["ward_name"],
            "department_id": str(r["department_id"]) if r["department_id"] else None,
            "department_code": r["department_code"],
            "department_name": r["department_name"],
        }
        for r in rows
    ]


@router.get("/support-ward-requests")
def list_support_ward_requests(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
    status: Annotated[str | None, Query()] = None,
    approval_level: Annotated[str | None, Query()] = None,
    department_id: Annotated[uuid.UUID | None, Query()] = None,
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
) -> list[dict[str, Any]]:
    if not principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可查看跨区支援申请")
    if ward_id is not None and ward_id not in principal.read_ward_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")

    with db.tx_for_principal(principal) as conn:
        clauses = ["r.tenant_id = %s"]
        params: list[Any] = [principal.tenant_id]
        if status:
            clauses.append("r.status = %s")
            params.append(status)
        if approval_level:
            clauses.append("r.approval_level = %s")
            params.append(approval_level)
        if department_id is not None:
            clauses.append("(r.home_department_id = %s OR r.support_department_id = %s)")
            params.extend([department_id, department_id])
        if ward_id is not None:
            clauses.append("(r.home_ward_id = %s OR r.support_ward_id = %s)")
            params.extend([ward_id, ward_id])
        sql = (
            f"SELECT {SUPPORT_REQUEST_COLUMNS} FROM {SUPPORT_REQUEST_FROM} "
            f"WHERE {' AND '.join(clauses)} ORDER BY r.requested_at DESC, r.id DESC LIMIT 500"
        )
        rows = conn.execute(trusted(sql), tuple(params)).fetchall()
    return [support_request_out(r) for r in rows]


@router.post("/support-ward-requests", status_code=201)
def create_support_ward_request_route(
    request: Request,
    principal: CurrentPrincipal,
    key: IdempotencyKey,
    body: SupportRequestCreate,
) -> JSONResponse:
    scope = TenantScope(principal)

    def _auth(_conn: Conn) -> None:
        if not principal.is_manager:
            raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可发起跨区支援申请")

    def operation(conn: Conn) -> tuple[int, Any]:
        return 201, create_support_request(
            conn,
            request=request,
            principal=principal,
            staff_id=body.staff_id,
            home_ward_id=body.home_ward_id,
            support_ward_id=body.support_ward_id,
            note=body.note,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth,
    )


@router.post("/support-ward-requests/{request_id}/withdraw")
def withdraw_support_ward_request_route(
    request: Request,
    principal: CurrentPrincipal,
    key: IdempotencyKey,
    request_id: uuid.UUID,
    body: SupportRequestWithdraw,
) -> JSONResponse:
    scope = TenantScope(principal)

    def _auth(_conn: Conn) -> None:
        if not principal.is_manager:
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权撤回跨区支援申请")

    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, withdraw_support_request(
            conn,
            request=request,
            principal=principal,
            request_id=request_id,
            expected_version=body.expected_version,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth,
    )


@router.post("/support-ward-requests/{request_id}/approve")
def approve_support_ward_request_route(
    request: Request,
    principal: CurrentPrincipal,
    key: IdempotencyKey,
    request_id: uuid.UUID,
    body: SupportRequestApprove,
) -> JSONResponse:
    scope = TenantScope(principal)

    def _auth(_conn: Conn) -> None:
        if principal.role not in ("dept_head_nurse", "nursing_dept"):
            raise ApiError(403, "ROLE_FORBIDDEN", "仅科护士长或护理部可审批跨区支援申请")

    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, approve_support_request(
            conn,
            request=request,
            principal=principal,
            request_id=request_id,
            expected_version=body.expected_version,
            note=body.note,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth,
    )


@router.post("/support-ward-requests/{request_id}/reject")
def reject_support_ward_request_route(
    request: Request,
    principal: CurrentPrincipal,
    key: IdempotencyKey,
    request_id: uuid.UUID,
    body: SupportRequestReject,
) -> JSONResponse:
    scope = TenantScope(principal)

    def _auth(_conn: Conn) -> None:
        if principal.role not in ("dept_head_nurse", "nursing_dept"):
            raise ApiError(403, "ROLE_FORBIDDEN", "仅科护士长或护理部可驳回跨区支援申请")

    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, reject_support_request(
            conn,
            request=request,
            principal=principal,
            request_id=request_id,
            expected_version=body.expected_version,
            note=body.note,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth,
    )
