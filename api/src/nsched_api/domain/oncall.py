"""S36 (4C): tiered on-call definitions, rotation order, schedules, and event ledger domain."""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import NON_PC_CHANNELS, Principal, TenantScope, WardScope
from nsched_api.db import Conn, trusted
from nsched_api.domain.config import NON_INDEPENDENT_LABELS
from nsched_api.domain.notifications import dispatch_oncall_bcc
from nsched_api.domain.rule_governance import resolve_effective_governance
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

SHANGHAI = ZoneInfo("Asia/Shanghai")

TIER_TO_SCOPE_LEVEL: dict[str, str] = {
    "standby": "ward",
    "oncall_tier2": "department",
    "oncall_tier3": "campus",
}

SCOPE_LEVEL_TO_TIER: dict[str, str] = {v: k for k, v in TIER_TO_SCOPE_LEVEL.items()}

TIER_MANAGE_ROLES: dict[str, frozenset[str]] = {
    "standby": frozenset({"head_nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept"}),
    "oncall_tier2": frozenset({"dept_head_nurse", "nursing_dept"}),
    "oncall_tier3": frozenset({"nursing_dept"}),
}

TIER_ZH: dict[str, str] = {
    "standby": "病区备班",
    "oncall_tier2": "大科二值",
    "oncall_tier3": "院区三值",
}

DEFAULT_SEGMENTS: list[dict[str, Any]] = [{"start": "18:00", "end": "08:00", "day_offset": 0}]


def parse_hhmm(raw: str) -> time:
    parts = raw.strip().split(":")
    if len(parts) != 2:
        raise ApiError(422, "VALIDATION_FAILED", "时段格式必须为 HH:MM")
    try:
        hour, minute = int(parts[0]), int(parts[1])
        return time(hour=hour, minute=minute)
    except ValueError as exc:
        raise ApiError(422, "VALIDATION_FAILED", "时段格式无效") from exc


def normalize_segments(segments: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    raw = list(segments) if segments else list(DEFAULT_SEGMENTS)
    out: list[dict[str, Any]] = []
    for seg in raw:
        start = str(seg.get("start") or "").strip()
        end = str(seg.get("end") or "").strip()
        parse_hhmm(start)
        parse_hhmm(end)
        day_offset = int(seg.get("day_offset", 0))
        if day_offset not in (0, 1):
            raise ApiError(422, "VALIDATION_FAILED", "day_offset 仅支持 0 或 1")
        out.append({"start": start, "end": end, "day_offset": day_offset})
    return out


def expand_shift_window(
    duty_date: date, segments: Sequence[Mapping[str, Any]] | None
) -> tuple[datetime, datetime]:
    """Expand shift segments on ``duty_date`` in Asia/Shanghai into half-open [start, end)."""
    segs = normalize_segments(segments)
    starts: list[datetime] = []
    ends: list[datetime] = []
    for seg in segs:
        t_start = parse_hhmm(seg["start"])
        t_end = parse_hhmm(seg["end"])
        start_d = duty_date + timedelta(days=int(seg.get("day_offset", 0)))
        end_d = start_d + (timedelta(days=1) if t_end <= t_start else timedelta(days=0))
        starts.append(datetime.combine(start_d, t_start, tzinfo=SHANGHAI))
        ends.append(datetime.combine(end_d, t_end, tzinfo=SHANGHAI))
    return min(starts), max(ends)


def validate_tier_scope(tier: str, scope_level: str) -> None:
    expected = TIER_TO_SCOPE_LEVEL.get(tier)
    if expected is None or expected != scope_level:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "听班级别与组织范围不匹配",
            "standby 仅绑定 ward，oncall_tier2 仅绑定 department，oncall_tier3 仅绑定 campus",
        )


def require_oncall_manage(
    principal: Principal, tier: str, scope_level: str, scope_id: uuid.UUID
) -> None:
    validate_tier_scope(tier, scope_level)
    if principal.role not in TIER_MANAGE_ROLES[tier]:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权维护该级别听班")
    if not principal.can_manage_oncall_scope(scope_level, scope_id):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标组织范围的听班写权限")


def require_oncall_read(
    principal: Principal,
    scope_level: str,
    scope_id: uuid.UUID,
    *,
    allow_nurse_self: bool = False,
) -> None:
    if principal.is_nurse:
        if not allow_nurse_self:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前角色无权访问该组织范围")
        if scope_level != "ward" or scope_id not in principal.read_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标组织范围的访问权限")
        return
    if not principal.can_read_oncall_scope(scope_level, scope_id):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标组织范围的访问权限")


