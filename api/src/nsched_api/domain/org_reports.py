"""S38 (4E): Five-dimensional x three-caliber organization reports, 100% consistent .xlsx
export with desensitized audit, and strictly desensitized nurse self-service report.
"""

from __future__ import annotations

import calendar
import io
import uuid
from datetime import date
from typing import Any, Literal

from fastapi import Request
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from nsched_api import audit
from nsched_api.auth import Principal, TenantScope, WardScope
from nsched_api.db import Conn
from nsched_api.domain.excel_safe import append_safe_row
from nsched_api.domain.hospital_interfaces import VALID_STAFF_LEVELS, extract_staff_level
from nsched_api.domain.work_hours import validate_month
from nsched_api.errors import ApiError

GroupByDim = Literal["campus", "department", "ward", "staff_level", "staff"]
ReportCaliber = Literal["published_plan", "approved_adjusted", "actual_attendance"]

DIM_ZH: dict[str, str] = {
    "campus": "院区",
    "department": "大科",
    "ward": "病区",
    "staff_level": "职级",
    "staff": "个人",
}


def _month_bounds(month: str) -> tuple[date, date]:
    year, mon = int(month[:4]), int(month[5:7])
    last_day = calendar.monthrange(year, mon)[1]
    return date(year, mon, 1), date(year, mon, last_day)


def _overlap_days(s1: date, e1: date, s2: date, e2: date) -> int:
    start = max(s1, s2)
    end = min(e1, e2)
    if end < start:
        return 0
    return (end - start).days + 1


def _empty_bucket(group_key: str, group_code: str, group_label: str) -> dict[str, Any]:
    return {
        "group_key": group_key,
        "group_code": group_code,
        "group_label": group_label,
        "duty_count": 0,
        "oncall_scheduled_count": 0,
        "oncall_actual_count": 0,
        "oncall_actual_minutes": 0,
        "night_shifts": 0,
        "leave_days": 0,
        "workload_minutes": 0,
        "performance_minutes": 0,
        "base_amount_cents": 0,
        "delta_amount_cents": 0,
        "total_payable_amount_cents": 0,
        "_counts": {
            "work_hour_entries": 0,
            "oncall_records": 0,
            "attendance_punches": 0,
            "leave_records": 0,
            "claim_items": 0,
            "delta_records": 0,
        },
    }


def _resolve_standard_cents(
    standards: list[dict[str, Any]],
    *,
    shift_code: str,
    staff_level: str,
    work_date: date,
    ward_dept_id: uuid.UUID | None,
    ward_campus_id: uuid.UUID | None,
) -> int:
    """Resolve effective night allowance unit_amount_cents: department > campus > tenant."""
    scope_priority = {"department": 3, "campus": 2, "tenant": 1}
    best_score: tuple[int, int] = (-1, -1)
    best_cents = 0
    for st in standards:
        if str(st["shift_code"]) != shift_code:
            continue
        if work_date < st["effective_from"]:
            continue
        if st["effective_to"] is not None and work_date > st["effective_to"]:
            continue
        sl = str(st["scope_level"])
        if sl == "department" and st["department_id"] != ward_dept_id:
            continue
        if sl == "campus" and st["campus_id"] != ward_campus_id:
            continue
        lvl = str(st["staff_level"])
        if lvl != "*" and lvl != staff_level:
            continue
        score = (scope_priority.get(sl, 0), 2 if lvl == staff_level else 1)
        if score > best_score:
            best_score = score
            best_cents = int(st["unit_amount_cents"])
    return best_cents


