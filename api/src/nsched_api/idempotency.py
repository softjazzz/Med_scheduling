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

from nsched_api.auth import DepartmentScope, TenantScope, WardScope
from nsched_api.db import Conn, Database
from nsched_api.errors import ApiError, trace_id
from nsched_api.privacy_crypto import PrivacyContext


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
Authorizer = Callable[[Conn], None]
ReplaySanitizer = Callable[[Conn, Any], Any]


def _key_reused() -> ApiError:
    return ApiError(
        422,
        "IDEMPOTENCY_KEY_REUSED",
        "这个 Idempotency-Key 已用于另一个请求",
        "每次新的操作请使用新的键",
    )


def request_hash(request: Request, payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    text = f"{request.method} {request.url.path}?{request.url.query}\n{canonical}"
    return hashlib.sha256(text.encode()).hexdigest()


def run_write(
    request: Request,
    scope: WardScope | TenantScope | DepartmentScope,
    key: str,
    payload: Any,
    operation: Operation,
    *,
    private_response: bool = False,
    authorize: Authorizer | None = None,
    sanitize_replay: ReplaySanitizer | None = None,
) -> JSONResponse:
    """Run ``operation`` once per (user, key) inside a tenant-scoped transaction.

    ``authorize`` (when provided) runs inside the scoped transaction BEFORE any cached
    idempotency record is queried or returned, ensuring revoked permissions are always
    enforced even on Idempotency-Key replay (P1-03).
    ``sanitize_replay`` (when provided) transforms a replayed cached response using the
    caller's live permissions before returning it (e.g., stripping pregnancy summaries).
    """
    db: Database = request.app.state.db
    digest = request_hash(request, payload)
    # Never leave an offline guessing oracle for a private body/query in the database.
    # The public route identity keeps wrong-route reuse detectable before decryption.
    stored_digest = (
        "v2:" + hashlib.sha256(f"{request.method} {request.url.path}".encode()).hexdigest()
        if private_response
        else digest
    )
    user = scope.principal.user_id
    private_context = PrivacyContext(
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id if scope.ward_id is not None else "tenant",
        entity_type="idempotency_record",
        entity_id=f"{user}:{key}",
        field="body",
        version=2,
    )
    with db.tx_for_scope(scope) as conn:
        if authorize is not None:
            authorize(conn)
        inserted = conn.execute(
            """
            INSERT INTO idempotency_record (tenant_id, user_id, key, request_hash)
            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING key
            """,
            (scope.tenant_id, user, key, stored_digest),
        ).fetchone()
        if inserted is None:
            record = conn.execute(
                "SELECT request_hash, status_code, body FROM idempotency_record "
                "WHERE user_id = %s AND key = %s",
                (user, key),
            ).fetchone()
            assert record is not None
            if private_response and not record["request_hash"].startswith("v2:"):
                if record["request_hash"] != digest:
                    raise _key_reused()
                raise ApiError(
                    503,
                    "PRIVACY_MIGRATION_REQUIRED",
                    "旧私密幂等记录需要先完成加密维护",
                )
            if record["request_hash"] != stored_digest:
                raise _key_reused()
            cached = record["body"]
            if private_response:
                private = conn.privacy.open_json(cached, private_context)
                if (
                    not isinstance(private, dict)
                    or set(private) != {"request_hash", "response"}
                    or not isinstance(private["request_hash"], str)
                ):
                    raise ApiError(503, "PRIVACY_DATA_UNAVAILABLE", "私密数据无法验证或读取")
                if private["request_hash"] != digest:
                    raise _key_reused()
                cached = private["response"]
            if sanitize_replay is not None:
                cached = sanitize_replay(conn, cached)
            return JSONResponse(
                cached,
                status_code=record["status_code"],
                headers={"Idempotent-Replayed": "true", "X-Trace-Id": trace_id(request)},
            )
        if private_response:
            conn.privacy.assert_can_seal()
        status, body = operation(conn)
        stored = (
            conn.privacy.seal_json({"request_hash": digest, "response": body}, private_context)
            if private_response
            else body
        )
        conn.execute(
            "UPDATE idempotency_record SET status_code = %s, body = %s "
            "WHERE user_id = %s AND key = %s",
            (status, Jsonb(stored), user, key),
        )
    return JSONResponse(body, status_code=status)
