"""S38 (4E): Hospital interface routes — delivery batches, HR sync, gate attendance punches,
performance push/replay/export, and Excel temporary supplement.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.auth import CurrentTenantScope, database
from nsched_api.db import Database
from nsched_api.domain.excel_supplement import (
    SupplementKind,
    build_supplement_template_xlsx,
    commit_excel_supplement,
    preview_excel_supplement,
)
from nsched_api.domain.hospital_interfaces import (
    ContractMode,
    PerformanceCaliber,
    PerformancePushMode,
    ScopeLevel,
    export_performance_batch_xlsx,
    get_delivery_batch_detail,
    get_performance_batch,
    ingest_attendance_punches,
    list_delivery_batches,
    list_performance_batches,
    push_performance_batch,
    replay_performance_batch,
    sync_hr_master,
)
from nsched_api.errors import ApiError

router = APIRouter(prefix="/integrations", tags=["hospital-interfaces"])

XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class HrSyncRowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_emp_no: str = Field(min_length=1, max_length=32)
    staff_code: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=32)
    ward_code: str = Field(min_length=1, max_length=64)
    staff_level: str | None = Field(default=None, max_length=16)
    job_title: str | None = Field(default=None, max_length=32)
    phone: str | None = Field(default=None, max_length=32)
    employment_start: date | None = None
    employment_end: date | None = None
    labels: list[str] | None = None


class HrSyncIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivery_id: str | None = Field(default=None, min_length=1, max_length=128)
    contract_mode: ContractMode = "synthetic_contract"
    dry_run: bool = False
    atomic: bool = True
    allow_cross_ward_transfer: bool = False
    records: list[HrSyncRowIn] = Field(min_length=1, max_length=500)


class AttendancePunchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_punch_id: str = Field(min_length=1, max_length=128)
    external_emp_no: str | None = Field(default=None, max_length=32)
    staff_code: str | None = Field(default=None, max_length=64)
    ward_code: str | None = Field(default=None, max_length=64)
    gate_device_id: str = Field(default="", max_length=64)
    punch_type: Literal["work", "leave", "overtime"] = "work"
    shift_code: str | None = Field(default=None, max_length=32)
    clock_in_at: datetime
    clock_out_at: datetime
    is_night: bool | None = None
    night_allowance_eligible: bool | None = None


class AttendancePunchesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivery_id: str | None = Field(default=None, min_length=1, max_length=128)
    contract_mode: ContractMode = "synthetic_contract"
    dry_run: bool = False
    atomic: bool = True
    punches: list[AttendancePunchIn] = Field(min_length=1, max_length=500)


class PerformancePushIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_key: str | None = Field(default=None, min_length=1, max_length=128)
    settlement_month: str = Field(min_length=7, max_length=7)
    scope_level: ScopeLevel = "tenant"
    scope_id: uuid.UUID | None = None
    caliber: PerformanceCaliber = "actual_attendance"
    push_mode: PerformancePushMode = "incremental_delta"
    contract_mode: ContractMode = "synthetic_contract"


def _resolve_delivery_id(body_delivery_id: str | None, header_key: str | None) -> str:
    val = (body_delivery_id or header_key or "").strip()
    if not val:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "必须提供 delivery_id 或 Idempotency-Key 作为批次幂等键",
        )
    return val


@router.get("/batches")
def list_batches_route(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    interface_kind: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, object]:
    with db.tx_for_scope(scope) as conn:
        items = list_delivery_batches(
            conn,
            scope.principal,
            interface_kind=interface_kind,
            status=status,
            limit=limit,
        )
    return {"items": items}


@router.get("/batches/{batch_id}")
def get_batch_route(
    batch_id: uuid.UUID,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
) -> dict[str, object]:
    with db.tx_for_scope(scope) as conn:
        return get_delivery_batch_detail(conn, scope.principal, batch_id)


@router.post("/hr/sync")
def hr_sync_route(
    body: HrSyncIn,
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, object]:
    delivery_id = _resolve_delivery_id(body.delivery_id, idempotency_key)
    with db.tx_for_scope(scope) as conn:
        return sync_hr_master(
            conn,
            request,
            scope.principal,
            delivery_id=delivery_id,
            records=[r.model_dump() for r in body.records],
            contract_mode=body.contract_mode,
            dry_run=body.dry_run,
            atomic=body.atomic,
            allow_cross_ward_transfer=body.allow_cross_ward_transfer,
        )


@router.post("/attendance/punches")
def attendance_punches_route(
    body: AttendancePunchesIn,
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, object]:
    delivery_id = _resolve_delivery_id(body.delivery_id, idempotency_key)
    with db.tx_for_scope(scope) as conn:
        return ingest_attendance_punches(
            conn,
            request,
            scope.principal,
            delivery_id=delivery_id,
            punches=[p.model_dump() for p in body.punches],
            contract_mode=body.contract_mode,
            dry_run=body.dry_run,
            atomic=body.atomic,
        )


@router.post("/performance/push")
def performance_push_route(
    body: PerformancePushIn,
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, object]:
    batch_key = _resolve_delivery_id(body.batch_key, idempotency_key)
    with db.tx_for_scope(scope) as conn:
        return push_performance_batch(
            conn,
            request,
            scope.principal,
            batch_key=batch_key,
            settlement_month=body.settlement_month,
            scope_level=body.scope_level,
            scope_id=body.scope_id,
            caliber=body.caliber,
            push_mode=body.push_mode,
            contract_mode=body.contract_mode,
        )


@router.get("/performance/batches")
def list_performance_batches_route(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    settlement_month: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, object]:
    with db.tx_for_scope(scope) as conn:
        items = list_performance_batches(
            conn, scope.principal, settlement_month=settlement_month, limit=limit
        )
    return {"items": items}


@router.get("/performance/batches/{batch_id}")
def get_performance_batch_route(
    batch_id: uuid.UUID,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
) -> dict[str, object]:
    with db.tx_for_scope(scope) as conn:
        return get_performance_batch(conn, scope.principal, batch_id)


@router.post("/performance/batches/{batch_id}/replay")
def replay_performance_batch_route(
    batch_id: uuid.UUID,
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, object]:
    key = (idempotency_key or "").strip()
    if not key:
        raise ApiError(
            400,
            "IDEMPOTENCY_KEY_REQUIRED",
            "绩效批次重放需要 Idempotency-Key 请求头",
            "每次显式重放请生成一个新的 Idempotency-Key",
        )
    if len(key) > 128:
        raise ApiError(400, "IDEMPOTENCY_KEY_INVALID", "Idempotency-Key 过长")
    with db.tx_for_scope(scope) as conn:
        return replay_performance_batch(
            conn, request, scope.principal, batch_id, replay_delivery_id=key
        )


@router.get("/performance/batches/{batch_id}/export.xlsx")
def export_performance_batch_route(
    batch_id: uuid.UUID,
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
) -> Response:
    with db.tx_for_scope(scope) as conn:
        data, filename = export_performance_batch_xlsx(conn, request, scope.principal, batch_id)
    return Response(
        content=data,
        media_type=XLSX_MEDIA,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/excel-supplement/template.xlsx")
def excel_supplement_template_route(
    scope: CurrentTenantScope,
    kind: Annotated[SupplementKind, Query()],
) -> Response:
    data, filename = build_supplement_template_xlsx(scope.principal, kind)
    return Response(
        content=data,
        media_type=XLSX_MEDIA,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/excel-supplement/preview")
async def excel_supplement_preview_route(
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    kind: Annotated[SupplementKind, Form()],
    ward_id: Annotated[uuid.UUID, Form()],
    file: Annotated[UploadFile, File()],
) -> dict[str, object]:
    content = await file.read()
    with db.tx_for_scope(scope) as conn:
        return preview_excel_supplement(
            conn, request, scope.principal, kind=kind, ward_id=ward_id, content=content
        )


@router.post("/excel-supplement/commit")
async def excel_supplement_commit_route(
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    kind: Annotated[SupplementKind, Form()],
    ward_id: Annotated[uuid.UUID, Form()],
    file: Annotated[UploadFile, File()],
    delivery_id: Annotated[str | None, Form()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, object]:
    eff_delivery_id = _resolve_delivery_id(delivery_id, idempotency_key)
    content = await file.read()
    with db.tx_for_scope(scope) as conn:
        return commit_excel_supplement(
            conn,
            request,
            scope.principal,
            kind=kind,
            ward_id=ward_id,
            delivery_id=eff_delivery_id,
            content=content,
        )
