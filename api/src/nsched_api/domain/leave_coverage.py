"""Leave same-day conflict evaluation and embargo / min-on-duty baseline guards (S35 AC-03)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from nsched_api.db import Conn
from nsched_api.domain.config import NON_COVERAGE_LABELS, load_shift_types, load_staff
from nsched_api.domain.rosters import load_version
from nsched_api.errors import ApiError

SENIOR_N3_LABELS = frozenset({"N3", "N4"})

RULE_COLUMNS = (
    "id, ward_id, rule_kind, name, start_date, end_date, min_total_on_duty, "
    "min_senior_n3, min_mentor_count, active, version, created_at, updated_at"
)


def rule_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "rule_kind": row["rule_kind"],
        "name": row["name"],
        "start_date": row["start_date"].isoformat(),
        "end_date": row["end_date"].isoformat(),
        "min_total_on_duty": row["min_total_on_duty"],
        "min_senior_n3": row["min_senior_n3"],
        "min_mentor_count": row["min_mentor_count"],
        "active": bool(row["active"]),
        "version": row["version"],
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }


def _in_long_absence(staff: Mapping[str, Any], day: date) -> bool:
    for item in staff.get("long_absences") or ():
        start_raw = item.get("start")
        end_raw = item.get("end")
        if not start_raw or not end_raw:
            continue
        s_day = date.fromisoformat(str(start_raw))
        e_day = date.fromisoformat(str(end_raw))
        if s_day <= day <= e_day:
            return True
    return False


def _is_eligible_on_day(staff: Mapping[str, Any], day: date) -> bool:
    if set(staff.get("labels") or ()) & NON_COVERAGE_LABELS:
        return False
    emp_start = staff.get("employment_start")
    emp_end = staff.get("employment_end")
    if emp_start is not None and day < emp_start:
        return False
    if emp_end is not None and day > emp_end:
        return False
    return not _in_long_absence(staff, day)


def _scheduled_work_counts(
    conn: Conn,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
    start_date: date,
    end_date: date,
    *,
    is_nurse: bool = False,
) -> dict[date, int]:
    if is_nurse:
        auth_ver = period.get("published_version") or 0
    else:
        auth_ver = period.get("published_version") or period.get("roster_version") or 0
    if auth_ver < 1:
        return {}
    roster_row = load_version(conn, period["id"], int(auth_ver))
    work_codes = {
        s["code"]
        for s in load_shift_types(conn, ward_id, include_archived=True)
        if s["state"] == "work"
    }
    period_start: date = period["start_date"]
    counts: dict[date, int] = {}
    cells: Mapping[str, list[str]] = roster_row.get("cells") or {}
    for row in cells.values():
        for idx, code in enumerate(row):
            day = period_start + timedelta(days=idx)
            if start_date <= day <= end_date and code in work_codes:
                counts[day] = counts.get(day, 0) + 1
    return counts


def evaluate_leave_conflicts(
    conn: Conn,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
    start_date: date,
    end_date: date,
    *,
    staff_id: uuid.UUID | None = None,
    is_nurse: bool = False,
) -> dict[str, Any]:
    """Evaluate same-day leave collisions, embargo hits, and min-on-duty projections.

    Never queries or discloses ``staff_pregnancy_lactation`` for any role.
    """
    active_staff = load_staff(conn, ward_id, include_archived=False)
    staff_by_id = {s["id"]: s for s in active_staff}

    leave_rows = conn.execute(
        """
        SELECT r.staff_id, r.start_date, r.end_date, s.code AS staff_code, s.name AS staff_name
        FROM period_request r
        JOIN staff s ON s.id = r.staff_id
        WHERE r.period_id = %s
          AND r.ward_id = %s
          AND r.kind = 'leave'
          AND r.withdrawn_at IS NULL
          AND r.start_date <= %s
          AND r.end_date >= %s
        ORDER BY s.code, r.id
        """,
        (period["id"], ward_id, end_date, start_date),
    ).fetchall()

    rules = conn.execute(
        f"""
        SELECT {RULE_COLUMNS}
        FROM ward_leave_coverage_rule
        WHERE ward_id = %s
          AND active
          AND start_date <= %s
          AND end_date >= %s
        ORDER BY start_date, id
        """,
        (ward_id, end_date, start_date),
    ).fetchall()

    work_counts = _scheduled_work_counts(
        conn, ward_id, period, start_date, end_date, is_nurse=is_nurse
    )

    days_out: list[dict[str, Any]] = []
    cur = start_date
    while cur <= end_date:
        eligible = [s for s in active_staff if _is_eligible_on_day(s, cur)]
        eligible_ids = {s["id"] for s in eligible}

        # Deduplicate existing leaves on this day by staff_id
        existing_leave_map: dict[uuid.UUID, dict[str, str]] = {}
        for lr in leave_rows:
            if (
                lr["start_date"] <= cur <= lr["end_date"]
                and lr["staff_id"] not in existing_leave_map
            ):
                existing_leave_map[lr["staff_id"]] = {
                    "staff_id": str(lr["staff_id"]),
                    "staff_code": lr["staff_code"],
                    "staff_name": lr["staff_name"],
                }

        existing_eligible_leaves = set(existing_leave_map) & eligible_ids
        projected_leave_ids = set(existing_eligible_leaves)
        if staff_id is not None and staff_id in eligible_ids:
            projected_leave_ids.add(staff_id)

        remaining = [s for s in eligible if s["id"] not in projected_leave_ids]
        rem_total = len(remaining)
        rem_n3 = sum(1 for s in remaining if set(s.get("labels") or ()) & SENIOR_N3_LABELS)
        rem_mentors = sum(1 for s in remaining if bool(s.get("mentor_qualified")))

        day_embargoes = [
            {
                "id": str(r["id"]),
                "name": r["name"],
                "start_date": r["start_date"].isoformat(),
                "end_date": r["end_date"].isoformat(),
            }
            for r in rules
            if r["rule_kind"] == "embargo" and r["start_date"] <= cur <= r["end_date"]
        ]
        day_min_rules = [
            {
                "id": str(r["id"]),
                "name": r["name"],
                "min_total_on_duty": r["min_total_on_duty"],
                "min_senior_n3": r["min_senior_n3"],
                "min_mentor_count": r["min_mentor_count"],
            }
            for r in rules
            if r["rule_kind"] == "min_on_duty" and r["start_date"] <= cur <= r["end_date"]
        ]

        breached_min_rules: list[dict[str, Any]] = []
        for mr in day_min_rules:
            req_total = mr["min_total_on_duty"]
            req_n3 = mr["min_senior_n3"]
            req_mentor = mr["min_mentor_count"]
            if (
                (req_total is not None and rem_total < req_total)
                or (req_n3 is not None and rem_n3 < req_n3)
                or (req_mentor is not None and rem_mentors < req_mentor)
            ):
                breached_min_rules.append(mr)

        would_breach = bool(day_embargoes or breached_min_rules)
        days_out.append(
            {
                "date": cur.isoformat(),
                "total_active_staff": len(eligible),
                "existing_leave_count": len(existing_leave_map),
                "existing_leaves": [] if is_nurse else list(existing_leave_map.values()),
                "scheduled_work_count": work_counts.get(cur, 0),
                "embargo_hits": day_embargoes,
                "min_on_duty_rules": day_min_rules,
                "projected_remaining_on_duty": rem_total,
                "projected_remaining_n3": rem_n3,
                "projected_remaining_mentors": rem_mentors,
                "would_breach_baseline": would_breach,
                "_breached_min_rules": breached_min_rules,
            }
        )
        cur += timedelta(days=1)

    candidate_info = None
    if staff_id is not None and staff_id in staff_by_id and not is_nurse:
        st = staff_by_id[staff_id]
        candidate_info = {
            "staff_id": str(st["id"]),
            "staff_code": st["code"],
            "staff_name": st["name"],
        }

    return {
        "period_id": str(period["id"]),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "candidate": candidate_info,
        "days": [{k: v for k, v in d.items() if not k.startswith("_")} for d in days_out],
        "_raw_days": days_out,
    }


def enforce_leave_coverage_rules(
    conn: Conn,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
    *,
    staff_id: uuid.UUID,
    start_date: date,
    end_date: date,
) -> None:
    """Block leave submission if any date hits an embargo or breaches min-on-duty baseline."""
    result = evaluate_leave_conflicts(
        conn,
        ward_id,
        period,
        start_date,
        end_date,
        staff_id=staff_id,
        is_nurse=False,
    )
    raw_days: list[dict[str, Any]] = result["_raw_days"]

    embargo_dates: list[str] = []
    embargo_names: list[str] = []
    embargo_errors: list[dict[str, str]] = []
    for d in raw_days:
        if d["embargo_hits"]:
            embargo_dates.append(d["date"])
            for hit in d["embargo_hits"]:
                if hit["name"] not in embargo_names:
                    embargo_names.append(hit["name"])
                embargo_errors.append(
                    {
                        "path": "start_date",
                        "date": d["date"],
                        "message": f"{d['date']} 命中禁休期「{hit['name']}」，禁止请假",
                    }
                )
    if embargo_dates:
        raise ApiError(
            422,
            "LEAVE_EMBARGO_BLOCKED",
            "所选日期处于病区禁休期，无法提交请假",
            f"命中禁休期：{'、'.join(embargo_names)}（冲突日期：{'、'.join(embargo_dates)}）",
            errors=embargo_errors,
            conflict_dates=embargo_dates,
            rule_names=embargo_names,
        )

    breach_dates: list[str] = []
    breach_errors: list[dict[str, str]] = []
    required_summary: dict[str, dict[str, int | None]] = {}
    remaining_summary: dict[str, dict[str, int]] = {}
    for d in raw_days:
        breached = d["_breached_min_rules"]
        if not breached:
            continue
        breach_dates.append(d["date"])
        remaining_summary[d["date"]] = {
            "total_on_duty": d["projected_remaining_on_duty"],
            "senior_n3": d["projected_remaining_n3"],
            "mentor_count": d["projected_remaining_mentors"],
        }
        first = breached[0]
        required_summary[d["date"]] = {
            "min_total_on_duty": first["min_total_on_duty"],
            "min_senior_n3": first["min_senior_n3"],
            "min_mentor_count": first["min_mentor_count"],
        }
        for mr in breached:
            parts: list[str] = []
            if (
                mr["min_total_on_duty"] is not None
                and d["projected_remaining_on_duty"] < mr["min_total_on_duty"]
            ):
                parts.append(f"总在岗 {d['projected_remaining_on_duty']}/{mr['min_total_on_duty']}")
            if (
                mr["min_senior_n3"] is not None
                and d["projected_remaining_n3"] < mr["min_senior_n3"]
            ):
                parts.append(f"N3+ {d['projected_remaining_n3']}/{mr['min_senior_n3']}")
            if (
                mr["min_mentor_count"] is not None
                and d["projected_remaining_mentors"] < mr["min_mentor_count"]
            ):
                parts.append(f"带教 {d['projected_remaining_mentors']}/{mr['min_mentor_count']}")
            breach_errors.append(
                {
                    "path": "start_date",
                    "date": d["date"],
                    "message": (
                        f"{d['date']} 跌破最小在岗底线「{mr['name']}」（{'，'.join(parts)}）"
                    ),
                }
            )

    if breach_dates:
        raise ApiError(
            422,
            "LEAVE_MIN_ON_DUTY_BREACHED",
            "请假后在岗人数低于病区最小在岗底线",
            f"冲突日期：{'、'.join(breach_dates)}；请调整请假日期或协调在岗人员",
            errors=breach_errors,
            conflict_dates=breach_dates,
            required=required_summary,
            remaining=remaining_summary,
        )
