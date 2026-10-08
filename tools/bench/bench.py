"""S01 performance benchmark (AC-27 .. AC-29).

Solves synthetic wards (rule mix R1 + R5 + R6) at several sizes and writes a
machine-readable result file.

Usage (from the repo root):
    uv run --project engine python tools/bench/bench.py --out docs/results/s01-benchmark.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "synth"))

import ortools  # noqa: E402
from ward import ward  # noqa: E402

from nsched_engine.check import check  # noqa: E402
from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402

THRESHOLDS = {50: 10.0, 100: 20.0}  # seconds to first feasible solution (AC-27, AC-28)


def run_case(n_staff: int, days: int, seed: int, workers: int, limit: float) -> dict:
    payload = ward(n_staff, days, date(2026, 12, 1), seed)
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    started = time.perf_counter()
    result = solve(parsed.problem, SolveOptions(workers=workers, seed=seed, time_limit_s=limit))
    elapsed = time.perf_counter() - started
    violations = len(check(parsed.problem, result.roster)) if result.roster else None
    return {
        "staff": n_staff,
        "days": days,
        "seed": seed,
        "fingerprint": fingerprint(parsed.problem),
        "status": result.status,
        "seconds": round(elapsed, 3),
        "solver_wall_time_s": round(result.stats["wall_time_s"], 3),
        "num_variables": result.stats["num_variables"],
        "num_constraints": result.stats["num_constraints"],
        "hard_violations": violations,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", default="50,100,200")
    parser.add_argument("--days", type=int, default=31)
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--limit", type=float, default=120.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    cases = []
    for size in [int(s) for s in args.sizes.split(",")]:
        for seed in range(args.seeds):
            case = run_case(size, args.days, seed, args.workers, args.limit)
            cases.append(case)
            print(json.dumps(case, ensure_ascii=False), flush=True)

    summary = []
    for size in sorted({c["staff"] for c in cases}):
        rows = [c for c in cases if c["staff"] == size]
        times = [c["seconds"] for c in rows]
        threshold = THRESHOLDS.get(size)
        ok = all(c["status"] == "feasible" and c["hard_violations"] == 0 for c in rows)
        summary.append(
            {
                "staff": size,
                "runs": len(rows),
                "all_feasible_and_valid": ok,
                "median_s": round(statistics.median(times), 3),
                "max_s": round(max(times), 3),
                "threshold_s": threshold,
                "meets_threshold": None if threshold is None else ok and max(times) <= threshold,
            }
        )

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
        },
        "ortools_version": ortools.__version__,
        "solver": {"workers": args.workers, "time_limit_s": args.limit},
        "rule_mix": "R1 + R5 + R6 (tools/synth/ward.py)",
        "summary": summary,
        "cases": cases,
    }
    for row in summary:
        print(json.dumps(row, ensure_ascii=False))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
