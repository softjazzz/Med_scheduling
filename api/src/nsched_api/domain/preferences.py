"""Nurse preference deadline (Thursday 24:00 Asia/Shanghai) and 5-wish cap (S35 AC-01)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from nsched_api.db import Conn
from nsched_api.errors import ApiError

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_NURSE_WISHES_PER_PERIOD = 5


def effective_preference_deadline(period: Mapping[str, Any]) -> datetime:
    """Resolve preference lock timestamp in Asia/Shanghai.

    Defaults to previous week's Thursday 24:00:00 Asia/Shanghai
    (i.e. previous Friday 00:00:00 Asia/Shanghai) relative to the Monday of ``start_date``.
    """
    override = period.get("preference_deadline_at")
    if override is not None:
        return override.astimezone(SHANGHAI)
    start: date = period["start_date"]
    monday = start - timedelta(days=start.weekday())
    return datetime.combine(monday - timedelta(days=3), time(0, 0), tzinfo=SHANGHAI)


def is_preference_locked(period: Mapping[str, Any], now: datetime | None = None) -> bool:
    current = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    return current >= effective_preference_deadline(period)


def assert_preference_open(period: Mapping[str, Any], now: datetime | None = None) -> None:
    deadline = effective_preference_deadline(period)
    current = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    if current >= deadline:
        raise ApiError(
            409,
            "PREFERENCE_DEADLINE_PASSED",
            "排班意愿提交已截止",
            f"本周期意愿截止时间为 {deadline.isoformat()}，截止后不可提交或撤回",
            deadline_at=deadline.isoformat(),
        )


def lock_and_check_wish_quota(conn: Conn, period_id: uuid.UUID, staff_id: uuid.UUID) -> int:
    """Serialize concurrent wish inserts for (period_id, staff_id) and enforce the 5-wish cap."""
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"wish:{period_id}:{staff_id}",),
    )
    row = conn.execute(
        "SELECT count(*) AS n FROM period_request "
        "WHERE period_id = %s AND staff_id = %s AND kind = 'wish' AND withdrawn_at IS NULL",
        (period_id, staff_id),
    ).fetchone()
    assert row is not None
    count = int(row["n"])
    if count >= MAX_NURSE_WISHES_PER_PERIOD:
        raise ApiError(
            422,
            "PREFERENCE_LIMIT_EXCEEDED",
            f"单周期每人最多提交 {MAX_NURSE_WISHES_PER_PERIOD} 条有效意愿",
            "请先撤回已有意愿后再提交新意愿",
            limit=MAX_NURSE_WISHES_PER_PERIOD,
            current_count=count,
        )
    return count
