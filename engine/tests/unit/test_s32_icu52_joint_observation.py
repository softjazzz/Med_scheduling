"""S32 T6 (AC-08): ICU 52-nurse (26+26) joint multi-ward solve observation tests."""

from __future__ import annotations

import json
from pathlib import Path

from nsched_engine.benchmarks.procurement import (
    EXPECTED_TIMING_POINT_KEYS,
    build_icu52_joint_problem,
    observe_icu52_joint,
)
from nsched_engine.problem import parse_problem
from nsched_engine.solve import SolveOptions

REPO_ROOT = Path(__file__).resolve().parents[3]
OBSERVATION_JSON = REPO_ROOT / "docs" / "results" / "s32-icu52-joint-observation.json"


def test_build_icu52_joint_problem_validates_multi_ward_structure() -> None:
    case = build_icu52_joint_problem()
    assert case.scenario_id == "icu52_14d_joint_multi_ward"
    assert case.provenance.overall_source == "dev_synthetic_assumption"

    parsed = parse_problem(case.problem_payload)
    assert parsed.ok and parsed.problem is not None, parsed.issues
    problem = parsed.problem

    assert len(problem.model.wards) == 2
    assert {w.id for w in problem.model.wards} == {"ICU-A", "ICU-B"}
    assert len(problem.staff) == 52
    assert sum(1 for s in problem.staff if s.home_ward_id == "ICU-A") == 26
    assert sum(1 for s in problem.staff if s.home_ward_id == "ICU-B") == 26
    assert any(s.support_ward_ids for s in problem.staff)
    assert any(r.template == "T14" and r.priority == "dept_balance" for r in problem.rules)


def test_observe_icu52_joint_produces_zero_violation_consistent_report() -> None:
    report = observe_icu52_joint(SolveOptions(workers=8, seed=0, time_limit_s=60.0))

    assert report["source_kind"] == "dev_synthetic_assumption"
    assert report["synthetic_dev_fixture"] is True
    assert report["staff_count"] == 52
    assert report["horizon_days"] == 14
    assert report["status"] in ("optimal", "feasible", "time_limit")
    assert report["publishable"] is True
    assert report["independent_hard_violations"] == 0
    assert report["coverage_aggregate_consistent"] is True

    timings = report["timing_points_s"]
    assert set(timings) == set(EXPECTED_TIMING_POINT_KEYS)
    assert timings["first_feasible_wall_s"] is not None
    assert timings["end_to_end_wall_s"] > 0

    assert set(report["ward_coverage_summary"]) == {"ICU-A", "ICU-B"}
    assert "dept_balance_measure" in report
    assert isinstance(report["dept_balance_measure"], int)
    assert report["dept_balance_measure"] >= 0
    assert "cross_ward_support_shifts" in report


def test_persisted_s32_icu52_joint_observation_artifact_meets_ac08() -> None:
    assert OBSERVATION_JSON.exists(), f"missing artifact {OBSERVATION_JSON}"
    doc = json.loads(OBSERVATION_JSON.read_text(encoding="utf-8"))

    assert doc["schema_version"] == "s32-icu52-joint-observation/v1"
    assert doc["source_kind"] == "dev_synthetic_assumption"
    assert doc["synthetic_dev_fixture"] is True
    assert doc["staff_count"] == 52
    assert doc["horizon_days"] == 14
    assert doc["status"] in ("optimal", "feasible", "time_limit")
    assert doc["publishable"] is True
    assert doc["independent_hard_violations"] == 0
    assert doc["coverage_aggregate_consistent"] is True
    assert set(doc["timing_points_s"]) == set(EXPECTED_TIMING_POINT_KEYS)
    assert doc["timing_points_s"]["first_feasible_wall_s"] is not None
    assert doc["model_size"]["model_variables_total"] > 0
    assert doc["model_size"]["model_constraints_total"] > 0
    assert set(doc["ward_coverage_summary"]) == {"ICU-A", "ICU-B"}
    assert "ortools" in doc["dependencies"]
    assert "pydantic" in doc["dependencies"]
    assert "python" in doc["dependencies"]
    assert str(doc["problem_fingerprint"]).startswith("sha256:")
