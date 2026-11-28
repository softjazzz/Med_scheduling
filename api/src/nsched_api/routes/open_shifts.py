"""Open shift routes (4-state: open -> claimed -> approved -> closed) (S35 AC-04)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.open_shifts import (
    OPEN_SHIFT_COLUMNS,
    OPEN_SHIFT_FROM,
    approve_open_shift,
    claim_open_shift,
    close_open_shift,
    create_open_shift,
    open_shift_out,
    withdraw_open_shift_claim,
)
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.routes.periods import load_period

router = APIRouter(tags=["open-shifts"])


class OpenShiftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_date: date
    shift_code: str = Field(min_length=1, max_length=32)
    slot: Literal["primary", "standby", "oncall_tier2", "oncall_tier3"] = "primary"
    source_staff_id: uuid.UUID | None = None
    note: str | None = Field(default=None, max_length=300)


class OpenShiftExpected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class OpenShiftApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    auto_close: bool = True
    note: str | None = Field(default=None, max_length=300)
    service_scope: dict[str, str] | None = None


class OpenShiftClose(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    close_reason: str | None = Field(default=None, max_length=200)


@router.get("/wards/{ward_id}/periods/{period_id}/open-shifts")
def list_open_shifts(
    scope: ReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    status: Annotated[str | None, Query()] = None,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        clauses = ["o.period_id = %s", "o.ward_id = %s"]
        params: list[Any] = [period_id, scope.ward_id]
        if status:
            clauses.append("o.status = %s")
            params.append(status)
        sql = (
            f"SELECT {OPEN_SHIFT_COLUMNS} FROM {OPEN_SHIFT_FROM} "
            f"WHERE {' AND '.join(clauses)} ORDER BY o.work_date, o.created_at DESC"
        )
        rows = conn.execute(trusted(sql), tuple(params)).fetchall()
    return [open_shift_out(r) for r in rows]


@router.post("/wards/{ward_id}/periods/{period_id}/open-shifts", status_code=201)
def create_open_shift_route(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: OpenShiftCreate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 201, create_open_shift(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            work_date=body.work_date,
            shift_code=body.shift_code,
            slot=body.slot,
            source_staff_id=body.source_staff_id,
            note=body.note,
        )

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


def _require_bound_nurse_claim(scope: ReadScope) -> None:
    if not scope.principal.is_nurse:
        from nsched_api.errors import ApiError

        raise ApiError(403, "ROLE_FORBIDDEN", "仅在册护士可自助认领开放班")
    if scope.principal.staff_id is None:
        from nsched_api.errors import ApiError

        raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成本人实名绑定")


def _require_withdraw_open_shift_claim(scope: ReadScope) -> None:
    if scope.principal.is_nurse:
        if scope.principal.staff_id is None:
            from nsched_api.errors import ApiError

            raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成本人实名绑定")
    elif not scope.principal.can_write_ward(scope.ward_id):
        from nsched_api.errors import ApiError

        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权释放该开放班认领")


@router.post("/wards/{ward_id}/periods/{period_id}/open-shifts/{open_shift_id}/claim")
def claim_open_shift_route(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    body: OpenShiftExpected,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, claim_open_shift(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            open_shift_id=open_shift_id,
            expected_version=body.expected_version,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_bound_nurse_claim(scope),
    )


@router.post("/wards/{ward_id}/periods/{period_id}/open-shifts/{open_shift_id}/withdraw-claim")
def withdraw_open_shift_claim_route(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    body: OpenShiftExpected,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, withdraw_open_shift_claim(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            open_shift_id=open_shift_id,
            expected_version=body.expected_version,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_withdraw_open_shift_claim(scope),
    )


@router.post("/wards/{ward_id}/periods/{period_id}/open-shifts/{open_shift_id}/approve")
def approve_open_shift_route(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    body: OpenShiftApprove,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, approve_open_shift(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            open_shift_id=open_shift_id,
            expected_version=body.expected_version,
            auto_close=body.auto_close,
            note=body.note,
            service_scope=body.service_scope,
        )

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/periods/{period_id}/open-shifts/{open_shift_id}/close")
def close_open_shift_route(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    open_shift_id: uuid.UUID,
    body: OpenShiftClose,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, close_open_shift(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            open_shift_id=open_shift_id,
            expected_version=body.expected_version,
            close_reason=body.close_reason,
        )

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
