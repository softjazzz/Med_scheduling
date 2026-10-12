"""Deterministic S18 balanced and medium pressure benchmark cases."""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from s18_witness import make_witness_bundle

from nsched_engine.problem import fingerprint, parse_problem

CaseKind = Literal["balanced", "ci-pressure"]

START = date(2026, 12, 7)
DAYS = 14
STAFF_COUNT = 30
FULL_STAFF = tuple(f"S{i:03d}" for i in range(1, 29))
ABSENT_STAFF = "S029"
HIRE_STAFF = "S030"
HIRE_OFFSET = 7
REPLACEMENTS = {
    7: "S002",
    9: "S004",
    11: "S006",
    13: "S008",
}
CONSTRUCTION_VERSION = "s18-alternating-cycle/v1"
Roster = dict[tuple[str, date], str]


def _shift_types() -> list[dict[str, Any]]:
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
            "code": "休",
            "display_name": "休息",
            "state": "rest",
            "tags": ["off"],
        },
    ]


def constructed_roster() -> Roster:
    """Create the witness directly: alternate 28 staff and rotate in the new hire."""
    roster: Roster = {}
    for offset in range(DAYS):
        day = START + timedelta(days=offset)
        for index, staff_id in enumerate(FULL_STAFF):
            roster[(staff_id, day)] = "A" if (index + offset) % 2 == 0 else "休"
        roster[(ABSENT_STAFF, day)] = "休"
        roster[(HIRE_STAFF, day)] = "休"
        replaced = REPLACEMENTS.get(offset)
        if replaced is not None:
            roster[(replaced, day)] = "休"
            roster[(HIRE_STAFF, day)] = "A"
    return roster


def _target_shifts(kind: CaseKind, staff_id: str) -> int:
    if staff_id == HIRE_STAFF:
        return 8  # pro-rates to four shifts over the seven employed days
    if kind == "ci-pressure":
        return 6
    if staff_id in REPLACEMENTS.values():
        return 6
    return 7


def _payload(kind: CaseKind) -> dict[str, Any]:
    end = START + timedelta(days=DAYS - 1)
    staff: list[dict[str, Any]] = []
    for number in range(1, STAFF_COUNT + 1):
        staff_id = f"S{number:03d}"
        member: dict[str, Any] = {
            "id": staff_id,
            "pools": ["rotating"],
            "params": {"target_minutes": 480 * _target_shifts(kind, staff_id)},
        }
        if staff_id == ABSENT_STAFF:
            member["long_absences"] = [
                {
                    "start": (START - timedelta(days=30)).isoformat(),
                    "end": (end + timedelta(days=30)).isoformat(),
                }
            ]
        elif staff_id == HIRE_STAFF:
            member["employment_start"] = (START + timedelta(days=HIRE_OFFSET)).isoformat()
        staff.append(member)
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": START.isoformat(), "end": end.isoformat()},
        "shift_types": _shift_types(),
        "staff": staff,
        "rules": [
            {
                "id": "cov-A",
                "template": "T02",
                "business_label": "每天白班固定 14 人",
                "params": {"shifts": {"codes": ["A"]}, "min": 14, "max": 14},
            },
            {
                "id": "max-5-work",
                "template": "T06",
                "business_label": "任意 6 天最多工作 5 天",
                "params": {
                    "basis": "work_days",
                    "window": "rolling",
                    "window_days": 6,
                    "max": 5,
                },
            },
            {
                "id": "min-2-off",
                "template": "T06",
                "business_label": "每完整周至少休息 2 天",
                "params": {"basis": "rest_days", "window": "week", "min": 2},
            },
            {
                "id": "hours",
                "template": "T09",
                "priority": "high",
                "business_label": "工时接近逐人目标",
                "params": {"tolerance_minutes": 0},
            },
            {
                "id": "fair-shifts",
                "template": "T10",
                "priority": "high",
                "weight": 60,
                "business_label": "全期白班次数差不超过 1",
                "params": {"shifts": {"codes": ["A"]}, "max_spread": 1},
            },
            {
                "id": "fair-weekends",
                "template": "T10",
                "priority": "high",
                "weight": 60,
                "business_label": "周末工作次数差不超过 1",
                "params": {
                    "shifts": {"states": ["work"]},
                    "dates": {"weekdays": [5, 6]},
                    "max_spread": 1,
                },
            },
        ],
        "fixed": [],
    }


def _input_bundle(kind: CaseKind) -> dict[str, Any]:
    payload = _payload(kind)
    parsed = parse_problem(payload)
    if parsed.problem is None:  # pragma: no cover - protects artifact generation
        raise ValueError(f"constructed S18 input is invalid: {parsed.issues!r}")
    case_id = "s18-balanced-30" if kind == "balanced" else "s18-ci-pressure-30"
    return {
        "schema_version": "nsched-benchmark-input/v1",
        "case_id": case_id,
        "data_seed": 0,
        "fingerprint": fingerprint(parsed.problem),
        "generator": {
            "path": "tools/bench/s18_cases.py",
            "version": CONSTRUCTION_VERSION,
            "staff": STAFF_COUNT,
            "days": DAYS,
            "start": START.isoformat(),
        },
        "payload": payload,
    }


def balanced_input_bundle() -> dict[str, Any]:
    return _input_bundle("balanced")


def ci_pressure_input_bundle() -> dict[str, Any]:
    return _input_bundle("ci-pressure")


def _witness(input_bundle: dict[str, Any]) -> dict[str, Any]:
    return make_witness_bundle(
        input_bundle,
        constructed_roster(),
        {
            "algorithm": "alternating-cycle-with-mid-horizon-replacements",
            "version": CONSTRUCTION_VERSION,
            "solver_used": False,
        },
    )


def balanced_witness_bundle() -> dict[str, Any]:
    return _witness(balanced_input_bundle())


def ci_pressure_witness_bundle() -> dict[str, Any]:
    return _witness(ci_pressure_input_bundle())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    artifacts = {
        "s18-balanced-30.json": balanced_input_bundle(),
        "s18-balanced-30-witness.json": balanced_witness_bundle(),
        "s18-ci-pressure-30.json": ci_pressure_input_bundle(),
        "s18-ci-pressure-30-witness.json": ci_pressure_witness_bundle(),
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for name, artifact in artifacts.items():
        (args.out_dir / name).write_text(
            json.dumps(artifact, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
