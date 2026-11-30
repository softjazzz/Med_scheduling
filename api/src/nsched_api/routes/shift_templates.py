"""Hospital-level locked shift templates (S29 AC-01, AC-02, AC-03)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import CurrentTenantScope, NursingDeptScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.config import is_perf_forbidden, validate_winter_summer_schedule
from nsched_api.domain.rules import ensure_rules_still_valid
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7
from nsched_api.routes.shift_types import (
    Color,
    Expected,
    Segment,
    Tag,
    WinterSummerSchedule,
    check_with_engine,
    normalize_segments,
)

router = APIRouter(tags=["hospital-shift-templates"])

TEMPLATE_COLUMNS = (
    "id, code, display_name, color, state, segments, summer_segments, winter_summer_schedule, "
    "paid_minutes, tags, counts_as_rest_day, counts_as_work_day, is_night, "
    "night_allowance_eligible, overtime_eligible, perf_eligible, perf_group, note, "
    "sort_order, version, archived_at, created_by, updated_by, created_at, updated_at"
)

TEMPLATE_NULLABLE = {
    "counts_as_rest_day",
    "counts_as_work_day",
    "summer_segments",
    "winter_summer_schedule",
    "perf_group",
    "note",
}


class TemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=16, pattern=r"^\S+$")
    display_name: str = Field(min_length=1, max_length=32)
    color: Color = "#4096ff"
    state: Literal["work", "rest", "leave"]
    segments: list[Segment] = []
    summer_segments: list[Segment] | None = None
    winter_summer_schedule: WinterSummerSchedule | None = None
    paid_minutes: int = Field(default=0, ge=0, le=24 * 60)
    tags: list[Tag] = []
    counts_as_rest_day: bool | None = None
    counts_as_work_day: bool | None = None
    is_night: bool = False
    night_allowance_eligible: bool = False
    overtime_eligible: bool = False
    perf_eligible: bool | None = None
    perf_group: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=200)
    sort_order: int = 0


class TemplatePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    sync_wards: bool = True
    display_name: str | None = Field(default=None, min_length=1, max_length=32)
    color: Color | None = None
    state: Literal["work", "rest", "leave"] | None = None
    segments: list[Segment] | None = None
    summer_segments: list[Segment] | None = None
    winter_summer_schedule: WinterSummerSchedule | None = None
    paid_minutes: int | None = Field(default=None, ge=0, le=24 * 60)
    tags: list[Tag] | None = None
    counts_as_rest_day: bool | None = None
    counts_as_work_day: bool | None = None
    is_night: bool | None = None
    night_allowance_eligible: bool | None = None
    overtime_eligible: bool | None = None
    perf_eligible: bool | None = None
    perf_group: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=200)
    sort_order: int | None = None


class TemplateSyncBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)


def template_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "code": row["code"],
        "display_name": row["display_name"],
        "color": row["color"],
        "state": row["state"],
        "segments": row["segments"],
        "summer_segments": row["summer_segments"],
        "winter_summer_schedule": row["winter_summer_schedule"],
        "paid_minutes": row["paid_minutes"],
        "tags": sorted(row["tags"]),
        "counts_as_rest_day": row["counts_as_rest_day"],
        "counts_as_work_day": row["counts_as_work_day"],
        "is_night": bool(row["is_night"]),
        "night_allowance_eligible": bool(row["night_allowance_eligible"]),
        "overtime_eligible": bool(row["overtime_eligible"]),
        "perf_eligible": bool(row["perf_eligible"]),
        "perf_group": row["perf_group"],
        "note": row["note"],
        "sort_order": row["sort_order"],
        "version": row["version"],
        "archived": row["archived_at"] is not None,
    }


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


def _run_sync(
    conn: Conn, template_id: uuid.UUID, ward_ids: list[uuid.UUID] | None
) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT ward_id, action FROM sync_hospital_shift_template_to_wards(%s, %s)",
            (template_id, ward_ids),
        ).fetchall()
    except psycopg.errors.UniqueViolation as exc:
        if "SHIFT_CODE_CONFLICT" in str(exc):
            raise ApiError(
                409,
                "SHIFT_CODE_CONFLICT",
                "目标病区已存在同代码私有班种，无法覆盖同步",
                "请先在目标病区调整或停用同代码私有班种后再同步",
            ) from exc
        raise
    except psycopg.errors.InsufficientPrivilege as exc:
        raise ApiError(
            403,
            "ORG_SCOPE_FORBIDDEN",
            "目标病区不属于当前医院或无同步权限",
        ) from exc
    for row in rows:
        ensure_rules_still_valid(conn, row["ward_id"])
    return rows


@router.get("/hospital-shift-templates")
def list_shift_templates(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    include_archived: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    if scope.principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权查看护理部班种模板")
    where = "" if include_archived else " AND archived_at IS NULL"
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            trusted(
                f"SELECT {TEMPLATE_COLUMNS} FROM hospital_shift_template "
                f"WHERE tenant_id = %s{where} ORDER BY sort_order, code"
            ),
            (scope.tenant_id,),
        ).fetchall()
    return [template_out(r) for r in rows]


def _require_tenant_template_write(scope: NursingDeptScope) -> None:
    if not scope.principal.has_tenant_write_scope:
        raise ApiError(
            403,
            "ORG_SCOPE_FORBIDDEN",
            "仅拥有全院写权的护理部可维护全院班种模板",
        )


@router.post("/hospital-shift-templates", status_code=201)
def create_shift_template(
    request: Request,
    scope: NursingDeptScope,
    key: IdempotencyKey,
    body: TemplateCreate,
) -> JSONResponse:
    def _authorize(_conn: Conn) -> None:
        _require_tenant_template_write(scope)

    def operation(conn: Conn) -> tuple[int, Any]:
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
        check_with_engine(None, None, values)
        db_vals = _db_values(values)
        columns = ["id", "tenant_id", "created_by", "updated_by", *db_vals]
        row = conn.execute(
            trusted(
                f"INSERT INTO hospital_shift_template ({', '.join(columns)}) "
                f"VALUES ({', '.join(['%s'] * len(columns))}) RETURNING {TEMPLATE_COLUMNS}"
            ),
            [
                uuid7(),
                scope.tenant_id,
                scope.principal.user_id,
                scope.principal.user_id,
                *db_vals.values(),
            ],
        ).fetchone()
        assert row is not None
        audit.record(
            conn,
            request,
            scope,
            "hospital_shift_template.create",
            "hospital_shift_template",
            str(row["id"]),
            {"code": row["code"]},
        )
        return 201, template_out(row)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_authorize,
    )


@router.patch("/hospital-shift-templates/{template_id}")
def patch_shift_template(
    request: Request,
    scope: NursingDeptScope,
    key: IdempotencyKey,
    template_id: uuid.UUID,
    body: TemplatePatch,
) -> JSONResponse:
    def _authorize(_conn: Conn) -> None:
        _require_tenant_template_write(scope)

    def operation(conn: Conn) -> tuple[int, Any]:
        values = body.model_dump(exclude={"expected_version", "sync_wards"}, exclude_unset=True)
        for field, value in values.items():
            if value is None and field not in TEMPLATE_NULLABLE:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "请求内容不符合要求",
                    errors=[{"path": field, "message": "不能为空"}],
                )
        db_vals = _db_values(values)
        assignments = "".join(f"{k} = %s, " for k in db_vals)
        row = conn.execute(
            trusted(
                f"UPDATE hospital_shift_template "
                f"SET {assignments}updated_by = %s, version = version + 1, updated_at = now() "
                "WHERE id = %s AND tenant_id = %s AND version = %s AND archived_at IS NULL "
                f"RETURNING {TEMPLATE_COLUMNS}"
            ),
            [
                *db_vals.values(),
                scope.principal.user_id,
                template_id,
                scope.tenant_id,
                body.expected_version,
            ],
        ).fetchone()
        if row is None:
            current = conn.execute(
                "SELECT version, archived_at FROM hospital_shift_template "
                "WHERE id = %s AND tenant_id = %s",
                (template_id, scope.tenant_id),
            ).fetchone()
            if current is None or current["archived_at"] is not None:
                raise ApiError(404, "SHIFT_TEMPLATE_NOT_FOUND", "没有找到这个班种模板")
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "该班种模板已被他人修改，请刷新后重试",
                current_version=current["version"],
            )
        check_with_engine(None, None, row)
        synced_rows: list[dict[str, Any]] = []
        if body.sync_wards:
            synced_rows = _run_sync(conn, template_id, None)
        audit.record(
            conn,
            request,
            scope,
            "hospital_shift_template.update",
            "hospital_shift_template",
            str(template_id),
            {
                "code": row["code"],
                "fields": sorted(values),
                "sync_wards": body.sync_wards,
                "synced_count": len(synced_rows),
            },
        )
        return 200, template_out(row)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_authorize,
    )


@router.post("/hospital-shift-templates/{template_id}/sync")
def sync_shift_template(
    request: Request,
    scope: NursingDeptScope,
    key: IdempotencyKey,
    template_id: uuid.UUID,
    body: TemplateSyncBody | None = None,
) -> JSONResponse:
    payload = body or TemplateSyncBody()

    def _authorize_sync(_conn: Conn) -> None:
        if not scope.principal.has_tenant_write_scope:
            if payload.ward_ids is not None:
                if any(wid not in scope.principal.write_ward_ids for wid in payload.ward_ids):
                    raise ApiError(
                        403,
                        "ORG_SCOPE_FORBIDDEN",
                        "目标病区不属于当前医院或无同步权限",
                    )
            elif not scope.principal.write_ward_ids:
                raise ApiError(
                    403,
                    "ORG_SCOPE_FORBIDDEN",
                    "目标病区不属于当前医院或无同步权限",
                )

    def _sanitize_replay(conn: Conn, cached: Any) -> Any:
        if not isinstance(cached, dict) or scope.principal.has_tenant_write_scope:
            return cached
        allowed = {str(w) for w in scope.principal.write_ward_ids}
        raw_ids = [str(w) for w in (cached.get("synced_ward_ids") or [])]
        visible_ids = [w for w in raw_ids if w in allowed]
        if len(visible_ids) == len(raw_ids):
            return cached
        cached_created = int(cached.get("created_count") or 0)
        cached_updated = int(cached.get("updated_count") or 0)
        audit_row = conn.execute(
            """
            SELECT detail
              FROM audit_event
             WHERE tenant_id = %s
               AND actor_user_id = %s
               AND action = 'hospital_shift_template.sync'
               AND target_type = 'hospital_shift_template'
               AND target_id = %s
               AND detail->'synced_ward_ids' = %s
               AND coalesce((detail->>'created_count')::integer, -1) = %s
               AND coalesce((detail->>'updated_count')::integer, -1) = %s
             ORDER BY at DESC, id DESC
             LIMIT 1
            """,
            (
                scope.tenant_id,
                scope.principal.user_id,
                str(template_id),
                Jsonb(raw_ids),
                cached_created,
                cached_updated,
            ),
        ).fetchone()
        detail = audit_row["detail"] if audit_row is not None else None
        if (
            isinstance(detail, dict)
            and isinstance(detail.get("created_ward_ids"), list)
            and isinstance(detail.get("updated_ward_ids"), list)
        ):
            visible_created = sum(1 for w in detail["created_ward_ids"] if str(w) in allowed)
            visible_updated = sum(1 for w in detail["updated_ward_ids"] if str(w) in allowed)
        else:
            if len(visible_ids) == 0:
                visible_created: int | None = 0
                visible_updated: int | None = 0
            elif cached_updated == 0:
                visible_created = len(visible_ids)
                visible_updated = 0
            elif cached_created == 0:
                visible_created = 0
                visible_updated = len(visible_ids)
            else:
                # Legacy pre-audit mixed replay lacks per-ward created/updated split after ward
                # filtering: NEVER guess historical counts from live shift_type.version!
                return {
                    **cached,
                    "synced_ward_ids": visible_ids,
                    "created_count": None,
                    "updated_count": None,
                    "count_reconciliation_unavailable": True,
                }
        return {
            **cached,
            "synced_ward_ids": visible_ids,
            "created_count": visible_created,
            "updated_count": visible_updated,
        }

    def operation(conn: Conn) -> tuple[int, Any]:
        tmpl = conn.execute(
            "SELECT id, code, archived_at FROM hospital_shift_template "
            "WHERE id = %s AND tenant_id = %s",
            (template_id, scope.tenant_id),
        ).fetchone()
        if tmpl is None or tmpl["archived_at"] is not None:
            raise ApiError(404, "SHIFT_TEMPLATE_NOT_FOUND", "没有找到这个班种模板")
        synced = _run_sync(conn, template_id, payload.ward_ids)
        created_ward_ids = [str(r["ward_id"]) for r in synced if r["action"] == "created"]
        updated_ward_ids = [str(r["ward_id"]) for r in synced if r["action"] == "updated"]
        created_count = len(created_ward_ids)
        updated_count = len(updated_ward_ids)
        synced_ward_ids = [str(r["ward_id"]) for r in synced]
        audit.record(
            conn,
            request,
            scope,
            "hospital_shift_template.sync",
            "hospital_shift_template",
            str(template_id),
            {
                "code": tmpl["code"],
                "created_count": created_count,
                "updated_count": updated_count,
                "synced_ward_ids": synced_ward_ids,
                "created_ward_ids": created_ward_ids,
                "updated_ward_ids": updated_ward_ids,
            },
        )
        return 200, {
            "synced_ward_ids": synced_ward_ids,
            "created_count": created_count,
            "updated_count": updated_count,
        }

    return run_write(
        request,
        scope,
        key,
        payload.model_dump(mode="json"),
        operation,
        authorize=_authorize_sync,
        sanitize_replay=_sanitize_replay,
    )


@router.post("/hospital-shift-templates/{template_id}/archive")
def archive_shift_template(
    request: Request,
    scope: NursingDeptScope,
    key: IdempotencyKey,
    template_id: uuid.UUID,
    body: Expected,
) -> JSONResponse:
    def _authorize(_conn: Conn) -> None:
        _require_tenant_template_write(scope)

    def operation(conn: Conn) -> tuple[int, Any]:
        row = conn.execute(
            trusted(
                "UPDATE hospital_shift_template "
                "SET archived_at = now(), updated_by = %s, version = version + 1, "
                "updated_at = now() "
                "WHERE id = %s AND tenant_id = %s AND version = %s AND archived_at IS NULL "
                f"RETURNING {TEMPLATE_COLUMNS}"
            ),
            (scope.principal.user_id, template_id, scope.tenant_id, body.expected_version),
        ).fetchone()
        if row is None:
            current = conn.execute(
                "SELECT version, archived_at FROM hospital_shift_template "
                "WHERE id = %s AND tenant_id = %s",
                (template_id, scope.tenant_id),
            ).fetchone()
            if current is None or current["archived_at"] is not None:
                raise ApiError(404, "SHIFT_TEMPLATE_NOT_FOUND", "没有找到这个班种模板")
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "该班种模板已被他人修改，请刷新后重试",
                current_version=current["version"],
            )
        audit.record(
            conn,
            request,
            scope,
            "hospital_shift_template.archive",
            "hospital_shift_template",
            str(template_id),
            {"code": row["code"]},
        )
        return 200, template_out(row)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=_authorize,
    )
