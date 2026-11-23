"""S26 (1B) T4.1 & T4.2: lock granularity and 7 legacy paths compatibility regression."""

from __future__ import annotations

import io
from typing import Any

from conftest import Api, World, assert_problem
from openpyxl import load_workbook
from wardkit import make_period, small_ward

STANDBY_SB = {
    "code": "SB",
    "display_name": "病区备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "16:00", "end": "20:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}

STANDBY_SB2 = {
    "code": "SB2",
    "display_name": "备班乙",
    "color": "#2f54eb",
    "state": "work",
    "segments": [{"start": "16:00", "end": "20:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}


def test_lock_granularity_and_seven_legacy_paths(head: Api, world: World) -> None:
    """AC-07: independent primary/standby locks, plus holidays/diff/export/ledgers/repair/swap."""
    ward = small_ward(head, world, n_staff=4, rules=[], extra_shifts=(STANDBY_SB, STANDBY_SB2))
    # 1) Holidays: create period with holidays and save single-shift version
    period = make_period(ward, start="2026-12-07", end="2026-12-13", holidays=["2026-12-08"])
    base = f"{ward.base}/periods/{period['id']}"
    dates = [f"2026-12-{day:02d}" for day in range(7, 14)]
    s0, s1, s2, s3 = (ward.code_of(i) for i in range(4))
    ward_scope = {"level": "ward", "id": str(world.ward)}

    # Legacy single-shift with {staff, date} lock
    single_cells = {
        s0: ["A", "N", "休", "A", "A", "休", "休"],
        s1: ["休", "A", "A", "N", "休", "A", "休"],
        s2: ["A", "休", "N", "休", "A", "休", "A"],
        s3: ["休", "休", "休", "A", "N", "休", "A"],
    }
    sv1 = head.post(
        base + "/rosters",
        {
            "expected_version": 0,
            "cells": single_cells,
            "locks": [{"staff": s0, "date": dates[0]}],
        },
    )
    assert sv1.status_code == 201, sv1.text
    sv1_body = head.get(f"{base}/rosters/1").json()
    assert sv1_body["locks"] == [{"staff": s0, "date": dates[0]}]

    # Publish single-shift v1 and verify ledgers + swap + repair paths still work
    pub = head.post(base + "/publish", {"expected_version": 1})
    assert pub.status_code == 200, pub.text

    # 2) Swap path on published single-shift version
    swap = head.post(
        base + "/swaps",
        {"staff_a": s0, "staff_b": s1, "date": dates[0], "expected_version": 1},
    )
    assert swap.status_code == 200, swap.text

    # 3) Repair path on published single-shift version (cover-candidates read check)
    cand = head.get(
        f"{base}/cover-candidates",
        params={"date": dates[1], "shift_code": "N", "absent": s0},
    )
    assert cand.status_code == 200, cand.text

    # 4) Ledgers / statistics path on single-shift period
    stats = head.get(f"{ward.base}/statistics", params={"from": dates[0], "to": dates[-1]})
    assert stats.status_code == 200, stats.text

    # Now test multi-assignment period for locks, diff, and export (zero silent drop)
    period2 = make_period(ward, start="2026-12-14", end="2026-12-20", holidays=["2026-12-15"])
    base2 = f"{ward.base}/periods/{period2['id']}"
    dates2 = [f"2026-12-{day:02d}" for day in range(14, 21)]

    def make_multi(standby_code: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for d in dates2:
            out.append({"staff": s0, "date": d, "slot": "primary", "shift_code": "A"})
            if d == dates2[0]:
                out.append(
                    {
                        "staff": s0,
                        "date": d,
                        "slot": "standby",
                        "shift_code": standby_code,
                        "service_scope": ward_scope,
                    }
                )
            for s in (s1, s2, s3):
                out.append({"staff": s, "date": d, "slot": "primary", "shift_code": "休"})
        return out

    mv1 = head.post(base2 + "/rosters", {"expected_version": 0, "assignments": make_multi("SB")})
    assert mv1.status_code == 201, mv1.text
    mv1_body = head.get(f"{base2}/rosters/1").json()
    sb_id = next(
        a["assignment_id"]
        for a in mv1_body["assignments"]
        if a["staff"] == s0 and a["date"] == dates2[0] and a["slot"] == "standby"
    )
    prim_id = next(
        a["assignment_id"]
        for a in mv1_body["assignments"]
        if a["staff"] == s0 and a["date"] == dates2[0] and a["slot"] == "primary"
    )

    # 5) Lock granularity: lock primary by assignment_id while changing standby SB -> SB2
    bad_lock = head.post(
        base2 + "/rosters",
        {
            "expected_version": 1,
            "assignments": make_multi("SB2"),
            "locks": [
                {
                    "staff": s0,
                    "date": dates2[0],
                    "slot": "standby",
                    "assignment_id": "nonexistent-id",
                }
            ],
        },
    )
    assert_problem(bad_lock, 422, "LOCK_INVALID")

    mv2 = head.post(
        base2 + "/rosters",
        {
            "expected_version": 1,
            "assignments": make_multi("SB2"),
            "locks": [
                {
                    "staff": s0,
                    "date": dates2[0],
                    "slot": "primary",
                    "assignment_id": prim_id,
                }
            ],
        },
    )
    assert mv2.status_code == 201, mv2.text
    mv2_body = head.get(f"{base2}/rosters/2").json()
    assert mv2_body["locks"] == [
        {
            "staff": s0,
            "date": dates2[0],
            "slot": "primary",
            "assignment_id": prim_id,
        }
    ]
    assert sb_id != ""

    # 6) Diff path: detects standby-only change (SB -> SB2) even though primary cells are identical
    diff_resp = head.get(f"{base2}/rosters/1/diff/2")
    assert diff_resp.status_code == 200, diff_resp.text
    diff_data = diff_resp.json()
    assert diff_data["changed_cells"] == 1
    assert diff_data["changes"][0]["slot"] == "standby"
    assert diff_data["changes"][0]["before"] == "SB"
    assert diff_data["changes"][0]["after"] == "SB2"

    # 7) Export path: workbook cell contains BOTH primary A and standby SB2 (never drops 2nd shift)
    exp = head.get(f"{base2}/rosters/2/export.xlsx")
    assert exp.status_code == 200
    wb = load_workbook(io.BytesIO(exp.content))
    ws = wb.active
    assert ws is not None
    all_values = [cell.value for row in ws.iter_rows(min_row=3) for cell in row]
    assert any(isinstance(v, str) and "A" in v and "SB2" in v for v in all_values)
