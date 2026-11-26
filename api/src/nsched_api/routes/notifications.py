"""BCC private notification inbox and manager targeted dispatch routes (S35 AC-05)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.notifications import (
    NOTIFICATION_COLUMNS,
    dispatch_bcc_notifications,
    notification_out,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

router = APIRouter(tags=["notifications"])


class ManualBccSend(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient_staff_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=1000)
    ref_type: str = Field(default="ward", min_length=1, max_length=64)
    ref_id: str | None = Field(default=None, max_length=128)


@router.get("/notifications")
def list_notifications(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
    unread_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    with db.tx_for_principal(principal) as conn:
        unread_row = conn.execute(
            "SELECT count(*) AS n FROM bcc_notification "
            "WHERE recipient_user_id = %s AND read_at IS NULL",
            (principal.user_id,),
        ).fetchone()
        assert unread_row is not None
        rows = conn.execute(
            f"SELECT {NOTIFICATION_COLUMNS} FROM bcc_notification "
            "WHERE recipient_user_id = %s"
            + (" AND read_at IS NULL" if unread_only else "")
            + " ORDER BY created_at DESC, id DESC LIMIT %s",
            (principal.user_id, limit),
        ).fetchall()
    return {
        "unread_count": int(unread_row["n"]),
        "items": [notification_out(r) for r in rows],
    }


@router.post("/notifications/{notification_id}/read")
def mark_notification_read(
    principal: CurrentPrincipal,
    notification_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_principal(principal) as conn:
        row = conn.execute(
            f"UPDATE bcc_notification SET read_at = coalesce(read_at, now()) "
            f"WHERE id = %s AND recipient_user_id = %s RETURNING {NOTIFICATION_COLUMNS}",
            (notification_id, principal.user_id),
        ).fetchone()
    if row is None:
        raise ApiError(404, "NOTIFICATION_NOT_FOUND", "没有找到这条通知")
    return notification_out(row)


@router.post("/notifications/read-all")
def mark_all_notifications_read(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_principal(principal) as conn:
        cur = conn.execute(
            "UPDATE bcc_notification SET read_at = now() "
            "WHERE recipient_user_id = %s AND read_at IS NULL",
            (principal.user_id,),
        )
        marked = int(cur.rowcount or 0)
    return {"marked_count": marked}


@router.post("/wards/{ward_id}/notifications/bcc", status_code=201)
def send_manual_bcc(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    body: ManualBccSend,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        unique_ids = list(dict.fromkeys(body.recipient_staff_ids))
        valid_rows = conn.execute(
            "SELECT id FROM staff WHERE ward_id = %s AND archived_at IS NULL AND id = ANY(%s)",
            (scope.ward_id, unique_ids),
        ).fetchall()
        valid_set = {r["id"] for r in valid_rows}
        invalid_ids = [str(sid) for sid in unique_ids if sid not in valid_set]
        if invalid_ids:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "部分收件人不在本科室在册名单中",
                "请仅选择本科室未归档在册人员",
                errors=[
                    {
                        "path": "recipient_staff_ids",
                        "message": f"无效或跨病区人员：{', '.join(invalid_ids[:10])}",
                    }
                ],
            )
        title = body.title.strip()
        msg_body = body.body.strip()
        recipients = [
            {
                "recipient_staff_id": sid,
                "title": title,
                "body": msg_body,
                "payload": {"manual": True},
            }
            for sid in unique_ids
        ]
        result = dispatch_bcc_notifications(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            recipients=recipients,
            event_type="manual_bcc",
            ref_type=body.ref_type,
            ref_id=body.ref_id or str(scope.ward_id),
            created_by=scope.principal.user_id,
        )
        audit.record(
            conn,
            request,
            scope,
            "notification.bcc_send",
            "bcc_notification",
            str(scope.ward_id),
            result,
        )
        return 201, result

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
