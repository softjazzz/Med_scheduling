"""Immutable input identity for the S18 200-person pressure case."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "synth"))

from ward import ward  # noqa: E402

from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402

PRESSURE_CASE_START = date(2026, 12, 1)
PRESSURE_CASE_STAFF = 200
PRESSURE_CASE_DAYS = 31
PRESSURE_CASE_GENERATOR_COMMIT = "a98c874bdbc30b2a13b376fcf761cef5294185ce"


def pressure_input_bundle(data_seed: int = 0) -> dict[str, Any]:
    """Build the unchanged S02 pressure payload and its stable identity."""
    return scaled_pressure_input_bundle(PRESSURE_CASE_STAFF, data_seed)


def scaled_pressure_input_bundle(staff: int, data_seed: int) -> dict[str, Any]:
    """Build a deterministic pressure input at the requested staff scale."""
    payload = ward(
        staff,
        PRESSURE_CASE_DAYS,
        PRESSURE_CASE_START,
        seed=data_seed,
        soft=True,
    )
    parsed = parse_problem(payload)
    if parsed.problem is None:  # pragma: no cover - protects the generation CLI
        raise ValueError(f"generated pressure input is invalid: {parsed.issues!r}")
    return {
        "schema_version": "nsched-benchmark-input/v1",
        "case_id": f"s18-pressure-{staff}-seed-{data_seed}",
        "data_seed": data_seed,
        "fingerprint": fingerprint(parsed.problem),
        "generator_commit": PRESSURE_CASE_GENERATOR_COMMIT,
        "generator": {
            "path": "tools/synth/ward.py",
            "staff": staff,
            "days": PRESSURE_CASE_DAYS,
            "start": PRESSURE_CASE_START.isoformat(),
            "soft": True,
        },
        "payload": payload,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-seed", type=int, default=0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    bundle = pressure_input_bundle(data_seed=args.data_seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
