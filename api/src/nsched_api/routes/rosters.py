"""Roster versions, quality report and explanations (S07 AC-15 .. AC-19)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from nsched_engine.problem.validate import ValidatedProblem, parse_problem
from nsched_engine.solve import diff
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ManagerReadScope, ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.approvals import invalidate_active_approvals
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.explain import explain
from nsched_api.domain.org import ward_topology, writable_ward_departments
from nsched_api.domain.publishing import (
    changes_between_assignments,
    unlock_errors,
    unlocked_assignments,
    unlocked_cells,
)
from nsched_api.domain.quality import quality_report
from nsched_api.domain.rosters import (
    assignments_from_cells,
    cells_to_roster,
    check_legacy_cells_write_lossless,
    has_non_primary_or_multi,
    insert_version,
    is_stale,
    load_version,
    move_head,
    period_dates,
    project_primary_cells,
    resolve_assignments,
    segments_scheduled_minutes,
    version_assignments,
)
from nsched_api.domain.snapshot import build
from nsched_api.domain.wards import lock_config
from nsched_api.domain.week_dependency import (
    WeekDependencyCheck,
    evaluate_week1_dependency,
    resolve_prev_week_dependency,
)
from nsched_api.domain.workbench import (
    cell_sources,
    evaluate_cell_candidates,
    export_workbook,
    validation,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.jobs import store_input, validated
from nsched_api.routes.periods import ensure_planned, load_period

router = APIRouter(tags=["rosters"])


class Lock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff: str = Field(max_length=64)
    date: date
    slot: Literal["primary", "standby", "oncall_tier2", "oncall_tier3"] | None = None
    assignment_id: str | None = Field(default=None, max_length=64)


class ServiceScopeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Literal["ward", "department", "campus"]
    id: str = Field(min_length=1, max_length=64)


class AssignmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignment_id: str | None = Field(default=None, max_length=64)
    staff: str = Field(min_length=1, max_length=64)
    date: date
    slot: Literal["primary", "standby", "oncall_tier2", "oncall_tier3"] = "primary"
    shift_code: str = Field(min_length=1, max_length=32)
    shift_version: int | None = None
    service_scope: ServiceScopeInput | None = None
    segments: list[dict[str, Any]] | None = None
    paid_minutes: int | None = None
    source: str | None = Field(default=None, max_length=32)
    is_external_support: bool = False
    home_ward_id: str | None = Field(default=None, max_length=64)


class Validate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_version: int = Field(ge=0)
    cells: dict[str, list[str]] | None = None
    assignments: list[AssignmentInput] | None = Field(default=None, max_length=50000)


class CellCandidatesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_version: int = Field(default=0, ge=0)
    staff: str = Field(min_length=1, max_length=64)
    date: date
    cells: dict[str, list[str]] | None = None
    assignments: list[AssignmentInput] | None = Field(default=None, max_length=50000)


class ManualVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)  # the period's current roster version
    cells: dict[str, list[str]] | None = None
    assignments: list[AssignmentInput] | None = Field(default=None, max_length=50000)
    locks: list[Lock] = Field(default=[], max_length=5000)
    note: str | None = Field(default=None, max_length=200)
    # required when published cells change (S10-Q3, constitution 2.4)
    unlock_reason: str | None = Field(default=None, max_length=200)


class Adopt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int  # the period's current roster version


class RevalidateDependency(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


def _ward(conn: Conn, ward_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        "SELECT rule_set_version, config_version FROM ward WHERE id = %s", (ward_id,)
    ).fetchone()
    assert row is not None
    return row


def version_summary(
    row: dict,
    ward: dict,
    period: dict,
    *,
    dependency: WeekDependencyCheck | None = None,
    is_nurse: bool = False,
) -> dict[str, Any]:
    return {
        "version": row["version"],
        "source": row["source"],
        "parent_version": row["parent_version"],
        "job_id": str(row["job_id"]) if row["job_id"] else None,
        "hard_violations": row["hard_violations"],
        "publishable": row["publishable"],
        "stale": is_stale(row, ward, period),
        "is_head": period["roster_version"] == row["version"],
        "published": period.get("published_version") == row["version"],
        "rule_set_version": row["rule_set_version"],
        "note": row["note"],
        "created_at": row["created_at"].isoformat(),
        "week1_dependency_stale": False if is_nurse or dependency is None else dependency.stale,
        "depends_on_period_id": (
            None
            if is_nurse or dependency is None or dependency.depends_on_period_id is None
            else str(dependency.depends_on_period_id)
        ),
        "depends_on_week1_version": (
            None if is_nurse or dependency is None else dependency.expected_week1_version
        ),
        "current_week1_version": (
            None if is_nurse or dependency is None else dependency.current_week1_version
        ),
    }


def version_problem(conn: Conn, row: dict[str, Any]) -> ValidatedProblem:
    snap = conn.execute(
        "SELECT problem FROM solve_input WHERE id = %s", (row["input_id"],)
    ).fetchone()
    if snap is None:
        raise ApiError(409, "ROSTER_WITHOUT_INPUT", "这个版本没有对应的规则快照")
    parsed = parse_problem(snap["problem"])
    assert parsed.problem is not None, parsed.issues
    return parsed.problem


def _nurse_assignment_out(item: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in item.items() if k != "paid_minutes"}
    out["scheduled_minutes"] = segments_scheduled_minutes(item.get("segments") or ())
    return out


@router.get("/wards/{ward_id}/periods/{period_id}/rosters")
def list_versions(
    scope: ReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        ward = _ward(conn, scope.ward_id)
        rows = conn.execute(
            "SELECT version, source, parent_version, job_id, hard_violations, publishable, "
            "rule_set_version, config_version, requests_version, note, created_at, "
            "depends_on_period_id, depends_on_version, depends_on_published_version, "
            "depends_on_fingerprint "
            "FROM roster_version WHERE period_id = %s ORDER BY version DESC",
            (period_id,),
        ).fetchall()
        if scope.principal.is_nurse:
            published = period.get("published_version")
            return [
                {
                    k: v
                    for k, v in version_summary(r, ward, period, is_nurse=True).items()
                    if k != "note"
                }
                for r in rows
                if published is not None and r["version"] == published
            ]
        return [
            version_summary(
                r,
                ward,
                period,
                dependency=(
                    evaluate_week1_dependency(conn, scope.ward_id, r)
                    if r.get("depends_on_period_id") is not None
                    else None
                ),
            )
            for r in rows
        ]


def _snapshot_shift_map(conn: Conn, input_id: uuid.UUID) -> dict[str, dict[str, Any]]:
    snap = conn.execute("SELECT problem FROM solve_input WHERE id = %s", (input_id,)).fetchone()
    if snap is None:
        return {}
    return {
        str(s["code"]): s
        for s in (snap["problem"].get("shift_types") or [])
        if isinstance(s, dict) and s.get("code")
    }


@router.get("/wards/{ward_id}/periods/{period_id}/rosters/{version}")
def get_version(
    scope: ReadScope,
    period_id: uuid.UUID,
    version: int,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        if scope.principal.is_nurse and period.get("published_version") != version:
            raise ApiError(403, "ROSTER_NOT_PUBLISHED", "该班表版本尚未发布")
        row = load_version(conn, period_id, version)
        ward = _ward(conn, scope.ward_id)
        shift_map = (
            {} if row["assignments"] is not None else _snapshot_shift_map(conn, row["input_id"])
        )
        dep_chk = (
            None
            if scope.principal.is_nurse or row.get("depends_on_period_id") is None
            else evaluate_week1_dependency(conn, scope.ward_id, row)
        )
    dates = period_dates(period["start_date"], period["end_date"])
    assignments = version_assignments(row, dates, scope.ward_id, shift_map)
    if scope.principal.is_nurse:
        summary = {
            k: v
            for k, v in version_summary(row, ward, period, is_nurse=True).items()
            if k != "note"
        }
        return summary | {
            "dates": [d.isoformat() for d in dates],
            "cells": row["cells"],
            "assignments": [_nurse_assignment_out(a) for a in assignments],
            "has_multi_assignments": bool(row["has_multi_assignments"]),
            "cell_sources": row["cell_sources"],
        }
    return version_summary(row, ward, period, dependency=dep_chk) | {
        "dates": [d.isoformat() for d in dates],
        "cells": row["cells"],
        "assignments": assignments,
        "has_multi_assignments": bool(row["has_multi_assignments"]),
        "cell_sources": row["cell_sources"],
        "locks": row["locks"],
    }


@router.post("/wards/{ward_id}/periods/{period_id}/rosters/revalidate-dependency")
def revalidate_dependency(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: RevalidateDependency,
) -> JSONResponse:
    """Revalidate head version against latest week1 authority and append an immutable version."""

    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        if period["roster_version"] < 1:
            raise ApiError(409, "NO_ROSTER", "这个周期还没有班表")
        if period["roster_version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "当前班表已被修改，请刷新后重试",
                current_version=period["roster_version"],
            )
        head = load_version(conn, period_id, body.expected_version)
        snap = build(conn, scope.ward_id, period)
        input_row = store_input(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            snap=snap,
            detail="请先修正配置",
        )
        problem = validated(snap, "请先修正配置")
        checked = validation(
            problem,
            cells_to_roster(head["cells"], period["start_date"]),
            assignments=head["assignments"],
            ward_id=scope.ward_id,
        )
        dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
        version = insert_version(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            source="manual",
            cells=head["cells"],
            input_row=input_row,
            hard_violations=checked["hard_violations"],
            parent_version=head["version"],
            cell_sources=head["cell_sources"],
            locks=head["locks"],
            created_by=scope.principal.user_id,
            note="基于第1周最新已发布版本重新校验",
            change_authorization=head["change_authorization"],
            assignments=head["assignments"],
            has_multi_assignments=bool(head["has_multi_assignments"]),
            depends_on_period_id=dep.period_id if dep is not None else None,
            depends_on_version=dep.version if dep is not None else None,
            depends_on_published_version=dep.published_version if dep is not None else None,
            depends_on_fingerprint=dep.fingerprint if dep is not None else None,
        )
        moved = move_head(conn, period_id, body.expected_version, version)
        assert moved
        invalidate_active_approvals(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            reason="roster_version_changed",
            request=request,
            scope=scope,
        )
        audit.record(
            conn,
            request,
            scope,
            "roster.revalidate_dependency",
            "roster_version",
            f"{period_id}:{version}",
            {
                "parent_version": head["version"],
                "hard_violations": checked["hard_violations"],
                "depends_on_period_id": str(dep.period_id) if dep is not None else None,
                "depends_on_version": dep.version if dep is not None else None,
                "depends_on_published_version": (
                    dep.published_version if dep is not None else None
                ),
            },
        )
        return 200, {
            "version": version,
            "hard_violations": checked["hard_violations"],
            "publishable": checked["hard_violations"] == 0,
            "week1_dependency_stale": False,
            "depends_on_period_id": str(dep.period_id) if dep is not None else None,
            "depends_on_version": dep.version if dep is not None else None,
            "depends_on_published_version": dep.published_version if dep is not None else None,
        }

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/periods/{period_id}/rosters/{version}/adopt")
def adopt_version(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    version: int,
    body: Adopt,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        load_version(conn, period_id, version)
        if not move_head(conn, period_id, body.expected_version, version):
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "当前班表已被修改，请刷新后重试",
                current_version=period["roster_version"],
            )
        if version != body.expected_version:
            invalidate_active_approvals(
                conn,
                tenant_id=scope.tenant_id,
                ward_id=scope.ward_id,
                period_id=period_id,
                reason="roster_version_changed",
                request=request,
                scope=scope,
            )
        audit.record(
            conn, request, scope, "roster.adopt", "roster_version", f"{period_id}:{version}"
        )
        return 200, {"roster_version": version}

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/rosters/{version}/quality")
def get_quality(
    scope: ManagerReadScope,
    period_id: uuid.UUID,
    version: int,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        row = load_version(conn, period_id, version)
        problem = version_problem(conn, row)
        stages = None
        if row["job_id"]:
            result = conn.execute(
                "SELECT stages FROM solve_result WHERE job_id = %s", (row["job_id"],)
            ).fetchone()
            stages = result["stages"] if result else None
    roster = cells_to_roster(row["cells"], period["start_date"])
    return quality_report(problem, roster, stages)


@router.get("/wards/{ward_id}/periods/{period_id}/rosters/{version}/explain")
def get_explanation(
    scope: ReadScope,
    period_id: uuid.UUID,
    version: int,
    db: Annotated[Database, Depends(database)],
    staff: Annotated[str, Query(max_length=64)],
    day: Annotated[date, Query(alias="date")],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        if scope.principal.is_nurse:
            if period.get("published_version") != version:
                raise ApiError(403, "ROLE_FORBIDDEN", "只能查看本人已发布班表的排班说明")
            own = (
                conn.execute(
                    "SELECT code FROM staff WHERE id = %s AND ward_id = %s",
                    (scope.principal.staff_id, scope.ward_id),
                ).fetchone()
                if scope.principal.staff_id is not None
                else None
            )
            if own is None or own["code"] != staff:
                raise ApiError(403, "ROLE_FORBIDDEN", "只能查看本人的排班说明")
        row = load_version(conn, period_id, version)
        problem = version_problem(conn, row)
    if not period["start_date"] <= day <= period["end_date"] or staff not in row["cells"]:
        raise ApiError(404, "CELL_NOT_FOUND", "班表中没有这个格子")
    roster = cells_to_roster(row["cells"], period["start_date"])
    source = row["cell_sources"].get(staff, {}).get(day.isoformat())
    if source is None:
        source = "auto" if row["source"] == "solve" else "manual"
    locked = (
        False
        if scope.principal.is_nurse
        else any(
            lock.get("staff") == staff and lock.get("date") == day.isoformat()
            for lock in row["locks"]
        )
    )
    return explain(problem, roster, staff, day) | {
        "source": "locked" if locked else source,
    }


def _check_cells(cells: dict[str, list[str]], days: int) -> None:
    bad = sorted(code for code, row in cells.items() if len(row) != days)
    if bad:
        raise ApiError(
            422,
            "CELLS_INVALID",
            "班表格子数量与周期天数不一致",
            errors=[{"path": f"cells.{code}", "message": f"应有 {days} 天"} for code in bad[:20]],
        )


@router.post("/wards/{ward_id}/periods/{period_id}/rosters/validate")
def validate_cells(
    scope: WriteScope,
    period_id: uuid.UUID,
    body: Validate,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """Server-side check of an unsaved draft against the current rules (S08 AC-01)."""
    if body.cells is None and body.assignments is None:
        raise ApiError(422, "ROSTER_PAYLOAD_REQUIRED", "必须提供班表格子或安排列表")
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        base_row = load_version(conn, period_id, body.base_version) if body.base_version else None
        dates = period_dates(period["start_date"], period["end_date"])
        resolved: list[dict[str, Any]] | None = None
        if body.assignments is not None:
            staff_codes = {s["code"] for s in load_staff(conn, scope.ward_id)}
            shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}
            topology = ward_topology(conn, scope.ward_id)
            ward_depts = writable_ward_departments(conn, scope.principal)
            resolved = resolve_assignments(
                [a.model_dump(mode="python") for a in body.assignments],
                ward_id=scope.ward_id,
                dates=dates,
                staff_codes=staff_codes,
                shift_by_code=shift_by_code,
                principal=scope.principal,
                topology=topology,
                ward_departments=ward_depts,
                parent_assignments=base_row["assignments"] if base_row is not None else None,
                period_start=period["start_date"],
            )
            cells = project_primary_cells(resolved, dates, sorted(staff_codes))
            if body.cells is not None:
                _check_cells(body.cells, len(dates))
                if body.cells != cells:
                    raise ApiError(422, "ROSTER_PAYLOAD_CONFLICT", "班表格子与安排列表不一致")
        else:
            assert body.cells is not None
            _check_cells(body.cells, len(dates))
            cells = body.cells
        problem = validated(build(conn, scope.ward_id, period), "请先修正配置")
    return validation(
        problem,
        cells_to_roster(cells, period["start_date"]),
        assignments=resolved,
        ward_id=scope.ward_id,
    )


@router.post("/wards/{ward_id}/periods/{period_id}/rosters/cell-candidates")
def cell_candidates(
    scope: WriteScope,
    period_id: uuid.UUID,
    body: CellCandidatesRequest,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """Read-only server-side compliance evaluation for one cell's candidate shifts (S31 AC-06)."""
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        if not period["start_date"] <= body.date <= period["end_date"]:
            raise ApiError(422, "DATE_OUT_OF_PERIOD", "日期不在这个排班周期内")
        dates = period_dates(period["start_date"], period["end_date"])
        resolved: list[dict[str, Any]] | None = None
        if body.assignments is not None:
            base_row = (
                load_version(conn, period_id, body.base_version) if body.base_version > 0 else None
            )
            staff_codes = {s["code"] for s in load_staff(conn, scope.ward_id)}
            shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}
            topology = ward_topology(conn, scope.ward_id)
            ward_depts = writable_ward_departments(conn, scope.principal)
            resolved = resolve_assignments(
                [a.model_dump(mode="python") for a in body.assignments],
                ward_id=scope.ward_id,
                dates=dates,
                staff_codes=staff_codes,
                shift_by_code=shift_by_code,
                principal=scope.principal,
                topology=topology,
                ward_departments=ward_depts,
                parent_assignments=base_row["assignments"] if base_row is not None else None,
                period_start=period["start_date"],
            )
            cells = project_primary_cells(resolved, dates, sorted(staff_codes))
            if body.cells is not None:
                _check_cells(body.cells, len(dates))
                if body.cells != cells:
                    raise ApiError(422, "ROSTER_PAYLOAD_CONFLICT", "班表格子与安排列表不一致")
        elif body.cells is not None:
            _check_cells(body.cells, len(dates))
            cells = body.cells
        elif body.base_version > 0:
            base_row = load_version(conn, period_id, body.base_version)
            cells = base_row["cells"]
            resolved = base_row.get("assignments")
        else:
            raise ApiError(422, "ROSTER_PAYLOAD_REQUIRED", "必须提供班表格子或安排列表")
        if body.staff not in cells:
            raise ApiError(404, "STAFF_NOT_FOUND", "班表中没有这名人员")
        problem = validated(build(conn, scope.ward_id, period), "请先修正配置")
    return evaluate_cell_candidates(
        problem,
        cells_to_roster(cells, period["start_date"]),
        body.staff,
        body.date,
        assignments=resolved,
        service_scope=str(scope.ward_id),
    )


