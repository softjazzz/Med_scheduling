"""Excel staff import (PRD F1; S03-Q6, AC-21 .. AC-24).

Rows are matched to active staff by employee number: existing staff are
updated, new ones created, staff missing from the file are left alone. Every
row error is reported with its row number and column; a file with any error
cannot be committed.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from nsched_api.errors import ApiError

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 1000

COLUMNS = (
    ("工号", True, "必填；本科室内唯一，用于匹配已有人员"),
    ("姓名", True, "必填；可以用化名"),
    ("代号", False, "可空，系统自动分配 S001、S002……；已有人员的代号不能修改"),
    ("层级", False, "如 N0、N1、N2、N3、N4"),
    ("技能标签", False, "多个用逗号或顿号分隔，如：ICU、带教"),
    ("人员池", False, "轮转 / 固定行政班 / 专职夜班；可空，默认轮转"),
    ("可去院区", False, "院区名称或代码，多个用逗号分隔；可空表示所有院区"),
    ("在册开始", False, "日期，如 2026-12-01；可空"),
    ("在册结束", False, "日期；可空"),
    ("周期目标工时（小时）", False, "数字，如 160；可空"),
    ("手机号", False, "11 位中国大陆手机号，如 13800001234；可空"),
    ("职称", False, "如 护师、主管护师、副主任护师；可空"),
    ("带教资格", False, "是 / 否；可空，默认否"),
)
REQUIRED = [name for name, required, _ in COLUMNS if required]
POOLS = {"轮转": "rotating", "固定行政班": "fixed_admin", "专职夜班": "fixed_night"}
POOLS |= {v: v for v in list(POOLS.values())}
_SPLIT = re.compile(r"[,，、;；\s]+")
_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_PHONE = re.compile(r"^1[3-9]\d{9}$")
_BOOL_TRUE = frozenset({"是", "true", "1", "yes", "y"})
_BOOL_FALSE = frozenset({"否", "false", "0", "no", "n"})


def template_workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "人员"
    for i, (name, required, _note) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=i, value=name)
        cell.font = Font(bold=True, color="C00000" if required else "000000")
        cell.fill = PatternFill("solid", fgColor="F2F2F2")
        ws.column_dimensions[cell.column_letter].width = max(12, len(name) * 2 + 4)
    notes = wb.create_sheet("填写说明")
    notes.append(["列名", "是否必填", "说明"])
    for name, required, note in COLUMNS:
        notes.append([name, "必填" if required else "选填", note])
    notes.append([])
    notes.append(
        ["提示", "", "按工号匹配：已有人员会被更新，新工号会被创建，文件中没有的人员不受影响"]
    )
    notes.column_dimensions["C"].width = 70
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@dataclass
class ParsedRow:
    row: int
    values: dict[str, Any]
    code: str | None


@dataclass
class ImportPlan:
    rows: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)
    creates: list[ParsedRow] = field(default_factory=list)
    updates: list[tuple[ParsedRow, dict[str, Any], list[str]]] = field(default_factory=list)
    unchanged: int = 0

    def summary(self) -> dict[str, Any]:
        changes = [
            {"row": r.row, "employee_no": r.values["employee_no"], "action": "create", "fields": []}
            for r in self.creates
        ] + [
            {
                "row": r.row,
                "employee_no": r.values["employee_no"],
                "action": "update",
                "code": existing["code"],
                "fields": fields,
            }
            for r, existing, fields in self.updates
        ]
        return {
            "rows": self.rows,
            "create": len(self.creates),
            "update": len(self.updates),
            "unchanged": self.unchanged,
            "errors": self.errors,
            "changes": sorted(changes, key=lambda c: c["row"]),
        }


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _date(value: Any) -> date | None:
    if value is None or _text(value) == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value).replace("/", "-").replace(".", "-")
    return date.fromisoformat("-".join(part.zfill(2) for part in text.split("-")))


def read_rows(content: bytes) -> list[tuple[int, dict[str, Any]]]:
    if len(content) > MAX_FILE_BYTES:
        raise ApiError(422, "IMPORT_FILE_TOO_LARGE", "文件太大", "请控制在 2 MB 以内")
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many types for corrupt files
        raise ApiError(
            422, "IMPORT_FILE_INVALID", "无法读取这个文件", "请使用导入模板，保存为 .xlsx 格式"
        ) from exc
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None) or ()
    names = [_text(h).rstrip("*").strip() for h in header]
    missing = [name for name in REQUIRED if name not in names]
    if missing:
        raise ApiError(
            422,
            "IMPORT_TEMPLATE_INVALID",
            "表头不符合导入模板",
            f"缺少列：{'、'.join(missing)}",
        )
    known = {name for name, _r, _n in COLUMNS}
    out = []
    for offset, values in enumerate(rows, start=2):
        if all(_text(v) == "" for v in values):
            continue
        out.append((offset, {n: v for n, v in zip(names, values, strict=False) if n in known}))
        if len(out) > MAX_ROWS:
            raise ApiError(422, "IMPORT_TOO_MANY_ROWS", "行数太多", f"一次最多导入 {MAX_ROWS} 行")
    return out


def parse_row(
    row: int, cells: dict[str, Any], sites: dict[str, str], errors: list[dict[str, Any]]
) -> ParsedRow | None:
    """Values in the API's staff field names; ``sites`` maps name/code to code."""
    before = len(errors)

    def error(column: str, message: str) -> None:
        errors.append({"row": row, "column": column, "message": message})

    employee_no, name = _text(cells.get("工号")), _text(cells.get("姓名"))
    if not employee_no:
        error("工号", "必填")
    elif len(employee_no) > 32:
        error("工号", "不能超过 32 个字符")
    if not name:
        error("姓名", "必填")
    elif len(name) > 32:
        error("姓名", "不能超过 32 个字符")
    code = _text(cells.get("代号")) or None
    if code and not _CODE.match(code):
        error("代号", "只能包含字母、数字和 _ . : -，且以字母或数字开头")
    labels = [t for t in _SPLIT.split(_text(cells.get("层级"))) if t]
    if len(labels) > 1:
        error("层级", "只能填一个层级")
    labels += [t for t in _SPLIT.split(_text(cells.get("技能标签"))) if t]
    if any(len(t) > 32 for t in labels):
        error("技能标签", "每个标签不能超过 32 个字符")
    pools = []
    for token in (t for t in _SPLIT.split(_text(cells.get("人员池"))) if t):
        if token in POOLS:
            pools.append(POOLS[token])
        else:
            error("人员池", f"不认识“{token}”，可选：轮转、固定行政班、专职夜班")
    site_codes = []
    for token in (t for t in _SPLIT.split(_text(cells.get("可去院区"))) if t):
        if token in sites:
            site_codes.append(sites[token])
        else:
            error("可去院区", f"科室没有院区“{token}”")
    dates: dict[str, date | None] = {}
    for column, key in (("在册开始", "employment_start"), ("在册结束", "employment_end")):
        try:
            dates[key] = _date(cells.get(column))
        except ValueError:
            error(column, "日期格式不对，请写成 2026-12-01")
            dates[key] = None
    start, end = dates["employment_start"], dates["employment_end"]
    if start and end and end < start:
        error("在册结束", "早于在册开始")
    target = None
    raw_target = _text(cells.get("周期目标工时（小时）"))
    if raw_target:
        try:
            hours = float(raw_target)
            if not 0 <= hours <= 62 * 24:
                raise ValueError
            target = round(hours * 60)
        except ValueError:
            error("周期目标工时（小时）", "请填写 0 到 1488 之间的数字")
    optional: dict[str, Any] = {}
    if "手机号" in cells:
        raw_phone = _text(cells.get("手机号"))
        if not raw_phone:
            optional["phone"] = None
        elif _PHONE.fullmatch(raw_phone):
            optional["phone"] = raw_phone
        else:
            error("手机号", "手机号格式不对，请填写 11 位中国大陆手机号")
    if "职称" in cells:
        raw_title = _text(cells.get("职称"))
        if len(raw_title) > 32:
            error("职称", "不能超过 32 个字符")
        else:
            optional["job_title"] = raw_title or None
    if "带教资格" in cells:
        raw_mentor_val = cells.get("带教资格")
        if isinstance(raw_mentor_val, bool):
            optional["mentor_qualified"] = raw_mentor_val
        else:
            raw_mentor = _text(raw_mentor_val).lower()
            if not raw_mentor or raw_mentor in _BOOL_FALSE:
                optional["mentor_qualified"] = False
            elif raw_mentor in _BOOL_TRUE:
                optional["mentor_qualified"] = True
            else:
                error("带教资格", "请填写“是”或“否”")
    if len(errors) > before:
        return None
    return ParsedRow(
        row,
        {
            "employee_no": employee_no,
            "name": name,
            "labels": sorted(set(labels)),
            "pools": sorted(set(pools or ["rotating"])),
            "sites": sorted(set(site_codes)),
            "employment_start": start,
            "employment_end": end,
            "target_minutes": target,
            **optional,
        },
        code,
    )


