"""Multi-period statistics (PRD F9; S14 AC-09, AC-10; S27 AC-08).

Each period counts with its current roster version (or published version only for
nurse views), evaluated against that version's own input snapshot. Nurse views
replace paid_minutes with segment-derived scheduled_minutes.
"""

from __future__ import annotations

import io
import uuid
from collections import Counter
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from nsched_engine.problem.validate import parse_problem
from openpyxl import Workbook
from openpyxl.styles import Font

from nsched_api.db import Conn
from nsched_api.domain.config import load_staff
from nsched_api.domain.excel_safe import append_safe_row, set_safe_cell
from nsched_api.domain.ledgers import balances, definitions
from nsched_api.domain.quality import quality_report
from nsched_api.domain.rosters import cells_to_roster
from nsched_api.domain.rules import head_entries

SUMMED = ("paid_minutes", "work_days", "rest_days", "nights", "weekends", "holidays")
NURSE_SUMMED = ("scheduled_minutes", "work_days", "rest_days", "nights", "weekends", "holidays")
NOTE = "已发布的周期按已发布班表统计，未发布的周期按当前班表统计"
NURSE_NOTE = "仅统计已发布周期的排班工时与班次"


def statistics(
    conn: Conn,
    ward_id: uuid.UUID,
    first: date,
    last: date,
    *,
    nurse_view: bool = False,
) -> dict[str, Any]:
    if nurse_view:
        rows = conn.execute(
            """
            SELECT p.id, p.start_date, p.end_date, v.version AS roster_version,
                   p.published_version, v.cells, v.assignments, i.problem
            FROM schedule_period p
            JOIN roster_version v ON v.period_id = p.id
                 AND v.version = p.published_version
            JOIN solve_input i ON i.id = v.input_id
            WHERE p.ward_id = %s AND p.published_version IS NOT NULL
              AND p.start_date BETWEEN %s AND %s
            ORDER BY p.start_date
            """,
            (ward_id, first, last),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT p.id, p.start_date, p.end_date, v.version AS roster_version,
                   p.published_version, v.cells, v.assignments, i.problem
            FROM schedule_period p
            JOIN roster_version v ON v.period_id = p.id
                 AND v.version = coalesce(p.published_version, p.roster_version)
            JOIN solve_input i ON i.id = v.input_id
            WHERE p.ward_id = %s AND p.start_date BETWEEN %s AND %s
            ORDER BY p.start_date
            """,
            (ward_id, first, last),
        ).fetchall()

    summed_keys = NURSE_SUMMED if nurse_view else SUMMED
    periods = []
    totals: dict[str, dict[str, Any]] = {}
    for row in rows:
        parsed = parse_problem(row["problem"])
        if parsed.problem is None:
            continue
        problem = parsed.problem
        report = quality_report(
            problem,
            cells_to_roster(row["cells"], row["start_date"]),
            assignments=row["assignments"],
            ward_id=ward_id,
            conn=conn,
        )
        shift_scheduled: dict[str, int] = {}
        if nurse_view:
            for st in problem.shift_types:
                if st.state == "work":
                    shift_scheduled[st.code] = sum(
                        end - start
                        for seg in st.segments
                        for start, end in (seg.absolute_minutes(),)
                    )
                else:
                    shift_scheduled[st.code] = 0
        per_staff = {}
        for code, s in report["staff"].items():
            metrics: dict[str, Any]
            if nurse_view:
                sched_mins = sum(
                    shift_scheduled.get(shift_code, 0) * count
                    for shift_code, count in s["shift_counts"].items()
                )
                metrics = {
                    "scheduled_minutes": sched_mins,
                    "work_days": s["work_days"],
                    "rest_days": s["rest_days"],
                    "nights": s["nights"],
                    "weekends": s["weekends"],
                    "holidays": s["holidays"],
                }
            else:
                metrics = {k: s[k] for k in SUMMED}
            per_staff[code] = metrics | {"shift_counts": s["shift_counts"]}
            total = totals.setdefault(
                code, dict.fromkeys(summed_keys, 0) | {"shift_counts": Counter()}
            )
            for k in summed_keys:
                total[k] += metrics[k]
            total["shift_counts"].update(s["shift_counts"])
        periods.append(
            {
                "id": str(row["id"]),
                "start_date": row["start_date"].isoformat(),
                "end_date": row["end_date"].isoformat(),
                "roster_version": row["roster_version"],
                "published": row["published_version"] is not None,
                "staff": per_staff,
            }
        )
    for total in totals.values():
        total["shift_counts"] = dict(sorted(total["shift_counts"].items()))
    _version, entries = head_entries(conn, ward_id)
    defs, _conflicts = definitions(e.rule for e in entries)
    codes = [s["code"] for s in load_staff(conn, ward_id)]
    ledgers = (
        balances(
            conn,
            ward_id,
            last + timedelta(days=1),
            defs,
            codes,
            anchor=last,
            published_only=nurse_view,
        )
        if defs
        else {}
    )
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "note": NURSE_NOTE if nurse_view else NOTE,
        "periods": periods,
        "staff": dict(sorted(totals.items())),
        "ledgers": ledgers,
    }


def export_statistics(
    stats: Mapping[str, Any],
    names: Mapping[str, str],
    ward: str,
    *,
    nurse_view: bool = False,
) -> bytes:
    minutes_key = "scheduled_minutes" if nurse_view else "paid_minutes"
    hours_header = "排班工时（小时）" if nurse_view else "工时（小时）"
    wb = Workbook()
    summary = wb.active
    assert summary is not None
    summary.title = "汇总"
    set_safe_cell(summary, "A1", f"{ward} {stats['from']} 至 {stats['to']} 统计（{stats['note']}）")
    summary["A1"].font = Font(bold=True)
    keys = sorted(stats["ledgers"])
    codes = sorted(set(stats["staff"]) | {c for k in keys for c in stats["ledgers"][k]})
    shift_codes = sorted({c for s in stats["staff"].values() for c in s["shift_counts"]})
    append_safe_row(
        summary,
        ["姓名", "代号", hours_header, "上班天数", "休息天数", "夜班", "周末上班", "节假日上班"]
        + [f"{c}（次）" for c in shift_codes]
        + [f"台账：{k}" for k in keys],
    )
    for code in codes:
        s = stats["staff"].get(code)
        base = (
            [
                round(s[minutes_key] / 60, 1),
                s["work_days"],
                s["rest_days"],
                s["nights"],
                s["weekends"],
                s["holidays"],
            ]
            + [s["shift_counts"].get(c, 0) for c in shift_codes]
            if s
            else [None] * (6 + len(shift_codes))
        )
        append_safe_row(
            summary,
            [names.get(code, code), code, *base, *(stats["ledgers"][k].get(code, 0) for k in keys)],
        )
    detail = wb.create_sheet("各周期")
    append_safe_row(
        detail,
        [
            "周期开始",
            "周期结束",
            "班表版本",
            "姓名",
            "代号",
            hours_header,
            "夜班",
            "周末上班",
            "节假日上班",
            "休息天数",
        ],
    )
    for p in stats["periods"]:
        for code, s in sorted(p["staff"].items()):
            append_safe_row(
                detail,
                [
                    p["start_date"],
                    p["end_date"],
                    p["roster_version"],
                    names.get(code, code),
                    code,
                    round(s[minutes_key] / 60, 1),
                    s["nights"],
                    s["weekends"],
                    s["holidays"],
                    s["rest_days"],
                ],
            )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
