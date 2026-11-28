"""Excel (.xlsx) formula-injection defense helpers (Codex Audit P2-04).

All business text strings written into exported workbooks are checked against leading
spreadsheet formula triggers (`=`, `+`, `-`, `@`, `\\t`, `\\r`, including after leading
whitespace). Dangerous text values are prefixed with a single quote (`'`) and explicitly
stored as string cells (`cell.data_type = "s"`) so Excel / LibreOffice / openpyxl never
interpret untrusted business text as formulas while numeric values remain native numbers.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from openpyxl.cell.cell import Cell
from openpyxl.worksheet.worksheet import Worksheet

FORMULA_LEADING_CHARS = ("=", "+", "-", "@", "\t", "\r")
FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@")


def sanitize_excel_text(value: str) -> str:
    """Escape text that could be interpreted as a spreadsheet formula."""
    if not value:
        return value
    if value[0] in FORMULA_LEADING_CHARS or value.lstrip(" \t\r\n").startswith(
        FORMULA_TRIGGER_CHARS
    ):
        return "'" + value
    return value


def write_safe_cell(cell: Cell, value: Any) -> Cell:
    """Write a single cell value, protecting strings against formula injection."""
    if isinstance(value, str):
        cell.value = sanitize_excel_text(value)
        cell.data_type = "s"
    else:
        cell.value = value
    return cell


def set_safe_cell(ws: Worksheet, coordinate: str, value: Any) -> Cell:
    """Write a safe value to ``ws[coordinate]`` and return the cell."""
    cell = ws[coordinate]
    assert isinstance(cell, Cell)
    return write_safe_cell(cell, value)


def append_safe_row(ws: Worksheet, values: Sequence[Any]) -> int:
    """Append a row to ``ws`` with formula-safe string cells (`data_type = 's'`)."""
    sanitized = [sanitize_excel_text(v) if isinstance(v, str) else v for v in values]
    ws.append(sanitized)
    row_idx = ws.max_row
    for col_idx, orig in enumerate(values, start=1):
        if isinstance(orig, str):
            ws.cell(row=row_idx, column=col_idx).data_type = "s"
    return row_idx
