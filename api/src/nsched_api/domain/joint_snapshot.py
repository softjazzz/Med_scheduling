"""Multi-ward department joint solve snapshot assembly (S32 AC-01, AC-02, AC-04)."""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from nsched_engine.problem.models import StaffSelector
from nsched_engine.templates.params import RAW_SELECTOR_FIELDS

from nsched_api.db import Conn
from nsched_api.domain.config import (
    engine_shift,
    engine_staff,
    load_shift_types,
    load_staff,
)
from nsched_api.domain.snapshot import Snapshot, build
from nsched_api.errors import ApiError
from nsched_api.jobs import locked_cells


@dataclass(frozen=True)
class WardSnapshotMeta:
    ward_id: uuid.UUID
    ward_code: str
    ward_name: str
    period_id: uuid.UUID
    base_roster_version: int
    rule_set_version: int
    config_version: int
    requests_version: int
    single_snapshot: Snapshot
    staff_code_map: dict[str, str]  # original staff code -> joint staff id
    shift_by_code: dict[str, dict[str, Any]]
    week_index: int = 1


@dataclass(frozen=True)
class JointSnapshot:
    department_id: uuid.UUID
    start_date: date
    end_date: date
    problem: dict[str, Any]
    wards: tuple[WardSnapshotMeta, ...]
    # joint_staff_id -> (home_ward_id, home_ward_code, original_staff_code)
    staff_origin: dict[str, tuple[uuid.UUID, str, str]]
    split_mode: str = "single_period"


def _remap_staff_selector(
    selector: dict[str, Any],
    code_map: dict[str, str],
    ward_joint_ids: list[str],
    *,
    scope_to_ward: bool,
) -> dict[str, Any]:
    out = copy.deepcopy(selector)
    if "ids" in out and isinstance(out["ids"], list):
        out["ids"] = [code_map[c] for c in out["ids"] if c in code_map]
    elif scope_to_ward:
        out["ids"] = list(ward_joint_ids)
    if "exclude_ids" in out and isinstance(out["exclude_ids"], list):
        out["exclude_ids"] = [code_map[c] for c in out["exclude_ids"] if c in code_map]
    return out


def _safe_rule_id(ward_code: str, rule_id: str, used: set[str]) -> str:
    prefix = f"{ward_code}-"
    base = f"{prefix}{rule_id}"[:60]
    candidate = base
    n = 1
    while candidate in used:
        suffix = f"-{n}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        n += 1
    used.add(candidate)
    return candidate


