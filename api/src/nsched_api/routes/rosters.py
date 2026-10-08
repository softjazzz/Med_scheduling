"""Roster versions, quality report and explanations (S07 AC-15 .. AC-19)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from nsched_engine.problem.validate import ValidatedProblem, parse_problem
from pydantic import BaseModel, ConfigDict

from nsched_api import audit
from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.explain import explain
from nsched_api.domain.quality import quality_report
from nsched_api.domain.rosters import (
    cells_to_roster,
    is_stale,
    load_version,
    move_head,
    period_dates,
)
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.routes.periods import load_period

router = APIRouter(tags=["rosters"])


class Adopt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int  # the period's current roster version


def _ward(conn: Conn, ward_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        "SELECT rule_set_version, config_version FROM ward WHERE id = %s", (ward_id,)
    ).fetchone()
    assert row is not None
    return row


def version_summary(row: dict, ward: dict, period: dict) -> dict[str, Any]:
    return {
        "version": row["version"],
        "source": row["source"],
        "parent_version": row["parent_version"],
        "job_id": str(row["job_id"]) if row["job_id"] else None,
        "hard_violations": row["hard_violations"],
        "publishable": row["publishable"],
        "stale": is_stale(row, ward, period),
        "is_head": period["roster_version"] == row["version"],
        "rule_set_version": row["rule_set_version"],
        "note": row["note"],
        "created_at": row["created_at"].isoformat(),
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


@router.get("/wards/{ward_id}/periods/{period_id}/rosters")
def list_versions(
    scope: ReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx(scope.tenant_id) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        ward = _ward(conn, scope.ward_id)
        rows = conn.execute(
            "SELECT version, source, parent_version, job_id, hard_violations, publishable, "
            "rule_set_version, config_version, requests_version, note, created_at "
            "FROM roster_version WHERE period_id = %s ORDER BY version DESC",
            (period_id,),
        ).fetchall()
    return [version_summary(r, ward, period) for r in rows]


@router.get("/wards/{ward_id}/periods/{period_id}/rosters/{version}")
def get_version(
    scope: ReadScope,
    period_id: uuid.UUID,
    version: int,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx(scope.tenant_id) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        row = load_version(conn, period_id, version)
        ward = _ward(conn, scope.ward_id)
    dates = period_dates(period["start_date"], period["end_date"])
    return version_summary(row, ward, period) | {
        "dates": [d.isoformat() for d in dates],
        "cells": row["cells"],
        "cell_sources": row["cell_sources"],
        "locks": row["locks"],
    }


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
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        load_version(conn, period_id, version)
        if not move_head(conn, period_id, body.expected_version, version):
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "当前班表已被修改，请刷新后重试",
                current_version=period["roster_version"],
            )
        audit.record(
            conn, request, scope, "roster.adopt", "roster_version", f"{period_id}:{version}"
        )
        return 200, {"roster_version": version}

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/rosters/{version}/quality")
def get_quality(
    scope: ReadScope,
    period_id: uuid.UUID,
    version: int,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx(scope.tenant_id) as conn:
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
    with db.tx(scope.tenant_id) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        row = load_version(conn, period_id, version)
        problem = version_problem(conn, row)
    if not period["start_date"] <= day <= period["end_date"] or staff not in row["cells"]:
        raise ApiError(404, "CELL_NOT_FOUND", "班表中没有这个格子")
    roster = cells_to_roster(row["cells"], period["start_date"])
    source = row["cell_sources"].get(staff, {}).get(day.isoformat())
    if source is None:
        source = "auto" if row["source"] == "solve" else "manual"
    locked = any(
        lock.get("staff") == staff and lock.get("date") == day.isoformat() for lock in row["locks"]
    )
    return explain(problem, roster, staff, day) | {
        "source": "locked" if locked else source,
    }