COMPARED = (
    "name",
    "labels",
    "pools",
    "sites",
    "employment_start",
    "employment_end",
    "target_minutes",
    "phone",
    "job_title",
    "mentor_qualified",
)


def plan_import(
    content: bytes, existing: list[dict[str, Any]], sites: dict[str, str]
) -> ImportPlan:
    """``existing``: all staff rows of the ward, archived included."""
    plan = ImportPlan()
    rows = read_rows(content)
    plan.rows = len(rows)
    active = {s["employee_no"]: s for s in existing if s["archived_at"] is None}
    codes_in_use = {s["code"]: s for s in existing}
    seen_employee: dict[str, int] = {}
    seen_code: dict[str, int] = {}
    for row, cells in rows:
        parsed = parse_row(row, cells, sites, plan.errors)
        if parsed is None:
            continue
        employee_no = parsed.values["employee_no"]
        if employee_no in seen_employee:
            plan.errors.append(
                {
                    "row": row,
                    "column": "工号",
                    "message": f"与第 {seen_employee[employee_no]} 行重复",
                }
            )
            continue
        seen_employee[employee_no] = row
        current = active.get(employee_no)
        if parsed.code:
            if parsed.code in seen_code:
                plan.errors.append(
                    {
                        "row": row,
                        "column": "代号",
                        "message": f"与第 {seen_code[parsed.code]} 行重复",
                    }
                )
                continue
            seen_code[parsed.code] = row
            if current is not None and parsed.code != current["code"]:
                plan.errors.append(
                    {
                        "row": row,
                        "column": "代号",
                        "message": f"已有人员的代号是 {current['code']}，不能修改",
                    }
                )
                continue
            owner = codes_in_use.get(parsed.code)
            if current is None and owner is not None:
                plan.errors.append(
                    {
                        "row": row,
                        "column": "代号",
                        "message": f"代号 {parsed.code} 已被其他人员使用过",
                    }
                )
                continue
        if current is None:
            plan.creates.append(parsed)
            continue
        changed = [
            f
            for f in COMPARED
            if f in parsed.values and _normalise(current[f]) != _normalise(parsed.values[f])
        ]
        if changed:
            plan.updates.append((parsed, current, changed))
        else:
            plan.unchanged += 1
    return plan


def _normalise(value: Any) -> Any:
    if isinstance(value, list | tuple):
        return sorted(value)
    return value
