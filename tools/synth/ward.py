"""Synthetic ward generator (S01 plan section 4; architecture section 6).

Produces deterministic, fully synthetic problem payloads. No real names: staff
are identified by codes only. The rule mix combines rule cards R1 (APN +
post-night + weekly rest), R5 (fixed admin pool) and R6 (long absence +
mid-period hire), with coverage scaled to the ward size.

Usage (from the repo root):
    uv run --project engine python tools/synth/ward.py --staff 100 --days 31 > ward.json
"""

from __future__ import annotations

import argparse
import json
import math
import random
from datetime import date, timedelta
from typing import Any

LEVEL_SHARES = [("N1", 0.35), ("N2", 0.35), ("N3", 0.20), ("N4", 0.10)]


def shift_types() -> list[dict[str, Any]]:
    def work(code: str, name: str, start: str, end: str, tag: str) -> dict[str, Any]:
        return {
            "code": code,
            "display_name": name,
            "state": "work",
            "paid_minutes": 480,
            "tags": [tag],
            "segments": [{"start": start, "end": end}],
        }

    return [
        work("A", "白班", "08:00", "16:00", "day"),
        work("P", "小夜班", "16:00", "00:00", "evening"),
        work("N", "大夜班", "00:00", "08:00", "night"),
        work("办", "办公班", "08:00", "17:00", "admin"),
        {
            "code": "夜下",
            "display_name": "夜下",
            "state": "rest",
            "tags": ["post_night"],
            "counts_as_rest_day": False,
        },
        {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]},
    ]


def _levels(n: int, rng: random.Random) -> list[str]:
    levels: list[str] = []
    for label, share in LEVEL_SHARES:
        levels += [label] * round(n * share)
    levels = (levels + ["N2"] * n)[:n]
    rng.shuffle(levels)
    return levels


