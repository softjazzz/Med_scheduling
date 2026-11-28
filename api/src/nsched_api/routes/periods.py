"""Schedule periods and head-nurse-entered leave / wishes (S07 AC-01, AC-02)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.approvals import (
    approval_out,
    derive_workflow_status,
    load_active_approval,
    load_active_approvals_by_period,
)
from nsched_api.domain.leave_coverage import enforce_leave_coverage_rules
from nsched_api.domain.preferences import (
    assert_preference_open,
    effective_preference_deadline,
    is_preference_locked,
    lock_and_check_wish_quota,
)
from nsched_api.domain.week_dependency import (
    WeekDependencyCheck,
    evaluate_period_week1_dependency,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7

router = APIRouter(tags=["periods"])

MIN_DAYS, MAX_DAYS = 7, 62
PERIOD_COLUMNS = (
    "id, start_date, end_date, holidays, roster_version, requests_version, version, "
    "published_version, origin, approval_required, preference_deadline_at"
)
REQUEST_COLUMNS = (
    "r.id, r.staff_id, s.code AS staff_code, r.kind, r.start_date, r.end_date, r.wish_mode, "
    "r.wish_target, r.shift_codes, r.version, r.withdrawn_at, r.created_at"
)


class PeriodCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: date
    end_date: date
    holidays: list[date] = Field(default=[], max_length=62)
    approval_required: bool = False
    preference_deadline_at: datetime | None = None


class PeriodPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    holidays: list[date] | None = Field(default=None, max_length=62)
    approval_required: bool | None = None
    preference_deadline_at: datetime | None = None


class RequestCreate(BaseModel):
    """No reason field on purpose: reasons are not collected (PRD section 8)."""

    model_config = ConfigDict(extra="forbid")

    staff_id: uuid.UUID | None = None
    kind: Literal["leave", "wish"]
    start_date: date
    end_date: date
    wish_mode: Literal["prefer", "avoid"] | None = None
    wish_target: Literal["shifts", "work", "rest"] | None = None
    shift_codes: list[str] = Field(default=[], max_length=20)


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int


def period_out(
    row: dict,
    *,
    active_approval: dict[str, Any] | None = None,
    dependency: WeekDependencyCheck | None = None,
    is_nurse: bool = False,
) -> dict[str, Any]:
    published_version = row["published_version"]
    exposed_roster_version = (
        (int(published_version) if published_version is not None else 0)
        if is_nurse
        else row["roster_version"]
    )
    return {
        "id": str(row["id"]),
        "start_date": row["start_date"].isoformat(),
        "end_date": row["end_date"].isoformat(),
        "days": (row["end_date"] - row["start_date"]).days + 1,
        "holidays": sorted(d.isoformat() for d in row["holidays"]),
        "roster_version": exposed_roster_version,
        "requests_version": row["requests_version"],
        "version": row["version"],
        "published_version": published_version,
        "origin": row["origin"],
        "approval_required": bool(row.get("approval_required", False)),
        "workflow_status": derive_workflow_status(row, active_approval, is_nurse=is_nurse),
        "active_approval": (
            None if is_nurse or active_approval is None else approval_out(active_approval)
        ),
        "week1_dependency_stale": False if is_nurse or dependency is None else dependency.stale,
        "depends_on_period_id": (
            None
            if is_nurse or dependency is None or dependency.depends_on_period_id is None
            else str(dependency.depends_on_period_id)
        ),
        "depends_on_week1_version": (
            None if is_nurse or dependency is None else dependency.expected_week1_version
        ),
        "current_week1_version": (
            None if is_nurse or dependency is None else dependency.current_week1_version
        ),
        "preference_deadline_at": (
            row["preference_deadline_at"].isoformat()
            if row.get("preference_deadline_at") is not None
            else None
        ),
        "effective_preference_deadline_at": effective_preference_deadline(row).isoformat(),
        "preference_locked": is_preference_locked(row),
    }


def request_out(row: dict) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "staff_id": str(row["staff_id"]),
        "staff_code": row["staff_code"],
        "kind": row["kind"],
        "start_date": row["start_date"].isoformat(),
        "end_date": row["end_date"].isoformat(),
        "wish_mode": row["wish_mode"],
        "wish_target": row["wish_target"],
        "shift_codes": sorted(row["shift_codes"]),
        "version": row["version"],
        "withdrawn": row["withdrawn_at"] is not None,
    }


def invalid(code: str, title: str, errors: list[dict[str, str]]) -> ApiError:
    return ApiError(422, code, title, "请按提示修改", errors)


def load_period(conn: Conn, ward_id: uuid.UUID, period_id: uuid.UUID, lock: bool = False) -> dict:
    row = conn.execute(
        f"SELECT {PERIOD_COLUMNS} FROM schedule_period WHERE id = %s AND ward_id = %s"
        + (" FOR UPDATE" if lock else ""),
        (period_id, ward_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到这个排班周期")
    return row


def ensure_planned(period: dict) -> None:
    """Imported history is what happened: it is not generated, edited or changed (S04-Q5)."""
    if period.get("origin") == "imported":
        raise ApiError(
            409,
            "PERIOD_IMPORTED",
            "这是导入的历史周期，不能修改",
            "历史周期只用于台账、统计和规律分析",
        )


def _check_holidays(holidays: list[date], start: date, end: date) -> list[dict[str, str]]:
    outside = sorted(d.isoformat() for d in holidays if not start <= d <= end)
    if outside:
        return [{"path": "holidays", "message": f"不在周期内：{', '.join(outside)}"}]
    return []


@router.get("/wards/{ward_id}/periods")
def list_periods(
    scope: ReadScope, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            f"SELECT {PERIOD_COLUMNS} FROM schedule_period WHERE ward_id = %s "
            "ORDER BY start_date DESC",
            (scope.ward_id,),
        ).fetchall()
        active_by_period = (
            {}
            if scope.principal.is_nurse
            else load_active_approvals_by_period(conn, [r["id"] for r in rows])
        )
        dep_by_period = (
            {}
            if scope.principal.is_nurse
            else {
                r["id"]: evaluate_period_week1_dependency(conn, scope.ward_id, r)
                for r in rows
                if r["roster_version"] > 0
            }
        )
    return [
        period_out(
            r,
            active_approval=active_by_period.get(r["id"]),
            dependency=dep_by_period.get(r["id"]),
            is_nurse=scope.principal.is_nurse,
        )
        for r in rows
    ]


@router.get("/wards/{ward_id}/periods/{period_id}")
def get_period(
    scope: ReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        row = load_period(conn, scope.ward_id, period_id)
        active = None if scope.principal.is_nurse else load_active_approval(conn, period_id)
        dep = (
            None
            if scope.principal.is_nurse
            else evaluate_period_week1_dependency(conn, scope.ward_id, row)
        )
    return period_out(
        row, active_approval=active, dependency=dep, is_nurse=scope.principal.is_nurse
    )


@router.post("/wards/{ward_id}/periods", status_code=201)
def create_period(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: PeriodCreate
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        days = (body.end_date - body.start_date).days + 1
        errors = _check_holidays(body.holidays, body.start_date, body.end_date)
        if not MIN_DAYS <= days <= MAX_DAYS:
            errors.append(
                {"path": "end_date", "message": f"周期长度为 {days} 天，应在 7–62 天之间"}
            )
        if errors:
            raise invalid("PERIOD_INVALID", "排班周期不符合要求", errors)
        conn.execute("SELECT 1 FROM ward WHERE id = %s FOR UPDATE", (scope.ward_id,))
        clash = conn.execute(
            "SELECT start_date, end_date FROM schedule_period "
            "WHERE ward_id = %s AND start_date <= %s AND end_date >= %s",
            (scope.ward_id, body.end_date, body.start_date),
        ).fetchone()
        if clash:
            raise invalid(
                "PERIOD_OVERLAP",
                "与已有周期重叠",
                [
                    {
                        "path": "start_date",
                        "message": f"已有周期 {clash['start_date']} 至 {clash['end_date']}",
                    }
                ],
            )
        row = conn.execute(
            "INSERT INTO schedule_period "
            "(id, tenant_id, ward_id, start_date, end_date, holidays, approval_required, "
            "preference_deadline_at) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {PERIOD_COLUMNS}",
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                body.start_date,
                body.end_date,
                sorted(set(body.holidays)),
                body.approval_required,
                body.preference_deadline_at,
            ),
        ).fetchone()
        assert row is not None
        audit.record(
            conn,
            request,
            scope,
            "period.create",
            "period",
            str(row["id"]),
            {"start": body.start_date.isoformat(), "end": body.end_date.isoformat()},
        )
        return 201, period_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.patch("/wards/{ward_id}/periods/{period_id}")
def patch_period(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: PeriodPatch,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        has_deadline_field = "preference_deadline_at" in body.model_fields_set
        if body.holidays is None and body.approval_required is None and not has_deadline_field:
            raise invalid(
                "PERIOD_INVALID",
                "排班周期不符合要求",
                [{"path": "holidays", "message": "至少提供一个待修改字段"}],
            )
        next_holidays = (
            sorted(set(body.holidays))
            if body.holidays is not None
            else sorted(set(period["holidays"]))
        )
        if body.holidays is not None:
            errors = _check_holidays(body.holidays, period["start_date"], period["end_date"])
            if errors:
                raise invalid("PERIOD_INVALID", "排班周期不符合要求", errors)
        next_approval_required = (
            body.approval_required
            if body.approval_required is not None
            else bool(period["approval_required"])
        )
        next_deadline = (
            body.preference_deadline_at
            if has_deadline_field
            else period.get("preference_deadline_at")
        )
        input_changed = next_holidays != sorted(set(period["holidays"]))
        row = conn.execute(
            "UPDATE schedule_period SET holidays = %s, approval_required = %s, "
            "preference_deadline_at = %s, "
            "version = version + 1, requests_version = requests_version + %s "
            f"WHERE id = %s AND version = %s RETURNING {PERIOD_COLUMNS}",
            (
                next_holidays,
                next_approval_required,
                next_deadline,
                int(input_changed),
                period_id,
                body.expected_version,
            ),
        ).fetchone()
        if row is None:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "排班周期已被他人修改，请刷新后重试",
                current_version=period["version"],
            )
        active = load_active_approval(conn, period_id)
        audit.record(conn, request, scope, "period.update", "period", str(period_id))
        return 200, period_out(row, active_approval=active)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


# -- requests ----------------------------------------------------------------------------


def _check_request(
    conn: Conn,
    ward_id: uuid.UUID,
    period: dict,
    body: RequestCreate,
    *,
    staff_id: uuid.UUID,
) -> None:
    errors = []
    staff = conn.execute(
        "SELECT 1 FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
        (staff_id, ward_id),
    ).fetchone()
    if staff is None:
        errors.append({"path": "staff_id", "message": "本科室没有这名在册人员"})
    if body.end_date < body.start_date:
        errors.append({"path": "end_date", "message": "结束日期早于开始日期"})
    if body.start_date < period["start_date"] or body.end_date > period["end_date"]:
        errors.append({"path": "start_date", "message": "日期必须在排班周期内"})
    if body.kind == "leave":
        if body.wish_mode or body.wish_target or body.shift_codes:
            errors.append({"path": "kind", "message": "请假不需要意愿相关的字段"})
    else:
        if body.wish_mode is None:
            errors.append({"path": "wish_mode", "message": "请选择希望或不希望"})
        if body.wish_target is None:
            errors.append({"path": "wish_target", "message": "请选择班种、上班或休息"})
        if body.wish_target == "shifts":
            if not body.shift_codes:
                errors.append({"path": "shift_codes", "message": "请选择至少一个班种"})
            known = {
                r["code"]
                for r in conn.execute(
                    "SELECT code FROM shift_type WHERE ward_id = %s AND archived_at IS NULL",
                    (ward_id,),
                ).fetchall()
            }
            unknown = sorted(set(body.shift_codes) - known)
            if unknown:
                errors.append(
                    {"path": "shift_codes", "message": f"没有这些班种：{', '.join(unknown)}"}
                )
        elif body.shift_codes:
            errors.append({"path": "shift_codes", "message": "只有按班种表达意愿时才需要选择班种"})
    if errors:
        raise invalid("REQUEST_INVALID", "请假或意愿不符合要求", errors)


@router.get("/wards/{ward_id}/periods/{period_id}/requests")
def list_requests(
    scope: ReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    include_withdrawn: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                return []
            rows = conn.execute(
                f"SELECT {REQUEST_COLUMNS} FROM period_request r JOIN staff s ON s.id = r.staff_id "
                "WHERE r.period_id = %s AND r.staff_id = %s"
                + ("" if include_withdrawn else " AND r.withdrawn_at IS NULL")
                + " ORDER BY r.start_date, s.code, r.id",
                (period_id, scope.principal.staff_id),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT {REQUEST_COLUMNS} FROM period_request r JOIN staff s ON s.id = r.staff_id "
                "WHERE r.period_id = %s"
                + ("" if include_withdrawn else " AND r.withdrawn_at IS NULL")
                + " ORDER BY r.start_date, s.code, r.id",
                (period_id,),
            ).fetchall()
    return [request_out(r) for r in rows]


def _bump_requests(conn: Conn, period_id: uuid.UUID) -> None:
    conn.execute("SELECT bump_period_requests_version(%s)", (period_id,))


@router.post("/wards/{ward_id}/periods/{period_id}/requests", status_code=201)
def create_request(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: RequestCreate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(
                    403,
                    "STAFF_BINDING_REQUIRED",
                    "请先完成本人实名绑定后再提交排班意愿",
                )
            if body.kind != "wish":
                raise ApiError(403, "FORBIDDEN", "护士仅可自助提交本人排班意愿")
            target_staff_id = body.staff_id or scope.principal.staff_id
            if target_staff_id != scope.principal.staff_id:
                raise ApiError(403, "FORBIDDEN", "不能代他人提交排班意愿")
            period = load_period(conn, scope.ward_id, period_id, lock=False)
            ensure_planned(period)
            assert_preference_open(period)
            lock_and_check_wish_quota(conn, period_id, target_staff_id)
        else:
            if not scope.principal.can_write_ward(scope.ward_id):
                raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能修改")
            if body.staff_id is None:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "请指定人员",
                    errors=[{"path": "staff_id", "message": "管理角色录入时必须指定 staff_id"}],
                )
            target_staff_id = body.staff_id
            period = load_period(conn, scope.ward_id, period_id, lock=True)
            ensure_planned(period)
            if body.kind == "wish":
                lock_and_check_wish_quota(conn, period_id, target_staff_id)

        _check_request(conn, scope.ward_id, period, body, staff_id=target_staff_id)
        if body.kind == "leave":
            enforce_leave_coverage_rules(
                conn,
                scope.ward_id,
                period,
                staff_id=target_staff_id,
                start_date=body.start_date,
                end_date=body.end_date,
            )
        request_id = uuid7()
        conn.execute(
            """
            INSERT INTO period_request
                (id, tenant_id, ward_id, period_id, staff_id, kind, start_date, end_date,
                 wish_mode, wish_target, shift_codes, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                request_id,
                scope.tenant_id,
                scope.ward_id,
                period_id,
                target_staff_id,
                body.kind,
                body.start_date,
                body.end_date,
                body.wish_mode,
                body.wish_target,
                sorted(set(body.shift_codes)),
                scope.principal.user_id,
            ),
        )
        _bump_requests(conn, period_id)
        row = conn.execute(
            f"SELECT {REQUEST_COLUMNS} FROM period_request r JOIN staff s ON s.id = r.staff_id "
            "WHERE r.id = %s",
            (request_id,),
        ).fetchone()
        assert row is not None
        audit.record(
            conn, request, scope, f"request.{body.kind}", "period_request", str(request_id)
        )
        return 201, request_out(row)

    def _auth_create_req(_conn: Conn) -> None:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(
                    403,
                    "STAFF_BINDING_REQUIRED",
                    "请先完成本人实名绑定后再提交排班意愿",
                )
        elif not scope.principal.can_write_ward(scope.ward_id):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能修改")

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth_create_req,
    )


