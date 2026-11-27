"""S37 (4D): hierarchical hours/comp-leave rule config & deterministic comp-leave engine."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from fastapi import Request
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import Principal, TenantScope, WardScope
from nsched_api.db import Conn
from nsched_api.domain.org import verify_scope_in_tenant
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

ScopeLevel = Literal["tenant", "campus", "department", "ward"]
CompMode = Literal["tiered_custom", "standard_hours", "monthly_fixed"]
RoundingMode = Literal["floor", "half_up", "ceil"]

DEFAULT_HOURS_RULES: dict[str, Any] = {
    "auto_generate_shift_hours": True,
    "winter_summer_enabled": True,
    "overtime_to_comp_enabled": True,
    "roster_modify_lock_after_publish": True,
    "roster_modify_requires_approval": True,
    "night_claim_workflow_mode": "ward_submit_nursing_approve",
    "standard_day_minutes": 480,
    "comp_mode": "standard_hours",
    "comp_mode_params": {},
    "comp_rounding_unit_minutes": 240,
    "comp_rounding_mode": "floor",
    "comp_expiry_days": None,
    "cross_midnight_attribution": "shift_start_date",
}

ALL_RULE_KEYS: frozenset[str] = frozenset(DEFAULT_HOURS_RULES.keys())
VALID_ROUNDING_UNITS: frozenset[int] = frozenset({30, 60, 240, 480})
VALID_ROUNDING_MODES: frozenset[str] = frozenset({"floor", "half_up", "ceil"})
VALID_COMP_MODES: frozenset[str] = frozenset({"tiered_custom", "standard_hours", "monthly_fixed"})
VALID_WORKFLOW_MODES: frozenset[str] = frozenset(
    {"ward_submit_nursing_approve", "dept_review_nursing_approve"}
)
VALID_CROSS_MIDNIGHT: frozenset[str] = frozenset({"shift_start_date", "shift_end_date"})


@dataclass(frozen=True)
class CompCalcResult:
    granted_minutes: int
    granted_days: Decimal
    calc_trace: dict[str, Any]


def round_to_unit(minutes: int, unit: int, mode: str) -> int:
    if minutes <= 0:
        return 0
    if mode == "floor":
        return (minutes // unit) * unit
    if mode == "half_up":
        return ((minutes + unit // 2) // unit) * unit
    if mode == "ceil":
        return ((minutes + unit - 1) // unit) * unit
    raise ApiError(422, "VALIDATION_FAILED", f"不支持的舍入模式：{mode}")


def minutes_to_days(minutes: int, standard_day_minutes: int) -> Decimal:
    return (Decimal(minutes) / Decimal(standard_day_minutes)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def validate_comp_mode_params(mode: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = dict(params or {})
    if mode == "standard_hours":
        return raw

    if mode == "tiered_custom":
        tiers = raw.get("tiers")
        if not isinstance(tiers, list) or not tiers:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "阶梯式调休必须配置至少一个有效档位",
                errors=[{"path": "comp_mode_params.tiers", "message": "tiers 必须为非空数组"}],
            )
        normalized: list[dict[str, int | None]] = []
        for idx, item in enumerate(tiers):
            if not isinstance(item, Mapping):
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "阶梯档位格式非法",
                    errors=[{"path": f"comp_mode_params.tiers[{idx}]", "message": "必须为对象"}],
                )
            min_m = item.get("min_minutes")
            max_m = item.get("max_minutes")
            grant_m = item.get("grant_minutes")
            if not isinstance(min_m, int) or isinstance(min_m, bool) or min_m < 0:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "阶梯下限必须为非负整数",
                    errors=[
                        {
                            "path": f"comp_mode_params.tiers[{idx}].min_minutes",
                            "message": "min_minutes 必须为 >= 0 的整数",
                        }
                    ],
                )
            if max_m is not None and (
                not isinstance(max_m, int) or isinstance(max_m, bool) or max_m < min_m
            ):
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "阶梯上限必须为 null 或不小于下限的整数",
                    errors=[
                        {
                            "path": f"comp_mode_params.tiers[{idx}].max_minutes",
                            "message": "max_minutes 必须为 null 或 >= min_minutes",
                        }
                    ],
                )
            if not isinstance(grant_m, int) or isinstance(grant_m, bool) or grant_m < 0:
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "阶梯授予分钟数必须为非负整数",
                    errors=[
                        {
                            "path": f"comp_mode_params.tiers[{idx}].grant_minutes",
                            "message": "grant_minutes 必须为 >= 0 的整数",
                        }
                    ],
                )
            normalized.append(
                {"min_minutes": min_m, "max_minutes": max_m, "grant_minutes": grant_m}
            )

        normalized.sort(key=lambda t: int(t["min_minutes"] or 0))
        for idx in range(1, len(normalized)):
            prev = normalized[idx - 1]
            curr = normalized[idx]
            if prev["max_minutes"] is None or int(curr["min_minutes"] or 0) <= int(
                prev["max_minutes"]
            ):
                raise ApiError(
                    422,
                    "VALIDATION_FAILED",
                    "阶梯区间存在重叠或无上限档位不在末尾",
                    errors=[
                        {
                            "path": f"comp_mode_params.tiers[{idx}]",
                            "message": "阶梯区间必须严格递增且互不重叠",
                        }
                    ],
                )
        return {"tiers": normalized}

    if mode == "monthly_fixed":
        fixed_days = raw.get("fixed_days_per_month")
        if (
            fixed_days is None
            or isinstance(fixed_days, bool)
            or not isinstance(fixed_days, (int, float))
            or fixed_days < 0
            or fixed_days > 31
        ):
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "按月固定天数必须在 0 至 31 之间",
                errors=[
                    {
                        "path": "comp_mode_params.fixed_days_per_month",
                        "message": "fixed_days_per_month 必须为 0..31 的数值",
                    }
                ],
            )
        inc_ot = raw.get("include_approved_overtime", True)
        if not isinstance(inc_ot, bool):
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "include_approved_overtime 必须为布尔值",
                errors=[
                    {
                        "path": "comp_mode_params.include_approved_overtime",
                        "message": "必须为布尔值",
                    }
                ],
            )
        return {
            "fixed_days_per_month": float(fixed_days),
            "include_approved_overtime": inc_ot,
        }

    raise ApiError(422, "VALIDATION_FAILED", f"不支持的调休模式：{mode}")


def compute_comp_leave(
    *,
    mode: str,
    params: Mapping[str, Any] | None,
    excess_minutes: int,
    standard_day_minutes: int = 480,
    rounding_unit_minutes: int = 240,
    rounding_mode: str = "floor",
) -> CompCalcResult:
    """Deterministic calculation engine for all three S37 comp-leave modes (spec §3.2)."""
    if excess_minutes < 0:
        raise ApiError(422, "VALIDATION_FAILED", "超额/加班分钟数不能为负")
    if not (240 <= standard_day_minutes <= 720):
        raise ApiError(422, "VALIDATION_FAILED", "标准日工时必须在 240 至 720 分钟之间")
    if rounding_unit_minutes not in VALID_ROUNDING_UNITS:
        raise ApiError(422, "VALIDATION_FAILED", "舍入粒度仅支持 30 / 60 / 240 / 480 分钟")
    if rounding_mode not in VALID_ROUNDING_MODES:
        raise ApiError(422, "VALIDATION_FAILED", "舍入模式仅支持 floor / half_up / ceil")

    norm_params = validate_comp_mode_params(mode, params)
    trace: dict[str, Any] = {
        "mode": mode,
        "excess_minutes": excess_minutes,
        "standard_day_minutes": standard_day_minutes,
        "rounding_unit_minutes": rounding_unit_minutes,
        "rounding_mode": rounding_mode,
    }

    if mode == "tiered_custom":
        matched: dict[str, Any] | None = None
        for tier in norm_params["tiers"]:
            low = int(tier["min_minutes"])
            high = tier["max_minutes"]
            if excess_minutes >= low and (high is None or excess_minutes <= int(high)):
                matched = tier
                break
        granted = int(matched["grant_minutes"]) if matched is not None else 0
        trace["matched_tier"] = matched
    elif mode == "standard_hours":
        granted = round_to_unit(excess_minutes, rounding_unit_minutes, rounding_mode)
    elif mode == "monthly_fixed":
        fixed_days = Decimal(str(norm_params["fixed_days_per_month"]))
        inc_ot = bool(norm_params["include_approved_overtime"])
        base_minutes = int(
            (fixed_days * Decimal(standard_day_minutes)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        overtime_minutes = (
            round_to_unit(excess_minutes, rounding_unit_minutes, rounding_mode) if inc_ot else 0
        )
        granted = base_minutes + overtime_minutes
        trace.update(
            {
                "fixed_days_per_month": float(fixed_days),
                "include_approved_overtime": inc_ot,
                "base_minutes": base_minutes,
                "overtime_minutes": overtime_minutes,
            }
        )
    else:
        raise ApiError(422, "VALIDATION_FAILED", f"不支持的调休模式：{mode}")

    days = minutes_to_days(granted, standard_day_minutes)
    trace["granted_minutes"] = granted
    trace["granted_days"] = str(days)
    return CompCalcResult(granted_minutes=granted, granted_days=days, calc_trace=trace)


def _ward_inheritance_chain(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID
) -> list[tuple[ScopeLevel, uuid.UUID]]:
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
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有该病区的访问权限")
    dept_id: uuid.UUID | None = row["department_id"]
    dept_campus_id: uuid.UUID | None = row["dept_campus_id"]
    site_rows = conn.execute(
        "SELECT site_id FROM ward_site WHERE tenant_id = %s AND ward_id = %s",
        (tenant_id, ward_id),
    ).fetchall()
    all_campuses: set[uuid.UUID] = {r["site_id"] for r in site_rows}
    if dept_campus_id is not None:
        all_campuses.add(dept_campus_id)
    other_campuses = sorted((c for c in all_campuses if c != dept_campus_id), key=str)

    chain: list[tuple[ScopeLevel, uuid.UUID]] = [("tenant", tenant_id)]
    for cid in other_campuses:
        chain.append(("campus", cid))
    if dept_campus_id is not None:
        chain.append(("campus", dept_campus_id))
    if dept_id is not None:
        chain.append(("department", dept_id))
    chain.append(("ward", ward_id))
    return chain


def _row_to_rule_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "scope_level": row["scope_level"],
        "scope_id": str(row["scope_id"]),
        "auto_generate_shift_hours": bool(row["auto_generate_shift_hours"]),
        "winter_summer_enabled": bool(row["winter_summer_enabled"]),
        "overtime_to_comp_enabled": bool(row["overtime_to_comp_enabled"]),
        "roster_modify_lock_after_publish": bool(row["roster_modify_lock_after_publish"]),
        "roster_modify_requires_approval": bool(row["roster_modify_requires_approval"]),
        "night_claim_workflow_mode": str(row["night_claim_workflow_mode"]),
        "standard_day_minutes": int(row["standard_day_minutes"]),
        "comp_mode": str(row["comp_mode"]),
        "comp_mode_params": dict(row["comp_mode_params"] or {}),
        "comp_rounding_unit_minutes": int(row["comp_rounding_unit_minutes"]),
        "comp_rounding_mode": str(row["comp_rounding_mode"]),
        "comp_expiry_days": (
            int(row["comp_expiry_days"]) if row["comp_expiry_days"] is not None else None
        ),
        "cross_midnight_attribution": str(row["cross_midnight_attribution"]),
        "ward_overridable_keys": sorted(str(k) for k in (row["ward_overridable_keys"] or [])),
        "version": int(row["version"]),
        "updated_at": row["updated_at"].isoformat(),
    }


def resolve_effective_hours_rules(
    conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """Return (effective_rules, ward_overridable_keys, layers) for ``ward_id``."""
    chain = _ward_inheritance_chain(conn, tenant_id, ward_id)
    rows = conn.execute(
        "SELECT * FROM hours_comp_rule_config WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchall()
    by_key = {(str(r["scope_level"]), str(r["scope_id"])): r for r in rows}

    effective = dict(DEFAULT_HOURS_RULES)
    overridable: set[str] = set()
    layers: list[dict[str, Any]] = []

    for level, sid in chain:
        row = by_key.get((level, str(sid)))
        if row is None:
            continue
        layers.append(_row_to_rule_dict(row))
        if level != "ward":
            for k in ALL_RULE_KEYS:
                effective[k] = row[k]
            overridable = set(str(x) for x in (row["ward_overridable_keys"] or []))
        else:
            for k in ALL_RULE_KEYS:
                if not overridable or k in overridable:
                    effective[k] = row[k]

    effective["comp_mode_params"] = dict(effective.get("comp_mode_params") or {})
    return effective, sorted(overridable), layers


def _require_rule_read_access(
    principal: Principal,
    scope_level: ScopeLevel | None,
    scope_id: uuid.UUID | None,
    ward_id: uuid.UUID | None,
) -> None:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权访问工时与调休规则配置")
    if ward_id is not None:
        if ward_id not in principal.read_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的访问权限")
        return
    if scope_level == "ward" and scope_id is not None:
        if scope_id not in principal.read_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的访问权限")
    elif scope_level == "department" and scope_id is not None:
        if scope_id not in principal.read_department_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标大科的访问权限")
    elif (
        scope_level == "campus"
        and scope_id is not None
        and scope_id not in principal.read_campus_ids
    ):
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标院区的访问权限")


def get_hours_rules(
    conn: Conn,
    principal: Principal,
    *,
    scope_level: ScopeLevel | None = None,
    scope_id: uuid.UUID | None = None,
    ward_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    _require_rule_read_access(principal, scope_level, scope_id, ward_id)
    if ward_id is not None:
        effective, overridable, layers = resolve_effective_hours_rules(
            conn, principal.tenant_id, ward_id
        )
        ward_layer = next((x for x in layers if x["scope_level"] == "ward"), None)
        return {
            "ward_id": str(ward_id),
            "effective": effective,
            "ward_overridable_keys": overridable,
            "ward_config": ward_layer,
            "layers": layers,
        }

    eff_level: ScopeLevel = scope_level or "tenant"
    eff_id: uuid.UUID = scope_id or principal.tenant_id
    if eff_level == "tenant" and eff_id != principal.tenant_id:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "禁止跨租户访问规则配置")
    row = conn.execute(
        "SELECT * FROM hours_comp_rule_config "
        "WHERE tenant_id = %s AND scope_level = %s AND scope_id = %s",
        (principal.tenant_id, eff_level, eff_id),
    ).fetchone()
    return {
        "scope_level": eff_level,
        "scope_id": str(eff_id),
        "config": _row_to_rule_dict(row) if row is not None else None,
        "defaults": dict(DEFAULT_HOURS_RULES),
    }


def _has_any_write_grant(principal: Principal) -> bool:
    return bool(
        principal.write_ward_ids or principal.write_department_ids or principal.write_campus_ids
    )


def _require_rule_write_access(
    conn: Conn, principal: Principal, scope_level: ScopeLevel, scope_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    if principal.role in ("nurse", "scheduler_specialist"):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权修改工时与调休规则配置")
    if scope_level == "tenant":
        if principal.role != "nursing_dept" or not _has_any_write_grant(principal):
            raise ApiError(403, "ROLE_FORBIDDEN", "仅持有写权的护理部可维护全院规则配置")
        if scope_id != principal.tenant_id:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "禁止跨租户修改规则配置")
        return None, None, None
    if scope_level == "campus":
        if principal.role != "nursing_dept":
            raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可维护院区规则配置")
        if scope_id not in principal.write_campus_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标院区的写权限")
        verify_scope_in_tenant(conn, principal.tenant_id, "campus", scope_id)
        return scope_id, None, None
    if scope_level == "department":
        if principal.role not in ("dept_head_nurse", "nursing_dept"):
            raise ApiError(403, "ROLE_FORBIDDEN", "仅大科护长或护理部可维护大科规则配置")
        if scope_id not in principal.write_department_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标大科的写权限")
        verify_scope_in_tenant(conn, principal.tenant_id, "department", scope_id)
        return None, scope_id, None
    if scope_level == "ward":
        if principal.role not in ("head_nurse", "dept_head_nurse", "nursing_dept"):
            raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权维护病区规则配置")
        if scope_id not in principal.write_ward_ids:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的写权限")
        verify_scope_in_tenant(conn, principal.tenant_id, "ward", scope_id)
        return None, None, scope_id
    raise ApiError(422, "VALIDATION_FAILED", f"无效的层级：{scope_level}")


def validate_ward_overridable_keys(keys: Sequence[str]) -> list[str]:
    bad = [k for k in keys if k not in ALL_RULE_KEYS]
    if bad:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "ward_overridable_keys 包含未知配置项",
            errors=[{"path": "ward_overridable_keys", "message": f"未知项: {', '.join(bad)}"}],
        )
    return sorted(set(keys))


def upsert_hours_rules(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    scope_level: ScopeLevel,
    scope_id: uuid.UUID,
    payload: Mapping[str, Any],
    expected_version: int | None = None,
) -> dict[str, Any]:
    campus_id, dept_id, ward_id = _require_rule_write_access(conn, principal, scope_level, scope_id)

    existing = conn.execute(
        "SELECT * FROM hours_comp_rule_config "
        "WHERE tenant_id = %s AND scope_level = %s AND scope_id = %s FOR UPDATE",
        (principal.tenant_id, scope_level, scope_id),
    ).fetchone()

    if (
        existing is not None
        and expected_version is not None
        and int(existing["version"]) != expected_version
    ):
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "规则配置已被他人修改，请刷新后重试",
            current_version=int(existing["version"]),
        )
    if existing is None and expected_version is not None and expected_version != 0:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "规则配置版本不匹配，请刷新后重试",
            current_version=0,
        )

    # Merge base values
    if existing is not None:
        merged = {k: existing[k] for k in ALL_RULE_KEYS}
        merged_overridable = list(existing["ward_overridable_keys"] or [])
    elif scope_level == "ward":
        parent_eff, parent_overridable, _ = resolve_effective_hours_rules(
            conn, principal.tenant_id, scope_id
        )
        merged = dict(parent_eff)
        merged_overridable = []
    else:
        merged = dict(DEFAULT_HOURS_RULES)
        merged_overridable = []

    # Enforce ward_overridable_keys for head_nurse writing ward scope
    if scope_level == "ward" and principal.role == "head_nurse":
        parent_eff, parent_overridable, layers = resolve_effective_hours_rules(
            conn, principal.tenant_id, scope_id
        )
        has_higher_layer = any(layer["scope_level"] != "ward" for layer in layers)
        allowed = set(parent_overridable)
        if has_higher_layer:
            forbidden_keys = [
                k
                for k in payload
                if k in ALL_RULE_KEYS and k not in allowed and payload[k] != parent_eff.get(k)
            ]
            if forbidden_keys:
                raise ApiError(
                    403,
                    "ROLE_FORBIDDEN",
                    "病区护士长不可覆盖上级未下放的规则项",
                    f"未下放项：{', '.join(sorted(forbidden_keys))}",
                )

    for k in ALL_RULE_KEYS:
        if k in payload:
            merged[k] = payload[k]

    if "ward_overridable_keys" in payload:
        if scope_level == "ward":
            merged_overridable = []
        else:
            merged_overridable = validate_ward_overridable_keys(payload["ward_overridable_keys"])

    # Validate merged values
    std_day = int(merged["standard_day_minutes"])
    if not (240 <= std_day <= 720):
        raise ApiError(422, "VALIDATION_FAILED", "standard_day_minutes 必须在 240 至 720 之间")
    comp_mode = str(merged["comp_mode"])
    if comp_mode not in VALID_COMP_MODES:
        raise ApiError(422, "VALIDATION_FAILED", f"无效的调休模式：{comp_mode}")
    norm_params = validate_comp_mode_params(comp_mode, merged.get("comp_mode_params"))
    rounding_unit = int(merged["comp_rounding_unit_minutes"])
    if rounding_unit not in VALID_ROUNDING_UNITS:
        raise ApiError(422, "VALIDATION_FAILED", "comp_rounding_unit_minutes 仅支持 30/60/240/480")
    rounding_mode = str(merged["comp_rounding_mode"])
    if rounding_mode not in VALID_ROUNDING_MODES:
        raise ApiError(422, "VALIDATION_FAILED", "comp_rounding_mode 仅支持 floor/half_up/ceil")
    expiry = merged.get("comp_expiry_days")
    if expiry is not None and (
        not isinstance(expiry, int) or isinstance(expiry, bool) or expiry < 1
    ):
        raise ApiError(422, "VALIDATION_FAILED", "comp_expiry_days 必须为 >= 1 的整数或 null")
    wf_mode = str(merged["night_claim_workflow_mode"])
    if wf_mode not in VALID_WORKFLOW_MODES:
        raise ApiError(422, "VALIDATION_FAILED", f"无效的夜班费审批流程模式：{wf_mode}")
    cross_attr = str(merged["cross_midnight_attribution"])
    if cross_attr not in VALID_CROSS_MIDNIGHT:
        raise ApiError(422, "VALIDATION_FAILED", f"无效的跨午夜归属口径：{cross_attr}")

    if existing is None:
        cfg_id = uuid7()
        row = conn.execute(
            """
            INSERT INTO hours_comp_rule_config (
                id, tenant_id, scope_level, scope_id, campus_id, department_id, ward_id,
                auto_generate_shift_hours, winter_summer_enabled, overtime_to_comp_enabled,
                roster_modify_lock_after_publish, roster_modify_requires_approval,
                night_claim_workflow_mode, standard_day_minutes, comp_mode, comp_mode_params,
                comp_rounding_unit_minutes, comp_rounding_mode, comp_expiry_days,
                cross_midnight_attribution, ward_overridable_keys, version, updated_by
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s, 1, %s
            )
            RETURNING *
            """,
            (
                cfg_id,
                principal.tenant_id,
                scope_level,
                scope_id,
                campus_id,
                dept_id,
                ward_id,
                bool(merged["auto_generate_shift_hours"]),
                bool(merged["winter_summer_enabled"]),
                bool(merged["overtime_to_comp_enabled"]),
                bool(merged["roster_modify_lock_after_publish"]),
                bool(merged["roster_modify_requires_approval"]),
                wf_mode,
                std_day,
                comp_mode,
                Jsonb(norm_params),
                rounding_unit,
                rounding_mode,
                expiry,
                cross_attr,
                merged_overridable,
                principal.user_id,
            ),
        ).fetchone()
    else:
        row = conn.execute(
            """
            UPDATE hours_comp_rule_config
               SET auto_generate_shift_hours = %s,
                   winter_summer_enabled = %s,
                   overtime_to_comp_enabled = %s,
                   roster_modify_lock_after_publish = %s,
                   roster_modify_requires_approval = %s,
                   night_claim_workflow_mode = %s,
                   standard_day_minutes = %s,
                   comp_mode = %s,
                   comp_mode_params = %s,
                   comp_rounding_unit_minutes = %s,
                   comp_rounding_mode = %s,
                   comp_expiry_days = %s,
                   cross_midnight_attribution = %s,
                   ward_overridable_keys = %s,
                   version = version + 1,
                   updated_by = %s,
                   updated_at = now()
             WHERE id = %s AND tenant_id = %s
            RETURNING *
            """,
            (
                bool(merged["auto_generate_shift_hours"]),
                bool(merged["winter_summer_enabled"]),
                bool(merged["overtime_to_comp_enabled"]),
                bool(merged["roster_modify_lock_after_publish"]),
                bool(merged["roster_modify_requires_approval"]),
                wf_mode,
                std_day,
                comp_mode,
                Jsonb(norm_params),
                rounding_unit,
                rounding_mode,
                expiry,
                cross_attr,
                merged_overridable,
                principal.user_id,
                existing["id"],
                principal.tenant_id,
            ),
        ).fetchone()
    assert row is not None
    audit_scope = WardScope(principal, ward_id) if ward_id is not None else TenantScope(principal)
    audit.record(
        conn,
        request,
        audit_scope,
        "hours_payroll.rules.upsert",
        "hours_comp_rule_config",
        str(row["id"]),
        {
            "scope_level": scope_level,
            "scope_id": str(scope_id),
            "comp_mode": comp_mode,
            "version": int(row["version"]),
        },
    )
    return _row_to_rule_dict(row)
