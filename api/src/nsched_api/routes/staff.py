"""Staff (S03 AC-13, AC-15, AC-16)."""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from nsched_api import audit
from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.config import STAFF_COLUMNS, load_staff
from nsched_api.domain.rules import ensure_rules_still_valid
from nsched_api.domain.wards import bump_config_version, lock_config, site_codes
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7

router = APIRouter(tags=["staff"])

Code = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
Tag = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^\S+$")]
Pool = Literal["rotating", "fixed_admin", "fixed_night"]
MAX_PERIOD_MINUTES = 62 * 24 * 60


class LongAbsence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: date
    end: date
    category: Literal["leave", "training", "other"] = "other"

    @model_validator(mode="after")
    def _ordered(self) -> LongAbsence:
        if self.end < self.start:
            raise ValueError("end is before start")
        return self


class StaffFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_no: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=32)
    labels: list[Tag] = []
    pools: list[Pool] = ["rotating"]
    sites: list[Tag] = []
    employment_start: date | None = None
    employment_end: date | None = None
    target_minutes: int | None = Field(default=None, ge=0, le=MAX_PERIOD_MINUTES)
    long_absences: list[LongAbsence] = []


class StaffCreate(StaffFields):
    code: Code | None = None


class StaffPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    employee_no: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=32)
    labels: list[Tag] | None = None
    pools: list[Pool] | None = None
    sites: list[Tag] | None = None
    employment_start: date | None = None
    employment_end: date | None = None
    target_minutes: int | None = Field(default=None, ge=0, le=MAX_PERIOD_MINUTES)
    long_absences: list[LongAbsence] | None = None


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int


def staff_out(row: dict) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "code": row["code"],
        "employee_no": row["employee_no"],
        "name": row["name"],
        "labels": sorted(row["labels"]),
        "pools": sorted(row["pools"]),
        "sites": sorted(row["sites"]),
        "employment_start": row["employment_start"].isoformat()
        if row["employment_start"]
        else None,
        "employment_end": row["employment_end"].isoformat() if row["employment_end"] else None,
        "target_minutes": row["target_minutes"],
        "long_absences": row["long_absences"],
        "version": row["version"],
        "archived": row["archived_at"] is not None,
    }


def next_code(conn: Conn, ward_id: uuid.UUID) -> str:
    rows = conn.execute("SELECT code FROM staff WHERE ward_id = %s", (ward_id,)).fetchall()
    numbers = [int(m.group(1)) for r in rows if (m := re.fullmatch(r"S(\d+)", r["code"]))]
    return f"S{max(numbers, default=0) + 1:03d}"


def check_fields(conn: Conn, ward_id: uuid.UUID, values: dict[str, Any]) -> None:
    errors = []
    unknown = sorted(set(values.get("sites") or ()) - site_codes(conn, ward_id))
    if unknown:
        errors.append({"path": "sites", "message": f"科室没有这些院区：{', '.join(unknown)}"})
    start, end = values.get("employment_start"), values.get("employment_end")
    if start and end and end < start:
        errors.append({"path": "employment_end", "message": "在册结束日期早于开始日期"})
    if errors:
        raise ApiError(422, "VALIDATION_FAILED", "请求内容不符合要求", "请检查标出的字段", errors)


def _db_values(values: dict[str, Any]) -> dict[str, Any]:
    out = dict(values)
    if "long_absences" in out:
        out["long_absences"] = Jsonb(
            [LongAbsence.model_validate(a).model_dump(mode="json") for a in out["long_absences"]]
        )
    for key in ("labels", "pools", "sites"):
        if key in out and out[key] is not None:
            out[key] = sorted(set(out[key]))
    return out


def insert_staff(conn: Conn, scope_tenant: uuid.UUID, ward_id: uuid.UUID, values: dict) -> dict:
    values = _db_values(values)
    columns = ["id", "tenant_id", "ward_id", *values]
    params = [uuid7(), scope_tenant, ward_id, *values.values()]
    row = conn.execute(
        trusted(
            f"INSERT INTO staff ({', '.join(columns)}) "
            f"VALUES ({', '.join(['%s'] * len(columns))}) RETURNING {STAFF_COLUMNS}"
        ),
        params,
    ).fetchone()
    assert row is not None
    return row


