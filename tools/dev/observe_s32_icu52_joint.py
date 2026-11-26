"""S32 T6 (AC-08): Serial ICU 52-nurse (26+26) multi-ward joint solve observation CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from nsched_engine.benchmarks.procurement import observe_icu52_joint
from nsched_engine.solve import SolveOptions

DEFAULT_OUT = (
    Path(__file__).resolve().parents[2] / "docs" / "results" / "s32-icu52-joint-observation.json"
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run S32 ICU 52-nurse (26+26) multi-ward joint solve observation."
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSON path")
    parser.add_argument("--workers", type=int, default=8, help="CP-SAT workers")
    parser.add_argument("--seed", type=int, default=0, help="CP-SAT random seed")
    parser.add_argument("--time-limit", type=float, default=30.0, help="Time limit in seconds")
    args = parser.parse_args()

    options = SolveOptions(workers=args.workers, seed=args.seed, time_limit_s=args.time_limit)
    report = observe_icu52_joint(options)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    timings = report["timing_points_s"]
    print(
        f"S32 ICU52 joint observation saved to {args.out}\n"
        f"  status={report['status']} publishable={report['publishable']} "
        f"hard_violations={report['independent_hard_violations']} "
        f"consistent={report['coverage_aggregate_consistent']}\n"
        f"  vars={report['model_size']['model_variables_total']} "
        f"constraints={report['model_size']['model_constraints_total']} "
        f"float_shifts={report['cross_ward_support_shifts']} "
        f"T14={report['dept_balance_measure']}\n"
        f"  compile={timings['model_compile_s']}s "
        f"first_feasible={timings['first_feasible_wall_s']}s "
        f"solver={timings['solver_wall_s']}s "
        f"e2e={timings['end_to_end_wall_s']}s"
    )
    return 0 if report["publishable"] and report["independent_hard_violations"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
