"""Hierarchical rule governance switches, deterministic inheritance, and RBAC (S29 AC-04)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from nsched_api.auth import Principal
from nsched_api.db import Conn, trusted
from nsched_api.domain.org import verify_scope_in_tenant
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

ScopeLevel = Literal["tenant", "campus", "department", "ward"]

SOFT_OBJECTIVE_ORDER: tuple[dict[str, Any], ...] = (
    {"rank": 1, "key": "department_load_balance", "label": "大科内各病区负荷均衡"},
    {"rank": 2, "key": "cross_period_fairness", "label": "跨周期公平（夜班/周末/节假日）"},
    {"rank": 3, "key": "personal_preferences", "label": "个人意愿满足"},
)

DEFAULT_GOVERNANCE: dict[str, bool | int] = {
    "pregnancy_prohibition_enabled": True,
    "independent_duty_check_enabled": True,
    "department_load_balance_enabled": True,
    "emergency_tier2_tier3_enabled": False,
    "night_interval_hours": 48,
    "monthly_night_max": 8,
    "daily_work_minutes_max": 720,
    "consecutive_night_max": 3,
    "mentor_capacity": 2,
}

ALL_GOVERNANCE_KEYS: tuple[str, ...] = tuple(DEFAULT_GOVERNANCE.keys())

NEVER_DELEGATABLE_KEYS: frozenset[str] = frozenset(
    {
        "pregnancy_prohibition_enabled",
        "independent_duty_check_enabled",
        "emergency_tier2_tier3_enabled",
        "enforce_strict_monotonic",
    }
)

DELEGATABLE_KEYS: frozenset[str] = frozenset(ALL_GOVERNANCE_KEYS) - NEVER_DELEGATABLE_KEYS

STRICT_MONOTONIC_RULES: dict[str, tuple[str, str]] = {
    "night_interval_hours": ("ge", "夜班间隔小时数不得低于上级生效值"),
    "monthly_night_max": ("le", "月夜班上限不得高于上级生效值"),
    "daily_work_minutes_max": ("le", "单日最大工时不得高于上级生效值"),
    "consecutive_night_max": ("le", "连夜上限不得高于上级生效值"),
    "mentor_capacity": ("le", "带教名额上限不得高于上级生效值"),
    "department_load_balance_enabled": ("no_disable", "上级已开启大科均衡时下级不可关闭"),
    "pregnancy_prohibition_enabled": ("no_disable", "上级已开启孕哺禁排时下级不可关闭"),
    "independent_duty_check_enabled": ("no_disable", "上级已开启独立值班校验时下级不可关闭"),
}

GOVERNANCE_COLUMNS_PRE_0033 = (
    "id, tenant_id, scope_level, scope_id, "
    "pregnancy_prohibition_enabled, independent_duty_check_enabled, "
    "department_load_balance_enabled, emergency_tier2_tier3_enabled, "
    "night_interval_hours, monthly_night_max, daily_work_minutes_max, "
    "consecutive_night_max, mentor_capacity, ward_overridable_keys, "
    "version, updated_by, created_at, updated_at"
)

GOVERNANCE_COLUMNS = (
    "id, tenant_id, scope_level, scope_id, "
    "pregnancy_prohibition_enabled, independent_duty_check_enabled, "
    "department_load_balance_enabled, emergency_tier2_tier3_enabled, "
    "enforce_strict_monotonic, "
    "night_interval_hours, monthly_night_max, daily_work_minutes_max, "
    "consecutive_night_max, mentor_capacity, ward_overridable_keys, "
    "version, updated_by, created_at, updated_at"
)


def _has_strict_monotonic_column(conn: Conn) -> bool:
    row = conn.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'rule_governance_switch' "
        "AND column_name = 'enforce_strict_monotonic'"
    ).fetchone()
    return row is not None


def soft_objective_order_list() -> list[dict[str, Any]]:
    return [dict(item) for item in SOFT_OBJECTIVE_ORDER]


def validate_ward_overridable_keys(keys: Sequence[str]) -> list[str]:
    """Validate and canonicalize ``ward_overridable_keys``; hard safety switches are rejected."""
    errors: list[dict[str, str]] = []
    for key in keys:
        if key in NEVER_DELEGATABLE_KEYS:
            errors.append(
                {
                    "path": "ward_overridable_keys",
                    "message": f"硬安全开关 {key} 不允许下放给病区修改",
                }
            )
        elif key not in ALL_GOVERNANCE_KEYS:
            errors.append(
                {
                    "path": "ward_overridable_keys",
                    "message": f"未知的治理开关或参数: {key}",
                }
            )
    if errors:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "下放白名单包含不允许或未知的治理项",
            "请移除硬安全开关或未知键名后重试",
            errors=errors,
        )
    return sorted(set(keys))


def _ward_inheritance_chain(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID
) -> list[tuple[ScopeLevel, uuid.UUID]]:
    """Deterministic chain: tenant -> other campuses -> primary campus -> dept -> ward."""
    row = conn.execute(
        """
        SELECT w.id, w.department_id, d.campus_id AS dept_campus_id
        FROM ward w
        LEFT JOIN department d ON d.id = w.department_id AND d.tenant_id = w.tenant_id
        WHERE w.id = %s AND w.tenant_id = %s
        """,
        (ward_id, tenant_id),
    ).fetchone()
    if row is None:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")

    dept_id: uuid.UUID | None = row["department_id"]
    dept_campus_id: uuid.UUID | None = row["dept_campus_id"]

    site_rows = conn.execute(
        "SELECT site_id FROM ward_site WHERE tenant_id = %s AND ward_id = %s",
        (tenant_id, ward_id),
    ).fetchall()
    all_campuses: set[uuid.UUID] = {r["site_id"] for r in site_rows}
    if dept_campus_id is not None:
        all_campuses.add(dept_campus_id)

    other_campuses = sorted(
        (c for c in all_campuses if c != dept_campus_id),
        key=str,
    )

    chain: list[tuple[ScopeLevel, uuid.UUID]] = [("tenant", tenant_id)]
    for cid in other_campuses:
        chain.append(("campus", cid))
    if dept_campus_id is not None:
        chain.append(("campus", dept_campus_id))
    if dept_id is not None:
        chain.append(("department", dept_id))
    chain.append(("ward", ward_id))
    return chain


def _scope_inheritance_chain(
    conn: Conn, tenant_id: uuid.UUID, scope_level: ScopeLevel, scope_id: uuid.UUID
) -> list[tuple[ScopeLevel, uuid.UUID]]:
    if scope_level == "tenant":
        return [("tenant", tenant_id)]
    if scope_level == "campus":
        return [("tenant", tenant_id), ("campus", scope_id)]
    if scope_level == "department":
        dept = conn.execute(
            "SELECT campus_id FROM department WHERE id = %s AND tenant_id = %s",
            (scope_id, tenant_id),
        ).fetchone()
        chain: list[tuple[ScopeLevel, uuid.UUID]] = [("tenant", tenant_id)]
        if dept is not None and dept["campus_id"] is not None:
            chain.append(("campus", dept["campus_id"]))
        chain.append(("department", scope_id))
        return chain
    return _ward_inheritance_chain(conn, tenant_id, scope_id)


def _fetch_chain_rows(
    conn: Conn, tenant_id: uuid.UUID, chain: Sequence[tuple[ScopeLevel, uuid.UUID]]
) -> dict[tuple[ScopeLevel, uuid.UUID], dict[str, Any]]:
    scope_ids = list({sid for _lvl, sid in chain})
    cols = GOVERNANCE_COLUMNS if _has_strict_monotonic_column(conn) else GOVERNANCE_COLUMNS_PRE_0033
    rows = conn.execute(
        trusted(
            f"SELECT {cols} FROM rule_governance_switch WHERE tenant_id = %s AND scope_id = ANY(%s)"
        ),
        (tenant_id, scope_ids),
    ).fetchall()
    return {(r["scope_level"], r["scope_id"]): r for r in rows}


def _merge_chain(
    rows_by_key: Mapping[tuple[ScopeLevel, uuid.UUID], dict[str, Any]],
    chain: Sequence[tuple[ScopeLevel, uuid.UUID]],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    effective: dict[str, dict[str, Any]] = {
        k: {
            "value": DEFAULT_GOVERNANCE[k],
            "source_level": "default",
            "source_scope_id": None,
            "locked_for_ward": True,
        }
        for k in ALL_GOVERNANCE_KEYS
    }
    overridable: set[str] = set()
    for level, sid in chain:
        row = rows_by_key.get((level, sid))
        if row is None:
            continue
        for k in ALL_GOVERNANCE_KEYS:
            val = row[k]
            if val is not None:
                effective[k] = {
                    "value": val,
                    "source_level": level,
                    "source_scope_id": str(sid),
                    "locked_for_ward": True,
                }
        for wk in row["ward_overridable_keys"] or ():
            if wk in DELEGATABLE_KEYS:
                overridable.add(wk)

    sorted_overridable = sorted(overridable)
    for k in ALL_GOVERNANCE_KEYS:
        effective[k]["locked_for_ward"] = k not in overridable
    return effective, sorted_overridable


def can_edit_ward_governance(
    principal: Principal, ward_id: uuid.UUID, ward_overridable_keys: Sequence[str]
) -> bool:
    if principal.role == "nursing_dept":
        return principal.has_tenant_read_scope or ward_id in principal.write_ward_ids
    if principal.role == "head_nurse":
        return ward_id in principal.write_ward_ids and bool(ward_overridable_keys)
    return False


def authorize_scope_governance_write(
    conn: Conn,
    principal: Principal,
    scope_level: ScopeLevel,
    scope_id: uuid.UUID,
    updates: Mapping[str, Any],
) -> None:
    """Enforce role, org-scope, and ward-whitelist authorization before idempotency replay."""
    if principal.role == "nursing_dept":
        if not principal.has_tenant_read_scope:
            if scope_level == "tenant":
                raise ApiError(
                    403,
                    "ORG_SCOPE_FORBIDDEN",
                    "局部授权的护理部账号无权修改全院级规则治理配置",
                )
            if scope_level == "campus" and scope_id not in principal.write_campus_ids:
                raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该院区的规则治理配置")
            if scope_level == "department" and scope_id not in principal.write_department_ids:
                raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该大科的规则治理配置")
            if scope_level == "ward" and scope_id not in principal.write_ward_ids:
                raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该病区的规则治理配置")
        if not verify_scope_in_tenant(conn, principal.tenant_id, scope_level, scope_id):
            raise ApiError(
                403,
                "ORG_SCOPE_FORBIDDEN",
                "组织范围不存在或不属于当前医院",
            )
        return

    if principal.role == "head_nurse":
        if scope_level != "ward":
            raise ApiError(403, "ROLE_FORBIDDEN", "护士长仅可修改所属病区的规则治理配置")
        if scope_id not in principal.write_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "无权修改该病区的规则治理配置")
        if "ward_overridable_keys" in updates:
            raise ApiError(403, "ROLE_FORBIDDEN", "护士长无权修改下放白名单")
        if not verify_scope_in_tenant(conn, principal.tenant_id, scope_level, scope_id):
            raise ApiError(
                403,
                "ORG_SCOPE_FORBIDDEN",
                "组织范围不存在或不属于当前医院",
            )
        resolved = resolve_effective_governance(conn, principal.tenant_id, scope_id)
        allowed = set(resolved["ward_overridable_keys"])
        submitted_keys = {
            k for k in (*ALL_GOVERNANCE_KEYS, "enforce_strict_monotonic") if k in updates
        }
        locked = sorted(submitted_keys - allowed)
        if locked:
            raise ApiError(
                403,
                "GOVERNANCE_SWITCH_LOCKED",
                "包含未授权病区修改的治理开关或参数",
                "以下字段已由上级锁定，仅护理部可修改或下放权限",
                errors=[{"path": k, "message": "该治理项未对病区开放修改"} for k in locked],
            )
        return

    raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权修改规则治理配置")


def _resolve_strict_monotonic(
    rows_by_key: Mapping[tuple[ScopeLevel, uuid.UUID], dict[str, Any]],
    chain: Sequence[tuple[ScopeLevel, uuid.UUID]],
) -> bool:
    enforced = False
    for level, sid in chain:
        row = rows_by_key.get((level, sid))
        if row is not None and row.get("enforce_strict_monotonic") is not None:
            enforced = bool(row["enforce_strict_monotonic"])
    return enforced


def _compute_strict_bounds(
    rows_by_key: Mapping[tuple[ScopeLevel, uuid.UUID], dict[str, Any]],
    chain: Sequence[tuple[ScopeLevel, uuid.UUID]],
) -> tuple[bool, dict[str, dict[str, Any]]]:
    """Compute whether an ancestor enforces strict monotonic tightening and its exact bounds."""
    parent_chain = list(chain[:-1])
    if not parent_chain:
        return False, {}
    enforced = _resolve_strict_monotonic(rows_by_key, parent_chain)
    if not enforced:
        return False, {}
    parent_effective, _ = _merge_chain(rows_by_key, parent_chain)
    bounds: dict[str, dict[str, Any]] = {}
    for key, (op, _msg) in STRICT_MONOTONIC_RULES.items():
        bounds[key] = {
            "op": op,
            "limit": parent_effective[key]["value"],
            "source_level": parent_effective[key]["source_level"],
        }
    return True, bounds


def _check_strict_monotonic_updates(
    conn: Conn,
    tenant_id: uuid.UUID,
    scope_level: ScopeLevel,
    scope_id: uuid.UUID,
    db_updates: Mapping[str, Any],
) -> None:
    """Reject lower-layer loosening when an ancestor enables ``enforce_strict_monotonic``."""
    if scope_level == "ward" and db_updates.get("enforce_strict_monotonic") is not None:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "「上层规则只能加严」开关仅可在院级、院区或大科层级配置",
            errors=[
                {
                    "path": "enforce_strict_monotonic",
                    "message": "病区层级不可配置 enforce_strict_monotonic",
                }
            ],
        )

    chain = _scope_inheritance_chain(conn, tenant_id, scope_level, scope_id)
    rows_by_key = _fetch_chain_rows(conn, tenant_id, chain)
    parent_strict, bounds = _compute_strict_bounds(rows_by_key, chain)
    if not parent_strict:
        return

    violations: list[dict[str, Any]] = []
    for key, val in db_updates.items():
        if val is None:
            continue
        if key == "enforce_strict_monotonic" and val is False:
            violations.append(
                {
                    "path": key,
                    "parent_value": True,
                    "submitted_value": False,
                    "message": "上级已开启「上层规则只能加严」，下级不可关闭",
                }
            )
            continue
        if key not in STRICT_MONOTONIC_RULES or key not in bounds:
            continue
        op, msg = STRICT_MONOTONIC_RULES[key]
        parent_val = bounds[key]["limit"]
        loosened = False
        if op == "ge" and isinstance(val, int) and isinstance(parent_val, int):
            loosened = val < parent_val
        elif op == "le" and isinstance(val, int) and isinstance(parent_val, int):
            loosened = val > parent_val
        elif op == "no_disable" and parent_val is True and val is False:
            loosened = True
        if loosened:
            violations.append(
                {
                    "path": key,
                    "parent_value": parent_val,
                    "submitted_value": val,
                    "message": f"{msg}（上级生效值：{parent_val}，提交值：{val}）",
                }
            )

    if violations:
        raise ApiError(
            422,
            "GOVERNANCE_CANNOT_LOOSEN",
            "已启用「上层规则只能加严」，下层配置不得比上级更宽松",
            "请调整为不宽松于上级的值，或设为 null 恢复继承上级配置",
            errors=violations,
        )


def resolve_effective_governance(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID
) -> dict[str, Any]:
    """Resolve effective governance values, source levels, whitelist, and ward version."""
    chain = _ward_inheritance_chain(conn, tenant_id, ward_id)
    rows_by_key = _fetch_chain_rows(conn, tenant_id, chain)
    effective, overridable = _merge_chain(rows_by_key, chain)
    _parent_strict, strict_bounds = _compute_strict_bounds(rows_by_key, chain)
    ward_row = rows_by_key.get(("ward", ward_id))
    return {
        "ward_id": str(ward_id),
        "effective": effective,
        "ward_overridable_keys": overridable,
        "ward_record_version": int(ward_row["version"]) if ward_row is not None else 0,
        "has_configured_row": bool(rows_by_key),
        "soft_objective_order": soft_objective_order_list(),
        "strict_monotonic_enforced": _resolve_strict_monotonic(rows_by_key, chain),
        "strict_bounds": strict_bounds,
    }


def resolve_scope_governance(
    conn: Conn, tenant_id: uuid.UUID, scope_level: ScopeLevel, scope_id: uuid.UUID
) -> dict[str, Any]:
    """Return sparse node configuration, version, and effective merged values up to this node."""
    chain = _scope_inheritance_chain(conn, tenant_id, scope_level, scope_id)
    rows_by_key = _fetch_chain_rows(conn, tenant_id, chain)
    effective, effective_overridable = _merge_chain(rows_by_key, chain)
    _parent_strict, strict_bounds = _compute_strict_bounds(rows_by_key, chain)
    node = rows_by_key.get((scope_level, scope_id))
    values = {k: (node[k] if node is not None else None) for k in ALL_GOVERNANCE_KEYS}
    return {
        "scope_level": scope_level,
        "scope_id": str(scope_id),
        "version": int(node["version"]) if node is not None else 0,
        "values": values,
        "enforce_strict_monotonic": (
            node["enforce_strict_monotonic"] if node is not None else None
        ),
        "ward_overridable_keys": sorted(node["ward_overridable_keys"] or ())
        if node is not None
        else [],
        "effective": effective,
        "effective_ward_overridable_keys": effective_overridable,
        "soft_objective_order": soft_objective_order_list(),
        "strict_monotonic_enforced": _resolve_strict_monotonic(rows_by_key, chain),
        "strict_bounds": strict_bounds,
    }


def _row_snapshot(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    snap: dict[str, Any] = {k: row[k] for k in ALL_GOVERNANCE_KEYS}
    snap["enforce_strict_monotonic"] = row.get("enforce_strict_monotonic")
    snap["ward_overridable_keys"] = sorted(row["ward_overridable_keys"] or ())
    return snap


def upsert_scope_governance(
    conn: Conn,
    principal: Principal,
    scope_level: ScopeLevel,
    scope_id: uuid.UUID,
    *,
    expected_version: int,
    updates: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    """Validate authorization & OCC, then insert or update a ``rule_governance_switch`` row.

    Returns ``(saved_row, before_snapshot, after_snapshot)``.
    """
    authorize_scope_governance_write(conn, principal, scope_level, scope_id, updates)

    db_updates: dict[str, Any] = {}
    if principal.role == "nursing_dept":
        if "ward_overridable_keys" in updates:
            raw_keys = updates["ward_overridable_keys"]
            if raw_keys is None:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "请求内容不符合要求",
                    errors=[{"path": "ward_overridable_keys", "message": "不能为空"}],
                )
            db_updates["ward_overridable_keys"] = validate_ward_overridable_keys(raw_keys)
        if "enforce_strict_monotonic" in updates:
            db_updates["enforce_strict_monotonic"] = updates["enforce_strict_monotonic"]
        for k in ALL_GOVERNANCE_KEYS:
            if k in updates:
                db_updates[k] = updates[k]
    elif principal.role == "head_nurse":
        for k in ALL_GOVERNANCE_KEYS:
            if k in updates:
                db_updates[k] = updates[k]
    else:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权修改规则治理配置")

    _check_strict_monotonic_updates(conn, principal.tenant_id, scope_level, scope_id, db_updates)

    existing = conn.execute(
        trusted(
            f"SELECT {GOVERNANCE_COLUMNS} FROM rule_governance_switch "
            "WHERE tenant_id = %s AND scope_level = %s AND scope_id = %s FOR UPDATE"
        ),
        (principal.tenant_id, scope_level, scope_id),
    ).fetchone()

    before = _row_snapshot(existing)

    if existing is None:
        if expected_version != 0:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "规则治理配置版本冲突，请刷新后重试",
                current_version=0,
            )
        columns = ["id", "tenant_id", "scope_level", "scope_id", "updated_by", *db_updates]
        row = conn.execute(
            trusted(
                f"INSERT INTO rule_governance_switch ({', '.join(columns)}) "
                f"VALUES ({', '.join(['%s'] * len(columns))}) RETURNING {GOVERNANCE_COLUMNS}"
            ),
            [
                uuid7(),
                principal.tenant_id,
                scope_level,
                scope_id,
                principal.user_id,
                *db_updates.values(),
            ],
        ).fetchone()
    else:
        if int(existing["version"]) != expected_version:
            raise ApiError(
                409,
                "VERSION_CONFLICT",
                "规则治理配置已被他人修改，请刷新后重试",
                current_version=int(existing["version"]),
            )
        assignments = "".join(f"{k} = %s, " for k in db_updates)
        row = conn.execute(
            trusted(
                f"UPDATE rule_governance_switch "
                f"SET {assignments}updated_by = %s, version = version + 1, updated_at = now() "
                "WHERE id = %s AND tenant_id = %s AND version = %s "
                f"RETURNING {GOVERNANCE_COLUMNS}"
            ),
            [
                *db_updates.values(),
                principal.user_id,
                existing["id"],
                principal.tenant_id,
                expected_version,
            ],
        ).fetchone()

    assert row is not None
    after = _row_snapshot(row)
    assert after is not None
    return row, before, after
