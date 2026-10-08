"""S07 AC-17 .. AC-19: quality report and explanations."""

from __future__ import annotations

import json
from datetime import date

from conftest import Api, World, assert_problem
from fastapi import FastAPI
from wardkit import make_period, small_ward

from nsched_api.worker import Worker


def solved(app: FastAPI, head: Api, world: World, **kw):
    ward = small_ward(head, world)
    period = make_period(ward)
    for body in kw.get("requests", []):
        r = head.post(
            f"{ward.base}/periods/{period['id']}/requests",
            body | {"staff_id": ward.staff[body.pop("who")]["id"]},
        )
        assert r.status_code == 201, r.text
    job = head.post(f"{ward.base}/periods/{period['id']}/solve-jobs", {}).json()
    Worker(app.state.db).run_once()
    result = head.get(f"{ward.base}/solve-jobs/{job['id']}").json()["result"]
    assert result["roster_version"] == 1, result
    base = f"{ward.base}/periods/{period['id']}/rosters/1"
    return ward, base, head.get(base).json()


def test_quality_report(app: FastAPI, head: Api, world: World) -> None:
    """AC-17, AC-18."""
    ward, base, roster = solved(
        app,
        head,
        world,
        requests=[
            {
                "who": 2,
                "kind": "wish",
                "start_date": "2026-12-14",
                "end_date": "2026-12-15",
                "wish_mode": "avoid",
                "wish_target": "work",
            }
        ],
    )
    report = head.get(base + "/quality").json()
    assert "合成" not in json.dumps(report, ensure_ascii=False)  # AC-18
    assert report["hard_violations"] == 0
    cov = report["coverage"]
    assert cov["total"] == 3 * 14 and cov["rate"] == 1.0
    assert all(c["assigned"] >= c["min"] for c in cov["cells"])

    cells = roster["cells"]
    for code, row in cells.items():
        stats = report["staff"][code]
        assert stats["nights"] == row.count("N")
        assert stats["paid_minutes"] == 480 * (row.count("A") + row.count("N"))
        assert stats["shift_counts"] == {c: row.count(c) for c in sorted(set(row))}
        weekend = [roster["dates"][i] for i, c in enumerate(row) if c in "AN"]
        assert stats["weekends"] == sum(date.fromisoformat(d).weekday() >= 5 for d in weekend)
    nights = report["distribution"]["nights"]
    values = [row.count("N") for row in cells.values()]
    assert (nights["min"], nights["max"]) == (min(values), max(values))
    assert sorted(report["distribution"]["group"]) == sorted(cells)

    wish = report["wishes"]["items"][0]
    assert wish["cells"] == 2 and wish["kind"] == "avoid"
    assert wish["satisfied"] == sum(cells[ward.code_of(2)][i] == "休" for i in (7, 8))
    rules = {r["rule_id"]: r for r in report["rules"]}
    assert {"cov-A", "cov-N", "no-A-after-N", "fair-nights"} <= set(rules)
    assert all(r["satisfied"] for r in rules.values() if r["priority"] == "hard")
    assert report["stages"] and report["stages"][0]["tier"] == "high"


def test_explanations(app: FastAPI, head: Api, world: World) -> None:
    """AC-19."""
    ward, base, roster = solved(
        app,
        head,
        world,
        requests=[
            {"who": 1, "kind": "leave", "start_date": "2026-12-10", "end_date": "2026-12-10"}
        ],
    )
    cells, dates = roster["cells"], roster["dates"]

    def why(code: str, day: str) -> dict:
        resp = head.get(f"{base}/explain", params={"staff": code, "date": day})
        assert resp.status_code == 200, resp.text
        return resp.json()

    # the leave day on the generated version: any work shift would break the leave rule
    leave = why(ward.code_of(1), "2026-12-10")
    assert leave["shift_code"] == "休" and leave["source"] == "auto"
    assert any("请假" in r["text"] for r in leave["reasons"] if r["kind"] == "rule")

    # Build a version with two known situations (the solver's choice is not deterministic):
    # day i has exactly one (senior) night nurse, and one extra day-shift nurse.
    seniors = {s["code"] for s in ward.staff if "N3" in s["labels"]}
    edited = {c: list(row) for c, row in cells.items()}
    i = next(k for k in range(len(dates)) if any(edited[c][k] == "N" for c in seniors))
    keep = next(c for c in sorted(seniors) if edited[c][i] == "N")
    for code, row in edited.items():
        if row[i] == "N" and code != keep:
            row[i] = "休"
    extra = None
    for code, row in sorted(edited.items()):
        for k, value in enumerate(row):
            if value != "休" or k == i:
                continue
            row[k] = "A"
            check = head.post(
                f"{base.rsplit('/', 1)[0]}/validate", {"base_version": 1, "cells": edited}
            ).json()
            if check["hard_violations"] == 0:
                extra = (code, dates[k])
                break
            row[k] = "休"
        if extra:
            break
    assert extra is not None
    saved = head.post(base.rsplit("/", 1)[0], {"expected_version": 1, "cells": edited})
    assert saved.status_code == 201 and saved.json()["publishable"] is True
    base = base.rsplit("/", 1)[0] + "/2"

    night = why(keep, dates[i])
    assert night["shift_code"] == "N"
    assert any(r["rule_id"] == "cov-N" for r in night["reasons"])
    assert any("当天 1 人，要求至少 1 人" in r["text"] for r in night["reasons"])
    added = why(*extra)
    assert added["source"] == "manual" and added["reasons"][0]["kind"] == "none"
    assert "没有必须遵守的规则" in added["reasons"][0]["text"]
    assert all(len(why(c, dates[0])["reasons"]) <= 3 for c in cells)
    fairness = [r for r in why(ward.code_of(0), dates[0])["reasons"] if r["kind"] == "fairness"]
    assert fairness and "同组平均" in fairness[0]["text"]

    assert_problem(
        head.get(f"{base}/explain", params={"staff": "S999", "date": dates[0]}),
        404,
        "CELL_NOT_FOUND",
    )
