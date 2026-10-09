"""AI assistant: conversations and proposals (S05 AC-05 .. AC-12, AC-20).

Messages go web → here (identity, pseudonyms, envelope escaping) → bridge →
DSH. Replies come back the same way with names restored. Only the confirmation
endpoints write the rule set.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.ai import context
from nsched_api.ai.bridge import ENVELOPE, BridgeClient, BridgeError
from nsched_api.ai.gateway import deliver_for_proposal
from nsched_api.auth import ReadScope, WardScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain import proposals
from nsched_api.domain.pseudonym import for_ward
from nsched_api.domain.rules import RuleEntry
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7

router = APIRouter(tags=["ai"])
log = logging.getLogger("nsched_api.ai")

MAX_MESSAGE = 2000


def bridge(request: Request) -> BridgeClient:
    client = getattr(request.app.state, "bridge", None)
    if client is None:
        raise ApiError(503, "AI_DISABLED", "AI 助手没有启用", "请联系实施人员配置 AI 助手")
    return client


Bridge = Annotated[BridgeClient, Depends(bridge)]


def _unavailable(err: BridgeError) -> ApiError:
    return ApiError(
        503, "AI_UNAVAILABLE", "AI 助手暂时无法连接", "请稍后重试", reason=str(err)[:200]
    )


def own_session(conn: Conn, scope: WardScope, session_id: uuid.UUID) -> dict[str, Any]:
    """Only the person who started a conversation may use it (AC-10)."""
    row = conn.execute(
        "SELECT * FROM ai_session WHERE id = %s AND ward_id = %s", (session_id, scope.ward_id)
    ).fetchone()
    if row is None or row["user_id"] != scope.principal.user_id:
        raise ApiError(404, "AI_SESSION_NOT_FOUND", "没有这个对话")
    return row


def session_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "created_at": row["created_at"].isoformat(),
        "last_user_message_at": row["last_user_message_at"].isoformat()
        if row["last_user_message_at"]
        else None,
    }


def decided_names(conn: Conn, rows: list[dict[str, Any]]) -> dict[Any, str]:
    ids = sorted({r["decided_by"] for r in rows if r["decided_by"]}, key=str)
    if not ids:
        return {}
    found = conn.execute(
        "SELECT id, display_name FROM app_user WHERE id = ANY(%s)", (ids,)
    ).fetchall()
    return {r["id"]: r["display_name"] for r in found}


def proposal_views(conn: Conn, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    names = decided_names(conn, rows)
    return [proposals.view(r, names.get(r["decided_by"])) for r in rows]


# -- conversations ---------------------------------------------------------------------------


@router.post("/wards/{ward_id}/ai/sessions")
def create_session(
    request: Request, scope: WriteScope, key: IdempotencyKey, client: Bridge
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        try:
            dsh_id = client.create()
        except BridgeError as err:
            raise _unavailable(err) from err
        row = conn.execute(
            """
            INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id)
            VALUES (%s, %s, %s, %s, %s) RETURNING *
            """,
            (uuid7(), scope.tenant_id, scope.ward_id, scope.principal.user_id, dsh_id),
        ).fetchone()
        assert row is not None
        return 201, session_out(row)

    return run_write(request, scope, key, {}, operation)


@router.get("/wards/{ward_id}/ai/sessions")
def list_sessions(
    scope: ReadScope, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx(scope.tenant_id) as conn:
        rows = conn.execute(
            "SELECT * FROM ai_session WHERE ward_id = %s AND user_id = %s "
            "ORDER BY created_at DESC LIMIT 50",
            (scope.ward_id, scope.principal.user_id),
        ).fetchall()
    return [session_out(r) for r in rows]


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_MESSAGE)


@router.post("/wards/{ward_id}/ai/sessions/{session_id}/messages", status_code=202)
def send_message(
    scope: WriteScope,
    session_id: uuid.UUID,
    body: MessageIn,
    key: IdempotencyKey,
    client: Bridge,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """Pseudonymize and queue the message. A retry with the same Idempotency-Key reuses
    the same DSH request id, so DSH does not start a second turn (AC-12, AC-19)."""
    with db.tx(scope.tenant_id) as conn:
        row = own_session(conn, scope, session_id)
        pseudo = for_ward(conn, scope.ward_id)
        text = pseudo.outbound(body.text.strip())
        conn.execute(
            "UPDATE ai_session SET last_user_message_at = now(), "
            "title = coalesce(title, %s) WHERE id = %s",
            (body.text.strip()[:40], session_id),
        )
        injected = context.build(conn, scope.ward_id, session_id, pseudo)
    digest = hashlib.sha256(f"{scope.principal.user_id}:{key}".encode()).hexdigest()[:32]
    try:
        client.prompt(row["dsh_session_id"], f"user_{digest}", text, injected)
    except BridgeError as err:
        raise _unavailable(err) from err
    return {"accepted": True}


@router.get("/wards/{ward_id}/ai/sessions/{session_id}/messages")
def read_messages(
    scope: ReadScope,
    session_id: uuid.UUID,
    client: Bridge,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """The conversation with names restored, plus this conversation's proposals."""
    with db.tx(scope.tenant_id) as conn:
        row = own_session(conn, scope, session_id)
        pseudo = for_ward(conn, scope.ward_id)
        rows = conn.execute(
            "SELECT * FROM proposal WHERE ai_session_id = %s ORDER BY created_at", (session_id,)
        ).fetchall()
        props = proposal_views(conn, rows)
    try:
        convo = client.conversation(row["dsh_session_id"])
    except BridgeError as err:
        raise _unavailable(err) from err
    messages = []
    for m in convo.messages:
        if m.role == "user" and m.text.lstrip().startswith(f"<{ENVELOPE}"):
            messages.append({"role": "event", "text": _event_text(m.text, pseudo.inbound)})
        else:
            messages.append({"role": m.role, "text": pseudo.inbound(m.text)})
    return {"busy": convo.busy, "messages": messages, "proposals": props}


