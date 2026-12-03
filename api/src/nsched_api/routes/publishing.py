"""Publishing and changes after publication (S10)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import (
    ManagerReadScope,
    ReadScope,
    WriteScope,
    database,
    require_pc_channel,
)
from nsched_api.db import Conn, Database
from nsched_api.domain.changes import cover_candidates, swap_candidates
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.org import ward_topology, writable_ward_departments
from nsched_api.domain.publishing import check_support_authorizations, publish
from nsched_api.domain.rosters import (
    cells_to_roster,
    has_non_primary_or_multi,
    insert_version,
    load_version,
    load_version_solve_input_shifts,
    move_head,
    period_dates,
    project_primary_cells,
    resolve_assignments,
    version_assignments,
)
from nsched_api.domain.snapshot import build
from nsched_api.domain.wards import lock_config
from nsched_api.domain.week_dependency import resolve_prev_week_dependency
from nsched_api.domain.workbench import validation
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7
from nsched_api.jobs import create_job, job_out, locked_cells, store_input, validated
from nsched_api.routes.periods import ensure_planned, load_period

router = APIRouter(tags=["publishing"])

REPAIR_RULE = {
    "id": "repair-stability",
    "template": "T12",
    "priority": "high",
    "weight": 100,
    "business_label": "缺岗修复：尽量少改动已发布的班表",
    "params": {"cell_weight": 10, "person_weight": 30},
}


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int  # the period's current roster version
    version: int | None = None  # defaults to the current version
    note: str | None = Field(default=None, max_length=200)


class Repair(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_id: uuid.UUID
    start_date: date
    end_date: date
    expected_version: int  # the published version
    time_limit_s: int | None = Field(default=None, ge=5, le=300)


class Swap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_a: str = Field(max_length=64)
    staff_b: str = Field(max_length=64)
    date: date
    expected_version: int  # the published version
    note: str | None = Field(default=None, max_length=200)


def _published(period: dict[str, Any], expected: int) -> int:
    published = period["published_version"]
    if published is None:
        raise ApiError(409, "PERIOD_NOT_PUBLISHED", "这个周期还没有发布", "请先发布班表")
    if expected != published:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "已发布的班表已经更新，请刷新后重试",
            current_version=published,
        )
    return published


def _base_roster(conn: Conn, period: dict[str, Any]) -> dict[str, Any]:
    version = period["published_version"] or period["roster_version"]
    if not version:
        raise ApiError(409, "NO_ROSTER", "这个周期还没有班表")
    return load_version(conn, period["id"], version)


def _in_period(period: dict[str, Any], *days: date) -> None:
    if any(not period["start_date"] <= d <= period["end_date"] for d in days):
        raise ApiError(422, "DATE_OUT_OF_PERIOD", "日期不在这个排班周期内")


def _require_publish_auth(request: Request, scope: WriteScope) -> None:
    require_pc_channel(request)
    if not scope.principal.can_publish_ward(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权发布班表")


@router.post("/wards/{ward_id}/periods/{period_id}/publish")
def publish_version(
    request: Request, scope: WriteScope, key: IdempotencyKey, period_id: uuid.UUID, body: Publish
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        version = body.version or period["roster_version"]
        if not version:
            raise ApiError(409, "NO_ROSTER", "这个周期还没有班表")
        return 200, publish(conn, request, scope, period, version, body.expected_version, body.note)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_publish_auth(request, scope),
    )


@router.get("/wards/{ward_id}/periods/{period_id}/publications")
def publications(
    scope: ReadScope, period_id: uuid.UUID, db: Annotated[Database, Depends(database)]
) -> list[dict[str, Any]]:
    with db.tx_for_scope(scope) as conn:
        load_period(conn, scope.ward_id, period_id)
        rows = conn.execute(
            """
            SELECT p.version, p.kind, p.previous_version, p.changes, p.notify, p.note,
                   p.published_at, u.display_name AS published_by
            FROM roster_publication p JOIN app_user u ON u.id = p.published_by
            WHERE p.period_id = %s ORDER BY p.published_at, p.id
            """,
            (period_id,),
        ).fetchall()
    return [
        dict(r)
        | {
            "published_at": r["published_at"].isoformat(),
            "changed_cells": len(r["changes"]),
            **({"note": None} if scope.principal.is_nurse else {}),
        }
        for r in rows
    ]


@router.post("/wards/{ward_id}/periods/{period_id}/repairs", status_code=202)
def start_repair(
    request: Request, scope: WriteScope, key: IdempotencyKey, period_id: uuid.UUID, body: Repair
) -> JSONResponse:
    """Record the absence as leave and start a minimal-change repair (S10 AC-07)."""

    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        published = _published(period, body.expected_version)
        if body.end_date < body.start_date:
            raise ApiError(422, "VALIDATION_FAILED", "结束日期早于开始日期")
        _in_period(period, body.start_date, body.end_date)
        staff = conn.execute(
            "SELECT code FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
            (body.staff_id, scope.ward_id),
        ).fetchone()
        if staff is None:
            raise ApiError(422, "VALIDATION_FAILED", "本科室没有这名在册人员")
        conn.execute(
            """
            INSERT INTO period_request (id, tenant_id, ward_id, period_id, staff_id, kind,
                                        start_date, end_date, created_by)
            VALUES (%s, %s, %s, %s, %s, 'leave', %s, %s, %s)
            """,
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                period_id,
                body.staff_id,
                body.start_date,
                body.end_date,
                scope.principal.user_id,
            ),
        )
        conn.execute(
            "UPDATE schedule_period SET requests_version = requests_version + 1 WHERE id = %s",
            (period_id,),
        )
        period = load_period(conn, scope.ward_id, period_id)
        base = load_version(conn, period_id, published)
        dates = period_dates(period["start_date"], period["end_date"])
        cells = [
            {"staff_id": s, "date": d.isoformat(), "shift_code": code}
            for s, row in sorted(base["cells"].items())
            for d, code in zip(dates, row, strict=False)
            if code
        ]
        fixed = [
            c | {"reason": "published"} for c in cells if c["date"] < body.start_date.isoformat()
        ]
        fixed += [f for f in locked_cells(conn, period) if f["date"] >= body.start_date.isoformat()]
        row = create_job(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period=period,
            user_id=scope.principal.user_id,
            requested_time_limit=body.time_limit_s,
            kind="repair",
            fixed=fixed,
            baseline=cells,
            extra_rules=[REPAIR_RULE],
            repair={
                "staff": staff["code"],
                "start_date": body.start_date.isoformat(),
                "end_date": body.end_date.isoformat(),
                "base_version": published,
            },
        )
        audit.record(
            conn,
            request,
            scope,
            "roster.repair",
            "solve_job",
            str(row["id"]),
            {
                "staff": staff["code"],
                "start": body.start_date.isoformat(),
                "end": body.end_date.isoformat(),
            },
        )
        return 202, job_out(row, None)

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


@router.get("/wards/{ward_id}/periods/{period_id}/cover-candidates")
def get_cover_candidates(
    scope: ManagerReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    day: Annotated[date, Query(alias="date")],
    shift_code: Annotated[str, Query(max_length=16)],
    absent: Annotated[str, Query(max_length=64)],
) -> dict[str, Any]:
    """Single-person cover recommendation (S10 AC-12)."""
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        _in_period(period, day)
        base = _base_roster(conn, period)
        problem = validated(build(conn, scope.ward_id, period), "请先修正配置")
    if absent not in base["cells"]:
        raise ApiError(404, "STAFF_NOT_FOUND", "班表中没有这名人员")
    if shift_code not in {s.code for s in problem.shift_types}:
        raise ApiError(422, "VALIDATION_FAILED", "没有这个班种")
    roster = cells_to_roster(base["cells"], period["start_date"])
    return cover_candidates(problem, roster, day, shift_code, absent) | {"version": base["version"]}


@router.get("/wards/{ward_id}/periods/{period_id}/swap-candidates")
def get_swap_candidates(
    scope: ReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
    day: Annotated[date, Query(alias="date")],
    staff: Annotated[str | None, Query(max_length=64)] = None,
) -> dict[str, Any]:
    """Who can swap shifts with ``staff`` on ``date`` without breaking a hard rule (S10/S43).

    Bound nurses may query compliant swap colleagues for themselves on published rosters only
    (strictly masked, excluding cross-ward float-out/external-support slots).
    """
    day_iso = day.isoformat()
    ward_str = str(scope.ward_id)

    def _compute(conn: Conn, period: dict[str, Any], base: dict[str, Any], target_code: str):
        if target_code not in base["cells"]:
            raise ApiError(404, "STAFF_NOT_FOUND", "班表中没有这名人员")
        active_staff = load_staff(conn, scope.ward_id, include_archived=False)
        shift_by_code = {
            str(s["code"]): s for s in load_shift_types(conn, scope.ward_id, include_archived=True)
        }
        dates = period_dates(period["start_date"], period["end_date"])
        base_assignments = version_assignments(base, dates, scope.ward_id, shift_by_code, conn=conn)
        excluded_codes: set[str] = set()
        for item in base_assignments:
            if str(item.get("date")) != day_iso or str(item.get("slot") or "primary") != "primary":
                continue
            if item.get("is_external_support"):
                excluded_codes.add(str(item["staff"]))
                continue
            srv = item.get("service_scope")
            if (
                isinstance(srv, dict)
                and srv.get("level") == "ward"
                and str(srv.get("id") or "")
                and str(srv.get("id")) != ward_str
            ):
                excluded_codes.add(str(item["staff"]))
        staff_info = {
            str(s["code"]): {"staff_id": str(s["id"]), "staff_name": str(s["name"])}
            for s in active_staff
        }
        problem = validated(build(conn, scope.ward_id, period), "请先修正配置")
        roster = cells_to_roster(base["cells"], period["start_date"])
        return swap_candidates(
            problem,
            roster,
            day,
            target_code,
            excluded_staff=excluded_codes,
            staff_info=staff_info,
        ) | {"version": base["version"]}

    if scope.principal.is_nurse:
        if scope.principal.staff_id is None:
            raise ApiError(403, "STAFF_BINDING_REQUIRED", "请先完成本人实名绑定后再查询换班同事")
        with db.tx_for_scope(scope) as conn:
            period = load_period(conn, scope.ward_id, period_id)
            _in_period(period, day)
            if period.get("published_version") is None:
                raise ApiError(
                    409, "PERIOD_NOT_PUBLISHED", "该周期尚未发布班表，暂不能查询合规换班同事"
                )
            me_row = conn.execute(
                "SELECT code FROM staff WHERE id = %s AND ward_id = %s AND archived_at IS NULL",
                (scope.principal.staff_id, scope.ward_id),
            ).fetchone()
            if me_row is None:
                raise ApiError(403, "FORBIDDEN", "本人不在该病区在册名单中")
            own_code = str(me_row["code"])
            if staff is not None and staff.strip() and staff.strip() != own_code:
                raise ApiError(403, "FORBIDDEN", "仅可查询本人的合规换班同事")
            pub_ver = int(period["published_version"])

        # Evaluate hard rules (including colleagues' confidential pregnancy night bans) in a
        # controlled read-only worker tx; return only the masked candidate whitelist.
        with db.tx(
            scope.tenant_id,
            read_ward_ids=(scope.ward_id,),
            actor_role="worker",
        ) as wconn:
            wperiod = load_period(wconn, scope.ward_id, period_id)
            base = load_version(wconn, period_id, pub_ver)
            return _compute(wconn, wperiod, base, own_code)

    if not staff or not staff.strip():
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "请指定人员代号",
            errors=[{"path": "staff", "message": "管理角色查询换班同事必须提供 staff 参数"}],
        )
    target_code = staff.strip()
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        _in_period(period, day)
        base = _base_roster(conn, period)
        return _compute(conn, period, base, target_code)


@router.post("/wards/{ward_id}/periods/{period_id}/swaps")
def execute_swap(
    request: Request, scope: WriteScope, key: IdempotencyKey, period_id: uuid.UUID, body: Swap
) -> JSONResponse:
    """Head nurse executes an agreed swap: re-check, new version, publish (AC-14)."""

    def operation(conn: Conn) -> tuple[int, Any]:
        lock_config(conn, scope.ward_id)
        period = load_period(conn, scope.ward_id, period_id, lock=True)
        ensure_planned(period)
        published = _published(period, body.expected_version)
        if period["roster_version"] != published:
            raise ApiError(
                409,
                "UNPUBLISHED_CHANGES",
                "当前有未发布的修改",
                "请先发布或放弃未发布的修改，再执行换班",
            )
        _in_period(period, body.date)
        base = load_version(conn, period_id, published)
        base_cells = {s: list(row) for s, row in base["cells"].items()}
        if (
            body.staff_a not in base_cells
            or body.staff_b not in base_cells
            or body.staff_a == body.staff_b
        ):
            raise ApiError(422, "VALIDATION_FAILED", "换班的两个人必须是班表中的不同人员")

        dates = period_dates(period["start_date"], period["end_date"])
        day_iso = body.date.isoformat()
        active_staff = load_staff(conn, scope.ward_id, include_archived=False)
        staff_codes = {str(s["code"]) for s in active_staff}
        staff_id_by_code = {str(s["code"]): s["id"] for s in active_staff}
        shift_by_code = {
            str(s["code"]): s for s in load_shift_types(conn, scope.ward_id, include_archived=False)
        }
        base_assignments = version_assignments(base, dates, scope.ward_id, shift_by_code, conn=conn)
        parent_input_shifts = load_version_solve_input_shifts(conn, base)

        def _is_target_local_primary(item: dict[str, Any], scode: str) -> bool:
            if item.get("is_external_support"):
                return False
            if str(item["date"]) != day_iso or str(item.get("slot", "primary")) != "primary":
                return False
            sid = staff_id_by_code.get(scode)
            item_sid = item.get("staff_id")
            if sid is not None and item_sid is not None:
                return str(item_sid) == str(sid)
            return str(item["staff"]) == scode

        a_item = next(
            (a for a in base_assignments if _is_target_local_primary(a, body.staff_a)), None
        )
        b_item = next(
            (a for a in base_assignments if _is_target_local_primary(a, body.staff_b)), None
        )
        raw_next: list[dict[str, Any]] = [
            dict(a)
            for a in base_assignments
            if not (
                _is_target_local_primary(a, body.staff_a)
                or _is_target_local_primary(a, body.staff_b)
            )
        ]
        if b_item is not None:
            swapped_a: dict[str, Any] = {
                "staff": body.staff_a,
                "date": day_iso,
                "slot": "primary",
                "shift_code": str(b_item["shift_code"]),
                "service_scope": b_item.get("service_scope")
                or {"level": "ward", "id": str(scope.ward_id)},
            }
            if body.staff_a in staff_id_by_code:
                swapped_a["staff_id"] = str(staff_id_by_code[body.staff_a])
            raw_next.append(swapped_a)
        if a_item is not None:
            swapped_b: dict[str, Any] = {
                "staff": body.staff_b,
                "date": day_iso,
                "slot": "primary",
                "shift_code": str(a_item["shift_code"]),
                "service_scope": a_item.get("service_scope")
                or {"level": "ward", "id": str(scope.ward_id)},
            }
            if body.staff_b in staff_id_by_code:
                swapped_b["staff_id"] = str(staff_id_by_code[body.staff_b])
            raw_next.append(swapped_b)

        topology = ward_topology(conn, scope.ward_id)
        ward_depts = writable_ward_departments(conn, scope.principal)
        all_staff_id_by_code = {
            str(s["code"]): s["id"] for s in load_staff(conn, scope.ward_id, include_archived=True)
        }
        resolved_assignments = resolve_assignments(
            raw_next,
            ward_id=scope.ward_id,
            dates=dates,
            staff_codes=staff_codes | set(base_cells),
            shift_by_code=shift_by_code,
            principal=scope.principal,
            topology=topology,
            ward_departments=ward_depts,
            parent_assignments=base_assignments,
            source="swap",
            period_start=period["start_date"],
            preserve_unchanged_parent=True,
            mutated_slots={
                (body.staff_a, day_iso, "primary"),
                (body.staff_b, day_iso, "primary"),
            },
            parent_input_shifts=parent_input_shifts,
            staff_id_by_code=all_staff_id_by_code,
        )
        cells = project_primary_cells(
            resolved_assignments, dates, staff_codes=sorted(set(base_cells) | staff_codes)
        )
        check_support_authorizations(conn, scope.ward_id, {"assignments": resolved_assignments})
        snap = build(conn, scope.ward_id, period)
        problem = validated(snap, "请先修正配置")
        checked = validation(
            problem,
            cells_to_roster(cells, period["start_date"]),
            assignments=resolved_assignments,
            ward_id=scope.ward_id,
            conn=conn,
            unverified_historical_nights=snap.unverified_historical_nights,
        )
        if checked["hard_violations"]:
            problems = [
                f"{v['label']}：{v['staff'] or '全科'} {'、'.join(v['dates'])}"
                for v in checked["violations"][:20]
            ]
            raise ApiError(
                422,
                "SWAP_NOT_ALLOWED",
                "这次换班会违反必须遵守的规则",
                "；".join(problems),
                [{"path": "swap", "message": p} for p in problems],
            )
        input_row = store_input(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            snap=snap,
            detail="请先修正配置",
        )
        sources = {s: dict(d) for s, d in base["cell_sources"].items()}
        for s in (body.staff_a, body.staff_b):
            sources.setdefault(s, {})[day_iso] = "swap"
        dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
        version = insert_version(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period_id,
            source="swap",
            cells=cells,
            input_row=input_row,
            hard_violations=checked["hard_violations"],
            parent_version=published,
            cell_sources=sources,
            locks=base["locks"],
            created_by=scope.principal.user_id,
            note=body.note,
            change_authorization={
                "base_version": published,
                "assignments": [
                    {"staff": staff, "date": day_iso, "slot": "primary"}
                    for staff in (body.staff_a, body.staff_b)
                ],
            },
            assignments=resolved_assignments,
            has_multi_assignments=has_non_primary_or_multi(resolved_assignments),
            depends_on_period_id=dep.period_id if dep is not None else None,
            depends_on_version=dep.version if dep is not None else None,
            depends_on_published_version=dep.published_version if dep is not None else None,
            depends_on_fingerprint=dep.fingerprint if dep is not None else None,
        )
        assert move_head(conn, period_id, published, version)
        period = load_period(conn, scope.ward_id, period_id)
        return 200, publish(conn, request, scope, period, version, version, body.note)

    return run_write(
        request,
        scope,
        key,
        body.model_dump(mode="json"),
        operation,
        authorize=lambda _conn: _require_publish_auth(request, scope),
    )