@router.post("/wards/{ward_id}/periods/{period_id}/rosters", status_code=201)
def save_manual_version(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: ManualVersion,
) -> JSONResponse:
    """A head-nurse edit becomes a new immutable version (S08 AC-02; S26 AC-01..06)."""

    def operation(conn: Conn) -> tuple[int, Any]:
        if body.cells is None and body.assignments is None:
            raise ApiError(422, "ROSTER_PAYLOAD_REQUIRED", "必须提供班表格子或安排列表")
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        if period["roster_version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "当前班表已被修改，请刷新后重试",
                current_version=period["roster_version"],
            )
        dates = period_dates(period["start_date"], period["end_date"])
        parent = (
            load_version(conn, period_id, body.expected_version) if body.expected_version else None
        )
        published_row = (
            load_version(conn, period_id, period["published_version"])
            if period["published_version"] is not None
            else None
        )
        staff_codes = {s["code"] for s in load_staff(conn, scope.ward_id)}
        shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}

        if body.assignments is None:
            assert body.cells is not None
            _check_cells(body.cells, len(dates))
            check_legacy_cells_write_lossless(
                parent=parent,
                published=published_row,
                incoming_cells=body.cells,
                dates=dates,
                shift_by_code=shift_by_code,
                period_start=period["start_date"],
            )
            cells = body.cells
            assignments = assignments_from_cells(
                cells,
                dates,
                scope.ward_id,
                shift_by_code,
                parent_assignments=parent.get("assignments") if parent else None,
                period_start=period["start_date"],
            )
            has_multi = False
        else:
            topology = ward_topology(conn, scope.ward_id)
            ward_depts = writable_ward_departments(conn, scope.principal)
            assignments = resolve_assignments(
                [a.model_dump(mode="python") for a in body.assignments],
                ward_id=scope.ward_id,
                dates=dates,
                staff_codes=staff_codes,
                shift_by_code=shift_by_code,
                principal=scope.principal,
                topology=topology,
                ward_departments=ward_depts,
                parent_assignments=parent.get("assignments") if parent else None,
                period_start=period["start_date"],
            )
            cells = project_primary_cells(assignments, dates, sorted(staff_codes))
            if body.cells is not None:
                _check_cells(body.cells, len(dates))
                if body.cells != cells:
                    raise ApiError(422, "ROSTER_PAYLOAD_CONFLICT", "班表格子与安排列表不一致")
            has_multi = has_non_primary_or_multi(assignments)

        assign_by_id = {str(a["assignment_id"]): a for a in assignments if a.get("assignment_id")}
        bad = []
        for lock in body.locks:
            if lock.staff not in cells or not dates[0] <= lock.date <= dates[-1]:
                bad.append(lock)
            elif lock.assignment_id is not None:
                matched = assign_by_id.get(lock.assignment_id)
                if (
                    matched is None
                    or matched["staff"] != lock.staff
                    or matched["date"] != lock.date.isoformat()
                    or (lock.slot is not None and matched["slot"] != lock.slot)
                ):
                    bad.append(lock)
        if bad:
            raise ApiError(
                422,
                "LOCK_INVALID",
                "锁定的格子不在班表中",
                errors=[{"path": "locks", "message": f"{b.staff} {b.date}"} for b in bad[:20]],
            )
        unlocked = []
        unlocked_assign: list[dict[str, Any]] = []
        if published_row is not None:
            unlocked = unlocked_cells(period, published_row["cells"], cells)
            if published_row.get("assignments") is not None:
                unlocked_assign = unlocked_assignments(published_row["assignments"], assignments)
            if (unlocked or unlocked_assign) and not (body.unlock_reason or "").strip():
                errs = (
                    unlock_errors(period, unlocked)
                    if unlocked
                    else [
                        {
                            "path": f"assignments.{u['staff']}.{u['date']}.{u['slot']}",
                            "message": (
                                f"{u['staff']} {u['date']} {u['slot']} 已发布为 {u['before']}"
                            ),
                        }
                        for u in unlocked_assign[:200]
                    ]
                )
                raise ApiError(
                    422,
                    "UNLOCK_REASON_REQUIRED",
                    "修改了已发布的班次，需要填写解锁理由",
                    "已发布班次只能在注明理由后解锁修改，修改会记入审计",
                    errs,
                )
        snap = build(conn, scope.ward_id, period)
        input_row = store_input(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            snap=snap,
            detail="请先修正配置",
        )
        problem = validated(snap, "请先修正配置")
        checked = validation(
            problem,
            cells_to_roster(cells, period["start_date"]),
            assignments=assignments,
            ward_id=scope.ward_id,
        )
        if unlocked or unlocked_assign:
            audit.record(
                conn,
                request,
                scope,
                "roster.unlock",
                "period",
                str(period_id),
                {
                    "reason": (body.unlock_reason or "").strip(),
                    "cells": [
                        {"staff": s, "date": dates[i].isoformat()} for s, i, _code in unlocked
                    ],
                    **(
                        {
                            "assignments": [
                                {
                                    "staff": u["staff"],
                                    "date": u["date"],
                                    "slot": u["slot"],
                                    "assignment_id": u["assignment_id"],
                                }
                                for u in unlocked_assign
                            ]
                        }
                        if unlocked_assign
                        else {}
                    ),
                },
            )
        sources = cell_sources(
            cells,
            parent["cells"] if parent else None,
            parent["cell_sources"] if parent else {},
            dates,
        )
        locks = [
            {
                "staff": lock.staff,
                "date": lock.date.isoformat(),
                **({"slot": lock.slot} if lock.slot is not None else {}),
                **({"assignment_id": lock.assignment_id} if lock.assignment_id is not None else {}),
            }
            for lock in body.locks
        ]
        dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
        version = insert_version(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            source="manual",
            cells=cells,
            input_row=input_row,
            hard_violations=checked["hard_violations"],
            parent_version=body.expected_version or None,
            cell_sources=sources,
            locks=locks,
            created_by=scope.principal.user_id,
            note=body.note,
            change_authorization={
                "base_version": period["published_version"],
                "cells": [{"staff": s, "date": dates[i].isoformat()} for s, i, _code in unlocked],
                **(
                    {
                        "assignments": [
                            {
                                "staff": u["staff"],
                                "date": u["date"],
                                "slot": u["slot"],
                                "assignment_id": u["assignment_id"],
                            }
                            for u in unlocked_assign
                        ]
                    }
                    if unlocked_assign
                    else {}
                ),
            }
            if (unlocked or unlocked_assign)
            else None,
            assignments=assignments,
            has_multi_assignments=has_multi,
            depends_on_period_id=dep.period_id if dep is not None else None,
            depends_on_version=dep.version if dep is not None else None,
            depends_on_published_version=dep.published_version if dep is not None else None,
            depends_on_fingerprint=dep.fingerprint if dep is not None else None,
        )
        moved = move_head(conn, period_id, body.expected_version, version)
        assert moved
        invalidate_active_approvals(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            reason="roster_version_changed",
            request=request,
            scope=scope,
        )
        audit.record(
            conn,
            request,
            scope,
            "roster.save",
            "roster_version",
            f"{period_id}:{version}",
            {"hard_violations": checked["hard_violations"], "locks": len(locks)},
        )
        return 201, {
            "version": version,
            "hard_violations": checked["hard_violations"],
            "publishable": checked["hard_violations"] == 0,
        }

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/rosters/{a}/diff/{b}")
def diff_versions(
    scope: ManagerReadScope,
    period_id: uuid.UUID,
    a: int,
    b: int,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """Changed cells (or full assignments for multi-assignment versions) between two versions."""
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        before = load_version(conn, period_id, a)
        after = load_version(conn, period_id, b)
        dates = period_dates(period["start_date"], period["end_date"])
        is_multi = bool(before["has_multi_assignments"] or after["has_multi_assignments"])
        before_a = version_assignments(before, dates, scope.ward_id) if is_multi else None
        after_a = version_assignments(after, dates, scope.ward_id) if is_multi else None
    if is_multi and before_a is not None and after_a is not None:
        changes = changes_between_assignments(before_a, after_a)
        return {
            "from": a,
            "to": b,
            "changed_cells": len(changes),
            "changed_people": len({c["staff"] for c in changes}),
            "changes": changes,
        }
    result = diff(
        cells_to_roster(before["cells"], period["start_date"]),
        cells_to_roster(after["cells"], period["start_date"]),
    )
    return {
        "from": a,
        "to": b,
        "changed_cells": result.changed_cells,
        "changed_people": result.changed_people,
        "changes": [
            {"staff": c.staff_id, "date": c.date.isoformat(), "before": c.before, "after": c.after}
            for c in result.changes
        ],
    }


@router.get("/wards/{ward_id}/periods/{period_id}/rosters/{version}/export.xlsx")
def export_version(
    request: Request,
    scope: ReadScope,
    period_id: uuid.UUID,
    version: int,
    db: Annotated[Database, Depends(database)],
) -> Response:
    """Excel export; only the published version without violations has no draft mark."""
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        if scope.principal.is_nurse and period.get("published_version") != version:
            raise ApiError(403, "ROSTER_NOT_PUBLISHED", "只能导出已发布的班表版本")
        row = load_version(conn, period_id, version)
        ward = conn.execute("SELECT name FROM ward WHERE id = %s", (scope.ward_id,)).fetchone()
        names = {
            r["code"]: r["name"]
            for r in conn.execute(
                "SELECT code, name FROM staff WHERE ward_id = %s", (scope.ward_id,)
            ).fetchall()
        }
        colors = {
            r["code"]: r["color"]
            for r in conn.execute(
                "SELECT code, color FROM shift_type WHERE ward_id = %s AND archived_at IS NULL",
                (scope.ward_id,),
            ).fetchall()
        }
        assert ward is not None
        draft = not (period["published_version"] == version and row["hard_violations"] == 0)
        export_dates = period_dates(period["start_date"], period["end_date"])
        export_cells = row["cells"]
        if row["has_multi_assignments"] and row["assignments"] is not None:
            date_idx = {d.isoformat(): i for i, d in enumerate(export_dates)}
            grouped: dict[str, list[list[str]]] = {
                s: [[] for _ in export_dates] for s in export_cells
            }
            for item in row["assignments"]:
                s = str(item["staff"])
                idx = date_idx.get(str(item["date"]))
                if idx is not None:
                    grouped.setdefault(s, [[] for _ in export_dates])[idx].append(
                        str(item["shift_code"])
                    )
            export_cells = {
                s: [" + ".join(day_codes) for day_codes in rows] for s, rows in grouped.items()
            }
        content = export_workbook(
            ward_name=ward["name"],
            dates=export_dates,
            cells=export_cells,
            names=names,
            shift_colors=colors,
            holidays=set(period["holidays"]),
            draft=draft,
            hard_violations=row["hard_violations"],
        )
        # S21G: the workbook holds names, so a built export is audited in the same
        # transaction; the detail has no personal data and a failed export records nothing.
        audit.record(
            conn,
            request,
            scope,
            "roster.export",
            "period",
            str(period_id),
            {"version": version, "draft": draft},
        )
    # S21D AC-D3: the file name follows the same rule as the in-sheet draft mark.
    suffix = "-草案" if draft else ""
    filename = quote(f"{ward['name']}-{period['start_date']}-v{version}{suffix}.xlsx")
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + filename},
    )
