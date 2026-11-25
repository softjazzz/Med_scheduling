"""S30 T6 (AC-08): 52-nurse x 14-day ICU full-2B scale observation tests."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from nsched_engine.benchmarks.procurement import (
    EXPECTED_TIMING_POINT_KEYS,
    build_icu52_s30_scale_fixture,
    observe_benchmark_case,
    scenario_sha256,
)
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.solve import SolveOptions
from nsched_engine.templates.params import (
    CounterParams,
    EligibilityParams,
    PairingParams,
    TransitionMinShiftInterval,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ARTIFACT_PATH = REPO_ROOT / "docs" / "results" / "s30-icu52-scale-observation.json"

SENSITIVE_PATTERNS = (
    re.compile(r"1[3-9]\d{9}"),
    re.compile(
        r"(?:pregnancy|lactation|孕妇|怀孕|孕期|哺乳期|产假|流产|妊娠|病史|抑郁|肿瘤)", re.I
    ),
)

DELIVERED_2A_2B_KEYS = {
    "nursing_dept_locked_templates",
    "mentor_1_to_2_capacity",
    "exact_48h_night_gap",
    "cross_month_effective_night_dedup",
}


def _assert_no_sensitive_text(payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    for pattern in SENSITIVE_PATTERNS:
        assert pattern.search(text) is None, f"unexpected sensitive match {pattern.pattern}"


def test_icu52_s30_scale_fixture_structure_and_rules() -> None:
    case_a = build_icu52_s30_scale_fixture()
    case_b = build_icu52_s30_scale_fixture()

    assert case_a.scenario_id == "icu52_14d_s30_scale_fixture"
    assert case_a.evaluation_only is False
    assert case_a.provenance.overall_source == "dev_synthetic_assumption"
    assert scenario_sha256(case_a) == scenario_sha256(case_b)

    # 2A/2B items removed from deferred_to_slices; 3A items still explicitly deferred
    assert DELIVERED_2A_2B_KEYS.isdisjoint(case_a.provenance.deferred_to_slices)
    assert "joint_cross_ward_solve" in case_a.provenance.deferred_to_slices
    assert "department_total_floor" in case_a.provenance.deferred_to_slices
    assert "T05_exact_48h_night_interval" in case_a.provenance.implemented_in_engine
    assert "T06_cross_month_effective_night_cap" in case_a.provenance.implemented_in_engine
    assert "T08_mentor_1_to_2_capacity" in case_a.provenance.implemented_in_engine

    parsed_a = parse_problem(case_a.problem_payload)
    parsed_b = parse_problem(case_b.problem_payload)
    assert parsed_a.ok and parsed_a.problem is not None, parsed_a.issues
    assert parsed_b.ok and parsed_b.problem is not None, parsed_b.issues

    problem = parsed_a.problem
    assert fingerprint(problem) == fingerprint(parsed_b.problem)
    assert len(problem.staff) == 52
    assert problem.horizon.start == date(2026, 11, 2)
    assert problem.horizon.end == date(2026, 11, 15)
    assert (problem.horizon.end - problem.horizon.start).days + 1 == 14
    assert problem.model.enforce_segment_overlap is True

    # 8 interns excluded from coverage, 44 non-interns counted
    interns = [s for s in problem.staff if not s.counts_for_coverage]
    assert len(interns) == 8
    assert len(problem.staff) - len(interns) == 44

    # Route A slots present
    shift_slots = {s.code: s.slot for s in problem.shift_types}
    assert shift_slots["SB"] == "standby"
    assert shift_slots["T2"] == "oncall_tier2"
    assert shift_slots["T3"] == "oncall_tier3"
    assert any(s.state == "oncall_only" for s in problem.shift_types)

    # All S30 2B constraints are active
    params_list = list(problem.params.values())
    assert any(
        isinstance(p, PairingParams) and p.mode == "mentor" and p.max_mentees_per_mentor == 2
        for p in params_list
    )
    assert any(isinstance(p, EligibilityParams) and p.ranges is not None for p in params_list)
    assert any(
        isinstance(p, CounterParams) and p.window == "day" and p.basis == "minutes" and p.max == 720
        for p in params_list
    )
    assert any(
        isinstance(p, TransitionMinShiftInterval) and p.min_interval_hours == 48
        for p in params_list
    )
    assert any(
        isinstance(p, CounterParams)
        and p.window == "month"
        and p.include_external_published_nights is True
        and p.max == 8
        for p in params_list
    )
    assert len(problem.model.history.external_published_nights) > 0
    assert len(problem.model.history.replaced_assignment_ids) > 0

    _assert_no_sensitive_text(case_a.problem_payload)


def test_icu52_s30_scale_live_observation() -> None:
    case = build_icu52_s30_scale_fixture()
    obs = observe_benchmark_case(
        case,
        SolveOptions(time_limit_s=20.0, workers=4, seed=0),
    )

    assert obs["scenario_id"] == "icu52_14d_s30_scale_fixture"
    assert obs["staff_count"] == 52
    assert obs["horizon_days"] == 14
    assert obs["scenario_sha256"].startswith("sha256:")
    assert obs["problem_fingerprint"].startswith("sha256:")
    assert set(obs["dependencies"]) >= {"ortools", "pydantic", "python"}

    timing = obs["timing_points_s"]
    assert set(timing) == set(EXPECTED_TIMING_POINT_KEYS)
    assert timing["parse_and_validate_s"] >= 0.0
    assert timing["model_compile_s"] >= 0.0
    assert timing["solver_wall_s"] >= 0.0
    assert timing["independent_check_s"] >= 0.0
    assert timing["end_to_end_wall_s"] > 0.0

    model_size = obs["model_size"]
    assert model_size["assignment_variables"] > 0
    assert model_size["oncall_variables"] > 0
    assert model_size["model_variables_total"] > 0
    assert model_size["model_boolean_variables"] > 0
    assert model_size["model_integer_variables"] >= 0
    assert model_size["model_constraints_total"] > 0
    assert (
        isinstance(model_size["template_deltas"], list) and len(model_size["template_deltas"]) > 0
    )

    assert obs["status"] in {"optimal", "feasible", "time_limit"}
    assert obs["publishable"] is True
    assert obs["independent_hard_violations"] == 0


def test_icu52_s30_scale_observation_artifact_json() -> None:
    assert ARTIFACT_PATH.is_file(), f"missing observation artifact: {ARTIFACT_PATH}"
    artifact = json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))

    assert artifact["schema_version"] == "s30-icu52-scale-observation/v1"
    assert artifact["data_source"] == "dev_synthetic_assumption"
    assert set(artifact["dependencies"]) >= {"ortools", "pydantic", "python"}

    case = build_icu52_s30_scale_fixture()
    parsed = parse_problem(case.problem_payload)
    assert parsed.ok and parsed.problem is not None

    assert artifact["scenario_sha256"] == scenario_sha256(case)
    assert artifact["problem_fingerprint"] == fingerprint(parsed.problem)
    assert artifact["staff_count"] == 52
    assert artifact["horizon_days"] == 14

    timing = artifact["timing_points_s"]
    assert set(timing) == set(EXPECTED_TIMING_POINT_KEYS)
    assert timing["model_compile_s"] >= 0.0
    assert timing["solver_wall_s"] >= 0.0
    assert timing["independent_check_s"] >= 0.0
    assert timing["end_to_end_wall_s"] > 0.0

    model_size = artifact["model_size"]
    for key in (
        "assignment_variables",
        "oncall_variables",
        "model_variables_total",
        "model_boolean_variables",
        "model_integer_variables",
        "model_constraints_total",
        "template_deltas",
    ):
        assert key in model_size
    assert model_size["assignment_variables"] > 0
    assert model_size["oncall_variables"] > 0
    assert model_size["model_variables_total"] > 0
    assert model_size["model_constraints_total"] > 0
    assert len(model_size["template_deltas"]) > 0

    assert artifact["status"] in {"optimal", "feasible", "time_limit"}
    assert artifact["publishable"] is True
    assert artifact["independent_hard_violations"] == 0
    assert artifact["provenance"]["overall_source"] == "dev_synthetic_assumption"

    _assert_no_sensitive_text(artifact)
