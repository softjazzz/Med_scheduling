"""S14 AC-01 .. AC-10: cross-period fairness ledgers and multi-period statistics."""

from __future__ import annotations

import io
from datetime import date
from typing import Any

import psycopg
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from openpyxl import load_workbook
from wardkit import BASE_RULES, Ward, entry, make_period, small_ward

from nsched_api.worker import Worker

NIGHTS = entry(
    "fair-nights",
    "T10",
    {"staff": {"pools_any": ["rotating"]}, "shifts": {"codes": ["N"]}, "ledger_key": "nights"},
    priority="high",
    label="夜班尽量均衡",
)
WEEKENDS = entry(
    "fair-weekends",
    "T10",
    {
        "staff": {"pools_any": ["rotating"]},
        "shifts": {"states": ["work"]},
        "dates": {"weekdays": [5, 6]},
        "ledger_key": "weekends",
        "max_spread": 1,
    },
    priority="high",
    label="周末尽量均衡",
)
LEDGER_RULES = [*BASE_RULES[:-1], NIGHTS, WEEKENDS]


def generate(app: FastAPI, ward: Ward, period: dict[str, Any]) -> dict[str, Any]:
    base = f"{ward.base}/periods/{period['id']}"
    job = ward.api.post(base + "/solve-jobs", {})
    assert job.status_code == 202, job.text
    Worker(app.state.db).run_once()
    result = ward.api.get(f"{ward.base}/solve-jobs/{job.json()['id']}").json()["result"]
    assert result["roster_version"], result
    return ward.api.get(f"{base}/rosters/{result['roster_version']}").json()


def job_ledgers(ward: Ward, period: dict[str, Any]) -> dict[str, dict[str, int]]:
    job = ward.api.post(f"{ward.base}/periods/{period['id']}/solve-jobs", {})
    assert job.status_code == 202, job.text
    snap = ward.api.get(f"{ward.base}/solve-jobs/{job.json()['id']}/input").json()
    ward.api.post(f"{ward.base}/solve-jobs/{job.json()['id']}/cancel", {})
    return snap["problem"]["history"].get("ledgers", {})


def count(cells: dict[str, list[str]], dates: list[str], match) -> dict[str, int]:
    return {
        code: sum(1 for i, v in enumerate(row) if match(v, date.fromisoformat(dates[i])))
        for code, row in cells.items()
    }


