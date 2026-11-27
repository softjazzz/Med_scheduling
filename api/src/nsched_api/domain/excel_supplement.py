"""S38 (4E): Excel temporary supplement (staff_change & attendance_supplement).

Supports template download, zero-write dry-run preview with row/column errors and
settled-month delta routing hints, and PC-only idempotent commit fixed to scope_level='ward'.
"""

from __future__ import annotations

import io
import uuid
from datetime import date, datetime
from typing import Any, Literal

from fastapi import Request
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from nsched_api.auth import Principal, require_pc_channel
from nsched_api.db import Conn
from nsched_api.domain.hospital_interfaces import (
    EXCEL_WRITE_ROLES,
    ingest_attendance_punches,
    sync_hr_master,
)
from nsched_api.errors import ApiError

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 500

SupplementKind = Literal["staff_change", "attendance_supplement"]

STAFF_COLUMNS = (
    ("工号", True, "必填；匹配已有人员或新建临时档案"),
    ("姓名", True, "必填；护士姓名或化名"),
    ("代号", False, "选填；留空时新人员自动分配代号"),
    ("职级", False, "选填；N0 / N1 / N2 / N3 / N4"),
    ("职称", False, "选填；如 护师、主管护师"),
    ("手机号", False, "选填；11 位中国大陆手机号"),
    ("在册开始", False, "选填；YYYY-MM-DD"),
    ("在册结束", False, "选填；YYYY-MM-DD"),
)

ATTENDANCE_COLUMNS = (
    ("打卡流水号", True, "必填；全局唯一，用于幂等防重"),
    ("工号", False, "工号与代号至少填一项"),
    ("代号", False, "工号与代号至少填一项"),
    ("打卡类型", False, "选填；work / leave / overtime，默认 work"),
    ("班次代码", False, "选填；如 A、P、N"),
    ("上班时间", True, "必填；YYYY-MM-DD HH:MM:SS（Asia/Shanghai）"),
    ("下班时间", True, "必填；YYYY-MM-DD HH:MM:SS（Asia/Shanghai）"),
    ("设备编号", False, "选填；门禁或补录来源标识"),
)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _parse_date(value: Any) -> date | None:
    if value is None or _text(value) == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = _text(value).replace("/", "-").replace(".", "-")
    return date.fromisoformat("-".join(part.zfill(2) for part in raw.split("-")))


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or _text(value) == "":
        return None
    if isinstance(value, datetime):
        return value
    raw = _text(value).replace("/", "-")
    return datetime.fromisoformat(raw)


def _require_supplement_access(principal: Principal, ward_id: uuid.UUID | None = None) -> None:
    if principal.role not in EXCEL_WRITE_ROLES:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权使用 Excel 临时异动补录")
    if ward_id is not None and ward_id not in principal.write_ward_ids:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的写权限")


def build_supplement_template_xlsx(principal: Principal, kind: SupplementKind) -> tuple[bytes, str]:
    _require_supplement_access(principal)
    cols = STAFF_COLUMNS if kind == "staff_change" else ATTENDANCE_COLUMNS
    sheet_name = "人员异动补录" if kind == "staff_change" else "考勤补录"

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_name
    for col_idx, (name, req, _note) in enumerate(cols, start=1):
        cell = ws.cell(row=1, column=col_idx, value=name)
        cell.font = Font(bold=True, color="C00000" if req else "000000")
        cell.fill = PatternFill("solid", fgColor="E6F4FF")
        ws.column_dimensions[cell.column_letter].width = max(14, len(name) * 2 + 4)

    notes = wb.create_sheet("填写说明")
    notes.append(["列名", "是否必填", "说明"])
    for name, req, note in cols:
        notes.append([name, "必填" if req else "选填", note])
    notes.column_dimensions["C"].width = 64

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), f"s38-{kind}-template.xlsx"


def _read_excel_rows(
    content: bytes, cols: tuple[tuple[str, bool, str], ...]
) -> list[tuple[int, dict[str, Any]]]:
    if len(content) > MAX_FILE_BYTES:
        raise ApiError(422, "VALIDATION_FAILED", "上传文件超过 2MB 限制")
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise ApiError(422, "VALIDATION_FAILED", "无法解析 .xlsx 文件，请使用标准模板") from exc

    ws = wb.worksheets[0]
    rows_iter = ws.iter_rows(values_only=True)
    header = next(rows_iter, None) or ()
    names = [_text(h).rstrip("*").strip() for h in header]
    required = [name for name, req, _ in cols if req]
    missing = [name for name in required if name not in names]
    if missing:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            f"Excel 表头缺少必填列：{'、'.join(missing)}",
            errors=[{"row": 1, "column": m, "message": "缺少必填列"} for m in missing],
        )
    known = {name for name, _, _ in cols}
    out: list[tuple[int, dict[str, Any]]] = []
    for row_no, values in enumerate(rows_iter, start=2):
        if all(_text(v) == "" for v in values):
            continue
        out.append((row_no, {n: v for n, v in zip(names, values, strict=False) if n in known}))
        if len(out) > MAX_ROWS:
            raise ApiError(422, "VALIDATION_FAILED", f"单次补录最多支持 {MAX_ROWS} 行")
    if not out:
        raise ApiError(422, "VALIDATION_FAILED", "Excel 文件中没有有效数据行")
    return out


