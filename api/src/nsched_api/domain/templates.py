"""Ward templates (PRD F2; S03-Q8, AC-25, AC-26).

Each template is a starting point: shift types plus a default rule set grouped
the way PRD F2 groups rules. Head counts and limits are assumptions sized for a
ward of about 30 nurses; the head nurse adjusts them.
"""

from __future__ import annotations

from typing import Any

ROTATING = {"pools_any": ["rotating"]}
SENIOR = {"labels_any": ["N3", "N4"]}


def _work(code: str, name: str, color: str, tag: str, *segments: tuple[str, str], paid: int = 480):
    return {
        "code": code,
        "display_name": name,
        "color": color,
        "state": "work",
        "segments": [{"start": s, "end": e} for s, e in segments],
        "paid_minutes": paid,
        "tags": [tag],
    }


POST_NIGHT = {
    "code": "夜下",
    "display_name": "夜下",
    "color": "#bfbfbf",
    "state": "rest",
    "tags": ["post_night"],
    "counts_as_rest_day": False,
}
OFF = {"code": "休", "display_name": "休息", "color": "#e8e8e8", "state": "rest", "tags": ["off"]}


def _rule(rule_id: str, template: str, label: str, params: dict, **extra: Any) -> dict[str, Any]:
    meta = {"source_level": extra.pop("source_level", "ward"), "origin": "template"}
    if "reason" in extra:
        meta["reason"] = extra.pop("reason")
    return {
        "rule": {"id": rule_id, "template": template, "business_label": label, "params": params}
        | extra,
        "meta": meta,
    }


def _coverage(slug: str, code: str, name: str, minimum: int, **params: Any) -> dict[str, Any]:
    """``slug``: ASCII part of the rule id (shift codes may be Chinese)."""
    return _rule(
        f"cov-{slug}",
        "T02",
        f"{name}至少 {minimum} 人",
        {"shifts": {"codes": [code]}, "min": minimum, **params},
    )


def _senior(slug: str, code: str, name: str, minimum: int) -> dict[str, Any]:
    return _rule(
        f"cov-{slug}-senior",
        "T02",
        f"{name}至少 {minimum} 名 N3 及以上",
        {"staff": SENIOR, "shifts": {"codes": [code]}, "min": minimum},
    )