def save_manual(ward: Ward, period: dict[str, Any], cells: dict[str, list[str]], expected: int):
    resp = ward.api.post(
        f"{ward.base}/periods/{period['id']}/rosters",
        {"expected_version": expected, "cells": cells},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["version"]


def test_snapshot_carries_ledger_balances(app: FastAPI, head: Api, world: World) -> None:
    """AC-01, AC-02, AC-04."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    first = make_period(ward, "2026-11-23", "2026-12-06")
    roster = generate(app, ward, first)
    cells = {c: list(row) for c, row in roster["cells"].items()}
    # edit the previous period by hand: the ledger follows the current roster (AC-04)
    who = next(c for c, row in cells.items() if "N" in row)
    cells[who][cells[who].index("N")] = "休"
    save_manual(ward, first, cells, roster["version"])

    second = make_period(ward)
    ledgers = job_ledgers(ward, second)
    dates = roster["dates"]
    assert ledgers["nights"] == count(cells, dates, lambda v, d: v == "N")
    assert ledgers["weekends"] == count(
        cells, dates, lambda v, d: v in {"A", "N"} and d.weekday() >= 5
    )
    assert sum(ledgers["weekends"].values()) > 0


def test_year_and_rolling_windows(head: Api, world: World) -> None:
    """AC-03, AC-08."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    last_year = make_period(ward, "2025-12-15", "2025-12-28")
    cells = {s["code"]: ["休"] * 14 for s in ward.staff}
    cells[ward.code_of(0)][0] = "N"
    cells[ward.code_of(0)][3] = "N"
    save_manual(ward, last_year, cells, 0)
    current = make_period(ward, "2026-01-05", "2026-01-18")
    assert job_ledgers(ward, current)["nights"][ward.code_of(0)] == 0  # calendar year: reset

    version = head.get(ward.base).json()["config_version"]
    resp = head.patch(
        f"{ward.base}/settings", {"expected_version": version, "ledger_window": "rolling_12m"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ledger_window"] == "rolling_12m"
    assert job_ledgers(ward, current)["nights"][ward.code_of(0)] == 2
    assert_problem(
        head.patch(f"{ward.base}/settings", {"expected_version": version, "ledger_window": "year"}),
        409,
        "VERSION_CONFLICT",
    )
    events = [e["action"] for e in head.get(f"{ward.base}/audit-events").json()]
    assert "ward.settings" in events


def test_opening_balances(
    app: FastAPI, head: Api, world: World, nurse: Api, owner: psycopg.Connection
) -> None:
    """AC-07, S14-Q4, S14-Q5."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    first = make_period(ward, "2026-11-23", "2026-12-06")
    generate(app, ward, first)
    version = head.get(ward.base).json()["config_version"]
    path = f"{ward.base}/ledgers/nights/opening"
    body = {"expected_version": version, "as_of": "2026-11-30", "counts": {ward.code_of(0): 5}}
    saved = head.put(path, body)
    assert saved.status_code == 200, saved.text
    listed = head.get(f"{ward.base}/ledgers").json()
    assert listed["window"] == "year"
    nights = next(k for k in listed["keys"] if k["key"] == "nights")
    assert nights["opening"] == {"as_of": "2026-11-30", "counts": {ward.code_of(0): 5}}
    assert nights["rules"] == ["夜班尽量均衡"]
    # the first period started before the opening date, so only the opening counts
    second = make_period(ward)
    ledgers = job_ledgers(ward, second)
    assert ledgers["nights"][ward.code_of(0)] == 5
    assert all(v == 0 for c, v in ledgers["nights"].items() if c != ward.code_of(0))
    # versions generated before the change are now stale (S14-Q5)
    assert head.get(f"{ward.base}/periods/{first['id']}/rosters/1").json()["stale"] is True

    new_version = head.get(ward.base).json()["config_version"]
    assert_problem(head.put(path, body), 409, "VERSION_CONFLICT")
    bad = [
        {"expected_version": new_version, "as_of": "2026-11-30", "counts": {"S999": 1}},
        {"expected_version": new_version, "as_of": "2026-11-30", "counts": {ward.code_of(0): -1}},
    ]
    for b in bad:
        assert head.put(path, b).status_code == 422
    assert_problem(nurse.put(path, body), 403, "ROLE_FORBIDDEN")
    # replacing with an empty set clears the opening
    cleared = head.put(path, {"expected_version": new_version, "as_of": "2026-11-30", "counts": {}})
    assert cleared.status_code == 200
    assert owner.execute("SELECT count(*) FROM ledger_opening").fetchone() == (0,)
    assert "ledger.opening" in [e["action"] for e in head.get(f"{ward.base}/audit-events").json()]


def test_rule_validation_for_ledgers(head: Api, world: World) -> None:
    """AC-05."""
    ward = small_ward(head, world)
    conflicting = [
        NIGHTS,
        entry(
            "fair-nights-2",
            "T10",
            {"shifts": {"codes": ["A"]}, "ledger_key": "nights"},
            priority="high",
        ),
    ]
    dry = head.post(f"{ward.base}/rule-set/validate", {"rules": conflicting}).json()
    assert [e["code"] for e in dry["errors"]] == ["LEDGER_KEY_CONFLICT"]
    saved = head.put(f"{ward.base}/rule-set", {"expected_version": 1, "rules": [NIGHTS]})
    assert saved.status_code == 201, saved.text
    assert "UNKNOWN_LEDGER" in {w["code"] for w in saved.json()["warnings"]}


def test_the_engine_balances_by_ledger(app: FastAPI, head: Api, world: World) -> None:
    """AC-06: people who owe nights get them."""
    rules = [
        entry("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1, "max": 1}),
        entry("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
        NIGHTS,
    ]
    ward = small_ward(head, world, n_staff=6, rules=rules)
    version = head.get(ward.base).json()["config_version"]
    high = [ward.code_of(i) for i in range(3)]
    low = [ward.code_of(i) for i in range(3, 6)]
    resp = head.put(
        f"{ward.base}/ledgers/nights/opening",
        {"expected_version": version, "as_of": "2026-11-30", "counts": dict.fromkeys(high, 5)},
    )
    assert resp.status_code == 200
    roster = generate(app, ward, make_period(ward))
    nights = count(roster["cells"], roster["dates"], lambda v, d: v == "N")
    assert sum(nights[c] for c in low) >= 12, nights
    totals = {c: nights[c] + (5 if c in high else 0) for c in nights}
    assert max(totals.values()) - min(totals.values()) <= 2, totals


def test_statistics_and_export(app: FastAPI, head: Api, world: World) -> None:
    """AC-09, AC-10."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    first = generate(app, ward, make_period(ward, "2026-11-23", "2026-12-06"))
    second = generate(app, ward, make_period(ward))
    stats = head.get(f"{ward.base}/statistics", params={"from": "2026-11-01", "to": "2026-12-31"})
    assert stats.status_code == 200, stats.text
    body = stats.json()
    assert [p["start_date"] for p in body["periods"]] == ["2026-11-23", "2026-12-07"]
    assert all(p["published"] is False for p in body["periods"])
    code = ward.code_of(0)
    row = body["staff"][code]
    both = [*first["cells"][code], *second["cells"][code]]
    assert row["nights"] == both.count("N")
    assert row["paid_minutes"] == 480 * (both.count("A") + both.count("N"))
    assert row["shift_counts"] == {c: both.count(c) for c in sorted(set(both))}
    assert body["ledgers"]["nights"][code] == both.count("N")

    export = head.get(
        f"{ward.base}/statistics.xlsx", params={"from": "2026-11-01", "to": "2026-12-31"}
    )
    assert export.status_code == 200
    wb = load_workbook(io.BytesIO(export.content))
    assert wb.sheetnames == ["汇总", "各周期"]
    summary = wb["汇总"]
    assert "未发布的周期按当前班表统计" in str(summary["A1"].value)
    names = [summary.cell(row=r, column=1).value for r in range(1, summary.max_row + 1)]
    assert "合成护士0" in names
    empty = head.get(f"{ward.base}/statistics", params={"from": "2030-01-01", "to": "2030-01-31"})
    assert empty.json()["periods"] == [] and empty.json()["staff"] == {}
    bad = head.get(f"{ward.base}/statistics", params={"from": "2026-12-31", "to": "2026-01-01"})
    assert_problem(bad, 422, "RANGE_INVALID")


def test_ledger_names_can_be_chinese(app: FastAPI, head: Api, world: World) -> None:
    """Head nurses name ledgers in Chinese; the engine needs identifiers, so the API maps them."""
    chinese = entry(
        "fair-nights",
        "T10",
        {"staff": {"pools_any": ["rotating"]}, "shifts": {"codes": ["N"]}, "ledger_key": "夜班"},
        priority="high",
    )
    ward = small_ward(head, world, rules=[*BASE_RULES[:-1], chinese])
    first = generate(app, ward, make_period(ward, "2026-11-23", "2026-12-06"))
    second = make_period(ward)
    ledgers = job_ledgers(ward, second)
    assert len(ledgers) == 1
    (balances,) = ledgers.values()
    assert balances == count(first["cells"], first["dates"], lambda v, d: v == "N")
    check = head.post(
        f"{ward.base}/periods/{second['id']}/rosters/validate",
        {"base_version": 0, "cells": {s["code"]: ["休"] * 14 for s in ward.staff}},
    )
    assert check.status_code == 200, check.text
    stats = head.get(f"{ward.base}/statistics", params={"from": "2026-11-01", "to": "2026-12-31"})
    assert set(stats.json()["ledgers"]) == {"夜班"}
    listed = head.get(f"{ward.base}/ledgers").json()
    assert [k["key"] for k in listed["keys"]] == ["夜班"]
