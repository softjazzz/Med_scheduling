"""S28 (1C) procurement synthetic acceptance benchmark baseline CLI.

Usage (from repo root):
    uv run --project engine python tools/bench/s28_procurement_baseline.py \\
        --out docs/results/s28-stage1-procurement-baseline.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nsched_engine.benchmarks.procurement import (
    ProcurementBenchmarkCase,
    build_icu52_dev_projection,
    build_icu52_multi_ward_scenario,
    build_surgery80_multi_ward_scenario,
    build_surgery80_probe_case,
    build_ward30_conflict_case,
    build_ward30_feasible_case,
    observe_benchmark_case,
    runtime_dependencies,
    scenario_sha256,
)
from nsched_engine.solve import SolveOptions


def run_baseline(
    *,
    workers: int = 8,
    seed: int = 0,
    time_limit_s: float = 15.0,
    include_probe_80: bool = False,
) -> dict[str, Any]:
    cases: list[ProcurementBenchmarkCase] = [
        build_ward30_feasible_case(),
        build_ward30_conflict_case(),
        build_icu52_dev_projection(),
    ]
    if include_probe_80:
        cases.append(build_surgery80_probe_case())

    options = SolveOptions(
        time_limit_s=time_limit_s,
        workers=workers,
        seed=seed,
        diagnose=True,
        capture_trace=True,
    )
    observations: list[dict[str, Any]] = []
    for case in cases:
        obs = observe_benchmark_case(case, options)
        observations.append(obs)

    icu_multi = build_icu52_multi_ward_scenario()
    surg_multi = build_surgery80_multi_ward_scenario()
    multi_ward_contracts = [
        {
            "scenario_id": icu_multi.scenario_id,
            "evaluation_only": icu_multi.evaluation_only,
            "scenario_sha256": scenario_sha256(icu_multi),
            "wards": [w.model_dump(mode="json") for w in icu_multi.organization.wards],
            "staff_count": len(icu_multi.staff_pool),
            "horizon_days": (icu_multi.horizon.end - icu_multi.horizon.start).days + 1,
            "provenance": icu_multi.provenance.model_dump(mode="json"),
        },
        {
            "scenario_id": surg_multi.scenario_id,
            "evaluation_only": surg_multi.evaluation_only,
            "scenario_sha256": scenario_sha256(surg_multi),
            "wards": [w.model_dump(mode="json") for w in surg_multi.organization.wards],
            "staff_count": len(surg_multi.staff_pool),
            "horizon_days": (surg_multi.horizon.end - surg_multi.horizon.start).days + 1,
            "provenance": surg_multi.provenance.model_dump(mode="json"),
        },
    ]

    return {
        "schema_version": "s28-procurement-baseline/v1",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dependencies": runtime_dependencies(),
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "cpu_count": os.cpu_count(),
        },
        "solver_options": {
            "workers": workers,
            "seed": seed,
            "time_limit_s": time_limit_s,
            "include_probe_80": include_probe_80,
        },
        "multi_ward_contracts": multi_ward_contracts,
        "cases": observations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run S28 procurement synthetic baseline suite.")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--time-limit", type=float, default=15.0)
    parser.add_argument("--include-probe-80", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = run_baseline(
        workers=args.workers,
        seed=args.seed,
        time_limit_s=args.time_limit,
        include_probe_80=args.include_probe_80,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
