"""S37 (4D): Excel (.xlsx) export for settled-month correction deltas (AC-05, AC-06).

Reuses ``list_settlement_deltas`` so Excel output matches the JSON API 100%,
and writes a desensitized ``audit_event`` containing only filter metadata & row count
(NEVER plaintext staff names).
"""

from __future__ import annotations

import io
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import Request
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from nsched_api import audit
from nsched_api.auth import Principal, TenantScope, WardScope
from nsched_api.db import Conn
from nsched_api.domain.excel_safe import append_safe_row
from nsched_api.domain.night_allowance import list_settlement_deltas

DELTA_KIND_ZH: dict[str, str] = {
    "hours_and_allowance": "工时与夜班费差额",
    "night_allowance": "夜班费差额",
    "work_hours": "工时差额",
    "comp_leave": "调休差额",
}

RECORD_KIND_ZH: dict[str, str] = {
    "work_hour_entry": "工时台账记录",
    "night_allowance_item": "夜班费申报明细",
    "oncall_event": "听班实到事件",
    "change_request": "加减班变更申请",
    "attendance_punch": "门禁考勤打卡",
    "roster_version": "已发布排班版本",
}

STATUS_ZH: dict[str, str] = {
    "pending": "待挂接下月申报",
    "included_in_claim": "已计入目标月申报",
    "settled": "已随目标月结清",
}

DELTA_HEADERS = [
    "差额 ID",
    "病区",
    "护士代号/姓名",
    "原结算月",
    "入账目标月",
    "原记录类型",
    "原记录 ID",
    "幂等键",
    "差额类型",
    "人力工时差额(分)",
    "绩效工时差额(分)",
    "夜班次数差额",
    "金额差额(元)",
    "更正原因",
    "状态",
    "创建时间",
]


def _fmt_time(iso_val: str | None) -> str:
    if not iso_val:
        return ""
    return iso_val[:19].replace("T", " ")


def build_deltas_workbook(deltas: Sequence[Mapping[str, Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "已结算更正差额台账"

    append_safe_row(ws, DELTA_HEADERS)
    header_fill = PatternFill("solid", fgColor="E6F4FF")
    for col_idx in range(1, len(DELTA_HEADERS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    for d in deltas:
        nurse_label = f"{d.get('staff_code') or ''} / {d.get('staff_name') or ''}".strip(" /")
        amount_yuan = round(int(d.get("delta_amount_cents") or 0) / 100.0, 2)
        append_safe_row(
            ws,
            [
                str(d["id"]),
                str(d.get("ward_name") or d.get("ward_id") or ""),
                nurse_label,
                str(d["original_month"]),
                str(d["target_month"]),
                RECORD_KIND_ZH.get(str(d["original_record_kind"]), str(d["original_record_kind"])),
                str(d["original_record_id"]),
                str(d["correction_key"]),
                DELTA_KIND_ZH.get(str(d["delta_kind"]), str(d["delta_kind"])),
                int(d["delta_workload_minutes"]),
                int(d["delta_performance_minutes"]),
                int(d["delta_night_count"]),
                amount_yuan,
                str(d.get("reason") or ""),
                STATUS_ZH.get(str(d["status"]), str(d["status"])),
                _fmt_time(d.get("created_at")),
            ],
        )

    widths = [38, 16, 20, 12, 12, 16, 38, 30, 18, 16, 16, 14, 14, 28, 18, 20]
    for col_idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_deltas_xlsx(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    ward_id: uuid.UUID | None = None,
    target_month: str | None = None,
    original_month: str | None = None,
    delta_kind: str | None = None,
    status: str | None = None,
) -> bytes:
    deltas = list_settlement_deltas(
        conn,
        principal,
        ward_id=ward_id,
        target_month=target_month,
        original_month=original_month,
        delta_kind=delta_kind,
        status=status,
    )
    content = build_deltas_workbook(deltas)

    audit_scope = (
        WardScope(principal, ward_id)
        if ward_id is not None
        else (
            WardScope(principal, next(iter(sorted(principal.read_ward_ids))))
            if principal.role in ("head_nurse", "scheduler_specialist") and principal.read_ward_ids
            else TenantScope(principal)
        )
    )
    audit.record(
        conn,
        request,
        audit_scope,
        "hours_payroll.deltas.export",
        "settlement_delta_record",
        str(ward_id) if ward_id is not None else "all",
        {
            "ward_id": str(ward_id) if ward_id is not None else None,
            "target_month": target_month,
            "original_month": original_month,
            "delta_kind": delta_kind,
            "status": status,
            "row_count": len(deltas),
        },
    )
    return content
