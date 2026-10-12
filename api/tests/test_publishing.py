"""S10 AC-01 .. AC-06: publishing, published cells as hard-fixed, unlocking."""

from __future__ import annotations

import io
from itertools import combinations
from typing import Any

import psycopg
import pytest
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
)


def generated(app: FastAPI, ward: Ward, start="2026-12-07", end="2026-12-20"):
    period = make_period(ward, start, end)
    base = f"{ward.base}/periods/{period['id']}"
    assert ward.api.post(base + "/solve-jobs", {}).status_code == 202
    Worker(app.state.db).run_once()
    return base, ward.api.get(base + "/rosters/1").json()


def publish(ward: Ward, base: str, expected: int, **extra: Any):
    return ward.api.post(base + "/publish", {"expected_version": expected} | extra)


def night_day(roster: dict[str, Any]) -> tuple[int, list[str]]:
    for i in range(len(roster["dates"])):
        nights = [c for c, row in roster["cells"].items() if row[i] == "N"]
        if nights:
            return i, nights
    raise AssertionError("no nights")


def valid_symmetric_change(
    head: Api, base: str, roster: dict[str, Any], ward: Ward
) -> tuple[dict[str, list[str]], list[tuple[str, int]]]:
    """Swap complete rows of equivalent staff, preserving every hard rule by construction."""
    groups: dict[tuple[str, ...], list[str]] = {}
    for member in ward.staff:
        groups.setdefault(tuple(sorted(member["labels"])), []).append(member["code"])
    for group in groups.values():
        for first, second in combinations(sorted(group), 2):
            if roster["cells"][first] == roster["cells"][second]:
                continue
            cells = {code: list(row) for code, row in roster["cells"].items()}
            cells[first], cells[second] = cells[second], cells[first]
            check = head.post(base + "/rosters/validate", {"base_version": 1, "cells": cells})
            assert check.json()["hard_violations"] == 0, check.text
            changed = [
                (code, day)
                for code in sorted((first, second))
                for day, (before, after) in enumerate(
                    zip(roster["cells"][code], cells[code], strict=True)
                )
                if before != after
            ]
            assert changed
            return cells, changed
    raise AssertionError("no different rows among equivalent staff")


def test_publish_records_and_notifies(app: FastAPI, head: Api, world: World) -> None:
    """AC-01, AC-02."""
    ward = small_ward(head, world)
    base, roster = generated(app, ward)
    resp = publish(ward, base, 1, note="十二月上半月")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["published_version"] == 1 and body["kind"] == "publish"
    assert sorted(body["notify"]) == sorted(roster["cells"])  # first publication: everyone
    assert head.get(base).json()["published_version"] == 1
    pubs = head.get(base + "/publications").json()
    assert [(p["version"], p["kind"], p["note"]) for p in pubs] == [(1, "publish", "十二月上半月")]
    assert_problem(publish(ward, base, 1), 409, "ALREADY_PUBLISHED")
    versions = head.get(base + "/rosters").json()
    assert versions[0]["published"] is True


def test_publications_are_append_only(app: FastAPI, head: Api, world: World, app_dsn: str) -> None:
    """AC-02 at the database level."""
    ward = small_ward(head, world)
    base, _roster = generated(app, ward)
    publish(ward, base, 1)
    with psycopg.connect(app_dsn) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(world.tenant),))
        for statement in (
            "UPDATE roster_publication SET note = 'x'",
            "DELETE FROM roster_publication",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)  # type: ignore[arg-type]
            conn.rollback()
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(world.tenant),))