def query_org_report(
    conn: Conn,
    principal: Principal,
    *,
    group_by: GroupByDim = "ward",
    month: str,
    caliber: ReportCaliber = "actual_attendance",
    duty_caliber: ReportCaliber | None = None,
    night_caliber: ReportCaliber | None = None,
    leave_caliber: ReportCaliber | None = None,
    hours_caliber: ReportCaliber | None = None,
    allowance_caliber: ReportCaliber | None = None,
    campus_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    ward_id: uuid.UUID | None = None,
    staff_level: str | None = None,
    staff_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    if principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权查看多维组织报表")

    eff_month = validate_month(month, "month")
    m_start, m_end = _month_bounds(eff_month)

    # Org scope permission checks
    if campus_id is not None and campus_id not in principal.read_campus_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标院区的访问权限")
    if department_id is not None and department_id not in principal.read_department_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标大科的访问权限")
    if ward_id is not None and ward_id not in principal.read_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的访问权限")
    if (
        staff_level is not None
        and staff_level not in VALID_STAFF_LEVELS
        and staff_level != "UNSPECIFIED"
    ):
        raise ApiError(422, "VALIDATION_FAILED", f"非法职级筛选值：{staff_level}")

    eff_calibers = {
        "duty": duty_caliber or caliber,
        "night_shifts": night_caliber or caliber,
        "leave": leave_caliber or caliber,
        "hours": hours_caliber or caliber,
        "night_allowance": allowance_caliber or caliber,
    }

    readable_wards = sorted(principal.read_ward_ids)
    if not readable_wards:
        totals = _empty_bucket("total", "TOTAL", "合计")
        totals.pop("_counts", None)
        return {
            "group_by": group_by,
            "month": eff_month,
            "caliber": caliber,
            "calibers": eff_calibers,
            "rows": [],
            "totals": totals,
            "_effective_ward_ids": [],
        }

    # Load ward -> department -> campus topology
    ward_rows = conn.execute(
        """
        SELECT w.id AS ward_id, w.code AS ward_code, w.name AS ward_name,
               w.department_id,
               d.code AS department_code, d.name AS department_name,
               COALESCE(d.campus_id, ws_site.site_id) AS campus_id,
               COALESCE(s_dept.code, s_ws.code, 'UNASSIGNED') AS campus_code,
               COALESCE(s_dept.name, s_ws.name, '未分院区') AS campus_name
          FROM ward w
          LEFT JOIN department d ON d.tenant_id = w.tenant_id AND d.id = w.department_id
          LEFT JOIN site s_dept ON s_dept.tenant_id = w.tenant_id AND s_dept.id = d.campus_id
          LEFT JOIN LATERAL (
              SELECT ws.site_id FROM ward_site ws
               WHERE ws.tenant_id = w.tenant_id AND ws.ward_id = w.id
               ORDER BY ws.site_id LIMIT 1
          ) ws_site ON true
          LEFT JOIN site s_ws ON s_ws.tenant_id = w.tenant_id AND s_ws.id = ws_site.site_id
         WHERE w.tenant_id = %s AND w.id = ANY(%s)
         ORDER BY w.code
        """,
        (principal.tenant_id, readable_wards),
    ).fetchall()

    ward_meta: dict[uuid.UUID, dict[str, Any]] = {}
    for wr in ward_rows:
        wid = wr["ward_id"]
        if ward_id is not None and wid != ward_id:
            continue
        if department_id is not None and wr["department_id"] != department_id:
            continue
        if campus_id is not None and wr["campus_id"] != campus_id:
            continue
        ward_meta[wid] = dict(wr)

    eff_ward_ids = sorted(ward_meta.keys())
    if not eff_ward_ids:
        totals = _empty_bucket("total", "TOTAL", "合计")
        totals.pop("_counts", None)
        return {
            "group_by": group_by,
            "month": eff_month,
            "caliber": caliber,
            "calibers": eff_calibers,
            "rows": [],
            "totals": totals,
            "_effective_ward_ids": [],
        }

    # Load staff in effective wards
    staff_rows = conn.execute(
        "SELECT id, ward_id, code, name, labels FROM staff "
        "WHERE tenant_id = %s AND ward_id = ANY(%s) ORDER BY code",
        (principal.tenant_id, eff_ward_ids),
    ).fetchall()
    staff_meta: dict[uuid.UUID, dict[str, Any]] = {}
    for sr in staff_rows:
        sid = sr["id"]
        lvl = extract_staff_level(sr.get("labels")) or "UNSPECIFIED"
        if staff_id is not None and sid != staff_id:
            continue
        if staff_level is not None and lvl != staff_level:
            continue
        staff_meta[sid] = {
            "id": sid,
            "ward_id": sr["ward_id"],
            "code": str(sr["code"]),
            "name": str(sr["name"]),
            "staff_level": lvl,
        }

    allowed_staff_ids = set(staff_meta.keys())

    def _group_identity(wid: uuid.UUID, sid: uuid.UUID | None) -> tuple[str, str, str] | None:
        wm = ward_meta.get(wid)
        if wm is None:
            return None
        if group_by == "campus":
            cid = wm.get("campus_id")
            return (
                str(cid) if cid else "UNASSIGNED",
                str(wm["campus_code"]),
                str(wm["campus_name"]),
            )
        if group_by == "department":
            did = wm.get("department_id")
            return (
                str(did) if did else "UNASSIGNED",
                str(wm.get("department_code") or "UNASSIGNED"),
                str(wm.get("department_name") or "未分大科"),
            )
        if group_by == "ward":
            return str(wid), str(wm["ward_code"]), str(wm["ward_name"])
        if sid is None or sid not in staff_meta:
            return None
        sm = staff_meta[sid]
        if group_by == "staff_level":
            lvl = sm["staff_level"]
            return lvl, lvl, lvl if lvl != "UNSPECIFIED" else "未标注职级"
        return str(sid), sm["code"], f"{sm['code']} {sm['name']}"

    buckets: dict[str, dict[str, Any]] = {}

    def _bucket_for(wid: uuid.UUID, sid: uuid.UUID | None) -> dict[str, Any] | None:
        ident = _group_identity(wid, sid)
        if ident is None:
            return None
        gkey, gcode, glabel = ident
        if gkey not in buckets:
            buckets[gkey] = _empty_bucket(gkey, gcode, glabel)
        return buckets[gkey]

    # Seed empty buckets for structural dimensions so zero-activity units still appear
    if group_by in ("campus", "department", "ward"):
        for wid in eff_ward_ids:
            _bucket_for(wid, None)
    elif group_by in ("staff_level", "staff"):
        for sm in staff_meta.values():
            _bucket_for(sm["ward_id"], sm["id"])

    # 1. Load work_hour_entry for month
    whe_rows = conn.execute(
        """
        SELECT id, ward_id, staff_id, work_date, caliber, source_kind, shift_code,
               workload_minutes, performance_minutes, is_night, night_allowance_eligible
          FROM work_hour_entry
         WHERE tenant_id = %s AND ward_id = ANY(%s)
           AND settlement_month = %s AND NOT is_superseded
        """,
        (principal.tenant_id, eff_ward_ids, eff_month),
    ).fetchall()

    # Load active night standards if needed for published_plan allowance
    standards: list[dict[str, Any]] = []
    if eff_calibers["night_allowance"] == "published_plan":
        standards = [
            dict(r)
            for r in conn.execute(
                "SELECT scope_level, campus_id, department_id, shift_code, staff_level, "
                "unit_amount_cents, effective_from, effective_to "
                "FROM night_allowance_standard WHERE tenant_id = %s AND active",
                (principal.tenant_id,),
            ).fetchall()
        ]

    for r in whe_rows:
        sid = r["staff_id"]
        if sid not in allowed_staff_ids:
            continue
        b = _bucket_for(r["ward_id"], sid)
        if b is None:
            continue
        row_cal = str(r["caliber"])
        wm_val = int(r["workload_minutes"])
        pm_val = int(r["performance_minutes"])
        is_night = bool(r["is_night"])

        # Hours metric
        hc = eff_calibers["hours"]
        if (
            (hc == "published_plan" and row_cal == "plan")
            or (hc == "approved_adjusted" and row_cal in ("plan", "adjusted"))
            or (hc == "actual_attendance" and row_cal == "actual")
        ):
            b["workload_minutes"] += wm_val
            b["performance_minutes"] += pm_val
            b["_counts"]["work_hour_entries"] += 1

        # Night shifts metric
        nc = eff_calibers["night_shifts"]
        if is_night:
            if nc in ("published_plan", "approved_adjusted") and row_cal == "plan":
                b["night_shifts"] += 1
            elif nc == "approved_adjusted" and row_cal == "adjusted":
                b["night_shifts"] += 1 if wm_val >= 0 else -1
            elif nc == "actual_attendance" and row_cal == "actual":
                b["night_shifts"] += 1

        # Duty metric (primary shifts from work_hour_entry)
        dc = eff_calibers["duty"]
        if dc in ("published_plan", "approved_adjusted") and row_cal == "plan":
            b["duty_count"] += 1
        elif dc == "approved_adjusted" and row_cal == "adjusted":
            b["duty_count"] += 1 if wm_val >= 0 else -1
        elif (
            dc == "actual_attendance"
            and row_cal == "actual"
            and str(r["source_kind"]) in ("actual_attendance", "manual_supplement")
        ):
            b["duty_count"] += 1

        # Planned night allowance
        if (
            eff_calibers["night_allowance"] == "published_plan"
            and row_cal == "plan"
            and bool(r["night_allowance_eligible"])
            and r["shift_code"]
        ):
            wm = ward_meta[r["ward_id"]]
            sm = staff_meta[sid]
            cents = _resolve_standard_cents(
                standards,
                shift_code=str(r["shift_code"]),
                staff_level=sm["staff_level"],
                work_date=r["work_date"],
                ward_dept_id=wm.get("department_id"),
                ward_campus_id=wm.get("campus_id"),
            )
            b["base_amount_cents"] += cents

    # 2. Oncall scheduled (plan/adjusted) & actual handed_over (actual_attendance)
    oncall_sched_rows = conn.execute(
        """
        SELECT id, staff_id, staff_ward_id, duty_date
          FROM oncall_schedule_entry
         WHERE tenant_id = %s AND staff_ward_id = ANY(%s)
           AND status = 'published' AND duty_date BETWEEN %s AND %s
        """,
        (principal.tenant_id, eff_ward_ids, m_start, m_end),
    ).fetchall()
    for r in oncall_sched_rows:
        if r["staff_id"] not in allowed_staff_ids:
            continue
        b = _bucket_for(r["staff_ward_id"], r["staff_id"])
        if b is None:
            continue
        b["oncall_scheduled_count"] += 1
        if eff_calibers["duty"] in ("published_plan", "approved_adjusted"):
            b["duty_count"] += 1
            b["_counts"]["oncall_records"] += 1

    oncall_ev_rows = conn.execute(
        """
        SELECT id, staff_id, staff_ward_id, actual_on_duty_minutes
          FROM oncall_event
         WHERE tenant_id = %s AND staff_ward_id = ANY(%s)
           AND status = 'handed_over' AND duty_date BETWEEN %s AND %s
        """,
        (principal.tenant_id, eff_ward_ids, m_start, m_end),
    ).fetchall()
    for r in oncall_ev_rows:
        if r["staff_id"] not in allowed_staff_ids:
            continue
        b = _bucket_for(r["staff_ward_id"], r["staff_id"])
        if b is None:
            continue
        b["oncall_actual_count"] += 1
        b["oncall_actual_minutes"] += int(r["actual_on_duty_minutes"] or 0)
        if eff_calibers["duty"] == "actual_attendance":
            b["duty_count"] += 1
            b["_counts"]["oncall_records"] += 1

    # 3. Attendance punch records (for leave punches & provenance)
    punch_rows = conn.execute(
        """
        SELECT id, ward_id, staff_id, punch_type
          FROM attendance_punch_record
         WHERE tenant_id = %s AND ward_id = ANY(%s)
           AND settlement_month = %s AND routing_mode <> 'rejected'
        """,
        (principal.tenant_id, eff_ward_ids, eff_month),
    ).fetchall()
    for r in punch_rows:
        if r["staff_id"] not in allowed_staff_ids:
            continue
        b = _bucket_for(r["ward_id"], r["staff_id"])
        if b is None:
            continue
        b["_counts"]["attendance_punches"] += 1
        if str(r["punch_type"]) == "leave" and eff_calibers["leave"] == "actual_attendance":
            b["leave_days"] += 1
            b["_counts"]["leave_records"] += 1

    # 4. Leave requests (period_request kind='leave' withdrawn_at IS NULL)
    leave_rows = conn.execute(
        """
        SELECT id, ward_id, staff_id, start_date, end_date
          FROM period_request
         WHERE tenant_id = %s AND ward_id = ANY(%s)
           AND kind = 'leave' AND withdrawn_at IS NULL
           AND start_date <= %s AND end_date >= %s
        """,
        (principal.tenant_id, eff_ward_ids, m_end, m_start),
    ).fetchall()
    for r in leave_rows:
        if r["staff_id"] not in allowed_staff_ids:
            continue
        b = _bucket_for(r["ward_id"], r["staff_id"])
        if b is None:
            continue
        days = _overlap_days(r["start_date"], r["end_date"], m_start, m_end)
        if days > 0:
            b["leave_days"] += days
            b["_counts"]["leave_records"] += 1

    # 5. Night allowance claims & settlement deltas (approved_adjusted / actual_attendance)
    ac = eff_calibers["night_allowance"]
    if ac in ("approved_adjusted", "actual_attendance"):
        claim_statuses = (
            ["approved", "settled"]
            if ac == "actual_attendance"
            else ["draft", "submitted", "approved", "settled"]
        )
        claim_rows = conn.execute(
            """
            SELECT ci.id, ci.ward_id, ci.staff_id, ci.amount_cents
              FROM night_allowance_claim_item ci
              JOIN night_allowance_claim c
                ON c.tenant_id = ci.tenant_id AND c.ward_id = ci.ward_id
               AND c.settlement_month = ci.settlement_month AND c.id = ci.claim_id
             WHERE ci.tenant_id = %s AND ci.ward_id = ANY(%s)
               AND ci.settlement_month = %s AND c.status = ANY(%s)
            """,
            (principal.tenant_id, eff_ward_ids, eff_month, claim_statuses),
        ).fetchall()
        for r in claim_rows:
            if r["staff_id"] not in allowed_staff_ids:
                continue
            b = _bucket_for(r["ward_id"], r["staff_id"])
            if b is None:
                continue
            b["base_amount_cents"] += int(r["amount_cents"])
            b["_counts"]["claim_items"] += 1

        delta_rows = conn.execute(
            """
            SELECT id, ward_id, staff_id, delta_amount_cents
              FROM settlement_delta_record
             WHERE tenant_id = %s AND ward_id = ANY(%s) AND target_month = %s
            """,
            (principal.tenant_id, eff_ward_ids, eff_month),
        ).fetchall()
        for r in delta_rows:
            if r["staff_id"] not in allowed_staff_ids:
                continue
            b = _bucket_for(r["ward_id"], r["staff_id"])
            if b is None:
                continue
            b["delta_amount_cents"] += int(r["delta_amount_cents"])
            b["_counts"]["delta_records"] += 1

    # Finalize rows & totals
    rows_out: list[dict[str, Any]] = []
    totals = _empty_bucket("total", "TOTAL", "合计")
    totals.pop("_counts", None)

    for b in sorted(buckets.values(), key=lambda x: (x["group_code"], x["group_key"])):
        counts = b.pop("_counts")
        b["total_payable_amount_cents"] = b["base_amount_cents"] + b["delta_amount_cents"]
        b["trace"] = {
            "calibers": dict(eff_calibers),
            "source_record_counts": counts,
        }
        rows_out.append(b)
        for metric_key in (
            "duty_count",
            "oncall_scheduled_count",
            "oncall_actual_count",
            "oncall_actual_minutes",
            "night_shifts",
            "leave_days",
            "workload_minutes",
            "performance_minutes",
            "base_amount_cents",
            "delta_amount_cents",
            "total_payable_amount_cents",
        ):
            totals[metric_key] += int(b[metric_key])

    return {
        "group_by": group_by,
        "month": eff_month,
        "caliber": caliber,
        "calibers": eff_calibers,
        "rows": rows_out,
        "totals": totals,
        "_effective_ward_ids": eff_ward_ids,
    }


def export_org_report_xlsx(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    group_by: GroupByDim = "ward",
    month: str,
    caliber: ReportCaliber = "actual_attendance",
    duty_caliber: ReportCaliber | None = None,
    night_caliber: ReportCaliber | None = None,
    leave_caliber: ReportCaliber | None = None,
    hours_caliber: ReportCaliber | None = None,
    allowance_caliber: ReportCaliber | None = None,
    campus_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    ward_id: uuid.UUID | None = None,
    staff_level: str | None = None,
    staff_id: uuid.UUID | None = None,
) -> tuple[bytes, str]:
    report = query_org_report(
        conn,
        principal,
        group_by=group_by,
        month=month,
        caliber=caliber,
        duty_caliber=duty_caliber,
        night_caliber=night_caliber,
        leave_caliber=leave_caliber,
        hours_caliber=hours_caliber,
        allowance_caliber=allowance_caliber,
        campus_id=campus_id,
        department_id=department_id,
        ward_id=ward_id,
        staff_level=staff_level,
        staff_id=staff_id,
    )

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "组织报表汇总"

    headers = [
        "分组维度",
        "分组编码",
        "分组名称",
        "值班次数",
        "听班实到(次/分)",
        "人力负荷工时(分)",
        "绩效口径工时(分)",
        "夜班人次",
        "休假天数",
        "基础夜班费(分)",
        "差额夜班费(分)",
        "应发夜班费合计(分)",
    ]
    append_safe_row(ws, headers)
    fill = PatternFill("solid", fgColor="E6F4FF")
    for idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=idx)
        c.font = Font(bold=True)
        c.fill = fill
        c.alignment = Alignment(horizontal="center")

    dim_label = DIM_ZH.get(group_by, group_by)
    for r in report["rows"]:
        append_safe_row(
            ws,
            [
                dim_label,
                r["group_code"],
                r["group_label"],
                r["duty_count"],
                f"{r['oncall_actual_count']}次/{r['oncall_actual_minutes']}分",
                r["workload_minutes"],
                r["performance_minutes"],
                r["night_shifts"],
                r["leave_days"],
                r["base_amount_cents"],
                r["delta_amount_cents"],
                r["total_payable_amount_cents"],
            ],
        )

    tot = report["totals"]
    append_safe_row(
        ws,
        [
            dim_label,
            "TOTAL",
            "合计",
            tot["duty_count"],
            f"{tot['oncall_actual_count']}次/{tot['oncall_actual_minutes']}分",
            tot["workload_minutes"],
            tot["performance_minutes"],
            tot["night_shifts"],
            tot["leave_days"],
            tot["base_amount_cents"],
            tot["delta_amount_cents"],
            tot["total_payable_amount_cents"],
        ],
    )

    ws_trace = wb.create_sheet("口径与来源追溯")
    append_safe_row(
        ws_trace,
        [
            "分组编码",
            "分组名称",
            "值班口径",
            "夜班口径",
            "休假口径",
            "工时口径",
            "夜班费口径",
            "工时流水数",
            "听班记录数",
            "打卡记录数",
            "休假记录数",
            "申报明细数",
            "差额记录数",
        ],
    )
    for r in report["rows"]:
        tr = r["trace"]
        cal = tr["calibers"]
        cnt = tr["source_record_counts"]
        append_safe_row(
            ws_trace,
            [
                r["group_code"],
                r["group_label"],
                cal["duty"],
                cal["night_shifts"],
                cal["leave"],
                cal["hours"],
                cal["night_allowance"],
                cnt["work_hour_entries"],
                cnt["oncall_records"],
                cnt["attendance_punches"],
                cnt["leave_records"],
                cnt["claim_items"],
                cnt["delta_records"],
            ],
        )

    buf = io.BytesIO()
    wb.save(buf)

    # Desensitized audit_event (NEVER plaintext names!) + S27/S36 audit_event.ward_id RLS binding
    eff_wards: list[uuid.UUID] = report.get("_effective_ward_ids") or []
    if ward_id is not None:
        audit_scope: WardScope | TenantScope = WardScope(principal, ward_id)
    elif principal.role in ("head_nurse", "scheduler_specialist"):
        ward_pool = eff_wards or sorted(principal.read_ward_ids)
        if not ward_pool:
            raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "当前账号没有可导出的病区范围")
        audit_scope = WardScope(principal, ward_pool[0])
    else:
        audit_scope = TenantScope(principal)

    audit.record(
        conn,
        request,
        audit_scope,
        "org_reports.export_xlsx",
        "org_report",
        f"{group_by}:{report['month']}",
        {
            "group_by": group_by,
            "month": report["month"],
            "calibers": report["calibers"],
            "row_count": len(report["rows"]),
        },
    )

    filename = f"org-report-{group_by}-{report['month']}.xlsx"
    return buf.getvalue(), filename


