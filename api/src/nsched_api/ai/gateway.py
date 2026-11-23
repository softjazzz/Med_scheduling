"""Crossing from DSH into the business service (S05-Q3, AC-11, AC-08).

Tool calls carry only the DSH session id. ``resolve_ai_session`` (the one
cross-tenant step) finds the conversation; the user's current role and ward
access are then re-read, and the tool runs under that tenant with row-level
security. Wake-up events are delivered from the outbox the same way.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from nsched_api.ai import context
from nsched_api.ai.bridge import BridgeClient, BridgeError
from nsched_api.ai.tools import ToolContext, error_result, run
from nsched_api.auth import Principal, WardScope
from nsched_api.db import Database
from nsched_api.domain.pseudonym import for_ward

log = logging.getLogger("nsched_api.ai")

RETRY_SECONDS = 60


def session_scope(db: Database, dsh_session_id: str) -> tuple[WardScope, uuid.UUID] | None:
    with db.tx() as conn:
        found = conn.execute("SELECT * FROM resolve_ai_session(%s)", (dsh_session_id,)).fetchone()
        if found is None:
            return None
        user = conn.execute(
            "SELECT id, tenant_id, role, display_name FROM app_user WHERE id = %s AND active",
            (found["user_id"],),
        ).fetchone()
        if user is None or user["tenant_id"] != found["tenant_id"]:
            return None
        wards = conn.execute(
            "SELECT ward_id FROM user_ward WHERE user_id = %s", (user["id"],)
        ).fetchall()
    principal = Principal(
        user_id=user["id"],
        tenant_id=user["tenant_id"],
        role=user["role"],
        display_name=user["display_name"],
        ward_ids=frozenset(w["ward_id"] for w in wards),
    )
    if found["ward_id"] not in principal.ward_ids:
        return None
    return WardScope(principal, found["ward_id"]), found["ai_session_id"]


def call_tool(
    db: Database, dsh_session_id: str, name: str, call_id: str, raw: Any, trace: str
) -> dict[str, Any]:
    resolved = session_scope(db, dsh_session_id)
    if resolved is None:
        return error_result("SESSION_UNKNOWN", "会话不存在，或会话用户已无权访问这个科室", trace)
    scope, ai_session_id = resolved
    with db.tx_for_scope(scope) as conn:
        session = conn.execute(
            "SELECT privacy_version FROM ai_session WHERE id = %s", (ai_session_id,)
        ).fetchone()
        if session is None or session["privacy_version"] != 1:
            return error_result(
                "AI_SESSION_PRIVACY_UPGRADE_REQUIRED",
                "旧对话不能继续调用工具，请新建排班对话",
                trace,
            )
        names = {
            r["code"]: r["display_name"]
            for r in conn.execute(
                "SELECT code, display_name FROM shift_type WHERE ward_id = %s", (scope.ward_id,)
            ).fetchall()
        }
        ctx = ToolContext(
            conn, scope, ai_session_id, call_id, for_ward(conn, scope.ward_id), trace, names
        )
        return run(ctx, name, raw)


def _send(
    db: Database,
    bridge: BridgeClient,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    event_id: uuid.UUID,
) -> bool:
    with db.tx_for_worker(tenant_id, ward_id) as conn:
        row = conn.execute(
            """
            SELECT e.request_id, e.delivered_at, e.suppressed_at,
                   s.dsh_session_id, s.ward_id, s.privacy_version,
                   s.id AS ai_session_id, p.*
            FROM ai_event e JOIN ai_session s ON s.id = e.ai_session_id
            JOIN proposal p ON p.id = e.proposal_id
            WHERE e.id = %s
            """,
            (event_id,),
        ).fetchone()
        if row is None or row["delivered_at"] is not None or row["suppressed_at"] is not None:
            return False
        if row["privacy_version"] != 1:
            # Retain the outbox/history without re-exposing old conversation context.
            conn.execute(
                "UPDATE ai_event SET suppressed_at = now(), "
                "last_error = 'AI_SESSION_PRIVACY_UPGRADE_REQUIRED' "
                "WHERE id = %s AND delivered_at IS NULL AND suppressed_at IS NULL",
                (event_id,),
            )
            return False
        pseudo = for_ward(conn, row["ward_id"])
        text = context.envelope(row, pseudo)
        injected = context.build(conn, row["ward_id"], row["ai_session_id"], pseudo)
    try:
        bridge.prompt(row["dsh_session_id"], row["request_id"], text, injected)
    except BridgeError:
        log.warning("event %s delivery unavailable", event_id)
        with db.tx_for_worker(tenant_id, ward_id) as conn:
            conn.execute(
                "UPDATE ai_event SET last_error = 'AI_UNAVAILABLE' WHERE id = %s", (event_id,)
            )
        return False
    with db.tx_for_worker(tenant_id, ward_id) as conn:
        conn.execute(
            "UPDATE ai_event SET delivered_at = now(), last_error = NULL WHERE id = %s",
            (event_id,),
        )
    return True


def deliver_events(db: Database, bridge: BridgeClient, limit: int = 20) -> int:
    """Push due wake-up events to their DSH sessions (worker); returns how many went.
    Claiming pushes the next attempt ``RETRY_SECONDS`` out, so a failed or crashed
    delivery is retried later; the request id makes a repeat a no-op in DSH (AC-08)."""
    with db.tx() as conn:
        claimed = conn.execute(
            "SELECT * FROM claim_ai_events(%s, %s)", (limit, RETRY_SECONDS)
        ).fetchall()
    return sum(_send(db, bridge, c["tenant_id"], c["ward_id"], c["event_id"]) for c in claimed)


def deliver_for_proposal(
    db: Database,
    bridge: BridgeClient,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    proposal_id: uuid.UUID,
) -> int:
    """Deliver right after a decision, in the deciding request; the worker retries
    whatever this does not manage."""
    with db.tx_for_worker(tenant_id, ward_id) as conn:
        rows = conn.execute(
            """
            UPDATE ai_event SET attempts = attempts + 1,
                   next_attempt_at = now() + make_interval(secs => %s)
            WHERE id IN (SELECT id FROM ai_event
                         WHERE proposal_id = %s AND delivered_at IS NULL
                           AND suppressed_at IS NULL
                           AND next_attempt_at <= now()
                         FOR UPDATE SKIP LOCKED)
            RETURNING id
            """,
            (RETRY_SECONDS, proposal_id),
        ).fetchall()
    return sum(_send(db, bridge, tenant_id, ward_id, r["id"]) for r in rows)
