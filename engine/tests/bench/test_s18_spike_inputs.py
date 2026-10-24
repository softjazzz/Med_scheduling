"""The balanced 200-person variant changes only the T09 target, by a stated formula."""

import sys
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

from s18_input import scaled_pressure_input_bundle  # noqa: E402
from s18_spike_inputs import (  # noqa: E402
    balanced_input_bundle,
    balanced_shifts,
    effective_fte,
    validate_balanced_variant,
)

from nsched_engine.problem import parse_problem  # noqa: E402


def _tiny_problem():
    """Ten days; one full member, one absent for days 1-5, one hired on day 8."""
    payload = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-01", "end": "2026-12-10"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "paid_minutes": 480,
                "segments": [{"start": "08:00", "end": "16:00"}],
            },
            {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]},
        ],
        "staff": [
            {"id": "S001", "pools": ["rotating"]},
            {
                "id": "S002",
                "pools": ["rotating"],
                "long_absences": [{"start": "2026-11-01", "end": "2026-12-05"}],
            },
            {"id": "S003", "pools": ["rotating"], "employment_start": "2026-12-08"},
            {"id": "S004", "pools": ["fixed_admin"]},
        ],
        "rules": [],
        "fixed": [],
    }
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    return parsed.problem


def test_effective_fte_counts_only_days_each_rotating_member_can_work():
    # 10 + 5 + 3 available days over a 10-day horizon; the admin member is out of scope.
    assert effective_fte(_tiny_problem(), {"pools_any": ["rotating"]}) == Fraction(18, 10)


def test_balanced_shifts_rounds_up_the_exact_quotient():
    # 2 people per day for 10 days over 1.8 FTE is 11.1 shifts each: round up, never down.
    assert balanced_shifts(per_day=2, days=10, fte=Fraction(18, 10)) == 12
    assert balanced_shifts(per_day=9, days=10, fte=Fraction(9, 1)) == 10


def test_balanced_variant_differs_from_the_frozen_case_only_in_the_workload_target():
    base = scaled_pressure_input_bundle(200, 0)
    first = balanced_input_bundle(200, 0)
    assert first == balanced_input_bundle(200, 0)
    assert first["case_id"] == "s18-balanced-200-seed-0"
    assert first["fingerprint"] != base["fingerprint"]
    assert first["variant"]["base_fingerprint"] == base["fingerprint"]
    hours = [rule for rule in first["payload"]["rules"] if rule["id"] == "hours"]
    assert hours[0]["params"]["target_minutes"] == first["variant"]["target_minutes"]
    assert first["variant"]["target_minutes"] % 480 == 0
    assert first["variant"]["target_minutes"] > 7200  # the frozen case rounds 15.19 down to 15
    restored = deepcopy(first["payload"])
    restored_hours = next(rule for rule in restored["rules"] if rule["id"] == "hours")
    restored_hours["params"]["target_minutes"] = 7200
    assert restored == base["payload"]
    validate_balanced_variant(base, first)


@pytest.mark.parametrize(
    "tamper",
    ["other_rule", "target", "staff", "fingerprint", "base_identity"],
)
def test_balanced_variant_validator_rejects_any_undeclared_change(tamper):
    base = scaled_pressure_input_bundle(200, 0)
    bad = balanced_input_bundle(200, 0)
    if tamper == "other_rule":
        next(rule for rule in bad["payload"]["rules"] if rule["id"] == "cov-A")["params"][
            "min"
        ] -= 1
    elif tamper == "target":
        next(rule for rule in bad["payload"]["rules"] if rule["id"] == "hours")["params"][
            "target_minutes"
        ] += 480
    elif tamper == "staff":
        bad["payload"]["staff"].pop()
    elif tamper == "fingerprint":
        bad["fingerprint"] = "sha256:" + "0" * 64
    else:
        bad["variant"]["base_fingerprint"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError):
        validate_balanced_variant(base, bad)
