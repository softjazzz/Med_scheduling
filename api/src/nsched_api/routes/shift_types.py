"""Shift types (S03 AC-14, AC-15, AC-16).

Field rules come from the engine (segments, state consistency), so the API and
the solver can never disagree about what a valid shift type is. Codes are
immutable: rosters refer to them; create a new shift type instead.
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from nsched_engine.problem.validate import parse_problem
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.config import SHIFT_COLUMNS, engine_shift, load_shift_types
from nsched_api.domain.issue_text import translate
from nsched_api.domain.rules import ensure_rules_still_valid
from nsched_api.domain.wards import bump_config_version, lock_config, site_codes
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7

router = APIRouter(tags=["shift-types"])

Tag = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^\S+$")]
Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
HHMM = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: HHMM
    end: HHMM
    day_offset: int = Field(default=0, ge=0, le=1)


class ShiftFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=32)
    color: Color = "#8c8c8c"
    state: Literal["work", "rest", "leave"]
    segments: list[Segment] = []
    paid_minutes: int = Field(default=0, ge=0, le=24 * 60)
    tags: list[Tag] = []
    site: Tag | None = None
    counts_as_rest_day: bool | None = None
    counts_as_work_day: bool | None = None
    sort_order: int = 0


class ShiftCreate(ShiftFields):
    code: str = Field(min_length=1, max_length=16, pattern=r"^\S+$")


class ShiftPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    display_name: str | None = Field(default=None, min_length=1, max_length=32)
    color: Color | None = None
    state: Literal["work", "rest", "leave"] | None = None
    segments: list[Segment] | None = None
    paid_minutes: int | None = Field(default=None, ge=0, le=24 * 60)
    tags: list[Tag] | None = None
    site: Tag | None = None
    counts_as_rest_day: bool | None = None
    counts_as_work_day: bool | None = None
    sort_order: int | None = None


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int


NULLABLE = {"site", "counts_as_rest_day", "counts_as_work_day"}


def shift_out(row: dict) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "code": row["code"],
        "display_name": row["display_name"],
        "color": row["color"],
        "state": row["state"],
        "segments": row["segments"],
        "paid_minutes": row["paid_minutes"],
        "tags": sorted(row["tags"]),
        "site": row["site"],
        "counts_as_rest_day": row["counts_as_rest_day"],
        "counts_as_work_day": row["counts_as_work_day"],
        "sort_order": row["sort_order"],
        "version": row["version"],
        "archived": row["archived_at"] is not None,
    }


_SHIFT_PATH = re.compile(r"^shift_types\[0\]\.?")


def check_with_engine(conn: Conn, ward_id: uuid.UUID, row: dict[str, Any]) -> None:
    """Validate one shift type exactly as the engine would (AC-14)."""
    errors = []
    if row.get("site") is not None and row["site"] not in site_codes(conn, ward_id):
        errors.append({"path": "site", "message": f"科室没有院区 {row['site']}"})
    today = date.today().isoformat()
    problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": today, "end": today},
        "shift_types": [engine_shift(row)],
        "staff": [],
    }
    for issue in parse_problem(problem).issues:
        path = _SHIFT_PATH.sub("", issue.path) or "shift"
        errors.append({"path": path, "code": str(issue.code), "message": translate(issue)})
    if errors:
        raise ApiError(422, "VALIDATION_FAILED", "班种设置不符合要求", "请检查标出的字段", errors)


def _segments(values: list[Any]) -> list[dict[str, Any]]:
    return [Segment.model_validate(s).model_dump() for s in values]


def _db_values(values: dict[str, Any]) -> dict[str, Any]:
    out = dict(values)
    if "segments" in out:
        out["segments"] = Jsonb(_segments(out["segments"]))
    if "tags" in out:
        out["tags"] = sorted(set(out["tags"]))
    return out


def insert_shift_type(conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID, values: dict) -> dict:
    values = _db_values(values)
    columns = ["id", "tenant_id", "ward_id", *values]
    row = conn.execute(
        trusted(
            f"INSERT INTO shift_type ({', '.join(columns)}) "
            f"VALUES ({', '.join(['%s'] * len(columns))}) RETURNING {SHIFT_COLUMNS}"
        ),
        [uuid7(), tenant_id, ward_id, *values.values()],
    ).fetchone()
    assert row is not None
    return row


def _update(
    conn: Conn,
    ward_id: uuid.UUID,
    shift_id: uuid.UUID,
    expected: int,
    values: dict,
    archive: bool = False,
) -> dict:
    values = _db_values(values)
    assignments = "".join(f"{k} = %s, " for k in values)
    if archive:
        assignments += "archived_at = now(), "
    row = conn.execute(
        trusted(
            f"UPDATE shift_type SET {assignments}version = version + 1, updated_at = now() "
            "WHERE id = %s AND ward_id = %s AND version = %s AND archived_at IS NULL "
            f"RETURNING {SHIFT_COLUMNS}"
        ),
        [*values.values(), shift_id, ward_id, expected],
    ).fetchone()
    if row is None:
        current = conn.execute(
            "SELECT version, archived_at FROM shift_type WHERE id = %s AND ward_id = %s",
            (shift_id, ward_id),
        ).fetchone()
        if current is None or current["archived_at"] is not None:
            raise ApiError(404, "SHIFT_TYPE_NOT_FOUND", "没有找到这个班种")
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "该班种已被他人修改，请刷新后重试",
            current_version=current["version"],
        )
    return row


@router.get("/wards/{ward_id}/shift-types")
def list_shift_types(
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    include_archived: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        return [shift_out(r) for r in load_shift_types(conn, scope.ward_id, include_archived)]


@router.post("/wards/{ward_id}/shift-types", status_code=201)
def create_shift_type(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: ShiftCreate
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        values = body.model_dump()
        check_with_engine(conn, scope.ward_id, values | {"segments": _segments(body.segments)})
        row = insert_shift_type(conn, scope.tenant_id, scope.ward_id, values)
        bump_config_version(conn, scope.ward_id)
        audit.record(
            conn,
            request,
            scope,
            "shift_type.create",
            "shift_type",
            str(row["id"]),
            {"code": row["code"]},
        )
        return 201, shift_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.patch("/wards/{ward_id}/shift-types/{shift_id}")
def patch_shift_type(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    shift_id: uuid.UUID,
    body: ShiftPatch,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        values = body.model_dump(exclude={"expected_version"}, exclude_unset=True)
        for field, value in values.items():
            if value is None and field not in NULLABLE:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "请求内容不符合要求",
                    errors=[{"path": field, "message": "不能为空"}],
                )
        row = _update(conn, scope.ward_id, shift_id, body.expected_version, values)
        check_with_engine(conn, scope.ward_id, row)
        ensure_rules_still_valid(conn, scope.ward_id)
        bump_config_version(conn, scope.ward_id)
        audit.record(
            conn,
            request,
            scope,
            "shift_type.update",
            "shift_type",
            str(shift_id),
            {"code": row["code"], "fields": sorted(values)},
        )
        return 200, shift_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.post("/wards/{ward_id}/shift-types/{shift_id}/archive")
def archive_shift_type(
    request: Request, scope: WriteScope, key: IdempotencyKey, shift_id: uuid.UUID, body: Expected
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        row = _update(conn, scope.ward_id, shift_id, body.expected_version, {}, archive=True)
        ensure_rules_still_valid(conn, scope.ward_id)
        bump_config_version(conn, scope.ward_id)
        audit.record(
            conn,
            request,
            scope,
            "shift_type.archive",
            "shift_type",
            str(shift_id),
            {"code": row["code"]},
        )
        return 200, shift_out(row)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)