def query_nurse_my_report(
    conn: Conn,
    principal: Principal,
    *,
    month: str,
    caliber: ReportCaliber = "actual_attendance",
) -> dict[str, Any]:
    """Strictly desensitized personal multi-caliber report for nurse.

    NEVER queries any of the 5 S38 hospital-interface tables and NEVER uses SECURITY DEFINER.
    NEVER returns performance_minutes, *_cents, staff_level, or any other staff's data.
    """
    if not principal.is_nurse or principal.staff_id is None:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅已绑定档案的护士本人可查看脱敏个人报表")

    eff_month = validate_month(month, "month")
    m_start, m_end = _month_bounds(eff_month)

    whe_rows = conn.execute(
        """
        SELECT id, caliber, source_kind, workload_minutes, is_night
          FROM work_hour_entry
         WHERE tenant_id = %s AND staff_id = %s
           AND settlement_month = %s AND NOT is_superseded
        """,
        (principal.tenant_id, principal.staff_id, eff_month),
    ).fetchall()

    duty_count = 0
    night_shifts = 0
    workload_minutes = 0
    whe_count = 0

    for r in whe_rows:
        rc = str(r["caliber"])
        wm = int(r["workload_minutes"])
        is_n = bool(r["is_night"])
        if caliber in ("published_plan", "approved_adjusted") and rc == "plan":
            duty_count += 1
            workload_minutes += wm
            whe_count += 1
            if is_n:
                night_shifts += 1
        elif caliber == "approved_adjusted" and rc == "adjusted":
            duty_count += 1 if wm >= 0 else -1
            workload_minutes += wm
            whe_count += 1
            if is_n:
                night_shifts += 1 if wm >= 0 else -1
        elif caliber == "actual_attendance" and rc == "actual":
            if str(r["source_kind"]) in ("actual_attendance", "manual_supplement"):
                duty_count += 1
            workload_minutes += wm
            whe_count += 1
            if is_n:
                night_shifts += 1

    oncall_rows = conn.execute(
        """
        SELECT id, actual_on_duty_minutes
          FROM oncall_event
         WHERE tenant_id = %s AND staff_id = %s
           AND status = 'handed_over' AND duty_date BETWEEN %s AND %s
        """,
        (principal.tenant_id, principal.staff_id, m_start, m_end),
    ).fetchall()
    oncall_actual_count = len(oncall_rows)
    oncall_actual_minutes = sum(int(r["actual_on_duty_minutes"] or 0) for r in oncall_rows)
    if caliber == "actual_attendance":
        duty_count += oncall_actual_count

    leave_rows = conn.execute(
        """
        SELECT id, start_date, end_date
          FROM period_request
         WHERE tenant_id = %s AND staff_id = %s
           AND kind = 'leave' AND withdrawn_at IS NULL
           AND start_date <= %s AND end_date >= %s
        """,
        (principal.tenant_id, principal.staff_id, m_end, m_start),
    ).fetchall()
    leave_days = sum(
        _overlap_days(r["start_date"], r["end_date"], m_start, m_end) for r in leave_rows
    )

    return {
        "month": eff_month,
        "caliber": caliber,
        "duty_count": duty_count,
        "oncall_actual_count": oncall_actual_count,
        "oncall_actual_minutes": oncall_actual_minutes,
        "night_shifts": night_shifts,
        "leave_days": leave_days,
        "workload_minutes": workload_minutes,
        "trace": {
            "caliber": caliber,
            "source_record_counts": {
                "work_hour_entries": whe_count,
                "oncall_records": oncall_actual_count,
                "leave_records": len(leave_rows),
            },
        },
    }
