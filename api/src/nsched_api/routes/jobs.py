"""Solve job endpoints (S07 AC-07, AC-09, AC-11)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ManagerReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.publishing import changes_between
from nsched_api.domain.rosters import load_version
from nsched_api.domain.wards import lock_config
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.jobs import JOB_COLUMNS, create_job, job_out, load_job, load_result
from nsched_api.routes.periods import load_period

router = APIRouter(tags=["solve-jobs"])


class RotationMatrixConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pattern: list[str] = Field(min_length=2, max_length=7)
    group_mode: Literal["together", "stagger", "none"] = "none"


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time_limit_s: int | None = Field(default=None, ge=5, le=300)
    rotation_matrix: RotationMatrixConfig | None = None


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


def result_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


@router.post("/wards/{ward_id}/periods/{period_id}/solve-jobs", status_code=202)
def start_job(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    period_id: uuid.UUID,
    body: JobCreate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        row = create_job(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period=period,
            user_id=scope.principal.user_id,
            requested_time_limit=body.time_limit_s,
            rotation_matrix=(
                body.rotation_matrix.model_dump(mode="python")
                if body.rotation_matrix is not None
                else None
            ),
        )
        audit.record(conn, request, scope, "solve_job.create", "solve_job", str(row["id"]))
        return 202, job_out(row, None)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/solve-jobs")
def list_jobs(
    scope: ManagerReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        rows = conn.execute(
            f"SELECT {JOB_COLUMNS} FROM solve_job WHERE period_id = %s "
            "ORDER BY created_at DESC LIMIT 20",
            (period_id,),
        ).fetchall()
        return [job_out(r, result_out(load_result(conn, r["id"]))) for r in rows]


@router.get("/wards/{ward_id}/solve-jobs/{job_id}")
def get_job(
    scope: ManagerReadScope, job_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        row = load_job(conn, scope.ward_id, job_id)
        result = load_result(conn, job_id)
        out = job_out(row, result_out(result))
        out["diff"] = None
        if row["kind"] == "repair" and result and result["roster_version"]:
            period = conn.execute(
                "SELECT start_date FROM schedule_period WHERE id = %s", (row["period_id"],)
            ).fetchone()
            assert period is not None
            base = row["repair"]["base_version"]
            before = load_version(conn, row["period_id"], base)["cells"]
            after = load_version(conn, row["period_id"], result["roster_version"])["cells"]
            changes = changes_between(period["start_date"], before, after)
            out["diff"] = {
                "from": base,
                "to": result["roster_version"],
                "changed_cells": len(changes),
                "changed_people": len({c["staff"] for c in changes}),
                "changes": changes,
            }
        return out


@router.get("/wards/{ward_id}/solve-jobs/{job_id}/input")
def get_input(
    scope: ManagerReadScope, job_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """The exact engine input of a job: codes only, never names (AC-04)."""
    with db.tx_for_scope(scope) as conn:
        row = load_job(conn, scope.ward_id, job_id)
        snap = conn.execute(
            "SELECT problem, fingerprint, rule_set_version, config_version, requests_version, "
            "created_at FROM solve_input WHERE id = %s",
            (row["input_id"],),
        ).fetchone()
    assert snap is not None
    return dict(snap) | {"created_at": snap["created_at"].isoformat()}


@router.post("/wards/{ward_id}/solve-jobs/{job_id}/cancel")
def cancel_job(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    job_id: uuid.UUID,
    body: Empty,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        row = conn.execute(
            f"SELECT {JOB_COLUMNS} FROM solve_job WHERE id = %s AND ward_id = %s FOR UPDATE",
            (job_id, scope.ward_id),
        ).fetchone()
        if row is None:
            raise ApiError(404, "JOB_NOT_FOUND", "没有找到这个生成任务")
        if row["status"] == "queued":
            conn.execute(
                "UPDATE solve_job SET status = 'cancelled', finished_at = now() WHERE id = %s",
                (job_id,),
            )
            conn.execute(
                "DELETE FROM solve_period_lock WHERE owner_kind = 'single' AND owner_job_id = %s",
                (job_id,),
            )
        elif row["status"] == "running":
            conn.execute("UPDATE solve_job SET cancel_requested = true WHERE id = %s", (job_id,))
        else:
            raise ApiError(409, "JOB_FINISHED", "这个生成任务已经结束，不能取消")
        audit.record(conn, request, scope, "solve_job.cancel", "solve_job", str(job_id))
        return 200, job_out(load_job(conn, scope.ward_id, job_id), None)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
