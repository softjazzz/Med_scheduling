"""Encrypted, owner-bound text snapshots for explicit human send confirmation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from nsched_api.ai import context
from nsched_api.ai.bridge import BridgeClient
from nsched_api.auth import WardScope
from nsched_api.db import Conn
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


def privacy_context(
    scope: WardScope, session_id: uuid.UUID, preview_id: uuid.UUID
) -> PrivacyContext:
    return PrivacyContext(
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        entity_type="ai_message_preview",
        entity_id=preview_id,
        field="payload",
        version=f"v1:session={session_id}:user={scope.principal.user_id}",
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


def confirm(
    conn: Conn,
    scope: WardScope,
    session_id: uuid.UUID,
    preview_id: uuid.UUID,
    dsh_session_id: str,
    client: BridgeClient,
) -> dict[str, bool]:
    # The row lock serializes confirmations even with different HTTP keys. Do
    # not lock the ward or session while the bridge may call business tools.
    preview = conn.execute(
        "SELECT * FROM ai_message_preview WHERE id = %s AND ai_session_id = %s "
        "AND ward_id = %s AND user_id = %s FOR UPDATE",
        (preview_id, session_id, scope.ward_id, scope.principal.user_id),
    ).fetchone()
    if preview is None:
        raise ApiError(404, "AI_PREVIEW_NOT_FOUND", "没有这个发送预览")
    if preview["confirmed_at"] is not None:
        return {"accepted": True}
    if preview["expires_at"] <= utc_now():
        raise ApiError(409, "AI_PREVIEW_EXPIRED", "发送预览已过期", "请重新预览并确认")
    payload = conn.privacy.open_json(
        preview["payload"], privacy_context(scope, session_id, preview_id)
    )
    pseudo = for_ward(conn, scope.ward_id)
    injected = context.build(conn, scope.ward_id, session_id, pseudo)
    # Uncertain transport failures roll back the confirmation. A retry still
    # uses this exact request ID so DSH cannot start a second model turn.
    client.prompt(dsh_session_id, f"user_preview_{preview_id}", payload["model_text"], injected)
    conn.execute("UPDATE ai_message_preview SET confirmed_at = now() WHERE id = %s", (preview_id,))
    conn.execute(
        "UPDATE ai_session SET last_user_message_at = now(), title = '排班对话' WHERE id = %s",
        (session_id,),
    )
    return {"accepted": True}
