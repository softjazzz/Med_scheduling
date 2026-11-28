"""S36 (4C): tiered on-call definitions, rotation, schedules, and event ledger routes."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from nsched_api.auth import CurrentTenantScope, Principal, database, require_pc_channel
from nsched_api.db import Conn, Database
from nsched_api.domain.oncall import (
    arrive_event,
    cancel_event,
    create_definition,
    create_event,
    generate_schedules,
    get_oncall_event,
    handover_event,
    list_definitions,
    list_oncall_events,
    list_schedules,
    publish_schedules,
    replace_rotation_members,
    require_oncall_manage,
    update_definition,
    upsert_schedule_entry,
)
from nsched_api.domain.oncall_export import export_oncall_events_xlsx
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

router = APIRouter(prefix="/oncall", tags=["oncall"])


def _has_cached_idem(conn: Conn, user_id: uuid.UUID, key: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM idempotency_record WHERE user_id = %s AND key = %s",
            (user_id, key),
        ).fetchone()
        is not None
    )


def _authorize_definition_manage(
    conn: Conn, principal: Principal, definition_id: uuid.UUID, key: str
) -> None:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权维护听班定义或排班")
    row = conn.execute(
        "SELECT tier, scope_level, scope_id FROM oncall_definition "
        "WHERE id = %s AND tenant_id = %s",
        (definition_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        if _has_cached_idem(conn, principal.user_id, key):
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "已失去目标听班定义的写权限")
        return
    require_oncall_manage(principal, str(row["tier"]), str(row["scope_level"]), row["scope_id"])


def _authorize_event_create(
    conn: Conn, principal: Principal, body: EventCreateIn, key: str
) -> None:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权发起听班呼叫")
    if body.source_kind == "ward_roster_assignment":
        if body.source_ward_id is not None:
            require_oncall_manage(principal, "standby", "ward", body.source_ward_id)
        return
    if body.source_schedule_entry_id is not None:
        row = conn.execute(
            "SELECT tier, scope_level, scope_id FROM oncall_schedule_entry "
            "WHERE id = %s AND tenant_id = %s",
            (body.source_schedule_entry_id, principal.tenant_id),
        ).fetchone()
        if row is None:
            if _has_cached_idem(conn, principal.user_id, key):
                raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "已失去目标听班排班的写权限")
            return
        require_oncall_manage(principal, str(row["tier"]), str(row["scope_level"]), row["scope_id"])


def _authorize_event_action(
    conn: Conn,
    principal: Principal,
    event_id: uuid.UUID,
    key: str,
    *,
    allow_nurse_self: bool,
) -> None:
    if principal.is_nurse and not allow_nurse_self:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权取消听班事件")
    row = conn.execute(
        "SELECT tier, scope_level, scope_id, staff_id FROM oncall_event "
        "WHERE id = %s AND tenant_id = %s",
        (event_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        if _has_cached_idem(conn, principal.user_id, key):
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "已失去目标听班事件的访问权限")
        return
    if principal.is_nurse:
        if principal.staff_id is None or principal.staff_id != row["staff_id"]:
            raise ApiError(403, "ROLE_FORBIDDEN", "护士仅可操作本人的听班实到或交接")
        return
    require_oncall_manage(principal, str(row["tier"]), str(row["scope_level"]), row["scope_id"])


TierLiteral = Literal["standby", "oncall_tier2", "oncall_tier3"]
ScopeLevelLiteral = Literal["ward", "department", "campus"]


class SegmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str = Field(min_length=4, max_length=5)
    end: str = Field(min_length=4, max_length=5)
    day_offset: int = Field(default=0, ge=0, le=1)


class DefinitionCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: TierLiteral
    scope_level: ScopeLevelLiteral
    scope_id: uuid.UUID
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    group_name: str = Field(default="默认分组", max_length=80)
    shift_code: str = Field(min_length=1, max_length=32)
    default_segments: list[SegmentIn] | None = None
    rotation_enabled: bool = True


class DefinitionUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    group_name: str | None = Field(default=None, max_length=80)
    shift_code: str | None = Field(default=None, min_length=1, max_length=32)
    default_segments: list[SegmentIn] | None = None
    rotation_enabled: bool | None = None
    active: bool | None = None


class RotationMemberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_id: uuid.UUID
    group_name: str = Field(default="默认分组", max_length=80)
    sort_order: int = Field(default=0, ge=0)
    qualified: bool = True
    active: bool = True


class RotationUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    members: list[RotationMemberIn]


class ScheduleGenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition_id: uuid.UUID
    date_from: date
    date_to: date
    group_name: str | None = Field(default=None, max_length=80)
    overwrite_drafts: bool = False


class ScheduleUpsertIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition_id: uuid.UUID
    duty_date: date
    staff_id: uuid.UUID
    shift_code: str | None = Field(default=None, min_length=1, max_length=32)
    segments: list[SegmentIn] | None = None
    note: str | None = Field(default=None, max_length=500)
    entry_id: uuid.UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)


class SchedulePublishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: TierLiteral
    scope_level: ScopeLevelLiteral
    scope_id: uuid.UUID
    date_from: date
    date_to: date
    definition_id: uuid.UUID | None = None


class EventCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_kind: Literal["ward_roster_assignment", "tiered_oncall_schedule"]
    called_at: datetime
    call_reason: str = Field(default="", max_length=500)
    source_schedule_entry_id: uuid.UUID | None = None
    source_ward_id: uuid.UUID | None = None
    source_period_id: uuid.UUID | None = None
    source_roster_version: int | None = Field(default=None, ge=1)
    source_assignment_id: str | None = Field(default=None, max_length=128)


class EventArriveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arrived_at: datetime | None = None
    arrival_note: str | None = Field(default=None, max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class EventHandoverIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handed_over_at: datetime | None = None
    handover_note: str | None = Field(default=None, max_length=500)
    expected_version: int = Field(ge=1)


class EventCancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cancel_reason: str = Field(default="", max_length=500)
    expected_version: int = Field(ge=1)


@router.get("/definitions")
def get_definitions(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    tier: Annotated[TierLiteral | None, Query()] = None,
    scope_level: Annotated[ScopeLevelLiteral | None, Query()] = None,
    scope_id: Annotated[uuid.UUID | None, Query()] = None,
    include_inactive: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        return list_definitions(
            conn,
            scope.principal,
            tier=tier,
            scope_level=scope_level,
            scope_id=scope_id,
            include_inactive=include_inactive,
        )


@router.post("/definitions")
def post_definition(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    body: DefinitionCreateIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 201, create_definition(
            conn,
            request,
            scope.principal,
            tier=body.tier,
            scope_level=body.scope_level,
            scope_id=body.scope_id,
            name=body.name,
            description=body.description,
            group_name=body.group_name,
            shift_code=body.shift_code,
            default_segments=(
                [s.model_dump() for s in body.default_segments]
                if body.default_segments is not None
                else None
            ),
            rotation_enabled=body.rotation_enabled,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: require_oncall_manage(
            scope.principal, body.tier, body.scope_level, body.scope_id
        ),
    )


@router.patch("/definitions/{definition_id}")
def patch_definition(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    definition_id: uuid.UUID,
    body: DefinitionUpdateIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        updates = body.model_dump(exclude_none=True, exclude={"expected_version"})
        return 200, update_definition(
            conn,
            request,
            scope.principal,
            definition_id,
            expected_version=body.expected_version,
            updates=updates,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_definition_manage(
            conn, scope.principal, definition_id, key
        ),
    )


@router.put("/definitions/{definition_id}/rotation")
def put_definition_rotation(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    definition_id: uuid.UUID,
    body: RotationUpdateIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, replace_rotation_members(
            conn,
            request,
            scope.principal,
            definition_id,
            expected_version=body.expected_version,
            members=[m.model_dump() for m in body.members],
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_definition_manage(
            conn, scope.principal, definition_id, key
        ),
    )


@router.get("/schedules")
def get_schedules(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    tier: Annotated[TierLiteral | None, Query()] = None,
    scope_level: Annotated[ScopeLevelLiteral | None, Query()] = None,
    scope_id: Annotated[uuid.UUID | None, Query()] = None,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        return list_schedules(
            conn,
            scope.principal,
            tier=tier,
            scope_level=scope_level,
            scope_id=scope_id,
            date_from=date_from,
            date_to=date_to,
            status=status,
        )


@router.post("/schedules/generate")
def post_schedules_generate(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    body: ScheduleGenerateIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 201, generate_schedules(
            conn,
            request,
            scope.principal,
            definition_id=body.definition_id,
            date_from=body.date_from,
            date_to=body.date_to,
            group_name=body.group_name,
            overwrite_drafts=body.overwrite_drafts,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_definition_manage(
            conn, scope.principal, body.definition_id, key
        ),
    )


@router.post("/schedules")
def post_schedule_entry(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    body: ScheduleUpsertIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return upsert_schedule_entry(
            conn,
            request,
            scope.principal,
            definition_id=body.definition_id,
            duty_date=body.duty_date,
            staff_id=body.staff_id,
            shift_code=body.shift_code,
            segments=(
                [s.model_dump() for s in body.segments] if body.segments is not None else None
            ),
            note=body.note,
            entry_id=body.entry_id,
            expected_version=body.expected_version,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_definition_manage(
            conn, scope.principal, body.definition_id, key
        ),
    )


@router.post("/schedules/publish")
def post_schedules_publish(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    body: SchedulePublishIn,
) -> JSONResponse:
    require_pc_channel(request)

    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, publish_schedules(
            conn,
            request,
            scope.principal,
            tier=body.tier,
            scope_level=body.scope_level,
            scope_id=body.scope_id,
            date_from=body.date_from,
            date_to=body.date_to,
            definition_id=body.definition_id,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: require_oncall_manage(
            scope.principal, body.tier, body.scope_level, body.scope_id
        ),
    )


@router.get("/events")
def get_oncall_events_list(
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    tier: Annotated[TierLiteral | None, Query()] = None,
    scope_level: Annotated[ScopeLevelLiteral | None, Query()] = None,
    scope_id: Annotated[uuid.UUID | None, Query()] = None,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    mine_only: Annotated[bool, Query()] = False,
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        return list_oncall_events(
            conn,
            scope.principal,
            tier=tier,
            scope_level=scope_level,
            scope_id=scope_id,
            date_from=date_from,
            date_to=date_to,
            status=status,
            mine_only=mine_only,
        )


@router.get("/events/export.xlsx")
def get_oncall_events_export(
    request: Request,
    scope: CurrentTenantScope,
    db: Annotated[Database, Depends(database)],
    tier: Annotated[TierLiteral | None, Query()] = None,
    scope_level: Annotated[ScopeLevelLiteral | None, Query()] = None,
    scope_id: Annotated[uuid.UUID | None, Query()] = None,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    mine_only: Annotated[bool, Query()] = False,
) -> Response:
    with db.tx_for_scope(scope) as conn:
        content = export_oncall_events_xlsx(
            conn,
            request,
            scope.principal,
            tier=tier,
            scope_level=scope_level,
            scope_id=scope_id,
            date_from=date_from,
            date_to=date_to,
            status=status,
            mine_only=mine_only,
        )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="oncall-event-ledger.xlsx"'},
    )


@router.get("/events/{event_id}")
def get_oncall_event_detail(
    scope: CurrentTenantScope,
    event_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        return get_oncall_event(conn, scope.principal, event_id)


@router.post("/events")
def post_oncall_event(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    body: EventCreateIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 201, create_event(
            conn,
            request,
            scope.principal,
            source_kind=body.source_kind,
            called_at=body.called_at,
            call_reason=body.call_reason,
            source_schedule_entry_id=body.source_schedule_entry_id,
            source_ward_id=body.source_ward_id,
            source_period_id=body.source_period_id,
            source_roster_version=body.source_roster_version,
            source_assignment_id=body.source_assignment_id,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_event_create(conn, scope.principal, body, key),
    )


@router.post("/events/{event_id}/arrive")
def post_oncall_event_arrive(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    event_id: uuid.UUID,
    body: EventArriveIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, arrive_event(
            conn,
            request,
            scope.principal,
            event_id,
            arrived_at=body.arrived_at,
            arrival_note=body.arrival_note,
            expected_version=body.expected_version,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_event_action(
            conn, scope.principal, event_id, key, allow_nurse_self=True
        ),
    )


@router.post("/events/{event_id}/handover")
def post_oncall_event_handover(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    event_id: uuid.UUID,
    body: EventHandoverIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, handover_event(
            conn,
            request,
            scope.principal,
            event_id,
            handed_over_at=body.handed_over_at,
            handover_note=body.handover_note,
            expected_version=body.expected_version,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_event_action(
            conn, scope.principal, event_id, key, allow_nurse_self=True
        ),
    )


@router.post("/events/{event_id}/cancel")
def post_oncall_event_cancel(
    request: Request,
    scope: CurrentTenantScope,
    key: IdempotencyKey,
    event_id: uuid.UUID,
    body: EventCancelIn,
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        return 200, cancel_event(
            conn,
            request,
            scope.principal,
            event_id,
            cancel_reason=body.cancel_reason,
            expected_version=body.expected_version,
        )

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda conn: _authorize_event_action(
            conn, scope.principal, event_id, key, allow_nurse_self=False
        ),
    )
