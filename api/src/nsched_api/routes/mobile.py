"""Mobile H5 portal masked roster endpoint (S35 AC-07).

Excludes paid_minutes, salary/allowance fields for ALL roles, and enforces a strict
masked whitelist for nurses (no labels, job_title, employee_no, phone, locks, note,
hard_violations, or active_approval).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from nsched_api.auth import ReadScope, database
from nsched_api.db import Database
from nsched_api.domain.config import effective_shift_segments, load_shift_types, load_staff
from nsched_api.domain.preferences import effective_preference_deadline, is_preference_locked
from nsched_api.domain.rosters import (
    load_version,
    period_dates,
    segments_scheduled_minutes,
    version_assignments,
)
from nsched_api.routes.periods import load_period

router = APIRouter(tags=["mobile"])


@router.get("/mobile/wards/{ward_id}/periods/{period_id}/roster")
def get_mobile_roster(
    scope: ReadScope,
    period_id: uuid.UUID,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        period = load_period(conn, scope.ward_id, period_id)
        period_summary = {
            "id": str(period["id"]),
            "start_date": period["start_date"].isoformat(),
            "end_date": period["end_date"].isoformat(),
            "effective_preference_deadline_at": effective_preference_deadline(period).isoformat(),
            "preference_locked": is_preference_locked(period),
        }

        if scope.principal.is_nurse:
            pub_ver = period.get("published_version")
            if pub_ver is None:
                return {
                    "published": False,
                    "period": period_summary,
                    "my_shifts": [],
                    "ward_roster": [],
                }
            target_ver = int(pub_ver)
        else:
            target_ver = int(period.get("roster_version") or period.get("published_version") or 0)
            if target_ver < 1:
                return {
                    "published": False,
                    "version": 0,
                    "published_version": period.get("published_version"),
                    "period": period_summary,
                    "can_publish_on_mobile": False,
                    "ward_roster": [],
                }

        row = load_version(conn, period_id, target_ver)
        dates = period_dates(period["start_date"], period["end_date"])
        staff_rows = load_staff(conn, scope.ward_id, include_archived=True)
        staff_by_code = {s["code"]: s for s in staff_rows}
        shift_rows = load_shift_types(conn, scope.ward_id, include_archived=True)
        shift_by_code = {s["code"]: s for s in shift_rows}
        assignments = version_assignments(row, dates, scope.ward_id, shift_by_code)

        my_staff_code: str | None = None
        if scope.principal.staff_id is not None:
            for s in staff_rows:
                if s["id"] == scope.principal.staff_id:
                    my_staff_code = str(s["code"])
                    break

        ward_roster: list[dict[str, Any]] = []
        my_shifts: list[dict[str, Any]] = []
        for item in assignments:
            scode = str(item["staff"])
            sh_code = str(item["shift_code"])
            st = staff_by_code.get(scode)
            sh = shift_by_code.get(sh_code)
            segs = item.get("segments")
            if not segs and sh is not None:
                segs = effective_shift_segments(sh, period["start_date"])
            entry = {
                "staff_code": scode,
                "staff_name": str(st["name"]) if st is not None else scode,
                "date": str(item["date"]),
                "shift_code": sh_code,
                "shift_name": str(sh["display_name"]) if sh is not None else sh_code,
                "slot": str(item.get("slot") or "primary"),
                "scheduled_minutes": segments_scheduled_minutes(segs or ()),
            }
            ward_roster.append(entry)
            if my_staff_code is not None and scode == my_staff_code:
                my_shifts.append(entry)

    if scope.principal.is_nurse:
        return {
            "published": True,
            "period": period_summary,
            "my_shifts": my_shifts,
            "ward_roster": ward_roster,
        }
    return {
        "published": period.get("published_version") is not None,
        "version": target_ver,
        "published_version": period.get("published_version"),
        "period": period_summary,
        "can_publish_on_mobile": False,
        "ward_roster": ward_roster,
    }
