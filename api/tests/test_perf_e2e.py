"""S07 AC-20, AC-21: end-to-end generation time through the API, report and explain time.

The ward is the S02 benchmark mix (rule cards R1 + R5 + R6 with the soft rules),
created entirely through the API from tools/synth/ward.py.
"""

from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from conftest import Api, World
from fastapi import FastAPI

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

    if n_staff == 100:  # AC-21
        roster = f"{base}/periods/{period['id']}/rosters/1"
        t1 = time.perf_counter()
        report = head.get(roster + "/quality")
        t2 = time.perf_counter()
        assert report.status_code == 200 and report.json()["hard_violations"] == 0
        cells = head.get(roster).json()["cells"]
        code = next(iter(cells))
        t3 = time.perf_counter()
        why = head.get(roster + "/explain", params={"staff": code, "date": "2026-12-15"})
        t4 = time.perf_counter()
        assert why.status_code == 200
        print(f"quality {t2 - t1:.2f}s, explain {t4 - t3:.2f}s")
        assert t2 - t1 <= 2.0, t2 - t1
        assert t4 - t3 <= 1.0, t4 - t3
