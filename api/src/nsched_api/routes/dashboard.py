"""Nursing department 3-state progress dashboard & today overview routes (S34 T3 / AC-03)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from nsched_api.auth import CurrentTenantScope, database
from nsched_api.db import Database
from nsched_api.domain.dashboard import (
    CompletionRule,
    Granularity,
    ProgressStatus,
    get_department_progress,
    get_today_overview,
)

router = APIRouter(tags=["dashboard"])


@router.get("/dashboard/department-progress")
def department_progress(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    granularity: Annotated[Granularity, Query()] = "week",
    target_date: Annotated[date | None, Query(alias="date")] = None,
    month: Annotated[str | None, Query(max_length=16)] = None,
    campus_id: Annotated[uuid.UUID | None, Query()] = None,
    department_id: Annotated[uuid.UUID | None, Query()] = None,
    status: Annotated[ProgressStatus | None, Query()] = None,
    completion_rule: Annotated[CompletionRule, Query()] = "published_only",
) -> dict[str, Any]:
    """3-state progress dashboard grouped by campus -> department -> ward."""
    with db.tx_for_scope(scope) as conn:
        return get_department_progress(
            conn,
            scope.principal,
            granularity=granularity,
            target_date=target_date,
            month=month,
            campus_id=campus_id,
            department_id=department_id,
            status_filter=status,
            completion_rule=completion_rule,
        )


@router.get("/dashboard/today-overview")
def today_overview(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    target_date: Annotated[date | None, Query(alias="date")] = None,
    campus_id: Annotated[uuid.UUID | None, Query()] = None,
    department_id: Annotated[uuid.UUID | None, Query()] = None,
) -> dict[str, Any]:
    """Today operational overview across readable wards."""
    with db.tx_for_scope(scope) as conn:
        return get_today_overview(
            conn,
            scope.principal,
            target_date=target_date,
            campus_id=campus_id,
            department_id=department_id,
        )
