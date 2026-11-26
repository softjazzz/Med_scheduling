"""Read-only pre-enqueue supply-demand preflight check (S32 AC-06).

Runs strictly read-only in milliseconds (<200 ms for 30-52 staff):
evaluates eligible coverage supply vs hard T02 demand, deducting interns,
approved leave requests, and pregnancy/lactation night restrictions, and
reports cross-ward support capacity plus read-only soft objective order.
"""

from __future__ import annotations

import time
import uuid
from datetime import date, timedelta
from typing import Any

from nsched_api.db import Conn
from nsched_api.domain.config import (
    NON_COVERAGE_LABELS,
    load_shift_types,
    load_staff,
)
from nsched_api.domain.rule_memory import for_period
from nsched_api.domain.rules import head_entries
from nsched_api.errors import ApiError


def soft_objective_order(*, department_load_balance_enabled: bool) -> list[dict[str, Any]]:
    return [
        {
            "rank": 1,
            "tier": "dept_balance",
            "label": "大科内各病区负荷均衡",
            "enabled": department_load_balance_enabled,
        },
        {
            "rank": 2,
            "tier": "high",
            "label": "跨周期公平",
            "enabled": True,
        },
        {
            "rank": 3,
            "tier": "normal",
            "label": "个人意愿满足",
            "enabled": True,
        },
    ]


def _rule_matches_date(dates_sel: dict[str, Any] | None, day: date, holidays: set[date]) -> bool:
    if not dates_sel:
        return True
    if dates_sel.get("range"):
        rng = dates_sel["range"]
        start = date.fromisoformat(str(rng["start"]))
        end = date.fromisoformat(str(rng["end"]))
        if not (start <= day <= end):
            return False
    if dates_sel.get("dates") and day.isoformat() not in set(dates_sel["dates"]):
        return False
    if dates_sel.get("weekdays") and day.weekday() not in set(dates_sel["weekdays"]):
        return False
    if dates_sel.get("holidays") is True and day not in holidays:
        return False
    return not (dates_sel.get("holidays") is False and day in holidays)


def _rule_shift_codes(
    shifts_sel: dict[str, Any] | None,
    all_shifts: list[dict[str, Any]],
) -> set[str]:
    if not shifts_sel:
        return {s["code"] for s in all_shifts if s.get("state") == "work"}
    matched = set(s["code"] for s in all_shifts)
    if shifts_sel.get("codes"):
        matched &= set(shifts_sel["codes"])
    if shifts_sel.get("states"):
        states = set(shifts_sel["states"])
        matched &= {s["code"] for s in all_shifts if s.get("state") in states}
    if shifts_sel.get("tags_any"):
        tags = set(shifts_sel["tags_any"])
        matched &= {s["code"] for s in all_shifts if set(s.get("tags") or ()) & tags}
    return matched


