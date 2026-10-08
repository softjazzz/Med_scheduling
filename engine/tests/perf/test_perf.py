"""Performance regression guard (S01 AC-27).

The full benchmark (50/100/200 staff, several seeds) lives in tools/bench/bench.py;
this keeps the 50-staff threshold inside the regular test suite.
"""

from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools" / "synth"))

from ward import ward  # noqa: E402

from nsched_engine.check import check  # noqa: E402
from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


def test_fifty_staff_month_within_ten_seconds() -> None:
    parsed = parse_problem(ward(50, 31, date(2026, 12, 1), seed=0))
    assert parsed.problem is not None, parsed.issues

    started = time.perf_counter()
    result = solve(parsed.problem, SolveOptions(workers=8, seed=0, time_limit_s=30))
    elapsed = time.perf_counter() - started

    assert result.status == "feasible"
    assert result.roster is not None and check(parsed.problem, result.roster) == ()
    assert elapsed <= 10.0, f"took {elapsed:.2f}s"
