"""Staff single-record edit, three-tier projection, and pregnancy restrictions (S03, S27)."""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nsched_api import audit
from nsched_api.auth import Principal, ReadScope, WardScope, WriteScope, database, ward_reader
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.config import STAFF_COLUMNS, load_staff
from nsched_api.domain.pregnancy import (
    PREGNANCY_COLUMNS,
    active_summaries_by_staff,
    load_staff_pregnancy,
    pregnancy_out,
    pregnancy_summary,
    ward_today,
)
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
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


def _normalize_phone(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("手机号必须是字符串")
    trimmed = value.strip()
    if not trimmed:
        return None
    if not PHONE_RE.fullmatch(trimmed):
        raise ValueError("手机号格式不正确，请填写 11 位中国大陆手机号")
    return trimmed


def _normalize_job_title(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("职称必须是字符串")
    trimmed = value.strip()
    return trimmed or None


def _pregnancy_manager(scope: Annotated[WardScope, Depends(ward_reader)]) -> WardScope:
    if not scope.principal.can_manage_pregnancy(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "仅本病区护士长可管理孕哺限制")
    return scope


PregnancyManageScope = Annotated[WardScope, Depends(_pregnancy_manager)]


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
    phone: str | None = None
    job_title: str | None = Field(default=None, max_length=32)
    mentor_qualified: bool = False

    @field_validator("phone", mode="before")
    @classmethod
    def _check_phone(cls, value: Any) -> Any:
        return _normalize_phone(value)

    @field_validator("job_title", mode="before")
    @classmethod
    def _check_job_title(cls, value: Any) -> Any:
        return _normalize_job_title(value)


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
    phone: str | None = None
    job_title: str | None = Field(default=None, max_length=32)
    mentor_qualified: bool | None = None

    @field_validator("phone", mode="before")
    @classmethod
    def _check_phone(cls, value: Any) -> Any:
        return _normalize_phone(value)

    @field_validator("job_title", mode="before")
    @classmethod
    def _check_job_title(cls, value: Any) -> Any:
        return _normalize_job_title(value)


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int


class PregnancyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status_type: Literal["pregnancy", "lactation"]
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def _ordered(self) -> PregnancyCreate:
        if self.end_date < self.start_date:
            raise ValueError("结束日期不能早于开始日期")
        return self


class PregnancyTerminate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    note: str | None = Field(default=None, max_length=200)


def staff_out(
    row: dict[str, Any],
    *,
    viewer: Principal | None = None,
    ward_id: uuid.UUID | None = None,
    pregnancy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    is_self = viewer is not None and viewer.staff_id is not None and viewer.staff_id == row["id"]
    if viewer is not None and viewer.is_nurse:
        out: dict[str, Any] = {
            "id": str(row["id"]),
            "code": row["code"],
            "name": row["name"],
            "archived": row["archived_at"] is not None,
        }
        if is_self:
            out["phone"] = row["phone"]
            out["pregnancy_lactation"] = pregnancy
        return out
    out = {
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
        "job_title": row["job_title"],
        "mentor_qualified": bool(row["mentor_qualified"]),
        "version": row["version"],
        "archived": row["archived_at"] is not None,
    }
    can_see_pregnancy = (
        viewer is None
        or is_self
        or (
            viewer.can_view_pregnancy(ward_id, row["id"])
            if ward_id is not None
            else viewer.is_manager
        )
    )
    if viewer is None or viewer.is_manager or is_self:
        out["phone"] = row["phone"]
    if can_see_pregnancy:
        out["pregnancy_lactation"] = pregnancy
    return out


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
    with db.tx_for_scope(scope) as conn:
        rows = load_staff(conn, scope.ward_id, include_archived)
        can_read_ward_preg = (
            scope.principal.is_manager and scope.ward_id in scope.principal.pregnancy_read_ward_ids
        )
        summaries = (
            active_summaries_by_staff(conn, scope.ward_id)
            if can_read_ward_preg or scope.principal.staff_id is not None
            else {}
        )
    return [
        staff_out(
            r, viewer=scope.principal, ward_id=scope.ward_id, pregnancy=summaries.get(r["id"])
        )
        for r in rows
    ]


@router.get("/wards/{ward_id}/staff/{staff_id}")
def get_staff(
    scope: ReadScope, staff_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        row = conn.execute(
            f"SELECT {STAFF_COLUMNS} FROM staff WHERE id = %s AND ward_id = %s",
            (staff_id, scope.ward_id),
        ).fetchone()
        if row is None:
            raise ApiError(404, "STAFF_NOT_FOUND", "没有找到这名人员")
        summary = None
        if scope.principal.can_view_pregnancy(scope.ward_id, staff_id):
            preg_rows, today = load_staff_pregnancy(conn, scope.ward_id, staff_id)
            summary = pregnancy_summary(preg_rows, today)
    return staff_out(row, viewer=scope.principal, ward_id=scope.ward_id, pregnancy=summary)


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
        return 201, staff_out(row, viewer=scope.principal, ward_id=scope.ward_id)

    def _sanitize_replay(_conn: Conn, cached: Any) -> Any:
        if not isinstance(cached, dict):
            return cached
        cleaned = dict(cached)
        raw_id = cleaned.get("id")
        try:
            target_staff_id = uuid.UUID(str(raw_id)) if raw_id else None
        except ValueError:
            target_staff_id = None
        is_self = (
            scope.principal.staff_id is not None
            and target_staff_id is not None
            and scope.principal.staff_id == target_staff_id
        )
        if target_staff_id is None or not scope.principal.can_view_pregnancy(
            scope.ward_id, target_staff_id
        ):
            cleaned.pop("pregnancy_lactation", None)
        if not (scope.principal.is_manager or is_self):
            cleaned.pop("phone", None)
        return cleaned

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        sanitize_replay=_sanitize_replay,
    )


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
        nullable = {"employment_start", "employment_end", "target_minutes", "phone", "job_title"}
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
        # Never record phone plaintext in audit_event.detail; field names only.
        audit.record(
            conn, request, scope, "staff.update", "staff", str(staff_id), {"fields": sorted(values)}
        )
        summary = None
        if scope.principal.can_view_pregnancy(scope.ward_id, staff_id):
            preg_rows, today = load_staff_pregnancy(conn, scope.ward_id, staff_id)
            summary = pregnancy_summary(preg_rows, today)
        return 200, staff_out(row, viewer=scope.principal, ward_id=scope.ward_id, pregnancy=summary)

    def _sanitize_replay(_conn: Conn, cached: Any) -> Any:
        if not isinstance(cached, dict):
            return cached
        cleaned = dict(cached)
        is_self = scope.principal.staff_id is not None and scope.principal.staff_id == staff_id
        if not scope.principal.can_view_pregnancy(scope.ward_id, staff_id):
            cleaned.pop("pregnancy_lactation", None)
        if not (scope.principal.is_manager or is_self):
            cleaned.pop("phone", None)
        return cleaned

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        sanitize_replay=_sanitize_replay,
    )


@router.post("/wards/{ward_id}/staff/{staff_id}/archive")
def archive_staff(
    request: Request, scope: WriteScope, key: IdempotencyKey, staff_id: uuid.UUID, body: Expected
) -> JSONResponse:
    def _sanitize_replay(_conn: Conn, cached: Any) -> Any:
        if not isinstance(cached, dict):
            return cached
        cleaned = dict(cached)
        is_self = scope.principal.staff_id is not None and scope.principal.staff_id == staff_id
        if not scope.principal.can_view_pregnancy(scope.ward_id, staff_id):
            cleaned.pop("pregnancy_lactation", None)
        if not (scope.principal.is_manager or is_self):
            cleaned.pop("phone", None)
        return cleaned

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
        return 200, staff_out(row, viewer=scope.principal, ward_id=scope.ward_id)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        sanitize_replay=_sanitize_replay,
    )


# -- pregnancy / lactation lifecycle (S27 AC-07, AC-08) --------------------------------------


@router.get("/wards/{ward_id}/staff/{staff_id}/pregnancy-lactation")
def list_pregnancy_lactation(
    scope: ReadScope, staff_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    if not scope.principal.can_view_pregnancy(scope.ward_id, staff_id):
        raise ApiError(403, "PREGNANCY_PRIVACY_FORBIDDEN", "没有权限查看该人员的孕哺限制信息")
    with db.tx_for_scope(scope) as conn:
        exists = conn.execute(
            "SELECT 1 FROM staff WHERE id = %s AND ward_id = %s",
            (staff_id, scope.ward_id),
        ).fetchone()
        if exists is None:
            raise ApiError(404, "STAFF_NOT_FOUND", "没有找到这名人员")
        rows, today = load_staff_pregnancy(conn, scope.ward_id, staff_id)
    return [pregnancy_out(r, today) for r in rows]


@router.post("/wards/{ward_id}/staff/{staff_id}/pregnancy-lactation", status_code=201)
def create_pregnancy_lactation(
    request: Request,
    scope: PregnancyManageScope,
    key: IdempotencyKey,
    staff_id: uuid.UUID,
    body: PregnancyCreate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        staff = conn.execute(
            "SELECT id FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL "
            "FOR UPDATE",
            (staff_id, scope.ward_id),
        ).fetchone()
        if staff is None:
            raise ApiError(404, "STAFF_NOT_FOUND", "没有找到这名在册人员")
        clash = conn.execute(
            "SELECT id, start_date, end_date FROM staff_pregnancy_lactation "
            "WHERE ward_id = %s AND staff_id = %s AND terminated_at IS NULL "
            "AND start_date <= %s AND end_date >= %s",
            (scope.ward_id, staff_id, body.end_date, body.start_date),
        ).fetchone()
        if clash is not None:
            raise ApiError(
                409,
                "PREGNANCY_LACTATION_OVERLAP",
                "与已有的未终止孕哺限制日期重叠",
                f"已有记录区间 {clash['start_date']} 至 {clash['end_date']}",
            )
        row = conn.execute(
            "INSERT INTO staff_pregnancy_lactation "
            "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, recorded_by) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {PREGNANCY_COLUMNS}",
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                staff_id,
                body.status_type,
                body.start_date,
                body.end_date,
                scope.principal.user_id,
            ),
        ).fetchone()
        assert row is not None
        today = ward_today(conn, scope.ward_id)
        audit.record(
            conn,
            request,
            scope,
            "pregnancy_lactation.create",
            "staff",
            str(staff_id),
            {"record_id": str(row["id"])},
        )
        return 201, pregnancy_out(row, today)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/staff/{staff_id}/pregnancy-lactation/{record_id}/terminate")
def terminate_pregnancy_lactation(
    request: Request,
    scope: PregnancyManageScope,
    key: IdempotencyKey,
    staff_id: uuid.UUID,
    record_id: uuid.UUID,
    body: PregnancyTerminate,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        row = conn.execute(
            f"SELECT {PREGNANCY_COLUMNS} FROM staff_pregnancy_lactation "
            "WHERE id = %s AND ward_id = %s AND staff_id = %s FOR UPDATE",
            (record_id, scope.ward_id, staff_id),
        ).fetchone()
        if row is None:
            raise ApiError(404, "PREGNANCY_RECORD_NOT_FOUND", "没有找到这条孕哺限制记录")
        if row["version"] != body.expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "孕哺限制记录已被他人修改，请刷新后重试",
                current_version=row["version"],
            )
        if row["terminated_at"] is not None:
            raise ApiError(409, "ALREADY_TERMINATED", "该孕哺限制记录已终止，不能重复终止")
        updated = conn.execute(
            "UPDATE staff_pregnancy_lactation "
            "SET terminated_at = now(), terminated_by = %s, termination_note = %s, "
            "version = version + 1 "
            f"WHERE id = %s AND ward_id = %s AND staff_id = %s RETURNING {PREGNANCY_COLUMNS}",
            (scope.principal.user_id, body.note, record_id, scope.ward_id, staff_id),
        ).fetchone()
        assert updated is not None
        today = ward_today(conn, scope.ward_id)
        audit.record(
            conn,
            request,
            scope,
            "pregnancy_lactation.terminate",
            "staff",
            str(staff_id),
            {"record_id": str(record_id)},
        )
        return 200, pregnancy_out(updated, today)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
