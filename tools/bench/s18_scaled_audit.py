"""Build and validate the registered S18 scaled supply-audit batch."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from s18_input import scaled_pressure_input_bundle
from s18_supply_audit import audit_input_bundle

SCALED_STAFF = (50, 100, 200)
SCALED_DATA_SEEDS = range(5)
SCHEMA_VERSION = "nsched-s18-scaled-supply-audit/v1"
COMMIT_RE = re.compile(r"[0-9a-f]{40}")


def _input_identity(input_bundle: Mapping[str, Any], staff: int) -> dict[str, Any]:
    return {
        "schema_version": input_bundle["schema_version"],
        "case_id": input_bundle["case_id"],
        "staff": staff,
        "data_seed": input_bundle["data_seed"],
        "fingerprint": input_bundle["fingerprint"],
        "generator_commit": input_bundle["generator_commit"],
        "generator": input_bundle["generator"],
    }


def _validate_source_commit(source_commit: object) -> str:
    if not isinstance(source_commit, str) or COMMIT_RE.fullmatch(source_commit) is None:
        raise ValueError("scaled supply audit source commit is invalid")
    return source_commit


def build_scaled_supply_audit_bundle(*, source_commit: str) -> dict[str, Any]:
    """Audit every registered staff/data-seed pair without invoking the solver."""
    _validate_source_commit(source_commit)
    audits: list[dict[str, Any]] = []
    for staff in SCALED_STAFF:
        for data_seed in SCALED_DATA_SEEDS:
            input_bundle = scaled_pressure_input_bundle(staff, data_seed)
            audits.append(
                {
                    "input": _input_identity(input_bundle, staff),
                    "audit": audit_input_bundle(input_bundle).to_dict(),
                }
            )
    return {
        "schema_version": SCHEMA_VERSION,
        "source_commit": source_commit,
        "audits": audits,
    }


def validate_scaled_supply_audit_bundle(bundle: Mapping[str, Any]) -> None:
    """Rebuild every registered input and audit, rejecting identity or result drift."""
    if set(bundle) != {"schema_version", "source_commit", "audits"}:
        raise ValueError("scaled supply audit has unexpected or missing fields")
    if bundle.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported scaled supply-audit schema version")
    _validate_source_commit(bundle.get("source_commit"))
    raw_audits = bundle.get("audits")
    if not isinstance(raw_audits, list):
        raise ValueError("scaled supply audits must be a list")
    expected_pairs = [
        (staff, data_seed) for staff in SCALED_STAFF for data_seed in SCALED_DATA_SEEDS
    ]
    if len(raw_audits) != len(expected_pairs):
        raise ValueError("scaled supply audit must contain all 15 registered inputs")

    for raw_entry, (staff, data_seed) in zip(raw_audits, expected_pairs, strict=True):
        if not isinstance(raw_entry, Mapping) or set(raw_entry) != {"input", "audit"}:
            raise ValueError("scaled supply audit entry is invalid")
        input_bundle = scaled_pressure_input_bundle(staff, data_seed)
        if raw_entry.get("input") != _input_identity(input_bundle, staff):
            raise ValueError("scaled supply audit input identity mismatch")
        if raw_entry.get("audit") != audit_input_bundle(input_bundle).to_dict():
            raise ValueError("scaled supply audit result mismatch")


def write_scaled_supply_audit_bundle(path: Path, bundle: Mapping[str, Any]) -> None:
    """Write one immutable UTF-8/LF audit artifact without replacing a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(bundle, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    bundle = build_scaled_supply_audit_bundle(source_commit=args.source_commit)
    validate_scaled_supply_audit_bundle(bundle)
    write_scaled_supply_audit_bundle(args.out, bundle)


if __name__ == "__main__":
    main()
