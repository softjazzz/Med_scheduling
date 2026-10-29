"""S18 input identity and independent workload lower-bound audit."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from factories import base_problem, rule  # noqa: E402
from s18_input import pressure_input_bundle  # noqa: E402
from s18_supply_audit import audit_input_bundle, audit_workload_supply  # noqa: E402

from nsched_engine.problem import parse_problem  # noqa: E402


def _audit(payload: dict):
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    report = audit_workload_supply(parsed.problem)
    assert len(report.workload_rules) == 1
    return report.workload_rules[0]


def test_pressure_input_is_deterministic_and_identified_by_data_seed() -> None:
    first = pressure_input_bundle(data_seed=0)
    second = pressure_input_bundle(data_seed=0)

    assert first == second
    assert first["schema_version"] == "nsched-benchmark-input/v1"
    assert first["case_id"] == "s18-pressure-200-seed-0"
    assert first["data_seed"] == 0
    assert "seed" not in first
    assert "search_seed" not in first
    assert first["fingerprint"] == (
        "sha256:3399fa14adc070ad15e979510cc44ee937cd4890fdb2988e1b70b52fa74a5eb3"
    )
    assert first["generator_commit"] == "a98c874bdbc30b2a13b376fcf761cef5294185ce"
    assert first["generator"] == {
        "path": "tools/synth/ward.py",
        "staff": 200,
        "days": 31,
        "start": "2026-12-01",
        "soft": True,
    }


def test_frozen_pressure_input_matches_the_generator_exactly() -> None:
    path = ROOT / "docs" / "results" / "s18-pressure-200-seed-0.json"

    frozen = json.loads(path.read_text(encoding="utf-8"))

    assert frozen == pressure_input_bundle(data_seed=0)


def test_frozen_pressure_inputs_cover_the_planned_data_seeds_exactly() -> None:
    for data_seed in range(5):
        path = ROOT / "docs" / "results" / f"s18-pressure-200-seed-{data_seed}.json"

        frozen = json.loads(path.read_text(encoding="utf-8"))

        assert frozen == pressure_input_bundle(data_seed=data_seed)


def test_input_bundle_fingerprint_is_checked_before_audit() -> None:
    bundle = deepcopy(pressure_input_bundle(data_seed=0))
    bundle["fingerprint"] = "sha256:" + "0" * 64

    try:
        audit_input_bundle(bundle)
    except ValueError as exc:
        assert "fingerprint" in str(exc)
    else:  # pragma: no cover - assertion form keeps the public exception visible
        raise AssertionError("fingerprint mismatch was accepted")


def test_seed_zero_supply_audit_reproduces_the_workload_lower_bound() -> None:
    bundle = pressure_input_bundle(data_seed=0)
    parsed = parse_problem(bundle["payload"])
    assert parsed.problem is not None, parsed.issues

    report = audit_workload_supply(parsed.problem)

    assert report.schema_version == "nsched-supply-audit/v1"
    assert report.problem_fingerprint == bundle["fingerprint"]
    assert len(report.workload_rules) == 1
    hours = report.workload_rules[0]
    assert hours.rule_id == "hours"
    assert hours.supported is True
    assert hours.unsupported_reasons == ()
    assert hours.required_minutes == 1_443_360
    assert hours.target_minutes == 1_330_839
    assert hours.effective_tolerance_minutes == 91_200
    assert hours.lower_bound_minutes == 21_321
    assert len(hours.coverage_requirements) == 31 * 3
    assert sum(item.required_minutes for item in hours.coverage_requirements) == 1_443_360
    assert len(hours.staff_capacity) == 198
    assert sum(not item.can_contribute for item in hours.staff_capacity) == 8

    serialized = cast(dict[str, Any], report.to_dict())
    assert json.loads(json.dumps(serialized, ensure_ascii=False)) == serialized
    serialized_hours = serialized["workload_rules"][0]
    assert serialized_hours["lower_bound_minutes"] == 21_321
    assert serialized_hours["coverage_requirements"][0]["day"] == "2026-12-01"
    first_night = next(
        item
        for item in serialized_hours["coverage_requirements"]
        if item["day"] == "2026-12-01" and item["shift_code"] == "N"
    )
    assert first_night["rule_ids"] == ["cov-N", "cov-N-senior"]


def test_frozen_supply_audit_matches_the_independent_auditor() -> None:
    bundle = pressure_input_bundle(data_seed=0)
    expected = audit_input_bundle(bundle).to_dict()
    path = ROOT / "docs" / "results" / "s18-supply-audit-200-seed-0.json"

    frozen = json.loads(path.read_text(encoding="utf-8"))

    assert frozen == expected


def test_overlapping_total_and_qualification_coverage_is_not_double_counted() -> None:
    payload = base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-02"},
        staff=[
            {"id": "S01", "labels": ["N1"]},
            {"id": "S02", "labels": ["N1"]},
            {"id": "S03", "labels": ["N3"]},
        ],
        rules=[
            rule("all-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}),
            rule(
                "senior-A",
                "T02",
                {
                    "staff": {"labels_any": ["N3"]},
                    "shifts": {"codes": ["A"]},
                    "min": 1,
                },
            ),
            rule(
                "hours",
                "T09",
                {"target_minutes": 0, "tolerance_minutes": 0},
                priority="high",
            ),
        ],
    )

    hours = _audit(payload)

    assert hours.supported is True
    assert hours.required_minutes == 960
    assert len(hours.coverage_requirements) == 1
    assert hours.coverage_requirements[0].rule_ids == ("all-A", "senior-A")


def test_multi_shift_coverage_is_reported_as_unsupported_instead_of_guessed() -> None:
    payload = base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-02"},
        rules=[
            rule("any-work", "T02", {"shifts": {"states": ["work"]}, "min": 1}),
            rule(
                "hours",
                "T09",
                {"target_minutes": 0, "tolerance_minutes": 0},
                priority="high",
            ),
        ],
    )

    hours = _audit(payload)

    assert hours.supported is False
    assert hours.required_minutes is None
    assert hours.lower_bound_minutes is None
    assert any("any-work" in reason and "shifts" in reason for reason in hours.unsupported_reasons)


def test_fixed_work_is_counted_and_fixed_outsider_cannot_hide_scoped_demand() -> None:
    payload = base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-02"},
        staff=[{"id": "S01"}, {"id": "S02"}],
        fixed=[
            {
                "staff_id": "S02",
                "date": "2026-11-02",
                "shift_code": "休",
                "reason": "locked",
            },
            {
                "staff_id": "S01",
                "date": "2026-11-02",
                "shift_code": "A",
                "reason": "locked",
            },
        ],
        rules=[
            rule("all-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
            rule(
                "hours",
                "T09",
                {
                    "staff": {"ids": ["S01"]},
                    "target_minutes": 0,
                    "tolerance_minutes": 0,
                },
                priority="high",
            ),
        ],
    )

    hours = _audit(payload)

    assert hours.required_minutes == 480
    assert hours.lower_bound_minutes == 480
    assert hours.coverage_requirements[0].rule_ids == ("all-A", "fixed")


def test_fixed_work_that_conflicts_with_structural_rest_marks_audit_unsupported() -> None:
    payload = base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-02"},
        staff=[
            {"id": "S01"},
            {
                "id": "S02",
                "long_absences": [{"start": "2026-11-01", "end": "2026-11-30"}],
            },
        ],
        fixed=[
            {
                "staff_id": "S02",
                "date": "2026-11-02",
                "shift_code": "A",
                "reason": "locked",
            }
        ],
        rules=[
            rule(
                "hours",
                "T09",
                {
                    "staff": {"ids": ["S01"]},
                    "target_minutes": 0,
                    "tolerance_minutes": 0,
                },
                priority="high",
            )
        ],
    )

    hours = _audit(payload)

    assert hours.supported is False
    assert any("fixed" in reason and "S02" in reason for reason in hours.unsupported_reasons)


def test_only_staff_with_real_work_capacity_receive_tolerance() -> None:
    payload = base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-03"},
        staff=[
            {
                "id": "S01",
                "long_absences": [{"start": "2026-11-01", "end": "2026-11-30"}],
            },
            {"id": "S02", "employment_start": "2026-11-03"},
            {"id": "S03"},
        ],
        rules=[
            rule(
                "S03-no-work",
                "T03",
                {"staff": {"ids": ["S03"]}, "shifts": {"states": ["work"]}},
            ),
            rule(
                "hours",
                "T09",
                {"target_minutes": 960, "tolerance_minutes": 480},
                priority="high",
            ),
        ],
    )

    hours = _audit(payload)

    assert [
        (item.staff_id, item.target_minutes, item.can_contribute) for item in hours.staff_capacity
    ] == [
        ("S01", 0, False),
        ("S02", 480, True),
        ("S03", 960, False),
    ]
    assert hours.target_minutes == 1_440
    assert hours.effective_tolerance_minutes == 480


def test_infeasible_hard_coverage_is_not_reported_as_a_supported_lower_bound() -> None:
    payload = base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-02"},
        staff=[
            {"id": "S01"},
            {
                "id": "S02",
                "long_absences": [{"start": "2026-11-01", "end": "2026-11-30"}],
            },
        ],
        rules=[
            rule(
                "absent-only",
                "T02",
                {
                    "staff": {"ids": ["S02"]},
                    "shifts": {"codes": ["A"]},
                    "min": 1,
                },
            ),
            rule(
                "hours",
                "T09",
                {
                    "staff": {"ids": ["S01"]},
                    "target_minutes": 0,
                    "tolerance_minutes": 0,
                },
                priority="high",
            ),
        ],
    )

    hours = _audit(payload)

    assert hours.supported is False
    assert any(
        "absent-only" in reason and date(2026, 11, 2).isoformat() in reason
        for reason in hours.unsupported_reasons
    )
