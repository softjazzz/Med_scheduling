"""Nursing department 3-state progress dashboard & today overview (S34 T3 / AC-03)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any, Literal

from nsched_api.auth import Principal
from nsched_api.db import Conn
from nsched_api.domain.approvals import derive_workflow_status
from nsched_api.domain.monthly import parse_month
from nsched_api.errors import ApiError

Granularity = Literal["week", "month"]
ProgressStatus = Literal["draft", "pending_approval", "published"]
CompletionRule = Literal["published_only", "approved_or_published"]


def _check_org_filters(
    principal: Principal,
    *,
    campus_id: uuid.UUID | None,
    department_id: uuid.UUID | None,
) -> None:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权访问护理部看板或今日概览")
    if campus_id is not None and campus_id not in principal.read_campus_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有该院区的访问权限")
    if department_id is not None and department_id not in principal.read_department_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有该大科的访问权限")


def _period_bucket_status(raw_status: str) -> ProgressStatus:
    if raw_status == "published":
        return "published"
    if raw_status in ("pending_approval", "approved"):
        return "pending_approval"
    return "draft"


def _is_week1_stale_fast(row: Mapping[str, Any]) -> bool:
    if row.get("depends_on_period_id") is None:
        return False
    w1_pub = row.get("w1_published_version")
    w1_ver = row.get("w1_roster_version")
    dep_pub = row.get("depends_on_published_version")
    dep_ver = row.get("depends_on_version")
    expected = (
        int(dep_pub) if dep_pub is not None else (int(dep_ver) if dep_ver is not None else None)
    )
    if w1_pub is not None:
        return expected is not None and int(w1_pub) != expected
    if dep_ver is not None and w1_ver is not None:
        return int(w1_ver) != int(dep_ver)
    return False


def _calc_summary(
    wards: list[dict[str, Any]],
    *,
    completion_rule: CompletionRule,
) -> dict[str, Any]:
    total = len(wards)
    draft_cnt = sum(1 for w in wards if w["status"] == "draft")
    pending_cnt = sum(1 for w in wards if w["status"] == "pending_approval")
    published_cnt = sum(1 for w in wards if w["status"] == "published")
    approved_pending_cnt = sum(1 for w in wards if w["approved_pending_publish"])
    completed_cnt = (
        published_cnt
        if completion_rule == "published_only"
        else (published_cnt + approved_pending_cnt)
    )
    return {
        "total_wards": total,
        "draft_count": draft_cnt,
        "pending_approval_count": pending_cnt,
        "published_count": published_cnt,
        "approved_pending_publish_count": approved_pending_cnt,
        "completed_count": completed_cnt,
        "completion_rate": round(completed_cnt / total, 4) if total > 0 else 0.0,
    }


def get_department_progress(
    conn: Conn,
    principal: Principal,
    *,
    granularity: Granularity = "week",
    target_date: date | None = None,
    month: str | None = None,
    campus_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    status_filter: ProgressStatus | None = None,
    completion_rule: CompletionRule = "published_only",
) -> dict[str, Any]:
    """Batch-aggregated 3-state progress dashboard (4 SQL queries total, anti-N+1)."""
    _check_org_filters(principal, campus_id=campus_id, department_id=department_id)

    today = target_date or date.today()
    if granularity == "month":
        month_str = month or today.strftime("%Y-%m")
        range_start, range_end, _ = parse_month(month_str)
    else:
        month_str = None
        range_start = today - timedelta(days=today.weekday())
        range_end = range_start + timedelta(days=6)

    read_wards = list(principal.read_ward_ids)
    if not read_wards:
        return {
            "granularity": granularity,
            "range_start": range_start.isoformat(),
            "range_end": range_end.isoformat(),
            "month": month_str,
            "completion_rule": completion_rule,
            "summary": _calc_summary([], completion_rule=completion_rule),
            "campuses": [],
            "departments": [],
            "unassigned_wards": [],
        }

    # SQL #1: Sites (campuses)
    site_rows = conn.execute("SELECT id, code, name FROM site ORDER BY code").fetchall()
    # SQL #2: Departments
    dept_rows = conn.execute(
        "SELECT id, campus_id, code, name FROM department ORDER BY code"
    ).fetchall()
    # SQL #3: Readable wards + attached sites
    ward_rows = conn.execute(
        """
        SELECT w.id, w.department_id, w.code, w.name,
               COALESCE(
                   array_agg(ws.site_id) FILTER (WHERE ws.site_id IS NOT NULL), '{}'
               ) AS site_ids
          FROM ward w
     LEFT JOIN ward_site ws ON ws.ward_id = w.id
         WHERE w.id = ANY(%s)
      GROUP BY w.id, w.department_id, w.code, w.name
      ORDER BY w.code
        """,
        (read_wards,),
    ).fetchall()

    dept_by_id: dict[uuid.UUID, dict[str, Any]] = {r["id"]: r for r in dept_rows}
    site_by_id: dict[uuid.UUID, dict[str, Any]] = {r["id"]: r for r in site_rows}

    filtered_wards: list[dict[str, Any]] = []
    for w in ward_rows:
        w_dept_id: uuid.UUID | None = w["department_id"]
        if department_id is not None and w_dept_id != department_id:
            continue
        if campus_id is not None:
            dept_campus = (
                dept_by_id[w_dept_id]["campus_id"]
                if w_dept_id is not None and w_dept_id in dept_by_id
                else None
            )
            w_sites = set(w["site_ids"] or ())
            if dept_campus != campus_id and campus_id not in w_sites:
                continue
        filtered_wards.append(w)

    target_ward_ids = [w["id"] for w in filtered_wards]

    # SQL #4: All overlapping planned periods + active approvals + head versions + week1 dep
    periods_by_ward: dict[uuid.UUID, list[dict[str, Any]]] = {}
    if target_ward_ids:
        period_rows = conn.execute(
            """
            SELECT p.id, p.ward_id, p.start_date, p.end_date,
                   p.roster_version, p.published_version, p.origin, p.approval_required,
                   a.id AS approval_id, a.status AS approval_status,
                   a.roster_version AS approval_roster_version,
                   v.hard_violations,
                   v.depends_on_period_id, v.depends_on_version, v.depends_on_published_version,
                   w1.roster_version AS w1_roster_version,
                   w1.published_version AS w1_published_version
              FROM schedule_period p
         LEFT JOIN roster_approval a
                ON a.period_id = p.id
               AND a.status IN ('pending_approval', 'approved')
         LEFT JOIN roster_version v
                ON v.period_id = p.id
               AND v.version = p.roster_version
         LEFT JOIN schedule_period w1
                ON w1.id = v.depends_on_period_id
               AND w1.ward_id = p.ward_id
             WHERE p.ward_id = ANY(%s)
               AND p.origin = 'planned'
               AND p.start_date <= %s
               AND p.end_date >= %s
          ORDER BY p.ward_id, p.start_date ASC, p.id ASC
            """,
            (target_ward_ids, range_end, range_start),
        ).fetchall()
        for pr in period_rows:
            periods_by_ward.setdefault(pr["ward_id"], []).append(pr)

    ward_nodes: list[dict[str, Any]] = []
    for w in filtered_wards:
        wid: uuid.UUID = w["id"]
        w_dept_id = w["department_id"]
        dept_row = dept_by_id.get(w_dept_id) if w_dept_id is not None else None
        w_campus_id: uuid.UUID | None = dept_row["campus_id"] if dept_row else None
        if w_campus_id is None and w["site_ids"]:
            w_campus_id = w["site_ids"][0]

        prs = periods_by_ward.get(wid, [])
        period_details: list[dict[str, Any]] = []
        for pr in prs:
            active_app = (
                {
                    "status": pr["approval_status"],
                    "roster_version": pr["approval_roster_version"],
                }
                if pr["approval_id"] is not None
                else None
            )
            raw_wf = derive_workflow_status(pr, active_app, is_nurse=False)
            b_status = _period_bucket_status(raw_wf)
            period_details.append(
                {
                    "id": str(pr["id"]),
                    "start_date": pr["start_date"].isoformat(),
                    "end_date": pr["end_date"].isoformat(),
                    "roster_version": int(pr["roster_version"] or 0),
                    "published_version": pr["published_version"],
                    "workflow_status": raw_wf,
                    "status": b_status,
                    "hard_violations": int(pr["hard_violations"] or 0),
                    "week1_dependency_stale": _is_week1_stale_fast(pr),
                }
            )

        # Wooden-barrel (木桶) 3-state rollup across all overlapping periods
        if not period_details:
            ward_status: ProgressStatus = "draft"
            raw_workflow = "draft"
            approved_pending = False
            primary_period = None
        else:
            if any(p["status"] == "draft" for p in period_details):
                ward_status = "draft"
                raw_workflow = "draft"
                approved_pending = False
            elif any(p["status"] == "pending_approval" for p in period_details):
                ward_status = "pending_approval"
                pending_items = [p for p in period_details if p["status"] == "pending_approval"]
                approved_pending = all(p["workflow_status"] == "approved" for p in pending_items)
                raw_workflow = "approved" if approved_pending else "pending_approval"
            else:
                ward_status = "published"
                raw_workflow = "published"
                approved_pending = False
            primary_period = period_details[0]

        if status_filter is not None and ward_status != status_filter:
            continue

        ward_nodes.append(
            {
                "ward_id": str(wid),
                "ward_code": str(w["code"]),
                "ward_name": str(w["name"]),
                "department_id": str(w_dept_id) if w_dept_id else None,
                "department_name": str(dept_row["name"]) if dept_row else None,
                "campus_id": str(w_campus_id) if w_campus_id else None,
                "campus_name": (
                    str(site_by_id[w_campus_id]["name"])
                    if w_campus_id is not None and w_campus_id in site_by_id
                    else None
                ),
                "status": ward_status,
                "workflow_status": raw_workflow,
                "approved_pending_publish": approved_pending,
                "period_id": primary_period["id"] if primary_period else None,
                "roster_version": primary_period["roster_version"] if primary_period else 0,
                "published_version": primary_period["published_version"]
                if primary_period
                else None,
                "hard_violations": sum(p["hard_violations"] for p in period_details),
                "week1_dependency_stale": any(p["week1_dependency_stale"] for p in period_details),
                "periods": period_details,
            }
        )

    # Group wards by department and campus
    wards_by_dept: dict[uuid.UUID, list[dict[str, Any]]] = {}
    unassigned_wards: list[dict[str, Any]] = []
    for wn in ward_nodes:
        if wn["department_id"] is not None:
            wards_by_dept.setdefault(uuid.UUID(wn["department_id"]), []).append(wn)
        else:
            unassigned_wards.append(wn)

    departments_out: list[dict[str, Any]] = []
    depts_by_campus: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for d in dept_rows:
        d_wards = wards_by_dept.get(d["id"])
        if not d_wards:
            continue
        d_node = {
            "department_id": str(d["id"]),
            "department_code": str(d["code"]),
            "department_name": str(d["name"]),
            "campus_id": str(d["campus_id"]) if d["campus_id"] else None,
            "summary": _calc_summary(d_wards, completion_rule=completion_rule),
            "wards": d_wards,
        }
        departments_out.append(d_node)
        if d["campus_id"] is not None:
            depts_by_campus.setdefault(d["campus_id"], []).append(d_node)

    campuses_out: list[dict[str, Any]] = []
    for s in site_rows:
        c_depts = depts_by_campus.get(s["id"], [])
        c_wards = [w for d_node in c_depts for w in d_node["wards"]]
        if not c_wards:
            continue
        campuses_out.append(
            {
                "campus_id": str(s["id"]),
                "campus_code": str(s["code"]),
                "campus_name": str(s["name"]),
                "summary": _calc_summary(c_wards, completion_rule=completion_rule),
                "departments": c_depts,
            }
        )

    return {
        "granularity": granularity,
        "range_start": range_start.isoformat(),
        "range_end": range_end.isoformat(),
        "month": month_str,
        "completion_rule": completion_rule,
        "summary": _calc_summary(ward_nodes, completion_rule=completion_rule),
        "campuses": campuses_out,
        "departments": departments_out,
        "unassigned_wards": unassigned_wards,
    }


def get_today_overview(
    conn: Conn,
    principal: Principal,
    *,
    target_date: date | None = None,
    campus_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Batch-aggregated today overview (5 SQL queries total, zero solve_input queries)."""
    _check_org_filters(principal, campus_id=campus_id, department_id=department_id)
    day = target_date or date.today()
    day_iso = day.isoformat()

    read_wards = list(principal.read_ward_ids)
    if not read_wards:
        return {
            "date": day_iso,
            "summary": {
                "total_wards": 0,
                "on_duty_count": 0,
                "night_count": 0,
                "oncall_count": 0,
                "rest_count": 0,
                "leave_count": 0,
                "shortage_count": 0,
                "pending_approvals_count": 0,
                "action_needed_count": 0,
            },
            "wards": [],
        }

    # SQL #1: Readable wards + department + campus metadata
    ward_rows = conn.execute(
        """
        SELECT w.id AS ward_id, w.code AS ward_code, w.name AS ward_name,
               w.department_id, d.code AS department_code, d.name AS department_name,
               d.campus_id, s.code AS campus_code, s.name AS campus_name,
               COALESCE(
                   array_agg(ws.site_id) FILTER (WHERE ws.site_id IS NOT NULL), '{}'
               ) AS site_ids
          FROM ward w
     LEFT JOIN department d ON d.id = w.department_id
     LEFT JOIN site s ON s.id = d.campus_id
     LEFT JOIN ward_site ws ON ws.ward_id = w.id
         WHERE w.id = ANY(%s)
      GROUP BY w.id, w.code, w.name, w.department_id, d.code, d.name,
               d.campus_id, s.code, s.name
      ORDER BY d.code NULLS LAST, w.code
        """,
        (read_wards,),
    ).fetchall()

    filtered_wards: list[dict[str, Any]] = []
    for w in ward_rows:
        if department_id is not None and w["department_id"] != department_id:
            continue
        if campus_id is not None:
            w_sites = set(w["site_ids"] or ())
            if w["campus_id"] != campus_id and campus_id not in w_sites:
                continue
        filtered_wards.append(w)

    target_ward_ids = [w["ward_id"] for w in filtered_wards]
    if not target_ward_ids:
        return {
            "date": day_iso,
            "summary": {
                "total_wards": 0,
                "on_duty_count": 0,
                "night_count": 0,
                "oncall_count": 0,
                "rest_count": 0,
                "leave_count": 0,
                "shortage_count": 0,
                "pending_approvals_count": 0,
                "action_needed_count": 0,
            },
            "wards": [],
        }

    # SQL #2: Covering schedule_period + authoritative roster_version (no solve_input!)
    period_rows = conn.execute(
        """
        SELECT p.id AS period_id, p.ward_id, p.start_date, p.end_date,
               p.roster_version, p.published_version, p.origin,
               v.version AS auth_version, v.cells, v.assignments, v.hard_violations,
               a.status AS approval_status, a.roster_version AS approval_roster_version
          FROM schedule_period p
     LEFT JOIN roster_version v
            ON v.period_id = p.id
           AND v.version = COALESCE(p.published_version, p.roster_version)
     LEFT JOIN roster_approval a
            ON a.period_id = p.id AND a.status IN ('pending_approval', 'approved')
         WHERE p.ward_id = ANY(%s)
           AND p.start_date <= %s
           AND p.end_date >= %s
      ORDER BY p.ward_id,
               (p.origin = 'planned') DESC,
               (p.published_version IS NOT NULL) DESC,
               p.start_date ASC,
               p.id ASC
        """,
        (target_ward_ids, day, day),
    ).fetchall()
    auth_period_by_ward: dict[uuid.UUID, dict[str, Any]] = {}
    for pr in period_rows:
        if pr["ward_id"] not in auth_period_by_ward:
            auth_period_by_ward[pr["ward_id"]] = pr

    # SQL #3: Active shift types per ward
    shift_rows = conn.execute(
        """
        SELECT ward_id, code, state, is_night, tags
          FROM shift_type
         WHERE ward_id = ANY(%s) AND archived_at IS NULL
        """,
        (target_ward_ids,),
    ).fetchall()
    shifts_by_ward: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    for sr in shift_rows:
        shifts_by_ward.setdefault(sr["ward_id"], {})[str(sr["code"])] = sr

    # SQL #4: Active pending_approval count per ward
    pending_rows = conn.execute(
        """
        SELECT ward_id, count(*)::int AS cnt
          FROM roster_approval
         WHERE ward_id = ANY(%s) AND status = 'pending_approval'
      GROUP BY ward_id
        """,
        (target_ward_ids,),
    ).fetchall()
    pending_by_ward: dict[uuid.UUID, int] = {r["ward_id"]: int(r["cnt"]) for r in pending_rows}

    # SQL #5: Active leave requests covering target_date per ward
    leave_rows = conn.execute(
        """
        SELECT ward_id, count(*)::int AS cnt
          FROM period_request
         WHERE ward_id = ANY(%s)
           AND kind = 'leave'
           AND withdrawn_at IS NULL
           AND start_date <= %s
           AND end_date >= %s
      GROUP BY ward_id
        """,
        (target_ward_ids, day, day),
    ).fetchall()
    leave_by_ward: dict[uuid.UUID, int] = {r["ward_id"]: int(r["cnt"]) for r in leave_rows}

    wards_out: list[dict[str, Any]] = []
    totals = {
        "total_wards": len(filtered_wards),
        "on_duty_count": 0,
        "night_count": 0,
        "oncall_count": 0,
        "rest_count": 0,
        "leave_count": 0,
        "shortage_count": 0,
        "pending_approvals_count": 0,
        "action_needed_count": 0,
    }

    for w in filtered_wards:
        wid: uuid.UUID = w["ward_id"]
        pr = auth_period_by_ward.get(wid)
        w_shifts = shifts_by_ward.get(wid, {})

        has_roster = pr is not None and pr["auth_version"] is not None
        published = bool(pr is not None and pr["published_version"] is not None)
        is_draft = has_roster and not published
        active_app = (
            {
                "status": pr["approval_status"],
                "roster_version": pr["approval_roster_version"],
            }
            if pr is not None and pr["approval_status"] is not None
            else None
        )
        wf_status = (
            derive_workflow_status(pr, active_app, is_nurse=False) if pr is not None else "draft"
        )

        on_duty = 0
        night_cnt = 0
        oncall_cnt = 0
        rest_cnt = 0
        shortage_cnt = 0

        if has_roster and pr is not None:
            shortage_cnt = int(pr["hard_violations"] or 0)
            day_offset = (day - pr["start_date"]).days
            cells: Mapping[str, list[str]] = pr["cells"] or {}
            for row_codes in cells.values():
                if 0 <= day_offset < len(row_codes):
                    code = str(row_codes[day_offset] or "")
                    if not code:
                        continue
                    sdef = w_shifts.get(code)
                    if sdef is not None:
                        if sdef["state"] == "work":
                            on_duty += 1
                            if sdef.get("is_night") or "night" in (sdef.get("tags") or ()):
                                night_cnt += 1
                        elif sdef["state"] == "rest":
                            rest_cnt += 1
            for item in pr["assignments"] or ():
                if item.get("slot") != "primary" and str(item.get("date")) == day_iso:
                    oncall_cnt += 1

        leave_cnt = leave_by_ward.get(wid, 0)
        pending_cnt = pending_by_ward.get(wid, 0)
        action_needed = pending_cnt + (0 if published else 1) + (1 if shortage_cnt > 0 else 0)

        wards_out.append(
            {
                "ward_id": str(wid),
                "ward_code": str(w["ward_code"]),
                "ward_name": str(w["ward_name"]),
                "department_id": str(w["department_id"]) if w["department_id"] else None,
                "department_name": str(w["department_name"]) if w["department_name"] else None,
                "campus_id": str(w["campus_id"]) if w["campus_id"] else None,
                "campus_name": str(w["campus_name"]) if w["campus_name"] else None,
                "period_id": str(pr["period_id"]) if pr is not None else None,
                "has_roster": has_roster,
                "published": published,
                "is_draft": is_draft,
                "workflow_status": wf_status,
                "on_duty_count": on_duty,
                "night_count": night_cnt,
                "oncall_count": oncall_cnt,
                "rest_count": rest_cnt,
                "leave_count": leave_cnt,
                "shortage_count": shortage_cnt,
                "pending_approvals_count": pending_cnt,
                "action_needed_count": action_needed,
            }
        )

        totals["on_duty_count"] += on_duty
        totals["night_count"] += night_cnt
        totals["oncall_count"] += oncall_cnt
        totals["rest_count"] += rest_cnt
        totals["leave_count"] += leave_cnt
        totals["shortage_count"] += shortage_cnt
        totals["pending_approvals_count"] += pending_cnt
        totals["action_needed_count"] += action_needed

    return {
        "date": day_iso,
        "summary": totals,
        "wards": wards_out,
    }
