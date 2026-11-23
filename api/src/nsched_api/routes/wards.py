"""Ward details and audit trail."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from nsched_api.auth import ReadScope, database
from nsched_api.db import Database
from nsched_api.domain.wards import ward_summary
from nsched_api.errors import ApiError

router = APIRouter(tags=["wards"])


@router.get("/wards/{ward_id}")
def get_ward(scope: ReadScope, db: Annotated[Database, Depends(database)]) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return ward_summary(conn, scope.ward_id)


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
