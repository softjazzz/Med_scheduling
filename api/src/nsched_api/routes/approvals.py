"""Weekly roster approval endpoints (S31 AC-01, AC-02, AC-04)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.auth import CurrentTenantScope, ManagerReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.approvals import (
    decide_approval,
    list_period_approvals,
    list_tenant_approvals,
    submit_approval,
    withdraw_approval,
)
from nsched_api.domain.wards import lock_config
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.routes.periods import ensure_planned, load_period

router = APIRouter(tags=["approvals"])


class ApprovalSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=200)


class ApprovalAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=200)


class ApprovalReject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str = Field(min_length=1, max_length=200)


def _require_approval_submit(scope: WriteScope) -> None:
    if not scope.principal.can_submit_approval(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权提交或撤回排班审批")


def _require_approval_decide(scope: WriteScope) -> None:
    if not scope.principal.can_decide_approval(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "仅大科护长或护理部可审批或驳回排班")


@router.post("/wards/{ward_id}/periods/{period_id}/approvals/submit", status_code=201)
def submit_period_approval(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: ApprovalSubmit,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        return 201, submit_approval(conn, request, scope, period, body.expected_version, body.note)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_approval_submit(scope),
    )


@router.post("/wards/{ward_id}/periods/{period_id}/approvals/{approval_id}/withdraw")
def withdraw_period_approval(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    approval_id: uuid.UUID,
    body: ApprovalAction,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        return 200, withdraw_approval(
            conn, request, scope, period, approval_id, body.expected_version, body.note
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_approval_submit(scope),
    )


@router.post("/wards/{ward_id}/periods/{period_id}/approvals/{approval_id}/approve")
def approve_period_approval(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    approval_id: uuid.UUID,
    body: ApprovalAction,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        return 200, decide_approval(
            conn, request, scope, period, approval_id, "approve", body.expected_version, body.note
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_approval_decide(scope),
    )


@router.post("/wards/{ward_id}/periods/{period_id}/approvals/{approval_id}/reject")
def reject_period_approval(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    approval_id: uuid.UUID,
    body: ApprovalReject,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        return 200, decide_approval(
            conn, request, scope, period, approval_id, "reject", body.expected_version, body.note
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_approval_decide(scope),
    )


@router.get("/wards/{ward_id}/periods/{period_id}/approvals")
def get_period_approvals(
    scope: ManagerReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        return list_period_approvals(conn, period_id)


@router.get("/approvals")
def filter_approvals(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    status: Annotated[
        Literal["pending_approval", "approved", "rejected", "withdrawn", "invalidated"] | None,
        Query(),
    ] = None,
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    period_id: Annotated[uuid.UUID | None, Query()] = None,
    decided_by: Annotated[uuid.UUID | None, Query()] = None,
    submitted_by: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, Any]]:
    if scope.principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权查看审批记录")
    with db.tx_for_scope(scope) as conn:
        return list_tenant_approvals(
            conn,
            scope,
            status=status,
            ward_id=ward_id,
            period_id=period_id,
            decided_by=decided_by,
            submitted_by=submitted_by,
            limit=limit,
        )
