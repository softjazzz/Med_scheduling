"""Roster versions, quality report and explanations (S07 AC-15 .. AC-19)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, Response
from nsched_engine.problem.validate import ValidatedProblem, parse_problem
from nsched_engine.solve import diff
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ManagerReadScope, ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.approvals import invalidate_active_approvals
from nsched_api.domain.batch_ops import (
    ConflictStrategy,
    compute_batch_edit,
    compute_copy_from_week,
)
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.explain import explain
from nsched_api.domain.monthly import build_monthly_roster, export_monthly_workbook
from nsched_api.domain.org import ward_topology, writable_ward_departments
from nsched_api.domain.publishing import (
    changes_between_assignments,
    unlock_errors,
    unlocked_assignments,
    unlocked_cells,
)
from nsched_api.domain.quality import quality_report
from nsched_api.domain.rosters import (
    cells_to_roster,
    check_float_out_edit_consistency,
    check_legacy_cells_write_lossless,
    has_non_primary_or_multi,
    insert_version,
    is_stale,
    load_version,
    load_version_solve_input_shifts,
    merge_cells_with_parent_assignments,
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
from nsched_api.idempotency import IdempotencyKey, require_key, run_write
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
    staff_id: str | None = Field(default=None, max_length=64)
    date: date
    slot: Literal["primary", "standby", "oncall_tier2", "oncall_tier3"] = "primary"
    shift_code: str = Field(min_length=1, max_length=32)
    shift_version: int | None = None
    service_scope: ServiceScopeInput | None = None
    segments: list[dict[str, Any]] | None = None
    paid_minutes: int | None = None
    is_night: bool | None = None
    night_status: Literal["true", "false", "unknown"] | None = None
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


class BatchCellTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff: str = Field(min_length=1, max_length=64)
    date: date


class BatchEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    action: Literal["fill", "clear"]
    shift_code: str | None = Field(default=None, max_length=32)
    strategy: ConflictStrategy = "override"
    cells: list[BatchCellTarget] = Field(min_length=1, max_length=5000)
    dry_run: bool = False
    note: str | None = Field(default=None, max_length=200)


class CopyFromWeekRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    source_period_id: uuid.UUID
    source_ward_id: uuid.UUID | None = None
    source_version: int | None = Field(default=None, ge=1)
    strategy: ConflictStrategy = "empty_only"
    allow_cross_month: bool = False
    include_oncall: bool = False
    dry_run: bool = False
    note: str | None = Field(default=None, max_length=200)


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
        "is_head": (
            period.get("published_version") is not None
            and period.get("published_version") == row["version"]
            if is_nurse
            else period["roster_version"] == row["version"]
        ),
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


def _shift_by_code(
    conn: Conn, ward_id: uuid.UUID, *, include_archived: bool = False
) -> dict[str, dict[str, Any]]:
    rows = load_shift_types(conn, ward_id, include_archived=include_archived)
    if not include_archived:
        return {s["code"]: s for s in rows}
    out = {s["code"]: s for s in rows if s.get("archived_at") is not None}
    out.update({s["code"]: s for s in rows if s.get("archived_at") is None})
    return out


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
        dates = period_dates(period["start_date"], period["end_date"])
        input_shifts = (
            None if row["assignments"] is not None else load_version_solve_input_shifts(conn, row)
        )
        shift_by_code = (
            {}
            if row["assignments"] is not None
            else _shift_by_code(conn, scope.ward_id, include_archived=True)
        )
        dep_chk = (
            None
            if scope.principal.is_nurse or row.get("depends_on_period_id") is None
            else evaluate_week1_dependency(conn, scope.ward_id, row)
        )
        assignments = version_assignments(
            row,
            dates,
            scope.ward_id,
            shift_by_code,
            conn=conn,
            input_shifts=input_shifts,
        )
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
        dates = period_dates(period["start_date"], period["end_date"])
        head_input_shifts = load_version_solve_input_shifts(conn, head)
        shift_by_code = _shift_by_code(conn, scope.ward_id, include_archived=True)
        head_assignments = version_assignments(
            head,
            dates,
            scope.ward_id,
            shift_by_code,
            conn=conn,
            input_shifts=head_input_shifts,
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
            cells_to_roster(head["cells"], period["start_date"]),
            assignments=head_assignments,
            ward_id=scope.ward_id,
            conn=conn,
            unverified_historical_nights=snap.unverified_historical_nights,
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
            assignments=head_assignments,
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
        dates = period_dates(period["start_date"], period["end_date"])
        input_shifts = (
            None if row["assignments"] is not None else load_version_solve_input_shifts(conn, row)
        )
        shift_by_code = (
            {}
            if row["assignments"] is not None
            else {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}
        )
        norm_assignments = version_assignments(
            row,
            dates,
            scope.ward_id,
            shift_by_code,
            conn=conn,
            input_shifts=input_shifts,
        )
        return quality_report(
            problem,
            roster,
            stages,
            assignments=norm_assignments,
            ward_id=scope.ward_id,
            conn=conn,
        )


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
        published_row = (
            load_version(conn, period_id, period["published_version"])
            if period.get("published_version") is not None
            else None
        )
        ref_row = base_row if base_row is not None else published_row
        dates = period_dates(period["start_date"], period["end_date"])
        resolved: list[dict[str, Any]] | None = None
        if body.assignments is not None:
            active_staff = load_staff(conn, scope.ward_id)
            staff_codes = {s["code"] for s in active_staff}
            staff_id_by_code = {str(s["code"]): s["id"] for s in active_staff}
            shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}
            topology = ward_topology(conn, scope.ward_id)
            ward_depts = writable_ward_departments(conn, scope.principal)
            ref_input_shifts = (
                load_version_solve_input_shifts(conn, ref_row) if ref_row is not None else None
            )
            ref_parent_assignments = (
                version_assignments(
                    ref_row,
                    dates,
                    scope.ward_id,
                    shift_by_code,
                    conn=conn,
                    input_shifts=ref_input_shifts,
                )
                if ref_row is not None
                else None
            )
            resolved = resolve_assignments(
                [a.model_dump(mode="python") for a in body.assignments],
                ward_id=scope.ward_id,
                dates=dates,
                staff_codes=staff_codes,
                shift_by_code=shift_by_code,
                principal=scope.principal,
                topology=topology,
                ward_departments=ward_depts,
                parent_assignments=ref_parent_assignments,
                period_start=period["start_date"],
                preserve_unchanged_parent=(published_row is not None),
                parent_input_shifts=ref_input_shifts,
                staff_id_by_code=staff_id_by_code,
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
            if ref_row is not None:
                shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}
                ref_input_shifts = load_version_solve_input_shifts(conn, ref_row)
                base_assignments = version_assignments(
                    ref_row,
                    dates,
                    scope.ward_id,
                    shift_by_code,
                    conn=conn,
                    input_shifts=ref_input_shifts,
                )
                if cells == ref_row["cells"]:
                    resolved = base_assignments
                else:
                    resolved = merge_cells_with_parent_assignments(
                        cells,
                        dates,
                        scope.ward_id,
                        shift_by_code,
                        parent_assignments=base_assignments,
                        period_start=period["start_date"],
                        include_external_support=True,
                    )
        snap = build(conn, scope.ward_id, period)
        problem = validated(snap, "请先修正配置")
        return validation(
            problem,
            cells_to_roster(cells, period["start_date"]),
            assignments=resolved,
            ward_id=scope.ward_id,
            conn=conn,
            unverified_historical_nights=snap.unverified_historical_nights,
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
        base_row = (
            load_version(conn, period_id, body.base_version) if body.base_version > 0 else None
        )
        published_row = (
            load_version(conn, period_id, period["published_version"])
            if period.get("published_version") is not None
            else None
        )
        ref_row = base_row if base_row is not None else published_row
        resolved: list[dict[str, Any]] | None = None
        if body.assignments is not None:
            active_staff = load_staff(conn, scope.ward_id)
            staff_codes = {s["code"] for s in active_staff}
            staff_id_by_code = {str(s["code"]): s["id"] for s in active_staff}
            shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}
            topology = ward_topology(conn, scope.ward_id)
            ward_depts = writable_ward_departments(conn, scope.principal)
            base_input_shifts = (
                load_version_solve_input_shifts(conn, ref_row) if ref_row is not None else None
            )
            base_parent_assignments = (
                version_assignments(
                    ref_row,
                    dates,
                    scope.ward_id,
                    _shift_by_code(conn, scope.ward_id, include_archived=True),
                    conn=conn,
                    input_shifts=base_input_shifts,
                )
                if ref_row is not None
                else None
            )
            resolved = resolve_assignments(
                [a.model_dump(mode="python") for a in body.assignments],
                ward_id=scope.ward_id,
                dates=dates,
                staff_codes=staff_codes,
                shift_by_code=shift_by_code,
                principal=scope.principal,
                topology=topology,
                ward_departments=ward_depts,
                parent_assignments=base_parent_assignments,
                period_start=period["start_date"],
                preserve_unchanged_parent=(period.get("published_version") is not None),
                parent_input_shifts=base_input_shifts,
                staff_id_by_code=staff_id_by_code,
            )
            cells = project_primary_cells(resolved, dates, sorted(staff_codes))
            if body.cells is not None:
                _check_cells(body.cells, len(dates))
                if body.cells != cells:
                    raise ApiError(422, "ROSTER_PAYLOAD_CONFLICT", "班表格子与安排列表不一致")
        elif body.cells is not None:
            _check_cells(body.cells, len(dates))
            cells = body.cells
            if ref_row is not None:
                shift_by_code = _shift_by_code(conn, scope.ward_id, include_archived=True)
                base_input_shifts = load_version_solve_input_shifts(conn, ref_row)
                base_assignments = version_assignments(
                    ref_row,
                    dates,
                    scope.ward_id,
                    shift_by_code,
                    conn=conn,
                    input_shifts=base_input_shifts,
                )
                if cells == ref_row["cells"]:
                    resolved = base_assignments
                else:
                    resolved = merge_cells_with_parent_assignments(
                        cells,
                        dates,
                        scope.ward_id,
                        shift_by_code,
                        parent_assignments=base_assignments,
                        period_start=period["start_date"],
                        include_external_support=True,
                    )
        elif body.base_version > 0:
            base_row = load_version(conn, period_id, body.base_version)
            cells = base_row["cells"]
            shift_by_code = _shift_by_code(conn, scope.ward_id, include_archived=True)
            base_input_shifts = load_version_solve_input_shifts(conn, base_row)
            resolved = version_assignments(
                base_row,
                dates,
                scope.ward_id,
                shift_by_code,
                conn=conn,
                input_shifts=base_input_shifts,
            )
        else:
            raise ApiError(422, "ROSTER_PAYLOAD_REQUIRED", "必须提供班表格子或安排列表")
        if body.staff not in cells:
            raise ApiError(404, "STAFF_NOT_FOUND", "班表中没有这名人员")
        snap = build(conn, scope.ward_id, period)
        problem = validated(snap, "请先修正配置")
        return evaluate_cell_candidates(
            problem,
            cells_to_roster(cells, period["start_date"]),
            body.staff,
            body.date,
            assignments=resolved,
            service_scope=str(scope.ward_id),
            ward_id=scope.ward_id,
            conn=conn,
            unverified_historical_nights=snap.unverified_historical_nights,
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
        active_staff = load_staff(conn, scope.ward_id)
        staff_codes = {s["code"] for s in active_staff}
        staff_id_by_code = {str(s["code"]): s["id"] for s in active_staff}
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
                ward_id=scope.ward_id,
            )
            cells = body.cells
            ref_row = parent if parent is not None else published_row
            ref_input_shifts = (
                load_version_solve_input_shifts(conn, ref_row) if ref_row is not None else None
            )
            ref_parent_assignments = (
                version_assignments(
                    ref_row,
                    dates,
                    scope.ward_id,
                    shift_by_code,
                    conn=conn,
                    input_shifts=ref_input_shifts,
                )
                if ref_row is not None
                else None
            )
            assignments = merge_cells_with_parent_assignments(
                cells,
                dates,
                scope.ward_id,
                shift_by_code,
                parent_assignments=ref_parent_assignments,
                period_start=period["start_date"],
                staff_id_by_code=staff_id_by_code,
            )
            has_multi = False
        else:
            topology = ward_topology(conn, scope.ward_id)
            ward_depts = writable_ward_departments(conn, scope.principal)
            ref_row = parent if parent is not None else published_row
            ref_input_shifts = (
                load_version_solve_input_shifts(conn, ref_row) if ref_row is not None else None
            )
            ref_parent_assignments = (
                version_assignments(
                    ref_row,
                    dates,
                    scope.ward_id,
                    shift_by_code,
                    conn=conn,
                    input_shifts=ref_input_shifts,
                )
                if ref_row is not None
                else None
            )
            assignments = resolve_assignments(
                [a.model_dump(mode="python") for a in body.assignments],
                ward_id=scope.ward_id,
                dates=dates,
                staff_codes=staff_codes,
                shift_by_code=shift_by_code,
                principal=scope.principal,
                topology=topology,
                ward_departments=ward_depts,
                parent_assignments=ref_parent_assignments,
                period_start=period["start_date"],
                preserve_unchanged_parent=(published_row is not None),
                parent_input_shifts=ref_input_shifts,
                staff_id_by_code=staff_id_by_code,
            )
            cells = project_primary_cells(assignments, dates, sorted(staff_codes))
            if body.cells is not None:
                _check_cells(body.cells, len(dates))
                if body.cells != cells:
                    raise ApiError(422, "ROSTER_PAYLOAD_CONFLICT", "班表格子与安排列表不一致")
            has_multi = has_non_primary_or_multi(assignments)

        check_float_out_edit_consistency(
            conn,
            ward_id=scope.ward_id,
            principal=scope.principal,
            parent_assignments=ref_parent_assignments,
            incoming_assignments=assignments,
            staff_id_by_code=staff_id_by_code,
        )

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
            conn=conn,
            unverified_historical_nights=snap.unverified_historical_nights,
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


@router.post("/wards/{ward_id}/periods/{period_id}/rosters/batch-edit")
def batch_edit_roster(
    request: Request,
    scope: WriteScope,
    period_id: uuid.UUID,
    body: BatchEditRequest,
    db: Annotated[Database, Depends(database)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    """Batch primary-slot fill/clear with 3 conflict strategies and lock protection (S34 T1)."""

    def _run(conn: Conn, *, write: bool) -> tuple[int, dict[str, Any]]:
        if write:
            lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=write)
        ensure_planned(period)
        if period["published_version"] is not None:
            raise ApiError(
                409,
                "PERIOD_PUBLISHED",
                "已发布周期禁止批量修改",
                "已发布班次受强保护，如需修改请走缺岗修复、换班或单格显式解锁流程",
            )
        if period["roster_version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "当前班表已被修改，请刷新后重试",
                current_version=period["roster_version"],
            )
        parent = (
            load_version(conn, period_id, body.expected_version)
            if body.expected_version > 0
            else None
        )
        dates = period_dates(period["start_date"], period["end_date"])
        staff_codes = {s["code"] for s in load_staff(conn, scope.ward_id)}
        shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}

        if body.action == "fill":
            if not body.shift_code or body.shift_code not in shift_by_code:
                raise ApiError(
                    422,
                    "SHIFT_INVALID",
                    "班次代码无效或已归档",
                    errors=[{"path": "shift_code", "message": "请选择病区在用班种"}],
                )
        elif body.shift_code is not None:
            raise ApiError(
                422,
                "SHIFT_INVALID",
                "批量清除操作不应传入班次代码",
                errors=[{"path": "shift_code", "message": "action=clear 时 shift_code 必须为空"}],
            )

        valid_staff = staff_codes | (set(parent["cells"].keys()) if parent is not None else set())
        bad_cells: list[dict[str, str]] = []
        targets: list[tuple[str, date]] = []
        for c in body.cells:
            if c.staff not in valid_staff or not dates[0] <= c.date <= dates[-1]:
                bad_cells.append({"path": "cells", "message": f"{c.staff} {c.date}"})
            else:
                targets.append((c.staff, c.date))
        if bad_cells:
            raise ApiError(
                422,
                "CELLS_INVALID",
                "目标格子包含无效人员或超出周期范围的日期",
                errors=bad_cells[:20],
            )

        res = compute_batch_edit(
            parent=parent,
            ward_id=scope.ward_id,
            dates=dates,
            staff_codes=staff_codes,
            shift_by_code=shift_by_code,
            action=body.action,
            shift_code=body.shift_code,
            strategy=body.strategy,
            targets=targets,
        )

        summary_base: dict[str, Any] = {
            "dry_run": body.dry_run,
            "applied_count": res.applied_count,
            "skipped_locked_count": len(res.skipped_locked),
            "skipped_filled_count": res.skipped_filled_count,
            "unchanged_count": res.unchanged_count,
            "skipped_locked": res.skipped_locked,
        }
        if body.dry_run:
            return 200, summary_base | {"no_op": res.applied_count == 0, "version": None}
        if res.applied_count == 0:
            return 200, summary_base | {"no_op": True, "version": None}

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
            cells_to_roster(res.cells, period["start_date"]),
            assignments=res.assignments,
            ward_id=scope.ward_id,
            conn=conn,
            unverified_historical_nights=snap.unverified_historical_nights,
        )
        sources = cell_sources(
            res.cells,
            parent["cells"] if parent else None,
            parent["cell_sources"] if parent else {},
            dates,
        )
        dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
        version = insert_version(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            source="manual",
            cells=res.cells,
            input_row=input_row,
            hard_violations=checked["hard_violations"],
            parent_version=body.expected_version or None,
            cell_sources=sources,
            locks=parent["locks"] if parent is not None else [],
            created_by=scope.principal.user_id,
            note=body.note,
            change_authorization=None,
            assignments=res.assignments,
            has_multi_assignments=res.has_multi_assignments,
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
            "roster.batch_edit",
            "roster_version",
            f"{period_id}:{version}",
            {
                "action": body.action,
                "shift_code": body.shift_code,
                "strategy": body.strategy,
                "applied_count": res.applied_count,
                "skipped_locked_count": len(res.skipped_locked),
                "skipped_filled_count": res.skipped_filled_count,
                "hard_violations": checked["hard_violations"],
            },
        )
        return 201, summary_base | {
            "no_op": False,
            "version": version,
            "hard_violations": checked["hard_violations"],
            "publishable": checked["hard_violations"] == 0,
        }

    if body.dry_run:
        with db.tx_for_scope(scope) as conn:
            status, payload = _run(conn, write=False)
        return JSONResponse(payload, status_code=status)

    key = require_key(idempotency_key)
    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        lambda conn: _run(conn, write=True),
    )


@router.post("/wards/{ward_id}/periods/{period_id}/rosters/copy-from-week")
def copy_from_week_roster(
    request: Request,
    scope: WriteScope,
    period_id: uuid.UUID,
    body: CopyFromWeekRequest,
    db: Annotated[Database, Depends(database)],
    idempotency_key: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    """Copy a same-length week roster with 3 conflict strategies and cross-month guard (S34 T1)."""
    src_ward_id = body.source_ward_id or scope.ward_id
    if src_ward_id != scope.ward_id:
        if src_ward_id not in scope.principal.read_ward_ids:
            raise ApiError(403, "WARD_FORBIDDEN", "没有源病区的访问权限")
        if scope.principal.role == "scheduler_specialist" and (
            scope.ward_id not in scope.principal.cross_ward_copy_ward_ids
            or src_ward_id not in scope.principal.cross_ward_copy_ward_ids
        ):
            raise ApiError(
                403,
                "CROSS_WARD_COPY_FORBIDDEN",
                "当前专员账号未授权在源病区与目标病区之间跨区复制",
            )

    def _authorize_copy(conn: Conn) -> None:
        if src_ward_id != scope.ward_id and scope.principal.role == "head_nurse":
            has_copy_grant = (
                scope.ward_id in scope.principal.cross_ward_copy_ward_ids
                and src_ward_id in scope.principal.cross_ward_copy_ward_ids
            )
            if not has_copy_grant:
                src_topo = ward_topology(conn, src_ward_id)
                dst_topo = ward_topology(conn, scope.ward_id)
                if (
                    src_topo.department_id is None
                    or src_topo.department_id != dst_topo.department_id
                ):
                    raise ApiError(
                        403,
                        "CROSS_WARD_COPY_FORBIDDEN",
                        "无权跨病区复制非同大科病区班表",
                    )

    def _run(conn: Conn, *, write: bool) -> tuple[int, dict[str, Any]]:
        if body.source_period_id == period_id:
            raise ApiError(
                422,
                "COPY_SAME_PERIOD",
                "不能从当前周期复制到自身",
                errors=[{"path": "source_period_id", "message": "请选择其他源周期"}],
            )

        if write:
            lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=write)
        ensure_planned(period)
        if period["published_version"] is not None:
            raise ApiError(
                409,
                "PERIOD_PUBLISHED",
                "已发布周期禁止跨周复制覆写",
                "已发布班次受强保护，如需修改请走缺岗修复、换班或单格显式解锁流程",
            )
        if period["roster_version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "当前班表已被修改，请刷新后重试",
                current_version=period["roster_version"],
            )

        src_period = load_period(conn, src_ward_id, body.source_period_id)
        src_ver = (
            body.source_version
            if body.source_version is not None
            else (
                src_period["published_version"]
                if src_period["published_version"] is not None
                else src_period["roster_version"]
            )
        )
        if not src_ver or src_ver <= 0:
            raise ApiError(409, "SOURCE_NO_ROSTER", "源周期暂无可复制的班表版本")
        src_row = load_version(conn, body.source_period_id, src_ver)

        src_dates = period_dates(src_period["start_date"], src_period["end_date"])
        dst_dates = period_dates(period["start_date"], period["end_date"])
        if len(src_dates) != len(dst_dates) or len(dst_dates) > 14:
            raise ApiError(
                422,
                "COPY_PERIOD_LENGTH_MISMATCH",
                "源周期与目标周期天数不一致，无法按天对齐复制",
                errors=[
                    {
                        "path": "source_period_id",
                        "message": f"源周期 {len(src_dates)} 天，目标周期 {len(dst_dates)} 天",
                    }
                ],
            )

        source_months = sorted({d.strftime("%Y-%m") for d in src_dates})
        target_months = sorted({d.strftime("%Y-%m") for d in dst_dates})
        cross_month = source_months != target_months
        if not body.dry_run and cross_month and not body.allow_cross_month:
            raise ApiError(
                422,
                "CROSS_MONTH_COPY_CONFIRM_REQUIRED",
                "跨自然月复制需要显式确认",
                "源周与目标周跨越不同自然月，请确认后再执行复制",
                errors=[
                    {
                        "path": "allow_cross_month",
                        "message": (
                            f"源月份 {', '.join(source_months)} -> "
                            f"目标月份 {', '.join(target_months)}"
                        ),
                    }
                ],
                details={"source_months": source_months, "target_months": target_months},
            )

        parent = (
            load_version(conn, period_id, body.expected_version)
            if body.expected_version > 0
            else None
        )
        staff_codes = {s["code"] for s in load_staff(conn, scope.ward_id)}
        shift_by_code = {s["code"]: s for s in load_shift_types(conn, scope.ward_id)}
        target_topology = ward_topology(conn, scope.ward_id)
        ward_depts = writable_ward_departments(conn, scope.principal)

        res = compute_copy_from_week(
            source_row=src_row,
            source_ward_id=src_ward_id,
            source_dates=src_dates,
            target_parent=parent,
            target_ward_id=scope.ward_id,
            target_dates=dst_dates,
            target_staff_codes=staff_codes,
            target_shift_by_code=shift_by_code,
            strategy=body.strategy,
            include_oncall=body.include_oncall,
            principal=scope.principal,
            target_topology=target_topology,
            writable_ward_depts=ward_depts,
        )

        summary_base: dict[str, Any] = {
            "dry_run": body.dry_run,
            "previous_version": body.expected_version,
            "source_period_id": str(body.source_period_id),
            "source_ward_id": str(src_ward_id),
            "source_version": src_ver,
            "cross_month": cross_month,
            "source_months": source_months,
            "target_months": target_months,
            "affected_count": res.applied_count,
            "applied_count": res.applied_count,
            "skipped_locked_count": len(res.skipped_locked),
            "skipped_filled_count": res.skipped_filled_count,
            "skipped_unmatched_staff_count": res.skipped_unmatched_staff_count,
            "skipped_unknown_shift_count": res.skipped_unknown_shift_count,
            "skipped_forbidden_scope_count": res.skipped_forbidden_scope_count,
            "unchanged_count": res.unchanged_count,
            "skipped_locked": res.skipped_locked,
        }
        if body.dry_run:
            return 200, summary_base | {"no_op": res.applied_count == 0, "version": None}
        if res.applied_count == 0:
            return 200, summary_base | {"no_op": True, "version": None}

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
            cells_to_roster(res.cells, period["start_date"]),
            assignments=res.assignments,
            ward_id=scope.ward_id,
            conn=conn,
            unverified_historical_nights=snap.unverified_historical_nights,
        )
        sources = cell_sources(
            res.cells,
            parent["cells"] if parent else None,
            parent["cell_sources"] if parent else {},
            dst_dates,
        )
        dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
        version = insert_version(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            source="manual",
            cells=res.cells,
            input_row=input_row,
            hard_violations=checked["hard_violations"],
            parent_version=body.expected_version or None,
            cell_sources=sources,
            locks=parent["locks"] if parent is not None else [],
            created_by=scope.principal.user_id,
            note=body.note,
            change_authorization=None,
            assignments=res.assignments,
            has_multi_assignments=res.has_multi_assignments,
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
            "roster.copy_from_week",
            "roster_version",
            f"{period_id}:{version}",
            {
                "source_period_id": str(body.source_period_id),
                "source_ward_id": str(src_ward_id),
                "source_version": src_ver,
                "strategy": body.strategy,
                "cross_month": cross_month,
                "include_oncall": body.include_oncall,
                "applied_count": res.applied_count,
                "skipped_locked_count": len(res.skipped_locked),
                "skipped_forbidden_scope_count": res.skipped_forbidden_scope_count,
                "hard_violations": checked["hard_violations"],
            },
        )
        return 201, summary_base | {
            "no_op": False,
            "version": version,
            "hard_violations": checked["hard_violations"],
            "publishable": checked["hard_violations"] == 0,
        }

    if body.dry_run:
        with db.tx_for_scope(scope) as conn:
            _authorize_copy(conn)
            status, payload = _run(conn, write=False)
        return JSONResponse(payload, status_code=status)

    key = require_key(idempotency_key)
    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        lambda conn: _run(conn, write=True),
        authorize=_authorize_copy,
    )


@router.get("/wards/{ward_id}/rosters/monthly")
def get_monthly_roster(
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    month: Annotated[str, Query(min_length=1, max_length=16)],
) -> dict[str, Any]:
    """Read-only natural-month aggregated roster and server-side summary (S34 T2 / AC-02)."""
    with db.tx_for_scope(scope) as conn:
        data = build_monthly_roster(conn, scope.ward_id, month, is_nurse=scope.principal.is_nurse)
    return {k: v for k, v in data.items() if not k.startswith("_")}


@router.get("/wards/{ward_id}/rosters/monthly/export.xlsx")
def export_monthly_roster(
    request: Request,
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    month: Annotated[str, Query(min_length=1, max_length=16)],
) -> Response:
    """Monthly Excel export reusing the exact same server-side monthly aggregation (S34 T2)."""
    with db.tx_for_scope(scope) as conn:
        data = build_monthly_roster(conn, scope.ward_id, month, is_nurse=scope.principal.is_nurse)
        if scope.principal.is_nurse and not data["periods"]:
            raise ApiError(403, "ROSTER_NOT_PUBLISHED", "该月份暂无已发布班表可导出")
        content, draft = export_monthly_workbook(data, is_nurse=scope.principal.is_nurse)
        audit.record(
            conn,
            request,
            scope,
            "roster.monthly_export",
            "ward",
            str(scope.ward_id),
            {"month": month, "draft": draft},
        )
    suffix = "-草案" if draft else ""
    filename = quote(f"{data['ward_name']}-{month}-月度排班{suffix}.xlsx")
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + filename,
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )
