"""Encrypted, owner-bound text snapshots for explicit human send confirmation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from nsched_api.ai import context
from nsched_api.ai.bridge import BridgeClient, BridgeError
from nsched_api.auth import WardScope
from nsched_api.db import Conn, Database
from nsched_api.domain.pseudonym import for_ward
from nsched_api.errors import ApiError
from nsched_api.privacy_crypto import PrivacyContext


def utc_now() -> datetime:
    """Server clock boundary, replaceable only by tests."""
    return datetime.now(UTC)


def require_current_session(session: dict[str, Any]) -> None:
    if session["privacy_version"] != 1:
        raise ApiError(
            409,
            "AI_SESSION_PRIVACY_UPGRADE_REQUIRED",
            "旧对话不能继续发送",
            "旧对话可能含未经预览的历史文字，请新建排班对话",
        )


def stored_context(row: dict[str, Any], field: str = "payload") -> PrivacyContext:
    """The AAD of a stored preview field, from the row alone (also used by upgrade checks)."""
    return PrivacyContext(
        tenant_id=row["tenant_id"],
        ward_id=row["ward_id"],
        entity_type="ai_message_preview",
        entity_id=row["id"],
        field=field,
        version=f"v1:session={row['ai_session_id']}:user={row['user_id']}",
    )


def privacy_context(
    scope: WardScope, session_id: uuid.UUID, preview_id: uuid.UUID
) -> PrivacyContext:
    return stored_context(
        {
            "tenant_id": scope.tenant_id,
            "ward_id": scope.ward_id,
            "id": preview_id,
            "ai_session_id": session_id,
            "user_id": scope.principal.user_id,
        }
    )


def create(
    conn: Conn,
    scope: WardScope,
    session_id: uuid.UUID,
    text: str,
    private_note: str | None,
) -> dict[str, Any]:
    preview_id = uuid.uuid4()
    model_text = for_ward(conn, scope.ward_id).outbound(text)
    payload = conn.privacy.seal_json(
        {"model_text": model_text, "private_note": private_note},
        privacy_context(scope, session_id, preview_id),
    )
    expires_at = utc_now() + timedelta(minutes=10)
    conn.execute(
        """
        INSERT INTO ai_message_preview
            (id, tenant_id, ward_id, user_id, ai_session_id, payload, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            preview_id,
            scope.tenant_id,
            scope.ward_id,
            scope.principal.user_id,
            session_id,
            Jsonb(payload),
            expires_at,
        ),
    )
    conn.execute("UPDATE ai_session SET title = '排班对话' WHERE id = %s", (session_id,))
    return {"id": str(preview_id), "model_text": model_text, "expires_at": expires_at.isoformat()}


@dataclass(frozen=True)
class Dispatch:
    preview_id: uuid.UUID
    token: uuid.UUID
    dsh_session_id: str
    model_text: str
    context: str


def sending() -> ApiError:
    return ApiError(409, "AI_PREVIEW_SENDING", "这条预览正在发送", "请稍后重试同一条预览")


def claim(
    conn: Conn,
    scope: WardScope,
    session_id: uuid.UUID,
    preview_id: uuid.UUID,
    dsh_session_id: str,
) -> Dispatch | None:
    """Freeze and claim one confirmed snapshot inside a short transaction."""
    preview = conn.execute(
        "SELECT * FROM ai_message_preview WHERE id = %s AND ai_session_id = %s "
        "AND ward_id = %s AND user_id = %s FOR UPDATE",
        (preview_id, session_id, scope.ward_id, scope.principal.user_id),
    ).fetchone()
    if preview is None:
        raise ApiError(404, "AI_PREVIEW_NOT_FOUND", "没有这个发送预览")
    if preview["confirmed_at"] is not None:
        return None
    now = utc_now()
    if preview["claim_until"] is not None and preview["claim_until"] > now:
        raise sending()
    if preview["send_started_at"] is None and preview["expires_at"] <= now:
        raise ApiError(409, "AI_PREVIEW_EXPIRED", "发送预览已过期", "请重新预览并确认")
    reviewed = conn.privacy.open_json(
        preview["payload"], privacy_context(scope, session_id, preview_id)
    )
    dispatch_context = replace(
        privacy_context(scope, session_id, preview_id), field="dispatch_payload"
    )
    if preview["dispatch_payload"] is None:
        payload = {
            "model_text": reviewed["model_text"],
            "context": context.build(
                conn, scope.ward_id, session_id, for_ward(conn, scope.ward_id)
            ),
        }
        envelope = conn.privacy.seal_json(payload, dispatch_context)
    else:
        envelope = preview["dispatch_payload"]
        payload = conn.privacy.open_json(envelope, dispatch_context)
    token = uuid.uuid4()
    conn.execute(
        "UPDATE ai_message_preview SET send_started_at = coalesce(send_started_at, %s), "
        "dispatch_payload = %s, claim_token = %s, claim_until = %s WHERE id = %s",
        (now, Jsonb(envelope), token, now + timedelta(seconds=60), preview_id),
    )
    return Dispatch(preview_id, token, dsh_session_id, payload["model_text"], payload["context"])


def confirm(
    db: Database,
    scope: WardScope,
    session_id: uuid.UUID,
    dispatch: Dispatch,
    client: BridgeClient,
) -> dict[str, bool]:
    """No transaction or borrowed connection may surround the bridge call."""
    try:
        client.prompt(
            dispatch.dsh_session_id,
            f"user_preview_{dispatch.preview_id}",
            dispatch.model_text,
            dispatch.context,
        )
    except BridgeError:
        try:
            with db.tx(scope.tenant_id) as conn:
                conn.execute(
                    "UPDATE ai_message_preview SET claim_token = NULL, claim_until = NULL "
                    "WHERE id = %s AND claim_token = %s",
                    (dispatch.preview_id, dispatch.token),
                )
        except psycopg.Error:
            # A failed cleanup leaves the durable lease for recovery. Do not
            # let it expose the original bridge error through exception logs.
            pass
        raise
    with db.tx(scope.tenant_id) as conn:
        updated = conn.execute(
            "UPDATE ai_message_preview SET confirmed_at = now(), "
            "claim_token = NULL, claim_until = NULL WHERE id = %s AND claim_token = %s "
            "RETURNING id",
            (dispatch.preview_id, dispatch.token),
        ).fetchone()
        if updated is None:
            raise sending()
        conn.execute(
            "UPDATE ai_session SET last_user_message_at = now(), title = '排班对话' WHERE id = %s",
            (session_id,),
        )
    return {"accepted": True}
