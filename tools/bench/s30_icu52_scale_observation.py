"""S30 (2B) 52-nurse x 14-day ICU synthetic dev scale observation CLI (AC-08).

Usage (from repo root):
    uv run --offline --project engine python tools/bench/s30_icu52_scale_observation.py \\
        --out docs/results/s30-icu52-scale-observation.json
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
    build_icu52_s30_scale_fixture,
    observe_benchmark_case,
    runtime_dependencies,
)
from nsched_engine.solve import SolveOptions


def run_observation(
    *,
    workers: int = 8,
    seed: int = 0,
    time_limit_s: float = 30.0,
) -> dict[str, Any]:
    case = build_icu52_s30_scale_fixture()
    options = SolveOptions(
        time_limit_s=time_limit_s,
        workers=workers,
        seed=seed,
        diagnose=True,
        capture_trace=True,
    )
    obs = observe_benchmark_case(case, options)
    return {
        "schema_version": "s30-icu52-scale-observation/v1",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data_source": "dev_synthetic_assumption",
        "data_source_note": (
            "合成开发夹具（dev_synthetic_assumption），仅用于 S30 2B 完整日期约束规模观测，"
            "非院方验收输入或正式性能签收基线。"
        ),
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
        },
        **{k: v for k, v in obs.items() if k != "dependencies"},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run S30 52-nurse x 14-day ICU synthetic dev scale observation."
    )
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--time-limit", type=float, default=30.0)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = run_observation(
        workers=args.workers,
        seed=args.seed,
        time_limit_s=args.time_limit,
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
