"""Nurse self-service leave requests with validated RLS attachments & approval (S43 AC-01)."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from fastapi import Request

from nsched_api import audit
from nsched_api.auth import WardScope
from nsched_api.db import Conn
from nsched_api.domain.leave_coverage import enforce_leave_coverage_rules
from nsched_api.domain.notifications import dispatch_leave_request_bcc
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.routes.periods import ensure_planned, load_period

ALLOWED_LEAVE_TYPES = frozenset({"annual", "sick", "personal", "maternity", "other"})
MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024  # 2 MiB

ALLOWED_ATTACHMENT_MAGIC: dict[str, bytes] = {
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
    "application/pdf": b"%PDF-",
}
ALLOWED_EXTENSIONS_BY_MIME: dict[str, frozenset[str]] = {
    "image/png": frozenset({"", ".png"}),
    "image/jpeg": frozenset({"", ".jpg", ".jpeg"}),
    "application/pdf": frozenset({"", ".pdf"}),
}
DEFAULT_EXT_BY_MIME: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "application/pdf": ".pdf",
}

_UNSAFE_FILENAME_RE = re.compile(r'[\x00-\x1f\x7f"\\/<>:*?|]+')

LEAVE_REQUEST_COLUMNS = (
    "lr.id, lr.ward_id, lr.period_id, lr.staff_id, "
    "s.code AS staff_code, s.name AS staff_name, "
    "lr.leave_type, lr.start_date, lr.end_date, lr.note, "
    "(lr.attachment_bytes IS NOT NULL) AS has_attachment, "
    "lr.attachment_filename, lr.attachment_content_type, lr.attachment_size_bytes, "
    "lr.status, lr.submitted_by, lr.submitted_at, "
    "lr.decided_by, lr.decided_at, lr.decision_note, lr.period_request_id, lr.version"
)

LEAVE_REQUEST_FROM = "leave_request lr JOIN staff s ON s.id = lr.staff_id"


def sanitize_attachment_filename(raw_name: str | None, content_type: str) -> str:
    """Strip directory components and control/unsafe characters, returning a safe basename."""
    raw = (raw_name or "").replace("\\", "/")
    base = PurePosixPath(raw).name if raw else ""
    clean = _UNSAFE_FILENAME_RE.sub("_", base).strip(". ")
    if len(clean) > 120:
        suffix = PurePosixPath(clean).suffix[:12]
        stem = clean[: 120 - len(suffix)].rstrip(". ")
        clean = f"{stem}{suffix}"
    if not clean:
        clean = f"attachment{DEFAULT_EXT_BY_MIME.get(content_type, '')}"
    return clean


def validate_attachment(
    filename: str | None,
    content_type: str | None,
    data: bytes,
) -> tuple[str, str, int, str]:
    """Validate attachment MIME whitelist, file extension, magic header, and 2 MiB size limit."""
    size = len(data)
    if size > MAX_ATTACHMENT_BYTES:
        raise ApiError(
            413,
            "ATTACHMENT_TOO_LARGE",
            "附件体积超过限制",
            "单个证明附件不能超过 2 MiB",
        )
    if size <= 0:
        raise ApiError(
            422,
            "INVALID_ATTACHMENT_TYPE",
            "附件内容为空",
            "请上传有效的 PNG、JPEG 或 PDF 证明文件",
        )

    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime not in ALLOWED_ATTACHMENT_MAGIC:
        raise ApiError(
            422,
            "INVALID_ATTACHMENT_TYPE",
            "不支持的附件格式",
            "仅支持 image/png、image/jpeg 或 application/pdf 证明附件",
        )

    magic = ALLOWED_ATTACHMENT_MAGIC[mime]
    if not data.startswith(magic):
        raise ApiError(
            422,
            "INVALID_ATTACHMENT_TYPE",
            "附件文件内容与格式不匹配",
            "文件头校验失败，请上传真实的 PNG、JPEG 或 PDF 文件",
        )

    clean_name = sanitize_attachment_filename(filename, mime)
    ext = PurePosixPath(clean_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS_BY_MIME[mime]:
        raise ApiError(
            422,
            "INVALID_ATTACHMENT_TYPE",
            "附件扩展名与声明格式不匹配",
            "仅支持 .png、.jpg/.jpeg 或 .pdf 文件",
        )

    sha = hashlib.sha256(data).hexdigest()
    return clean_name, mime, size, sha


def leave_request_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "period_id": str(row["period_id"]),
        "staff_id": str(row["staff_id"]),
        "staff_code": row["staff_code"],
        "staff_name": row["staff_name"],
        "leave_type": row["leave_type"],
        "start_date": row["start_date"].isoformat(),
        "end_date": row["end_date"].isoformat(),
        "note": row["note"],
        "has_attachment": bool(row["has_attachment"]),
        "attachment_filename": row["attachment_filename"],
        "attachment_content_type": row["attachment_content_type"],
        "attachment_size_bytes": row["attachment_size_bytes"],
        "status": row["status"],
        "submitted_by": str(row["submitted_by"]),
        "submitted_at": row["submitted_at"].isoformat(),
        "decided_by": str(row["decided_by"]) if row["decided_by"] else None,
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
        "decision_note": row["decision_note"],
        "period_request_id": (str(row["period_request_id"]) if row["period_request_id"] else None),
        "version": int(row["version"]),
    }


def load_leave_request_row(conn: Conn, leave_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        f"SELECT {LEAVE_REQUEST_COLUMNS} FROM {LEAVE_REQUEST_FROM} WHERE lr.id = %s",
        (leave_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "LEAVE_REQUEST_NOT_FOUND", "没有找到这条请假申请")
    return row


def approve_leave_request(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    leave_id: uuid.UUID,
    expected_version: int,
    note: str | None,
) -> dict[str, Any]:
    """Approve a pending nurse leave request: run coverage rules -> insert period_request -> BCC."""
    if not scope.principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可审批请假申请")

    period = load_period(conn, scope.ward_id, period_id, lock=True)
    ensure_planned(period)

    existing = conn.execute(
        "SELECT id, staff_id, start_date, end_date, status, version "
        "FROM leave_request WHERE id = %s AND ward_id = %s AND period_id = %s FOR UPDATE",
        (leave_id, scope.ward_id, period_id),
    ).fetchone()
    if existing is None:
        raise ApiError(404, "LEAVE_REQUEST_NOT_FOUND", "没有找到这条请假申请")
    if existing["status"] != "pending_approval":
        raise ApiError(
            409,
            "REQUEST_STATE_CONFLICT",
            "该请假申请已处理或已撤回，不能重复审批",
            current_status=existing["status"],
        )
    if int(existing["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该请假申请已被他人修改，请刷新后重试",
            current_version=int(existing["version"]),
        )

    enforce_leave_coverage_rules(
        conn,
        scope.ward_id,
        period,
        staff_id=existing["staff_id"],
        start_date=existing["start_date"],
        end_date=existing["end_date"],
    )

    pr_id = uuid7()
    conn.execute(
        """
        INSERT INTO period_request
            (id, tenant_id, ward_id, period_id, staff_id, kind, start_date, end_date, created_by)
        VALUES (%s, %s, %s, %s, %s, 'leave', %s, %s, %s)
        """,
        (
            pr_id,
            scope.tenant_id,
            scope.ward_id,
            period_id,
            existing["staff_id"],
            existing["start_date"],
            existing["end_date"],
            scope.principal.user_id,
        ),
    )
    conn.execute("SELECT bump_period_requests_version(%s)", (period_id,))

    clean_note = note.strip() if note else None
    conn.execute(
        """
        UPDATE leave_request
           SET status = 'approved',
               decided_by = %s,
               decided_at = now(),
               decision_note = %s,
               period_request_id = %s,
               version = version + 1
         WHERE id = %s AND version = %s
        """,
        (scope.principal.user_id, clean_note, pr_id, leave_id, expected_version),
    )

    out_row = load_leave_request_row(conn, leave_id)
    audit.record(
        conn,
        request,
        scope,
        "leave_request.approve",
        "leave_request",
        str(leave_id),
        {
            "period_id": str(period_id),
            "period_request_id": str(pr_id),
            "start_date": existing["start_date"].isoformat(),
            "end_date": existing["end_date"].isoformat(),
        },
    )
    dispatch_leave_request_bcc(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        leave_row=out_row,
        decision="approved",
        created_by=scope.principal.user_id,
    )
    return leave_request_out(out_row)


def reject_leave_request(
    conn: Conn,
    *,
    request: Request,
    scope: WardScope,
    period_id: uuid.UUID,
    leave_id: uuid.UUID,
    expected_version: int,
    note: str,
) -> dict[str, Any]:
    """Reject a pending nurse leave request with mandatory decision note and BCC notification."""
    if not scope.principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可驳回请假申请")

    clean_note = note.strip()
    if not clean_note:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "驳回请假申请必须填写原因",
            errors=[{"path": "note", "message": "驳回原因不能为空"}],
        )

    period = load_period(conn, scope.ward_id, period_id, lock=True)
    ensure_planned(period)

    existing = conn.execute(
        "SELECT id, status, version FROM leave_request "
        "WHERE id = %s AND ward_id = %s AND period_id = %s FOR UPDATE",
        (leave_id, scope.ward_id, period_id),
    ).fetchone()
    if existing is None:
        raise ApiError(404, "LEAVE_REQUEST_NOT_FOUND", "没有找到这条请假申请")
    if existing["status"] != "pending_approval":
        raise ApiError(
            409,
            "REQUEST_STATE_CONFLICT",
            "该请假申请已处理或已撤回，不能驳回",
            current_status=existing["status"],
        )
    if int(existing["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该请假申请已被他人修改，请刷新后重试",
            current_version=int(existing["version"]),
        )

    conn.execute(
        """
        UPDATE leave_request
           SET status = 'rejected',
               decided_by = %s,
               decided_at = now(),
               decision_note = %s,
               version = version + 1
         WHERE id = %s AND version = %s
        """,
        (scope.principal.user_id, clean_note, leave_id, expected_version),
    )

    out_row = load_leave_request_row(conn, leave_id)
    audit.record(
        conn,
        request,
        scope,
        "leave_request.reject",
        "leave_request",
        str(leave_id),
        {"period_id": str(period_id), "decision_note": clean_note},
    )
    dispatch_leave_request_bcc(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        leave_row=out_row,
        decision="rejected",
        created_by=scope.principal.user_id,
    )
    return leave_request_out(out_row)
