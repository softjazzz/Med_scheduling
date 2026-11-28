"""Monthly roster aggregation, summary, nurse redaction, and Excel export (S34 T2)."""

from __future__ import annotations

import calendar
import io
import re
import uuid
from collections import Counter
from collections.abc import Mapping
from datetime import date
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from nsched_api.db import Conn
from nsched_api.domain.approvals import derive_workflow_status
from nsched_api.domain.excel_safe import append_safe_row, set_safe_cell
from nsched_api.domain.rosters import (
    SLOT_ORDER,
    period_dates,
    segments_scheduled_minutes,
    version_assignments,
)
from nsched_api.domain.week_dependency import evaluate_week1_dependency
from nsched_api.domain.workbench import WEEKDAYS
from nsched_api.errors import ApiError

_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


def parse_month(month: str) -> tuple[date, date, list[date]]:
    """Parse ``YYYY-MM`` into ``(month_start, month_end, all_dates)`` or raise 422 MONTH_INVALID."""
    m = _MONTH_RE.match(month.strip())
    if m is None:
        raise ApiError(
            422,
            "MONTH_INVALID",
            "月份格式不正确",
            "请使用 YYYY-MM 格式，例如 2026-12",
            [{"path": "month", "message": "必须为 YYYY-MM 格式"}],
        )
    year, mon = int(m.group(1)), int(m.group(2))
    if not 1 <= mon <= 12:
        raise ApiError(
            422,
            "MONTH_INVALID",
            "月份超出有效范围",
            "月份必须在 01 到 12 之间",
            [{"path": "month", "message": f"无效月份 {month}"}],
        )
    last_day = calendar.monthrange(year, mon)[1]
    start = date(year, mon, 1)
    end = date(year, mon, last_day)
    return start, end, [date(year, mon, d) for d in range(1, last_day + 1)]


def _shift_is_work(shift: Mapping[str, Any] | None) -> bool:
    return bool(shift is not None and shift.get("state") == "work")


def _shift_counts_as_work_day(shift: Mapping[str, Any] | None) -> bool:
    if shift is None:
        return False
    raw = shift.get("counts_as_work_day")
    if raw is None:
        return shift.get("state") == "work"
    return bool(raw)


def _shift_counts_as_rest_day(shift: Mapping[str, Any] | None) -> bool:
    if shift is None:
        return False
    raw = shift.get("counts_as_rest_day")
    if raw is None:
        return shift.get("state") == "rest"
    return bool(raw)


def _shift_is_night(shift: Mapping[str, Any] | None) -> bool:
    if shift is None:
        return False
    if shift.get("is_night"):
        return True
    tags = shift.get("tags") or ()
    return "night" in tags


def _nurse_assignment_out(item: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in item.items() if k != "paid_minutes"}
    out["scheduled_minutes"] = segments_scheduled_minutes(item.get("segments") or ())
    return out