def _evaluate_ward_preflight(
    conn: Conn,
    *,
    ward_row: dict[str, Any],
    period_row: dict[str, Any],
    support_in_staff: int,
    support_out_staff: int,
    extra_period_ids: list[uuid.UUID] | None = None,
) -> tuple[dict[str, Any], int, int]:
    """Compute one ward's supply/demand stats; returns (summary, local_deficit, night_deficit)."""
    ward_id: uuid.UUID = ward_row["id"]
    period_id: uuid.UUID = period_row["id"]
    start_d: date = period_row["start_date"]
    end_d: date = period_row["end_date"]
    holidays: set[date] = set(period_row.get("holidays") or ())
    days = (end_d - start_d).days + 1
    dates = [start_d + timedelta(days=i) for i in range(days)]

    staff_rows = load_staff(conn, ward_id)
    shift_rows = load_shift_types(conn, ward_id)
    _rs_ver, entries = head_entries(conn, ward_id)
    rules, _notices = for_period(entries, start_d, end_d)

    total_staff = len(staff_rows)
    intern_codes = {s["code"] for s in staff_rows if set(s["labels"]) & NON_COVERAGE_LABELS}
    eligible_codes = {s["code"] for s in staff_rows if s["code"] not in intern_codes}
    eligible_staff = len(eligible_codes)

    work_codes = {s["code"] for s in shift_rows if s.get("state") == "work"}
    night_codes = {
        s["code"] for s in shift_rows if s.get("is_night") or "night" in (s.get("tags") or ())
    }

    # Leave requests in this period (or merged fortnight periods) for eligible staff
    all_pids = [period_id, *(extra_period_ids or ())]
    leave_rows = conn.execute(
        """
        SELECT r.start_date, r.end_date, s.code
          FROM period_request r
          JOIN staff s ON s.id = r.staff_id
         WHERE r.period_id = ANY(%s)
           AND r.kind = 'leave'
           AND r.withdrawn_at IS NULL
           AND s.archived_at IS NULL
        """,
        (all_pids,),
    ).fetchall()
    leave_on_day: dict[date, set[str]] = {d: set() for d in dates}
    for lr in leave_rows:
        code = str(lr["code"])
        if code not in eligible_codes:
            continue
        cur = max(start_d, lr["start_date"])
        stop = min(end_d, lr["end_date"])
        while cur <= stop:
            leave_on_day[cur].add(code)
            cur += timedelta(days=1)

    # Pregnancy / lactation restriction windows (night prohibition)
    restr_rows = conn.execute(
        """
        SELECT staff_code, start_date, end_date
          FROM effective_ward_restriction_windows(%s, %s, %s)
        """,
        (ward_id, start_d, end_d),
    ).fetchall()
    preg_on_day: dict[date, set[str]] = {d: set() for d in dates}
    preg_staff_set: set[str] = set()
    for rr in restr_rows:
        code = str(rr["staff_code"])
        if code not in eligible_codes:
            continue
        preg_staff_set.add(code)
        cur = max(start_d, rr["start_date"])
        stop = min(end_d, rr["end_date"])
        while cur <= stop:
            preg_on_day[cur].add(code)
            cur += timedelta(days=1)

    # Hard T02 coverage demand (unfiltered baseline rules only)
    demand_day: dict[date, int] = {d: 0 for d in dates}
    night_demand_day: dict[date, int] = {d: 0 for d in dates}
    for r in rules:
        if r.get("template") != "T02" or r.get("priority", "hard") != "hard":
            continue
        params = r.get("params") or {}
        req_min = params.get("min")
        if req_min is None or int(req_min) <= 0:
            continue
        staff_sel = params.get("staff") or {}
        if any(staff_sel.get(k) for k in ("ids", "labels_any", "labels_all", "pools_any")):
            continue
        matched_shifts = _rule_shift_codes(params.get("shifts"), shift_rows)
        if not matched_shifts or not (matched_shifts <= work_codes):
            continue
        is_night_rule = bool(matched_shifts <= night_codes)
        dates_sel = params.get("dates")
        val = int(req_min)
        for d in dates:
            if _rule_matches_date(dates_sel, d, holidays):
                demand_day[d] += val
                if is_night_rule:
                    night_demand_day[d] += val

    leave_person_days = sum(len(v) for v in leave_on_day.values())
    supply_person_shifts = sum(max(0, eligible_staff - len(leave_on_day[d])) for d in dates)
    night_supply_person_shifts = sum(
        max(0, eligible_staff - len(leave_on_day[d] | preg_on_day[d])) for d in dates
    )
    demand_person_shifts = sum(demand_day.values())
    night_demand_person_shifts = sum(night_demand_day.values())

    local_deficit = sum(
        max(0, demand_day[d] - max(0, eligible_staff - len(leave_on_day[d]))) for d in dates
    )
    night_deficit = sum(
        max(0, night_demand_day[d] - max(0, eligible_staff - len(leave_on_day[d] | preg_on_day[d])))
        for d in dates
    )

    summary: dict[str, Any] = {
        "ward_id": str(ward_id),
        "ward_code": ward_row["code"],
        "ward_name": ward_row["name"],
        "period_id": str(period_id),
        "days": days,
        "total_staff": total_staff,
        "eligible_staff": eligible_staff,
        "intern_count": len(intern_codes),
        "leave_person_days": leave_person_days,
        "pregnancy_restricted_staff": len(preg_staff_set),
        "support_in_staff": support_in_staff,
        "support_out_staff": support_out_staff,
        "supply_person_shifts": supply_person_shifts,
        "demand_person_shifts": demand_person_shifts,
        "night_supply_person_shifts": night_supply_person_shifts,
        "night_demand_person_shifts": night_demand_person_shifts,
        "deficit_person_shifts": max(local_deficit, night_deficit),
        "risk_level": "green",
    }
    return summary, local_deficit, night_deficit


