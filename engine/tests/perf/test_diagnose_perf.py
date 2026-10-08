"""Diagnosis on a 100-staff month (S02 AC-15: solve + diagnosis within PRD F3's 60 s).

Measured times are recorded in the S02 report; this guards the product limit."""

from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools" / "synth"))

from ward import ward  # noqa: E402

from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


def too_much_day_cover(p: dict[str, Any]) -> None:
    p["rules"][0]["params"]["min"] = 60


def too_much_rest(p: dict[str, Any]) -> None:
    for r in p["rules"]:
        if r["id"] == "min-2-off":
            r["params"]["min"] = 5


@pytest.mark.parametrize("mutate", [too_much_day_cover, too_much_rest], ids=lambda f: f.__name__)
def test_hundred_staff_diagnosis_within_time(mutate) -> None:
    payload = ward(100, 31, date(2026, 12, 1), seed=0)
    mutate(payload)
    parsed = parse_problem(payload)
    assert parsed.problem is not None

    started = time.perf_counter()
    result = solve(
        parsed.problem, SolveOptions(workers=8, time_limit_s=60, diagnose_time_limit_s=60)
    )
    elapsed = time.perf_counter() - started

    assert result.status == "infeasible"
    assert result.diagnosis is not None and result.diagnosis.conflict is not None
    assert result.diagnosis.conflict.verified
    assert elapsed <= 60.0, f"took {elapsed:.1f}s"
