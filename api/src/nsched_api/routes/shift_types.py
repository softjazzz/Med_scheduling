"""Shift types (S03 AC-14..16; S29 AC-01..03).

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
from nsched_api.domain.config import (
    SHIFT_COLUMNS,
    engine_shift,
    is_perf_forbidden,
    load_shift_types,
    validate_perf_eligibility,
    validate_winter_summer_schedule,
)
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

LOCKED_TEMPLATE_FIELDS = frozenset(
    {
        "state",
        "segments",
        "summer_segments",
        "winter_summer_schedule",
        "paid_minutes",
        "tags",
        "site",
        "counts_as_rest_day",
        "counts_as_work_day",
        "is_night",
        "night_allowance_eligible",
        "overtime_eligible",
        "perf_eligible",
        "perf_group",
    }
)
WARD_EDITABLE_TEMPLATE_FIELDS = frozenset({"display_name", "color", "note", "sort_order"})
NURSE_MASKED_SHIFT_FIELDS = frozenset(
    {"night_allowance_eligible", "overtime_eligible", "perf_eligible", "perf_group"}
)


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: HHMM
    end: HHMM
    day_offset: int = Field(default=0, ge=0, le=1)


class WinterSummerSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    summer_start_mmdd: str | None = None
    summer_end_mmdd: str | None = None


class ShiftFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=32)
    color: Color = "#8c8c8c"
    state: Literal["work", "rest", "leave"]
    segments: list[Segment] = []
    summer_segments: list[Segment] | None = None
    winter_summer_schedule: WinterSummerSchedule | None = None
    paid_minutes: int = Field(default=0, ge=0, le=24 * 60)
    tags: list[Tag] = []
    site: Tag | None = None
    counts_as_rest_day: bool | None = None
    counts_as_work_day: bool | None = None
    is_night: bool = False
    night_allowance_eligible: bool = False
    overtime_eligible: bool = False
    perf_eligible: bool | None = None
    perf_group: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=200)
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
    summer_segments: list[Segment] | None = None
    winter_summer_schedule: WinterSummerSchedule | None = None
    paid_minutes: int | None = Field(default=None, ge=0, le=24 * 60)
    tags: list[Tag] | None = None
    site: Tag | None = None
    counts_as_rest_day: bool | None = None
    counts_as_work_day: bool | None = None
    is_night: bool | None = None
    night_allowance_eligible: bool | None = None
    overtime_eligible: bool | None = None
    perf_eligible: bool | None = None
    perf_group: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=200)
    sort_order: int | None = None


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int


NULLABLE = {
    "site",
    "counts_as_rest_day",
    "counts_as_work_day",
    "summer_segments",
    "winter_summer_schedule",
    "perf_group",
    "note",
}


def shift_out(row: dict[str, Any], *, nurse_view: bool = False) -> dict[str, Any]:
    template_id = row.get("template_id")
    out: dict[str, Any] = {
        "id": str(row["id"]),
        "code": row["code"],
        "display_name": row["display_name"],
        "color": row["color"],
        "state": row["state"],
        "segments": row["segments"],
        "summer_segments": row.get("summer_segments"),
        "winter_summer_schedule": row.get("winter_summer_schedule"),
        "paid_minutes": row["paid_minutes"],
        "tags": sorted(row["tags"]),
        "site": row["site"],
        "counts_as_rest_day": row["counts_as_rest_day"],
        "counts_as_work_day": row["counts_as_work_day"],
        "is_night": bool(row.get("is_night", False)),
        "night_allowance_eligible": bool(row.get("night_allowance_eligible", False)),
        "overtime_eligible": bool(row.get("overtime_eligible", False)),
        "perf_eligible": bool(row.get("perf_eligible", True)),
        "perf_group": row.get("perf_group"),
        "note": row.get("note"),
        "template_id": str(template_id) if template_id is not None else None,
        "template_version": row.get("template_version"),
        "locked_fields": sorted(LOCKED_TEMPLATE_FIELDS) if template_id is not None else [],
        "sort_order": row["sort_order"],
        "version": row["version"],
        "archived": row["archived_at"] is not None,
    }
    if nurse_view:
        for secret in NURSE_MASKED_SHIFT_FIELDS:
            out.pop(secret, None)
    return out


_SHIFT_PATH = re.compile(r"^shift_types\[0\]\.?")


def check_with_engine(conn: Conn | None, ward_id: uuid.UUID | None, row: dict[str, Any]) -> None:
    """Validate one shift type (or template) exactly as the engine would (S03 AC-14; S29 AC-01)."""
    validate_perf_eligibility(row["state"], row["tags"], bool(row.get("perf_eligible", True)))
    validate_winter_summer_schedule(row.get("winter_summer_schedule"), row.get("summer_segments"))

    errors: list[dict[str, Any]] = []
    if (
        conn is not None
        and ward_id is not None
        and row.get("site") is not None
        and row["site"] not in site_codes(conn, ward_id)
    ):
        errors.append({"path": "site", "message": f"科室没有院区 {row['site']}"})

    today = date.today().isoformat()
    base_problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": today, "end": today},
        "shift_types": [engine_shift(row)],
        "staff": [],
    }
    for issue in parse_problem(base_problem).issues:
        path = _SHIFT_PATH.sub("", issue.path) or "shift"
        errors.append({"path": path, "code": str(issue.code), "message": translate(issue)})

    if row.get("summer_segments"):
        summer_row = dict(row)
        summer_row["segments"] = row["summer_segments"]
        summer_row["winter_summer_schedule"] = None
        summer_problem = {
            "schema_version": "nsched-problem/v1",
            "horizon": {"start": today, "end": today},
            "shift_types": [engine_shift(summer_row)],
            "staff": [],
        }
        for issue in parse_problem(summer_problem).issues:
            raw_path = _SHIFT_PATH.sub("", issue.path) or "shift"
            path = (
                raw_path.replace("segments", "summer_segments", 1)
                if raw_path.startswith("segments")
                else raw_path
            )
            errors.append({"path": path, "code": str(issue.code), "message": translate(issue)})

    if errors:
        raise ApiError(422, "VALIDATION_FAILED", "班种设置不符合要求", "请检查标出的字段", errors)


def normalize_segments(values: list[Any]) -> list[dict[str, Any]]:
    return [Segment.model_validate(s).model_dump() for s in values]


def _db_values(values: dict[str, Any]) -> dict[str, Any]:
    out = dict(values)
    if "segments" in out:
        out["segments"] = Jsonb(normalize_segments(out["segments"]))
    if "summer_segments" in out:
        out["summer_segments"] = (
            Jsonb(normalize_segments(out["summer_segments"]))
            if out["summer_segments"] is not None
            else None
        )
    if "winter_summer_schedule" in out:
        out["winter_summer_schedule"] = (
            Jsonb(dict(out["winter_summer_schedule"]))
            if out["winter_summer_schedule"] is not None
            else None
        )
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
    nurse_view = scope.principal.is_nurse
    with db.tx_for_scope(scope) as conn:
        return [
            shift_out(r, nurse_view=nurse_view)
            for r in load_shift_types(conn, scope.ward_id, include_archived)
        ]


@router.post("/wards/{ward_id}/shift-types", status_code=201)
def create_shift_type(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: ShiftCreate
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        values = body.model_dump()
        if values["perf_eligible"] is None:
            values["perf_eligible"] = not is_perf_forbidden(values["state"], values["tags"])
        values["segments"] = normalize_segments(body.segments)
        if body.summer_segments is not None:
            values["summer_segments"] = normalize_segments(body.summer_segments)
        if body.winter_summer_schedule is not None:
            values["winter_summer_schedule"] = validate_winter_summer_schedule(
                body.winter_summer_schedule.model_dump(), values.get("summer_segments")
            )
        check_with_engine(conn, scope.ward_id, values)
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
        existing = conn.execute(
            "SELECT template_id, archived_at FROM shift_type WHERE id = %s AND ward_id = %s",
            (shift_id, scope.ward_id),
        ).fetchone()
        if existing is not None and existing["archived_at"] is None and existing["template_id"]:
            locked_hit = sorted(set(values) & LOCKED_TEMPLATE_FIELDS)
            if locked_hit:
                raise ApiError(
                    403,
                    "TEMPLATE_FIELD_LOCKED",
                    "护理部锁定模板的该字段不可在病区修改",
                    "模板班种仅允许病区修改显示名称、颜色、备注与排序",
                    [{"path": field, "message": "该字段由护理部模板锁定"} for field in locked_hit],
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
        existing = conn.execute(
            "SELECT template_id, archived_at FROM shift_type WHERE id = %s AND ward_id = %s",
            (shift_id, scope.ward_id),
        ).fetchone()
        if existing is not None and existing["archived_at"] is None and existing["template_id"]:
            raise ApiError(
                403,
                "TEMPLATE_FIELD_LOCKED",
                "护理部锁定模板班种不可在病区停用",
                "请由护理部归档模板或解除同步",
            )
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