def build_monthly_roster(
    conn: Conn,
    ward_id: uuid.UUID,
    month: str,
    *,
    is_nurse: bool,
) -> dict[str, Any]:
    """Aggregate overlapping weekly periods for one natural month with deterministic clipping."""
    month_start, month_end, dates = parse_month(month)
    date_isos = [d.isoformat() for d in dates]
    date_to_idx = {iso: i for i, iso in enumerate(date_isos)}

    ward_row = conn.execute("SELECT id, code, name FROM ward WHERE id = %s", (ward_id,)).fetchone()
    assert ward_row is not None

    staff_rows = conn.execute(
        "SELECT id, code, name, labels, pools FROM staff "
        "WHERE ward_id = %s AND archived_at IS NULL ORDER BY code",
        (ward_id,),
    ).fetchall()

    ward_shift_rows = conn.execute(
        "SELECT code, display_name, color, state, segments, paid_minutes, tags, "
        "counts_as_rest_day, counts_as_work_day, is_night "
        "FROM shift_type WHERE ward_id = %s AND archived_at IS NULL ORDER BY sort_order, code",
        (ward_id,),
    ).fetchall()
    fallback_shifts: dict[str, dict[str, Any]] = {r["code"]: r for r in ward_shift_rows}

    if is_nurse:
        period_rows = conn.execute(
            """
            SELECT p.id, p.start_date, p.end_date, p.holidays, p.origin,
                   p.roster_version, p.published_version,
                   v.version AS auth_version, v.cells, v.assignments, v.has_multi_assignments,
                   v.hard_violations, v.note, v.source,
                   v.depends_on_period_id, v.depends_on_version,
                   v.depends_on_published_version, v.depends_on_fingerprint,
                   si.problem AS snap_problem,
                   NULL::uuid AS approval_id,
                   NULL::text AS approval_status,
                   NULL::int AS approval_roster_version
              FROM schedule_period p
              JOIN roster_version v
                ON v.period_id = p.id AND v.version = p.published_version
         LEFT JOIN solve_input si ON si.id = v.input_id
             WHERE p.ward_id = %s
               AND p.published_version IS NOT NULL
               AND p.start_date <= %s
               AND p.end_date >= %s
          ORDER BY (p.origin = 'planned') DESC,
                   (p.published_version IS NOT NULL) DESC,
                   p.start_date ASC,
                   p.id ASC
            """,
            (ward_id, month_end, month_start),
        ).fetchall()
    else:
        period_rows = conn.execute(
            """
            SELECT p.id, p.start_date, p.end_date, p.holidays, p.origin,
                   p.roster_version, p.published_version,
                   v.version AS auth_version, v.cells, v.assignments, v.has_multi_assignments,
                   v.hard_violations, v.note, v.source,
                   v.depends_on_period_id, v.depends_on_version,
                   v.depends_on_published_version, v.depends_on_fingerprint,
                   si.problem AS snap_problem,
                   a.id AS approval_id,
                   a.status AS approval_status,
                   a.roster_version AS approval_roster_version
              FROM schedule_period p
         LEFT JOIN roster_version v
                ON v.period_id = p.id
               AND v.version = COALESCE(p.published_version, p.roster_version)
         LEFT JOIN solve_input si ON si.id = v.input_id
         LEFT JOIN roster_approval a
                ON a.period_id = p.id
               AND a.status IN ('pending_approval', 'approved')
             WHERE p.ward_id = %s
               AND p.start_date <= %s
               AND p.end_date >= %s
          ORDER BY (p.origin = 'planned') DESC,
                   (p.published_version IS NOT NULL) DESC,
                   p.start_date ASC,
                   p.id ASC
            """,
            (ward_id, month_end, month_start),
        ).fetchall()

    staff_codes = [str(r["code"]) for r in staff_rows]
    staff_set = set(staff_codes)
    for pr in period_rows:
        if pr["cells"]:
            for sc in pr["cells"]:
                if sc not in staff_set:
                    staff_set.add(sc)
                    staff_codes.append(sc)
    staff_codes.sort()

    cells: dict[str, list[str]] = {sc: [""] * len(dates) for sc in staff_codes}
    day_claimed: set[str] = set()
    day_shift_defs: dict[str, dict[str, dict[str, Any]]] = {}
    day_sources: dict[str, dict[str, Any]] = {}
    month_holidays: set[date] = set()
    clipped_assignments: list[dict[str, Any]] = []
    periods_out: list[dict[str, Any]] = []

    for pr in period_rows:
        auth_ver = pr["auth_version"]
        if auth_ver is None:
            continue
        is_published = pr["published_version"] is not None
        p_dates = period_dates(pr["start_date"], pr["end_date"])
        p_date_to_idx = {d.isoformat(): i for i, d in enumerate(p_dates)}

        snap_problem = pr["snap_problem"] or {}
        snap_shifts: dict[str, dict[str, Any]] = {
            str(s["code"]): dict(s)
            for s in (snap_problem.get("shift_types") or [])
            if isinstance(s, Mapping) and s.get("code")
        }
        effective_shifts = fallback_shifts | snap_shifts

        claimed_here: set[str] = set()
        for d in p_dates:
            if month_start <= d <= month_end:
                iso = d.isoformat()
                if iso not in day_claimed:
                    day_claimed.add(iso)
                    claimed_here.add(iso)
                    day_shift_defs[iso] = effective_shifts
                    day_sources[iso] = {
                        "period_id": str(pr["id"]),
                        "version": int(auth_ver),
                        "published": is_published,
                        "is_draft": False if is_nurse else (not is_published),
                    }
                    if d in (pr["holidays"] or ()):
                        month_holidays.add(d)

        # Project primary cells for claimed dates
        pr_cells: Mapping[str, list[str]] = pr["cells"] or {}
        for sc, row_codes in pr_cells.items():
            if sc not in cells:
                cells[sc] = [""] * len(dates)
            for iso in claimed_here:
                p_idx = p_date_to_idx[iso]
                if p_idx < len(row_codes):
                    cells[sc][date_to_idx[iso]] = str(row_codes[p_idx] or "")

        # Collect non-primary assignments for claimed dates
        pr_assignments = version_assignments(
            {
                "cells": pr_cells,
                "assignments": pr["assignments"],
                "source": pr["source"],
            },
            p_dates,
            ward_id,
            effective_shifts,
        )
        for item in pr_assignments:
            if item.get("slot") == "primary":
                continue
            item_iso = str(item["date"])
            if item_iso in claimed_here:
                sc_item = str(item["staff"])
                if sc_item not in cells:
                    cells[sc_item] = [""] * len(dates)
                    if sc_item not in staff_set:
                        staff_set.add(sc_item)
                        staff_codes.append(sc_item)
                clipped_assignments.append(_nurse_assignment_out(item) if is_nurse else dict(item))

        if is_nurse:
            periods_out.append(
                {
                    "id": str(pr["id"]),
                    "start_date": pr["start_date"].isoformat(),
                    "end_date": pr["end_date"].isoformat(),
                    "version": int(auth_ver),
                    "published": True,
                }
            )
        else:
            active_approval = (
                {
                    "id": str(pr["approval_id"]),
                    "status": pr["approval_status"],
                    "roster_version": pr["approval_roster_version"],
                }
                if pr["approval_id"] is not None
                else None
            )
            dep_chk = (
                evaluate_week1_dependency(conn, ward_id, pr)
                if pr.get("depends_on_period_id") is not None
                else None
            )
            wf_status = derive_workflow_status(pr, active_approval, is_nurse=False)
            periods_out.append(
                {
                    "id": str(pr["id"]),
                    "start_date": pr["start_date"].isoformat(),
                    "end_date": pr["end_date"].isoformat(),
                    "origin": pr["origin"],
                    "version": int(auth_ver),
                    "published_version": pr["published_version"],
                    "published": is_published,
                    "is_draft": not is_published,
                    "hard_violations": int(pr["hard_violations"] or 0),
                    "note": pr["note"],
                    "workflow_status": wf_status,
                    "active_approval": active_approval,
                    "week1_dependency_stale": False if dep_chk is None else dep_chk.stale,
                }
            )

    staff_codes.sort()

    # Build combined display_cells (primary + on-call assignments) for P1-18
    oncall_by_cell: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for item in clipped_assignments:
        if item.get("slot") == "primary":
            continue
        key = (str(item["staff"]), str(item["date"]))
        oncall_by_cell.setdefault(key, []).append(
            (SLOT_ORDER.get(str(item.get("slot") or ""), 99), str(item["shift_code"]))
        )
    display_cells: dict[str, list[str]] = {}
    for sc in staff_codes:
        row_display: list[str] = []
        row_primary = cells.get(sc) or [""] * len(dates)
        for idx, iso in enumerate(date_isos):
            primary_code = row_primary[idx] if idx < len(row_primary) else ""
            oc_list = [code for _, code in sorted(oncall_by_cell.get((sc, iso), []))]
            if primary_code and oc_list:
                row_display.append(f"{primary_code} + {' + '.join(oc_list)}")
            elif oc_list:
                row_display.append(" + ".join(oc_list))
            else:
                row_display.append(primary_code)
        display_cells[sc] = row_display

    # Server-side monthly staff_summary & day_counts
    staff_summary: dict[str, dict[str, Any]] = {}
    day_counts: dict[str, dict[str, int]] = {iso: {} for iso in date_isos}

    for sc in staff_codes:
        row_codes = cells[sc]
        work_days = 0
        rest_days = 0
        nights = 0
        weekends = 0
        holidays_worked = 0
        paid_minutes = 0
        scheduled_minutes = 0
        shift_counter: Counter[str] = Counter()

        for idx, code in enumerate(row_codes):
            if not code:
                continue
            d = dates[idx]
            iso = date_isos[idx]
            sdef = day_shift_defs.get(iso, fallback_shifts).get(code) or fallback_shifts.get(code)
            shift_counter[code] += 1
            is_work = _shift_is_work(sdef)
            if is_work:
                day_counts[iso][code] = day_counts[iso].get(code, 0) + 1
                if _shift_counts_as_work_day(sdef):
                    work_days += 1
                if _shift_is_night(sdef):
                    nights += 1
                if d.weekday() >= 5:
                    weekends += 1
                if d in month_holidays:
                    holidays_worked += 1
                paid_minutes += int((sdef or {}).get("paid_minutes") or 0)
                scheduled_minutes += segments_scheduled_minutes((sdef or {}).get("segments") or ())
            if _shift_counts_as_rest_day(sdef):
                rest_days += 1

        entry: dict[str, Any] = {
            "work_days": work_days,
            "rest_days": rest_days,
            "nights": nights,
            "weekends": weekends,
            "holidays": holidays_worked,
            "shift_counts": dict(sorted(shift_counter.items())),
        }
        if is_nurse:
            entry["scheduled_minutes"] = scheduled_minutes
        else:
            entry["paid_minutes"] = paid_minutes
        staff_summary[sc] = entry

    staff_out = [
        {
            "code": str(r["code"]),
            "name": str(r["name"]),
            "labels": list(r["labels"] or ()),
            "pools": list(r["pools"] or ()),
        }
        for r in staff_rows
    ]
    shift_colors = {str(r["code"]): str(r["color"]) for r in ward_shift_rows if r.get("color")}
    has_draft_weeks = False if is_nurse else any(p["is_draft"] for p in periods_out)

    return {
        "ward_id": str(ward_id),
        "ward_name": str(ward_row["name"]),
        "month": month,
        "dates": date_isos,
        "holidays": sorted(d.isoformat() for d in month_holidays),
        "has_draft_weeks": has_draft_weeks,
        "periods": periods_out,
        "day_sources": day_sources,
        "staff": staff_out,
        "cells": cells,
        "display_cells": display_cells,
        "assignments": clipped_assignments,
        "staff_summary": staff_summary,
        "day_counts": day_counts,
        "_shift_colors": shift_colors,
    }


