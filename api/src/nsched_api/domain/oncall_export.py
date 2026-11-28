"""S36 T4 (AC-05): Excel (.xlsx) export for tiered on-call event ledger.

Reuses ``list_oncall_events`` so Excel output matches the JSON API 100%,
and writes an ``audit_event(action='oncall.export_ledger')`` without plaintext names.
"""

from __future__ import annotations

import io
import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from fastapi import Request
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from nsched_api import audit
from nsched_api.auth import Principal, TenantScope, WardScope
from nsched_api.db import Conn
from nsched_api.domain.excel_safe import append_safe_row
from nsched_api.domain.oncall import TIER_ZH, list_oncall_events

STATUS_ZH: dict[str, str] = {
    "called": "已呼叫待签到",
    "arrived": "已到岗在岗中",
    "handed_over": "已交接完成",
    "cancelled": "已取消",
}

HEADERS = [
    "级别",
    "组织范围",
    "归属日",
    "值班护士",
    "班次代码",
    "听班时段",
    "呼叫时间",
    "到岗时间",
    "交接时间",
    "实到分钟数",
    "状态",
    "呼叫备注",
    "交接备注",
]


def _fmt_time(iso_val: str | None) -> str:
    if not iso_val:
        return ""
    return iso_val[:19].replace("T", " ")


def build_oncall_events_workbook(events: Sequence[Mapping[str, Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "分级听班事件台账"

    append_safe_row(ws, HEADERS)
    header_fill = PatternFill("solid", fgColor="E6F4FF")
    for col_idx in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    for ev in events:
        tier_label = TIER_ZH.get(str(ev["tier"]), str(ev["tier"]))
        status_label = STATUS_ZH.get(str(ev["status"]), str(ev["status"]))
        window_str = f"{_fmt_time(ev.get('shift_start_at'))} ~ {_fmt_time(ev.get('shift_end_at'))}"
        nurse_label = f"{ev.get('staff_name') or ''} ({ev.get('staff_code') or ''})".strip()
        append_safe_row(
            ws,
            [
                tier_label,
                str(ev.get("scope_name") or ev.get("scope_id") or ""),
                str(ev["duty_date"]),
                nurse_label,
                str(ev["shift_code"]),
                window_str,
                _fmt_time(ev.get("called_at")),
                _fmt_time(ev.get("arrived_at")),
                _fmt_time(ev.get("handed_over_at")),
                ev.get("actual_on_duty_minutes"),
                status_label,
                str(ev.get("call_reason") or ""),
                str(ev.get("handover_note") or ev.get("cancel_reason") or ""),
            ],
        )

    widths = [12, 16, 14, 18, 12, 36, 20, 20, 20, 12, 14, 24, 24]
    for col_idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _export_audit_scope(
    principal: Principal, scope_level: str | None, scope_id: uuid.UUID | None
) -> WardScope | TenantScope:
    if principal.is_nurse:
        ward_id = next(iter(sorted(principal.read_ward_ids)), None)
        return WardScope(principal, ward_id) if ward_id is not None else TenantScope(principal)
    if scope_level == "ward" and scope_id is not None:
        return WardScope(principal, scope_id)
    if principal.role in ("head_nurse", "scheduler_specialist"):
        ward_id = next(iter(sorted(principal.read_ward_ids)), None)
        return WardScope(principal, ward_id) if ward_id is not None else TenantScope(principal)
    return TenantScope(principal)


def export_oncall_events_xlsx(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    tier: str | None = None,
    scope_level: str | None = None,
    scope_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
    mine_only: bool = False,
) -> bytes:
    events = list_oncall_events(
        conn,
        principal,
        tier=tier,
        scope_level=scope_level,
        scope_id=scope_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        mine_only=mine_only,
    )
    content = build_oncall_events_workbook(events)
    audit.record(
        conn,
        request,
        _export_audit_scope(principal, scope_level, scope_id),
        "oncall.export_ledger",
        "oncall_event_ledger",
        str(scope_id) if scope_id is not None else "all",
        {
            "tier": tier,
            "scope_level": scope_level,
            "scope_id": str(scope_id) if scope_id is not None else None,
            "date_from": date_from.isoformat() if date_from is not None else None,
            "date_to": date_to.isoformat() if date_to is not None else None,
            "status": status,
            "mine_only": mine_only or principal.is_nurse,
            "row_count": len(events),
        },
    )
    return content
