"""Hypothesis strategies for random small problems and rosters (S01 AC-22)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from factories import apn_shift_types
from hypothesis import strategies as st

START = date(2026, 11, 2)
LEVELS = ["N1", "N2", "N3", "N4"]
WORK = ["A", "P", "N", "卡"]
REST = ["夜下", "休"]
ALL_CODES = WORK + REST


def shift_types() -> list[dict[str, Any]]:
    types = apn_shift_types()
    types.append(
        {
            "code": "卡",
            "display_name": "卡班",
            "state": "work",
            "paid_minutes": 600,
            "tags": ["evening"],
            "segments": [
                {"start": "16:00", "end": "00:00"},
                {"start": "06:00", "end": "08:00", "day_offset": 1},
            ],
        }
    )
    return types


def day_str(offset: int) -> str:
    return (START + timedelta(days=offset)).isoformat()


@st.composite
def shift_selector(draw: st.DrawFn) -> dict[str, Any]:
    kind = draw(st.sampled_from(["codes", "tags", "states"]))
    if kind == "codes":
        return {
            "codes": draw(st.lists(st.sampled_from(ALL_CODES), min_size=1, max_size=3, unique=True))
        }
    if kind == "tags":
        return {
            "tags_any": draw(
                st.lists(
                    st.sampled_from(["day", "evening", "night", "post_night", "off"]),
                    min_size=1,
                    max_size=2,
                    unique=True,
                )
            )
        }
    return {"states": [draw(st.sampled_from(["work", "rest"]))]}


@st.composite
def staff_selector(draw: st.DrawFn, ids: list[str], labels: list[str]) -> dict[str, Any]:
    kind = draw(st.sampled_from(["all", "labels", "ids"]))
    if kind == "all":
        return {}
    if kind == "labels":
        return {
            "labels_any": draw(
                st.lists(st.sampled_from(labels), min_size=1, max_size=2, unique=True)
            )
        }
    return {"ids": draw(st.lists(st.sampled_from(ids), min_size=1, max_size=2, unique=True))}


@st.composite
def date_selector(draw: st.DrawFn) -> dict[str, Any]:
    if draw(st.booleans()):
        return {"weekdays": draw(st.lists(st.integers(0, 6), min_size=1, max_size=3, unique=True))}
    pairs = draw(
        st.lists(
            st.tuples(st.integers(1, 5), st.integers(0, 6)),
            min_size=1,
            max_size=3,
            unique=True,
        )
    )
    return {
        "monthly_nth_weekdays": [
            {"ordinal": ordinal, "weekday": weekday} for ordinal, weekday in pairs
        ]
    }


@st.composite
def bounds(draw: st.DrawFn, low: int, high: int) -> dict[str, int]:
    lo = draw(st.one_of(st.none(), st.integers(low, high)))
    hi = draw(st.one_of(st.none(), st.integers(lo if lo is not None else low, high)))
    if lo is None and hi is None:
        hi = high
    out: dict[str, int] = {}
    if lo is not None:
        out["min"] = lo
    if hi is not None:
        out["max"] = hi
    return out


@st.composite
def pattern_params(
    draw: st.DrawFn,
    ids: list[str],
    labels: list[str],
    days: int,
    windows: tuple[str, ...] = ("rolling", "week", "month", "horizon"),
) -> dict[str, Any]:
    width = draw(st.integers(2, min(3, days)))
    window = draw(st.sampled_from(windows))
    params: dict[str, Any] = {
        "staff": draw(staff_selector(ids, labels)),
        "steps": [draw(shift_selector()) for _ in range(width)],
        "window": window,
        "min_occurrences": draw(st.integers(1, 2)),
    }
    if window == "rolling":
        params["window_days"] = draw(st.integers(width, max(width, days)))
    if draw(st.booleans()):
        params["dates"] = draw(date_selector())
    return params


@st.composite
def rule(
    draw: st.DrawFn,
    idx: int,
    ids: list[str],
    labels: list[str],
    days: int,
    s02: bool = False,
) -> dict[str, Any]:
    templates = ["T02", "T03", "T04", "T05", "T06", "T07"]
    if s02:
        templates += ["T08", "T09", "T10", "T11", "T13"]
    template = draw(st.sampled_from(templates))
    params: dict[str, Any]
    if template == "T02":
        params = {
            "staff": draw(staff_selector(ids, labels)),
            "shifts": draw(shift_selector()),
            **draw(bounds(0, 3)),
        }
        if draw(st.booleans()):
            params["dates"] = draw(date_selector())
    elif template == "T03":
        params = {
            "staff": draw(staff_selector(ids, labels)),
            "shifts": draw(shift_selector()),
            "mode": draw(st.sampled_from(["deny", "only"])),
        }
    elif template == "T04":
        a = draw(st.integers(-2, days - 1))
        b = draw(st.integers(a, days + 1))
        params = {
            "staff": {"ids": [draw(st.sampled_from(ids))]},
            "ranges": [{"start": day_str(a), "end": day_str(b)}],
        }
    elif template == "T05":
        kind = draw(st.sampled_from(["forbid", "min_rest", "sequence"]))
        if kind == "forbid":
            params = {
                "kind": kind,
                "from_shifts": draw(shift_selector()),
                "to_shifts": draw(shift_selector()),
            }
        elif kind == "min_rest":
            params = {"kind": kind, "min_rest_hours": draw(st.integers(4, 16))}
        else:
            params = {
                "kind": kind,
                "steps": draw(st.lists(shift_selector(), min_size=2, max_size=3)),
            }
        params["staff"] = draw(staff_selector(ids, labels))
    elif template == "T06":
        basis = draw(st.sampled_from(["shifts", "work_days", "rest_days", "minutes"]))
        window = draw(st.sampled_from(["rolling", "week", "month", "horizon"]))
        params = {
            "staff": draw(staff_selector(ids, labels)),
            "basis": basis,
            "window": window,
            **draw(bounds(0, 5)),
        }
        if basis == "minutes":  # bounds in minutes, around whole and partial shifts
            scale = draw(st.sampled_from([240, 480, 600]))
            params |= {k: params[k] * scale for k in ("min", "max") if k in params}
            if draw(st.booleans()):
                params["shifts"] = draw(shift_selector())
        if basis == "shifts":
            params["shifts"] = draw(shift_selector())
        if window == "rolling":
            params["window_days"] = draw(st.integers(2, max(2, days)))
    elif template == "T08":
        params = {
            "staff_a": draw(staff_selector(ids, labels)),
            "staff_b": draw(staff_selector(ids, labels)),
            "shifts": draw(shift_selector()),
            "mode": draw(st.sampled_from(["apart", "together", "mentor"])),
        }
        if draw(st.booleans()):
            params["dates"] = draw(date_selector())
    elif template == "T09":
        params = {
            "staff": draw(staff_selector(ids, labels)),
            "target_minutes": draw(st.integers(0, days * 480)),
            "tolerance_minutes": draw(st.sampled_from([0, 240, 480])),
        }
    elif template == "T10":
        params = {
            "staff": draw(staff_selector(ids, labels)),
            "shifts": draw(shift_selector()),
            "max_spread": draw(st.integers(0, 2)),
        }
        if draw(st.booleans()):
            params["ledger_key"] = "L"
        if draw(st.booleans()):
            params["dates"] = draw(date_selector())
    elif template == "T11":
        params = {
            "staff": {"ids": [draw(st.sampled_from(ids))]},
            "shifts": draw(shift_selector()),
            "kind": draw(st.sampled_from(["prefer", "avoid"])),
        }
        if draw(st.booleans()):
            params["dates"] = draw(date_selector())
    elif template == "T13":
        params = draw(pattern_params(ids, labels, days))
    else:
        run = draw(bounds(1, 4))
        params = {"staff": draw(staff_selector(ids, labels)), "shifts": draw(shift_selector())}
        if "min" in run:
            params["min_run"] = run["min"]
        if "max" in run:
            params["max_run"] = run["max"]
    priority = "hard"
    if s02:
        priority = draw(st.sampled_from(["hard", "high", "normal", "low"]))
    return {
        "id": f"r{idx}",
        "template": template,
        "business_label": f"r{idx}",
        "priority": priority,
        "weight": draw(st.integers(1, 5)) if s02 else 1,
        "allow_empty": True,
        "params": params,
    }


@st.composite
def problems(
    draw: st.DrawFn,
    max_rules: int = 4,
    s02: bool = False,
    t13: bool = False,
    monthly_nth_weekday: bool = False,
) -> dict[str, Any]:
    days = draw(st.integers(4, 10))
    n_staff = draw(st.integers(2, 5))
    ids = [f"S{i:02d}" for i in range(1, n_staff + 1)]
    staff = []
    for sid in ids:
        member: dict[str, Any] = {
            "id": sid,
            "labels": [draw(st.sampled_from(LEVELS))],
            "pools": ["rotating"],
        }
        if draw(st.booleans()):
            member["employment_start"] = day_str(draw(st.integers(0, days - 1)))
        if draw(st.booleans()):
            start = draw(st.integers(-3, days - 1))
            member["long_absences"] = [
                {"start": day_str(start), "end": day_str(draw(st.integers(start, days + 2)))}
            ]
        staff.append(member)
    labels = sorted({m["labels"][0] for m in staff})
    count = draw(st.integers(0, max_rules))
    rules = [draw(rule(i, ids, labels, days, s02)) for i in range(count)]
    if t13:
        rules.append(
            {
                "id": "pattern-required",
                "template": "T13",
                "business_label": "pattern-required",
                "priority": draw(st.sampled_from(["hard", "high", "normal", "low"])),
                "weight": draw(st.integers(1, 5)),
                "allow_empty": True,
                "params": draw(pattern_params(ids, labels, days, ("rolling", "week", "horizon"))),
            }
        )
    if monthly_nth_weekday:
        rules.append(
            {
                "id": "monthly-nth-required",
                "template": "T11",
                "business_label": "monthly-nth-required",
                "priority": draw(st.sampled_from(["hard", "high", "normal", "low"])),
                "weight": draw(st.integers(1, 5)),
                "params": {
                    "staff": {"ids": [draw(st.sampled_from(ids))]},
                    "dates": {
                        "monthly_nth_weekdays": [
                            {
                                "ordinal": 1,
                                "weekday": draw(st.integers(0, min(6, days - 1))),
                            }
                        ]
                    },
                    "shifts": draw(shift_selector()),
                    "kind": draw(st.sampled_from(["prefer", "avoid"])),
                },
            }
        )
    payload: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": day_str(0), "end": day_str(days - 1)},
        "shift_types": shift_types(),
        "staff": staff,
        "rules": rules,
        "fixed": [],
    }
    if not s02:
        return payload
    tail_days = draw(st.integers(0, 4))
    payload["history"] = {
        "tail": [
            {"staff_id": sid, "date": day_str(-k), "shift_code": draw(st.sampled_from(ALL_CODES))}
            for sid in ids
            if draw(st.booleans())
            for k in range(1, tail_days + 1)
        ],
        "ledgers": {"L": {sid: draw(st.integers(0, 4)) for sid in ids}},
    }
    if draw(st.booleans()):
        payload["baseline"] = [
            {"staff_id": sid, "date": day_str(d), "shift_code": draw(st.sampled_from(ALL_CODES))}
            for sid in ids
            for d in range(days)
        ]
        payload["rules"].append(
            {
                "id": "stable",
                "template": "T12",
                "business_label": "stable",
                "priority": draw(st.sampled_from(["high", "normal", "low"])),
                "params": {"person_weight": draw(st.integers(0, 3))},
            }
        )
    return payload