def ward(n_staff: int, days: int, start: date, seed: int = 0, soft: bool = False) -> dict[str, Any]:
    rng = random.Random(seed)
    end = start + timedelta(days=days - 1)
    levels = _levels(n_staff, rng)
    staff: list[dict[str, Any]] = []
    for i in range(n_staff):
        sid = f"S{i + 1:03d}"
        pool = "fixed_admin" if i < 2 else "rotating"
        member: dict[str, Any] = {"id": sid, "labels": [levels[i]], "pools": [pool]}
        staff.append(member)
    rotating = [m for m in staff if m["pools"] == ["rotating"]]
    # R6: roughly one long absence and one mid-period hire per 25 staff.
    picks = rng.sample(rotating, k=max(2, 2 * (n_staff // 25)))
    half = len(picks) // 2
    for member in picks[:half]:
        member["long_absences"] = [
            {
                "start": (start - timedelta(days=30)).isoformat(),
                "end": (start + timedelta(days=90)).isoformat(),
            }
        ]
    for member in picks[half:]:
        member["employment_start"] = (start + timedelta(days=rng.randint(5, days - 5))).isoformat()

    r = len(rotating)
    a, p, n = math.floor(0.28 * r), math.floor(0.11 * r), math.floor(0.11 * r)
    senior = max(1, n // 3)
    rules = [
        # R1
        {
            "id": "cov-A",
            "template": "T02",
            "business_label": f"白班至少 {a} 人",
            "params": {"shifts": {"codes": ["A"]}, "min": a},
        },
        {
            "id": "cov-P",
            "template": "T02",
            "business_label": f"小夜班 {p} 人",
            "params": {"shifts": {"codes": ["P"]}, "min": p, "max": p},
        },
        {
            "id": "cov-N",
            "template": "T02",
            "business_label": f"大夜班 {n} 人",
            "params": {"shifts": {"codes": ["N"]}, "min": n, "max": n},
        },
        {
            "id": "cov-N-senior",
            "template": "T02",
            "business_label": "大夜班 N3 及以上",
            "params": {
                "staff": {"labels_any": ["N3", "N4"]},
                "shifts": {"codes": ["N"]},
                "min": senior,
            },
        },
        {
            "id": "n-seq",
            "template": "T05",
            "business_label": "大夜后夜下再休息",
            "params": {
                "kind": "sequence",
                "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
            },
        },
        {
            "id": "post-night-only-after-N",
            "template": "T05",
            "business_label": "夜下只在大夜后",
            "params": {
                "kind": "forbid",
                "from_shifts": {"codes": ["A", "P", "办", "夜下", "休"]},
                "to_shifts": {"codes": ["夜下"]},
            },
        },
        {
            "id": "rest-11h",
            "template": "T05",
            "business_label": "两班间隔至少 11 小时",
            "params": {"kind": "min_rest", "min_rest_hours": 11},
        },
        {
            "id": "max-5-work",
            "template": "T06",
            "business_label": "最多连续上 5 天",
            "params": {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5},
        },
        {
            "id": "min-2-off",
            "template": "T06",
            "business_label": "每周至少休 2 天",
            "params": {"basis": "rest_days", "window": "week", "min": 2},
        },
        # R5
        {
            "id": "admin-only",
            "template": "T03",
            "business_label": "行政人员只上办公班",
            "params": {
                "staff": {"pools_any": ["fixed_admin"]},
                "shifts": {"codes": ["办"]},
                "mode": "only",
            },
        },
        {
            "id": "rotating-no-admin",
            "template": "T03",
            "business_label": "轮转人员不上办公班",
            "params": {"staff": {"pools_any": ["rotating"]}, "shifts": {"codes": ["办"]}},
        },
        {
            "id": "cov-admin-weekday",
            "template": "T02",
            "business_label": "工作日办公班",
            "params": {
                "shifts": {"codes": ["办"]},
                "min": 1,
                "dates": {"weekdays": [0, 1, 2, 3, 4]},
            },
        },
        {
            "id": "no-admin-weekend",
            "template": "T02",
            "business_label": "周末无办公班",
            "params": {"shifts": {"codes": ["办"]}, "max": 0, "dates": {"weekdays": [5, 6]}},
        },
    ]
    if soft:
        rules += soft_rules(staff, days, rng, per_day=a + p + n)
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start.isoformat(), "end": end.isoformat()},
        "shift_types": shift_types(),
        "staff": staff,
        "rules": rules,
        "fixed": [],
    }


def soft_rules(
    staff: list[dict[str, Any]], days: int, rng: random.Random, per_day: int
) -> list[dict[str, Any]]:
    """S02 soft mix: night and weekend fairness, workload, two wishes per person.

    Fairness counts shifts while workload counts minutes; both sit in the high
    tier, so fairness gets weight 60 (one shift of spread ~ one hour of workload
    deviation), see constraint model 4.2.
    """
    rotating = {"pools_any": ["rotating"]}
    n_rotating = sum(1 for m in staff if m["pools"] == ["rotating"])
    expected_shifts = round(per_day * days / n_rotating)
    rules: list[dict[str, Any]] = [
        {
            "id": "fair-nights",
            "template": "T10",
            "priority": "high",
            "weight": 60,
            "business_label": "夜班次数尽量均衡",
            "params": {"staff": rotating, "shifts": {"codes": ["N"]}},
        },
        {
            "id": "fair-weekends",
            "template": "T10",
            "priority": "high",
            "weight": 60,
            "business_label": "周末上班尽量均衡",
            "params": {
                "staff": rotating,
                "shifts": {"states": ["work"]},
                "dates": {"weekdays": [5, 6]},
                "max_spread": 1,
            },
        },
        {
            "id": "hours",
            "template": "T09",
            "priority": "high",
            "business_label": "工时接近目标",
            "params": {
                "staff": rotating,
                "target_minutes": 480 * expected_shifts,
                "tolerance_minutes": 480,
            },
        },
    ]
    for member in staff:
        if member["pools"] != ["rotating"]:
            continue
        for k in range(2):
            day = rng.randint(0, days - 1)
            rules.append(
                {
                    "id": f"wish-{member['id']}-{k}",
                    "template": "T11",
                    "priority": "normal",
                    "business_label": "个人意愿",
                    "params": {
                        "staff": {"ids": [member["id"]]},
                        "dates": {"weekdays": [day % 7]},
                        "shifts": {"codes": [rng.choice(["N", "P", "A"])]},
                        "kind": "avoid",
                    },
                }
            )
    return rules


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staff", type=int, default=50)
    parser.add_argument("--days", type=int, default=31)
    parser.add_argument("--start", default="2026-12-01")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--soft", action="store_true", help="add the S02 soft rule mix")
    args = parser.parse_args()
    payload = ward(args.staff, args.days, date.fromisoformat(args.start), args.seed, args.soft)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
