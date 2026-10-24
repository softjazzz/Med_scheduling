"""Declared S18 spike input: the 200-person case without the generator's rounding shortage.

The synthetic generator sets every rotating member's T09 target to
``round(per_day * days / n_rotating)`` shifts. The divisor counts long-absent and
newly hired members as if they worked the whole month, so at 200 staff the quotient
15.19 rounds down to 15 and the ward is short by construction (50 and 100 staff round
14.85 and 14.87 up). The balanced variant keeps every byte of the frozen payload except
that one target, which becomes ``480 * ceil(per_day * days / effective_fte)`` where
``effective_fte`` is the sum of each rotating member's workable days divided by the
horizon length (the same availability the T09 pro-rating uses).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from fractions import Fraction
from typing import Any

from s18_input import scaled_pressure_input_bundle

from nsched_engine.index import ProblemIndex
from nsched_engine.problem import StaffSelector, fingerprint, parse_problem
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_staff

BALANCED_VARIANT_KIND = "balanced_workload_target"
SHIFT_MINUTES = 480
DEMAND_RULE_IDS = ("cov-A", "cov-P", "cov-N")
WORKLOAD_RULE_ID = "hours"


def effective_fte(problem: ValidatedProblem, staff: Mapping[str, Any]) -> Fraction:
    """Workable member-days of the selected staff over the horizon length, exactly."""
    index = ProblemIndex.build(problem)
    members = resolve_staff(StaffSelector.model_validate(dict(staff)), problem)
    available = sum(
        1 for staff_id in members for day in index.dates if not index.must_rest(staff_id, day)
    )
    return Fraction(available, len(index.dates))


def balanced_shifts(*, per_day: int, days: int, fte: Fraction) -> int:
    """Shifts per full-month member so that targets jointly cover demand (rounded up)."""
    if fte <= 0:
        raise ValueError("effective FTE must be positive")
    return math.ceil(Fraction(per_day * days) / fte)


def _parsed(payload: Mapping[str, Any]) -> ValidatedProblem:
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"spike input payload is invalid: {parsed.issues!r}")
    return parsed.problem


def _rule(payload: Mapping[str, Any], rule_id: str) -> dict[str, Any]:
    matches = [rule for rule in payload["rules"] if rule["id"] == rule_id]
    if len(matches) != 1:
        raise ValueError(f"spike input needs exactly one rule {rule_id!r}")
    return matches[0]


def _balanced_target(payload: Mapping[str, Any]) -> tuple[int, Fraction]:
    problem = _parsed(payload)
    per_day = sum(int(_rule(payload, rule_id)["params"]["min"]) for rule_id in DEMAND_RULE_IDS)
    days = (problem.horizon.end - problem.horizon.start).days + 1
    fte = effective_fte(problem, _rule(payload, WORKLOAD_RULE_ID)["params"]["staff"])
    return SHIFT_MINUTES * balanced_shifts(per_day=per_day, days=days, fte=fte), fte


def _balanced_from(base: Mapping[str, Any]) -> dict[str, Any]:
    base_problem = _parsed(base["payload"])
    if base.get("fingerprint") != fingerprint(base_problem):
        raise ValueError("base input fingerprint does not match its payload")
    payload = deepcopy(dict(base["payload"]))
    target, fte = _balanced_target(payload)
    _rule(payload, WORKLOAD_RULE_ID)["params"]["target_minutes"] = target
    problem = _parsed(payload)
    generator = dict(base["generator"])
    staff = generator["staff"]
    return {
        "schema_version": base["schema_version"],
        "case_id": f"s18-balanced-{staff}-seed-{base['data_seed']}",
        "data_seed": base["data_seed"],
        "fingerprint": fingerprint(problem),
        "generator_commit": base["generator_commit"],
        "generator": generator,
        "variant": {
            "kind": BALANCED_VARIANT_KIND,
            "base_case_id": base["case_id"],
            "base_fingerprint": base["fingerprint"],
            "changed_rule_id": WORKLOAD_RULE_ID,
            "target_minutes": target,
            "effective_fte": f"{fte.numerator}/{fte.denominator}",
        },
        "payload": payload,
    }


def balanced_input_bundle(staff: int, data_seed: int) -> dict[str, Any]:
    """The frozen pressure input with only its T09 target recomputed (see module doc)."""
    return _balanced_from(scaled_pressure_input_bundle(staff, data_seed))


def validate_balanced_variant(base: Mapping[str, Any], variant: Mapping[str, Any]) -> None:
    """Accept the variant only if it is exactly the declared recomputation of ``base``."""
    if dict(variant) != _balanced_from(base):
        raise ValueError("balanced variant differs from the declared target-only change")
    other = deepcopy(dict(variant["payload"]))
    _rule(other, WORKLOAD_RULE_ID)["params"]["target_minutes"] = _rule(
        base["payload"], WORKLOAD_RULE_ID
    )["params"]["target_minutes"]
    if other != base["payload"]:  # pragma: no cover - implied by the equality above
        raise ValueError("balanced variant changes more than the workload target")
