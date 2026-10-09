"""Tool endpoint for the nsched-bridge (S05-Q3, Q4, AC-11, AC-14).

Accepts only the shared service token, never a user token; user endpoints in
turn never accept the service token (it is not in ``api_token``). Identity comes
from the session registry, not from the request.
"""

from __future__ import annotations

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request

from nsched_api.ai.gateway import call_tool
from nsched_api.ai.tools import INPUT_SCHEMA, error_result
from nsched_api.errors import ApiError, trace_id

router = APIRouter(tags=["internal"], include_in_schema=False)

PREFIX = "/api/internal"


def check_service_token(request: Request, authorization: str | None) -> None:
    expected = request.app.state.settings.bridge_token
    given = (authorization or "").removeprefix("Bearer ").strip()
    if not expected or not given or not hmac.compare_digest(given, expected):
        raise ApiError(401, "SERVICE_UNAUTHENTICATED", "需要服务令牌")


@router.post("/ai/tools/{name}")
def call(
    request: Request,
    name: str,
    body: dict[str, Any],
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    check_service_token(request, authorization)
    trace = trace_id(request)
    if body.get("schema") != INPUT_SCHEMA:
        return error_result("TOOL_INPUT_INVALID", f"schema 必须是 {INPUT_SCHEMA}", trace)
    session_id, call_id = body.get("session_id"), body.get("call_id")
    if not isinstance(session_id, str) or not session_id:
        return error_result("TOOL_INPUT_INVALID", "缺少 session_id", trace)
    if not isinstance(call_id, str) or not call_id or len(call_id) > 128:
        return error_result("TOOL_INPUT_INVALID", "缺少 call_id", trace)
    extra = sorted(set(body) - {"schema", "session_id", "call_id", "input"})
    if extra:
        return error_result(
            "IDENTITY_FIELD_FORBIDDEN"
            if {"tenant_id", "ward_id", "user_id"} & set(extra)
            else "TOOL_INPUT_INVALID",
            f"不接受的字段：{', '.join(extra)}",
            trace,
        )
    return call_tool(request.app.state.db, session_id, name, call_id, body.get("input", {}), trace)
