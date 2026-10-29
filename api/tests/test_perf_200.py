"""S07 AC-22: the 200-person background tier end to end through the API (perf_200).

Excluded from the default gate (pyproject addopts); run on an idle machine with
``uv run pytest tests/test_perf_200.py -m perf_200 -s``. The ward is the balanced
200-person synthetic input of data seed 1 (S18 large-team validation), created
entirely through the API.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import Api, World
from fastapi import FastAPI

from nsched_api.worker import Worker

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS / "synth"))
sys.path.insert(0, str(TOOLS / "bench"))
from s18_spike_inputs import balanced_input_bundle  # noqa: E402

COLORS = {"A": "#4096ff", "P": "#fa8c16", "N": "#722ed1", "办": "#52c41a"}
LIMIT_S = 330.0


def _build(head: Api, world: World, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    base = f"/wards/{world.ward}"
    for shift in payload["shift_types"]:
        resp = head.post(
            base + "/shift-types", shift | {"color": COLORS.get(shift["code"], "#bfbfbf")}
        )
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
    entries = [
        {
            "rule": rule,
            "meta": {"reason": "合成数据：个人意愿"} if rule["template"] == "T11" else {},
        }
        for rule in payload["rules"]
    ]
    resp = head.put(base + "/rule-set", {"expected_version": 0, "rules": entries})
    assert resp.status_code == 201, resp.text
    horizon = payload["horizon"]
    period = head.post(
        base + "/periods", {"start_date": horizon["start"], "end_date": horizon["end"]}
    )
    assert period.status_code == 201, period.text
    return base, period.json()


@pytest.mark.perf_200
def test_200_person_background_generation(app: FastAPI, head: Api, world: World) -> None:
    payload = balanced_input_bundle(200, 1)["payload"]
    assert len(payload["staff"]) == 200
    base, period = _build(head, world, payload)
    t0 = time.perf_counter()
    job = head.post(f"{base}/periods/{period['id']}/solve-jobs", {})
    assert job.status_code == 202, job.text
    assert job.json()["time_limit_s"] == 300
    Worker(app.state.db).run_once()
    done = head.get(f"{base}/solve-jobs/{job.json()['id']}").json()
    elapsed = time.perf_counter() - t0
    result = done["result"]
    roster = head.get(f"{base}/periods/{period['id']}/rosters/{result['roster_version']}").json()
    quality = head.get(
        f"{base}/periods/{period['id']}/rosters/{result['roster_version']}/quality"
    ).json()
    print(
        f"\n200 staff: {elapsed:.1f}s end to end, job {done['status']}, result {result['status']},"
        f" publishable {result['publishable']}, hard violations {roster['hard_violations']},"
        f" quality {quality.get('summary', quality)}"
    )
    assert done["status"] == "succeeded"
    assert result["status"] in {"optimal", "feasible", "time_limit"}
    assert result["publishable"] is True and roster["hard_violations"] == 0
    assert elapsed <= LIMIT_S, elapsed
