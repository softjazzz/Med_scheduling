"""S37 (4D): work hours, three comp-leave modes, night allowance claims, freeze & deltas routes."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.auth import CurrentTenantScope, Principal, database, require_pc_channel
from nsched_api.db import Conn, Database
from nsched_api.domain.hours_payroll_export import export_deltas_xlsx
from nsched_api.domain.hours_rules import (
    CompMode,
    RoundingMode,
    ScopeLevel,
    _require_rule_write_access,
    compute_comp_leave,
    get_hours_rules,
    upsert_hours_rules,
)
from nsched_api.domain.night_allowance import (
    CLAIM_WRITE_ROLES,
    StandardScopeLevel,
    _require_claim_write,
    _require_nursing_dept_review,
    _validate_standard_write_scope,
    approve_night_claim,
    create_night_standard,
    create_settled_month_correction,
    generate_night_claim,
    get_night_claim,
    list_night_claims,
    list_night_standards,
    list_settlement_deltas,
    reject_night_claim,
    settle_night_claim,
    submit_night_claim,
    update_night_standard,
)
from nsched_api.domain.work_hours import (
    _require_ward_write,
    accrue_comp_leave,
    create_supplement_or_actual_entry,
    expire_comp_leave,
    list_comp_leave_balances,
    list_work_hour_entries,
    my_hours_comp_summary,
    reconcile_work_hours,
    redeem_comp_leave,
    sync_published_period_hours,
    sync_ward_month_oncall_hours,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

router = APIRouter(prefix="/hours-payroll", tags=["hours-payroll"])


def _has_cached_idempotency_key(conn: Conn, user_id: uuid.UUID, key: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM idempotency_record WHERE user_id = %s AND key = %s",
            (user_id, key),
        ).fetchone()
        is not None
    )


def _authorize_night_standard_update(
    conn: Conn,
    request: Request,
    principal: Principal,
    standard_id: uuid.UUID,
    key: str,
) -> None:
    require_pc_channel(request)
    if principal.role != "nursing_dept":
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可修改夜班费标准")
    if not (
        principal.has_tenant_write_scope
        or principal.write_campus_ids
        or principal.write_department_ids
    ):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前护理部账号无夜班费标准写权限")
    row = conn.execute(
        "SELECT scope_level, scope_id FROM night_allowance_standard "
        "WHERE id = %s AND tenant_id = %s",
        (standard_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        if _has_cached_idempotency_key(conn, principal.user_id, key):
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "已失去目标夜班费标准的访问权限")
        return
    _validate_standard_write_scope(conn, principal, row["scope_level"], row["scope_id"])


def _authorize_night_claim_action(
    conn: Conn,
    request: Request,
    principal: Principal,
    claim_id: uuid.UUID,
    key: str,
    *,
    review: bool = False,
) -> None:
    if review:
        require_pc_channel(request)
        if principal.role != "nursing_dept":
            raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可执行夜班费审核与月结冻结")
    elif principal.role not in CLAIM_WRITE_ROLES:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权提交夜班费申报")
    if not principal.write_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前账号没有病区写权限")
    row = conn.execute(
        "SELECT ward_id FROM night_allowance_claim WHERE id = %s AND tenant_id = %s",
        (claim_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        if _has_cached_idempotency_key(conn, principal.user_id, key):
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "已失去目标夜班费申报单的访问权限")
        return
    if review:
        _require_nursing_dept_review(request, principal, row["ward_id"])
    else:
        _require_claim_write(principal, row["ward_id"])


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class RulesUpsertIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_level: ScopeLevel
    scope_id: uuid.UUID
    expected_version: int | None = Field(default=None, ge=0)
    auto_generate_shift_hours: bool | None = None
    winter_summer_enabled: bool | None = None
    overtime_to_comp_enabled: bool | None = None
    roster_modify_lock_after_publish: bool | None = None
    roster_modify_requires_approval: bool | None = None
    night_claim_workflow_mode: (
        Literal["ward_submit_nursing_approve", "dept_review_nursing_approve"] | None
    ) = None
    standard_day_minutes: int | None = Field(default=None, ge=240, le=720)
    comp_mode: CompMode | None = None
    comp_mode_params: dict[str, Any] | None = None
    comp_rounding_unit_minutes: int | None = None
    comp_rounding_mode: RoundingMode | None = None
    comp_expiry_days: int | None = Field(default=None, ge=1)
    cross_midnight_attribution: Literal["shift_start_date", "shift_end_date"] | None = None
    ward_overridable_keys: list[str] | None = None


class SyncPublishedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    period_id: uuid.UUID


class SyncOncallIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    month: str = Field(min_length=7, max_length=7)


class EntrySupplementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    staff_id: uuid.UUID
    work_date: date
    caliber: Literal["adjusted", "actual"]
    source_kind: Literal["manual_supplement", "actual_attendance"]
    source_entity_id: str = Field(min_length=1, max_length=128)
    workload_minutes: int
    performance_minutes: int
    shift_code: str | None = Field(default=None, max_length=32)
    is_night: bool = False
    night_allowance_eligible: bool = False
    overtime_eligible: bool = False
    perf_eligible: bool = True
    is_cross_midnight: bool = False
    note: str = Field(default="", max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=128)


class CompPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comp_mode: CompMode
    comp_mode_params: dict[str, Any] = Field(default_factory=dict)
    excess_minutes: int = Field(ge=0)
    standard_day_minutes: int = Field(default=480, ge=240, le=720)
    comp_rounding_unit_minutes: int = 240
    comp_rounding_mode: RoundingMode = "floor"


class CompAccrueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    staff_id: uuid.UUID
    settlement_month: str = Field(min_length=7, max_length=7)
    excess_minutes: int = Field(ge=0)
    source_work_hour_entry_id: uuid.UUID | None = None
    source_change_request_id: uuid.UUID | None = None
    as_of_date: date | None = None
    note: str = Field(default="", max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=128)


class CompRedeemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    staff_id: uuid.UUID
    settlement_month: str = Field(min_length=7, max_length=7)
    redeem_minutes: int = Field(gt=0)
    source_work_hour_entry_id: uuid.UUID | None = None
    source_change_request_id: uuid.UUID | None = None
    note: str = Field(default="", max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=128)


class CompExpireIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    as_of_date: date
    staff_id: uuid.UUID | None = None


class NightStandardCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_level: StandardScopeLevel
    scope_id: uuid.UUID
    shift_code: str = Field(min_length=1, max_length=32)
    staff_level: str = Field(default="*", min_length=1, max_length=16)
    unit_amount_cents: int = Field(ge=0)
    summer_multiplier: Decimal = Field(default=Decimal("1.00"))
    holiday_multiplier: Decimal = Field(default=Decimal("1.00"))
    effective_from: date
    effective_to: date | None = None


class NightStandardUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    unit_amount_cents: int | None = Field(default=None, ge=0)
    summer_multiplier: Decimal | None = None
    holiday_multiplier: Decimal | None = None
    effective_to: date | None = None
    active: bool | None = None


class ClaimGenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    settlement_month: str = Field(min_length=7, max_length=7)


class ClaimVersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    review_note: str | None = Field(default=None, max_length=500)


class ClaimRejectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    review_note: str = Field(min_length=1, max_length=500)


class DeltaCorrectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    staff_id: uuid.UUID
    original_month: str = Field(min_length=7, max_length=7)
    original_record_id: uuid.UUID
    original_record_kind: Literal[
        "work_hour_entry",
        "night_allowance_item",
        "oncall_event",
        "change_request",
        "attendance_punch",
    ]
    delta_kind: Literal["hours_and_allowance", "night_allowance", "work_hours", "comp_leave"]
    delta_workload_minutes: int = 0
    delta_performance_minutes: int = 0
    delta_night_count: int = 0
    delta_amount_cents: int = 0
    reason: str = Field(min_length=1, max_length=500)
    correction_key: str | None = Field(default=None, max_length=128)


# ---------------------------------------------------------------------------
# Rules routes (AC-03)
# ---------------------------------------------------------------------------


@router.get("/rules")
def route_get_rules(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    scope_level: Annotated[ScopeLevel | None, Query()] = None,
    scope_id: Annotated[uuid.UUID | None, Query()] = None,
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return get_hours_rules(
            conn,
            scope.principal,
            scope_level=scope_level,
            scope_id=scope_id,
            ward_id=ward_id,
        )


@router.put("/rules")
def route_put_rules(
    request: Request,
    body: RulesUpsertIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    payload = body.model_dump(exclude_unset=True)

    def _op(conn: Conn) -> tuple[int, Any]:
        res = upsert_hours_rules(
            conn,
            request,
            scope.principal,
            scope_level=body.scope_level,
            scope_id=body.scope_id,
            payload=payload,
            expected_version=body.expected_version,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        payload,
        _op,
        authorize=lambda conn: (
            _require_rule_write_access(conn, scope.principal, body.scope_level, body.scope_id)
            and None
        ),
    )


# ---------------------------------------------------------------------------
# Work hours entries & dual-caliber reconcile (AC-01, AC-02)
# ---------------------------------------------------------------------------


@router.get("/entries")
def route_list_entries(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID, Query()],
    month: Annotated[str | None, Query()] = None,
    caliber: Annotated[Literal["plan", "adjusted", "actual"] | None, Query()] = None,
    source_kind: Annotated[str | None, Query()] = None,
    staff_id: Annotated[uuid.UUID | None, Query()] = None,
    include_superseded: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        items = list_work_hour_entries(
            conn,
            scope.principal,
            ward_id=ward_id,
            month=month,
            caliber=caliber,
            source_kind=source_kind,
            staff_id=staff_id,
            include_superseded=include_superseded,
        )
        return {"entries": items}


@router.post("/entries/sync-published")
def route_sync_published(
    request: Request,
    body: SyncPublishedIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        _require_ward_write(scope.principal, body.ward_id)
        res = sync_published_period_hours(
            conn,
            scope.tenant_id,
            body.ward_id,
            body.period_id,
            scope.principal.user_id,
            respect_auto_switch=False,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_ward_write(scope.principal, body.ward_id),
    )


@router.post("/entries/sync-oncall")
def route_sync_oncall(
    request: Request,
    body: SyncOncallIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = sync_ward_month_oncall_hours(
            conn,
            request,
            scope.principal,
            ward_id=body.ward_id,
            month=body.month,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_ward_write(scope.principal, body.ward_id),
    )


@router.post("/entries/supplement")
def route_supplement_entry(
    request: Request,
    body: EntrySupplementIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = create_supplement_or_actual_entry(
            conn,
            request,
            scope.principal,
            ward_id=body.ward_id,
            staff_id=body.staff_id,
            work_date=body.work_date,
            caliber=body.caliber,
            source_kind=body.source_kind,
            source_entity_id=body.source_entity_id,
            workload_minutes=body.workload_minutes,
            performance_minutes=body.performance_minutes,
            shift_code=body.shift_code,
            is_night=body.is_night,
            night_allowance_eligible=body.night_allowance_eligible,
            overtime_eligible=body.overtime_eligible,
            perf_eligible=body.perf_eligible,
            is_cross_midnight=body.is_cross_midnight,
            note=body.note,
            idempotency_key=body.idempotency_key,
        )
        return (200 if res.get("deduplicated") else 201), res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_ward_write(scope.principal, body.ward_id),
    )


@router.get("/reconcile")
def route_reconcile(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID, Query()],
    month: Annotated[str, Query()],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return reconcile_work_hours(conn, scope.principal, ward_id=ward_id, month=month)


# ---------------------------------------------------------------------------
# Comp-leave preview, accrue, redeem, expire, balances (AC-03)
# ---------------------------------------------------------------------------


@router.post("/comp-leave/preview")
def route_comp_preview(
    body: CompPreviewIn,
    scope: CurrentTenantScope,
) -> dict[str, Any]:
    if scope.principal.is_nurse:
        from nsched_api.errors import ApiError

        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权执行调休规则试算")
    calc = compute_comp_leave(
        mode=body.comp_mode,
        params=body.comp_mode_params,
        excess_minutes=body.excess_minutes,
        standard_day_minutes=body.standard_day_minutes,
        rounding_unit_minutes=body.comp_rounding_unit_minutes,
        rounding_mode=body.comp_rounding_mode,
    )
    return {
        "granted_minutes": calc.granted_minutes,
        "granted_days": float(calc.granted_days),
        "calc_trace": calc.calc_trace,
    }


@router.post("/comp-leave/accrue")
def route_comp_accrue(
    request: Request,
    body: CompAccrueIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = accrue_comp_leave(
            conn,
            request,
            scope.principal,
            ward_id=body.ward_id,
            staff_id=body.staff_id,
            settlement_month=body.settlement_month,
            excess_minutes=body.excess_minutes,
            source_work_hour_entry_id=body.source_work_hour_entry_id,
            source_change_request_id=body.source_change_request_id,
            as_of_date=body.as_of_date,
            note=body.note,
            idempotency_key=body.idempotency_key,
        )
        return (201 if res.get("accrued") and not res.get("deduplicated") else 200), res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_ward_write(scope.principal, body.ward_id),
    )


@router.post("/comp-leave/redeem")
def route_comp_redeem(
    request: Request,
    body: CompRedeemIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = redeem_comp_leave(
            conn,
            request,
            scope.principal,
            ward_id=body.ward_id,
            staff_id=body.staff_id,
            settlement_month=body.settlement_month,
            redeem_minutes=body.redeem_minutes,
            source_work_hour_entry_id=body.source_work_hour_entry_id,
            source_change_request_id=body.source_change_request_id,
            note=body.note,
            idempotency_key=body.idempotency_key,
        )
        return (200 if res.get("deduplicated") else 201), res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_ward_write(scope.principal, body.ward_id),
    )


@router.post("/comp-leave/expire")
def route_comp_expire(
    request: Request,
    body: CompExpireIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = expire_comp_leave(
            conn,
            request,
            scope.principal,
            ward_id=body.ward_id,
            as_of_date=body.as_of_date,
            staff_id=body.staff_id,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_ward_write(scope.principal, body.ward_id),
    )


@router.get("/comp-leave/balances")
def route_comp_balances(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID, Query()],
    staff_id: Annotated[uuid.UUID | None, Query()] = None,
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return list_comp_leave_balances(conn, scope.principal, ward_id=ward_id, staff_id=staff_id)


# ---------------------------------------------------------------------------
# Night allowance standards, claims, review, freeze, deltas, export (AC-04, AC-05)
# ---------------------------------------------------------------------------


@router.get("/night-standards")
def route_list_night_standards(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    scope_level: Annotated[StandardScopeLevel | None, Query()] = None,
    scope_id: Annotated[uuid.UUID | None, Query()] = None,
    shift_code: Annotated[str | None, Query()] = None,
    active_only: Annotated[bool, Query()] = True,
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return {
            "standards": list_night_standards(
                conn,
                scope.principal,
                scope_level=scope_level,
                scope_id=scope_id,
                shift_code=shift_code,
                active_only=active_only,
            )
        }


@router.post("/night-standards")
def route_create_night_standard(
    request: Request,
    body: NightStandardCreateIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _auth(conn: Conn) -> None:
        require_pc_channel(request)
        _validate_standard_write_scope(conn, scope.principal, body.scope_level, body.scope_id)

    def _op(conn: Conn) -> tuple[int, Any]:
        res = create_night_standard(
            conn,
            request,
            scope.principal,
            scope_level=body.scope_level,
            scope_id=body.scope_id,
            shift_code=body.shift_code,
            staff_level=body.staff_level,
            unit_amount_cents=body.unit_amount_cents,
            summer_multiplier=body.summer_multiplier,
            holiday_multiplier=body.holiday_multiplier,
            effective_from=body.effective_from,
            effective_to=body.effective_to,
        )
        return 201, res

    return run_write(request, scope, key, body.model_dump(mode="json"), _op, authorize=_auth)


@router.patch("/night-standards/{standard_id}")
def route_update_night_standard(
    request: Request,
    standard_id: uuid.UUID,
    body: NightStandardUpdateIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = update_night_standard(
            conn,
            request,
            scope.principal,
            standard_id,
            expected_version=body.expected_version,
            unit_amount_cents=body.unit_amount_cents,
            summer_multiplier=body.summer_multiplier,
            holiday_multiplier=body.holiday_multiplier,
            effective_to=body.effective_to,
            active=body.active,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda conn: _authorize_night_standard_update(
            conn, request, scope.principal, standard_id, key
        ),
    )


@router.get("/night-claims")
def route_list_night_claims(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    settlement_month: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return {
            "claims": list_night_claims(
                conn,
                scope.principal,
                ward_id=ward_id,
                settlement_month=settlement_month,
                status=status,
            )
        }


@router.get("/night-claims/{claim_id}")
def route_get_night_claim(
    claim_id: uuid.UUID,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return get_night_claim(conn, scope.principal, claim_id)


@router.post("/night-claims/generate")
def route_generate_night_claim(
    request: Request,
    body: ClaimGenerateIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = generate_night_claim(
            conn,
            request,
            scope.principal,
            ward_id=body.ward_id,
            settlement_month=body.settlement_month,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_claim_write(scope.principal, body.ward_id),
    )


@router.post("/night-claims/{claim_id}/submit")
def route_submit_night_claim(
    request: Request,
    claim_id: uuid.UUID,
    body: ClaimVersionIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = submit_night_claim(
            conn, request, scope.principal, claim_id, expected_version=body.expected_version
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda conn: _authorize_night_claim_action(
            conn, request, scope.principal, claim_id, key, review=False
        ),
    )


@router.post("/night-claims/{claim_id}/approve")
def route_approve_night_claim(
    request: Request,
    claim_id: uuid.UUID,
    body: ClaimVersionIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = approve_night_claim(
            conn,
            request,
            scope.principal,
            claim_id,
            expected_version=body.expected_version,
            review_note=body.review_note,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda conn: _authorize_night_claim_action(
            conn, request, scope.principal, claim_id, key, review=True
        ),
    )


@router.post("/night-claims/{claim_id}/reject")
def route_reject_night_claim(
    request: Request,
    claim_id: uuid.UUID,
    body: ClaimRejectIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = reject_night_claim(
            conn,
            request,
            scope.principal,
            claim_id,
            expected_version=body.expected_version,
            review_note=body.review_note,
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda conn: _authorize_night_claim_action(
            conn, request, scope.principal, claim_id, key, review=True
        ),
    )


@router.post("/night-claims/{claim_id}/settle")
def route_settle_night_claim(
    request: Request,
    claim_id: uuid.UUID,
    body: ClaimVersionIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res = settle_night_claim(
            conn, request, scope.principal, claim_id, expected_version=body.expected_version
        )
        return 200, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda conn: _authorize_night_claim_action(
            conn, request, scope.principal, claim_id, key, review=True
        ),
    )


@router.post("/deltas/correction")
def route_delta_correction(
    request: Request,
    body: DeltaCorrectionIn,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
) -> JSONResponse:
    def _op(conn: Conn) -> tuple[int, Any]:
        res, status_code = create_settled_month_correction(
            conn,
            request,
            scope.principal,
            ward_id=body.ward_id,
            staff_id=body.staff_id,
            original_month=body.original_month,
            original_record_id=body.original_record_id,
            original_record_kind=body.original_record_kind,
            delta_kind=body.delta_kind,
            delta_workload_minutes=body.delta_workload_minutes,
            delta_performance_minutes=body.delta_performance_minutes,
            delta_night_count=body.delta_night_count,
            delta_amount_cents=body.delta_amount_cents,
            reason=body.reason,
            correction_key=body.correction_key,
        )
        return status_code, res

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        _op,
        authorize=lambda _conn: _require_claim_write(scope.principal, body.ward_id),
    )


@router.get("/deltas")
def route_list_deltas(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    target_month: Annotated[str | None, Query()] = None,
    original_month: Annotated[str | None, Query()] = None,
    delta_kind: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return {
            "deltas": list_settlement_deltas(
                conn,
                scope.principal,
                ward_id=ward_id,
                target_month=target_month,
                original_month=original_month,
                delta_kind=delta_kind,
                status=status,
            )
        }


@router.get("/deltas/export.xlsx")
def route_export_deltas_xlsx(
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    target_month: Annotated[str | None, Query()] = None,
    original_month: Annotated[str | None, Query()] = None,
    delta_kind: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
) -> Response:
    with db.tx_for_scope(scope) as conn:
        content = export_deltas_xlsx(
            conn,
            request,
            scope.principal,
            ward_id=ward_id,
            target_month=target_month,
            original_month=original_month,
            delta_kind=delta_kind,
            status=status,
        )
    filename = f"settlement-deltas-{target_month or original_month or 'all'}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Nurse strictly desensitized self-summary (AC-06)
# ---------------------------------------------------------------------------


@router.get("/my-summary")
def route_my_summary(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    month: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return my_hours_comp_summary(conn, scope.principal, month=month)
