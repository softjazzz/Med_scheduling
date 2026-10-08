"""Solve job endpoints (S07 AC-07, AC-09, AC-11)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.jobs import JOB_COLUMNS, create_job, job_out, load_job, load_result
from nsched_api.routes.periods import load_period

router = APIRouter(tags=["solve-jobs"])


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time_limit_s: int | None = Field(default=None, ge=5, le=110)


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
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        row = create_job(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period=period,
            user_id=scope.principal.user_id,
            requested_time_limit=body.time_limit_s,
        )
        audit.record(conn, request, scope, "solve_job.create", "solve_job", str(row["id"]))
        return 202, job_out(row, None)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/solve-jobs")
def list_jobs(
    scope: ReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx(scope.tenant_id) as conn:
        load_period(conn, scope.ward_id, period_id)
        rows = conn.execute(
            f"SELECT {JOB_COLUMNS} FROM solve_job WHERE period_id = %s "
            "ORDER BY created_at DESC LIMIT 20",
            (period_id,),
        ).fetchall()
        return [job_out(r, result_out(load_result(conn, r["id"]))) for r in rows]


@router.get("/wards/{ward_id}/solve-jobs/{job_id}")
def get_job(
    scope: ReadScope, job_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    with db.tx(scope.tenant_id) as conn:
        row = load_job(conn, scope.ward_id, job_id)
        return job_out(row, result_out(load_result(conn, job_id)))


@router.get("/wards/{ward_id}/solve-jobs/{job_id}/input")
def get_input(
    scope: ReadScope, job_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """The exact engine input of a job: codes only, never names (AC-04)."""
    with db.tx(scope.tenant_id) as conn:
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
        row = load_job(conn, scope.ward_id, job_id)
        if row["status"] == "queued":
            conn.execute(
                "UPDATE solve_job SET status = 'cancelled', finished_at = now() WHERE id = %s",
                (job_id,),
            )
        elif row["status"] == "running":
            conn.execute("UPDATE solve_job SET cancel_requested = true WHERE id = %s", (job_id,))
        else:
            raise ApiError(409, "JOB_FINISHED", "这个生成任务已经结束，不能取消")
        audit.record(conn, request, scope, "solve_job.cancel", "solve_job", str(job_id))
        return 200, job_out(load_job(conn, scope.ward_id, job_id), None)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
