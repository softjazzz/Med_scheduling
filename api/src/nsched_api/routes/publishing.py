"""Publishing and changes after publication (S10)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import (
    ManagerReadScope,
    ReadScope,
    WriteScope,
    database,
    require_pc_channel,
)
from nsched_api.db import Conn, Database
from nsched_api.domain.changes import cover_candidates, swap_candidates, swap_problems
from nsched_api.domain.publishing import publish
from nsched_api.domain.rosters import (
    cells_to_roster,
    insert_version,
    load_version,
    move_head,
    period_dates,
)
from nsched_api.domain.snapshot import build
from nsched_api.domain.wards import lock_config
from nsched_api.domain.week_dependency import resolve_prev_week_dependency
from nsched_api.domain.workbench import validation
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7
from nsched_api.jobs import create_job, job_out, locked_cells, store_input, validated
from nsched_api.routes.periods import ensure_planned, load_period

router = APIRouter(tags=["publishing"])

REPAIR_RULE = {
    "id": "repair-stability",
    "template": "T12",
    "priority": "high",
    "weight": 100,
    "business_label": "缺岗修复：尽量少改动已发布的班表",
    "params": {"cell_weight": 10, "person_weight": 30},
}


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int  # the period's current roster version
    version: int | None = None  # defaults to the current version
    note: str | None = Field(default=None, max_length=200)


class Repair(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_id: uuid.UUID
    start_date: date
    end_date: date
    expected_version: int  # the published version
    time_limit_s: int | None = Field(default=None, ge=5, le=300)


class Swap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_a: str = Field(max_length=64)
    staff_b: str = Field(max_length=64)
    date: date
    expected_version: int  # the published version
    note: str | None = Field(default=None, max_length=200)


def _published(period: dict[str, Any], expected: int) -> int:
    published = period["published_version"]
    if published is None:
        raise ApiError(409, "PERIOD_NOT_PUBLISHED", "这个周期还没有发布", "请先发布班表")
    if expected != published:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "已发布的班表已经更新，请刷新后重试",
            current_version=published,
        )
    return published


def _base_roster(conn: Conn, period: dict[str, Any]) -> dict[str, Any]:
    version = period["published_version"] or period["roster_version"]
    if not version:
        raise ApiError(409, "NO_ROSTER", "这个周期还没有班表")
    return load_version(conn, period["id"], version)


def _in_period(period: dict[str, Any], *days: date) -> None:
    if any(not period["start_date"] <= d <= period["end_date"] for d in days):
        raise ApiError(422, "DATE_OUT_OF_PERIOD", "日期不在这个排班周期内")


def _require_publish_auth(request: Request, scope: WriteScope) -> None:
    require_pc_channel(request)
    if not scope.principal.can_publish_ward(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权发布班表")


@router.post("/wards/{ward_id}/periods/{period_id}/publish")
def publish_version(
    request: Request, scope: WriteScope, key: IdempotencyKey, period_id: uuid.UUID, body: Publish
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        version = body.version or period["roster_version"]
        if not version:
            raise ApiError(409, "NO_ROSTER", "这个周期还没有班表")
        return 200, publish(conn, request, scope, period, version, body.expected_version, body.note)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_publish_auth(request, scope),
    )


@router.get("/wards/{ward_id}/periods/{period_id}/publications")
def publications(
    scope: ReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        rows = conn.execute(
            """
            SELECT p.version, p.kind, p.previous_version, p.changes, p.notify, p.note,
                   p.published_at, u.display_name AS published_by
            FROM roster_publication p JOIN app_user u ON u.id = p.published_by
            WHERE p.period_id = %s ORDER BY p.published_at, p.id
            """,
            (period_id,),
        ).fetchall()
    return [
        dict(r)
        | {
            "published_at": r["published_at"].isoformat(),
            "changed_cells": len(r["changes"]),
            **({"note": None} if scope.principal.is_nurse else {}),
        }
        for r in rows
    ]


@router.post("/wards/{ward_id}/periods/{period_id}/repairs", status_code=202)
def start_repair(
    request: Request, scope: WriteScope, key: IdempotencyKey, period_id: uuid.UUID, body: Repair
) -> JSONResponse:
    """Record the absence as leave and start a minimal-change repair (S10 AC-07)."""

    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        published = _published(period, body.expected_version)
        if body.end_date < body.start_date:
            raise ApiError(422, "VALIDATION_FAILED", "结束日期早于开始日期")
        _in_period(period, body.start_date, body.end_date)
        staff = conn.execute(
            "SELECT code FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
            (body.staff_id, scope.ward_id),
        ).fetchone()
        if staff is None:
            raise ApiError(422, "VALIDATION_FAILED", "本科室没有这名在册人员")
        conn.execute(
            """
            INSERT INTO period_request (id, tenant_id, ward_id, period_id, staff_id, kind,
                                        start_date, end_date, created_by)
            VALUES (%s, %s, %s, %s, %s, 'leave', %s, %s, %s)
            """,
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                period_id,
                body.staff_id,
                body.start_date,
                body.end_date,
                scope.principal.user_id,
            ),
        )
        conn.execute(
            "UPDATE schedule_period SET requests_version = requests_version + 1 WHERE id = %s",
            (period_id,),
        )
        period = load_period(conn, scope.ward_id, period_id)
        base = load_version(conn, period_id, published)
        dates = period_dates(period["start_date"], period["end_date"])
        cells = [
            {"staff_id": s, "date": d.isoformat(), "shift_code": code}
            for s, row in sorted(base["cells"].items())
            for d, code in zip(dates, row, strict=False)
            if code
        ]
        fixed = [
            c | {"reason": "published"} for c in cells if c["date"] < body.start_date.isoformat()
        ]
        fixed += [f for f in locked_cells(conn, period) if f["date"] >= body.start_date.isoformat()]
        row = create_job(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period=period,
            user_id=scope.principal.user_id,
            requested_time_limit=body.time_limit_s,
            kind="repair",
            fixed=fixed,
            baseline=cells,
            extra_rules=[REPAIR_RULE],
            repair={
                "staff": staff["code"],
                "start_date": body.start_date.isoformat(),
                "end_date": body.end_date.isoformat(),
                "base_version": published,
            },
        )
        audit.record(
            conn,
            request,
            scope,
            "roster.repair",
            "solve_job",
            str(row["id"]),
            {
                "staff": staff["code"],
                "start": body.start_date.isoformat(),
                "end": body.end_date.isoformat(),
            },
        )
        return 202, job_out(row, None)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/cover-candidates")
def get_cover_candidates(
    scope: ManagerReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    day: Annotated[date, Query(alias="date")],
    shift_code: Annotated[str, Query(max_length=16)],
    absent: Annotated[str, Query(max_length=64)],
) -> dict[str, Any]:
    """Single-person cover recommendation (S10 AC-12)."""
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        _in_period(period, day)
        base = _base_roster(conn, period)
        problem = validated(build(conn, scope.ward_id, period), "请先修正配置")
    if absent not in base["cells"]:
        raise ApiError(404, "STAFF_NOT_FOUND", "班表中没有这名人员")
    if shift_code not in {s.code for s in problem.shift_types}:
        raise ApiError(422, "VALIDATION_FAILED", "没有这个班种")
    roster = cells_to_roster(base["cells"], period["start_date"])
    return cover_candidates(problem, roster, day, shift_code, absent) | {"version": base["version"]}


@router.get("/wards/{ward_id}/periods/{period_id}/swap-candidates")
def get_swap_candidates(
    scope: ManagerReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    staff: Annotated[str, Query(max_length=64)],
    day: Annotated[date, Query(alias="date")],
) -> dict[str, Any]:
    """Who can swap shifts with ``staff`` on ``date`` without breaking a hard rule (AC-13)."""
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        _in_period(period, day)
        base = _base_roster(conn, period)
        problem = validated(build(conn, scope.ward_id, period), "请先修正配置")
    if staff not in base["cells"]:
        raise ApiError(404, "STAFF_NOT_FOUND", "班表中没有这名人员")
    roster = cells_to_roster(base["cells"], period["start_date"])
    return swap_candidates(problem, roster, day, staff) | {"version": base["version"]}


@router.post("/wards/{ward_id}/periods/{period_id}/swaps")
def execute_swap(
    request: Request, scope: WriteScope, key: IdempotencyKey, period_id: uuid.UUID, body: Swap
) -> JSONResponse:
    """Head nurse executes an agreed swap: re-check, new version, publish (AC-14)."""

    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        published = _published(period, body.expected_version)
        if period["roster_version"] != published:
            raise ApiError(
                409,
                "UNPUBLISHED_CHANGES",
                "当前有未发布的修改",
                "请先发布或放弃未发布的修改，再执行换班",
            )
        _in_period(period, body.date)
        base = load_version(conn, period_id, published)
        cells = {s: list(row) for s, row in base["cells"].items()}
        if body.staff_a not in cells or body.staff_b not in cells or body.staff_a == body.staff_b:
            raise ApiError(422, "VALIDATION_FAILED", "换班的两个人必须是班表中的不同人员")
        snap = build(conn, scope.ward_id, period)
        problem = validated(snap, "请先修正配置")
        roster = cells_to_roster(cells, period["start_date"])
        problems = swap_problems(problem, roster, body.date, body.staff_a, body.staff_b)
        if problems:
            raise ApiError(
                422,
                "SWAP_NOT_ALLOWED",
                "这次换班会违反必须遵守的规则",
                "；".join(problems),
                [{"path": "swap", "message": p} for p in problems],
            )
        i = (body.date - period["start_date"]).days
        cells[body.staff_a][i], cells[body.staff_b][i] = (
            cells[body.staff_b][i],
            cells[body.staff_a][i],
        )
        input_row = store_input(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            snap=snap,
            detail="请先修正配置",
        )
        sources = {s: dict(d) for s, d in base["cell_sources"].items()}
        for s in (body.staff_a, body.staff_b):
            sources.setdefault(s, {})[body.date.isoformat()] = "swap"
        checked = validation(
            problem,
            cells_to_roster(cells, period["start_date"]),
            ward_id=scope.ward_id,
            conn=conn,
        )
        dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
        version = insert_version(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            source="swap",
            cells=cells,
            input_row=input_row,
            hard_violations=checked["hard_violations"],
            parent_version=published,
            cell_sources=sources,
            locks=base["locks"],
            created_by=scope.principal.user_id,
            note=body.note,
            change_authorization={
                "base_version": published,
                "cells": [
                    {"staff": staff, "date": body.date.isoformat()}
                    for staff in (body.staff_a, body.staff_b)
                ],
            },
            depends_on_period_id=dep.period_id if dep is not None else None,
            depends_on_version=dep.version if dep is not None else None,
            depends_on_published_version=dep.published_version if dep is not None else None,
            depends_on_fingerprint=dep.fingerprint if dep is not None else None,
        )
        assert move_head(conn, period_id, published, version)
        period = load_period(conn, scope.ward_id, period_id)
        return 200, publish(conn, request, scope, period, version, version, body.note)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_publish_auth(request, scope),
    )