def _scope_columns(
    scope_level: str, scope_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    if scope_level == "ward":
        return scope_id, None, None
    if scope_level == "department":
        return None, scope_id, None
    return None, None, scope_id


def _audit_scope(principal: Principal, ward_id: uuid.UUID | None) -> WardScope | TenantScope:
    if ward_id is not None:
        return WardScope(principal, ward_id)
    return TenantScope(principal)


def resolve_scope_ward_ids(
    conn: Conn, tenant_id: uuid.UUID, scope_level: str, scope_id: uuid.UUID
) -> set[uuid.UUID]:
    if scope_level == "ward":
        rows = conn.execute(
            "SELECT id FROM ward WHERE tenant_id = %s AND id = %s",
            (tenant_id, scope_id),
        ).fetchall()
        return {r["id"] for r in rows}
    if scope_level == "department":
        rows = conn.execute(
            "SELECT id FROM ward WHERE tenant_id = %s AND department_id = %s",
            (tenant_id, scope_id),
        ).fetchall()
        return {r["id"] for r in rows}
    rows = conn.execute(
        """
        SELECT DISTINCT w.id
          FROM ward w
          LEFT JOIN ward_site ws ON ws.tenant_id = w.tenant_id AND ws.ward_id = w.id
          LEFT JOIN department d ON d.tenant_id = w.tenant_id AND d.id = w.department_id
         WHERE w.tenant_id = %s
           AND (ws.site_id = %s OR d.campus_id = %s)
        """,
        (tenant_id, scope_id, scope_id),
    ).fetchall()
    return {r["id"] for r in rows}


def _scope_name_map(conn: Conn, tenant_id: uuid.UUID) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for row in conn.execute(
        "SELECT id, name FROM ward WHERE tenant_id = %s", (tenant_id,)
    ).fetchall():
        out[("ward", str(row["id"]))] = str(row["name"])
    for row in conn.execute(
        "SELECT id, name FROM department WHERE tenant_id = %s", (tenant_id,)
    ).fetchall():
        out[("department", str(row["id"]))] = str(row["name"])
    for row in conn.execute(
        "SELECT id, name FROM site WHERE tenant_id = %s", (tenant_id,)
    ).fetchall():
        out[("campus", str(row["id"]))] = str(row["name"])
    return out


def _rotation_members_by_def(
    conn: Conn, def_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    if not def_ids:
        return {}
    rows = conn.execute(
        """
        SELECT m.id, m.definition_id, m.staff_id, m.staff_ward_id, m.group_name,
               m.sort_order, m.qualified, m.active,
               s.code AS staff_code, s.name AS staff_name, w.name AS ward_name
          FROM oncall_rotation_member m
          JOIN staff s ON s.id = m.staff_id AND s.tenant_id = m.tenant_id
          JOIN ward w ON w.id = m.staff_ward_id AND w.tenant_id = m.tenant_id
         WHERE m.definition_id = ANY(%s)
         ORDER BY m.sort_order ASC, m.id ASC
        """,
        (list(def_ids),),
    ).fetchall()
    grouped: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for r in rows:
        grouped.setdefault(r["definition_id"], []).append(
            {
                "id": str(r["id"]),
                "staff_id": str(r["staff_id"]),
                "staff_ward_id": str(r["staff_ward_id"]),
                "staff_code": r["staff_code"],
                "staff_name": r["staff_name"],
                "ward_name": r["ward_name"],
                "group_name": r["group_name"],
                "sort_order": int(r["sort_order"]),
                "qualified": bool(r["qualified"]),
                "active": bool(r["active"]),
            }
        )
    return grouped


def definition_out(
    row: Mapping[str, Any],
    members: Sequence[Mapping[str, Any]],
    scope_names: Mapping[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    s_level = str(row["scope_level"])
    s_id = str(row["scope_id"])
    return {
        "id": str(row["id"]),
        "tier": row["tier"],
        "scope_level": s_level,
        "scope_id": s_id,
        "scope_name": (scope_names or {}).get((s_level, s_id), s_id),
        "name": row["name"],
        "description": row["description"],
        "group_name": row["group_name"],
        "shift_code": row["shift_code"],
        "default_segments": list(row["default_segments"] or []),
        "rotation_enabled": bool(row["rotation_enabled"]),
        "active": bool(row["active"]),
        "version": int(row["version"]),
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
        "rotation_members": [dict(m) for m in members],
    }


def list_definitions(
    conn: Conn,
    principal: Principal,
    *,
    tier: str | None = None,
    scope_level: str | None = None,
    scope_id: uuid.UUID | None = None,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    if principal.is_nurse:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前角色无权查看听班配置管理")
    if scope_id is not None:
        eff_level = scope_level or (TIER_TO_SCOPE_LEVEL.get(tier) if tier else None)
        if eff_level is None:
            raise ApiError(422, "VALIDATION_FAILED", "指定 scope_id 时必须提供 scope_level 或 tier")
        require_oncall_read(principal, eff_level, scope_id)

    clauses = ["tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if tier:
        clauses.append("tier = %s")
        params.append(tier)
    if scope_level:
        clauses.append("scope_level = %s")
        params.append(scope_level)
    if scope_id is not None:
        clauses.append("scope_id = %s")
        params.append(scope_id)
    if not include_inactive:
        clauses.append("active = true")

    rows = conn.execute(
        trusted(
            f"SELECT * FROM oncall_definition WHERE {' AND '.join(clauses)} "
            "ORDER BY tier, scope_level, name, id"
        ),
        tuple(params),
    ).fetchall()
    members_map = _rotation_members_by_def(conn, [r["id"] for r in rows])
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return [definition_out(r, members_map.get(r["id"], ()), scope_names) for r in rows]


def create_definition(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    tier: str,
    scope_level: str,
    scope_id: uuid.UUID,
    name: str,
    description: str,
    group_name: str,
    shift_code: str,
    default_segments: Sequence[Mapping[str, Any]] | None,
    rotation_enabled: bool,
) -> dict[str, Any]:
    require_oncall_manage(principal, tier, scope_level, scope_id)
    ward_id, dept_id, campus_id = _scope_columns(scope_level, scope_id)
    segs = normalize_segments(default_segments)
    def_id = uuid7()
    row = conn.execute(
        """
        INSERT INTO oncall_definition
            (id, tenant_id, tier, scope_level, scope_id, ward_id, department_id, campus_id,
             name, description, group_name, shift_code, default_segments, rotation_enabled,
             created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            def_id,
            principal.tenant_id,
            tier,
            scope_level,
            scope_id,
            ward_id,
            dept_id,
            campus_id,
            name.strip(),
            description.strip(),
            group_name.strip() or "默认分组",
            shift_code.strip(),
            Jsonb(segs),
            rotation_enabled,
            principal.user_id,
        ),
    ).fetchone()
    assert row is not None
    audit.record(
        conn,
        request,
        _audit_scope(principal, ward_id),
        "oncall.definition.create",
        "oncall_definition",
        str(def_id),
        {"tier": tier, "scope_level": scope_level, "scope_id": str(scope_id)},
    )
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return definition_out(row, (), scope_names)


def _load_definition_for_write(
    conn: Conn, principal: Principal, definition_id: uuid.UUID
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM oncall_definition WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (definition_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班定义")
    require_oncall_manage(principal, row["tier"], row["scope_level"], row["scope_id"])
    return dict(row)


def update_definition(
    conn: Conn,
    request: Request,
    principal: Principal,
    definition_id: uuid.UUID,
    *,
    expected_version: int,
    updates: Mapping[str, Any],
) -> dict[str, Any]:
    row = _load_definition_for_write(conn, principal, definition_id)
    if int(row["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "听班定义已被他人修改，请刷新后重试",
            current_version=int(row["version"]),
        )
    name = str(updates["name"]).strip() if updates.get("name") is not None else row["name"]
    description = (
        str(updates["description"]).strip()
        if updates.get("description") is not None
        else row["description"]
    )
    group_name = (
        str(updates["group_name"]).strip() or "默认分组"
        if updates.get("group_name") is not None
        else row["group_name"]
    )
    shift_code = (
        str(updates["shift_code"]).strip()
        if updates.get("shift_code") is not None
        else row["shift_code"]
    )
    default_segments = (
        normalize_segments(updates["default_segments"])
        if updates.get("default_segments") is not None
        else row["default_segments"]
    )
    rotation_enabled = (
        bool(updates["rotation_enabled"])
        if updates.get("rotation_enabled") is not None
        else bool(row["rotation_enabled"])
    )
    active = bool(updates["active"]) if updates.get("active") is not None else bool(row["active"])

    updated = conn.execute(
        """
        UPDATE oncall_definition
           SET name = %s,
               description = %s,
               group_name = %s,
               shift_code = %s,
               default_segments = %s,
               rotation_enabled = %s,
               active = %s,
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        RETURNING *
        """,
        (
            name,
            description,
            group_name,
            shift_code,
            Jsonb(default_segments),
            rotation_enabled,
            active,
            definition_id,
            principal.tenant_id,
        ),
    ).fetchone()
    assert updated is not None
    audit.record(
        conn,
        request,
        _audit_scope(principal, updated["ward_id"]),
        "oncall.definition.update",
        "oncall_definition",
        str(definition_id),
        {"version": int(updated["version"]), "active": bool(updated["active"])},
    )
    members_map = _rotation_members_by_def(conn, [definition_id])
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return definition_out(updated, members_map.get(definition_id, ()), scope_names)


def replace_rotation_members(
    conn: Conn,
    request: Request,
    principal: Principal,
    definition_id: uuid.UUID,
    *,
    expected_version: int,
    members: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    row = _load_definition_for_write(conn, principal, definition_id)
    if int(row["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "听班定义已被他人修改，请刷新后重试",
            current_version=int(row["version"]),
        )
    allowed_wards = resolve_scope_ward_ids(
        conn, principal.tenant_id, row["scope_level"], row["scope_id"]
    )
    staff_ids = [uuid.UUID(str(m["staff_id"])) for m in members]
    if len(set(staff_ids)) != len(staff_ids):
        raise ApiError(422, "VALIDATION_FAILED", "轮转名单中存在重复人员")

    staff_ward_map: dict[uuid.UUID, uuid.UUID] = {}
    if staff_ids:
        s_rows = conn.execute(
            "SELECT id, ward_id FROM staff "
            "WHERE tenant_id = %s AND archived_at IS NULL AND id = ANY(%s)",
            (principal.tenant_id, staff_ids),
        ).fetchall()
        for sr in s_rows:
            staff_ward_map[sr["id"]] = sr["ward_id"]
        for sid in staff_ids:
            w_id = staff_ward_map.get(sid)
            if w_id is None or w_id not in allowed_wards:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "轮转成员必须为目标组织范围内的在册未归档人员",
                    f"staff_id={sid} 不属于目标组织范围",
                )

    conn.execute(
        "DELETE FROM oncall_rotation_member WHERE tenant_id = %s AND definition_id = %s",
        (principal.tenant_id, definition_id),
    )
    for idx, m in enumerate(members):
        sid = uuid.UUID(str(m["staff_id"]))
        conn.execute(
            """
            INSERT INTO oncall_rotation_member
                (id, tenant_id, definition_id, staff_id, staff_ward_id,
                 group_name, sort_order, qualified, active)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                principal.tenant_id,
                definition_id,
                sid,
                staff_ward_map[sid],
                str(m.get("group_name") or row["group_name"] or "默认分组").strip(),
                int(m.get("sort_order", idx)),
                bool(m.get("qualified", True)),
                bool(m.get("active", True)),
            ),
        )

    updated = conn.execute(
        """
        UPDATE oncall_definition
           SET version = version + 1, updated_at = now()
         WHERE id = %s AND tenant_id = %s
        RETURNING *
        """,
        (definition_id, principal.tenant_id),
    ).fetchone()
    assert updated is not None
    audit.record(
        conn,
        request,
        _audit_scope(principal, updated["ward_id"]),
        "oncall.rotation.update",
        "oncall_definition",
        str(definition_id),
        {"member_count": len(members), "version": int(updated["version"])},
    )
    members_map = _rotation_members_by_def(conn, [definition_id])
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return definition_out(updated, members_map.get(definition_id, ()), scope_names)


def _schedule_entry_out(
    row: Mapping[str, Any], scope_names: Mapping[tuple[str, str], str] | None = None
) -> dict[str, Any]:
    s_level = str(row["scope_level"])
    s_id = str(row["scope_id"])
    return {
        "id": str(row["id"]),
        "source_kind": "tiered_oncall_schedule",
        "source_schedule_entry_id": str(row["id"]),
        "definition_id": str(row["definition_id"]),
        "definition_name": row.get("definition_name", ""),
        "tier": row["tier"],
        "scope_level": s_level,
        "scope_id": s_id,
        "scope_name": (scope_names or {}).get((s_level, s_id), s_id),
        "duty_date": row["duty_date"].isoformat(),
        "staff_id": str(row["staff_id"]),
        "staff_ward_id": str(row["staff_ward_id"]),
        "staff_code": row.get("staff_code", ""),
        "staff_name": row.get("staff_name", ""),
        "shift_code": row["shift_code"],
        "segments": list(row["segments"] or []),
        "shift_start_at": row["shift_start_at"].astimezone(SHANGHAI).isoformat(),
        "shift_end_at": row["shift_end_at"].astimezone(SHANGHAI).isoformat(),
        "status": row["status"],
        "published_version": row["published_version"],
        "published_at": (
            row["published_at"].astimezone(SHANGHAI).isoformat()
            if row.get("published_at")
            else None
        ),
        "note": row.get("note"),
        "version": int(row["version"]),
    }


def _list_ward_standby_schedules(
    conn: Conn,
    principal: Principal,
    *,
    scope_id: uuid.UUID | None,
    date_from: date | None,
    date_to: date | None,
) -> list[dict[str, Any]]:
    if scope_id is not None:
        require_oncall_read(principal, "ward", scope_id, allow_nurse_self=True)
        ward_ids = [scope_id]
    else:
        ward_ids = sorted(principal.read_ward_ids)
    if not ward_ids:
        return []

    clauses = [
        "p.tenant_id = %s",
        "p.ward_id = ANY(%s)",
        "p.published_version IS NOT NULL",
    ]
    params: list[Any] = [principal.tenant_id, ward_ids]
    if date_from is not None:
        clauses.append("p.end_date >= %s")
        params.append(date_from)
    if date_to is not None:
        clauses.append("p.start_date <= %s")
        params.append(date_to)

    periods = conn.execute(
        trusted(
            f"""
            SELECT p.id AS period_id, p.ward_id, p.published_version, w.name AS ward_name,
                   rv.assignments
              FROM schedule_period p
              JOIN ward w ON w.id = p.ward_id AND w.tenant_id = p.tenant_id
              JOIN roster_version rv
                ON rv.tenant_id = p.tenant_id
               AND rv.period_id = p.id
               AND rv.version = p.published_version
             WHERE {" AND ".join(clauses)}
             ORDER BY p.start_date ASC, p.ward_id ASC
            """
        ),
        tuple(params),
    ).fetchall()

    staff_rows = conn.execute(
        "SELECT id, ward_id, code, name FROM staff WHERE tenant_id = %s AND ward_id = ANY(%s)",
        (principal.tenant_id, ward_ids),
    ).fetchall()
    staff_by_ward_code = {(r["ward_id"], r["code"]): r for r in staff_rows}

    st_rows = conn.execute(
        "SELECT ward_id, code, segments FROM shift_type "
        "WHERE tenant_id = %s AND ward_id = ANY(%s) "
        "ORDER BY (archived_at IS NULL) DESC, version DESC",
        (principal.tenant_id, ward_ids),
    ).fetchall()
    st_segs: dict[tuple[uuid.UUID, str], list[dict[str, Any]]] = {}
    for sr in st_rows:
        st_segs.setdefault((sr["ward_id"], sr["code"]), list(sr["segments"] or []))

    items: list[dict[str, Any]] = []
    for p in periods:
        assignments = p["assignments"] or []
        for a in assignments:
            if str(a.get("slot") or "primary") != "standby":
                continue
            d_str = str(a.get("date") or "")
            if not d_str:
                continue
            d_val = date.fromisoformat(d_str)
            if date_from is not None and d_val < date_from:
                continue
            if date_to is not None and d_val > date_to:
                continue
            st_info = staff_by_ward_code.get((p["ward_id"], str(a.get("staff") or "")))
            if st_info is None:
                continue
            if principal.is_nurse and principal.staff_id != st_info["id"]:
                continue
            shift_code = str(a.get("shift_code") or "")
            segs = a.get("segments") or st_segs.get((p["ward_id"], shift_code)) or DEFAULT_SEGMENTS
            start_at, end_at = expand_shift_window(d_val, segs)
            items.append(
                {
                    "id": str(
                        a.get("assignment_id") or f"{p['period_id']}:{st_info['code']}:{d_str}"
                    ),
                    "source_kind": "ward_roster_assignment",
                    "source_ward_id": str(p["ward_id"]),
                    "source_period_id": str(p["period_id"]),
                    "source_roster_version": int(p["published_version"]),
                    "source_assignment_id": str(
                        a.get("assignment_id") or f"standby:{st_info['code']}:{d_str}"
                    ),
                    "tier": "standby",
                    "scope_level": "ward",
                    "scope_id": str(p["ward_id"]),
                    "scope_name": p["ward_name"],
                    "duty_date": d_str,
                    "staff_id": str(st_info["id"]),
                    "staff_ward_id": str(st_info["ward_id"]),
                    "staff_code": st_info["code"],
                    "staff_name": st_info["name"],
                    "shift_code": shift_code,
                    "segments": list(segs),
                    "shift_start_at": start_at.isoformat(),
                    "shift_end_at": end_at.isoformat(),
                    "status": "published",
                    "published_version": int(p["published_version"]),
                }
            )
    items.sort(key=lambda x: (x["duty_date"], x["staff_code"], x["id"]))
    return items


def list_schedules(
    conn: Conn,
    principal: Principal,
    *,
    tier: str | None = None,
    scope_level: str | None = None,
    scope_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    if tier == "standby" or scope_level == "ward":
        return _list_ward_standby_schedules(
            conn, principal, scope_id=scope_id, date_from=date_from, date_to=date_to
        )

    if scope_id is not None:
        eff_level = scope_level or (TIER_TO_SCOPE_LEVEL.get(tier) if tier else None)
        if eff_level is None:
            raise ApiError(422, "VALIDATION_FAILED", "指定 scope_id 时必须提供 scope_level 或 tier")
        require_oncall_read(principal, eff_level, scope_id, allow_nurse_self=False)

    clauses = ["e.tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if tier:
        clauses.append("e.tier = %s")
        params.append(tier)
    if scope_level:
        clauses.append("e.scope_level = %s")
        params.append(scope_level)
    if scope_id is not None:
        clauses.append("e.scope_id = %s")
        params.append(scope_id)
    if date_from is not None:
        clauses.append("e.duty_date >= %s")
        params.append(date_from)
    if date_to is not None:
        clauses.append("e.duty_date <= %s")
        params.append(date_to)
    if status:
        clauses.append("e.status = %s")
        params.append(status)

    rows = conn.execute(
        trusted(
            f"""
            SELECT e.*, d.name AS definition_name, s.code AS staff_code, s.name AS staff_name
              FROM oncall_schedule_entry e
              JOIN oncall_definition d ON d.id = e.definition_id AND d.tenant_id = e.tenant_id
              JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id
             WHERE {" AND ".join(clauses)}
             ORDER BY e.duty_date ASC, e.tier ASC, s.code ASC, e.id ASC
            """
        ),
        tuple(params),
    ).fetchall()
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return [_schedule_entry_out(r, scope_names) for r in rows]


def _validate_oncall_entry_eligibility(
    conn: Conn,
    principal: Principal,
    *,
    defn: Mapping[str, Any],
    staff_id: uuid.UUID,
    duty_date: date,
    allowed_wards: set[uuid.UUID],
    on_publish: bool = False,
) -> dict[str, Any]:
    """P0-03 unified server-side eligibility & restriction check for manual add and publish."""
    err_status = 409 if on_publish else 422
    if not defn.get("active"):
        raise ApiError(err_status, "ONCALL_DEFINITION_INACTIVE", "该听班定义已停用，无法安排或发布")

    st = conn.execute(
        "SELECT id, ward_id, code, name, labels, archived_at "
        "FROM staff WHERE tenant_id = %s AND id = %s",
        (principal.tenant_id, staff_id),
    ).fetchone()
    if st is None or st["archived_at"] is not None or st["ward_id"] not in allowed_wards:
        raise ApiError(
            err_status,
            "ONCALL_STAFF_INELIGIBLE",
            "所选人员已归档或不在该组织范围的在册名单内",
        )

    gov = resolve_effective_governance(conn, principal.tenant_id, st["ward_id"])
    gov_eff = {k: item["value"] for k, item in gov["effective"].items()}

    if bool(gov_eff.get("independent_duty_check_enabled", True)):
        labels = set(st.get("labels") or ())
        if labels & NON_INDEPENDENT_LABELS:
            raise ApiError(
                err_status,
                "ONCALL_STAFF_NOT_QUALIFIED",
                f"人员 {st['code']} 不具备独立听班值班资质",
            )

    rot_rows = conn.execute(
        "SELECT staff_id, qualified, active FROM oncall_rotation_member "
        "WHERE tenant_id = %s AND definition_id = %s",
        (principal.tenant_id, defn["id"]),
    ).fetchall()
    requires_rotation = defn.get("tier") in ("oncall_tier2", "oncall_tier3") and bool(
        defn.get("rotation_enabled", True)
    )
    if rot_rows or requires_rotation:
        rot_by_staff = {r["staff_id"]: r for r in rot_rows}
        member_row = rot_by_staff.get(staff_id)
        if member_row is None or not member_row["active"] or not member_row["qualified"]:
            raise ApiError(
                err_status,
                "ONCALL_STAFF_NOT_QUALIFIED",
                f"人员 {st['code']} 未在启用且合格的听班轮转名单内",
            )

    if bool(gov_eff.get("pregnancy_prohibition_enabled", True)):
        restricted = conn.execute(
            "SELECT staff_code FROM effective_ward_restriction_windows(%s, %s, %s) "
            "WHERE staff_code = %s LIMIT 1",
            (st["ward_id"], duty_date, duty_date, st["code"]),
        ).fetchone()
        if restricted is not None:
            # Always desensitize restriction reason for roles without pregnancy privacy view
            # (and never leak sensitive pregnancy/lactation details or dates in API errors).
            raise ApiError(
                409 if on_publish else 422,
                "ONCALL_STAFF_RESTRICTED",
                f"人员 {st['code']} 在 {duty_date.isoformat()} 存在受限班次禁排，不可安排该听班",
            )

    return dict(st)


def generate_schedules(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    definition_id: uuid.UUID,
    date_from: date,
    date_to: date,
    group_name: str | None = None,
    overwrite_drafts: bool = False,
) -> dict[str, Any]:
    if date_to < date_from:
        raise ApiError(422, "VALIDATION_FAILED", "结束日期不能早于开始日期")
    if (date_to - date_from).days > 62:
        raise ApiError(422, "VALIDATION_FAILED", "单次生成听班草案跨度不能超过 62 天")

    defn = _load_definition_for_write(conn, principal, definition_id)
    if defn["tier"] == "standby":
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "备班随病区周排班发布生效，请在大科二值或院区三值下生成独立听班草案",
        )
    if not defn["active"]:
        raise ApiError(422, "VALIDATION_FAILED", "该听班定义已停用")

    allowed_wards = resolve_scope_ward_ids(
        conn, principal.tenant_id, defn["scope_level"], defn["scope_id"]
    )
    m_clauses = [
        "m.tenant_id = %s",
        "m.definition_id = %s",
        "m.active = true",
        "m.qualified = true",
        "s.archived_at IS NULL",
    ]
    m_params: list[Any] = [principal.tenant_id, definition_id]
    if group_name:
        m_clauses.append("m.group_name = %s")
        m_params.append(group_name.strip())
    members = conn.execute(
        trusted(
            f"SELECT m.* FROM oncall_rotation_member m "
            f"JOIN staff s ON s.id = m.staff_id AND s.tenant_id = m.tenant_id "
            f"AND s.ward_id = m.staff_ward_id "
            f"WHERE {' AND '.join(m_clauses)} "
            "ORDER BY m.sort_order ASC, m.id ASC"
        ),
        tuple(m_params),
    ).fetchall()
    if not members:
        raise ApiError(422, "VALIDATION_FAILED", "轮转名单为空，请先配置合格的值班人员")

    if overwrite_drafts:
        conn.execute(
            """
            UPDATE oncall_schedule_entry
               SET status = 'superseded', version = version + 1, updated_at = now()
             WHERE tenant_id = %s
               AND definition_id = %s
               AND duty_date BETWEEN %s AND %s
               AND status = 'draft'
            """,
            (principal.tenant_id, definition_id, date_from, date_to),
        )

    created_ids: list[uuid.UUID] = []
    segs = normalize_segments(defn["default_segments"])
    day_count = (date_to - date_from).days + 1
    for idx in range(day_count):
        duty_d = date_from + timedelta(days=idx)
        chosen_member: dict[str, Any] | None = None
        for offset in range(len(members)):
            cand = members[(idx + offset) % len(members)]
            try:
                _validate_oncall_entry_eligibility(
                    conn,
                    principal,
                    defn=defn,
                    staff_id=cand["staff_id"],
                    duty_date=duty_d,
                    allowed_wards=allowed_wards,
                    on_publish=False,
                )
            except ApiError:
                continue
            chosen_member = cand
            break
        if chosen_member is None:
            raise ApiError(
                422,
                "ONCALL_NO_ELIGIBLE_STAFF",
                f"{duty_d.isoformat()} 无符合值班资质且未受限的轮转人员",
            )
        member = chosen_member
        exists = conn.execute(
            """
            SELECT id FROM oncall_schedule_entry
             WHERE tenant_id = %s AND definition_id = %s
               AND duty_date = %s AND staff_id = %s
               AND status IN ('draft', 'published')
            """,
            (principal.tenant_id, definition_id, duty_d, member["staff_id"]),
        ).fetchone()
        if exists is not None:
            continue
        start_at, end_at = expand_shift_window(duty_d, segs)
        eid = uuid7()
        conn.execute(
            """
            INSERT INTO oncall_schedule_entry
                (id, tenant_id, definition_id, tier, scope_level, scope_id,
                 department_id, campus_id, duty_date, staff_id, staff_ward_id,
                 shift_code, segments, shift_start_at, shift_end_at, status, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'draft', %s)
            """,
            (
                eid,
                principal.tenant_id,
                definition_id,
                defn["tier"],
                defn["scope_level"],
                defn["scope_id"],
                defn["department_id"],
                defn["campus_id"],
                duty_d,
                member["staff_id"],
                member["staff_ward_id"],
                defn["shift_code"],
                Jsonb(segs),
                start_at,
                end_at,
                principal.user_id,
            ),
        )
        created_ids.append(eid)

    audit.record(
        conn,
        request,
        TenantScope(principal),
        "oncall.schedule.generate",
        "oncall_definition",
        str(definition_id),
        {
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "generated_count": len(created_ids),
        },
    )

    entries: list[dict[str, Any]] = []
    if created_ids:
        rows = conn.execute(
            """
            SELECT e.*, d.name AS definition_name, s.code AS staff_code, s.name AS staff_name
              FROM oncall_schedule_entry e
              JOIN oncall_definition d ON d.id = e.definition_id AND d.tenant_id = e.tenant_id
              JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id
             WHERE e.id = ANY(%s)
             ORDER BY e.duty_date ASC, e.id ASC
            """,
            (created_ids,),
        ).fetchall()
        scope_names = _scope_name_map(conn, principal.tenant_id)
        entries = [_schedule_entry_out(r, scope_names) for r in rows]
    return {"generated_count": len(created_ids), "entries": entries}


def upsert_schedule_entry(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    definition_id: uuid.UUID,
    duty_date: date,
    staff_id: uuid.UUID,
    shift_code: str | None = None,
    segments: Sequence[Mapping[str, Any]] | None = None,
    note: str | None = None,
    entry_id: uuid.UUID | None = None,
    expected_version: int | None = None,
) -> tuple[int, dict[str, Any]]:
    defn = _load_definition_for_write(conn, principal, definition_id)
    if defn["tier"] == "standby":
        raise ApiError(422, "VALIDATION_FAILED", "备班请通过病区排班维护")
    allowed_wards = resolve_scope_ward_ids(
        conn, principal.tenant_id, defn["scope_level"], defn["scope_id"]
    )
    st = _validate_oncall_entry_eligibility(
        conn,
        principal,
        defn=defn,
        staff_id=staff_id,
        duty_date=duty_date,
        allowed_wards=allowed_wards,
        on_publish=False,
    )

    eff_code = (shift_code or defn["shift_code"]).strip()
    eff_segs = normalize_segments(segments if segments is not None else defn["default_segments"])
    start_at, end_at = expand_shift_window(duty_date, eff_segs)

    if entry_id is not None:
        existing = conn.execute(
            "SELECT * FROM oncall_schedule_entry WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (entry_id, principal.tenant_id),
        ).fetchone()
        if existing is None:
            raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班排班条目")
        if existing["status"] != "draft":
            raise ApiError(
                409, "ONCALL_INVALID_STATE_TRANSITION", "已发布或已替代的排班条目不可直接修改"
            )
        if expected_version is not None and int(existing["version"]) != expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "听班排班条目已被他人修改，请刷新后重试",
                current_version=int(existing["version"]),
            )
        row = conn.execute(
            """
            UPDATE oncall_schedule_entry
               SET duty_date = %s,
                   staff_id = %s,
                   staff_ward_id = %s,
                   shift_code = %s,
                   segments = %s,
                   shift_start_at = %s,
                   shift_end_at = %s,
                   note = %s,
                   version = version + 1,
                   updated_at = now()
             WHERE id = %s AND tenant_id = %s
            RETURNING *
            """,
            (
                duty_date,
                staff_id,
                st["ward_id"],
                eff_code,
                Jsonb(eff_segs),
                start_at,
                end_at,
                note,
                entry_id,
                principal.tenant_id,
            ),
        ).fetchone()
        assert row is not None
        status_code = 200
        action = "oncall.schedule.update"
    else:
        eid = uuid7()
        row = conn.execute(
            """
            INSERT INTO oncall_schedule_entry
                (id, tenant_id, definition_id, tier, scope_level, scope_id,
                 department_id, campus_id, duty_date, staff_id, staff_ward_id,
                 shift_code, segments, shift_start_at, shift_end_at, status, note, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'draft', %s, %s)
            RETURNING *
            """,
            (
                eid,
                principal.tenant_id,
                definition_id,
                defn["tier"],
                defn["scope_level"],
                defn["scope_id"],
                defn["department_id"],
                defn["campus_id"],
                duty_date,
                staff_id,
                st["ward_id"],
                eff_code,
                Jsonb(eff_segs),
                start_at,
                end_at,
                note,
                principal.user_id,
            ),
        ).fetchone()
        assert row is not None
        status_code = 201
        action = "oncall.schedule.create"

    audit.record(
        conn,
        request,
        TenantScope(principal),
        action,
        "oncall_schedule_entry",
        str(row["id"]),
        {"duty_date": duty_date.isoformat(), "tier": defn["tier"]},
    )
    enriched = dict(row)
    enriched["definition_name"] = defn["name"]
    enriched["staff_code"] = st["code"]
    enriched["staff_name"] = st["name"]
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return status_code, _schedule_entry_out(enriched, scope_names)


def publish_schedules(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    tier: str,
    scope_level: str,
    scope_id: uuid.UUID,
    date_from: date,
    date_to: date,
    definition_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    if tier == "standby":
        raise ApiError(422, "VALIDATION_FAILED", "备班随病区周排班发布生效")
    require_oncall_manage(principal, tier, scope_level, scope_id)
    if date_to < date_from:
        raise ApiError(422, "VALIDATION_FAILED", "结束日期不能早于开始日期")

    clauses = [
        "tenant_id = %s",
        "tier = %s",
        "scope_level = %s",
        "scope_id = %s",
        "duty_date BETWEEN %s AND %s",
        "status = 'draft'",
    ]
    params: list[Any] = [principal.tenant_id, tier, scope_level, scope_id, date_from, date_to]
    if definition_id is not None:
        clauses.append("definition_id = %s")
        params.append(definition_id)

    drafts = conn.execute(
        trusted(
            f"SELECT * FROM oncall_schedule_entry WHERE {' AND '.join(clauses)} "
            "ORDER BY duty_date ASC, id ASC FOR UPDATE"
        ),
        tuple(params),
    ).fetchall()
    if not drafts:
        raise ApiError(409, "ONCALL_NOT_FOUND", "选定日期范围内没有可发布的听班草案")

    # P0-03: Revalidate every draft entry before publish (archive/scope/qual/restriction)
    allowed_wards = resolve_scope_ward_ids(conn, principal.tenant_id, scope_level, scope_id)
    def_ids = sorted({d["definition_id"] for d in drafts})
    def_rows = conn.execute(
        "SELECT * FROM oncall_definition WHERE tenant_id = %s AND id = ANY(%s)",
        (principal.tenant_id, def_ids),
    ).fetchall()
    def_by_id = {r["id"]: r for r in def_rows}
    for draft in drafts:
        defn = def_by_id.get(draft["definition_id"])
        if defn is None:
            raise ApiError(409, "ONCALL_DEFINITION_INACTIVE", "听班定义不存在或无权访问")
        _validate_oncall_entry_eligibility(
            conn,
            principal,
            defn=defn,
            staff_id=draft["staff_id"],
            duty_date=draft["duty_date"],
            allowed_wards=allowed_wards,
            on_publish=True,
        )

    ver_row = conn.execute(
        """
        SELECT coalesce(max(published_version), 0) AS max_ver
          FROM oncall_schedule_entry
         WHERE tenant_id = %s AND tier = %s AND scope_level = %s AND scope_id = %s
        """,
        (principal.tenant_id, tier, scope_level, scope_id),
    ).fetchone()
    next_ver = int(ver_row["max_ver"] if ver_row else 0) + 1

    draft_ids = [d["id"] for d in drafts]
    conn.execute(
        """
        UPDATE oncall_schedule_entry
           SET status = 'published',
               published_version = %s,
               published_by = %s,
               published_at = now(),
               version = version + 1,
               updated_at = now()
         WHERE id = ANY(%s) AND tenant_id = %s
        """,
        (next_ver, principal.user_id, draft_ids, principal.tenant_id),
    )

    rows = conn.execute(
        """
        SELECT e.*, d.name AS definition_name, s.code AS staff_code, s.name AS staff_name
          FROM oncall_schedule_entry e
          JOIN oncall_definition d ON d.id = e.definition_id AND d.tenant_id = e.tenant_id
          JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id
         WHERE e.id = ANY(%s)
         ORDER BY e.duty_date ASC, e.id ASC
        """,
        (draft_ids,),
    ).fetchall()

    # Per-recipient BCC grouped by staff
    by_staff: dict[uuid.UUID, list[Mapping[str, Any]]] = {}
    for r in rows:
        by_staff.setdefault(r["staff_id"], []).append(r)

    tier_label = TIER_ZH.get(tier, tier)
    recipients: list[dict[str, Any]] = []
    for sid, staff_entries in by_staff.items():
        first = staff_entries[0]
        dates_str = "、".join(e["duty_date"].isoformat() for e in staff_entries[:5])
        recipients.append(
            {
                "recipient_staff_id": sid,
                "staff_ward_id": first["staff_ward_id"],
                "title": f"{tier_label}排班发布通知（v{next_ver}）",
                "body": (
                    f"您被安排于 {dates_str} 担任{tier_label}"
                    f"（{first['shift_code']}），请留意值班时段。"
                ),
                "payload": {
                    "tier": tier,
                    "scope_level": scope_level,
                    "scope_id": str(scope_id),
                    "published_version": next_ver,
                    "dates": [e["duty_date"].isoformat() for e in staff_entries],
                },
            }
        )

    notif_summary = dispatch_oncall_bcc(
        conn,
        tenant_id=principal.tenant_id,
        recipients=recipients,
        event_type="oncall_published",
        ref_type="oncall_schedule",
        ref_id=f"{scope_id}:{next_ver}",
        created_by=principal.user_id,
    )

    audit.record(
        conn,
        request,
        TenantScope(principal),
        "oncall.schedule.publish",
        "oncall_schedule",
        f"{scope_id}:{next_ver}",
        {
            "tier": tier,
            "scope_level": scope_level,
            "scope_id": str(scope_id),
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "published_count": len(rows),
            "published_version": next_ver,
        },
    )

    scope_names = _scope_name_map(conn, principal.tenant_id)
    return {
        "published_count": len(rows),
        "published_version": next_ver,
        "notification_summary": notif_summary,
        "entries": [_schedule_entry_out(r, scope_names) for r in rows],
    }


def _to_shanghai(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI)


def _lock_staff_oncall(conn: Conn, staff_id: uuid.UUID) -> None:
    row = conn.execute(
        "SELECT staff_lineage_lock_key(%s) AS lock_key",
        (staff_id,),
    ).fetchone()
    lock_key = row["lock_key"] if row and row["lock_key"] is not None else staff_id
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('oncall_staff:' || %s, 0))",
        (str(lock_key),),
    )


def check_oncall_duty_conflict(
    conn: Conn,
    staff_id: uuid.UUID,
    check_at: datetime,
    *,
    exclude_event_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT check_staff_oncall_duty_conflict(%s, %s, %s) AS conflict",
        (staff_id, check_at, exclude_event_id),
    ).fetchone()
    if row is None or row["conflict"] is None:
        return None
    return dict(row["conflict"])


def event_out(
    row: Mapping[str, Any],
    scope_names: Mapping[tuple[str, str], str] | None = None,
    *,
    is_nurse: bool = False,
) -> dict[str, Any]:
    s_level = str(row["scope_level"])
    s_id = str(row["scope_id"])
    base: dict[str, Any] = {
        "id": str(row["id"]),
        "tier": row["tier"],
        "scope_level": s_level,
        "scope_id": s_id,
        "scope_name": (scope_names or {}).get((s_level, s_id), s_id),
        "staff_id": str(row["staff_id"]),
        "staff_ward_id": str(row["staff_ward_id"]),
        "staff_code": row.get("staff_code", ""),
        "staff_name": row.get("staff_name", ""),
        "duty_date": row["duty_date"].isoformat(),
        "source_kind": row["source_kind"],
        "shift_code": row["shift_code"],
        "shift_start_at": row["shift_start_at"].astimezone(SHANGHAI).isoformat(),
        "shift_end_at": row["shift_end_at"].astimezone(SHANGHAI).isoformat(),
        "status": row["status"],
        "call_reason": row["call_reason"],
        "called_at": row["called_at"].astimezone(SHANGHAI).isoformat(),
        "arrived_at": (
            row["arrived_at"].astimezone(SHANGHAI).isoformat() if row.get("arrived_at") else None
        ),
        "arrival_note": row.get("arrival_note"),
        "handed_over_at": (
            row["handed_over_at"].astimezone(SHANGHAI).isoformat()
            if row.get("handed_over_at")
            else None
        ),
        "handover_note": row.get("handover_note"),
        "actual_on_duty_minutes": row.get("actual_on_duty_minutes"),
        "cancelled_at": (
            row["cancelled_at"].astimezone(SHANGHAI).isoformat()
            if row.get("cancelled_at")
            else None
        ),
        "cancel_reason": row.get("cancel_reason"),
        "version": int(row["version"]),
        "created_at": row["created_at"].astimezone(SHANGHAI).isoformat(),
        "updated_at": row["updated_at"].astimezone(SHANGHAI).isoformat(),
    }
    if not is_nurse:
        base.update(
            {
                "source_ward_id": str(row["source_ward_id"]) if row.get("source_ward_id") else None,
                "source_period_id": (
                    str(row["source_period_id"]) if row.get("source_period_id") else None
                ),
                "source_roster_version": row.get("source_roster_version"),
                "source_assignment_id": row.get("source_assignment_id"),
                "source_schedule_entry_id": (
                    str(row["source_schedule_entry_id"])
                    if row.get("source_schedule_entry_id")
                    else None
                ),
                "called_by": str(row["called_by"]),
                "arrived_by": str(row["arrived_by"]) if row.get("arrived_by") else None,
                "handed_over_by": (
                    str(row["handed_over_by"]) if row.get("handed_over_by") else None
                ),
                "cancelled_by": str(row["cancelled_by"]) if row.get("cancelled_by") else None,
            }
        )
    return base


def _fetch_event_enriched(conn: Conn, event_id: uuid.UUID) -> Mapping[str, Any]:
    row = conn.execute(
        """
        SELECT e.*, s.code AS staff_code, s.name AS staff_name
          FROM oncall_event e
          JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id
         WHERE e.id = %s
        """,
        (event_id,),
    ).fetchone()
    assert row is not None
    return row


def create_event(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    source_kind: str,
    called_at: datetime,
    call_reason: str = "",
    source_schedule_entry_id: uuid.UUID | None = None,
    source_ward_id: uuid.UUID | None = None,
    source_period_id: uuid.UUID | None = None,
    source_roster_version: int | None = None,
    source_assignment_id: str | None = None,
) -> dict[str, Any]:
    called_ts = _to_shanghai(called_at)

    if source_kind == "tiered_oncall_schedule":
        if source_schedule_entry_id is None:
            raise ApiError(422, "VALIDATION_FAILED", "必须提供 source_schedule_entry_id")
        sched = conn.execute(
            "SELECT * FROM oncall_schedule_entry WHERE id = %s AND tenant_id = %s",
            (source_schedule_entry_id, principal.tenant_id),
        ).fetchone()
        if sched is None:
            raise ApiError(404, "ONCALL_NOT_FOUND", "未找到目标听班排班记录")
        require_oncall_manage(principal, sched["tier"], sched["scope_level"], sched["scope_id"])
        if sched["status"] != "published":
            raise ApiError(409, "ONCALL_SHIFT_NOT_PUBLISHED", "该听班班次尚未发布，不可发起呼叫")
        tier = sched["tier"]
        scope_level = sched["scope_level"]
        scope_id = sched["scope_id"]
        ward_id = None
        dept_id = sched["department_id"]
        campus_id = sched["campus_id"]
        staff_id = sched["staff_id"]
        staff_ward_id = sched["staff_ward_id"]
        duty_date = sched["duty_date"]
        shift_code = sched["shift_code"]
        shift_start_at = sched["shift_start_at"].astimezone(SHANGHAI)
        shift_end_at = sched["shift_end_at"].astimezone(SHANGHAI)
        src_ward_id = None
        src_period_id = None
        src_ver = None
        src_assign_id = None
        src_sched_id = sched["id"]
    elif source_kind == "ward_roster_assignment":
        if source_ward_id is None or source_period_id is None or not source_assignment_id:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "病区备班呼叫必须提供 source_ward_id、source_period_id 与 source_assignment_id",
            )
        require_oncall_manage(principal, "standby", "ward", source_ward_id)
        period = conn.execute(
            "SELECT * FROM schedule_period WHERE id = %s AND ward_id = %s AND tenant_id = %s",
            (source_period_id, source_ward_id, principal.tenant_id),
        ).fetchone()
        if period is None:
            raise ApiError(404, "ONCALL_NOT_FOUND", "未找到目标排班周期")
        pub_ver = period["published_version"]
        if pub_ver is None:
            raise ApiError(
                409, "ONCALL_SHIFT_NOT_PUBLISHED", "该病区排班周期尚未发布，不可发起呼叫"
            )
        if source_roster_version is not None and source_roster_version != int(pub_ver):
            raise ApiError(409, "ONCALL_SHIFT_NOT_PUBLISHED", "目标班表版本不是当前已发布版本")
        rv = conn.execute(
            "SELECT assignments FROM roster_version "
            "WHERE tenant_id = %s AND period_id = %s AND version = %s",
            (principal.tenant_id, source_period_id, int(pub_ver)),
        ).fetchone()
        if rv is None or not rv["assignments"]:
            raise ApiError(404, "ONCALL_NOT_FOUND", "未找到已发布备班安排")
        matched = None
        for a in rv["assignments"]:
            if (
                str(a.get("slot") or "primary") == "standby"
                and str(a.get("assignment_id") or "") == source_assignment_id
            ):
                matched = a
                break
        if matched is None:
            raise ApiError(404, "ONCALL_NOT_FOUND", "未找到对应的已发布备班安排")
        st = conn.execute(
            "SELECT id, ward_id FROM staff WHERE tenant_id = %s AND ward_id = %s AND code = %s",
            (principal.tenant_id, source_ward_id, str(matched["staff"])),
        ).fetchone()
        if st is None:
            raise ApiError(404, "ONCALL_NOT_FOUND", "未找到备班对应的人员记录")
        duty_date = date.fromisoformat(str(matched["date"]))
        shift_code = str(matched["shift_code"])
        segs = matched.get("segments")
        if not segs:
            st_type = conn.execute(
                "SELECT segments FROM shift_type "
                "WHERE tenant_id = %s AND ward_id = %s AND code = %s "
                "ORDER BY (archived_at IS NULL) DESC, version DESC LIMIT 1",
                (principal.tenant_id, source_ward_id, shift_code),
            ).fetchone()
            segs = st_type["segments"] if st_type and st_type["segments"] else DEFAULT_SEGMENTS
        shift_start_at, shift_end_at = expand_shift_window(duty_date, segs)
        tier = "standby"
        scope_level = "ward"
        scope_id = source_ward_id
        ward_id = source_ward_id
        dept_id = None
        campus_id = None
        staff_id = st["id"]
        staff_ward_id = st["ward_id"]
        src_ward_id = source_ward_id
        src_period_id = source_period_id
        src_ver = int(pub_ver)
        src_assign_id = source_assignment_id
        src_sched_id = None
    else:
        raise ApiError(422, "VALIDATION_FAILED", "无效的 source_kind")

    if not (shift_start_at <= called_ts < shift_end_at):
        raise ApiError(
            422,
            "ONCALL_TIME_OUT_OF_SHIFT_WINDOW",
            "呼叫时刻不在听班有效时段窗口内",
            f"有效窗口为 [{shift_start_at.isoformat()}, {shift_end_at.isoformat()})",
        )

    _lock_staff_oncall(conn, staff_id)
    conflict = check_oncall_duty_conflict(conn, staff_id, called_ts)
    if conflict is not None:
        raise ApiError(
            409,
            "ONCALL_DUTY_CONFLICT",
            "该人员在目标时刻已有在岗任务，无法发起呼叫",
            conflict=conflict,
        )

    ev_id = uuid7()
    conn.execute(
        """
        INSERT INTO oncall_event
            (id, tenant_id, tier, scope_level, scope_id, ward_id, department_id, campus_id,
             staff_id, staff_ward_id, duty_date, source_kind, source_ward_id, source_period_id,
             source_roster_version, source_assignment_id, source_schedule_entry_id,
             shift_code, shift_start_at, shift_end_at, status, call_reason, called_by, called_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                'called', %s, %s, %s)
        """,
        (
            ev_id,
            principal.tenant_id,
            tier,
            scope_level,
            scope_id,
            ward_id,
            dept_id,
            campus_id,
            staff_id,
            staff_ward_id,
            duty_date,
            source_kind,
            src_ward_id,
            src_period_id,
            src_ver,
            src_assign_id,
            src_sched_id,
            shift_code,
            shift_start_at,
            shift_end_at,
            call_reason.strip(),
            principal.user_id,
            called_ts,
        ),
    )

    tier_label = TIER_ZH.get(tier, tier)
    dispatch_oncall_bcc(
        conn,
        tenant_id=principal.tenant_id,
        recipients=[
            {
                "recipient_staff_id": staff_id,
                "staff_ward_id": staff_ward_id,
                "title": f"{tier_label}呼叫通知",
                "body": (
                    f"您于 {called_ts.strftime('%Y-%m-%d %H:%M')} "
                    f"收到{tier_label}（{shift_code}）呼叫，请尽快签到到岗。"
                ),
                "payload": {
                    "event_id": str(ev_id),
                    "tier": tier,
                    "duty_date": duty_date.isoformat(),
                    "called_at": called_ts.isoformat(),
                },
            }
        ],
        event_type="oncall_called",
        ref_type="oncall_event",
        ref_id=str(ev_id),
        created_by=principal.user_id,
    )

    audit.record(
        conn,
        request,
        WardScope(principal, ward_id or staff_ward_id),
        "oncall.event.call",
        "oncall_event",
        str(ev_id),
        {
            "tier": tier,
            "duty_date": duty_date.isoformat(),
            "source_kind": source_kind,
        },
    )

    enriched = _fetch_event_enriched(conn, ev_id)
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return event_out(enriched, scope_names, is_nurse=principal.is_nurse)


def _require_event_operator(
    principal: Principal, row: Mapping[str, Any], *, allow_nurse: bool
) -> None:
    if principal.is_nurse:
        if allow_nurse and principal.staff_id == row["staff_id"]:
            return
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权操作该听班事件")
    require_oncall_manage(principal, row["tier"], row["scope_level"], row["scope_id"])


def _now_shanghai() -> datetime:
    """Return current server wall-clock time in Asia/Shanghai (overridable in unit tests)."""
    return datetime.now(SHANGHAI)


def _resolve_event_timestamp(
    request: Request,
    principal: Principal,
    client_ts: datetime | None,
) -> tuple[datetime, bool]:
    """Resolve authoritative arrive/handover timestamp (P1-11).

    - When ``client_ts`` is omitted, OR when a nurse operates (real-time self check-in/handover),
      OR on any non-PC/mobile channel, always enforce server real-time ``now()`` (backfilled=False).
    - Only authorized managers explicitly backfilling on PC channel may supply a custom timestamp,
      which is recorded in audit logs with ``backfilled=True``.
    """
    channel = (request.headers.get("X-Client-Channel") or "").strip().lower()
    is_mobile_channel = channel in NON_PC_CHANNELS
    if client_ts is None or principal.is_nurse or is_mobile_channel:
        return _now_shanghai(), False
    return _to_shanghai(client_ts), True


def arrive_event(
    conn: Conn,
    request: Request,
    principal: Principal,
    event_id: uuid.UUID,
    *,
    arrived_at: datetime | None = None,
    arrival_note: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    peek = conn.execute(
        "SELECT id, staff_id, tier, scope_level, scope_id "
        "FROM oncall_event WHERE id = %s AND tenant_id = %s",
        (event_id, principal.tenant_id),
    ).fetchone()
    if peek is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")
    _require_event_operator(principal, peek, allow_nurse=True)

    _lock_staff_oncall(conn, peek["staff_id"])
    row = conn.execute(
        "SELECT * FROM oncall_event WHERE id = %s AND tenant_id = %s",
        (event_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")

    _require_event_operator(principal, row, allow_nurse=True)

    # Conflict priority: ONCALL_ALREADY_ARRIVED takes precedence over expected_version!
    if row["status"] in ("arrived", "handed_over"):
        raise ApiError(409, "ONCALL_ALREADY_ARRIVED", "该听班事件已完成签到到岗，请勿重复签到")
    if row["status"] != "called":
        raise ApiError(409, "ONCALL_INVALID_STATE_TRANSITION", "当前事件状态不允许签到到岗")
    row = conn.execute(
        "SELECT * FROM oncall_event WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (event_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")
    if expected_version is not None and int(row["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "听班事件已被他人更新，请刷新后重试",
            current_version=int(row["version"]),
        )

    arrived_ts, backfilled = _resolve_event_timestamp(request, principal, arrived_at)
    if arrived_ts < row["called_at"]:
        raise ApiError(422, "VALIDATION_FAILED", "到岗时间不能早于呼叫时间")

    conflict = check_oncall_duty_conflict(
        conn, row["staff_id"], arrived_ts, exclude_event_id=event_id
    )
    if conflict is not None:
        raise ApiError(
            409,
            "ONCALL_DUTY_CONFLICT",
            "该人员在目标时刻已有在岗任务，无法签到到岗",
            conflict=conflict,
        )

    conn.execute(
        """
        UPDATE oncall_event
           SET status = 'arrived',
               arrived_by = %s,
               arrived_at = %s,
               arrival_note = %s,
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        """,
        (principal.user_id, arrived_ts, arrival_note, event_id, principal.tenant_id),
    )

    tier_label = TIER_ZH.get(row["tier"], row["tier"])
    dispatch_oncall_bcc(
        conn,
        tenant_id=principal.tenant_id,
        recipients=[
            {
                "recipient_staff_id": row["staff_id"],
                "staff_ward_id": row["staff_ward_id"],
                "title": f"{tier_label}签到到岗回执",
                "body": (
                    f"您的{tier_label}（{row['shift_code']}）"
                    f"已于 {arrived_ts.strftime('%Y-%m-%d %H:%M')} 签到到岗。"
                ),
                "payload": {
                    "event_id": str(event_id),
                    "tier": row["tier"],
                    "duty_date": row["duty_date"].isoformat(),
                    "arrived_at": arrived_ts.isoformat(),
                },
            }
        ],
        event_type="oncall_arrived",
        ref_type="oncall_event",
        ref_id=str(event_id),
        created_by=principal.user_id,
    )

    audit.record(
        conn,
        request,
        WardScope(principal, row["ward_id"] or row["staff_ward_id"]),
        "oncall.event.arrive",
        "oncall_event",
        str(event_id),
        {
            "duty_date": row["duty_date"].isoformat(),
            "arrived_at": arrived_ts.isoformat(),
            "backfilled": backfilled,
            "version": int(row["version"]) + 1,
        },
    )

    enriched = _fetch_event_enriched(conn, event_id)
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return event_out(enriched, scope_names, is_nurse=principal.is_nurse)


def handover_event(
    conn: Conn,
    request: Request,
    principal: Principal,
    event_id: uuid.UUID,
    *,
    handed_over_at: datetime | None = None,
    handover_note: str | None = None,
    expected_version: int,
) -> dict[str, Any]:
    peek = conn.execute(
        "SELECT id, staff_id, tier, scope_level, scope_id "
        "FROM oncall_event WHERE id = %s AND tenant_id = %s",
        (event_id, principal.tenant_id),
    ).fetchone()
    if peek is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")
    _require_event_operator(principal, peek, allow_nurse=True)

    _lock_staff_oncall(conn, peek["staff_id"])
    row = conn.execute(
        "SELECT * FROM oncall_event WHERE id = %s AND tenant_id = %s",
        (event_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")

    _require_event_operator(principal, row, allow_nurse=True)

    if row["status"] != "arrived":
        raise ApiError(409, "ONCALL_INVALID_STATE_TRANSITION", "仅在岗中的听班事件可执行交接")
    row = conn.execute(
        "SELECT * FROM oncall_event WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (event_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")
    if int(row["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "听班事件已被他人更新，请刷新后重试",
            current_version=int(row["version"]),
        )

    handover_ts, backfilled = _resolve_event_timestamp(request, principal, handed_over_at)
    arrived_ts = row["arrived_at"].astimezone(SHANGHAI)
    if handover_ts < arrived_ts:
        raise ApiError(422, "VALIDATION_FAILED", "交接时间不能早于到岗时间")

    actual_minutes = int(math.floor((handover_ts - arrived_ts).total_seconds() / 60))

    conn.execute(
        """
        UPDATE oncall_event
           SET status = 'handed_over',
               handed_over_by = %s,
               handed_over_at = %s,
               handover_note = %s,
               actual_on_duty_minutes = %s,
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        """,
        (
            principal.user_id,
            handover_ts,
            handover_note,
            actual_minutes,
            event_id,
            principal.tenant_id,
        ),
    )

    tier_label = TIER_ZH.get(row["tier"], row["tier"])
    dispatch_oncall_bcc(
        conn,
        tenant_id=principal.tenant_id,
        recipients=[
            {
                "recipient_staff_id": row["staff_id"],
                "staff_ward_id": row["staff_ward_id"],
                "title": f"{tier_label}交接完成通知",
                "body": (
                    f"您的{tier_label}（归属日 {row['duty_date'].isoformat()}）已于 "
                    f"{handover_ts.strftime('%Y-%m-%d %H:%M')} 完成交接，"
                    f"实到 {actual_minutes} 分钟。"
                ),
                "payload": {
                    "event_id": str(event_id),
                    "tier": row["tier"],
                    "duty_date": row["duty_date"].isoformat(),
                    "actual_on_duty_minutes": actual_minutes,
                },
            }
        ],
        event_type="oncall_handed_over",
        ref_type="oncall_event",
        ref_id=str(event_id),
        created_by=principal.user_id,
    )

    audit.record(
        conn,
        request,
        WardScope(principal, row["ward_id"] or row["staff_ward_id"]),
        "oncall.event.handover",
        "oncall_event",
        str(event_id),
        {
            "duty_date": row["duty_date"].isoformat(),
            "handed_over_at": handover_ts.isoformat(),
            "actual_on_duty_minutes": actual_minutes,
            "backfilled": backfilled,
            "version": int(row["version"]) + 1,
        },
    )

    from nsched_api.domain.work_hours import sync_oncall_handover_hours

    sync_oncall_handover_hours(conn, event_id)

    enriched = _fetch_event_enriched(conn, event_id)
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return event_out(enriched, scope_names, is_nurse=principal.is_nurse)


def cancel_event(
    conn: Conn,
    request: Request,
    principal: Principal,
    event_id: uuid.UUID,
    *,
    cancel_reason: str = "",
    expected_version: int,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM oncall_event WHERE id = %s AND tenant_id = %s FOR UPDATE",
        (event_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")

    _require_event_operator(principal, row, allow_nurse=False)

    if row["status"] != "called":
        raise ApiError(409, "ONCALL_INVALID_STATE_TRANSITION", "仅待签到呼叫状态的事件可取消")
    if int(row["version"]) != expected_version:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "听班事件已被他人更新，请刷新后重试",
            current_version=int(row["version"]),
        )

    conn.execute(
        """
        UPDATE oncall_event
           SET status = 'cancelled',
               cancelled_by = %s,
               cancelled_at = now(),
               cancel_reason = %s,
               version = version + 1,
               updated_at = now()
         WHERE id = %s AND tenant_id = %s
        """,
        (principal.user_id, cancel_reason.strip(), event_id, principal.tenant_id),
    )

    audit.record(
        conn,
        request,
        WardScope(principal, row["ward_id"] or row["staff_ward_id"]),
        "oncall.event.cancel",
        "oncall_event",
        str(event_id),
        {"duty_date": row["duty_date"].isoformat(), "version": int(row["version"]) + 1},
    )

    enriched = _fetch_event_enriched(conn, event_id)
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return event_out(enriched, scope_names, is_nurse=principal.is_nurse)


def list_oncall_events(
    conn: Conn,
    principal: Principal,
    *,
    tier: str | None = None,
    scope_level: str | None = None,
    scope_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
    mine_only: bool = False,
) -> list[dict[str, Any]]:
    if scope_id is not None:
        eff_level = scope_level or (TIER_TO_SCOPE_LEVEL.get(tier) if tier else None)
        if eff_level is None:
            raise ApiError(422, "VALIDATION_FAILED", "指定 scope_id 时必须提供 scope_level 或 tier")
        require_oncall_read(principal, eff_level, scope_id, allow_nurse_self=True)

    if (principal.is_nurse or mine_only) and principal.staff_id is None:
        return []

    clauses = ["e.tenant_id = %s"]
    params: list[Any] = [principal.tenant_id]
    if principal.is_nurse or mine_only:
        clauses.append("e.staff_id = %s")
        params.append(principal.staff_id)
    if tier:
        clauses.append("e.tier = %s")
        params.append(tier)
    if scope_level:
        clauses.append("e.scope_level = %s")
        params.append(scope_level)
    if scope_id is not None:
        clauses.append("e.scope_id = %s")
        params.append(scope_id)
    if date_from is not None:
        clauses.append("e.duty_date >= %s")
        params.append(date_from)
    if date_to is not None:
        clauses.append("e.duty_date <= %s")
        params.append(date_to)
    if status:
        clauses.append("e.status = %s")
        params.append(status)

    rows = conn.execute(
        trusted(
            f"""
            SELECT e.*, s.code AS staff_code, s.name AS staff_name
              FROM oncall_event e
              JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id
             WHERE {" AND ".join(clauses)}
             ORDER BY e.duty_date DESC, e.called_at DESC, e.id DESC
            """
        ),
        tuple(params),
    ).fetchall()
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return [event_out(r, scope_names, is_nurse=principal.is_nurse) for r in rows]


def get_oncall_event(conn: Conn, principal: Principal, event_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT e.*, s.code AS staff_code, s.name AS staff_name
          FROM oncall_event e
          JOIN staff s ON s.id = e.staff_id AND s.tenant_id = e.tenant_id
         WHERE e.id = %s AND e.tenant_id = %s
        """,
        (event_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")
    if principal.is_nurse and row["staff_id"] != principal.staff_id:
        raise ApiError(404, "ONCALL_NOT_FOUND", "未找到该听班事件")
    scope_names = _scope_name_map(conn, principal.tenant_id)
    return event_out(row, scope_names, is_nurse=principal.is_nurse)
