"""Independent certification for S18 constructed roster witnesses.

The acceptance owner is the plain-Python checker.  This module deliberately
does not import the CP-SAT compiler or solver; a fixed-roster solver run is a
separate cross-check, never the source of a witness.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from typing import Any

from nsched_engine.check import evaluate
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.problem.fingerprint import canonical
from nsched_engine.problem.validate import ValidatedProblem

WITNESS_SCHEMA_VERSION = "nsched-witness/v1"
WITNESS_VERSION = "s18-constructed-witness/v1"
OBJECTIVE_TIERS = ("high", "normal", "low")
Roster = dict[tuple[str, date], str]


@dataclass(frozen=True)
class WitnessCertificate:
    case_id: str
    problem_fingerprint: str
    ruleset_fingerprint: str
    witness_version: str
    roster: Roster
    soft_measures: dict[str, int]
    objective_vector: dict[str, int]


def ruleset_fingerprint(problem: ValidatedProblem) -> str:
    """Stable identity of the complete, default-filled rule declarations."""
    payload = json.dumps(
        canonical(problem)["rules"],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _identified_problem(bundle: Mapping[str, Any]) -> ValidatedProblem:
    payload = bundle.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("benchmark input bundle has no object payload")
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"benchmark input payload is invalid: {parsed.issues!r}")
    actual = fingerprint(parsed.problem)
    expected = bundle.get("fingerprint")
    if expected != actual:
        raise ValueError(
            f"benchmark input fingerprint mismatch: expected {expected!r}, got {actual}"
        )
    return parsed.problem


def _quality(
    problem: ValidatedProblem, measures: Mapping[str, int]
) -> tuple[dict[str, int], dict[str, int]]:
    soft = {
        rule.id: measures[rule.id]
        for rule in sorted(problem.rules, key=lambda item: item.id)
        if rule.priority != "hard"
    }
    return soft, objective_vector(problem, soft)


def objective_vector(problem: ValidatedProblem, measures: Mapping[str, int]) -> dict[str, int]:
    """Return the complete tiered weighted objective for one roster's measures."""
    return {
        tier: sum(
            rule.weight * measures[rule.id] for rule in problem.rules if rule.priority == tier
        )
        for tier in OBJECTIVE_TIERS
    }


def _encode_roster(problem: ValidatedProblem, roster: Mapping[tuple[str, date], str]) -> dict:
    start = problem.horizon.start
    days = (problem.horizon.end - start).days + 1
    return {
        "start": start.isoformat(),
        "rows": {
            member.id: [
                roster[(member.id, date.fromordinal(start.toordinal() + offset))]
                for offset in range(days)
            ]
            for member in sorted(problem.staff, key=lambda item: item.id)
        },
    }


def _decode_roster(problem: ValidatedProblem, raw: object) -> Roster:
    if not isinstance(raw, Mapping):
        raise ValueError("witness roster must be an object")
    if raw.get("start") != problem.horizon.start.isoformat():
        raise ValueError("witness roster start does not match the input horizon")
    rows = raw.get("rows")
    if not isinstance(rows, Mapping):
        raise ValueError("witness roster rows must be an object")
    expected_staff = {member.id for member in problem.staff}
    if set(rows) != expected_staff:
        raise ValueError("witness roster staff set does not match the input")
    days = (problem.horizon.end - problem.horizon.start).days + 1
    roster: Roster = {}
    for staff_id in sorted(expected_staff):
        row = rows[staff_id]
        if (
            not isinstance(row, list)
            or len(row) != days
            or not all(isinstance(code, str) for code in row)
        ):
            raise ValueError(f"witness roster row for {staff_id} is not a complete shift list")
        for offset, code in enumerate(row):
            day = date.fromordinal(problem.horizon.start.toordinal() + offset)
            roster[(staff_id, day)] = code
    return roster