def _event_text(text: str, restore: Any) -> str:
    lines = [ln for ln in text.strip().splitlines() if not ln.strip().startswith(("<", "</"))]
    return restore(" ".join(lines))


# -- proposals -------------------------------------------------------------------------------


def _notify(request: Request, scope: WardScope, proposal_id: uuid.UUID) -> None:
    """Wake the assistant now if the decision queued an event; the worker retries."""
    client = getattr(request.app.state, "bridge", None)
    if client is None:
        return
    try:
        deliver_for_proposal(request.app.state.db, client, scope.tenant_id, proposal_id)
    except Exception:  # the decision is committed either way
        log.exception("wake-up for proposal %s failed", proposal_id)


def _expire(request: Request, scope: WardScope, db: Database) -> None:
    with db.tx(scope.tenant_id) as conn:
        proposals.expire_due(conn, request, scope)


@router.get("/wards/{ward_id}/ai/proposals")
def list_proposals(
    request: Request,
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    status: str | None = None,
) -> list[dict[str, Any]]:
    _expire(request, scope, db)
    with db.tx(scope.tenant_id) as conn:
        rows = conn.execute(
            "SELECT * FROM proposal WHERE ward_id = %s AND (%s::text IS NULL OR status = %s) "
            "ORDER BY created_at DESC LIMIT 100",
            (scope.ward_id, status, status),
        ).fetchall()
        return proposal_views(conn, rows)


class AcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry: RuleEntry | None = None  # set for "修改后确认" (S05-Q6)


@router.post("/wards/{ward_id}/ai/proposals/{proposal_id}/accept")
def accept_proposal(
    request: Request,
    scope: WriteScope,
    proposal_id: uuid.UUID,
    key: IdempotencyKey,
    body: AcceptIn,
    db: Annotated[Database, Depends(database)],
) -> JSONResponse:
    _expire(request, scope, db)

    def operation(conn: Conn) -> tuple[int, Any]:
        row = proposals.accept(conn, request, scope, proposal_id, body.entry)
        return 200, proposal_views(conn, [row])[0]

    response = run_write(request, scope, key, body.model_dump(mode="json"), operation)
    _notify(request, scope, proposal_id)
    return response


class RejectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=200)


@router.post("/wards/{ward_id}/ai/proposals/{proposal_id}/reject")
def reject_proposal(
    request: Request,
    scope: WriteScope,
    proposal_id: uuid.UUID,
    key: IdempotencyKey,
    body: RejectIn,
    db: Annotated[Database, Depends(database)],
) -> JSONResponse:
    _expire(request, scope, db)

    def operation(conn: Conn) -> tuple[int, Any]:
        row = proposals.reject(conn, request, scope, proposal_id, body.reason)
        return 200, proposal_views(conn, [row])[0]

    response = run_write(request, scope, key, body.model_dump(mode="json"), operation)
    _notify(request, scope, proposal_id)
    return response
