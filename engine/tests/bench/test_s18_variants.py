"""S18 stage-4 T13 input variant contracts."""

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_variants import (  # noqa: E402
    MONTHLY_RULE,
    ROLLING_RULE,
    variant_input_bundle,
)

from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402


@pytest.fixture(scope="module")
def base_bundle() -> dict:
    return json.loads(
        (ROOT / "docs" / "results" / "s18-pressure-200-seed-0.json").read_text(encoding="utf-8")
    )


def test_t13_variants_change_only_the_declared_rules_and_identity(base_bundle) -> None:
    original = deepcopy(base_bundle)
    variants = {
        name: variant_input_bundle(base_bundle, name)
        for name in ("none", "monthly", "rolling", "combined")
    }

    assert base_bundle == original
    assert variants["none"]["payload"] == base_bundle["payload"]
    assert variants["none"]["fingerprint"] == base_bundle["fingerprint"]
    base_rules = base_bundle["payload"]["rules"]
    assert variants["monthly"]["payload"]["rules"] == [*base_rules, MONTHLY_RULE]
    assert variants["rolling"]["payload"]["rules"] == [*base_rules, ROLLING_RULE]
    assert variants["combined"]["payload"]["rules"] == [
        *base_rules,
        MONTHLY_RULE,
        ROLLING_RULE,
    ]

    assert len({bundle["fingerprint"] for bundle in variants.values()}) == 4
    assert len({bundle["variant"]["ruleset_fingerprint"] for bundle in variants.values()}) == 4
    for name, bundle in variants.items():
        assert bundle["case_id"].endswith(f"-t13-{name}")
        assert bundle["variant"]["name"] == name
        assert bundle["variant"]["witness"] == {
            "status": "unavailable",
            "reason": "no same-input certified witness",
        }
        parsed = parse_problem(bundle["payload"])
        assert parsed.problem is not None
        assert fingerprint(parsed.problem) == bundle["fingerprint"]


def test_t13_variant_builder_rejects_an_existing_registered_rule_id(base_bundle) -> None:
    duplicate = deepcopy(base_bundle)
    duplicate["payload"]["rules"].append(deepcopy(MONTHLY_RULE))
    parsed = parse_problem(duplicate["payload"])
    assert parsed.problem is not None
    duplicate["fingerprint"] = fingerprint(parsed.problem)

    with pytest.raises(ValueError, match="already exists"):
        variant_input_bundle(duplicate, "monthly")
