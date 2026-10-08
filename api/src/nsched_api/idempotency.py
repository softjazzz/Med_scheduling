"""Idempotent writes (S03 AC-08, AC-09).

Within the business transaction a placeholder record is inserted first. If the
insert wins, the operation runs and its response is stored in the same
transaction. If another request with the same key exists, PostgreSQL makes the
insert wait until that transaction ends; the stored response is then replayed
(same request) or the reuse is rejected (different request). A failed
operation rolls back together with its placeholder, so retrying is safe.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from nsched_api.auth import WardScope
from nsched_api.db import Conn, Database
from nsched_api.errors import ApiError, trace_id


def require_key(idempotency_key: Annotated[str | None, Header()] = None) -> str:
    if not idempotency_key:
        raise ApiError(
            400,
            "IDEMPOTENCY_KEY_REQUIRED",
            "写操作需要 Idempotency-Key 请求头",
            "每次操作生成一个新的键",
        )
    if len(idempotency_key) > 128:
        raise ApiError(400, "IDEMPOTENCY_KEY_INVALID", "Idempotency-Key 过长")
    return idempotency_key


IdempotencyKey = Annotated[str, Depends(require_key)]

Operation = Callable[[Conn], tuple[int, Any]]


def request_hash(request: Request, payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    text = f"{request.method} {request.url.path}?{request.url.query}\n{canonical}"
    return hashlib.sha256(text.encode()).hexdigest()


def run_write(
    request: Request,
    scope: WardScope,
    key: str,
    payload: Any,
    operation: Operation,
) -> JSONResponse:
    """Run ``operation`` once per (user, key) inside a tenant-scoped transaction."""
    db: Database = request.app.state.db
    digest = request_hash(request, payload)
    user = scope.principal.user_id
    with db.tx(scope.tenant_id) as conn:
        inserted = conn.execute(
            """
            INSERT INTO idempotency_record (tenant_id, user_id, key, request_hash)
            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING key
            """,
            (scope.tenant_id, user, key, digest),
        ).fetchone()
        if inserted is None:
            record = conn.execute(
                "SELECT request_hash, status_code, body FROM idempotency_record "
                "WHERE user_id = %s AND key = %s",
                (user, key),
            ).fetchone()
            assert record is not None
            if record["request_hash"] != digest:
                raise ApiError(
                    422,
                    "IDEMPOTENCY_KEY_REUSED",
                    "这个 Idempotency-Key 已用于另一个请求",
                    "每次新的操作请使用新的键",
                )
            return JSONResponse(
                record["body"],
                status_code=record["status_code"],
                headers={"Idempotent-Replayed": "true", "X-Trace-Id": trace_id(request)},
            )
        status, body = operation(conn)
        conn.execute(
            "UPDATE idempotency_record SET status_code = %s, body = %s "
            "WHERE user_id = %s AND key = %s",
            (status, Jsonb(body), user, key),
        )
    return JSONResponse(body, status_code=status)