def make_witness_bundle(
    input_bundle: Mapping[str, Any],
    roster: Mapping[tuple[str, date], str],
    construction: Mapping[str, Any],
) -> dict[str, Any]:
    """Build a serializable witness from one independently checked roster."""
    problem = _identified_problem(input_bundle)
    evaluation = evaluate(problem, roster)
    if evaluation.violations:
        first = evaluation.violations[0]
        raise ValueError(
            f"constructed witness has {len(evaluation.violations)} hard violations; "
            f"first is {first.rule_id}: {first.message}"
        )
    soft, vector = _quality(problem, evaluation.measures)
    return {
        "schema_version": WITNESS_SCHEMA_VERSION,
        "witness_version": WITNESS_VERSION,
        "binding": {
            "case_id": input_bundle.get("case_id"),
            "problem_fingerprint": fingerprint(problem),
            "ruleset_fingerprint": ruleset_fingerprint(problem),
        },
        "construction": dict(construction),
        "roster": _encode_roster(problem, roster),
        "quality": {
            "soft_measures": soft,
            "objective_vector": vector,
        },
    }


def certify_witness(
    input_bundle: Mapping[str, Any], witness_bundle: Mapping[str, Any]
) -> WitnessCertificate:
    """Recompute and certify one frozen witness against one frozen input."""
    problem = _identified_problem(input_bundle)
    if witness_bundle.get("schema_version") != WITNESS_SCHEMA_VERSION:
        raise ValueError("unsupported witness schema version")
    if witness_bundle.get("witness_version") != WITNESS_VERSION:
        raise ValueError("unsupported witness version")
    binding = witness_bundle.get("binding")
    if not isinstance(binding, Mapping):
        raise ValueError("witness binding must be an object")
    actual_problem_fingerprint = fingerprint(problem)
    if binding.get("problem_fingerprint") != actual_problem_fingerprint:
        raise ValueError("witness problem fingerprint does not match the input")
    actual_ruleset_fingerprint = ruleset_fingerprint(problem)
    if binding.get("ruleset_fingerprint") != actual_ruleset_fingerprint:
        raise ValueError("witness ruleset fingerprint does not match the input")
    case_id = input_bundle.get("case_id")
    if not isinstance(case_id, str) or binding.get("case_id") != case_id:
        raise ValueError("witness case id does not match the input")

    roster = _decode_roster(problem, witness_bundle.get("roster"))
    evaluation = evaluate(problem, roster)
    if evaluation.violations:
        first = evaluation.violations[0]
        raise ValueError(
            f"witness has {len(evaluation.violations)} hard violations; "
            f"first is {first.rule_id}: {first.message}"
        )
    soft, vector = _quality(problem, evaluation.measures)
    quality = witness_bundle.get("quality")
    if not isinstance(quality, Mapping):
        raise ValueError("witness quality must be an object")
    if quality.get("soft_measures") != soft:
        raise ValueError("witness soft measures do not match its roster")
    if quality.get("objective_vector") != vector:
        raise ValueError("witness objective vector does not match its roster")
    return WitnessCertificate(
        case_id=case_id,
        problem_fingerprint=actual_problem_fingerprint,
        ruleset_fingerprint=actual_ruleset_fingerprint,
        witness_version=WITNESS_VERSION,
        roster=roster,
        soft_measures=soft,
        objective_vector=vector,
    )


def fixed_witness_payload(
    input_bundle: Mapping[str, Any], witness_bundle: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the input payload with every certified witness cell locked.

    This adapter is only for the secondary compiler/solver measure cross-check.
    Certification above remains independent of CP-SAT.
    """
    certificate = certify_witness(input_bundle, witness_bundle)
    raw_payload = input_bundle.get("payload")
    assert isinstance(raw_payload, Mapping)  # established by certification
    payload = deepcopy(dict(raw_payload))
    payload["fixed"] = [
        {
            "staff_id": staff_id,
            "date": day.isoformat(),
            "shift_code": code,
            "reason": "locked",
        }
        for (staff_id, day), code in sorted(certificate.roster.items())
    ]
    return payload
