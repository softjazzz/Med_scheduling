"""Rule governance switches and immutable soft objective order routes (S29 AC-04)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import (
    CurrentPrincipal,
    Principal,
    ReadScope,
    TenantScope,
    WardScope,
    database,
)
from nsched_api.db import Conn, Database
from nsched_api.domain.org import verify_scope_in_tenant
from nsched_api.domain.rule_governance import (
    ScopeLevel,
    authorize_scope_governance_write,
    can_edit_ward_governance,
    resolve_effective_governance,
    resolve_scope_governance,
    soft_objective_order_list,
    upsert_scope_governance,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

router = APIRouter(tags=["rule-governance"])


class RuleGovernanceUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    pregnancy_prohibition_enabled: bool | None = None
    independent_duty_check_enabled: bool | None = None
    department_load_balance_enabled: bool | None = None
    emergency_tier2_tier3_enabled: bool | None = None
    enforce_strict_monotonic: bool | None = None
    night_interval_hours: int | None = Field(default=None, ge=12, le=96)
    monthly_night_max: int | None = Field(default=None, ge=1, le=31)
    daily_work_minutes_max: int | None = Field(default=None, ge=240, le=1440)
    consecutive_night_max: int | None = Field(default=None, ge=1, le=7)
    mentor_capacity: int | None = Field(default=None, ge=1, le=5)
    ward_overridable_keys: list[str] | None = None


def _can_read_scope(principal: Principal, scope_level: ScopeLevel, scope_id: uuid.UUID) -> bool:
    if principal.role == "nursing_dept" and principal.has_tenant_read_scope:
        return True
    if scope_level == "tenant":
        return scope_id == principal.tenant_id
    if scope_level == "campus":
        return scope_id in principal.read_campus_ids
    if scope_level == "department":
        return scope_id in principal.read_department_ids
    if scope_level == "ward":
        return scope_id in principal.read_ward_ids
    return False


@router.get("/rule-governance/soft-objective-order")
def get_soft_objective_order(_principal: CurrentPrincipal) -> dict[str, Any]:
    """Return the hospital-fixed immutable soft objective priority order."""
    return {
        "soft_objective_order": soft_objective_order_list(),
        "immutable": True,
    }


@router.get("/wards/{ward_id}/rule-governance")
def get_ward_rule_governance(
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """Return effective rule governance for a ward; nurses receive a redacted scalar view."""
    with db.tx_for_scope(scope) as conn:
        resolved = resolve_effective_governance(conn, scope.tenant_id, scope.ward_id)

    if scope.principal.is_nurse:
        return {
            "effective": {k: item["value"] for k, item in resolved["effective"].items()},
            "soft_objective_order": resolved["soft_objective_order"],
        }

    resolved["can_edit_ward_governance"] = can_edit_ward_governance(
        scope.principal, scope.ward_id, resolved["ward_overridable_keys"]
    )
    return resolved


@router.get("/rule-governance/scopes/{scope_level}/{scope_id}")
def get_scope_rule_governance(
    scope_level: ScopeLevel,
    scope_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """Return sparse config, version, and effective values for an organization scope node."""
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权查看组织层级规则治理配置")
    if not _can_read_scope(principal, scope_level, scope_id):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权查看该组织范围的规则治理配置")

    with db.tx_for_principal(principal) as conn:
        if not verify_scope_in_tenant(conn, principal.tenant_id, scope_level, scope_id):
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "组织范围不存在或不属于当前医院")
        return resolve_scope_governance(conn, principal.tenant_id, scope_level, scope_id)


@router.put("/rule-governance/scopes/{scope_level}/{scope_id}")
def put_scope_rule_governance(
    request: Request,
    scope_level: ScopeLevel,
    scope_id: uuid.UUID,
    principal: CurrentPrincipal,
    key: IdempotencyKey,
    body: RuleGovernanceUpsert,
) -> JSONResponse:
    """Create or update sparse rule governance configuration for an organization scope."""
    if principal.role not in ("nursing_dept", "head_nurse"):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权修改规则治理配置")

    if principal.role == "head_nurse":
        if scope_level != "ward":
            raise ApiError(403, "ROLE_FORBIDDEN", "护士长仅可修改所属病区的规则治理配置")
        if scope_id not in principal.write_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该病区的规则治理配置")
        if "ward_overridable_keys" in body.model_fields_set:
            raise ApiError(403, "ROLE_FORBIDDEN", "护士长无权修改下放白名单")
    elif principal.role == "nursing_dept" and not principal.has_tenant_read_scope:
        if scope_level == "tenant":
            raise ApiError(
                403,
                "ORG_SCOPE_FORBIDDEN",
                "局部授权的护理部账号无权修改全院级规则治理配置",
            )
        if scope_level == "campus" and scope_id not in principal.write_campus_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该院区的规则治理配置")
        if scope_level == "department" and scope_id not in principal.write_department_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该大科的规则治理配置")
        if scope_level == "ward" and scope_id not in principal.write_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该病区的规则治理配置")

    write_scope: WardScope | TenantScope = (
        WardScope(principal, scope_id) if scope_level == "ward" else TenantScope(principal)
    )
    updates = body.model_dump(exclude={"expected_version"}, exclude_unset=True)

    def _authorize(conn: Conn) -> None:
        authorize_scope_governance_write(conn, principal, scope_level, scope_id, updates)

    def operation(conn: Conn) -> tuple[int, Any]:
        row, before, after = upsert_scope_governance(
            conn,
            principal,
            scope_level,
            scope_id,
            expected_version=body.expected_version,
            updates=updates,
        )
        audit.record(
            conn,
            request,
            write_scope,
            "rule_governance.upsert",
            "rule_governance_switch",
            str(row["id"]),
            {
                "scope_level": scope_level,
                "scope_id": str(scope_id),
                "version": int(row["version"]),
                "before": before,
                "after": after,
            },
        )
        return 200, resolve_scope_governance(conn, principal.tenant_id, scope_level, scope_id)

    return run_write(
        request,
        write_scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_authorize,
    )
