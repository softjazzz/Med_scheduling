"""Ward details and audit trail."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.wards import check_config_version, ward_summary
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

router = APIRouter(tags=["wards"])


class WardSwapSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    swap_auto_approve_enabled: bool
    expected_version: int = Field(ge=0)


@router.get("/wards/{ward_id}")
def get_ward(scope: ReadScope, db: Annotated[Database, Depends(database)]) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return ward_summary(conn, scope.ward_id)


@router.patch("/wards/{ward_id}/swap-settings")
def patch_ward_swap_settings(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    body: WardSwapSettingsPatch,
) -> JSONResponse:
    """Update ward-level compliant shift-swap auto-approve setting (S43 AC-02)."""

    def _auth(_conn: Conn) -> None:
        if not scope.principal.is_manager:
            raise ApiError(403, "ROLE_FORBIDDEN", "仅护士长、科护士长或护理部可修改换班免审批设置")

    def operation(conn: Conn) -> tuple[int, Any]:
        check_config_version(conn, scope.ward_id, body.expected_version)
        conn.execute(
            "UPDATE ward SET swap_auto_approve_enabled = %s, config_version = config_version + 1 "
            "WHERE id = %s",
            (body.swap_auto_approve_enabled, scope.ward_id),
        )
        audit.record(
            conn,
            request,
            scope,
            "ward.swap_settings.update",
            "ward",
            str(scope.ward_id),
            {"swap_auto_approve_enabled": body.swap_auto_approve_enabled},
        )
        return 200, ward_summary(conn, scope.ward_id)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_auth,
    )


@router.get("/wards/{ward_id}/audit-events")
def audit_events(
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, Any]]:
    if not scope.principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅管理者可查看审计日志")
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            """
            SELECT e.id, e.action, e.target_type, e.target_id, e.detail, e.trace_id, e.at,
                   u.display_name AS actor
            FROM audit_event e LEFT JOIN app_user u ON u.id = e.actor_user_id
            WHERE e.ward_id = %s ORDER BY e.at DESC, e.id DESC LIMIT %s
            """,
            (scope.ward_id, limit),
        ).fetchall()
    return [
        {
            "id": str(r["id"]),
            "action": r["action"],
            "target_type": r["target_type"],
            "target_id": r["target_id"],
            "detail": r["detail"],
            "trace_id": r["trace_id"],
            "at": r["at"].isoformat(),
            "actor": r["actor"],
        }
        for r in rows
    ]
