"""S08 AC-01 .. AC-05: instant validation, manual versions, locks, diff, export."""

from __future__ import annotations

import io
import statistics
from typing import Any

from conftest import Api, World, assert_problem
from fastapi import FastAPI
from openpyxl import load_workbook
from timing import measure, p95
from wardkit import make_period, small_ward

from nsched_api.worker import Worker


def generated(app: FastAPI, head: Api, world: World, n_staff: int = 8):
    ward = small_ward(head, world, n_staff=n_staff)
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    head.post(base + "/solve-jobs", {})
    Worker(app.state.db).run_once()
    roster = head.get(base + "/rosters/1").json()
    return ward, base, roster


def night_day(roster: dict[str, Any]) -> tuple[int, list[str]]:
    """A day index and its night nurses."""
    for i in range(len(roster["dates"])):
        nights = [c for c, row in roster["cells"].items() if row[i] == "N"]
        if nights:
            return i, nights
    raise AssertionError("no nights")


def without_nights(roster: dict[str, Any], i: int) -> dict[str, list[str]]:
    cells = {c: list(row) for c, row in roster["cells"].items()}
    for row in cells.values():
        if row[i] == "N":
            row[i] = "休"
    return cells


def test_instant_validation(app: FastAPI, head: Api, world: World) -> None:
    """AC-01."""
    ward, base, roster = generated(app, head, world)
    clean = head.post(base + "/rosters/validate", {"base_version": 1, "cells": roster["cells"]})
    assert clean.status_code == 200, clean.text
    assert clean.json()["hard_violations"] == 0
    assert "fair-nights" in clean.json()["soft_measures"]

    i, _nights = night_day(roster)
    day = roster["dates"][i]
    broken = head.post(
        base + "/rosters/validate", {"base_version": 1, "cells": without_nights(roster, i)}
    ).json()
    assert broken["hard_violations"] >= 1
    cov = [v for v in broken["violations"] if v["rule_id"] == "cov-N"]
    assert cov and cov[0]["label"] == "大夜班至少 1 人" and cov[0]["dates"] == [day]
    assert "大夜班至少 1 人" in broken["day_marks"][day]

    # a person-level violation marks that person's cell
    cells = {c: list(row) for c, row in roster["cells"].items()}
    who = ward.code_of(0)
    cells[who][0] = "X"
    marked = head.post(base + "/rosters/validate", {"base_version": 1, "cells": cells}).json()
    assert roster["dates"][0] in marked["cell_marks"][who]
    assert_problem(
        head.post(base + "/rosters/validate", {"base_version": 9, "cells": cells}),
        404,
        "ROSTER_VERSION_NOT_FOUND",
    )


def test_validation_returns_server_totals(app: FastAPI, head: Api, world: World) -> None:
    """S24 AC-01, AC-02: per-day head counts and per-person totals come from the server."""
    ward, base, roster = generated(app, head, world)
    shifts = head.get(f"{ward.base}/shift-types").json()
    work = {s["code"] for s in shifts if s["state"] == "work"}
    rest = {s["code"] for s in shifts if s["state"] != "work"}
    assert work and rest

    def expected_counts(cells: dict[str, list[str]]) -> dict[str, dict[str, int]]:
        return {
            day: {code: sum(1 for row in cells.values() if row[i] == code) for code in work}
            for i, day in enumerate(roster["dates"])
        }

    body = head.post(base + "/rosters/validate", {"base_version": 1, "cells": roster["cells"]})
    assert body.status_code == 200, body.text
    totals = body.json()
    assert totals["day_counts"] == expected_counts(roster["cells"])

    quality = head.get(base + "/rosters/1/quality").json()["staff"]
    assert totals["staff_totals"] == {
        code: {"nights": s["nights"], "paid_minutes": s["paid_minutes"]}
        for code, s in quality.items()
    }

    # an unsaved edit is reflected at once
    i, nights = night_day(roster)
    cells = without_nights(roster, i)
    edited = head.post(base + "/rosters/validate", {"base_version": 1, "cells": cells}).json()
    day = roster["dates"][i]
    assert edited["day_counts"][day]["N"] == 0
    assert edited["day_counts"] == expected_counts(cells)
    who = nights[0]
    assert edited["staff_totals"][who]["nights"] == totals["staff_totals"][who]["nights"] - 1
    assert edited["staff_totals"][who]["paid_minutes"] < totals["staff_totals"][who]["paid_minutes"]


