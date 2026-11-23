"""Append-only audit trail (S03 AC-27). Details must not contain personal names."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api.auth import TenantScope, WardScope
from nsched_api.db import Conn
from nsched_api.errors import trace_id
from nsched_api.ids import uuid7


def record(
    conn: Conn,
    request: Request,
    scope: WardScope | TenantScope,
    action: str,
    target_type: str,
    target_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO audit_event
            (id, tenant_id, ward_id, actor_user_id, action, target_type, target_id, detail,
             trace_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uuid7(),
            scope.tenant_id,
            scope.ward_id,
            scope.principal.user_id,
            action,
            target_type,
            target_id,
            Jsonb(detail or {}),
            trace_id(request),
        ),
    )
