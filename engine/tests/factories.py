"""Builders for small, valid problem payloads used across tests.

Payloads are plain dicts (the engine's external input format), so tests can
mutate them to construct invalid inputs.
"""

from __future__ import annotations

import copy
from datetime import date, timedelta
from typing import Any


def apn_shift_types() -> list[dict[str, Any]]:
    """APN three-shift ward: A (day), P (evening), N (night), post-night rest, off."""
    return [
        {
            "code": "A",
            "display_name": "白班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
        {
            "code": "P",
            "display_name": "小夜班",
            "state": "work",
            "segments": [{"start": "16:00", "end": "00:00"}],
            "paid_minutes": 480,
            "tags": ["evening"],
        },
        {
            "code": "N",
            "display_name": "大夜班",
            "state": "work",
            "segments": [{"start": "00:00", "end": "08:00"}],
            "paid_minutes": 480,
            "tags": ["night"],
        },
        {
            "code": "夜下",
            "display_name": "夜下",
            "state": "rest",
            "tags": ["post_night"],
            "counts_as_rest_day": False,
        },
        {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]},
    ]


def staff(n: int = 6) -> list[dict[str, Any]]:
    levels = ["N1", "N2", "N3", "N4"]
    return [
        {
            "id": f"S{i:02d}",
            "labels": [levels[(i - 1) % len(levels)]],
            "pools": ["rotating"],
        }
        for i in range(1, n + 1)
    ]


def base_problem(**overrides: Any) -> dict[str, Any]:
    """A one-week APN problem (Mon 2026-11-02 .. Sun 2026-11-08) with one coverage rule."""
    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-11-02", "end": "2026-11-08"},
        "shift_types": apn_shift_types(),
        "staff": staff(),
        "rules": [
            {
                "id": "cov-A",
                "template": "T02",
                "business_label": "每天白班至少 1 人",
                "params": {"shifts": {"codes": ["A"]}, "min": 1},
            }
        ],
        "fixed": [],
    }
    payload.update(overrides)
    return copy.deepcopy(payload)


def rule(rule_id: str, template: str, params: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "id": rule_id,
        "template": template,
        "business_label": rule_id,
        "params": params,
        **extra,
    }


def validated(payload: dict[str, Any]) -> Any:
    """Parse a payload and fail loudly if it is invalid."""
    from nsched_engine.problem import parse_problem

    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    return parsed.problem


def roster(start: str, rows: dict[str, str]) -> dict[tuple[str, date], str]:
    """Build a roster from space-separated shift codes per staff, starting at ``start``."""
    first = date.fromisoformat(start)
    cells: dict[tuple[str, date], str] = {}
    for staff_id, row in rows.items():
        for offset, code in enumerate(row.split()):
            cells[(staff_id, first + timedelta(days=offset))] = code
    return cells
