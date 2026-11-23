"""Pregnancy and lactation restriction lifecycle & real-time state projection (S27 AC-07, AC-08)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from nsched_api.db import Conn

DEFAULT_TIMEZONE = "Asia/Shanghai"

PREGNANCY_COLUMNS = (
    "id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
    "terminated_at, terminated_by, termination_note, recorded_by, version, created_at"
)

PREGNANCY_RESTRICTIONS: dict[str, bool] = {
    "forbid_night": True,
    "forbid_oncall_tier2": True,
    "forbid_high_risk": True,
    "enforce_daily_hours_cap": True,
    "prefer_day": True,
}


def ward_today(conn: Conn, ward_id: uuid.UUID) -> date:
    row = conn.execute("SELECT timezone FROM ward WHERE id = %s", (ward_id,)).fetchone()
    tz_name = str(row["timezone"]) if row and row.get("timezone") else DEFAULT_TIMEZONE
    return datetime.now(ZoneInfo(tz_name)).date()


def effective_state(row: Mapping[str, Any], today: date) -> str:
    """Derive current restriction state from persisted dates and termination timestamp."""
    if row["terminated_at"] is not None:
        return "terminated"
    if today > row["end_date"]:
        return "expired"
    if today < row["start_date"]:
        return "scheduled"
    return "active"


def pregnancy_out(row: Mapping[str, Any], today: date) -> dict[str, Any]:
    state = effective_state(row, today)
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "staff_id": str(row["staff_id"]),
        "status_type": row["status_type"],
        "start_date": row["start_date"].isoformat(),
        "end_date": row["end_date"].isoformat(),
        "effective_state": state,
        "active": state == "active",
        "restrictions": dict(PREGNANCY_RESTRICTIONS),
        "version": row["version"],
        "created_at": row["created_at"].isoformat(),
        "terminated_at": row["terminated_at"].isoformat() if row["terminated_at"] else None,
        "termination_note": row["termination_note"],
    }


def pregnancy_summary(rows: Sequence[Mapping[str, Any]], today: date) -> dict[str, Any] | None:
    """Return the active pregnancy/lactation summary for staff profile views, or None."""
    for row in rows:
        if effective_state(row, today) == "active":
            return {
                "id": str(row["id"]),
                "status_type": row["status_type"],
                "start_date": row["start_date"].isoformat(),
                "end_date": row["end_date"].isoformat(),
                "effective_state": "active",
                "active": True,
                "restrictions": dict(PREGNANCY_RESTRICTIONS),
            }
    return None


def active_summaries_by_staff(conn: Conn, ward_id: uuid.UUID) -> dict[uuid.UUID, dict[str, Any]]:
    """Load active pregnancy/lactation summaries for all RLS-visible staff in a ward."""
    today = ward_today(conn, ward_id)
    rows = conn.execute(
        f"SELECT {PREGNANCY_COLUMNS} FROM staff_pregnancy_lactation "
        "WHERE ward_id = %s AND terminated_at IS NULL "
        "ORDER BY start_date DESC, created_at DESC",
        (ward_id,),
    ).fetchall()
    grouped: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["staff_id"], []).append(row)
    summaries: dict[uuid.UUID, dict[str, Any]] = {}
    for sid, staff_rows in grouped.items():
        summary = pregnancy_summary(staff_rows, today)
        if summary is not None:
            summaries[sid] = summary
    return summaries


def load_staff_pregnancy(
    conn: Conn, ward_id: uuid.UUID, staff_id: uuid.UUID
) -> tuple[list[dict[str, Any]], date]:
    today = ward_today(conn, ward_id)
    rows = conn.execute(
        f"SELECT {PREGNANCY_COLUMNS} FROM staff_pregnancy_lactation "
        "WHERE ward_id = %s AND staff_id = %s "
        "ORDER BY start_date DESC, created_at DESC",
        (ward_id, staff_id),
    ).fetchall()
    return rows, today


def load_self_restrictions(conn: Conn, staff_id: uuid.UUID) -> list[dict[str, Any]]:
    """Load the caller's own pregnancy/lactation rows across wards via self-staff RLS."""
    rows = conn.execute(
        """
        SELECT p.id, p.tenant_id, p.ward_id, p.staff_id, p.status_type, p.start_date,
               p.end_date, p.terminated_at, p.terminated_by, p.termination_note,
               p.recorded_by, p.version, p.created_at,
               w.timezone AS ward_timezone
        FROM staff_pregnancy_lactation p
        LEFT JOIN ward w ON w.id = p.ward_id
        WHERE p.staff_id = %s
        ORDER BY p.start_date DESC, p.created_at DESC
        """,
        (staff_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        tz_name = str(row["ward_timezone"]) if row.get("ward_timezone") else DEFAULT_TIMEZONE
        today = datetime.now(ZoneInfo(tz_name)).date()
        out.append(pregnancy_out(row, today))
    return out
