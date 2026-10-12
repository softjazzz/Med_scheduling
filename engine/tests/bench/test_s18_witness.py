"""S18 constructed witnesses and the medium CI quality baseline."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import (  # noqa: E402
    balanced_input_bundle,
    balanced_witness_bundle,
    ci_pressure_input_bundle,
    ci_pressure_witness_bundle,
)
from s18_supply_audit import audit_workload_supply  # noqa: E402
from s18_witness import (  # noqa: E402
    certify_witness,
    fixed_witness_payload,
    objective_vector,
)

from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


def test_constructed_witness_is_bound_to_the_balanced_input() -> None:
    input_bundle = balanced_input_bundle()
    witness = balanced_witness_bundle()

    certificate = certify_witness(input_bundle, witness)

    assert certificate.case_id == "s18-balanced-30"
    assert certificate.problem_fingerprint == input_bundle["fingerprint"]
    assert certificate.witness_version == "s18-constructed-witness/v1"
    assert len(certificate.roster) == 30 * 14
    assert certificate.soft_measures == {
        "fair-shifts": 0,
        "fair-weekends": 0,
        "hours": 0,
    }
    assert certificate.objective_vector == {"high": 0, "normal": 0, "low": 0}

    wrong = deepcopy(witness)
    wrong["binding"]["problem_fingerprint"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="problem fingerprint"):
        certify_witness(input_bundle, wrong)


def test_witness_rejects_wrong_ruleset_version_and_cross_input_borrowing() -> None:
    balanced = balanced_input_bundle()
    witness = balanced_witness_bundle()

    wrong_rules = deepcopy(witness)
    wrong_rules["binding"]["ruleset_fingerprint"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="ruleset fingerprint"):
        certify_witness(balanced, wrong_rules)

    wrong_version = deepcopy(witness)
    wrong_version["witness_version"] = "s18-constructed-witness/v0"
    with pytest.raises(ValueError, match="witness version"):
        certify_witness(balanced, wrong_version)

    with pytest.raises(ValueError, match="problem fingerprint"):
        certify_witness(ci_pressure_input_bundle(), witness)

    pressure_witness = ci_pressure_witness_bundle()
    with pytest.raises(ValueError, match="problem fingerprint"):
        certify_witness(balanced, pressure_witness)


def test_witness_rejects_hard_violations_and_spliced_quality() -> None:
    input_bundle = balanced_input_bundle()
    witness = balanced_witness_bundle()

    invalid_roster = deepcopy(witness)
    invalid_roster["roster"]["rows"]["S001"][0] = "休"
    with pytest.raises(ValueError, match="hard violations"):
        certify_witness(input_bundle, invalid_roster)

    spliced_measure = deepcopy(witness)
    spliced_measure["quality"]["soft_measures"]["hours"] = 480
    with pytest.raises(ValueError, match="soft measures.*roster"):
        certify_witness(input_bundle, spliced_measure)

    spliced_vector = deepcopy(witness)
    spliced_vector["quality"]["objective_vector"]["high"] = 480
    with pytest.raises(ValueError, match="objective vector.*roster"):
        certify_witness(input_bundle, spliced_vector)


@pytest.mark.parametrize(
    ("case_name", "input_factory", "witness_factory", "expected_fingerprint", "hours"),
    [
        (
            "balanced-30",
            balanced_input_bundle,
            balanced_witness_bundle,
            "sha256:1a931d95fd85400ed7ba98dc7fbb494a00eee20062604c382d3cf628492ff064",
            0,
        ),
        (
            "ci-pressure-30",
            ci_pressure_input_bundle,
            ci_pressure_witness_bundle,
            "sha256:5b0b9c9fdd64c23511aa1845c4af463cd1a4ef771703a13f082415c0310f4bc8",
            11_520,
        ),
    ],
)
def test_frozen_constructed_input_and_witness_match_the_versioned_generators(
    case_name: str,
    input_factory,
    witness_factory,
    expected_fingerprint: str,
    hours: int,
) -> None:
    frozen_input = json.loads(
        (ROOT / "docs" / "results" / f"s18-{case_name}.json").read_text(encoding="utf-8")
    )
    frozen_witness = json.loads(
        (ROOT / "docs" / "results" / f"s18-{case_name}-witness.json").read_text(encoding="utf-8")
    )

    assert frozen_input == input_factory()
    assert frozen_witness == witness_factory()
    assert frozen_input["fingerprint"] == expected_fingerprint
    assert frozen_witness["binding"]["ruleset_fingerprint"] == (
        "sha256:dbd7753db52cadb85cf781edc0149fce10f3487326187a8f43e850556904c647"
    )
    assert frozen_witness["construction"]["solver_used"] is False
    assert frozen_witness["quality"] == {
        "soft_measures": {
            "fair-shifts": 0,
            "fair-weekends": 0,
            "hours": hours,
        },
        "objective_vector": {"high": hours, "normal": 0, "low": 0},
    }


@pytest.mark.parametrize(
    ("input_factory", "witness_factory"),
    [
        (balanced_input_bundle, balanced_witness_bundle),
        (ci_pressure_input_bundle, ci_pressure_witness_bundle),
    ],
)
def test_fully_fixed_witness_has_identical_solver_and_checker_soft_measures(
    input_factory, witness_factory
) -> None:
    input_bundle = input_factory()
    witness = witness_factory()
    certificate = certify_witness(input_bundle, witness)
    fixed_payload = fixed_witness_payload(input_bundle, witness)
    parsed = parse_problem(fixed_payload)
    assert parsed.problem is not None, parsed.issues

    result = solve(
        parsed.problem,
        SolveOptions(time_limit_s=10, workers=1, seed=0, diagnose=False),
    )

    assert result.status == "optimal"
    assert result.roster == certificate.roster
    assert result.solver_measures == certificate.soft_measures
    assert {
        rule_id: result.measures[rule_id] for rule_id in certificate.soft_measures
    } == certificate.soft_measures


def test_medium_pressure_case_cannot_regress_past_its_verified_witness_upper_bound() -> None:
    input_bundle = ci_pressure_input_bundle()
    witness = ci_pressure_witness_bundle()
    certificate = certify_witness(input_bundle, witness)
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None, parsed.issues

    audit = audit_workload_supply(parsed.problem)
    assert len(audit.workload_rules) == 1
    assert audit.workload_rules[0].lower_bound_minutes == 11_520
    assert any(member.long_absences for member in parsed.problem.staff)
    assert any(member.employment_start is not None for member in parsed.problem.staff)

    result = solve(
        parsed.problem,
        SolveOptions(time_limit_s=10, workers=1, seed=0, diagnose=False),
    )

    assert result.roster is not None, (result.status, result.message)
    assert result.status in {"optimal", "time_limit"}
    assert result.solver_measures == {
        rule_id: result.measures[rule_id] for rule_id in result.solver_measures
    }
    actual_vector = objective_vector(parsed.problem, result.measures)
    assert actual_vector["high"] <= certificate.objective_vector["high"] == 11_520
    assert actual_vector["normal"] <= certificate.objective_vector["normal"] == 0
    assert actual_vector["low"] <= certificate.objective_vector["low"] == 0
