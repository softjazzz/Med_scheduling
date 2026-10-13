"""Roster versions: immutable cell grids per period (S07 AC-12, AC-15, AC-16).

Cells are stored as ``{staff_code: [shift_code per day]}`` from the period start.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from nsched_api.db import Conn
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

Roster = dict[tuple[str, date], str]
Cells = dict[str, list[str]]

VERSION_COLUMNS = (
    "id, period_id, version, source, parent_version, cells, cell_sources, locks, input_id, "
    "job_id, rule_set_version, config_version, requests_version, hard_violations, publishable, "
    "note, created_at, change_authorization"
)


def period_dates(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def roster_to_cells(roster: Mapping[tuple[str, date], str], dates: list[date]) -> Cells:
    codes = sorted({s for s, _d in roster})
    return {s: [roster.get((s, d), "") for d in dates] for s in codes}


def cells_to_roster(cells: Mapping[str, list[str]], start: date) -> Roster:
    return {
        (s, start + timedelta(days=i)): code
        for s, row in cells.items()
        for i, code in enumerate(row)
        if code
    }


def load_head_cells(conn: Conn, period_id: uuid.UUID, version: int) -> Cells:
    row = conn.execute(
        "SELECT cells FROM roster_version WHERE period_id = %s AND version = %s",
        (period_id, version),
    ).fetchone()
    return row["cells"] if row else {}


def load_version(conn: Conn, period_id: uuid.UUID, version: int) -> dict[str, Any]:
    row = conn.execute(
        f"SELECT {VERSION_COLUMNS} FROM roster_version WHERE period_id = %s AND version = %s",
        (period_id, version),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ROSTER_VERSION_NOT_FOUND", "没有这个班表版本")
    return row


def insert_version(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
    source: str,
    cells: Cells,
    input_row: Mapping[str, Any],
    hard_violations: int,
    job_id: uuid.UUID | None = None,
    parent_version: int | None = None,
    cell_sources: Mapping[str, Any] | None = None,
    locks: list[Any] | None = None,
    created_by: uuid.UUID | None = None,
    note: str | None = None,
    change_authorization: Mapping[str, Any] | None = None,
) -> int:
    """Append the next version of the period (the period row must be locked)."""
    row = conn.execute(
        "SELECT coalesce(max(version), 0) + 1 AS next FROM roster_version WHERE period_id = %s",
        (period_id,),
    ).fetchone()
    assert row is not None
    version = row["next"]
    conn.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, parent_version, cells,
             cell_sources, locks, input_id, job_id, rule_set_version, config_version,
             requests_version, hard_violations, publishable, note, created_by,
             change_authorization)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uuid7(),
            tenant_id,
            ward_id,
            period_id,
            version,
            source,
            parent_version,
            Jsonb(cells),
            Jsonb(dict(cell_sources or {})),
            Jsonb(list(locks or [])),
            input_row["id"],
            job_id,
            input_row["rule_set_version"],
            input_row["config_version"],
            input_row["requests_version"],
            hard_violations,
            hard_violations == 0,
            note,
            created_by,
            Jsonb(dict(change_authorization)) if change_authorization is not None else None,
        ),
    )
    return version


def move_head(conn: Conn, period_id: uuid.UUID, expected: int, version: int) -> bool:
    """CAS on the period's current roster pointer."""
    moved = conn.execute(
        "UPDATE schedule_period SET roster_version = %s WHERE id = %s AND roster_version = %s "
        "RETURNING id",
        (version, period_id, expected),
    ).fetchone()
    return moved is not None


def is_stale(version: Mapping[str, Any], ward: Mapping[str, Any], period: Mapping[str, Any]):
    """The rules, configuration or requests changed after this version was made."""
    return (
        version["rule_set_version"] != ward["rule_set_version"]
        or version["config_version"] != ward["config_version"]
        or version["requests_version"] != period["requests_version"]
    )
