"""Scaled S18 pressure inputs and their independent supply-audit batch."""

from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_input import pressure_input_bundle, scaled_pressure_input_bundle  # noqa: E402
from s18_scaled_audit import (  # noqa: E402
    build_scaled_supply_audit_bundle,
    validate_scaled_supply_audit_bundle,
    write_scaled_supply_audit_bundle,
)


@pytest.fixture(scope="module")
def scaled_audit_bundle() -> dict:
    return build_scaled_supply_audit_bundle(source_commit="a" * 40)


def test_scaled_pressure_input_is_deterministic_for_the_same_parameters() -> None:
    first = scaled_pressure_input_bundle(staff=50, data_seed=3)
    second = scaled_pressure_input_bundle(staff=50, data_seed=3)

    assert first == second
    assert first["case_id"] == "s18-pressure-50-seed-3"
    assert first["data_seed"] == 3
    assert first["generator"]["staff"] == 50


def test_scaled_200_input_preserves_the_original_bundle_identity() -> None:
    original = pressure_input_bundle(data_seed=4)
    scaled = scaled_pressure_input_bundle(staff=200, data_seed=4)

    assert scaled == original
    assert scaled["payload"] == original["payload"]
    assert scaled["fingerprint"] == original["fingerprint"]
    assert scaled["case_id"] == "s18-pressure-200-seed-4"
    assert scaled_pressure_input_bundle(50, 4)["case_id"] != scaled["case_id"]
    assert scaled_pressure_input_bundle(100, 4)["case_id"] != scaled["case_id"]


def test_scaled_supply_audit_bundle_contains_all_registered_input_identities(
    scaled_audit_bundle: dict,
) -> None:
    bundle = scaled_audit_bundle
    assert bundle["schema_version"] == "nsched-s18-scaled-supply-audit/v1"
    assert bundle["source_commit"] == "a" * 40
    assert [
        (entry["input"]["staff"], entry["input"]["data_seed"]) for entry in bundle["audits"]
    ] == [(staff, seed) for staff in (50, 100, 200) for seed in range(5)]
    for entry in bundle["audits"]:
        identity = entry["input"]
        audit = entry["audit"]
        assert identity["case_id"] == (
            f"s18-pressure-{identity['staff']}-seed-{identity['data_seed']}"
        )
        assert audit["problem_fingerprint"] == identity["fingerprint"]


def test_scaled_supply_audit_validator_rejects_changed_input_identity(
    scaled_audit_bundle: dict,
) -> None:
    bundle = scaled_audit_bundle
    validate_scaled_supply_audit_bundle(bundle)
    changed = deepcopy(bundle)
    changed["audits"][0]["input"]["fingerprint"] = "sha256:" + "0" * 64

    with pytest.raises(ValueError, match="input identity"):
        validate_scaled_supply_audit_bundle(changed)


def test_scaled_supply_audit_validator_rejects_changed_audit_result(
    scaled_audit_bundle: dict,
) -> None:
    bundle = scaled_audit_bundle
    changed = deepcopy(bundle)
    changed["audits"][0]["audit"]["workload_rules"][0]["lower_bound_minutes"] += 1

    with pytest.raises(ValueError, match="audit result"):
        validate_scaled_supply_audit_bundle(changed)


def test_scaled_supply_audit_build_rejects_invalid_source_commit() -> None:
    with pytest.raises(ValueError, match="source commit"):
        build_scaled_supply_audit_bundle(source_commit="not-a-commit")


def test_scaled_supply_audit_writer_uses_lf_and_refuses_overwrite(
    tmp_path: Path,
) -> None:
    path = tmp_path / "supply-audit.json"
    bundle = {"example": "合成"}

    write_scaled_supply_audit_bundle(path, bundle)

    expected = b'{\n  "example": "\xe5\x90\x88\xe6\x88\x90"\n}\n'
    assert path.read_bytes() == expected
    with pytest.raises(FileExistsError):
        write_scaled_supply_audit_bundle(path, {"changed": True})
    assert path.read_bytes() == expected