def test_publishing_is_blocked_by_violations_under_current_rules(
    app: FastAPI, head: Api, world: World
) -> None:
    """AC-01, S10-Q1."""
    ward = small_ward(head, world)
    base, roster = generated(app, ward)
    i, nights = night_day(roster)
    cells = {c: list(row) for c, row in roster["cells"].items()}
    for c in nights:
        cells[c][i] = "休"
    head.post(base + "/rosters", {"expected_version": 1, "cells": cells})
    body = assert_problem(publish(ward, base, 2), 422, "PUBLISH_BLOCKED")
    assert any(e["rule_id"] == "cov-N" for e in body["errors"])
    # a clean version becomes unpublishable when the rules get stricter
    head.put(
        f"{ward.base}/rule-set",
        {
            "expected_version": 1,
            "rules": [
                entry("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 7}),
                *BASE_RULES[1:],
            ],
        },
    )
    assert_problem(publish(ward, base, 2, version=1), 422, "PUBLISH_BLOCKED")
    assert head.get(base).json()["published_version"] is None


def test_publishing_a_candidate_moves_the_current_version(
    app: FastAPI, head: Api, world: World
) -> None:
    """AC-01: version + CAS on the current version."""
    ward = small_ward(head, world)
    base, roster = generated(app, ward)
    head.post(base + "/rosters", {"expected_version": 1, "cells": roster["cells"]})
    assert_problem(publish(ward, base, 1, version=1), 409, "VERSION_CONFLICT")
    resp = publish(ward, base, 2, version=1)
    assert resp.status_code == 200, resp.text
    period = head.get(base).json()
    assert (period["roster_version"], period["published_version"]) == (1, 1)


def test_published_cells_are_fixed(app: FastAPI, head: Api, world: World, owner) -> None:
    """AC-03, AC-04."""
    ward = small_ward(head, world)
    base, roster = generated(app, ward)
    publish(ward, base, 1)
    assert_problem(head.post(base + "/solve-jobs", {}), 409, "PERIOD_PUBLISHED")

    cells, changed = valid_symmetric_change(head, base, roster, ward)
    body = assert_problem(
        head.post(base + "/rosters", {"expected_version": 1, "cells": cells}),
        422,
        "UNLOCK_REASON_REQUIRED",
    )
    assert body["errors"] == [
        {
            "path": f"cells.{who}[{day}]",
            "message": f"{who} {roster['dates'][day]} 已发布为 {roster['cells'][who][day]}",
        }
        for who, day in changed
    ]
    saved = head.post(
        base + "/rosters",
        {"expected_version": 1, "cells": cells, "unlock_reason": "临时调整，已与本人沟通"},
    )
    assert saved.status_code == 201, saved.text
    detail = owner.execute(
        "SELECT detail FROM audit_event WHERE action = 'roster.unlock'"
    ).fetchone()
    assert detail is not None
    assert detail[0]["reason"] == "临时调整，已与本人沟通"
    assert detail[0]["cells"] == [
        {"staff": who, "date": roster["dates"][day]} for who, day in changed
    ]
    assert saved.json()["publishable"] is True
    republished = publish(ward, base, 2).json()
    assert republished["kind"] == "change"
    assert republished["notify"] == sorted({who for who, _day in changed})
    assert republished["changed_cells"] == len(changed)


def test_export_watermark_follows_publication(app: FastAPI, head: Api, world: World) -> None:
    """AC-05."""
    ward = small_ward(head, world)
    base, _roster = generated(app, ward)

    def title() -> str:
        wb = load_workbook(io.BytesIO(head.get(base + "/rosters/1/export.xlsx").content))
        return str(wb.worksheets[0]["A1"].value) + wb.worksheets[0].title

    assert "草案" in title()
    publish(ward, base, 1)
    assert "草案" not in title() and "已发布" in title()


def test_ledgers_and_statistics_use_the_published_version(
    app: FastAPI, head: Api, world: World
) -> None:
    """AC-06, S10-Q8."""
    ward = small_ward(head, world, rules=[*BASE_RULES[:-1], NIGHTS])
    base, roster = generated(app, ward, "2026-11-23", "2026-12-06")
    publish(ward, base, 1)
    published_nights = {c: row.count("N") for c, row in roster["cells"].items()}
    # an unpublished draft that moves nights around must not count
    cells = {c: list(row) for c, row in roster["cells"].items()}
    i, nights = night_day(roster)
    for c in nights:
        cells[c][i] = "休"
    head.post(
        base + "/rosters",
        {"expected_version": 1, "cells": cells, "unlock_reason": "草案试排"},
    )
    second = make_period(ward)
    job = head.post(f"{ward.base}/periods/{second['id']}/solve-jobs", {}).json()
    snap = head.get(f"{ward.base}/solve-jobs/{job['id']}/input").json()
    assert snap["problem"]["history"]["ledgers"]["nights"] == published_nights
    stats = head.get(f"{ward.base}/statistics", params={"from": "2026-11-01", "to": "2026-11-30"})
    period = stats.json()["periods"][0]
    assert period["published"] is True and period["roster_version"] == 1