def _load_ward_code(conn: Conn, tenant_id: uuid.UUID, ward_id: uuid.UUID) -> str:
    row = conn.execute(
        "SELECT code FROM ward WHERE tenant_id = %s AND id = %s",
        (tenant_id, ward_id),
    ).fetchone()
    if row is None:
        raise ApiError(403, "ORG_SCOPE_FORBIDDEN", "没有目标病区的访问权限")
    return str(row["code"])


def _parse_staff_rows(
    raw_rows: list[tuple[int, dict[str, Any]]], ward_code: str
) -> tuple[list[tuple[int, dict[str, Any]]], list[dict[str, Any]]]:
    parsed: list[tuple[int, dict[str, Any]]] = []
    errors: list[dict[str, Any]] = []
    for row_no, cells in raw_rows:
        emp_no = _text(cells.get("工号"))
        name = _text(cells.get("姓名"))
        if not emp_no:
            errors.append({"row": row_no, "column": "工号", "message": "工号不能为空"})
            continue
        if not name:
            errors.append({"row": row_no, "column": "姓名", "message": "姓名不能为空"})
            continue
        try:
            emp_start = _parse_date(cells.get("在册开始"))
        except ValueError:
            errors.append({"row": row_no, "column": "在册开始", "message": "日期格式不正确"})
            continue
        try:
            emp_end = _parse_date(cells.get("在册结束"))
        except ValueError:
            errors.append({"row": row_no, "column": "在册结束", "message": "日期格式不正确"})
            continue
        parsed.append(
            (
                row_no,
                {
                    "external_emp_no": emp_no,
                    "staff_code": _text(cells.get("代号")) or None,
                    "name": name,
                    "ward_code": ward_code,
                    "staff_level": _text(cells.get("职级")) or None,
                    "job_title": _text(cells.get("职称")) or None,
                    "phone": _text(cells.get("手机号")) or None,
                    "employment_start": emp_start,
                    "employment_end": emp_end,
                },
            )
        )
    return parsed, errors


def _parse_attendance_rows(
    raw_rows: list[tuple[int, dict[str, Any]]], ward_code: str
) -> tuple[list[tuple[int, dict[str, Any]]], list[dict[str, Any]]]:
    parsed: list[tuple[int, dict[str, Any]]] = []
    errors: list[dict[str, Any]] = []
    for row_no, cells in raw_rows:
        ext_pid = _text(cells.get("打卡流水号"))
        if not ext_pid:
            errors.append({"row": row_no, "column": "打卡流水号", "message": "打卡流水号不能为空"})
            continue
        try:
            cin = _parse_datetime(cells.get("上班时间"))
            if cin is None:
                raise ValueError("empty")
        except ValueError:
            errors.append({"row": row_no, "column": "上班时间", "message": "上班时间格式不正确"})
            continue
        try:
            cout = _parse_datetime(cells.get("下班时间"))
            if cout is None:
                raise ValueError("empty")
        except ValueError:
            errors.append({"row": row_no, "column": "下班时间", "message": "下班时间格式不正确"})
            continue
        parsed.append(
            (
                row_no,
                {
                    "external_punch_id": ext_pid,
                    "external_emp_no": _text(cells.get("工号")) or None,
                    "staff_code": _text(cells.get("代号")) or None,
                    "ward_code": ward_code,
                    "punch_type": (_text(cells.get("打卡类型")) or "work").lower(),
                    "shift_code": _text(cells.get("班次代码")) or None,
                    "clock_in_at": cin,
                    "clock_out_at": cout,
                    "gate_device_id": _text(cells.get("设备编号")) or "excel_supplement",
                },
            )
        )
    return parsed, errors