def test_manual_versions_record_sources_and_locks(app: FastAPI, head: Api, world: World):
    """AC-02."""
    ward, base, roster = generated(app, head, world)
    i, nights = night_day(roster)
    cells = without_nights(roster, i)
    day = roster["dates"][i]
    locks = [{"staff": nights[0], "date": day}]
    saved = head.post(
        base + "/rosters",
        {"expected_version": 1, "cells": cells, "locks": locks, "note": "手工调整"},
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["version"] == 2 and saved.json()["publishable"] is False
    v2 = head.get(base + "/rosters/2").json()
    assert v2["source"] == "manual" and v2["parent_version"] == 1 and v2["is_head"]
    assert v2["hard_violations"] >= 1 and v2["publishable"] is False
    assert v2["locks"] == locks
    assert v2["cell_sources"] == {c: {day: "manual"} for c in nights}
    assert_problem(
        head.post(base + "/rosters", {"expected_version": 1, "cells": cells, "locks": []}),
        409,
        "VERSION_CONFLICT",
    )
    # restoring the nights: still manual cells, now publishable; sources carry over
    fixed = head.post(
        base + "/rosters", {"expected_version": 2, "cells": roster["cells"], "locks": []}
    ).json()
    assert fixed["publishable"] is True
    v3 = head.get(base + "/rosters/3").json()
    assert v3["cell_sources"] == {c: {day: "manual"} for c in nights}
    explain = head.get(base + "/rosters/3/explain", params={"staff": nights[0], "date": day})
    assert explain.json()["source"] == "manual"
    bad_lock = head.post(
        base + "/rosters",
        {
            "expected_version": 3,
            "cells": roster["cells"],
            "locks": [{"staff": "S999", "date": day}],
        },
    )
    assert_problem(bad_lock, 422, "LOCK_INVALID")


def test_locked_cells_survive_regeneration(app: FastAPI, head: Api, world: World) -> None:
    """AC-03."""
    ward, base, roster = generated(app, head, world)
    cells = {c: list(row) for c, row in roster["cells"].items()}
    # lock a full week of one person's cells to rest and another's first day to night
    rested = ward.code_of(4)
    cells[rested][:3] = ["休", "休", "休"]
    locks = [{"staff": rested, "date": d} for d in roster["dates"][:3]]
    saved = head.post(base + "/rosters", {"expected_version": 1, "cells": cells, "locks": locks})
    assert saved.status_code == 201, saved.text
    job = head.post(base + "/solve-jobs", {}).json()
    snap = head.get(f"{ward.base}/solve-jobs/{job['id']}/input").json()["problem"]
    assert sorted(
        (f["staff_id"], f["date"], f["shift_code"], f["reason"]) for f in snap["fixed"]
    ) == [(rested, d, "休", "locked") for d in roster["dates"][:3]]
    Worker(app.state.db).run_once()
    result = head.get(f"{ward.base}/solve-jobs/{job['id']}").json()["result"]
    assert result["adopted"] is True
    new = head.get(base + f"/rosters/{result['roster_version']}").json()
    assert new["cells"][rested][:3] == ["休", "休", "休"]
    assert new["locks"] == locks  # locks carry over to the generated version


def test_diff_between_versions(app: FastAPI, head: Api, world: World) -> None:
    """AC-04."""
    ward, base, roster = generated(app, head, world)
    i, nights = night_day(roster)
    head.post(
        base + "/rosters", {"expected_version": 1, "cells": without_nights(roster, i), "locks": []}
    )
    diff = head.get(base + "/rosters/1/diff/2").json()
    assert diff["changed_cells"] == len(nights) and diff["changed_people"] == len(nights)
    assert {(c["staff"], c["before"], c["after"]) for c in diff["changes"]} == {
        (n, "N", "休") for n in nights
    }
    assert head.get(base + "/rosters/2/diff/2").json()["changed_cells"] == 0


def test_excel_export_is_watermarked(app: FastAPI, head: Api, world: World) -> None:
    """AC-05."""
    ward, base, roster = generated(app, head, world)
    resp = head.get(base + "/rosters/1/export.xlsx")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    wb = load_workbook(io.BytesIO(resp.content))
    ws = wb.worksheets[0]
    assert "草案" in ws.title and "草案" in str(ws["A1"].value)
    names = {str(ws.cell(row=r, column=1).value) for r in range(1, ws.max_row + 1)}
    assert "合成护士0" in names
    first = next(
        r for r in range(1, ws.max_row + 1) if ws.cell(row=r, column=1).value == "合成护士0"
    )
    assert ws.cell(row=first, column=2).value == ward.code_of(0)
    assert [ws.cell(row=first, column=3 + j).value for j in range(14)] == roster["cells"][
        ward.code_of(0)
    ]


def test_validation_is_fast_at_100_staff(head: Api, world: World) -> None:
    """AC-01: p95 <= 300 ms for 100 staff x 31 days (worst case: every cell rest)."""
    ward = small_ward(head, world, n_staff=100)
    period = make_period(ward, "2026-12-01", "2026-12-31")
    base = f"{ward.base}/periods/{period['id']}"
    cells = {s["code"]: ["休"] * 31 for s in ward.staff}

    def check_validation() -> None:
        resp = head.post(base + "/rosters/validate", {"base_version": 0, "cells": cells})
        assert resp.status_code == 200
        body = resp.json()
        assert body["hard_violations"] > 0 and body["violations"], body
        assert "fair-nights" in body["soft_measures"], body

    timings = measure(check_validation, runs=20)
    measured_p95 = p95(timings)
    print(
        f"\nvalidate p95 {measured_p95 * 1000:.0f} ms, "
        f"median {statistics.median(timings) * 1000:.0f} ms, samples_s={timings}"
    )
    assert measured_p95 <= 0.3, timings