def build_joint_snapshot(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    ward_period_pairs: list[tuple[uuid.UUID, uuid.UUID]],
    department_load_balance_enabled: bool = True,
    max_spread: int = 0,
) -> JointSnapshot:
    """Assemble a validated-ready multi-ward ScheduleProblem from locked wards and periods."""
    if len(ward_period_pairs) < 2:
        raise ApiError(
            422,
            "JOINT_WARDS_TOO_FEW",
            "大科联合排班至少需要选择 2 个病区",
        )

    ward_ids = [w for w, _p in ward_period_pairs]
    period_ids = [p for _w, p in ward_period_pairs]
    if len(set(ward_ids)) != len(ward_ids) or len(set(period_ids)) != len(period_ids):
        raise ApiError(422, "JOINT_DUPLICATE_WARD", "联合排班病区或周期不能重复")

    # Verify all wards belong to the same tenant and department
    ward_rows = conn.execute(
        """
        SELECT id, code, name, department_id, timezone, rule_set_version, config_version
          FROM ward
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (ward_ids,),
    ).fetchall()
    ward_by_id = {r["id"]: r for r in ward_rows}
    for wid in ward_ids:
        w = ward_by_id.get(wid)
        if w is None or w["department_id"] != department_id:
            raise ApiError(
                403,
                "WARD_FORBIDDEN",
                "所选病区不属于当前大科或没有访问权限",
            )

    period_rows = conn.execute(
        """
        SELECT id, ward_id, start_date, end_date, origin, holidays,
               roster_version, published_version, requests_version
          FROM schedule_period
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (period_ids,),
    ).fetchall()
    period_by_id = {r["id"]: r for r in period_rows}

    start_date: date | None = None
    end_date: date | None = None
    holidays: set[date] = set()
    timezone: str = "Asia/Shanghai"

    ordered_pairs = sorted(ward_period_pairs, key=lambda x: (x[0], x[1]))
    for wid, pid in ordered_pairs:
        p = period_by_id.get(pid)
        if p is None or p["ward_id"] != wid:
            raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到对应病区的排班周期")
        if p["origin"] != "planned":
            raise ApiError(409, "PERIOD_NOT_PLANNED", "仅待排班周期可发起联合排班")
        if p["published_version"] is not None:
            raise ApiError(
                409,
                "PERIOD_PUBLISHED",
                "存在已发布的排班周期，不能发起大科联合生成",
            )
        if start_date is None:
            start_date = p["start_date"]
            end_date = p["end_date"]
            timezone = ward_by_id[wid]["timezone"]
        elif p["start_date"] != start_date or p["end_date"] != end_date:
            raise ApiError(
                422,
                "JOINT_PERIOD_MISMATCH",
                "联合排班的各病区周期起止日期必须一致",
            )
        holidays.update(p["holidays"] or ())

    assert start_date is not None and end_date is not None

    # Load active support ward grants within this department & participating wards
    support_rows = conn.execute(
        """
        SELECT staff_id, home_ward_id, support_ward_id
          FROM staff_support_ward
         WHERE tenant_id = %s
           AND department_id = %s
           AND revoked_at IS NULL
           AND home_ward_id = ANY(%s)
           AND support_ward_id = ANY(%s)
        """,
        (tenant_id, department_id, ward_ids, ward_ids),
    ).fetchall()
    support_by_staff_uuid: dict[uuid.UUID, set[str]] = {}
    for sr in support_rows:
        target_code = ward_by_id[sr["support_ward_id"]]["code"]
        support_by_staff_uuid.setdefault(sr["staff_id"], set()).add(target_code)

    # First pass: inspect staff codes across wards to detect collisions
    raw_staff_by_ward: dict[uuid.UUID, list[dict[str, Any]]] = {}
    code_counts: dict[str, int] = {}
    for wid, _pid in ordered_pairs:
        st_rows = load_staff(conn, wid)
        raw_staff_by_ward[wid] = st_rows
        for s in st_rows:
            code_counts[s["code"]] = code_counts.get(s["code"], 0) + 1

    # Assemble combined shifts, staff, rules, fixed, history
    combined_wards: list[dict[str, Any]] = []
    combined_shifts_by_code: dict[str, dict[str, Any]] = {}
    combined_staff: list[dict[str, Any]] = []
    combined_rules: list[dict[str, Any]] = []
    combined_fixed: list[dict[str, Any]] = []
    combined_tail: list[dict[str, Any]] = []
    combined_external_nights: list[dict[str, Any]] = []
    combined_replaced_ids: set[str] = set()
    combined_ledgers: dict[str, dict[str, int]] = {}
    emergency_allow_t2_t3 = False
    enforce_overlap = False

    used_rule_ids: set[str] = set()
    staff_origin: dict[str, tuple[uuid.UUID, str, str]] = {}
    ward_metas: list[WardSnapshotMeta] = []

    for wid, pid in ordered_pairs:
        w = ward_by_id[wid]
        p = period_by_id[pid]
        wcode: str = w["code"]
        combined_wards.append({"id": wcode, "display_name": w["name"]})

        fixed_local = locked_cells(conn, p)
        single_snap = build(conn, wid, p, fixed=fixed_local)
        shifts = load_shift_types(conn, wid)
        shift_by_code = {s["code"]: s for s in shifts}
        for s in shifts:
            if s["code"] not in combined_shifts_by_code:
                combined_shifts_by_code[s["code"]] = engine_shift(s, on_date=start_date)

        # Build staff id mapping for this ward
        code_map: dict[str, str] = {}
        ward_joint_ids: list[str] = []
        for s in raw_staff_by_ward[wid]:
            orig = str(s["code"])
            jid = orig if code_counts[orig] == 1 else f"{wcode}:{orig}"[:64]
            code_map[orig] = jid
            ward_joint_ids.append(jid)
            staff_origin[jid] = (wid, wcode, orig)

            es = engine_staff(s)
            es["id"] = jid
            es["home_ward_id"] = wcode
            sup_codes = sorted(support_by_staff_uuid.get(s["id"], set()) - {wcode})
            if sup_codes:
                es["support_ward_ids"] = sup_codes
            combined_staff.append(es)

        # Remap rules from single_snap into multi-ward namespace
        for raw_rule in single_snap.problem.get("rules", []):
            rule = copy.deepcopy(raw_rule)
            tmpl = str(rule.get("template", ""))
            rule["id"] = _safe_rule_id(wcode, str(rule["id"]), used_rule_ids)
            params = rule.get("params") or {}
            if tmpl == "T02":
                # Ward-level coverage: set ward_id, keep staff selector unscoped so authorized
                # cross-ward supporters can satisfy this ward's coverage!
                params["ward_id"] = wcode
                if isinstance(params.get("staff"), dict):
                    params["staff"] = _remap_staff_selector(
                        params["staff"], code_map, ward_joint_ids, scope_to_ward=False
                    )
            else:
                for field_name, kind in RAW_SELECTOR_FIELDS.get(tmpl, {}).items():
                    if kind is not StaffSelector:
                        continue
                    sel = params.get(field_name)
                    if isinstance(sel, dict):
                        params[field_name] = _remap_staff_selector(
                            sel, code_map, ward_joint_ids, scope_to_ward=True
                        )
                    else:
                        params[field_name] = {"ids": list(ward_joint_ids)}
            rule["params"] = params
            combined_rules.append(rule)

        # Remap fixed cells (locked cells)
        for fx in single_snap.problem.get("fixed", []):
            jid = code_map.get(str(fx["staff_id"]))
            if jid is None:
                continue
            item = dict(fx)
            item["staff_id"] = jid
            shift_meta = shift_by_code.get(str(fx["shift_code"]))
            if shift_meta and shift_meta.get("state") == "work":
                item["ward_id"] = wcode
            combined_fixed.append(item)

        # Remap history
        hist = single_snap.problem.get("history") or {}
        for tail_item in hist.get("tail", []):
            jid = code_map.get(str(tail_item["staff_id"]))
            if jid is not None:
                combined_tail.append(dict(tail_item) | {"staff_id": jid})
        for ext_item in hist.get("external_published_nights", []):
            jid = code_map.get(str(ext_item["staff_id"]))
            if jid is not None:
                combined_external_nights.append(dict(ext_item) | {"staff_id": jid})
        combined_replaced_ids.update(hist.get("replaced_assignment_ids", []))
        for lkey, balances_map in (hist.get("ledgers") or {}).items():
            dest = combined_ledgers.setdefault(lkey, {})
            for orig_code, val in balances_map.items():
                if orig_code in code_map:
                    dest[code_map[orig_code]] = val

        if single_snap.problem.get("emergency_allow_tier2_tier3"):
            emergency_allow_t2_t3 = True
        if single_snap.problem.get("enforce_segment_overlap"):
            enforce_overlap = True

        ward_metas.append(
            WardSnapshotMeta(
                ward_id=wid,
                ward_code=wcode,
                ward_name=w["name"],
                period_id=pid,
                base_roster_version=int(p["roster_version"]),
                rule_set_version=single_snap.rule_set_version,
                config_version=single_snap.config_version,
                requests_version=single_snap.requests_version,
                single_snapshot=single_snap,
                staff_code_map=code_map,
                shift_by_code=shift_by_code,
            )
        )

    if department_load_balance_enabled:
        combined_rules.append(
            {
                "id": _safe_rule_id("DEPT", "load-balance", used_rule_ids),
                "template": "T14",
                "priority": "dept_balance",
                "business_label": "大科内各病区负荷均衡",
                "params": {
                    "ward_ids": [w["id"] for w in combined_wards],
                    "shifts": {"states": ["work"]},
                    "max_spread": max_spread,
                },
            }
        )

    history_out: dict[str, Any] = {"tail": combined_tail}
    if combined_external_nights:
        history_out["external_published_nights"] = combined_external_nights
    if combined_replaced_ids:
        history_out["replaced_assignment_ids"] = sorted(combined_replaced_ids)
    if combined_ledgers:
        history_out["ledgers"] = combined_ledgers

    problem: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "timezone": timezone,
            "holidays": sorted(d.isoformat() for d in holidays),
        },
        "wards": combined_wards,
        "shift_types": [combined_shifts_by_code[k] for k in sorted(combined_shifts_by_code)],
        "staff": combined_staff,
        "rules": combined_rules,
        "history": history_out,
    }
    if emergency_allow_t2_t3:
        problem["emergency_allow_tier2_tier3"] = True
    if enforce_overlap:
        problem["enforce_segment_overlap"] = True
    if combined_fixed:
        problem["fixed"] = combined_fixed

    return JointSnapshot(
        department_id=department_id,
        start_date=start_date,
        end_date=end_date,
        problem=problem,
        wards=tuple(ward_metas),
        staff_origin=staff_origin,
        split_mode="single_period",
    )