def export_monthly_workbook(monthly: Mapping[str, Any], *, is_nurse: bool) -> tuple[bytes, bool]:
    """Generate a 2-sheet Excel workbook (monthly grid + monthly summary) matching JSON 100%."""
    ward_name = str(monthly["ward_name"])
    month = str(monthly["month"])
    dates = [date.fromisoformat(d) for d in monthly["dates"]]
    holidays = {date.fromisoformat(d) for d in monthly["holidays"]}
    cells: Mapping[str, list[str]] = monthly["cells"]
    staff_summary: Mapping[str, Mapping[str, Any]] = monthly["staff_summary"]
    names = {str(s["code"]): str(s["name"]) for s in monthly["staff"]}
    shift_colors: Mapping[str, str] = monthly.get("_shift_colors") or {}

    has_violations = (
        False
        if is_nurse
        else any(int(p.get("hard_violations") or 0) > 0 for p in monthly["periods"])
    )
    draft = (not is_nurse) and (bool(monthly["has_draft_weeks"]) or has_violations)

    wb = Workbook()
    ws_grid = wb.active
    assert ws_grid is not None
    ws_grid.title = "月度排班表（草案）" if draft else "月度排班表"
    status = "草案，含未发布周或违规" if draft else "已发布"
    set_safe_cell(ws_grid, "A1", f"{ward_name} {month} 月度排班表（{status}）")
    ws_grid["A1"].font = Font(bold=True, size=14, color="C00000" if draft else "000000")

    header = ["姓名", "代号"] + [f"{d.month}/{d.day} {WEEKDAYS[d.weekday()]}" for d in dates]
    append_safe_row(ws_grid, header)
    weekend_fill = PatternFill("solid", fgColor="FFF7E6")
    date_isos = [str(d) for d in monthly["dates"]]
    oncall_by_cell: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for item in monthly.get("assignments") or ():
        if item.get("slot") == "primary":
            continue
        key = (str(item["staff"]), str(item["date"]))
        oncall_by_cell.setdefault(key, []).append(
            (SLOT_ORDER.get(str(item.get("slot") or ""), 99), str(item["shift_code"]))
        )

    for col, d in enumerate(dates, start=3):
        cell = ws_grid.cell(row=2, column=col)
        cell.font = Font(bold=True, color="C00000" if d in holidays else "000000")
        if d.weekday() >= 5 or d in holidays:
            cell.fill = weekend_fill
        ws_grid.column_dimensions[get_column_letter(col)].width = 11 if oncall_by_cell else 7

    for sc in sorted(cells):
        primary_row = cells[sc]
        rendered_row: list[str] = []
        color_codes: list[str] = []
        for idx, primary_code in enumerate(primary_row):
            iso = date_isos[idx] if idx < len(date_isos) else ""
            oc_list = [code for _, code in sorted(oncall_by_cell.get((sc, iso), []))]
            if primary_code and oc_list:
                rendered_row.append(f"{primary_code} + {' + '.join(oc_list)}")
                color_codes.append(primary_code)
            elif oc_list:
                rendered_row.append(" + ".join(oc_list))
                color_codes.append(oc_list[0])
            else:
                rendered_row.append(primary_code)
                color_codes.append(primary_code)
        append_safe_row(ws_grid, [names.get(sc, sc), sc, *rendered_row])
        row_idx = ws_grid.max_row
        for col, color_code in enumerate(color_codes, start=3):
            cell = ws_grid.cell(row=row_idx, column=col)
            cell.alignment = Alignment(horizontal="center")
            color = shift_colors.get(color_code)
            if color:
                cell.fill = PatternFill("solid", fgColor=color.lstrip("#").upper())

    ws_grid.column_dimensions["A"].width = 14
    ws_grid.freeze_panes = "C3"

    # Sheet 2: Monthly summary
    ws_sum = wb.create_sheet(title="月度汇总")
    all_shift_codes = sorted(
        {code for entry in staff_summary.values() for code in entry.get("shift_counts", {})}
    )
    minutes_header = "排班工时(分钟)" if is_nurse else "计薪工时(分钟)"
    minutes_key = "scheduled_minutes" if is_nurse else "paid_minutes"
    append_safe_row(
        ws_sum,
        [
            "姓名",
            "代号",
            minutes_header,
            "上班天数",
            "休息天数",
            "夜班",
            "周末上班",
            "节假日上班",
            *all_shift_codes,
        ],
    )
    for col in range(1, 9 + len(all_shift_codes)):
        ws_sum.cell(row=1, column=col).font = Font(bold=True)

    for sc in sorted(staff_summary):
        entry = staff_summary[sc]
        sc_counts = entry.get("shift_counts") or {}
        append_safe_row(
            ws_sum,
            [
                names.get(sc, sc),
                sc,
                int(entry.get(minutes_key, 0)),
                int(entry["work_days"]),
                int(entry["rest_days"]),
                int(entry["nights"]),
                int(entry["weekends"]),
                int(entry["holidays"]),
                *[int(sc_counts.get(code, 0)) for code in all_shift_codes],
            ],
        )
    ws_sum.column_dimensions["A"].width = 14
    ws_sum.freeze_panes = "C2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), draft