@router.post("/wards/{ward_id}/periods/{period_id}/requests/{request_id}/withdraw")
def withdraw_request(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    request_id: uuid.UUID,
    body: Expected,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(
                    403,
                    "STAFF_BINDING_REQUIRED",
                    "请先完成本人实名绑定后再操作排班意愿",
                )
            period = load_period(conn, scope.ward_id, period_id, lock=False)
            ensure_planned(period)
            assert_preference_open(period)
            existing = conn.execute(
                "SELECT staff_id, kind, version, withdrawn_at FROM period_request "
                "WHERE id = %s AND period_id = %s",
                (request_id, period_id),
            ).fetchone()
            if existing is None:
                raise ApiError(404, "REQUEST_NOT_FOUND", "没有找到这条请假或意愿")
            if existing["staff_id"] != scope.principal.staff_id or existing["kind"] != "wish":
                raise ApiError(403, "FORBIDDEN", "仅可撤回本人的排班意愿")
            updated = conn.execute(
                "UPDATE period_request SET withdrawn_at = now(), version = version + 1 "
                "WHERE id = %s AND period_id = %s AND staff_id = %s AND kind = 'wish' "
                "AND version = %s AND withdrawn_at IS NULL RETURNING id",
                (request_id, period_id, scope.principal.staff_id, body.expected_version),
            ).fetchone()
            if updated is None:
                raise ApiError(
                    409,
                    "VERSION_CONFLICT",
                    "这条记录已被修改或撤销，请刷新后重试",
                    current_version=existing["version"],
                )
        else:
            if not scope.principal.can_write_ward(scope.ward_id):
                raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能修改")
            period = load_period(conn, scope.ward_id, period_id, lock=True)
            ensure_planned(period)
            updated = conn.execute(
                "UPDATE period_request SET withdrawn_at = now(), version = version + 1 "
                "WHERE id = %s AND period_id = %s AND version = %s AND withdrawn_at IS NULL "
                "RETURNING id",
                (request_id, period_id, body.expected_version),
            ).fetchone()
            if updated is None:
                current = conn.execute(
                    "SELECT version FROM period_request WHERE id = %s AND period_id = %s",
                    (request_id, period_id),
                ).fetchone()
                if current is None:
                    raise ApiError(404, "REQUEST_NOT_FOUND", "没有找到这条请假或意愿")
                raise ApiError(
                    409,
                    "VERSION_CONFLICT",
                    "这条记录已被修改或撤销，请刷新后重试",
                    current_version=current["version"],
                )
        _bump_requests(conn, period_id)
        row = conn.execute(
            f"SELECT {REQUEST_COLUMNS} FROM period_request r JOIN staff s ON s.id = r.staff_id "
            "WHERE r.id = %s",
            (request_id,),
        ).fetchone()
        assert row is not None
        audit.record(conn, request, scope, "request.withdraw", "period_request", str(request_id))
        return 200, request_out(row)

    def _auth_withdraw_req(_conn: Conn) -> None:
        if scope.principal.is_nurse:
            if scope.principal.staff_id is None:
                raise ApiError(
                    403,
                    "STAFF_BINDING_REQUIRED",
                    "请先完成本人实名绑定后再操作排班意愿",
                )
        elif not scope.principal.can_write_ward(scope.ward_id):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能修改")

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth_withdraw_req,
    )