def run_single_preflight(
    conn: Conn,
    *,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ward_row = conn.execute(
        "SELECT id, code, name, department_id FROM ward WHERE id = %s", (ward_id,)
    ).fetchone()
    if ward_row is None:
        raise ApiError(404, "WARD_NOT_FOUND", "没有找到这个病区")
    period_row = conn.execute(
        "SELECT id, ward_id, start_date, end_date, holidays FROM schedule_period "
        "WHERE id = %s AND ward_id = %s",
        (period_id, ward_id),
    ).fetchone()
    if period_row is None:
        raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到这个排班周期")

    sup_in = conn.execute(
        "SELECT count(DISTINCT staff_id) AS n FROM staff_support_ward "
        "WHERE support_ward_id = %s AND revoked_at IS NULL",
        (ward_id,),
    ).fetchone()
    sup_out = conn.execute(
        "SELECT count(DISTINCT staff_id) AS n FROM staff_support_ward "
        "WHERE home_ward_id = %s AND revoked_at IS NULL",
        (ward_id,),
    ).fetchone()
    support_in_staff = int(sup_in["n"]) if sup_in else 0
    support_out_staff = int(sup_out["n"]) if sup_out else 0

    summary, local_deficit, night_deficit = _evaluate_ward_preflight(
        conn,
        ward_row=ward_row,
        period_row=period_row,
        support_in_staff=support_in_staff,
        support_out_staff=support_out_staff,
    )

    risks: list[dict[str, Any]] = []
    if local_deficit > 0:
        summary["risk_level"] = "red"
        risks.append(
            {
                "level": "red",
                "code": "COVERAGE_DEFICIT",
                "ward_id": summary["ward_id"],
                "ward_name": summary["ward_name"],
                "message": (
                    f"{summary['ward_name']}存在 {local_deficit} 人班覆盖缺口（已扣减实习生与请假）"
                ),
            }
        )
    if night_deficit > 0:
        summary["risk_level"] = "red"
        risks.append(
            {
                "level": "red",
                "code": "NIGHT_COVERAGE_DEFICIT",
                "ward_id": summary["ward_id"],
                "ward_name": summary["ward_name"],
                "message": (
                    f"{summary['ward_name']}夜班存在 {night_deficit} 人班缺口"
                    "（已扣减请假与孕哺夜班禁忌）"
                ),
            }
        )
    if (
        not risks
        and summary["demand_person_shifts"] > 0
        and summary["supply_person_shifts"] < int(summary["demand_person_shifts"] * 1.15)
    ):
        summary["risk_level"] = "yellow"
        risks.append(
            {
                "level": "yellow",
                "code": "TIGHT_BUFFER",
                "ward_id": summary["ward_id"],
                "ward_name": summary["ward_name"],
                "message": f"{summary['ward_name']}可用人班余量偏紧，建议留意排班均衡或请假变动",
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "scope": "single",
        "risk_level": summary["risk_level"],
        "elapsed_ms": elapsed_ms,
        "soft_objective_order": soft_objective_order(department_load_balance_enabled=False),
        "wards": [summary],
        "risks": risks,
    }


def run_joint_preflight(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    ward_period_pairs: list[tuple[uuid.UUID, uuid.UUID]],
    department_load_balance_enabled: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    if len(ward_period_pairs) < 2:
        raise ApiError(422, "JOINT_WARDS_TOO_FEW", "大科联合排班至少需要选择 2 个病区")

    ordered = sorted(ward_period_pairs, key=lambda x: (x[0], x[1]))
    ward_ids = [w for w, _p in ordered]
    period_ids = [p for _w, p in ordered]
    if len(set(ward_ids)) != len(ward_ids) or len(set(period_ids)) != len(period_ids):
        raise ApiError(422, "JOINT_DUPLICATE_WARD", "联合排班病区或周期不能重复")

    ward_rows = conn.execute(
        "SELECT id, code, name, department_id FROM ward WHERE id = ANY(%s) ORDER BY id",
        (ward_ids,),
    ).fetchall()
    ward_by_id = {w["id"]: w for w in ward_rows}
    for wid in ward_ids:
        w = ward_by_id.get(wid)
        if w is None or w["department_id"] != department_id:
            raise ApiError(403, "WARD_FORBIDDEN", "所选病区不属于当前大科或没有访问权限")

    period_rows = conn.execute(
        "SELECT id, ward_id, start_date, end_date, holidays FROM schedule_period "
        "WHERE id = ANY(%s) ORDER BY id",
        (period_ids,),
    ).fetchall()
    period_by_id = {p["id"]: p for p in period_rows}

    start_d: date | None = None
    end_d: date | None = None
    for wid, pid in ordered:
        p = period_by_id.get(pid)
        if p is None or p["ward_id"] != wid:
            raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到对应病区的排班周期")
        if start_d is None:
            start_d, end_d = p["start_date"], p["end_date"]
        elif p["start_date"] != start_d or p["end_date"] != end_d:
            raise ApiError(422, "JOINT_PERIOD_MISMATCH", "联合排班的各病区周期起止日期必须一致")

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
    in_by_ward: dict[uuid.UUID, set[uuid.UUID]] = {wid: set() for wid in ward_ids}
    out_by_ward: dict[uuid.UUID, set[uuid.UUID]] = {wid: set() for wid in ward_ids}
    for sr in support_rows:
        in_by_ward[sr["support_ward_id"]].add(sr["staff_id"])
        out_by_ward[sr["home_ward_id"]].add(sr["staff_id"])

    summaries: list[dict[str, Any]] = []
    deficits: list[tuple[dict[str, Any], int, int]] = []
    for wid, pid in ordered:
        s, loc_def, night_def = _evaluate_ward_preflight(
            conn,
            ward_row=ward_by_id[wid],
            period_row=period_by_id[pid],
            support_in_staff=len(in_by_ward[wid]),
            support_out_staff=len(out_by_ward[wid]),
        )
        summaries.append(s)
        deficits.append((s, loc_def, night_def))

    total_supply = sum(s["supply_person_shifts"] for s in summaries)
    total_demand = sum(s["demand_person_shifts"] for s in summaries)
    total_night_supply = sum(s["night_supply_person_shifts"] for s in summaries)
    total_night_demand = sum(s["night_demand_person_shifts"] for s in summaries)

    risks: list[dict[str, Any]] = []
    for s, loc_def, night_def in deficits:
        days = s["days"]
        sup_cap = s["support_in_staff"] * days
        ward_risks: list[dict[str, Any]] = []
        if loc_def > 0:
            if sup_cap >= loc_def and total_supply >= total_demand:
                ward_risks.append(
                    {
                        "level": "yellow",
                        "code": "NEEDS_CROSS_WARD_SUPPORT",
                        "ward_id": s["ward_id"],
                        "ward_name": s["ward_name"],
                        "message": (
                            f"{s['ward_name']}本区存在 {loc_def} 人班缺口，"
                            f"可通过已授权跨区支援（{s['support_in_staff']} 人）补足"
                        ),
                    }
                )
            else:
                ward_risks.append(
                    {
                        "level": "red",
                        "code": "COVERAGE_DEFICIT",
                        "ward_id": s["ward_id"],
                        "ward_name": s["ward_name"],
                        "message": (
                            f"{s['ward_name']}存在 {loc_def} 人班覆盖缺口，"
                            "且跨区支援或大科总供应不足以补齐"
                        ),
                    }
                )
        if night_def > 0:
            if sup_cap >= night_def and total_night_supply >= total_night_demand:
                if not any(r["code"] == "NEEDS_CROSS_WARD_SUPPORT" for r in ward_risks):
                    ward_risks.append(
                        {
                            "level": "yellow",
                            "code": "NEEDS_CROSS_WARD_SUPPORT",
                            "ward_id": s["ward_id"],
                            "ward_name": s["ward_name"],
                            "message": (
                                f"{s['ward_name']}夜班存在 {night_def} 人班缺口，需启用跨区支援补足"
                            ),
                        }
                    )
            else:
                ward_risks.append(
                    {
                        "level": "red",
                        "code": "NIGHT_COVERAGE_DEFICIT",
                        "ward_id": s["ward_id"],
                        "ward_name": s["ward_name"],
                        "message": (
                            f"{s['ward_name']}夜班存在 {night_def} 人班缺口"
                            "（已扣减请假与孕哺夜班禁忌）"
                        ),
                    }
                )
        if (
            not ward_risks
            and s["demand_person_shifts"] > 0
            and s["supply_person_shifts"] < int(s["demand_person_shifts"] * 1.15)
        ):
            ward_risks.append(
                {
                    "level": "yellow",
                    "code": "TIGHT_BUFFER",
                    "ward_id": s["ward_id"],
                    "ward_name": s["ward_name"],
                    "message": f"{s['ward_name']}可用人班余量偏紧，建议留意大科负荷均衡",
                }
            )
        if any(r["level"] == "red" for r in ward_risks):
            s["risk_level"] = "red"
        elif any(r["level"] == "yellow" for r in ward_risks):
            s["risk_level"] = "yellow"
        risks.extend(ward_risks)

    overall = (
        "red"
        if any(r["level"] == "red" for r in risks)
        else "yellow"
        if any(r["level"] == "yellow" for r in risks)
        else "green"
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "scope": "joint",
        "risk_level": overall,
        "elapsed_ms": elapsed_ms,
        "soft_objective_order": soft_objective_order(
            department_load_balance_enabled=department_load_balance_enabled
        ),
        "wards": summaries,
        "risks": risks,
    }


def run_fortnight_joint_preflight(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    fortnight_wards: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]],
    department_load_balance_enabled: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    if len(fortnight_wards) < 2:
        raise ApiError(422, "JOINT_WARDS_TOO_FEW", "大科联合排班至少需要选择 2 个病区")

    ordered = sorted(fortnight_wards, key=lambda x: x[0])
    ward_ids = [w for w, _p1, _p2 in ordered]
    all_period_ids = [pid for _w, p1, p2 in ordered for pid in (p1, p2)]
    if len(set(ward_ids)) != len(ward_ids) or len(set(all_period_ids)) != len(all_period_ids):
        raise ApiError(422, "JOINT_DUPLICATE_WARD", "联合排班病区或周期不能重复")

    ward_rows = conn.execute(
        "SELECT id, code, name, department_id FROM ward WHERE id = ANY(%s) ORDER BY id",
        (ward_ids,),
    ).fetchall()
    ward_by_id = {w["id"]: w for w in ward_rows}
    for wid in ward_ids:
        w = ward_by_id.get(wid)
        if w is None or w["department_id"] != department_id:
            raise ApiError(403, "WARD_FORBIDDEN", "所选病区不属于当前大科或没有访问权限")

    period_rows = conn.execute(
        "SELECT id, ward_id, start_date, end_date, holidays FROM schedule_period "
        "WHERE id = ANY(%s) ORDER BY id",
        (all_period_ids,),
    ).fetchall()
    period_by_id = {p["id"]: p for p in period_rows}

    w1_s: date | None = None
    w1_e: date | None = None
    w2_s: date | None = None
    w2_e: date | None = None
    for wid, p1_id, p2_id in ordered:
        p1 = period_by_id.get(p1_id)
        p2 = period_by_id.get(p2_id)
        if p1 is None or p1["ward_id"] != wid or p2 is None or p2["ward_id"] != wid:
            raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到对应病区的排班周期")
        if (p1["end_date"] - p1["start_date"]).days + 1 != 7 or (
            p2["end_date"] - p2["start_date"]
        ).days + 1 != 7:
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
        if w1_s is None:
            w1_s, w1_e = p1["start_date"], p1["end_date"]
            w2_s, w2_e = p2["start_date"], p2["end_date"]
        elif (
            p1["start_date"] != w1_s
            or p1["end_date"] != w1_e
            or p2["start_date"] != w2_s
            or p2["end_date"] != w2_e
        ):
            raise ApiError(422, "JOINT_PERIOD_MISMATCH", "联合排班的各病区两周起止日期必须完全一致")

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
    in_by_ward: dict[uuid.UUID, set[uuid.UUID]] = {wid: set() for wid in ward_ids}
    out_by_ward: dict[uuid.UUID, set[uuid.UUID]] = {wid: set() for wid in ward_ids}
    for sr in support_rows:
        in_by_ward[sr["support_ward_id"]].add(sr["staff_id"])
        out_by_ward[sr["home_ward_id"]].add(sr["staff_id"])

    summaries: list[dict[str, Any]] = []
    deficits: list[tuple[dict[str, Any], int, int]] = []
    for wid, p1_id, p2_id in ordered:
        p1 = period_by_id[p1_id]
        p2 = period_by_id[p2_id]
        merged_period = {
            "id": p1["id"],
            "ward_id": wid,
            "start_date": p1["start_date"],
            "end_date": p2["end_date"],
            "holidays": sorted(set(p1["holidays"] or ()) | set(p2["holidays"] or ())),
        }
        s, loc_def, night_def = _evaluate_ward_preflight(
            conn,
            ward_row=ward_by_id[wid],
            period_row=merged_period,
            support_in_staff=len(in_by_ward[wid]),
            support_out_staff=len(out_by_ward[wid]),
            extra_period_ids=[p2_id],
        )
        s["week1_period_id"] = str(p1_id)
        s["week2_period_id"] = str(p2_id)
        summaries.append(s)
        deficits.append((s, loc_def, night_def))

    total_supply = sum(s["supply_person_shifts"] for s in summaries)
    total_demand = sum(s["demand_person_shifts"] for s in summaries)
    total_night_supply = sum(s["night_supply_person_shifts"] for s in summaries)
    total_night_demand = sum(s["night_demand_person_shifts"] for s in summaries)

    risks: list[dict[str, Any]] = []
    for s, loc_def, night_def in deficits:
        days = s["days"]
        sup_cap = s["support_in_staff"] * days
        ward_risks: list[dict[str, Any]] = []
        if loc_def > 0:
            if sup_cap >= loc_def and total_supply >= total_demand:
                ward_risks.append(
                    {
                        "level": "yellow",
                        "code": "NEEDS_CROSS_WARD_SUPPORT",
                        "ward_id": s["ward_id"],
                        "ward_name": s["ward_name"],
                        "message": (
                            f"{s['ward_name']}本区存在 {loc_def} 人班缺口，"
                            f"可通过已授权跨区支援（{s['support_in_staff']} 人）补足"
                        ),
                    }
                )
            else:
                ward_risks.append(
                    {
                        "level": "red",
                        "code": "COVERAGE_DEFICIT",
                        "ward_id": s["ward_id"],
                        "ward_name": s["ward_name"],
                        "message": (
                            f"{s['ward_name']}存在 {loc_def} 人班覆盖缺口，"
                            "且跨区支援或大科总供应不足以补齐"
                        ),
                    }
                )
        if night_def > 0:
            if sup_cap >= night_def and total_night_supply >= total_night_demand:
                if not any(r["code"] == "NEEDS_CROSS_WARD_SUPPORT" for r in ward_risks):
                    ward_risks.append(
                        {
                            "level": "yellow",
                            "code": "NEEDS_CROSS_WARD_SUPPORT",
                            "ward_id": s["ward_id"],
                            "ward_name": s["ward_name"],
                            "message": (
                                f"{s['ward_name']}夜班存在 {night_def} 人班缺口，需启用跨区支援补足"
                            ),
                        }
                    )
            else:
                ward_risks.append(
                    {
                        "level": "red",
                        "code": "NIGHT_COVERAGE_DEFICIT",
                        "ward_id": s["ward_id"],
                        "ward_name": s["ward_name"],
                        "message": (
                            f"{s['ward_name']}夜班存在 {night_def} 人班缺口"
                            "（已扣减请假与孕哺夜班禁忌）"
                        ),
                    }
                )
        if (
            not ward_risks
            and s["demand_person_shifts"] > 0
            and s["supply_person_shifts"] < int(s["demand_person_shifts"] * 1.15)
        ):
            ward_risks.append(
                {
                    "level": "yellow",
                    "code": "TIGHT_BUFFER",
                    "ward_id": s["ward_id"],
                    "ward_name": s["ward_name"],
                    "message": f"{s['ward_name']}可用人班余量偏紧，建议留意大科负荷均衡",
                }
            )
        if any(r["level"] == "red" for r in ward_risks):
            s["risk_level"] = "red"
        elif any(r["level"] == "yellow" for r in ward_risks):
            s["risk_level"] = "yellow"
        risks.extend(ward_risks)

    overall = (
        "red"
        if any(r["level"] == "red" for r in risks)
        else "yellow"
        if any(r["level"] == "yellow" for r in risks)
        else "green"
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "scope": "joint_fortnight",
        "risk_level": overall,
        "elapsed_ms": elapsed_ms,
        "soft_objective_order": soft_objective_order(
            department_load_balance_enabled=department_load_balance_enabled
        ),
        "wards": summaries,
        "risks": risks,
    }