def _night_rules(night: str, others: list[str]) -> list[dict[str, Any]]:
    return [
        _rule(
            "night-sequence",
            "T05",
            f"{night}后夜下，再休息",
            {
                "kind": "sequence",
                "steps": [{"codes": [night]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
            },
        ),
        _rule(
            "post-night-only-after-night",
            "T05",
            "夜下只能排在夜班之后",
            {
                "kind": "forbid",
                "from_shifts": {"codes": [*others, "夜下", "休"]},
                "to_shifts": {"codes": ["夜下"]},
            },
        ),
        _rule(
            "night-max-month",
            "T06",
            "每月夜班不超过 8 个",
            {"shifts": {"codes": [night]}, "window": "month", "max": 8},
        ),
    ]


def _rest_rules(max_consecutive: int) -> list[dict[str, Any]]:
    return [
        _rule(
            "min-rest-11h",
            "T05",
            "两个班之间至少休息 11 小时",
            {"kind": "min_rest", "min_rest_hours": 11},
            source_level="national",
        ),
        _rule(
            "max-consecutive-work",
            "T06",
            f"最多连续上班 {max_consecutive} 天",
            {
                "basis": "work_days",
                "window": "rolling",
                "window_days": max_consecutive + 1,
                "max": max_consecutive,
            },
        ),
        _rule(
            "weekly-rest",
            "T06",
            "每周至少休息 2 天",
            {"basis": "rest_days", "window": "week", "min": 2},
            source_level="national",
        ),
    ]


def _fairness(night: str) -> list[dict[str, Any]]:
    return [
        _rule(
            "fair-nights",
            "T10",
            "夜班次数尽量均衡",
            {"staff": ROTATING, "shifts": {"codes": [night]}, "max_spread": 1},
            priority="high",
            weight=60,
        ),
        _rule(
            "fair-weekends",
            "T10",
            "周末上班次数尽量均衡",
            {
                "staff": ROTATING,
                "shifts": {"states": ["work"]},
                "dates": {"weekdays": [5, 6]},
                "max_spread": 1,
            },
            priority="high",
            weight=60,
        ),
        _rule(
            "hours",
            "T09",
            "工时接近每月 160 小时",
            {"staff": ROTATING, "target_minutes": 160 * 60, "tolerance_minutes": 16 * 60},
            priority="high",
        ),
    ]


def _apn() -> dict[str, Any]:
    shifts = [
        _work("A", "白班", "#4096ff", "day", ("08:00", "16:00")),
        _work("P", "小夜班", "#fa8c16", "evening", ("16:00", "00:00")),
        _work("N", "大夜班", "#722ed1", "night", ("00:00", "08:00")),
        POST_NIGHT,
        OFF,
    ]
    rules = [
        _coverage("A", "A", "白班", 4),
        _coverage("P", "P", "小夜班", 3),
        _coverage("N", "N", "大夜班", 3),
        _senior("N", "N", "大夜班", 1),
        *_night_rules("N", ["A", "P"]),
        *_rest_rules(5),
        *_fairness("N"),
    ]
    return {"shift_types": shifts, "rules": rules}


def _long_day_night() -> dict[str, Any]:
    shifts = [
        _work("白", "长白班", "#4096ff", "day", ("08:00", "20:00"), paid=720),
        _work("夜", "夜班", "#722ed1", "night", ("20:00", "08:00"), paid=720),
        POST_NIGHT,
        OFF,
    ]
    rules = [
        _coverage("day", "白", "长白班", 5),
        _coverage("night", "夜", "夜班", 3),
        _senior("night", "夜", "夜班", 1),
        *_night_rules("夜", ["白"]),
        *_rest_rules(3),
        *_fairness("夜"),
    ]
    return {"shift_types": shifts, "rules": rules}


def _apcn() -> dict[str, Any]:
    shifts = [
        _work("A", "白班", "#4096ff", "day", ("08:00", "16:00")),
        _work("卡", "卡班", "#13c2c2", "day", ("10:00", "18:00")),
        _work("P", "小夜班", "#fa8c16", "evening", ("16:00", "00:00")),
        _work("N", "大夜班", "#722ed1", "night", ("00:00", "08:00")),
        POST_NIGHT,
        OFF,
    ]
    rules = [
        _coverage("A", "A", "白班", 4),
        _coverage("bridge", "卡", "工作日卡班", 1, dates={"weekdays": [0, 1, 2, 3, 4]}),
        _coverage("P", "P", "小夜班", 3),
        _coverage("N", "N", "大夜班", 3),
        _senior("N", "N", "大夜班", 1),
        *_night_rules("N", ["A", "卡", "P"]),
        *_rest_rules(5),
        *_fairness("N"),
    ]
    return {"shift_types": shifts, "rules": rules}


def _icu() -> dict[str, Any]:
    shifts = [
        _work("A", "白班", "#4096ff", "day", ("08:00", "16:00")),
        _work("P", "小夜班", "#fa8c16", "evening", ("16:00", "00:00")),
        _work("N", "大夜班", "#722ed1", "night", ("00:00", "08:00")),
        POST_NIGHT,
        OFF,
    ]
    rules = [
        _coverage("A", "A", "白班", 5),
        _coverage("P", "P", "小夜班", 4),
        _coverage("N", "N", "大夜班", 4),
        _senior("A", "A", "白班", 2),
        _senior("P", "P", "小夜班", 1),
        _senior("N", "N", "大夜班", 1),
        _rule(
            "mentor-new-staff",
            "T08",
            "N0 新人上班时同班须有 N3 及以上带教",
            {
                "staff_a": {"labels_any": ["N0"]},
                "staff_b": SENIOR,
                "shifts": {"states": ["work"]},
                "mode": "mentor",
            },
            reason="新人独立上岗前须有高年资护士带教（科室要求）",
        ),
        *_night_rules("N", ["A", "P"]),
        *_rest_rules(5),
        *_fairness("N"),
    ]
    return {"shift_types": shifts, "rules": rules}


TEMPLATES: dict[str, dict[str, Any]] = {
    "apn": {"name": "APN 三班", "description": "白班、小夜班、大夜班，夜班后夜下再休", **_apn()},
    "long_day_night": {
        "name": "长白/夜两班",
        "description": "12 小时长白班和夜班",
        **_long_day_night(),
    },
    "apcn": {
        "name": "AP卡N",
        "description": "三班加工作日卡班，用于高峰时段",
        **_apcn(),
    },
    "icu": {
        "name": "ICU",
        "description": "三班，人数和高年资要求更高，新人须有带教",
        **_icu(),
    },
}
