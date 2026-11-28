"""Department joint solve & cross-ward support endpoints (S32 AC-04, AC-05)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from nsched_api import audit
from nsched_api.auth import (
    DepartmentJointReadScope,
    DepartmentJointWriteScope,
    ManagerReadScope,
    WardScope,
    database,
)
from nsched_api.db import Conn, Database
from nsched_api.domain.joint_jobs import (
    cancel_joint_job,
    create_fortnight_joint_job,
    create_joint_job,
    joint_job_out,
    list_joint_jobs,
    load_joint_job,
)
from nsched_api.domain.preflight import (
    run_fortnight_joint_preflight,
    run_joint_preflight,
    run_single_preflight,
)
from nsched_api.domain.wards import bump_config_version
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7

router = APIRouter(tags=["joint-solve"])


class SupportWardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_id: uuid.UUID
    home_ward_id: uuid.UUID
    support_ward_id: uuid.UUID


class WardPeriodRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    period_id: uuid.UUID


class WardFortnightPeriodRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    week1_period_id: uuid.UUID
    week2_period_id: uuid.UUID


class JointSolveCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    split_mode: Literal["single_period", "fortnight_split"] = "single_period"
    ward_periods: list[WardPeriodRef] | None = Field(default=None, min_length=2, max_length=20)
    fortnight_wards: list[WardFortnightPeriodRef] | None = Field(
        default=None, min_length=2, max_length=20
    )
    department_load_balance_enabled: bool = True
    max_spread: int = Field(default=0, ge=0, le=500)
    time_limit_s: int | None = Field(default=None, ge=5, le=300)

    @model_validator(mode="after")
    def _check_mode_payload(self) -> JointSolveCreate:
        if self.split_mode == "single_period":
            if not self.ward_periods or self.fortnight_wards is not None:
                raise ValueError("single_period 仅接受 ward_periods")
        elif not self.fortnight_wards or self.ward_periods is not None:
            raise ValueError("fortnight_split 仅接受 fortnight_wards")
        return self


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SinglePreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JointPreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    split_mode: Literal["single_period", "fortnight_split"] = "single_period"
    ward_periods: list[WardPeriodRef] | None = Field(default=None, min_length=2, max_length=20)
    fortnight_wards: list[WardFortnightPeriodRef] | None = Field(
        default=None, min_length=2, max_length=20
    )
    department_load_balance_enabled: bool = True

    @model_validator(mode="after")
    def _check_mode_payload(self) -> JointPreflightRequest:
        if self.split_mode == "single_period":
            if not self.ward_periods or self.fortnight_wards is not None:
                raise ValueError("single_period 仅接受 ward_periods")
        elif not self.fortnight_wards or self.ward_periods is not None:
            raise ValueError("fortnight_split 仅接受 fortnight_wards")
        return self


def _support_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "department_id": str(row["department_id"]),
        "staff_id": str(row["staff_id"]),
        "staff_code": row.get("staff_code"),
        "staff_name": row.get("staff_name"),
        "home_ward_id": str(row["home_ward_id"]),
        "support_ward_id": str(row["support_ward_id"]),
        "created_at": row["created_at"].isoformat(),
        "revoked_at": row["revoked_at"].isoformat() if row["revoked_at"] else None,
    }


@router.get("/departments/{department_id}/support-wards")
def list_support_wards(
    scope: DepartmentJointReadScope,
    db: Annotated[Database, Depends(database)],
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            """
            SELECT sw.id, sw.department_id, sw.staff_id, sw.home_ward_id, sw.support_ward_id,
                   sw.created_at, sw.revoked_at, s.code AS staff_code, s.name AS staff_name
              FROM staff_support_ward sw
              JOIN staff s ON s.id = sw.staff_id
             WHERE sw.department_id = %s AND sw.revoked_at IS NULL
             ORDER BY sw.created_at DESC
            """,
            (scope.department_id,),
        ).fetchall()
    return [_support_out(r) for r in rows]


@router.post("/departments/{department_id}/support-wards", status_code=201)
def grant_support_ward(
    request: Request,
    scope: DepartmentJointWriteScope,
    key: IdempotencyKey,
    body: SupportWardCreate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        if body.home_ward_id == body.support_ward_id:
            raise ApiError(422, "SUPPORT_WARD_INVALID", "支援病区不能与所属病区相同")
        wards = conn.execute(
            "SELECT id, department_id FROM ward WHERE id = ANY(%s)",
            ([body.home_ward_id, body.support_ward_id],),
        ).fetchall()
        wmap = {w["id"]: w["department_id"] for w in wards}
        if (
            wmap.get(body.home_ward_id) != scope.department_id
            or wmap.get(body.support_ward_id) != scope.department_id
        ):
            raise ApiError(403, "WARD_FORBIDDEN", "所属病区与支援病区必须均属于当前大科")
        staff = conn.execute(
            "SELECT id, code, name FROM staff "
            "WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
            (body.staff_id, body.home_ward_id),
        ).fetchone()
        if staff is None:
            raise ApiError(404, "STAFF_NOT_FOUND", "没有在所属病区找到该在册人员")

        grant_id = uuid7()
        row = conn.execute(
            """
            INSERT INTO staff_support_ward (
                id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, department_id, staff_id, home_ward_id, support_ward_id,
                      created_at, revoked_at
            """,
            (
                grant_id,
                scope.tenant_id,
                scope.department_id,
                body.staff_id,
                body.home_ward_id,
                body.support_ward_id,
                scope.principal.user_id,
            ),
        ).fetchone()
        assert row is not None
        for wid in sorted({body.home_ward_id, body.support_ward_id}):
            bump_config_version(conn, wid)
        anchor = WardScope(scope.principal, body.home_ward_id)
        audit.record(
            conn,
            request,
            anchor,
            "staff_support_ward.grant",
            "staff_support_ward",
            str(grant_id),
            {
                "department_id": str(scope.department_id),
                "staff_id": str(body.staff_id),
                "home_ward_id": str(body.home_ward_id),
                "support_ward_id": str(body.support_ward_id),
            },
        )
        out = _support_out(row | {"staff_code": staff["code"], "staff_name": staff["name"]})
        return 201, out

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.delete("/departments/{department_id}/support-wards/{grant_id}")
def revoke_support_ward(
    request: Request,
    scope: DepartmentJointWriteScope,
    key: IdempotencyKey,
    grant_id: uuid.UUID,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        row = conn.execute(
            """
            UPDATE staff_support_ward
               SET revoked_at = now()
             WHERE id = %s AND department_id = %s AND revoked_at IS NULL
            RETURNING id, department_id, staff_id, home_ward_id, support_ward_id,
                      created_at, revoked_at
            """,
            (grant_id, scope.department_id),
        ).fetchone()
        if row is None:
            raise ApiError(404, "SUPPORT_WARD_NOT_FOUND", "没有找到有效的跨区支援授权")
        for wid in sorted({row["home_ward_id"], row["support_ward_id"]}):
            bump_config_version(conn, wid)
        anchor = WardScope(scope.principal, row["home_ward_id"])
        audit.record(
            conn,
            request,
            anchor,
            "staff_support_ward.revoke",
            "staff_support_ward",
            str(grant_id),
            {
                "department_id": str(scope.department_id),
                "staff_id": str(row["staff_id"]),
                "home_ward_id": str(row["home_ward_id"]),
                "support_ward_id": str(row["support_ward_id"]),
            },
        )
        return 200, _support_out(row)

    return run_write(request, scope, key, {"grant_id": str(grant_id)}, operation)


@router.post("/departments/{department_id}/joint-solve-jobs", status_code=202)
def start_joint_job(
    request: Request,
    scope: DepartmentJointWriteScope,
    key: IdempotencyKey,
    body: JointSolveCreate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        if body.split_mode == "fortnight_split":
            assert body.fortnight_wards is not None
            triples = [
                (fw.ward_id, fw.week1_period_id, fw.week2_period_id) for fw in body.fortnight_wards
            ]
            job_row, ward_rows, anchor_ward_id = create_fortnight_joint_job(
                conn,
                tenant_id=scope.tenant_id,
                department_id=scope.department_id,
                fortnight_wards=triples,
                user_id=scope.principal.user_id,
                requested_time_limit=body.time_limit_s,
                department_load_balance_enabled=body.department_load_balance_enabled,
                max_spread=body.max_spread,
            )
        else:
            assert body.ward_periods is not None
            pairs = [(wp.ward_id, wp.period_id) for wp in body.ward_periods]
            job_row, ward_rows, anchor_ward_id = create_joint_job(
                conn,
                tenant_id=scope.tenant_id,
                department_id=scope.department_id,
                ward_period_pairs=pairs,
                user_id=scope.principal.user_id,
                requested_time_limit=body.time_limit_s,
                department_load_balance_enabled=body.department_load_balance_enabled,
                max_spread=body.max_spread,
            )
        anchor = WardScope(scope.principal, anchor_ward_id)
        audit.record(
            conn,
            request,
            anchor,
            "joint_solve_job.create",
            "joint_solve_job",
            str(job_row["id"]),
            {
                "department_id": str(scope.department_id),
                "split_mode": body.split_mode,
                "ward_ids": [str(w["ward_id"]) for w in ward_rows],
                "period_ids": [str(w["period_id"]) for w in ward_rows],
            },
        )
        return 202, joint_job_out(job_row, ward_rows)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/departments/{department_id}/joint-solve-jobs")
def list_dept_joint_jobs(
    scope: DepartmentJointReadScope,
    db: Annotated[Database, Depends(database)],
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        return list_joint_jobs(conn, scope.department_id)


@router.get("/departments/{department_id}/joint-solve-jobs/{job_id}")
def get_dept_joint_job(
    scope: DepartmentJointReadScope,
    job_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        row, wards = load_joint_job(conn, scope.department_id, job_id)
    return joint_job_out(row, wards)


@router.post("/departments/{department_id}/joint-solve-jobs/{job_id}/cancel")
def cancel_dept_joint_job(
    request: Request,
    scope: DepartmentJointWriteScope,
    key: IdempotencyKey,
    job_id: uuid.UUID,
    body: Empty,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        row, wards, anchor_ward_id = cancel_joint_job(conn, scope.department_id, job_id)
        anchor = WardScope(scope.principal, anchor_ward_id)
        audit.record(
            conn,
            request,
            anchor,
            "joint_solve_job.cancel",
            "joint_solve_job",
            str(job_id),
            {
                "department_id": str(scope.department_id),
                "ward_ids": [str(w["ward_id"]) for w in wards],
            },
        )
        return 200, joint_job_out(row, wards)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/periods/{period_id}/solve-preflight")
def single_solve_preflight(
    scope: ManagerReadScope,
    period_id: uuid.UUID,
    _body: SinglePreflightRequest,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return run_single_preflight(conn, ward_id=scope.ward_id, period_id=period_id)


@router.post("/departments/{department_id}/joint-solve-preflight")
def joint_solve_preflight(
    scope: DepartmentJointReadScope,
    body: JointPreflightRequest,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        if body.split_mode == "fortnight_split":
            assert body.fortnight_wards is not None
            triples = [
                (fw.ward_id, fw.week1_period_id, fw.week2_period_id) for fw in body.fortnight_wards
            ]
            return run_fortnight_joint_preflight(
                conn,
                tenant_id=scope.tenant_id,
                department_id=scope.department_id,
                fortnight_wards=triples,
                department_load_balance_enabled=body.department_load_balance_enabled,
            )
        assert body.ward_periods is not None
        pairs = [(wp.ward_id, wp.period_id) for wp in body.ward_periods]
        return run_joint_preflight(
            conn,
            tenant_id=scope.tenant_id,
            department_id=scope.department_id,
            ward_period_pairs=pairs,
            department_load_balance_enabled=body.department_load_balance_enabled,
        )
