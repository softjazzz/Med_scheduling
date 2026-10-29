"""S04 AC-01 .. AC-05, AC-07, AC-08: history import, its effects, and pattern hypotheses."""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import Api, World, assert_problem
from openpyxl import Workbook
from wardkit import BASE_RULES, Ward, entry, make_period, small_ward

from nsched_api.routes import history

CYCLE = ["A", "A", "N", "休", "休"]
FIRST, LAST = date(2026, 9, 1), date(2026, 11, 30)


@pytest.fixture(autouse=True)
def historical_business_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixed September-November fixture is past at this explicit test clock."""
    instant = datetime(2026, 12, 1, tzinfo=UTC)
    monkeypatch.setattr(history, "datetime", SimpleNamespace(now=lambda tz: instant.astimezone(tz)))


def history_xlsx(ward: Ward, *, extra_rows: list[list[Any]] | None = None) -> tuple[bytes, dict]:
    """Synthetic history: a 5-day cycle per nurse; some 白 for A, some blanks."""
    days = [FIRST + timedelta(days=i) for i in range((LAST - FIRST).days + 1)]
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    # first half of the date headers as Excel dates, the rest as text
    header: list[Any] = ["姓名", "工号"] + [
        datetime(d.year, d.month, d.day) if i < 30 else d.isoformat() for i, d in enumerate(days)
    ]
    ws.append(header)
    expected: dict[str, list[str]] = {}
    for j, member in enumerate(ward.staff):
        row: list[Any] = [member["name"], member["employee_no"]]
        codes = []
        for i, _d in enumerate(days):
            code = CYCLE[(i + j) % 5]
            value: Any = code
            if code == "A" and i % 7 == 0:
                value = "白"  # an unknown spelling, mapped in the commit
            if code == "休" and i % 11 == 0:
                value = None  # blank cell -> rest by default
            row.append(value)
            codes.append(code)
        ws.append(row)
        expected[member["code"]] = codes
    for extra in extra_rows or []:
        ws.append(extra)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), expected


def post_file(api: Api, path: str, content: bytes, data: dict[str, Any], key: str | None = "auto"):
    return api.client.post(
        "/api/v1" + path,
        files={"file": ("history.xlsx", content, "application/octet-stream")},
        data=data,
        headers=api.headers(key),
    )


def commit(ward: Ward, content: bytes, mapping: dict[str, str] | None = None, **extra: Any):
    version = ward.api.get(ward.base).json()["config_version"]
    data = {"expected_version": str(version), "mapping": json.dumps(mapping or {})} | extra
    return post_file(ward.api, ward.base + "/history-import/commit", content, data)


def test_preview(head: Api, world: World, owner) -> None:
    """AC-01."""
    ward = small_ward(head, world)
    content, _expected = history_xlsx(ward, extra_rows=[["离职护士", "E999", "A"]])
    resp = post_file(head, ward.base + "/history-import/preview", content, {}, key=None)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["start"], body["end"]) == ("2026-09-01", "2026-11-30")
    assert body["matched"] == 8
    assert [s["name"] for s in body["skipped"]] == ["离职护士"]
    unknown = {u["value"]: u for u in body["unknown_values"]}
    assert set(unknown) == {"白"} and unknown["白"]["suggestion"] == "A"
    assert body["blanks"] > 0 and body["blank_as"] == "休"
    assert [(p["start"], p["end"]) for p in body["periods"]] == [
        ("2026-09-01", "2026-09-30"),
        ("2026-10-01", "2026-10-31"),
        ("2026-11-01", "2026-11-30"),
    ]
    assert owner.execute("SELECT count(*) FROM schedule_period").fetchone() == (0,)


def test_commit_creates_published_history(head: Api, world: World) -> None:
    """AC-02, AC-04."""
    ward = small_ward(head, world)
    content, expected = history_xlsx(ward)
    body = assert_problem(commit(ward, content), 422, "IMPORT_UNKNOWN_VALUES")
    assert body["errors"][0]["message"].startswith("白")
    assert_problem(
        post_file(
            head,
            ward.base + "/history-import/commit",
            content,
            {"expected_version": "99", "mapping": json.dumps({"白": "A"})},
        ),
        409,
        "VERSION_CONFLICT",
    )
    done = commit(ward, content, {"白": "A"})
    assert done.status_code == 201, done.text
    assert len(done.json()["periods"]) == 3

    periods = sorted(head.get(ward.base + "/periods").json(), key=lambda p: p["start_date"])
    assert [p["origin"] for p in periods] == ["imported"] * 3
    assert all(p["published_version"] == 1 and p["roster_version"] == 1 for p in periods)
    sept = periods[0]
    roster = head.get(f"{ward.base}/periods/{sept['id']}/rosters/1").json()
    assert roster["source"] == "import"
    assert roster["cells"] == {code: row[:30] for code, row in expected.items()}

    base = f"{ward.base}/periods/{sept['id']}"
    assert_problem(head.post(base + "/solve-jobs", {}), 409, "PERIOD_IMPORTED")
    assert_problem(
        head.post(base + "/rosters", {"expected_version": 1, "cells": roster["cells"]}),
        409,
        "PERIOD_IMPORTED",
    )
    assert_problem(commit(ward, content, {"白": "A"}), 409, "PERIOD_OVERLAP")
    events = [e["action"] for e in head.get(ward.base + "/audit-events").json()]
    assert "history.import" in events


def test_history_counts_in_ledgers_tail_and_statistics(head: Api, world: World) -> None:
    """AC-03."""
    nights = entry(
        "fair-nights",
        "T10",
        {"staff": {"pools_any": ["rotating"]}, "shifts": {"codes": ["N"]}, "ledger_key": "nights"},
        priority="high",
    )
    ward = small_ward(head, world, rules=[*BASE_RULES[:-1], nights])
    content, expected = history_xlsx(ward)
    assert commit(ward, content, {"白": "A"}).status_code == 201
    december = make_period(ward, "2026-12-01", "2026-12-14")
    job = head.post(f"{ward.base}/periods/{december['id']}/solve-jobs", {}).json()
    snap = head.get(f"{ward.base}/solve-jobs/{job['id']}/input").json()["problem"]
    assert snap["history"]["ledgers"]["nights"] == {
        c: row.count("N") for c, row in expected.items()
    }
    tail_dates = {c["date"] for c in snap["history"]["tail"]}
    assert min(tail_dates) == "2026-11-17" and max(tail_dates) == "2026-11-30"
    stats = head.get(ward.base + "/statistics", params={"from": "2026-09-01", "to": "2026-11-30"})
    body = stats.json()
    assert len(body["periods"]) == 3 and all(p["published"] for p in body["periods"])
    code = ward.code_of(0)
    assert body["staff"][code]["nights"] == expected[code].count("N")


def test_patterns_and_decisions(head: Api, world: World) -> None:
    """AC-05, AC-07, AC-08. Ten nurses on a five-day cycle: four on the day shift daily."""
    ward = small_ward(head, world, n_staff=10)
    content, _expected = history_xlsx(ward)
    assert commit(ward, content, {"白": "A"}).status_code == 201
    resp = head.get(ward.base + "/patterns")
    assert resp.status_code == 200, resp.text
    found = resp.json()["hypotheses"]
    by_kind = {h["kind"]: h for h in found if h["kind"] != "coverage_min"}
    by_kind["coverage_min"] = next(
        h for h in found if h["kind"] == "coverage_min" and h["evidence"]["shift"] == "A"
    )
    assert {"next_day", "coverage_min", "max_consecutive_work"} <= set(by_kind)
    assert by_kind["next_day"]["evidence"]["shift"] == "N"
    assert by_kind["next_day"]["evidence"]["next"] == "休"
    assert by_kind["coverage_min"]["evidence"]["rule"] == 2  # cov-A min 2 in the ward rules
    assert by_kind["coverage_min"]["evidence"]["observed"] == 4
    for h in found:
        assert h["evidence"]["start"] == "2026-09-01" and h["evidence"]["samples"] > 0
        check = head.post(
            ward.base + "/rule-set/validate",
            {"rules": [*BASE_RULES, h["rule"]]},
        ).json()
        assert check["errors"] == [], (h["kind"], check["errors"])  # AC-08

    rejected = by_kind["next_day"]["key"]
    assert (
        head.post(f"{ward.base}/patterns/{rejected}/decision", {"decision": "rejected"}).status_code
        == 200
    )
    accepted = by_kind["coverage_min"]["key"]
    assert (
        head.post(f"{ward.base}/patterns/{accepted}/decision", {"decision": "accepted"}).status_code
        == 200
    )
    remaining = {h["key"] for h in head.get(ward.base + "/patterns").json()["hypotheses"]}
    assert rejected not in remaining and accepted not in remaining
    assert_problem(
        head.post(f"{ward.base}/patterns/{rejected}/decision", {"decision": "maybe"}),
        422,
        "VALIDATION_FAILED",
    )


def test_patterns_ignore_generated_rosters(app, head: Api, world: World) -> None:
    """S04-Q9: a generated (or hand-made) planned roster is not evidence."""
    from nsched_api.worker import Worker

    ward = small_ward(head, world, n_staff=10)
    content, _expected = history_xlsx(ward)
    assert commit(ward, content, {"白": "A"}).status_code == 201
    before = {h["key"] for h in head.get(ward.base + "/patterns").json()["hypotheses"]}
    december = make_period(ward, "2026-12-01", "2026-12-14")
    head.post(f"{ward.base}/periods/{december['id']}/solve-jobs", {})
    Worker(app.state.db).run_once()
    after = head.get(ward.base + "/patterns").json()
    assert {h["key"] for h in after["hypotheses"]} == before
    assert after["end"] == "2026-11-30"
