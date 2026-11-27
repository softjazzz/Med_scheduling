"""Structured errors: RFC 9457 problem details with stable codes (S03 AC-11, AC-12)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("nsched_api")

PROBLEM_JSON = "application/problem+json"

# Unique indexes -> (code, message) for 409 responses.
UNIQUE_CONSTRAINTS = {
    "staff_code": ("STAFF_CODE_TAKEN", "该代号已被本科室的人员使用"),
    "staff_employee_no_active": ("EMPLOYEE_NO_TAKEN", "该工号已存在"),
    "shift_type_code_active": ("SHIFT_CODE_TAKEN", "该班种代码已存在"),
    "hospital_shift_template_tenant_id_code_key": (
        "SHIFT_TEMPLATE_CODE_TAKEN",
        "该班种模板代码已存在",
    ),
    "rule_governance_switch_tenant_id_scope_level_scope_id_key": (
        "VERSION_CONFLICT",
        "规则治理配置已被他人修改，请刷新后重试",
    ),
    "rule_set_version_pkey": ("VERSION_CONFLICT", "规则集已被他人修改，请刷新后重试"),
    "solve_job_one_active": ("JOB_ALREADY_ACTIVE", "这个周期已有正在进行的生成任务"),
    "solve_period_lock_pkey": ("JOB_ALREADY_ACTIVE", "这个周期已有正在进行的生成任务"),
    "staff_support_ward_active_uniq": (
        "SUPPORT_WARD_ALREADY_GRANTED",
        "该人员已获授权支援目标病区",
    ),
    "roster_version_period_id_version_key": ("VERSION_CONFLICT", "班表已被他人修改，请刷新后重试"),
    "roster_approval_one_active_per_period": (
        "APPROVAL_ALREADY_ACTIVE",
        "该排班周期已有待审批或已审批的记录",
    ),
    "open_shift_active_slot_uniq": (
        "OPEN_SHIFT_DUPLICATE",
        "该日期班次岗位已存在未关闭的开放班",
    ),
    "oncall_definition_active_name_uniq": (
        "ONCALL_DUPLICATE",
        "该范围内已存在同名的启用听班定义",
    ),
    "oncall_schedule_active_entry_uniq": (
        "ONCALL_DUPLICATE",
        "该听班定义下该人员当日已存在排班条目",
    ),
    "oncall_event_staff_active_arrived_uniq": (
        "ONCALL_DUTY_CONFLICT",
        "该人员当前已有进行中的听班到岗事件",
    ),
}


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str = "",
        errors: Sequence[dict[str, Any]] = (),
        **extra: Any,
    ) -> None:
        super().__init__(f"{code}: {title}")
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.errors = list(errors)
        self.extra = extra


def trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", "")


def problem(request: Request, err: ApiError) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"https://nsched.invalid/problems/{err.code.lower()}",
        "title": err.title,
        "status": err.status,
        "code": err.code,
        "detail": err.detail,
        "trace_id": trace_id(request),
    }
    if err.errors:
        body["errors"] = err.errors
    body.update(err.extra)
    return JSONResponse(
        body,
        status_code=err.status,
        media_type=PROBLEM_JSON,
        headers={"X-Trace-Id": trace_id(request)},
    )


def _loc_path(loc: Sequence[int | str]) -> str:
    parts = list(loc)
    if parts and parts[0] == "body":
        parts = parts[1:]
    path = ""
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path


def validation_error(exc: RequestValidationError) -> ApiError:
    errors = [{"path": _loc_path(e["loc"]), "message": e["msg"]} for e in exc.errors()]
    return ApiError(422, "VALIDATION_FAILED", "请求内容不符合要求", "请检查标出的字段", errors)


def integrity_error(exc: psycopg.IntegrityError) -> ApiError:
    constraint = exc.diag.constraint_name or ""
    if isinstance(exc, psycopg.errors.UniqueViolation):
        code, message = UNIQUE_CONSTRAINTS.get(constraint, ("CONFLICT", "数据已存在"))
        return ApiError(409, code, message)
    return ApiError(409, "CONSTRAINT_VIOLATION", "数据不满足约束，未保存")


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return problem(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return problem(request, validation_error(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            err = ApiError(404, "NOT_FOUND", "没有这个地址")
        elif exc.status_code == 405:
            err = ApiError(405, "METHOD_NOT_ALLOWED", "不支持这个操作")
        else:
            err = ApiError(exc.status_code, "HTTP_ERROR", str(exc.detail))
        return problem(request, err)

    @app.exception_handler(psycopg.IntegrityError)
    async def _integrity(request: Request, exc: psycopg.IntegrityError) -> JSONResponse:
        return problem(request, integrity_error(exc))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error trace_id=%s", trace_id(request))
        err = ApiError(500, "INTERNAL", "服务内部错误", "请稍后重试；如果问题持续，请提供 trace_id")
        return problem(request, err)
