"""S07 AC-20, AC-21: end-to-end generation time through the API, report and explain time.

The ward is the S02 benchmark mix (rule cards R1 + R5 + R6 with the soft rules),
created entirely through the API from tools/synth/ward.py.
"""

from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path
from statistics import median
from typing import Any

import pytest
from conftest import Api, World
from fastapi import FastAPI
from timing import measure

from nsched_api.worker import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "synth"))
from ward import ward as synthetic_ward  # noqa: E402

COLORS = {"A": "#4096ff", "P": "#fa8c16", "N": "#722ed1", "办": "#52c41a"}


def build_through_api(head: Api, world: World, n_staff: int) -> tuple[str, dict[str, Any]]:
    payload = synthetic_ward(n_staff, 31, date(2026, 12, 1), seed=0, soft=True)
    base = f"/wards/{world.ward}"
    for shift in payload["shift_types"]:
        body = shift | {"color": COLORS.get(shift["code"], "#bfbfbf")}
        resp = head.post(base + "/shift-types", body)
        assert resp.status_code == 201, resp.text
    for member in payload["staff"]:
        body = {
            "code": member["id"],
            "employee_no": member["id"],
            "name": f"合成{member['id']}",
            "labels": member["labels"],
            "pools": member["pools"],
            "employment_start": member.get("employment_start"),
            "long_absences": [a | {"category": "other"} for a in member.get("long_absences", [])],
        }
        resp = head.post(base + "/staff", body)
        assert resp.status_code == 201, resp.text
    entries = []
    for rule in payload["rules"]:
        meta = {"reason": "合成数据：个人意愿"} if rule["template"] == "T11" else {}
        entries.append({"rule": rule, "meta": meta})
    resp = head.put(base + "/rule-set", {"expected_version": 0, "rules": entries})
    assert resp.status_code == 201, resp.text
    period = head.post(base + "/periods", {"start_date": "2026-12-01", "end_date": "2026-12-31"})
    assert period.status_code == 201, period.text
    return base, period.json()


@pytest.mark.parametrize(("n_staff", "limit_s"), [(50, 30.0), (100, 60.0)])
def test_end_to_end_generation_time(
    app: FastAPI, head: Api, world: World, n_staff: int, limit_s: float
) -> None:
    base, period = build_through_api(head, world, n_staff)
    t0 = time.perf_counter()
    job = head.post(f"{base}/periods/{period['id']}/solve-jobs", {})
    assert job.status_code == 202, job.text
    Worker(app.state.db).run_once()
    done = head.get(f"{base}/solve-jobs/{job.json()['id']}").json()
    elapsed = time.perf_counter() - t0
    print(f"\n{n_staff} staff: {elapsed:.1f}s, status {done['result']['status']}")
    assert done["status"] == "succeeded"
    assert done["result"]["status"] in {"optimal", "feasible", "time_limit"}
    assert elapsed <= limit_s, elapsed  # AC-20

    roster = head.get(f"{base}/periods/{period['id']}/rosters/1").json()
    day = 14
    absent = next(c for c, row in sorted(roster["cells"].items()) if row[day] == "A")
    pbase = f"{base}/periods/{period['id']}"

    if n_staff == 50:  # S10 AC-10: single-person single-day repair within 30 s
        assert head.post(pbase + "/publish", {"expected_version": 1}).status_code == 200
        staff = {s["code"]: s["id"] for s in head.get(base + "/staff").json()}
        t5 = time.perf_counter()
        job = head.post(
            pbase + "/repairs",
            {
                "staff_id": staff[absent],
                "start_date": roster["dates"][day],
                "end_date": roster["dates"][day],
                "expected_version": 1,
            },
        )
        assert job.status_code == 202, job.text
        Worker(app.state.db).run_once()
        repaired = head.get(f"{base}/solve-jobs/{job.json()['id']}").json()
        t6 = time.perf_counter()
        print(
            f"repair {t6 - t5:.1f}s, status {repaired['result']['status']}, "
            f"changed {repaired['diff']['changed_cells']} cells / "
            f"{repaired['diff']['changed_people']} people"
        )
        assert repaired["result"]["roster_version"] is not None
        assert t6 - t5 <= 30.0, t6 - t5

    if n_staff == 100:  # S10 AC-12: cover candidates within 2 s

        def check_cover_candidates() -> None:
            cover = head.get(
                pbase + "/cover-candidates",
                params={"date": roster["dates"][day], "shift_code": "A", "absent": absent},
            )
            assert cover.status_code == 200, cover.text
            assert cover.json()["candidates"], cover.text

        cover_times = measure(check_cover_candidates, runs=5)
        print(f"cover candidates median {median(cover_times):.2f}s, samples_s={cover_times}")
        assert median(cover_times) <= 2.0, cover_times

    if n_staff == 100:  # AC-21
        roster_path = f"{base}/periods/{period['id']}/rosters/1"

        def check_quality() -> None:
            report = head.get(roster_path + "/quality")
            assert report.status_code == 200 and report.json()["hard_violations"] == 0
            assert len(report.json()["staff"]) == n_staff, report.text

        quality_times = measure(check_quality, runs=5)
        cells = head.get(roster_path).json()["cells"]
        code = next(iter(cells))

        def check_explanation() -> None:
            why = head.get(roster_path + "/explain", params={"staff": code, "date": "2026-12-15"})
            assert why.status_code == 200
            body = why.json()
            assert body["staff"] == code and body["date"] == "2026-12-15", body
            assert 1 <= len(body["reasons"]) <= 3, body

        explain_times = measure(check_explanation, runs=5)
        print(f"quality median {median(quality_times):.2f}s, samples_s={quality_times}")
        print(f"explain median {median(explain_times):.2f}s, samples_s={explain_times}")
        assert median(quality_times) <= 2.0, quality_times
        assert median(explain_times) <= 1.0, explain_times
