"""Leave coverage rules (embargo / min-on-duty) and same-day conflict query routes (S35 AC-03)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import MANAGER_ROLES, ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.leave_coverage import (
    RULE_COLUMNS,
    evaluate_leave_conflicts,
    rule_out,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7
from nsched_api.routes.periods import load_period

router = APIRouter(tags=["leave-coverage"])


class LeaveCoverageRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_kind: Literal["embargo", "min_on_duty"]
    name: str = Field(min_length=1, max_length=100)
    start_date: date
    end_date: date
    min_total_on_duty: int | None = Field(default=None, ge=0, le=500)
    min_senior_n3: int | None = Field(default=None, ge=0, le=500)
    min_mentor_count: int | None = Field(default=None, ge=0, le=500)
    active: bool = True


class LeaveCoverageRulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    start_date: date | None = None
    end_date: date | None = None
    min_total_on_duty: int | None = Field(default=None, ge=0, le=500)
    min_senior_n3: int | None = Field(default=None, ge=0, le=500)
    min_mentor_count: int | None = Field(default=None, ge=0, le=500)
    active: bool | None = None


def _require_manager(scope: WriteScope) -> None:
    if scope.principal.role not in MANAGER_ROLES:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长及以上管理角色可配置禁休期与在岗底线规则")


def _validate_rule_fields(
    rule_kind: str,
    start_date: date,
    end_date: date,
    min_total: int | None,
    min_n3: int | None,
    min_mentor: int | None,
) -> None:
    errors: list[dict[str, str]] = []
    if end_date < start_date:
        errors.append({"path": "end_date", "message": "结束日期不能早于开始日期"})
    if rule_kind == "min_on_duty" and (min_total is None and min_n3 is None and min_mentor is None):
        errors.append(
            {
                "path": "min_total_on_duty",
                "message": "最小在岗底线规则至少需设置一项人数阈值",
            }
        )
    if errors:
        raise ApiError(422, "VALIDATION_FAILED", "规则内容不符合要求", "请按提示修改", errors)


@router.get("/wards/{ward_id}/leave-coverage-rules")
def list_leave_coverage_rules(
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    include_inactive: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            f"SELECT {RULE_COLUMNS} FROM ward_leave_coverage_rule WHERE ward_id = %s"
            + ("" if include_inactive else " AND active")
            + " ORDER BY start_date, id",
            (scope.ward_id,),
        ).fetchall()
    return [rule_out(r) for r in rows]


@router.post("/wards/{ward_id}/leave-coverage-rules", status_code=201)
def create_leave_coverage_rule(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    body: LeaveCoverageRuleCreate,
) -> JSONResponse:
    _require_manager(scope)

    def operation(conn: Conn) -> tuple[int, Any]:
        _validate_rule_fields(
            body.rule_kind,
            body.start_date,
            body.end_date,
            body.min_total_on_duty,
            body.min_senior_n3,
            body.min_mentor_count,
        )
        rule_id = uuid7()
        row = conn.execute(
            f"""
            INSERT INTO ward_leave_coverage_rule
                (id, tenant_id, ward_id, rule_kind, name, start_date, end_date,
                 min_total_on_duty, min_senior_n3, min_mentor_count, active, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {RULE_COLUMNS}
            """,
            (
                rule_id,
                scope.tenant_id,
                scope.ward_id,
                body.rule_kind,
                body.name.strip(),
                body.start_date,
                body.end_date,
                body.min_total_on_duty if body.rule_kind == "min_on_duty" else None,
                body.min_senior_n3 if body.rule_kind == "min_on_duty" else None,
                body.min_mentor_count if body.rule_kind == "min_on_duty" else None,
                body.active,
                scope.principal.user_id,
            ),
        ).fetchone()
        assert row is not None
        audit.record(
            conn,
            request,
            scope,
            "leave_coverage_rule.create",
            "ward_leave_coverage_rule",
            str(rule_id),
            {"rule_kind": body.rule_kind, "name": body.name.strip()},
        )
        return 201, rule_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.patch("/wards/{ward_id}/leave-coverage-rules/{rule_id}")
def patch_leave_coverage_rule(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    rule_id: uuid.UUID,
    body: LeaveCoverageRulePatch,
) -> JSONResponse:
    _require_manager(scope)

    def operation(conn: Conn) -> tuple[int, Any]:
        existing = conn.execute(
            f"SELECT {RULE_COLUMNS} FROM ward_leave_coverage_rule "
            "WHERE id = %s AND ward_id = %s FOR UPDATE",
            (rule_id, scope.ward_id),
        ).fetchone()
        if existing is None:
            raise ApiError(404, "RULE_NOT_FOUND", "没有找到这条请假底线规则")
        if existing["version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "规则已被他人修改，请刷新后重试",
                current_version=existing["version"],
            )
        fields = body.model_fields_set
        next_name = body.name.strip() if body.name is not None else existing["name"]
        next_start = body.start_date if body.start_date is not None else existing["start_date"]
        next_end = body.end_date if body.end_date is not None else existing["end_date"]
        next_total = (
            body.min_total_on_duty
            if "min_total_on_duty" in fields
            else existing["min_total_on_duty"]
        )
        next_n3 = body.min_senior_n3 if "min_senior_n3" in fields else existing["min_senior_n3"]
        next_mentor = (
            body.min_mentor_count if "min_mentor_count" in fields else existing["min_mentor_count"]
        )
        next_active = body.active if body.active is not None else bool(existing["active"])

        _validate_rule_fields(
            existing["rule_kind"],
            next_start,
            next_end,
            next_total,
            next_n3,
            next_mentor,
        )
        row = conn.execute(
            f"""
            UPDATE ward_leave_coverage_rule
               SET name = %s, start_date = %s, end_date = %s,
                   min_total_on_duty = %s, min_senior_n3 = %s, min_mentor_count = %s,
                   active = %s, version = version + 1, updated_at = now()
             WHERE id = %s AND ward_id = %s AND version = %s
             RETURNING {RULE_COLUMNS}
            """,
            (
                next_name,
                next_start,
                next_end,
                next_total,
                next_n3,
                next_mentor,
                next_active,
                rule_id,
                scope.ward_id,
                body.expected_version,
            ),
        ).fetchone()
        assert row is not None
        audit.record(
            conn,
            request,
            scope,
            "leave_coverage_rule.update",
            "ward_leave_coverage_rule",
            str(rule_id),
        )
        return 200, rule_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/leave-conflicts")
def get_leave_conflicts(
    scope: ReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    start_date: Annotated[date, Query()],
    end_date: Annotated[date, Query()],
    staff_id: Annotated[uuid.UUID | None, Query()] = None,
) -> dict[str, Any]:
    if end_date < start_date:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "结束日期不能早于开始日期",
            errors=[{"path": "end_date", "message": "结束日期不能早于开始日期"}],
        )
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        if start_date < period["start_date"] or end_date > period["end_date"]:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "查询日期必须在排班周期内",
                errors=[{"path": "start_date", "message": "查询日期必须在排班周期内"}],
            )
        candidate_id = scope.principal.staff_id if scope.principal.is_nurse else staff_id
        res = evaluate_leave_conflicts(
            conn,
            scope.ward_id,
            period,
            start_date,
            end_date,
            staff_id=candidate_id,
            is_nurse=scope.principal.is_nurse,
        )
    return {k: v for k, v in res.items() if not k.startswith("_")}
