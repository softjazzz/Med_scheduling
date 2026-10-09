"""Historical roster import (PRD F11; S04 AC-01, AC-02).

A history file is the usual "people x dates" grid. Rows are matched to staff by
employee number, then name, then code (S04-Q3); cell values may be shift codes,
shift names, or spellings the head nurse maps in the preview (S04-Q2). The result
is split by calendar month into imported periods (S04-Q4).
"""

from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from openpyxl import load_workbook

from nsched_api.errors import ApiError

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_DAYS = 366
DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d")


@dataclass
class GridRow:
    row: int
    name: str
    employee_no: str
    code: str
    values: dict[date, str | None]


@dataclass
class Grid:
    dates: list[date]
    rows: list[GridRow]


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _header_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def read_grid(content: bytes) -> Grid:
    if len(content) > MAX_FILE_BYTES:
        raise ApiError(422, "IMPORT_FILE_TOO_LARGE", "文件太大", "请控制在 5 MB 以内")
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many types for corrupt files
        raise ApiError(
            422, "IMPORT_FILE_INVALID", "无法读取这个文件", "请保存为 .xlsx 格式"
        ) from exc
    rows = wb.worksheets[0].iter_rows(values_only=True)
    header = list(next(rows, None) or ())
    names = [_text(h) for h in header]
    if "姓名" not in names and "工号" not in names and "代号" not in names:
        raise ApiError(422, "IMPORT_TEMPLATE_INVALID", "表头不符合要求", "需要“姓名”或“工号”列")
    columns = {n: i for i, n in enumerate(names) if n in {"姓名", "工号", "代号"}}
    dated = [(i, d) for i, h in enumerate(header) if (d := _header_date(h)) is not None]
    if not dated:
        raise ApiError(
            422, "IMPORT_TEMPLATE_INVALID", "没有找到日期列", "日期列的表头请写成 2026-09-01"
        )
    dates = sorted({d for _i, d in dated})
    if len(dates) != len(dated):
        raise ApiError(422, "IMPORT_TEMPLATE_INVALID", "日期列有重复")
    if (dates[-1] - dates[0]).days + 1 > MAX_DAYS:
        raise ApiError(422, "IMPORT_TEMPLATE_INVALID", "一次最多导入一年")
    out = []
    for offset, values in enumerate(rows, start=2):
        values = list(values)

        def cell(column: str, values: list[Any] = values) -> str:
            i = columns.get(column)
            return _text(values[i]) if i is not None and i < len(values) else ""

        if not any(_text(v) for v in values):
            continue
        out.append(
            GridRow(
                offset,
                cell("姓名"),
                cell("工号"),
                cell("代号"),
                {d: (_text(values[i]) or None) if i < len(values) else None for i, d in dated},
            )
        )
    return Grid(dates, out)


@dataclass
class HistoryPlan:
    start: date
    end: date
    blank_as: str
    cells: dict[str, list[str]] = field(default_factory=dict)  # code -> codes per day
    skipped: list[dict[str, Any]] = field(default_factory=list)
    unknown: Counter[str] = field(default_factory=Counter)
    blanks: int = 0
    suggestions: dict[str, str | None] = field(default_factory=dict)

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]

    def months(self) -> list[tuple[date, date]]:
        out, current = [], self.start
        while current <= self.end:
            next_month = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
            out.append((current, min(self.end, next_month - timedelta(days=1))))
            current = next_month
        return out

    def summary(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "matched": len(self.cells),
            "skipped": self.skipped,
            "unknown_values": [
                {"value": v, "count": n, "suggestion": self.suggestions.get(v)}
                for v, n in self.unknown.most_common()
            ],
            "blanks": self.blanks,
            "blank_as": self.blank_as,
            "periods": [
                {"start": s.isoformat(), "end": e.isoformat(), "days": (e - s).days + 1}
                for s, e in self.months()
            ],
        }


def plan_history(
    grid: Grid,
    staff: list[dict[str, Any]],
    shifts: list[dict[str, Any]],
    mapping: dict[str, str],
    blank_as: str | None,
) -> HistoryPlan:
    """``staff`` and ``shifts`` include archived rows: history may name people who left."""
    codes = {s["code"] for s in shifts}
    by_name: dict[str, str] = {}
    for s in sorted(shifts, key=lambda s: s["archived_at"] is not None):
        by_name.setdefault(s["display_name"], s["code"])
    rest = next(
        (s["code"] for s in shifts if s["state"] == "rest" and "off" in s["tags"]),
        next((s["code"] for s in shifts if s["state"] == "rest"), None),
    )
    blank = blank_as or rest
    if blank is None or blank not in codes:
        raise ApiError(422, "VALIDATION_FAILED", "空格的处理方式不正确", "请选择一个班种")
    bad_map = sorted(v for v, code in mapping.items() if code not in codes)
    if bad_map:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "写法对照中有不存在的班种",
            "、".join(bad_map),
        )
    plan = HistoryPlan(grid.dates[0], grid.dates[-1], blank)
    active_first = sorted(staff, key=lambda s: s["archived_at"] is not None)
    by_employee = {}
    for s in active_first:
        by_employee.setdefault(s["employee_no"], s)
    name_counts = Counter(s["name"] for s in active_first if s["archived_at"] is None)
    by_person_name = {s["name"]: s for s in active_first if s["archived_at"] is None}
    by_code = {s["code"]: s for s in staff}
    seen: dict[str, int] = {}
    for row in grid.rows:
        member = None
        if row.employee_no:
            member = by_employee.get(row.employee_no)
        if member is None and row.name and name_counts.get(row.name) == 1:
            member = by_person_name.get(row.name)
        if member is None and row.code:
            member = by_code.get(row.code)
        if member is None:
            reason = (
                "姓名重复，请填写工号" if name_counts.get(row.name, 0) > 1 else "找不到这名人员"
            )
            plan.skipped.append({"row": row.row, "name": row.name, "reason": reason})
            continue
        if member["code"] in seen:
            plan.skipped.append(
                {
                    "row": row.row,
                    "name": row.name,
                    "reason": f"与第 {seen[member['code']]} 行是同一人",
                }
            )
            continue
        seen[member["code"]] = row.row
        resolved = []
        for d in plan.days:
            value = row.values.get(d)
            if value is None:
                plan.blanks += 1 if d in row.values else 0
                resolved.append(blank if d in row.values else "")
            elif value in codes:
                resolved.append(value)
            elif value in mapping:
                resolved.append(mapping[value])
            elif value in by_name:
                resolved.append(by_name[value])
            else:
                plan.unknown[value] += 1
                resolved.append("")
        plan.cells[member["code"]] = resolved
    for value in plan.unknown:
        plan.suggestions[value] = next(
            (s["code"] for s in shifts if s["display_name"].startswith(value)),
            next((s["code"] for s in shifts if value in s["display_name"]), None),
        )
    return plan
