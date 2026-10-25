"""S21G AC-G1..G3: successful Excel exports are audited without personal data."""

from __future__ import annotations

import json
from typing import Any

from conftest import Api, World, assert_problem
from wardkit import make_period, small_ward


def _exports(head: Api, base: str) -> list[dict[str, Any]]:
    events = head.get(base + "/audit-events?limit=200").json()
    return [e for e in events if e["action"] in {"roster.export", "statistics.export"}]


def test_roster_export_records_version_and_draft_state(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=1, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    cells = {ward.code_of(0): ["休"] * 14}
    assert head.post(base + "/rosters", {"expected_version": 0, "cells": cells}).status_code == 201

    assert head.get(base + "/rosters/1/export.xlsx").status_code == 200
    assert head.post(base + "/publish", {"expected_version": 1}).status_code == 200
    assert head.get(base + "/rosters/1/export.xlsx").status_code == 200

    events = _exports(head, ward.base)
    assert [(e["action"], e["target_type"], e["target_id"], e["detail"]) for e in events] == [
        ("roster.export", "period", period["id"], {"version": 1, "draft": False}),
        ("roster.export", "period", period["id"], {"version": 1, "draft": True}),
    ]


def test_statistics_export_records_the_date_range(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    resp = head.get(ward.base + "/statistics.xlsx?from=2026-12-01&to=2026-12-31")
    assert resp.status_code == 200, resp.text
    events = _exports(head, ward.base)
    assert [(e["action"], e["target_type"], e["detail"]) for e in events] == [
        ("statistics.export", "ward", {"from": "2026-12-01", "to": "2026-12-31"}),
    ]


def test_export_audit_holds_no_names_or_employee_numbers(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    cells = {ward.code_of(i): ["休"] * 14 for i in range(2)}
    assert head.post(base + "/rosters", {"expected_version": 0, "cells": cells}).status_code == 201
    assert head.get(base + "/rosters/1/export.xlsx").status_code == 200
    assert head.get(ward.base + "/statistics.xlsx?from=2026-12-01&to=2026-12-31").status_code == 200

    events = _exports(head, ward.base)
    assert len(events) == 2
    stored = json.dumps(
        [e["detail"] for e in events] + [e["target_id"] for e in events], ensure_ascii=False
    )
    staff = head.get(ward.base + "/staff?include_archived=true").json()
    for member in staff:
        assert member["name"] not in stored
        assert member["employee_no"] not in stored


def test_read_only_nurse_still_exports_and_is_audited(head: Api, nurse: Api, world: World) -> None:
    """AC-G2: export permissions are unchanged; a nurse's export is audited as well."""
    ward = small_ward(head, world, n_staff=1, rules=[])
    resp = nurse.get(ward.base + "/statistics.xlsx?from=2026-12-01&to=2026-12-31")
    assert resp.status_code == 200, resp.text
    events = _exports(head, ward.base)
    assert [(e["action"], e["actor"]) for e in events] == [("statistics.export", "护士乙")]


def test_failed_exports_write_no_export_audit(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=1, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    missing = head.get(base + "/rosters/9/export.xlsx")
    assert missing.status_code == 404, missing.text
    assert_problem(
        head.get(ward.base + "/statistics.xlsx?from=2026-12-31&to=2026-12-01"), 422, "RANGE_INVALID"
    )
    assert _exports(head, ward.base) == []
