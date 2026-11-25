"""SaaS dual-track nursing demo ward seeds with code-only privacy mode (S28-Q6, AC-06).

Reuses the pure, de-identified procurement benchmark builders from
``nsched_engine.benchmarks.procurement`` for public-hospital wards and adds a
12-nurse private-clinic outpatient seed with a two-segment morning-peak combo shift.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date
from typing import Any, Literal

from fastapi import Request
from nsched_engine.benchmarks.procurement import (
    WARD30_HISTORY_END,
    WARD30_HISTORY_START,
    WARD30_HORIZON_END,
    WARD30_HORIZON_START,
    WARD30_LEDGER_AS_OF,
    build_icu52_multi_ward_scenario,
    icu_a26_rule_entries,
    icu_a26_shift_specs,
    icu_a26_staff_specs,
    ward30_history_cells,
    ward30_ledger_opening,
    ward30_rule_entries,
    ward30_shift_specs,
    ward30_staff_specs,
)
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import WardScope
from nsched_api.db import Conn
from nsched_api.domain.rosters import (
    assignments_from_cells,
    insert_version,
    period_dates,
    roster_to_cells,
)
from nsched_api.domain.rules import RuleEntry
from nsched_api.domain.snapshot import build as build_snapshot
from nsched_api.domain.wards import bump_config_version, lock_config
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.jobs import store_input
from nsched_api.routes.periods import PERIOD_COLUMNS
from nsched_api.routes.shift_types import insert_shift_type
from nsched_api.routes.staff import insert_staff

DemoSeedId = Literal["ward_general_30", "icu_dual_ward_26", "clinic_outpatient_12"]

_VALID_API_POOLS = frozenset({"rotating", "fixed_admin", "fixed_night"})
_LEVEL_ORDER = ("N4", "N3", "N2", "N1", "N0")

_SHIFT_COLORS: dict[str, str] = {
    "A": "#4096ff",
    "P": "#fa8c16",
    "N": "#531dab",
    "办": "#13c2c2",
    "夜下": "#bfbfbf",
    "休": "#e8e8e8",
    "假": "#f5f5f5",
    "Z": "#fa541c",
    "D": "#1677ff",
    "E": "#722ed1",
}

DEMO_SEED_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "ward_general_30",
        "name": "公立综合常规病房（30人×7天跨月）",
        "track": "public_hospital",
        "staff_count": 30,
        "horizon_days": 7,
        "supports_code_only": True,
        "synthetic_notice": (
            "研发合成演示数据（含14天前序已发布跨月历史与台账期初），仅用于系统演练"
        ),
    },
    {
        "id": "icu_dual_ward_26",
        "name": "公立重症医学科单区切片（ICU-A 26人×14天）",
        "track": "public_hospital",
        "staff_count": 26,
        "horizon_days": 14,
        "supports_code_only": True,
        "synthetic_notice": "研发合成演示数据（52人双病区ICU中ICU-A单区切片），仅用于系统演练",
    },
    {
        "id": "clinic_outpatient_12",
        "name": "民营门诊护理（12人×7天两段早高峰）",
        "track": "private_clinic",
        "staff_count": 12,
        "horizon_days": 7,
        "supports_code_only": True,
        "synthetic_notice": "研发合成演示数据（含两段早高峰组合班），仅用于系统演练",
    },
)

_CATALOG_BY_ID: dict[str, dict[str, Any]] = {item["id"]: item for item in DEMO_SEED_CATALOG}

CLINIC12_HORIZON_START = date(2026, 11, 2)
CLINIC12_HORIZON_END = date(2026, 11, 8)


def list_demo_seeds() -> list[dict[str, Any]]:
    return [dict(item) for item in DEMO_SEED_CATALOG]


def _clinic12_staff_specs() -> list[dict[str, Any]]:
    levels = (
        "N3",
        "N3",
        "N3",
        "N2",
        "N2",
        "N2",
        "N2",
        "N1",
        "N1",
        "N1",
        "N0",
        "N0",
    )
    out: list[dict[str, Any]] = []
    for idx, level in enumerate(levels, start=1):
        labels = [level]
        if level == "N3":
            labels.append("senior")
        out.append({"id": f"CL-{idx:02d}", "labels": labels, "pools": ["rotating"]})
    return out


def _clinic12_shift_specs() -> list[dict[str, Any]]:
    return [
        {
            "code": "Z",
            "display_name": "两段早高峰组合班",
            "state": "work",
            "segments": [
                {"start": "08:00", "end": "12:00", "day_offset": 0},
                {"start": "14:00", "end": "18:00", "day_offset": 0},
            ],
            "paid_minutes": 480,
            "tags": ["day", "combo"],
        },
        {
            "code": "D",
            "display_name": "全天门诊",
            "state": "work",
            "segments": [{"start": "08:30", "end": "17:30", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "E",
            "display_name": "晚诊班",
            "state": "work",
            "segments": [{"start": "13:00", "end": "21:00", "day_offset": 0}],
            "paid_minutes": 480,
            "tags": ["evening"],
        },
        {
            "code": "休",
            "display_name": "休息",
            "state": "rest",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["off"],
            "counts_as_work_day": False,
            "counts_as_rest_day": True,
        },
        {
            "code": "假",
            "display_name": "请假",
            "state": "leave",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["leave"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
    ]


def _clinic12_rule_entries() -> list[dict[str, Any]]:
    return [
        {
            "id": "cov-Z",
            "template": "T02",
            "priority": "hard",
            "business_label": "两段早高峰组合班每日至少 3 人",
            "params": {"shifts": {"codes": ["Z"]}, "min": 3},
        },
        {
            "id": "cov-Z-senior",
            "template": "T02",
            "priority": "hard",
            "business_label": "两段早高峰组合班每日至少 1 名 N3",
            "params": {
                "staff": {"labels_any": ["N3"]},
                "shifts": {"codes": ["Z"]},
                "min": 1,
            },
        },
        {
            "id": "cov-D",
            "template": "T02",
            "priority": "hard",
            "business_label": "全天门诊每日至少 2 人",
            "params": {"shifts": {"codes": ["D"]}, "min": 2},
        },
        {
            "id": "cov-E",
            "template": "T02",
            "priority": "hard",
            "business_label": "晚诊班每日至少 2 人",
            "params": {"shifts": {"codes": ["E"]}, "min": 2},
        },
        {
            "id": "min-rest-11h",
            "template": "T05",
            "priority": "hard",
            "business_label": "相邻班次至少间隔 11 小时",
            "params": {"kind": "min_rest", "min_rest_hours": 11},
        },
        {
            "id": "max-5-work",
            "template": "T06",
            "priority": "hard",
            "business_label": "任意连续 6 天最多工作 5 天",
            "params": {
                "basis": "work_days",
                "window": "rolling",
                "window_days": 6,
                "max": 5,
            },
        },
        {
            "id": "min-2-off",
            "template": "T06",
            "priority": "hard",
            "business_label": "任意连续 7 天至少休息 2 天",
            "params": {
                "basis": "rest_days",
                "window": "rolling",
                "window_days": 7,
                "min": 2,
            },
        },
        {
            "id": "fair-E",
            "template": "T10",
            "priority": "normal",
            "weight": 3,
            "business_label": "晚诊班次数均衡",
            "params": {
                "shifts": {"codes": ["E"]},
                "max_spread": 1,
            },
        },
    ]


def _extract_level(labels: list[str]) -> str:
    for lvl in _LEVEL_ORDER:
        if lvl in labels:
            return lvl
    return "N1"


def _ensure_ward_empty(conn: Conn, ward_id: uuid.UUID) -> None:
    if (
        conn.execute("SELECT 1 FROM staff WHERE ward_id = %s LIMIT 1", (ward_id,)).fetchone()
        is not None
        or conn.execute(
            "SELECT 1 FROM shift_type WHERE ward_id = %s LIMIT 1", (ward_id,)
        ).fetchone()
        is not None
        or conn.execute(
            "SELECT 1 FROM schedule_period WHERE ward_id = %s LIMIT 1", (ward_id,)
        ).fetchone()
        is not None
        or conn.execute(
            "SELECT 1 FROM ledger_opening WHERE ward_id = %s LIMIT 1", (ward_id,)
        ).fetchone()
        is not None
    ):
        raise ApiError(
            409,
            "WARD_NOT_EMPTY",
            "科室已有人员、班种、排班周期或台账数据，不能灌入演示种子",
        )


def _insert_period(
    conn: Conn,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    start_date: date,
    end_date: date,
) -> dict[str, Any]:
    row = conn.execute(
        "INSERT INTO schedule_period "
        "(id, tenant_id, ward_id, start_date, end_date, holidays, origin) "
        f"VALUES (%s, %s, %s, %s, %s, %s, 'planned') RETURNING {PERIOD_COLUMNS}",
        (uuid7(), tenant_id, ward_id, start_date, end_date, []),
    ).fetchone()
    assert row is not None
    return row


def apply_demo_seed(
    conn: Conn,
    request: Request,
    scope: WardScope,
    *,
    seed_id: DemoSeedId,
    code_only: bool,
    expected_config_version: int,
    expected_rule_set_version: int,
    persist_rules: Callable[[list[RuleEntry], str], tuple[int, list[dict[str, Any]]]],
) -> dict[str, Any]:
    """Seed an empty ward in a single transaction (plan.md §2.6, S28-Q6)."""
    versions = lock_config(conn, scope.ward_id)
    if (
        versions["config_version"] != expected_config_version
        or versions["rule_set_version"] != expected_rule_set_version
    ):
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "科室配置或规则版本已变化，请刷新后重试",
            current_version=versions["config_version"],
        )
    _ensure_ward_empty(conn, scope.ward_id)

    if seed_id == "ward_general_30":
        shift_specs = ward30_shift_specs()
        staff_specs = ward30_staff_specs()
        rule_dicts = ward30_rule_entries()
        horizon_start, horizon_end = WARD30_HORIZON_START, WARD30_HORIZON_END
        opening_as_of: date | None = WARD30_LEDGER_AS_OF
        opening_ledgers: dict[str, dict[str, int]] = ward30_ledger_opening()
        history_span: tuple[date, date] | None = (WARD30_HISTORY_START, WARD30_HISTORY_END)
    elif seed_id == "icu_dual_ward_26":
        icu = build_icu52_multi_ward_scenario()
        shift_specs = icu_a26_shift_specs()
        staff_specs = icu_a26_staff_specs()
        rule_dicts = icu_a26_rule_entries()
        horizon_start, horizon_end = icu.horizon.start, icu.horizon.end
        opening_as_of = None
        opening_ledgers = {}
        history_span = None
    else:
        shift_specs = _clinic12_shift_specs()
        staff_specs = _clinic12_staff_specs()
        rule_dicts = _clinic12_rule_entries()
        horizon_start, horizon_end = CLINIC12_HORIZON_START, CLINIC12_HORIZON_END
        opening_as_of = None
        opening_ledgers = {}
        history_span = None

    # 1. Insert shift types
    shift_by_code: dict[str, dict[str, Any]] = {}
    for idx, spec in enumerate(shift_specs):
        row_values: dict[str, Any] = {
            "code": spec["code"],
            "display_name": spec["display_name"],
            "color": _SHIFT_COLORS.get(spec["code"], "#8c8c8c"),
            "state": spec["state"],
            "segments": spec.get("segments", []),
            "paid_minutes": spec.get("paid_minutes", 0),
            "tags": spec.get("tags", []),
            "sort_order": idx * 10,
        }
        if "counts_as_work_day" in spec:
            row_values["counts_as_work_day"] = spec["counts_as_work_day"]
        if "counts_as_rest_day" in spec:
            row_values["counts_as_rest_day"] = spec["counts_as_rest_day"]
        inserted = insert_shift_type(conn, scope.tenant_id, scope.ward_id, row_values)
        shift_by_code[inserted["code"]] = inserted

    # 2. Insert staff (never write staff_pregnancy_lactation)
    for idx, spec in enumerate(staff_specs, start=1):
        labels = list(spec.get("labels", []))
        level = _extract_level(labels)
        pools = [p for p in spec.get("pools", []) if p in _VALID_API_POOLS] or ["rotating"]
        name = f"{level}-{idx:02d}" if code_only else f"演示护士{idx:02d}"
        insert_staff(
            conn,
            scope.tenant_id,
            scope.ward_id,
            {
                "code": spec["id"],
                "employee_no": f"DEMO-{idx:03d}",
                "name": name,
                "labels": labels,
                "pools": pools,
                "sites": [],
                "long_absences": [],
                "phone": None,
                "mentor_qualified": "mentor" in labels or "N3" in labels or "N4" in labels,
            },
        )

    # 3. Insert ledger_opening if present
    if opening_as_of is not None and opening_ledgers:
        for ledger_key, counts in sorted(opening_ledgers.items()):
            for staff_code, count in sorted(counts.items()):
                conn.execute(
                    "INSERT INTO ledger_opening "
                    "(tenant_id, ward_id, ledger_key, staff_code, count, as_of) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (scope.tenant_id, scope.ward_id, ledger_key, staff_code, count, opening_as_of),
                )

    # 4. Bump config_version & save rule_set
    config_version = bump_config_version(conn, scope.ward_id)
    seed_meta = _CATALOG_BY_ID[seed_id]
    entries = [
        RuleEntry.model_validate(
            {"rule": rule, "meta": {"source_level": "ward", "origin": "template"}}
        )
        for rule in rule_dicts
    ]
    rule_set_version, _warnings = persist_rules(
        entries,
        f"灌入演示种子：{seed_meta['name']}",
    )

    # 5. Optional published history period (ward_general_30)
    history_period_id: uuid.UUID | None = None
    if history_span is not None:
        hist_start, hist_end = history_span
        hist_period = _insert_period(conn, scope.tenant_id, scope.ward_id, hist_start, hist_end)
        history_period_id = hist_period["id"]
        hist_snap = build_snapshot(conn, scope.ward_id, hist_period)
        hist_input = store_input(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=hist_period["id"],
            snap=hist_snap,
            detail="演示种子前序历史快照无效",
        )
        hist_dates = period_dates(hist_start, hist_end)
        hist_roster = {
            (str(c["staff_id"]), date.fromisoformat(str(c["date"]))): str(c["shift_code"])
            for c in ward30_history_cells()
        }
        hist_cells = roster_to_cells(hist_roster, hist_dates)
        hist_assignments = assignments_from_cells(
            hist_cells,
            hist_dates,
            scope.ward_id,
            shift_by_code,
            source="manual",
        )
        hist_ver = insert_version(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=hist_period["id"],
            source="manual",
            cells=hist_cells,
            input_row=hist_input,
            hard_violations=0,
            created_by=scope.principal.user_id,
            note="演示种子前序已发布历史",
            assignments=hist_assignments,
            has_multi_assignments=False,
        )
        conn.execute(
            "UPDATE schedule_period SET roster_version = %s, published_version = %s WHERE id = %s",
            (hist_ver, hist_ver, hist_period["id"]),
        )
        conn.execute(
            """
            INSERT INTO roster_publication
                (id, tenant_id, ward_id, period_id, version, kind, previous_version,
                 changes, notify, note, published_by)
            VALUES (%s, %s, %s, %s, %s, 'publish', NULL, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                hist_period["id"],
                hist_ver,
                Jsonb([]),
                sorted(hist_cells),
                "演示种子前序已发布历史",
                scope.principal.user_id,
            ),
        )

    # 6. Current planning period
    current_period = _insert_period(
        conn, scope.tenant_id, scope.ward_id, horizon_start, horizon_end
    )

    # 7. Audit event (no names or employee numbers in detail)
    audit.record(
        conn,
        request,
        scope,
        "ward.apply_demo_seed",
        "ward",
        str(scope.ward_id),
        {
            "seed_id": seed_id,
            "code_only": code_only,
            "staff_created": len(staff_specs),
            "shift_types_created": len(shift_specs),
            "has_history": history_period_id is not None,
        },
    )

    return {
        "seed_id": seed_id,
        "code_only": code_only,
        "is_synthetic_demo": True,
        "staff_created": len(staff_specs),
        "shift_types_created": len(shift_specs),
        "config_version": config_version,
        "rule_set_version": rule_set_version,
        "period_id": str(current_period["id"]),
        "history_period_id": str(history_period_id) if history_period_id else None,
    }
