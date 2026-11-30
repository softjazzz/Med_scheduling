"""Ward configuration: loading staff and shift types, and their engine form."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from nsched_api.db import Conn
from nsched_api.errors import ApiError

STAFF_COLUMNS = (
    "id, code, employee_no, name, labels, pools, sites, employment_start, employment_end, "
    "target_minutes, long_absences, phone, job_title, mentor_qualified, version, archived_at"
)
SHIFT_COLUMNS = (
    "id, code, display_name, color, state, segments, summer_segments, winter_summer_schedule, "
    "paid_minutes, tags, site, counts_as_rest_day, counts_as_work_day, is_night, "
    "night_allowance_eligible, overtime_eligible, perf_eligible, perf_group, note, "
    "template_id, template_version, sort_order, version, archived_at"
)
NON_PERF_TAGS = frozenset({"off", "leave", "training", "public_holiday"})
NON_COVERAGE_LABELS = frozenset({"intern", "trainee", "实习生", "进修生"})
NON_INDEPENDENT_LABELS = NON_COVERAGE_LABELS | frozenset({"no_night"})
_MMDD_RE = re.compile(r"^(\d{2})-(\d{2})$")


def is_perf_forbidden(state: str, tags: Sequence[str]) -> bool:
    """Rest, leave, public holiday, and training shifts must never be performance-eligible."""
    return state in ("rest", "leave") or bool(set(tags) & NON_PERF_TAGS)


def validate_perf_eligibility(state: str, tags: Sequence[str], perf_eligible: bool) -> None:
    if is_perf_forbidden(state, tags) and perf_eligible:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "班种设置不符合要求",
            "休假、公休和外出培训不参与绩效",
            [{"path": "perf_eligible", "message": "休假、公休和外出培训必须设为不参与绩效"}],
        )


def _parse_mmdd(value: Any, path: str) -> tuple[int, int]:
    if not isinstance(value, str):
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "冬夏时段切换配置不合法",
            "请检查起止月日格式（MM-DD）",
            [{"path": path, "message": "必须为合法公历月日（MM-DD）"}],
        )
    match = _MMDD_RE.match(value)
    if match is None:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "冬夏时段切换配置不合法",
            "请检查起止月日格式（MM-DD）",
            [{"path": path, "message": "必须为合法公历月日（MM-DD）"}],
        )
    month, day = int(match.group(1)), int(match.group(2))
    try:
        date(2001, month, day)
    except ValueError as exc:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "冬夏时段切换配置不合法",
            "请检查起止月日格式（MM-DD）",
            [{"path": path, "message": f"非法公历日期 {value}"}],
        ) from exc
    return month, day


def validate_winter_summer_schedule(
    schedule: Mapping[str, Any] | None,
    summer_segments: Sequence[Any] | None,
) -> dict[str, Any] | None:
    if schedule is None:
        return None
    enabled = bool(schedule.get("enabled", False))
    start_raw = schedule.get("summer_start_mmdd")
    end_raw = schedule.get("summer_end_mmdd")
    out: dict[str, Any] = {"enabled": enabled}
    if enabled:
        _parse_mmdd(start_raw, "winter_summer_schedule.summer_start_mmdd")
        _parse_mmdd(end_raw, "winter_summer_schedule.summer_end_mmdd")
        out["summer_start_mmdd"] = str(start_raw)
        out["summer_end_mmdd"] = str(end_raw)
        if not summer_segments:
            raise ApiError(
                422,
                "VALIDATION_FAILED",
                "启用冬夏时段切换时必须配置夏季时段",
                "请先填写夏季时段后再开启冬夏切换",
                [{"path": "summer_segments", "message": "启用冬夏切换时夏季时段不能为空"}],
            )
    else:
        if start_raw is not None:
            _parse_mmdd(start_raw, "winter_summer_schedule.summer_start_mmdd")
            out["summer_start_mmdd"] = str(start_raw)
        if end_raw is not None:
            _parse_mmdd(end_raw, "winter_summer_schedule.summer_end_mmdd")
            out["summer_end_mmdd"] = str(end_raw)
    return out


def effective_shift_segments(row: Mapping[str, Any], on_date: date | None) -> list[dict[str, Any]]:
    """Resolve effective segments (winter/default vs summer) for a shift on ``on_date``."""
    ws = row.get("winter_summer_schedule")
    summer = row.get("summer_segments")
    if on_date is not None and isinstance(ws, Mapping) and ws.get("enabled") and summer:
        start_raw = ws.get("summer_start_mmdd")
        end_raw = ws.get("summer_end_mmdd")
        if isinstance(start_raw, str) and isinstance(end_raw, str):
            sm = _MMDD_RE.match(start_raw)
            em = _MMDD_RE.match(end_raw)
            if sm and em:
                start_md = (int(sm.group(1)), int(sm.group(2)))
                end_md = (int(em.group(1)), int(em.group(2)))
                cur_md = (on_date.month, on_date.day)
                in_summer = (
                    start_md <= cur_md <= end_md
                    if start_md <= end_md
                    else (cur_md >= start_md or cur_md <= end_md)
                )
                if in_summer:
                    return list(summer)
    return list(row.get("segments") or [])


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
    if set(row["labels"]) & NON_COVERAGE_LABELS:
        member["counts_for_coverage"] = False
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


def engine_shift(row: Mapping[str, Any], *, on_date: date | None = None) -> dict[str, Any]:
    tags = sorted(row["tags"])
    shift: dict[str, Any] = {
        "code": row["code"],
        "display_name": row["display_name"],
        "state": row["state"],
        "segments": effective_shift_segments(row, on_date),
        "paid_minutes": row["paid_minutes"],
        "tags": tags,
        "is_night": bool(row.get("is_night") or "night" in tags),
    }
    slot = _shift_slot(tags)
    if slot is not None:
        shift["slot"] = slot
    for field in ("site", "counts_as_rest_day", "counts_as_work_day"):
        if row.get(field) is not None:
            shift[field] = row[field]
    return shift
