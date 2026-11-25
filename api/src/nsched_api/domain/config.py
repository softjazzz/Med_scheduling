"""Ward configuration: loading staff and shift types, and their engine form."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from nsched_api.db import Conn

STAFF_COLUMNS = (
    "id, code, employee_no, name, labels, pools, sites, employment_start, employment_end, "
    "target_minutes, long_absences, phone, job_title, mentor_qualified, version, archived_at"
)
SHIFT_COLUMNS = (
    "id, code, display_name, color, state, segments, paid_minutes, tags, site, "
    "counts_as_rest_day, counts_as_work_day, sort_order, version, archived_at"
)


def load_staff(conn: Conn, ward_id: uuid.UUID, include_archived: bool = False) -> list[dict]:
    where = "" if include_archived else " AND archived_at IS NULL"
    return conn.execute(
        f"SELECT {STAFF_COLUMNS} FROM staff WHERE ward_id = %s{where} ORDER BY code",
        (ward_id,),
    ).fetchall()


def load_shift_types(conn: Conn, ward_id: uuid.UUID, include_archived: bool = False) -> list[dict]:
    where = "" if include_archived else " AND archived_at IS NULL"
    return conn.execute(
        f"SELECT {SHIFT_COLUMNS} FROM shift_type WHERE ward_id = %s{where} "
        "ORDER BY sort_order, code",
        (ward_id,),
    ).fetchall()


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def engine_staff(row: dict) -> dict[str, Any]:
    """Engine ``Staff``: code only, never the name or employee number."""
    member: dict[str, Any] = {
        "id": row["code"],
        "labels": sorted(row["labels"]),
        "pools": sorted(row["pools"]),
        "long_absences": [{"start": a["start"], "end": a["end"]} for a in row["long_absences"]],
    }
    if row["employment_start"]:
        member["employment_start"] = _iso(row["employment_start"])
    if row["employment_end"]:
        member["employment_end"] = _iso(row["employment_end"])
    if row["target_minutes"] is not None:
        member["params"] = {"target_minutes": row["target_minutes"]}
    return member


def _shift_slot(tags: list[str] | tuple[str, ...] | set[str]) -> str | None:
    """Map conventional Route-A shift tags to engine ``ShiftType.slot`` (S28-Q4)."""
    tag_set = set(tags)
    if "standby" in tag_set:
        return "standby"
    if "oncall_tier2" in tag_set or "tier2" in tag_set:
        return "oncall_tier2"
    if "oncall_tier3" in tag_set or "tier3" in tag_set:
        return "oncall_tier3"
    return None


def engine_shift(row: dict) -> dict[str, Any]:
    shift: dict[str, Any] = {
        "code": row["code"],
        "display_name": row["display_name"],
        "state": row["state"],
        "segments": row["segments"],
        "paid_minutes": row["paid_minutes"],
        "tags": sorted(row["tags"]),
    }
    slot = _shift_slot(row["tags"])
    if slot is not None:
        shift["slot"] = slot
    for field in ("site", "counts_as_rest_day", "counts_as_work_day"):
        if row[field] is not None:
            shift[field] = row[field]
    return shift