def preview_excel_supplement(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    kind: SupplementKind,
    ward_id: uuid.UUID,
    content: bytes,
) -> dict[str, Any]:
    _require_supplement_access(principal, ward_id)
    ward_code = _load_ward_code(conn, principal.tenant_id, ward_id)
    cols = STAFF_COLUMNS if kind == "staff_change" else ATTENDANCE_COLUMNS
    raw_rows = _read_excel_rows(content, cols)

    if kind == "staff_change":
        parsed, parse_errors = _parse_staff_rows(raw_rows, ward_code)
        domain_errors: list[dict[str, Any]] = []
        preview_rows: list[dict[str, Any]] = []
        if parsed:
            row_no_map = {idx: rno for idx, (rno, _) in enumerate(parsed, start=1)}
            dry = sync_hr_master(
                conn,
                request,
                principal,
                delivery_id="preview",
                records=[rec for _, rec in parsed],
                dry_run=True,
                atomic=False,
                interface_kind="excel_temp_supplement",
                direction="manual_excel",
                forced_ward_id=ward_id,
                allow_ward_managers=True,
            )
            for err in dry.get("errors", []):
                domain_errors.append(
                    {
                        "row": row_no_map.get(int(err["row"]), int(err["row"])),
                        "column": "行校验",
                        "message": err["message"],
                    }
                )
            for r in dry.get("records", []):
                preview_rows.append(
                    {
                        "row": row_no_map.get(int(r["row_no"]), int(r["row_no"])),
                        "external_emp_no": r["external_emp_no"],
                        "action": r["action"],
                        "will_route_to_delta": False,
                        "reject_reason": r["reject_reason"],
                    }
                )
        all_errors = sorted(parse_errors + domain_errors, key=lambda e: int(e["row"]))
        return {
            "kind": kind,
            "ward_id": str(ward_id),
            "total_rows": len(raw_rows),
            "valid_rows": len(raw_rows) - len(all_errors),
            "error_rows": len(all_errors),
            "delta_routed_rows": 0,
            "can_commit": len(all_errors) == 0,
            "errors": all_errors,
            "preview_rows": preview_rows,
        }

    parsed, parse_errors = _parse_attendance_rows(raw_rows, ward_code)
    domain_errors = []
    preview_rows = []
    delta_rows = 0
    if parsed:
        row_no_map = {idx: rno for idx, (rno, _) in enumerate(parsed, start=1)}
        dry = ingest_attendance_punches(
            conn,
            request,
            principal,
            delivery_id="preview",
            punches=[rec for _, rec in parsed],
            dry_run=True,
            atomic=False,
            source_channel="excel_supplement",
            interface_kind="excel_temp_supplement",
            direction="manual_excel",
            forced_ward_id=ward_id,
            allow_ward_managers=True,
        )
        delta_rows = int(dry.get("delta_routed_records", 0))
        for err in dry.get("errors", []):
            domain_errors.append(
                {
                    "row": row_no_map.get(int(err["row"]), int(err["row"])),
                    "column": "行校验",
                    "message": err["message"],
                }
            )
        for r in dry.get("records", []):
            preview_rows.append(
                {
                    "row": row_no_map.get(int(r["row_no"]), int(r["row_no"])),
                    "external_punch_id": r["external_punch_id"],
                    "attributed_work_date": r["attributed_work_date"],
                    "settlement_month": r["settlement_month"],
                    "worked_minutes": r["worked_minutes"],
                    "will_route_to_delta": bool(r["will_route_to_delta"]),
                    "deduplicated": bool(r["deduplicated"]),
                    "reject_reason": r["reject_reason"],
                }
            )
    all_errors = sorted(parse_errors + domain_errors, key=lambda e: int(e["row"]))
    return {
        "kind": kind,
        "ward_id": str(ward_id),
        "total_rows": len(raw_rows),
        "valid_rows": len(raw_rows) - len(all_errors),
        "error_rows": len(all_errors),
        "delta_routed_rows": delta_rows,
        "can_commit": len(all_errors) == 0,
        "errors": all_errors,
        "preview_rows": preview_rows,
    }


def commit_excel_supplement(
    conn: Conn,
    request: Request,
    principal: Principal,
    *,
    kind: SupplementKind,
    ward_id: uuid.UUID,
    delivery_id: str,
    content: bytes,
) -> dict[str, Any]:
    require_pc_channel(request)
    _require_supplement_access(principal, ward_id)
    ward_code = _load_ward_code(conn, principal.tenant_id, ward_id)
    cols = STAFF_COLUMNS if kind == "staff_change" else ATTENDANCE_COLUMNS
    raw_rows = _read_excel_rows(content, cols)

    if kind == "staff_change":
        parsed, parse_errors = _parse_staff_rows(raw_rows, ward_code)
        if parse_errors:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                f"Excel 临时异动补录存在 {len(parse_errors)} 处解析错误，拒绝提交",
                errors=parse_errors,
            )
        return sync_hr_master(
            conn,
            request,
            principal,
            delivery_id=delivery_id,
            records=[rec for _, rec in parsed],
            dry_run=False,
            atomic=True,
            interface_kind="excel_temp_supplement",
            direction="manual_excel",
            forced_ward_id=ward_id,
            allow_ward_managers=True,
        )

    parsed, parse_errors = _parse_attendance_rows(raw_rows, ward_code)
    if parse_errors:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            f"Excel 临时考勤补录存在 {len(parse_errors)} 处解析错误，拒绝提交",
            errors=parse_errors,
        )
    return ingest_attendance_punches(
        conn,
        request,
        principal,
        delivery_id=delivery_id,
        punches=[rec for _, rec in parsed],
        dry_run=False,
        atomic=True,
        source_channel="excel_supplement",
        interface_kind="excel_temp_supplement",
        direction="manual_excel",
        forced_ward_id=ward_id,
        allow_ward_managers=True,
    )
