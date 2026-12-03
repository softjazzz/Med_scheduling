"""Nurse self-service leave request routes with attachment upload/download & H5 approval (S43)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import UploadFile

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, ReadScope, WriteScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.leave_requests import (
    ALLOWED_LEAVE_TYPES,
    LEAVE_REQUEST_COLUMNS,
    LEAVE_REQUEST_FROM,
    MAX_ATTACHMENT_BYTES,
    approve_leave_request,
    leave_request_out,
    load_leave_request_row,
    reject_leave_request,
    validate_attachment,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7
from nsched_api.routes.periods import ensure_planned, load_period

router = APIRouter(tags=["leave-requests"])


class LeaveRequestWithdraw(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class LeaveRequestApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=300)


class LeaveRequestReject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    note: str = Field(max_length=300)


def _parse_iso_date(raw: Any, field_name: str) -> date:
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "日期格式不正确",
            errors=[{"path": field_name, "message": "必须提供 YYYY-MM-DD 格式的日期"}],
        )
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "日期格式不正确",
            errors=[{"path": field_name, "message": "必须提供 YYYY-MM-DD 格式的日期"}],
        ) from exc


def _parse_optional_uuid(raw: Any, field_name: str) -> uuid.UUID | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, uuid.UUID):
        return raw
    try:
        return uuid.UUID(str(raw).strip())
    except ValueError as exc:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "人员编号格式不正确",
            errors=[{"path": field_name, "message": "无效的 UUID"}],
        ) from exc


@router.get("/wards/{ward_id}/periods/{period_id}/leave-requests")
def list_period_leave_requests(
    scope: ReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    status: Annotated[str | None, Query()] = None,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        clauses = ["lr.period_id = %s", "lr.ward_id = %s"]
        params: list[Any] = [period_id, scope.ward_id]
        if status:
            clauses.append("lr.status = %s")
            params.append(status)
        sql = (
            f"SELECT {LEAVE_REQUEST_COLUMNS} FROM {LEAVE_REQUEST_FROM} "
            f"WHERE {' AND '.join(clauses)} ORDER BY lr.submitted_at DESC, lr.id DESC"
        )
        rows = conn.execute(trusted(sql), tuple(params)).fetchall()
    return [leave_request_out(r) for r in rows]


@router.get("/leave-requests")
def list_global_leave_requests(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    period_id: Annotated[uuid.UUID | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
) -> list[dict[str, Any]]:
    if ward_id is not None and ward_id not in principal.read_ward_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    with db.tx_for_principal(principal) as conn:
        clauses = ["lr.tenant_id = %s"]
        params: list[Any] = [principal.tenant_id]
        if ward_id is not None:
            clauses.append("lr.ward_id = %s")
            params.append(ward_id)
        if period_id is not None:
            clauses.append("lr.period_id = %s")
            params.append(period_id)
        if status:
            clauses.append("lr.status = %s")
            params.append(status)
        sql = (
            f"SELECT {LEAVE_REQUEST_COLUMNS} FROM {LEAVE_REQUEST_FROM} "
            f"WHERE {' AND '.join(clauses)} ORDER BY lr.submitted_at DESC, lr.id DESC LIMIT 500"
        )
        rows = conn.execute(trusted(sql), tuple(params)).fetchall()
    return [leave_request_out(r) for r in rows]


@router.post("/wards/{ward_id}/periods/{period_id}/leave-requests", status_code=201)
async def create_leave_request(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
) -> JSONResponse:
    """Create a nurse self-service leave request (JSON or multipart/form-data with attachment)."""
    if not scope.principal.is_nurse:
        raise ApiError(
            403,
            "ROLE_FORBIDDEN",
            "请假审批申请仅由护士本人提交；管理员请直接使用排班请假录入接口",
        )
    if scope.principal.staff_id is None:
        raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成本人实名绑定后再提交请假申请")

    ctype = (request.headers.get("content-type") or "").lower()
    raw_staff_id: Any = None
    leave_type_raw: Any = "annual"
    start_raw: Any = None
    end_raw: Any = None
    note_raw: Any = None
    attachment_tuple: tuple[str, str, int, str, bytes] | None = None

    if "multipart/form-data" in ctype:
        form = await request.form()
        raw_staff_id = form.get("staff_id")
        leave_type_raw = form.get("leave_type") or "annual"
        start_raw = form.get("start_date")
        end_raw = form.get("end_date")
        note_raw = form.get("note")
        upload = form.get("attachment")
        if isinstance(upload, UploadFile):
            data = await upload.read(MAX_ATTACHMENT_BYTES + 1)
            if len(data) > MAX_ATTACHMENT_BYTES:
                raise ApiError(
                    413,
                    "ATTACHMENT_TOO_LARGE",
                    "附件体积超过限制",
                    "单个证明附件不能超过 2 MiB",
                )
            clean_name, mime, size, sha = validate_attachment(
                upload.filename, upload.content_type, data
            )
            attachment_tuple = (clean_name, mime, size, sha, data)
    else:
        try:
            body_json = await request.json()
        except Exception as exc:
            raise ApiError(422, "VALIDATION_FAILED", "请求体不是有效的 JSON") from exc
        if not isinstance(body_json, dict):
            raise ApiError(422, "VALIDATION_FAILED", "请求体必须为 JSON 对象")
        allowed_keys = {"staff_id", "leave_type", "start_date", "end_date", "note"}
        extra_keys = sorted(set(body_json) - allowed_keys)
        if extra_keys:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "包含不支持的请求字段",
                errors=[{"path": k, "message": "不支持的字段"} for k in extra_keys],
            )
        raw_staff_id = body_json.get("staff_id")
        leave_type_raw = body_json.get("leave_type") or "annual"
        start_raw = body_json.get("start_date")
        end_raw = body_json.get("end_date")
        note_raw = body_json.get("note")

    requested_staff_id = _parse_optional_uuid(raw_staff_id, "staff_id")
    if requested_staff_id is not None and requested_staff_id != scope.principal.staff_id:
        raise ApiError(403, "FORBIDDEN", "不能代他人提交请假申请")
    target_staff_id = scope.principal.staff_id

    leave_type = str(leave_type_raw).strip()
    if leave_type not in ALLOWED_LEAVE_TYPES:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "不支持的请假类型",
            errors=[{"path": "leave_type", "message": f"无效的请假类型：{leave_type}"}],
        )

    start_date = _parse_iso_date(start_raw, "start_date")
    end_date = _parse_iso_date(end_raw, "end_date")
    if end_date < start_date:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "结束日期不能早于开始日期",
            errors=[{"path": "end_date", "message": "结束日期必须不早于开始日期"}],
        )

    note: str | None = None
    if note_raw is not None:
        note_text = str(note_raw).strip()
        if len(note_text) > 300:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "请假备注过长",
                errors=[{"path": "note", "message": "备注最多 300 字"}],
            )
        note = note_text or None

    def _auth_create(_conn: Conn) -> None:
        if not scope.principal.is_nurse:
            raise ApiError(403, "ROLE_FORBIDDEN", "请假审批申请仅由护士本人提交")
        if scope.principal.staff_id is None:
            raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成本人实名绑定")

    def operation(conn: Conn) -> tuple[int, Any]:
        period = load_period(conn, scope.ward_id, period_id, lock=False)
        ensure_planned(period)
        if not (period["start_date"] <= start_date <= period["end_date"]) or not (
            period["start_date"] <= end_date <= period["end_date"]
        ):
            raise ApiError(
                422,
                "DATE_OUT_OF_PERIOD",
                "请假日期必须在排班周期内",
                errors=[{"path": "start_date", "message": "所选请假日期超出排班周期范围"}],
            )
        staff_row = conn.execute(
            "SELECT id FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
            (target_staff_id, scope.ward_id),
        ).fetchone()
        if staff_row is None:
            raise ApiError(403, "FORBIDDEN", "本人不在该病区在册名单中")

        leave_id = uuid7()
        att_name = attachment_tuple[0] if attachment_tuple else None
        att_mime = attachment_tuple[1] if attachment_tuple else None
        att_size = attachment_tuple[2] if attachment_tuple else None
        att_sha = attachment_tuple[3] if attachment_tuple else None
        att_bytes = attachment_tuple[4] if attachment_tuple else None

        conn.execute(
            """
            INSERT INTO leave_request (
                id, tenant_id, ward_id, period_id, staff_id, leave_type,
                start_date, end_date, note,
                attachment_filename, attachment_content_type,
                attachment_size_bytes, attachment_sha256, attachment_bytes,
                status, submitted_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending_approval', %s)
            """,
            (
                leave_id,
                scope.tenant_id,
                scope.ward_id,
                period_id,
                target_staff_id,
                leave_type,
                start_date,
                end_date,
                note,
                att_name,
                att_mime,
                att_size,
                att_sha,
                att_bytes,
                scope.principal.user_id,
            ),
        )
        row = load_leave_request_row(conn, leave_id)
        audit.record(
            conn,
            request,
            scope,
            "leave_request.create",
            "leave_request",
            str(leave_id),
            {
                "period_id": str(period_id),
                "leave_type": leave_type,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "has_attachment": attachment_tuple is not None,
            },
        )
        return 201, leave_request_out(row)

    idem_payload = {
        "staff_id": str(target_staff_id),
        "leave_type": leave_type,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "note": note,
        "attachment_filename": attachment_tuple[0] if attachment_tuple else None,
        "attachment_content_type": attachment_tuple[1] if attachment_tuple else None,
        "attachment_sha256": attachment_tuple[3] if attachment_tuple else None,
    }
    return run_write(request, scope, key, idem_payload, operation, authorize=_auth_create)


@router.get("/wards/{ward_id}/periods/{period_id}/leave-requests/{leave_id}/attachment")
def download_leave_attachment(
    scope: ReadScope,
    period_id: uuid.UUID,
    leave_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
) -> Response:
    """Download RLS-isolated leave attachment (applicant self or ward managers only)."""
    if scope.principal.role == "scheduler_specialist":
        raise ApiError(403, "ROLE_FORBIDDEN", "排班专员无权下载请假证明附件")
    if scope.principal.is_nurse and scope.principal.staff_id is None:
        raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成本人实名绑定")

    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        row = conn.execute(
            """
            SELECT staff_id, attachment_filename, attachment_content_type, attachment_bytes
              FROM leave_request
             WHERE id = %s AND ward_id = %s AND period_id = %s
            """,
            (leave_id, scope.ward_id, period_id),
        ).fetchone()
    if row is None:
        raise ApiError(404, "LEAVE_REQUEST_NOT_FOUND", "没有找到这条请假申请或无权访问")
    if scope.principal.is_nurse and row["staff_id"] != scope.principal.staff_id:
        raise ApiError(403, "FORBIDDEN", "仅可下载本人的请假证明附件")
    if row["attachment_bytes"] is None or not row["attachment_content_type"]:
        raise ApiError(404, "ATTACHMENT_NOT_FOUND", "该请假申请没有上传附件")

    filename = str(row["attachment_filename"] or "attachment")
    ascii_fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in filename
    )
    ascii_fallback = ascii_fallback.strip() or "attachment"
    encoded = quote(filename, safe="")
    disp = f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"
    headers = {
        "Content-Disposition": disp,
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    return Response(
        content=bytes(row["attachment_bytes"]),
        media_type=str(row["attachment_content_type"]),
        headers=headers,
    )


@router.post("/wards/{ward_id}/periods/{period_id}/leave-requests/{leave_id}/withdraw")
def withdraw_leave_request(
    request: Request,
    scope: ReadScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    leave_id: uuid.UUID,
    body: LeaveRequestWithdraw,
) -> JSONResponse:
    def _auth_withdraw(_conn: Conn) -> None:
        if not scope.principal.is_nurse:
            raise ApiError(403, "ROLE_FORBIDDEN", "仅申请人本人可撤回请假申请")
        if scope.principal.staff_id is None:
            raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成本人实名绑定")

    def operation(conn: Conn) -> tuple[int, Any]:
        load_period(conn, scope.ward_id, period_id, lock=False)
        existing = conn.execute(
            "SELECT staff_id, status, version FROM leave_request "
            "WHERE id = %s AND ward_id = %s AND period_id = %s FOR UPDATE",
            (leave_id, scope.ward_id, period_id),
        ).fetchone()
        if existing is None:
            existing = conn.execute(
                "SELECT staff_id, status, version FROM leave_request "
                "WHERE id = %s AND ward_id = %s AND period_id = %s",
                (leave_id, scope.ward_id, period_id),
            ).fetchone()
        if existing is None:
            raise ApiError(404, "LEAVE_REQUEST_NOT_FOUND", "没有找到这条请假申请")
        if existing["staff_id"] != scope.principal.staff_id:
            raise ApiError(403, "FORBIDDEN", "仅可撤回本人提交的请假申请")
        if existing["status"] != "pending_approval":
            raise ApiError(
                409,
                "REQUEST_STATE_CONFLICT",
                "仅待审批的请假申请可以撤回",
                current_status=existing["status"],
            )
        if int(existing["version"]) != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "该请假申请已被修改，请刷新后重试",
                current_version=int(existing["version"]),
            )
        conn.execute(
            "UPDATE leave_request SET status = 'withdrawn', version = version + 1 "
            "WHERE id = %s AND version = %s",
            (leave_id, body.expected_version),
        )
        row = load_leave_request_row(conn, leave_id)
        audit.record(
            conn,
            request,
            scope,
            "leave_request.withdraw",
            "leave_request",
            str(leave_id),
            {"period_id": str(period_id)},
        )
        return 200, leave_request_out(row)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth_withdraw,
    )


@router.post("/wards/{ward_id}/periods/{period_id}/leave-requests/{leave_id}/approve")
def approve_leave_request_route(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    leave_id: uuid.UUID,
    body: LeaveRequestApprove,
) -> JSONResponse:
    def _auth_approve(_conn: Conn) -> None:
        if not scope.principal.is_manager:
            raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可审批请假申请")

    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, approve_leave_request(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            leave_id=leave_id,
            expected_version=body.expected_version,
            note=body.note,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth_approve,
    )


@router.post("/wards/{ward_id}/periods/{period_id}/leave-requests/{leave_id}/reject")
def reject_leave_request_route(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    leave_id: uuid.UUID,
    body: LeaveRequestReject,
) -> JSONResponse:
    def _auth_reject(_conn: Conn) -> None:
        if not scope.principal.is_manager:
            raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可驳回请假申请")

    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, reject_leave_request(
            conn,
            request=request,
            scope=scope,
            period_id=period_id,
            leave_id=leave_id,
            expected_version=body.expected_version,
            note=body.note,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth_reject,
    )
