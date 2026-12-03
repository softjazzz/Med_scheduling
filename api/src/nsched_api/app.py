"""FastAPI application factory."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nsched_api import errors
from nsched_api.ai.bridge import FakeBridge, make_bridge
from nsched_api.ai.gateway import call_tool
from nsched_api.db import Database
from nsched_api.privacy_crypto import PrivacyCipher
from nsched_api.routes import (
    ai,
    ai_internal,
    ai_previews,
    approvals,
    auth,
    change_requests,
    dashboard,
    history,
    hospital_interfaces,
    hours_payroll,
    jobs,
    joint_solve,
    leave_coverage,
    leave_requests,
    ledgers,
    me,
    mobile,
    notifications,
    oncall,
    open_shifts,
    org,
    org_reports,
    periods,
    publishing,
    rosters,
    rule_governance,
    rule_sets,
    shift_templates,
    shift_types,
    staff,
    staff_import,
    support_requests,
    templates,
    wards,
)
from nsched_api.settings import Settings

API_PREFIX = "/api/v1"


class TraceMiddleware:
    """Assigns a trace id to every request and returns it as ``X-Trace-Id``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        trace = uuid.uuid4().hex
        scope.setdefault("state", {})["trace_id"] = trace

        async def send_with_trace(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if "x-trace-id" not in headers:
                    headers.append("X-Trace-Id", trace)
            await send(message)

        await self.app(scope, receive, send_with_trace)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(
        settings.database_dsn,
        settings.pool_min,
        settings.pool_max,
        privacy=PrivacyCipher(
            active_key_id=settings.privacy_active_key_id, keys=settings.privacy_keys
        ),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db.open()
        try:
            yield
        finally:
            db.close()

    app = FastAPI(title="nsched-api", version="0.1.0", lifespan=lifespan)
    app.state.db = db
    app.state.settings = settings
    app.state.bridge = make_bridge(settings.bridge_url, settings.bridge_token)
    if isinstance(app.state.bridge, FakeBridge):
        app.state.bridge.runner = lambda sid, name, call, raw: call_tool(
            db, sid, name, call, raw, "fake-bridge"
        )
    app.add_middleware(TraceMiddleware)
    errors.install(app)
    for module in (
        auth,
        me,
        org,
        wards,
        staff,
        shift_templates,
        shift_types,
        rule_governance,
        rule_sets,
        staff_import,
        templates,
        periods,
        leave_coverage,
        leave_requests,
        change_requests,
        open_shifts,
        notifications,
        oncall,
        hours_payroll,
        hospital_interfaces,
        org_reports,
        mobile,
        jobs,
        joint_solve,
        support_requests,
        rosters,
        ledgers,
        approvals,
        dashboard,
        publishing,
        history,
        ai,
        ai_previews,
    ):
        app.include_router(module.router, prefix=API_PREFIX)
    app.include_router(ai_internal.router, prefix=ai_internal.PREFIX)
    if settings.web_dist:
        mount_web(app, Path(settings.web_dist))
    return app


def mount_web(app: FastAPI, dist: Path) -> None:
    """Serve the built web app; unknown non-API paths fall back to index.html (SPA)."""
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise StarletteHTTPException(404)
        target = (root / path).resolve()
        if path and target.is_file() and target.is_relative_to(root):
            return FileResponse(target)
        if path.startswith("assets/"):
            raise StarletteHTTPException(404)
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})
