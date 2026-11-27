"""S38 (4E): Five-dimensional multi-caliber organization reports & nurse my-report routes."""

from __future__ import annotations

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from nsched_api.auth import CurrentTenantScope, database
from nsched_api.db import Database
from nsched_api.domain.org_reports import (
    GroupByDim,
    ReportCaliber,
    export_org_report_xlsx,
    query_nurse_my_report,
    query_org_report,
)

router = APIRouter(prefix="/org-reports", tags=["org-reports"])

XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/summary")
def org_reports_summary_route(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    month: Annotated[str, Query(min_length=7, max_length=7)],
    group_by: Annotated[GroupByDim, Query()] = "ward",
    caliber: Annotated[ReportCaliber, Query()] = "actual_attendance",
    duty_caliber: Annotated[ReportCaliber | None, Query()] = None,
    night_caliber: Annotated[ReportCaliber | None, Query()] = None,
    leave_caliber: Annotated[ReportCaliber | None, Query()] = None,
    hours_caliber: Annotated[ReportCaliber | None, Query()] = None,
    allowance_caliber: Annotated[ReportCaliber | None, Query()] = None,
    campus_id: Annotated[uuid.UUID | None, Query()] = None,
    department_id: Annotated[uuid.UUID | None, Query()] = None,
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    staff_level: Annotated[str | None, Query()] = None,
    staff_id: Annotated[uuid.UUID | None, Query()] = None,
) -> dict[str, object]:
    with db.tx_for_scope(scope) as conn:
        res = query_org_report(
            conn,
            scope.principal,
            group_by=group_by,
            month=month,
            caliber=caliber,
            duty_caliber=duty_caliber,
            night_caliber=night_caliber,
            leave_caliber=leave_caliber,
            hours_caliber=hours_caliber,
            allowance_caliber=allowance_caliber,
            campus_id=campus_id,
            department_id=department_id,
            ward_id=ward_id,
            staff_level=staff_level,
            staff_id=staff_id,
        )
    res.pop("_effective_ward_ids", None)
    return res


@router.get("/export.xlsx")
def org_reports_export_route(
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    month: Annotated[str, Query(min_length=7, max_length=7)],
    group_by: Annotated[GroupByDim, Query()] = "ward",
    caliber: Annotated[ReportCaliber, Query()] = "actual_attendance",
    duty_caliber: Annotated[ReportCaliber | None, Query()] = None,
    night_caliber: Annotated[ReportCaliber | None, Query()] = None,
    leave_caliber: Annotated[ReportCaliber | None, Query()] = None,
    hours_caliber: Annotated[ReportCaliber | None, Query()] = None,
    allowance_caliber: Annotated[ReportCaliber | None, Query()] = None,
    campus_id: Annotated[uuid.UUID | None, Query()] = None,
    department_id: Annotated[uuid.UUID | None, Query()] = None,
    ward_id: Annotated[uuid.UUID | None, Query()] = None,
    staff_level: Annotated[str | None, Query()] = None,
    staff_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Response:
    with db.tx_for_scope(scope) as conn:
        data, filename = export_org_report_xlsx(
            conn,
            request,
            scope.principal,
            group_by=group_by,
            month=month,
            caliber=caliber,
            duty_caliber=duty_caliber,
            night_caliber=night_caliber,
            leave_caliber=leave_caliber,
            hours_caliber=hours_caliber,
            allowance_caliber=allowance_caliber,
            campus_id=campus_id,
            department_id=department_id,
            ward_id=ward_id,
            staff_level=staff_level,
            staff_id=staff_id,
        )
    return Response(
        content=data,
        media_type=XLSX_MEDIA,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/my-report")
def nurse_my_report_route(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    month: Annotated[str, Query(min_length=7, max_length=7)],
    caliber: Annotated[ReportCaliber, Query()] = "actual_attendance",
) -> dict[str, object]:
    with db.tx_for_scope(scope) as conn:
        return query_nurse_my_report(conn, scope.principal, month=month, caliber=caliber)
