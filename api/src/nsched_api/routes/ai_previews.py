"""Human-reviewed message entry point; raw text is never a send request."""

import uuid
from typing import Any

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from nsched_api.ai.bridge import BridgeError
from nsched_api.auth import WriteScope
from nsched_api.db import Conn
from nsched_api.domain import message_previews
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.routes.ai import Bridge, _unavailable, own_session

router = APIRouter(tags=["ai"])


class PreviewMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)
    private_note: str | None = Field(default=None, max_length=2000)

    @field_validator("text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请输入要预览的排班指令")
        return value.strip()


@router.post("/wards/{ward_id}/ai/sessions/{session_id}/message-previews", status_code=201)
def preview_message(
    request: Request,
    scope: WriteScope,
    session_id: uuid.UUID,
    body: PreviewMessageIn,
    key: IdempotencyKey,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        message_previews.require_current_session(own_session(conn, scope, session_id))
        return 201, message_previews.create(conn, scope, session_id, body.text, body.private_note)

    return run_write(
        request, scope, key, body.model_dump(mode="json"), operation, private_response=True
    )


class ConfirmMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_id: uuid.UUID


@router.post("/wards/{ward_id}/ai/sessions/{session_id}/messages", status_code=202)
def send_message(
    request: Request,
    scope: WriteScope,
    session_id: uuid.UUID,
    body: ConfirmMessageIn,
    key: IdempotencyKey,
    client: Bridge,
) -> JSONResponse:
    dispatch: message_previews.Dispatch | None = None
    prepared = False

    def prepare(conn: Conn) -> None:
        nonlocal dispatch, prepared
        session = own_session(conn, scope, session_id)
        message_previews.require_current_session(session)
        dispatch = message_previews.claim(
            conn, scope, session_id, body.preview_id, session["dsh_session_id"]
        )
        prepared = True

    def operation(conn: Conn) -> tuple[int, Any]:
        prepare(conn)
        # This is a durable key reservation, not a bridge receipt. Even a
        # cached reservation must go through prepare/confirm below.
        return 202, {"accepted": True}

    try:
        response = run_write(request, scope, key, body.model_dump(mode="json"), operation)
        db = request.app.state.db
        if not prepared:
            with db.tx_for_scope(scope) as conn:
                prepare(conn)
        if dispatch is not None:
            message_previews.confirm(db, scope, session_id, dispatch, client)
            if "Idempotent-Replayed" in response.headers:
                del response.headers["Idempotent-Replayed"]
    except BridgeError:
        raise _unavailable() from None
    except psycopg.Error:
        raise ApiError(
            503, "AI_SEND_STATE_UNAVAILABLE", "发送状态暂时无法保存", "请稍后重试同一条预览"
        ) from None
    return response
