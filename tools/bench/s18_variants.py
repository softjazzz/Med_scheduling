"""Build the pre-registered S18 T13 declaration variants."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

from s18_witness import ruleset_fingerprint

from nsched_engine.problem import fingerprint, parse_problem

VariantName = Literal["none", "monthly", "rolling", "combined"]

MONTHLY_RULE: dict[str, Any] = {
    "id": "s18-full-weekend-monthly",
    "template": "T13",
    "business_label": "每月至少一个完整周末休息",
    "priority": "hard",
    "params": {
        "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
        "dates": {"weekdays": [5]},
        "window": "month",
        "min_occurrences": 1,
    },
}

ROLLING_RULE: dict[str, Any] = {
    "id": "s18-two-days-off-rolling",
    "template": "T13",
    "business_label": "任意十四天至少一次连续休息两天",
    "priority": "hard",
    "params": {
        "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
        "window": "rolling",
        "window_days": 14,
        "min_occurrences": 1,
    },
}

_RULES_BY_VARIANT: dict[VariantName, tuple[dict[str, Any], ...]] = {
    "none": (),
    "monthly": (MONTHLY_RULE,),
    "rolling": (ROLLING_RULE,),
    "combined": (MONTHLY_RULE, ROLLING_RULE),
}


def _validated_base_bundle(base_bundle: Mapping[str, Any]):
    if base_bundle.get("schema_version") != "nsched-benchmark-input/v1":
        raise ValueError("base benchmark input schema version is not v1")
    payload = base_bundle.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("base benchmark input has no object payload")
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"base benchmark input is invalid: {parsed.issues!r}")
    if fingerprint(parsed.problem) != base_bundle.get("fingerprint"):
        raise ValueError("base benchmark input fingerprint does not match its payload")
    return parsed.problem


def variant_input_bundle(base_bundle: Mapping[str, Any], variant: VariantName) -> dict[str, Any]:
    """Return one immutable problem declaration variant without mutating the base."""
    _validated_base_bundle(base_bundle)
    if variant not in _RULES_BY_VARIANT:
        raise ValueError(f"unsupported S18 T13 variant: {variant}")

    bundle = deepcopy(dict(base_bundle))
    payload = bundle["payload"]
    rules = payload["rules"]
    existing_ids = {item["id"] for item in rules}
    additions = _RULES_BY_VARIANT[variant]
    duplicate_ids = existing_ids & {item["id"] for item in additions}
    if duplicate_ids:
        raise ValueError(
            "registered T13 rule id already exists: " + ", ".join(sorted(duplicate_ids))
        )
    rules.extend(deepcopy(list(additions)))

    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"T13 variant {variant} is invalid: {parsed.issues!r}")
    base_case_id = base_bundle.get("case_id")
    if not isinstance(base_case_id, str) or not base_case_id:
        raise ValueError("base benchmark input case id must be a non-empty string")
    bundle["case_id"] = f"{base_case_id}-t13-{variant}"
    bundle["fingerprint"] = fingerprint(parsed.problem)
    bundle["variant"] = {
        "name": variant,
        "base_case_id": base_case_id,
        "base_problem_fingerprint": base_bundle["fingerprint"],
        "ruleset_fingerprint": ruleset_fingerprint(parsed.problem),
        "witness": {
            "status": "unavailable",
            "reason": "no same-input certified witness",
        },
    }
    return bundle


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    base_bundle = json.loads(args.base.read_text(encoding="utf-8"))
    if not isinstance(base_bundle, Mapping):
        raise ValueError("base benchmark input file must contain an object")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for variant in ("monthly", "rolling", "combined"):
        bundle = variant_input_bundle(base_bundle, variant)
        out = args.out_dir / f"{base_bundle['case_id']}-t13-{variant}.json"
        out.write_text(
            json.dumps(bundle, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
