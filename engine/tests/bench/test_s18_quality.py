"""Independent S18 roster quality reporting."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from factories import base_problem, roster, rule, validated  # noqa: E402
from s18_cases import ci_pressure_input_bundle, ci_pressure_witness_bundle  # noqa: E402
from s18_quality import quality_report  # noqa: E402
from s18_supply_audit import audit_workload_supply  # noqa: E402
from s18_witness import certify_witness  # noqa: E402

from nsched_engine.problem import parse_problem  # noqa: E402


def test_workload_report_expands_every_staff_penalty_from_the_roster() -> None:
    input_bundle = ci_pressure_input_bundle()
    certificate = certify_witness(input_bundle, ci_pressure_witness_bundle())
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None, parsed.issues

    report = quality_report(
        parsed.problem,
        certificate.roster,
        certificate.soft_measures,
        audit_workload_supply(parsed.problem),
    )

    hours = report["workload"]["hours"]
    assert len(hours["staff"]) == 30
    assert hours["staff"]["S001"] == {
        "actual_minutes": 3_360,
        "target_minutes": 2_880,
        "tolerance_minutes": 0,
        "signed_delta_minutes": 480,
        "penalty_minutes": 480,
    }
    assert hours["staff"]["S002"]["penalty_minutes"] == 0
    assert hours["staff"]["S029"]["target_minutes"] == 0
    assert hours["staff"]["S030"]["actual_minutes"] == 1_920
    assert sum(item["penalty_minutes"] for item in hours["staff"].values()) == 11_520
    assert hours["measure_minutes"] == 11_520
    assert hours["lower_bound_minutes"] == 11_520
    assert hours["gap_to_lower_bound_minutes"] == 0
    assert hours["lower_bound_unsupported_reasons"] == []
    assert report["soft_consistency"] == {
        "matches": True,
        "solver_measures": {
            "fair-shifts": 0,
            "fair-weekends": 0,
            "hours": 11_520,
        },
        "checker_measures": {
            "fair-shifts": 0,
            "fair-weekends": 0,
            "hours": 11_520,
        },
        "objective_vector": {"high": 11_520, "normal": 0, "low": 0},
    }


def test_fairness_report_distinguishes_actual_spread_from_penalty() -> None:
    problem = validated(
        base_problem(
            horizon={"start": "2026-11-02", "end": "2026-11-06"},
            staff=[{"id": "S01"}, {"id": "S02"}],
            history={"ledgers": {"shifts": {"S01": 3, "S02": 3}}},
            rules=[
                rule(
                    "fair",
                    "T10",
                    {
                        "shifts": {"codes": ["A"]},
                        "ledger_key": "shifts",
                        "max_spread": 2,
                    },
                    priority="high",
                )
            ],
        )
    )
    cells = roster(
        "2026-11-02",
        {
            "S01": "A A A A A",
            "S02": "休 休 休 休 休",
        },
    )

    report = quality_report(
        problem,
        cells,
        {"fair": 3},
        audit_workload_supply(problem),
    )

    fair = report["fairness"]["fair"]
    assert fair["staff"] == {
        "S01": {"roster_count": 5, "ledger_offset": 3, "combined_count": 8},
        "S02": {"roster_count": 0, "ledger_offset": 3, "combined_count": 3},
    }
    assert fair["minimum"] == 3
    assert fair["maximum"] == 8
    assert fair["actual_spread"] == 5
    assert fair["max_spread"] == 2
    assert fair["penalty"] == 3


def test_unsupported_supply_bound_stays_null_with_the_auditor_reason() -> None:
    problem = validated(
        base_problem(
            horizon={"start": "2026-11-02", "end": "2026-11-02"},
            rules=[
                rule(
                    "any-work",
                    "T02",
                    {"shifts": {"states": ["work"]}, "min": 1},
                ),
                rule(
                    "hours",
                    "T09",
                    {"target_minutes": 0, "tolerance_minutes": 0},
                    priority="high",
                ),
            ],
        )
    )
    cells = roster(
        "2026-11-02",
        {
            "S01": "A",
            "S02": "休",
            "S03": "休",
            "S04": "休",
            "S05": "休",
            "S06": "休",
        },
    )

    report = quality_report(
        problem,
        cells,
        {"hours": 480},
        audit_workload_supply(problem),
    )

    hours = report["workload"]["hours"]
    assert hours["lower_bound_minutes"] is None
    assert hours["gap_to_lower_bound_minutes"] is None
    assert any(
        "any-work" in reason and "shifts" in reason
        for reason in hours["lower_bound_unsupported_reasons"]
    )


def test_solver_checker_soft_measure_mismatch_is_rejected() -> None:
    input_bundle = ci_pressure_input_bundle()
    certificate = certify_witness(input_bundle, ci_pressure_witness_bundle())
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None, parsed.issues

    with pytest.raises(ValueError, match="solver/checker soft measures"):
        quality_report(
            parsed.problem,
            certificate.roster,
            {**certificate.soft_measures, "hours": 0},
            audit_workload_supply(parsed.problem),
        )