def build_fortnight_joint_snapshot(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    fortnight_wards: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]],
    department_load_balance_enabled: bool = True,
    max_spread: int = 0,
) -> JointSnapshot:
    """Assemble a 14-day merged multi-ward ScheduleProblem from contiguous 7+7 weekly periods."""
    if len(fortnight_wards) < 2:
        raise ApiError(
            422,
            "JOINT_WARDS_TOO_FEW",
            "大科联合排班至少需要选择 2 个病区",
        )

    ward_ids = [w for w, _p1, _p2 in fortnight_wards]
    all_period_ids = [pid for _w, p1, p2 in fortnight_wards for pid in (p1, p2)]
    if len(set(ward_ids)) != len(ward_ids) or len(set(all_period_ids)) != len(all_period_ids):
        raise ApiError(422, "JOINT_DUPLICATE_WARD", "联合排班病区或周期不能重复")

    ward_rows = conn.execute(
        """
        SELECT id, code, name, department_id, timezone, rule_set_version, config_version
          FROM ward
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (ward_ids,),
    ).fetchall()
    ward_by_id = {r["id"]: r for r in ward_rows}
    for wid in ward_ids:
        w = ward_by_id.get(wid)
        if w is None or w["department_id"] != department_id:
            raise ApiError(
                403,
                "WARD_FORBIDDEN",
                "所选病区不属于当前大科或没有访问权限",
            )

    period_rows = conn.execute(
        """
        SELECT id, ward_id, start_date, end_date, origin, holidays,
               roster_version, published_version, requests_version
          FROM schedule_period
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (all_period_ids,),
    ).fetchall()
    period_by_id = {r["id"]: r for r in period_rows}

    w1_start: date | None = None
    w1_end: date | None = None
    w2_start: date | None = None
    w2_end: date | None = None
    holidays: set[date] = set()
    timezone: str = "Asia/Shanghai"

    ordered_wards = sorted(fortnight_wards, key=lambda x: x[0])
    for wid, p1_id, p2_id in ordered_wards:
        p1 = period_by_id.get(p1_id)
        p2 = period_by_id.get(p2_id)
        if p1 is None or p1["ward_id"] != wid or p2 is None or p2["ward_id"] != wid:
            raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到对应病区的排班周期")
        for p in (p1, p2):
            if p["origin"] != "planned":
                raise ApiError(409, "PERIOD_NOT_PLANNED", "仅待排班周期可发起联合排班")
            if p["published_version"] is not None:
                raise ApiError(
                    409,
                    "PERIOD_PUBLISHED",
                    "存在已发布的排班周期，不能发起大科联合生成",
                )
        d1 = (p1["end_date"] - p1["start_date"]).days + 1
        d2 = (p2["end_date"] - p2["start_date"]).days + 1
        if d1 != 7 or d2 != 7:
            raise ApiError(
                422,
                "FORTNIGHT_WEEK_LENGTH_INVALID",
                "14 天拆两周联合求解要求每周周期长度严格为 7 天",
            )
        if p2["start_date"] != p1["end_date"] + timedelta(days=1):
            raise ApiError(
                422,
                "FORTNIGHT_WEEKS_NOT_CONTIGUOUS",
                "第 2 周起始日期必须紧邻第 1 周结束日期的次日，不能存在间隔或重叠",
            )
        if w1_start is None:
            w1_start, w1_end = p1["start_date"], p1["end_date"]
            w2_start, w2_end = p2["start_date"], p2["end_date"]
            timezone = ward_by_id[wid]["timezone"]
        elif (
            p1["start_date"] != w1_start
            or p1["end_date"] != w1_end
            or p2["start_date"] != w2_start
            or p2["end_date"] != w2_end
        ):
            raise ApiError(
                422,
                "JOINT_PERIOD_MISMATCH",
                "联合排班的各病区两周起止日期必须完全一致",
            )
        holidays.update(p1["holidays"] or ())
        holidays.update(p2["holidays"] or ())

    assert w1_start is not None and w2_end is not None

    support_rows = conn.execute(
        """
        SELECT staff_id, home_ward_id, support_ward_id
          FROM staff_support_ward
         WHERE tenant_id = %s
           AND department_id = %s
           AND revoked_at IS NULL
           AND home_ward_id = ANY(%s)
           AND support_ward_id = ANY(%s)
        """,
        (tenant_id, department_id, ward_ids, ward_ids),
    ).fetchall()
    support_by_staff_uuid: dict[uuid.UUID, set[str]] = {}
    for sr in support_rows:
        target_code = ward_by_id[sr["support_ward_id"]]["code"]
        support_by_staff_uuid.setdefault(sr["staff_id"], set()).add(target_code)

    raw_staff_by_ward: dict[uuid.UUID, list[dict[str, Any]]] = {}
    code_counts: dict[str, int] = {}
    for wid, _p1, _p2 in ordered_wards:
        st_rows = load_staff(conn, wid)
        raw_staff_by_ward[wid] = st_rows
        for s in st_rows:
            code_counts[s["code"]] = code_counts.get(s["code"], 0) + 1

    combined_wards: list[dict[str, Any]] = []
    combined_shifts_by_code: dict[str, dict[str, Any]] = {}
    combined_staff: list[dict[str, Any]] = []
    combined_rules: list[dict[str, Any]] = []
    combined_fixed: list[dict[str, Any]] = []
    combined_tail: list[dict[str, Any]] = []
    combined_external_nights: list[dict[str, Any]] = []
    combined_replaced_ids: set[str] = set()
    combined_ledgers: dict[str, dict[str, int]] = {}
    emergency_allow_t2_t3 = False
    enforce_overlap = False

    used_rule_ids: set[str] = set()
    staff_origin: dict[str, tuple[uuid.UUID, str, str]] = {}
    ward_metas: list[WardSnapshotMeta] = []

    for wid, p1_id, p2_id in ordered_wards:
        w = ward_by_id[wid]
        p1 = period_by_id[p1_id]
        p2 = period_by_id[p2_id]
        wcode: str = w["code"]
        combined_wards.append({"id": wcode, "display_name": w["name"]})

        merged_period = {
            "id": p1["id"],
            "ward_id": wid,
            "start_date": w1_start,
            "end_date": w2_end,
            "holidays": sorted(set(p1["holidays"] or ()) | set(p2["holidays"] or ())),
            "requests_version": p1["requests_version"],
        }
        fixed_local = locked_cells(conn, p1) + locked_cells(conn, p2)
        merged_snap = build(
            conn,
            wid,
            merged_period,
            fixed=fixed_local,
            extra_period_ids=[p2["id"]],
        )
        shifts = load_shift_types(conn, wid)
        shift_by_code = {s["code"]: s for s in shifts}
        for s in shifts:
            if s["code"] not in combined_shifts_by_code:
                combined_shifts_by_code[s["code"]] = engine_shift(s, on_date=w1_start)

        code_map: dict[str, str] = {}
        ward_joint_ids: list[str] = []
        for s in raw_staff_by_ward[wid]:
            orig = str(s["code"])
            jid = orig if code_counts[orig] == 1 else f"{wcode}:{orig}"[:64]
            code_map[orig] = jid
            ward_joint_ids.append(jid)
            staff_origin[jid] = (wid, wcode, orig)

            es = engine_staff(s)
            es["id"] = jid
            es["home_ward_id"] = wcode
            sup_codes = sorted(support_by_staff_uuid.get(s["id"], set()) - {wcode})
            if sup_codes:
                es["support_ward_ids"] = sup_codes
            combined_staff.append(es)

        for raw_rule in merged_snap.problem.get("rules", []):
            rule = copy.deepcopy(raw_rule)
            tmpl = str(rule.get("template", ""))
            rule["id"] = _safe_rule_id(wcode, str(rule["id"]), used_rule_ids)
            params = rule.get("params") or {}
            if tmpl == "T02":
                params["ward_id"] = wcode
                if isinstance(params.get("staff"), dict):
                    params["staff"] = _remap_staff_selector(
                        params["staff"], code_map, ward_joint_ids, scope_to_ward=False
                    )
            else:
                for field_name, kind in RAW_SELECTOR_FIELDS.get(tmpl, {}).items():
                    if kind is not StaffSelector:
                        continue
                    sel = params.get(field_name)
                    if isinstance(sel, dict):
                        params[field_name] = _remap_staff_selector(
                            sel, code_map, ward_joint_ids, scope_to_ward=True
                        )
                    else:
                        params[field_name] = {"ids": list(ward_joint_ids)}
            rule["params"] = params
            combined_rules.append(rule)

        for fx in merged_snap.problem.get("fixed", []):
            jid = code_map.get(str(fx["staff_id"]))
            if jid is None:
                continue
            item = dict(fx)
            item["staff_id"] = jid
            shift_meta = shift_by_code.get(str(fx["shift_code"]))
            if shift_meta and shift_meta.get("state") == "work":
                item["ward_id"] = wcode
            combined_fixed.append(item)

        hist = merged_snap.problem.get("history") or {}
        for tail_item in hist.get("tail", []):
            jid = code_map.get(str(tail_item["staff_id"]))
            if jid is not None:
                combined_tail.append(dict(tail_item) | {"staff_id": jid})
        for ext_item in hist.get("external_published_nights", []):
            jid = code_map.get(str(ext_item["staff_id"]))
            if jid is not None:
                combined_external_nights.append(dict(ext_item) | {"staff_id": jid})
        combined_replaced_ids.update(hist.get("replaced_assignment_ids", []))
        for lkey, balances_map in (hist.get("ledgers") or {}).items():
            dest = combined_ledgers.setdefault(lkey, {})
            for orig_code, val in balances_map.items():
                if orig_code in code_map:
                    dest[code_map[orig_code]] = val

        if merged_snap.problem.get("emergency_allow_tier2_tier3"):
            emergency_allow_t2_t3 = True
        if merged_snap.problem.get("enforce_segment_overlap"):
            enforce_overlap = True

        for week_idx, p_week in ((1, p1), (2, p2)):
            ward_metas.append(
                WardSnapshotMeta(
                    ward_id=wid,
                    ward_code=wcode,
                    ward_name=w["name"],
                    period_id=p_week["id"],
                    base_roster_version=int(p_week["roster_version"]),
                    rule_set_version=merged_snap.rule_set_version,
                    config_version=merged_snap.config_version,
                    requests_version=int(p_week["requests_version"]),
                    single_snapshot=merged_snap,
                    staff_code_map=code_map,
                    shift_by_code=shift_by_code,
                    week_index=week_idx,
                )
            )

    if department_load_balance_enabled:
        combined_rules.append(
            {
                "id": _safe_rule_id("DEPT", "load-balance", used_rule_ids),
                "template": "T14",
                "priority": "dept_balance",
                "business_label": "大科内各病区负荷均衡",
                "params": {
                    "ward_ids": [w["id"] for w in combined_wards],
                    "shifts": {"states": ["work"]},
                    "max_spread": max_spread,
                },
            }
        )

    history_out: dict[str, Any] = {"tail": combined_tail}
    if combined_external_nights:
        history_out["external_published_nights"] = combined_external_nights
    if combined_replaced_ids:
        history_out["replaced_assignment_ids"] = sorted(combined_replaced_ids)
    if combined_ledgers:
        history_out["ledgers"] = combined_ledgers

    problem: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": w1_start.isoformat(),
            "end": w2_end.isoformat(),
            "timezone": timezone,
            "holidays": sorted(d.isoformat() for d in holidays),
        },
        "wards": combined_wards,
        "shift_types": [combined_shifts_by_code[k] for k in sorted(combined_shifts_by_code)],
        "staff": combined_staff,
        "rules": combined_rules,
        "history": history_out,
    }
    if emergency_allow_t2_t3:
        problem["emergency_allow_tier2_tier3"] = True
    if enforce_overlap:
        problem["enforce_segment_overlap"] = True
    if combined_fixed:
        problem["fixed"] = combined_fixed

    return JointSnapshot(
        department_id=department_id,
        start_date=w1_start,
        end_date=w2_end,
        problem=problem,
        wards=tuple(ward_metas),
        staff_origin=staff_origin,
        split_mode="fortnight_split",
    )