def update_staff(
    conn: Conn, ward_id: uuid.UUID, staff_id: uuid.UUID, expected: int, values: dict
) -> dict:
    values = _db_values(values)
    assignments = "".join(f"{k} = %s, " for k in values)
    row = conn.execute(
        trusted(
            f"UPDATE staff SET {assignments}version = version + 1, updated_at = now() "
            f"WHERE id = %s AND ward_id = %s AND version = %s AND archived_at IS NULL "
            f"RETURNING {STAFF_COLUMNS}"
        ),
        [*values.values(), staff_id, ward_id, expected],
    ).fetchone()
    if row is None:
        current = conn.execute(
            "SELECT version, archived_at FROM staff WHERE id = %s AND ward_id = %s",
            (staff_id, ward_id),
        ).fetchone()
        if current is None or current["archived_at"] is not None:
            raise ApiError(404, "STAFF_NOT_FOUND", "没有找到这名人员")
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该人员信息已被他人修改，请刷新后重试",
            current_version=current["version"],
        )
    return row


@router.get("/wards/{ward_id}/staff")
def list_staff(
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    include_archived: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    with db.tx(scope.tenant_id) as conn:
        return [staff_out(r) for r in load_staff(conn, scope.ward_id, include_archived)]


@router.get("/wards/{ward_id}/staff/{staff_id}")
def get_staff(
    scope: ReadScope, staff_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    with db.tx(scope.tenant_id) as conn:
        row = conn.execute(
            f"SELECT {STAFF_COLUMNS} FROM staff WHERE id = %s AND ward_id = %s",
            (staff_id, scope.ward_id),
        ).fetchone()
    if row is None:
        raise ApiError(404, "STAFF_NOT_FOUND", "没有找到这名人员")
    return staff_out(row)


@router.post("/wards/{ward_id}/staff", status_code=201)
def create_staff(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: StaffCreate
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        values = body.model_dump(exclude={"code"})
        check_fields(conn, scope.ward_id, values)
        values["code"] = body.code or next_code(conn, scope.ward_id)
        row = insert_staff(conn, scope.tenant_id, scope.ward_id, values)
        bump_config_version(conn, scope.ward_id)
        audit.record(
            conn, request, scope, "staff.create", "staff", str(row["id"]), {"code": row["code"]}
        )
        return 201, staff_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.patch("/wards/{ward_id}/staff/{staff_id}")
def patch_staff(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    staff_id: uuid.UUID,
    body: StaffPatch,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        values = body.model_dump(exclude={"expected_version"}, exclude_unset=True)
        nullable = {"employment_start", "employment_end", "target_minutes"}
        for field, value in list(values.items()):
            if value is None and field not in nullable:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "请求内容不符合要求",
                    errors=[{"path": field, "message": "不能为空"}],
                )
        current = conn.execute(
            "SELECT employment_start, employment_end FROM staff WHERE id = %s AND ward_id = %s",
            (staff_id, scope.ward_id),
        ).fetchone()
        check_fields(conn, scope.ward_id, (current or {}) | values)
        row = update_staff(conn, scope.ward_id, staff_id, body.expected_version, values)
        ensure_rules_still_valid(conn, scope.ward_id)
        bump_config_version(conn, scope.ward_id)
        audit.record(
            conn, request, scope, "staff.update", "staff", str(staff_id), {"fields": sorted(values)}
        )
        return 200, staff_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/staff/{staff_id}/archive")
def archive_staff(
    request: Request, scope: WriteScope, key: IdempotencyKey, staff_id: uuid.UUID, body: Expected
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        row = update_staff(conn, scope.ward_id, staff_id, body.expected_version, {})
        row = conn.execute(
            f"UPDATE staff SET archived_at = now() WHERE id = %s RETURNING {STAFF_COLUMNS}",
            (staff_id,),
        ).fetchone()
        assert row is not None
        ensure_rules_still_valid(conn, scope.ward_id)
        bump_config_version(conn, scope.ward_id)
        audit.record(conn, request, scope, "staff.archive", "staff", str(staff_id))
        return 200, staff_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
