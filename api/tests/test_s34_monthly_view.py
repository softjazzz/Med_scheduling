"""S34 T2 (AC-02): monthly roster aggregation, summary, nurse redaction, and Excel export tests."""

from __future__ import annotations

import io
from typing import Any

import openpyxl
import psycopg
from conftest import Api, World, assert_problem
from wardkit import small_ward


def _create_period(
    api: Api, ward_id: str, start: str, end: str, *, holidays: list[str] | None = None
) -> dict[str, Any]:
    r = api.post(
        f"/wards/{ward_id}/periods",
        {"start_date": start, "end_date": end, "holidays": holidays or []},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_monthly_invalid_month_format(head: Api, world: World) -> None:
    small_ward(head, world, n_staff=2, rules=[])
    assert_problem(
        head.get(f"/wards/{world.ward}/rosters/monthly?month=2026-13"), 422, "MONTH_INVALID"
    )
    assert_problem(head.get(f"/wards/{world.ward}/rosters/monthly?month=bad"), 422, "MONTH_INVALID")
    assert_problem(
        head.get(f"/wards/{world.ward}/rosters/monthly/export.xlsx?month=2026-00"),
        422,
        "MONTH_INVALID",
    )


def test_monthly_aggregation_clipping_and_excel_consistency(
    head: Api, owner: psycopg.Connection, world: World
) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    s0, s1 = ward.code_of(0), ward.code_of(1)

    # Week 1: cross-month 2026-11-30..2026-12-06 (only Dec 1..6 fall in 2026-12), published
    p1 = _create_period(head, ward.ward_id, "2026-11-30", "2026-12-06", holidays=["2026-12-01"])
    assert (
        head.post(
            f"{ward.base}/periods/{p1['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    # Mon 11-30 (clipped!), Tue 12-01 (holiday), Wed..Sun 12-02..12-06
                    s0: ["N", "A", "A", "N", "休", "A", "休"],
                    s1: ["A", "休", "N", "休", "A", "休", "A"],
                },
            },
        ).status_code
        == 201
    )
    assert (
        head.post(f"{ward.base}/periods/{p1['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # Week 2: 2026-12-07..2026-12-13, draft only (not published)
    p2 = _create_period(head, ward.ward_id, "2026-12-07", "2026-12-13")
    assert (
        head.post(
            f"{ward.base}/periods/{p2['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    s0: ["A", "A", "休", "休", "A", "休", "休"],
                    s1: ["休", "A", "A", "A", "休", "休", "休"],
                },
            },
        ).status_code
        == 201
    )

    resp = head.get(f"{ward.base}/rosters/monthly?month=2026-12")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["month"] == "2026-12"
    assert len(data["dates"]) == 31
    assert data["dates"][0] == "2026-12-01"
    assert data["dates"][-1] == "2026-12-31"
    assert data["has_draft_weeks"] is True
    assert len(data["periods"]) == 2
    assert data["periods"][0]["published"] is True
    assert data["periods"][0]["is_draft"] is False
    assert data["periods"][1]["published"] is False
    assert data["periods"][1]["is_draft"] is True

    # Verify Dec 1..6 clipped (11-30 N for s0 is NOT counted!)
    assert data["cells"][s0][0:6] == ["A", "A", "N", "休", "A", "休"]
    assert data["cells"][s0][6:13] == ["A", "A", "休", "休", "A", "休", "休"]
    assert data["cells"][s0][13:] == [""] * 18

    # Verify server-side summary for s0 (Dec 1..13):
    # work_days=7 (6 A + 1 N), rest_days=6, nights=1, weekends=1, holidays=1, paid_minutes=3360
    sum_s0 = data["staff_summary"][s0]
    assert sum_s0["work_days"] == 7
    assert sum_s0["rest_days"] == 6
    assert sum_s0["nights"] == 1
    assert sum_s0["weekends"] == 1
    assert sum_s0["holidays"] == 1
    assert sum_s0["paid_minutes"] == 3360
    assert sum_s0["shift_counts"]["A"] == 6
    assert sum_s0["shift_counts"]["N"] == 1
    assert sum_s0["shift_counts"]["休"] == 6

    # Day counts for Dec 1: s0=A, s1=休 -> A: 1
    assert data["day_counts"]["2026-12-01"]["A"] == 1

    # Export Excel and verify 100% consistency + draft watermark + audit_event
    xlsx_resp = head.get(f"{ward.base}/rosters/monthly/export.xlsx?month=2026-12")
    assert xlsx_resp.status_code == 200, xlsx_resp.text
    assert (
        "草案" in xlsx_resp.headers["content-disposition"]
        or "%E8%8D%89%E6%A1%88" in xlsx_resp.headers["content-disposition"]
    )

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_resp.content))
    assert len(wb.sheetnames) == 2
    ws_grid = wb.worksheets[0]
    ws_sum = wb.worksheets[1]
    assert "草案" in ws_grid.title
    assert "草案" in str(ws_grid["A1"].value)

    # Check grid cells match JSON 100%
    grid_rows = {}
    for row in ws_grid.iter_rows(min_row=3, values_only=True):
        code = str(row[1])
        grid_rows[code] = ["" if v is None else str(v) for v in row[2 : 2 + 31]]
    assert grid_rows[s0] == data["cells"][s0]
    assert grid_rows[s1] == data["cells"][s1]

    # Check summary sheet matches JSON staff_summary 100%
    sum_headers = [str(v) for v in next(ws_sum.iter_rows(min_row=1, max_row=1, values_only=True))]
    sum_rows = {}
    for row in ws_sum.iter_rows(min_row=2, values_only=True):
        sum_rows[str(row[1])] = dict(zip(sum_headers, row, strict=False))
    assert sum_rows[s0]["上班天数"] == sum_s0["work_days"]
    assert sum_rows[s0]["休息天数"] == sum_s0["rest_days"]
    assert sum_rows[s0]["夜班"] == sum_s0["nights"]
    assert sum_rows[s0]["周末上班"] == sum_s0["weekends"]
    assert sum_rows[s0]["节假日上班"] == sum_s0["holidays"]

    audit_row = owner.execute(
        "SELECT detail FROM audit_event "
        "WHERE action = 'roster.monthly_export' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit_row is not None
    assert audit_row[0]["month"] == "2026-12"
    assert audit_row[0]["draft"] is True


def test_monthly_nurse_side_channel_and_redaction(head: Api, nurse: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    s0, s1 = ward.code_of(0), ward.code_of(1)

    # Only a draft week exists in 2026-12
    p1 = _create_period(head, ward.ward_id, "2026-12-07", "2026-12-13")
    assert (
        head.post(
            f"{ward.base}/periods/{p1['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {s0: ["A"] * 7, s1: ["休"] * 7},
                "note": "内部管理备注",
            },
        ).status_code
        == 201
    )

    # Nurse sees has_draft_weeks=False, empty periods, and 403 on export
    n_empty = nurse.get(f"{ward.base}/rosters/monthly?month=2026-12")
    assert n_empty.status_code == 200, n_empty.text
    nb = n_empty.json()
    assert nb["has_draft_weeks"] is False
    assert nb["periods"] == []
    assert_problem(
        nurse.get(f"{ward.base}/rosters/monthly/export.xlsx?month=2026-12"),
        403,
        "ROSTER_NOT_PUBLISHED",
    )

    # Publish p1, add draft p2
    assert (
        head.post(f"{ward.base}/periods/{p1['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )
    p2 = _create_period(head, ward.ward_id, "2026-12-14", "2026-12-20")
    assert (
        head.post(
            f"{ward.base}/periods/{p2['id']}/rosters",
            {"expected_version": 0, "cells": {s0: ["N"] * 7, s1: ["A"] * 7}},
        ).status_code
        == 201
    )

    n_pub = nurse.get(f"{ward.base}/rosters/monthly?month=2026-12")
    assert n_pub.status_code == 200, n_pub.text
    npb = n_pub.json()
    assert npb["has_draft_weeks"] is False  # side-channel protected
    assert len(npb["periods"]) == 1
    p_item = npb["periods"][0]
    assert p_item["id"] == p1["id"]
    assert p_item["published"] is True
    for forbidden in (
        "hard_violations",
        "note",
        "active_approval",
        "week1_dependency_stale",
        "workflow_status",
    ):
        assert forbidden not in p_item
    # scheduled_minutes instead of paid_minutes, no sensitive fields
    assert "paid_minutes" not in npb["staff_summary"][s0]
    assert npb["staff_summary"][s0]["scheduled_minutes"] == 7 * 480
    for st in npb["staff"]:
        for sens in ("phone", "employee_no", "pregnancy", "lactation"):
            assert sens not in st

    # Nurse export succeeds without draft watermark
    n_xlsx = nurse.get(f"{ward.base}/rosters/monthly/export.xlsx?month=2026-12")
    assert n_xlsx.status_code == 200, n_xlsx.text
    wb = openpyxl.load_workbook(io.BytesIO(n_xlsx.content))
    assert "草案" not in wb.worksheets[0].title
