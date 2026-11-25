"""S28 (1C) procurement synthetic acceptance benchmarks & observer tests (AC-01..AC-04)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from nsched_engine.benchmarks.procurement import (
    EXPECTED_TIMING_POINT_KEYS,
    ProcurementMultiWardScenario,
    ScenarioProvenance,
    SourceTag,
    build_icu52_dev_projection,
    build_icu52_multi_ward_scenario,
    build_surgery80_multi_ward_scenario,
    build_surgery80_probe_case,
    build_ward30_conflict_case,
    build_ward30_feasible_case,
    observe_benchmark_case,
    ward30_history_cells,
    ward30_rule_entries,
    ward30_shift_specs,
    ward30_staff_specs,
)
from nsched_engine.check import check
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.solve import SolveOptions, solve

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCH_CLI = REPO_ROOT / "tools" / "bench" / "s28_procurement_baseline.py"

SENSITIVE_PATTERNS = (
    re.compile(r"1[3-9]\d{9}"),  # Chinese mobile phone numbers
    re.compile(r"(?:孕妇|怀孕|孕期|哺乳期|产假|流产|妊娠|病史|抑郁|肿瘤)"),
    # Common Chinese person-name patterns (excluding scheduling terms 周末/周期)
    re.compile(r"(?:张|王|李|赵|陈|刘|杨|黄|吴)[\u4e00-\u9fff]{1,2}"),
    re.compile(r"周(?!末|期)[\u4e00-\u9fff]{1,2}"),
)


def _assert_no_sensitive_text(payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    for pattern in SENSITIVE_PATTERNS:
        assert pattern.search(text) is None, (
            f"unexpected sensitive match {pattern.pattern} in {text}"
        )


# ---------------------------------------------------------------------------
# AC-01: 30-nurse cross-month feasible benchmark + deterministic witness
# ---------------------------------------------------------------------------


def test_ac01_ward30_cross_month_feasible_witness_solve_and_fingerprint() -> None:
    case_a = build_ward30_feasible_case()
    case_b = build_ward30_feasible_case()

    parsed_a = parse_problem(case_a.problem_payload)
    parsed_b = parse_problem(case_b.problem_payload)
    assert parsed_a.ok and parsed_a.problem is not None, parsed_a.issues
    assert parsed_b.ok and parsed_b.problem is not None, parsed_b.issues

    problem = parsed_a.problem
    assert problem.horizon.start == date(2026, 10, 28)
    assert problem.horizon.end == date(2026, 11, 3)
    assert len(problem.staff) == 30

    # 14-day cross-month history.tail (2026-10-14..2026-10-27) + history.ledgers
    tail_dates = {cell.date for cell in problem.model.history.tail}
    assert min(tail_dates) == date(2026, 10, 14)
    assert max(tail_dates) == date(2026, 10, 27)
    assert len(tail_dates) == 14
    assert len(problem.model.history.tail) == 30 * 14
    assert "nights" in problem.model.history.ledgers
    assert len(problem.model.history.ledgers["nights"]) == 30

    # Outer prior_month_effective_nights metadata (2026-10-01..2026-10-13) for 2B reuse
    assert len(case_a.prior_month_effective_nights) == 30
    assert all(v >= 0 for v in case_a.prior_month_effective_nights.values())

    # Reusable pure-data helpers stay aligned with the benchmark case
    assert len(ward30_staff_specs()) == 30
    assert len(ward30_shift_specs()) >= 6
    assert len(ward30_rule_entries()) >= 10
    assert len(ward30_history_cells()) == 30 * 14

    # Deterministic witness roster passes independent check with 0 hard violations
    assert case_a.witness_roster is not None
    assert len(case_a.witness_roster) == 30 * 7
    assert check(problem, case_a.witness_roster) == ()

    # Solver finds a feasible/optimal solution within 15s and independent check reports 0 violations
    result = solve(problem, SolveOptions(time_limit_s=15.0, workers=4, seed=0))
    assert result.status in {"optimal", "feasible", "time_limit"}, result.message
    assert result.publishable is True
    assert result.roster is not None
    assert result.stats["engine_wall_time_s"] <= 15.0
    assert check(problem, result.roster) == ()

    # Deterministic fingerprint across repeated constructions
    assert fingerprint(parsed_a.problem) == fingerprint(parsed_b.problem)


# ---------------------------------------------------------------------------
# AC-02: 30-nurse cross-month explainable hard-conflict benchmark
# ---------------------------------------------------------------------------


def test_ac02_ward30_cross_month_conflict_diagnosis_and_privacy() -> None:
    case = build_ward30_conflict_case()
    parsed = parse_problem(case.problem_payload)
    assert parsed.ok and parsed.problem is not None, parsed.issues

    result = solve(
        parsed.problem,
        SolveOptions(time_limit_s=15.0, workers=4, seed=0, diagnose=True),
    )
    assert result.status == "infeasible"
    assert result.roster is None
    assert result.publishable is False
    assert result.diagnosis is not None

    # Non-empty gaps pointing precisely to 2026-11-01 and cov-N-senior
    assert len(result.diagnosis.gaps) >= 1
    matching_gaps = [
        gap
        for gap in result.diagnosis.gaps
        if gap.date == date(2026, 11, 1) and gap.rule_id == "cov-N-senior"
    ]
    assert len(matching_gaps) == 1
    assert matching_gaps[0].required == 1
    assert matching_gaps[0].available == 0
    assert matching_gaps[0].shortfall == 1

    # Verified minimal conflict
    assert result.diagnosis.conflict is not None
    assert result.diagnosis.conflict.verified is True
    assert "cov-N-senior" in result.diagnosis.conflict.rule_ids

    # Serialized problem + diagnosis must contain no Chinese names, phones, or medical terms
    serialized = {
        "problem": case.problem_payload,
        "summary": result.diagnosis.summary,
        "gaps": [
            {
                "rule_id": g.rule_id,
                "business_label": g.business_label,
                "date": g.date.isoformat(),
                "shift_codes": list(g.shift_codes),
                "excluded": [(e.staff_id, e.reason) for e in g.excluded],
            }
            for g in result.diagnosis.gaps
        ],
        "conflict": {
            "rule_ids": list(result.diagnosis.conflict.rule_ids),
            "business_labels": list(result.diagnosis.conflict.business_labels),
        },
    }
    _assert_no_sensitive_text(serialized)


# ---------------------------------------------------------------------------
# AC-03: 52-nurse ICU multi-ward, 80-nurse 4-ward probe, provenance validation
# ---------------------------------------------------------------------------


def test_ac03_icu52_and_surgery80_structure_provenance_and_projection() -> None:
    icu = build_icu52_multi_ward_scenario()
    assert icu.scenario_id == "icu52_14d_multi_ward"
    assert icu.evaluation_only is False
    assert (icu.horizon.end - icu.horizon.start).days + 1 == 14
    assert icu.horizon.approval_unit_days == 7
    assert {w.code: w.staff_count for w in icu.organization.wards} == {"ICU-A": 26, "ICU-B": 26}
    assert len(icu.staff_pool) == 52
    assert icu.department_total_floor is None

    # Cross-ward float whitelist, mentor/intern/tier2/tier3/independent-night attributes
    assert any(s.floatable_wards for s in icu.staff_pool)
    assert any(s.mentor_qualified for s in icu.staff_pool)
    assert any(s.is_intern for s in icu.staff_pool)
    assert any(s.tier2_qualified for s in icu.staff_pool)
    assert any(s.tier3_qualified for s in icu.staff_pool)
    assert any(not s.independent_night_qualified for s in icu.staff_pool)

    # Slots (primary, standby, oncall_tier2, oncall_tier3) and cross-midnight 22:00-08:00 shift
    slots = {s.slot for s in icu.shift_defs}
    assert {"primary", "standby", "oncall_tier2", "oncall_tier3"}.issubset(slots)
    night_shifts = [s for s in icu.shift_defs if s.code == "N"]
    assert len(night_shifts) == 1
    assert len(night_shifts[0].segments) == 1
    seg = night_shifts[0].segments[0]
    assert seg.start.strftime("%H:%M") == "22:00"
    assert seg.end.strftime("%H:%M") == "08:00"
    assert seg.absolute_minutes() == (22 * 60, 32 * 60)

    # 80-nurse 4-ward probe fixture
    surg = build_surgery80_multi_ward_scenario()
    assert surg.scenario_id == "surgery80_4ward_probe"
    assert surg.evaluation_only is True
    assert (surg.horizon.end - surg.horizon.start).days + 1 == 14
    assert len(surg.organization.wards) == 4
    assert len(surg.staff_pool) == 80
    assert "timing_boundary" in surg.provenance.field_sources
    assert surg.provenance.field_sources["timing_boundary"].source_kind == "pending_hospital_input"

    # Missing or invalid provenance enum must be rejected by Pydantic
    raw_icu = icu.model_dump(mode="python")
    raw_missing = {k: v for k, v in raw_icu.items() if k != "provenance"}
    with pytest.raises(ValidationError):
        ProcurementMultiWardScenario.model_validate(raw_missing)

    with pytest.raises(ValidationError):
        ScenarioProvenance.model_validate(
            {
                "overall_source": "fabricated_hospital_signoff",
                "prd_refs": ["PRD-17.8"],
                "field_sources": {
                    "staff_pool": {"source_kind": "dev_synthetic_assumption", "note": "x"}
                },
            }
        )

    with pytest.raises(ValidationError):
        SourceTag.model_validate({"source_kind": "untracked_source", "note": "bad"})

    # ICU-A 26-nurse single-ward dev projection passes parse_problem(), solve(), and check()
    icu_proj = build_icu52_dev_projection()
    parsed = parse_problem(icu_proj.problem_payload)
    assert parsed.ok and parsed.problem is not None, parsed.issues
    assert len(parsed.problem.staff) == 26
    assert (parsed.problem.horizon.end - parsed.problem.horizon.start).days + 1 == 14
    result = solve(parsed.problem, SolveOptions(time_limit_s=15.0, workers=4, seed=0))
    assert result.status in {"optimal", "feasible", "time_limit"}, result.message
    assert result.roster is not None
    assert check(parsed.problem, result.roster) == ()

    # Surgery 80-nurse probe case also parses cleanly
    surg_case = build_surgery80_probe_case()
    assert surg_case.evaluation_only is True
    parsed_surg = parse_problem(surg_case.problem_payload)
    assert parsed_surg.ok and parsed_surg.problem is not None, parsed_surg.issues


# ---------------------------------------------------------------------------
# AC-04: Standardized 7-point timing observer & CLI baseline report
# ---------------------------------------------------------------------------


def test_ac04_observe_benchmark_case_and_cli_report(tmp_path: Path) -> None:
    obs_feasible = observe_benchmark_case(
        build_ward30_feasible_case(),
        SolveOptions(time_limit_s=15.0, workers=4, seed=0),
    )
    obs_conflict = observe_benchmark_case(
        build_ward30_conflict_case(),
        SolveOptions(time_limit_s=15.0, workers=4, seed=0, diagnose=True),
    )

    for obs in (obs_feasible, obs_conflict):
        assert set(obs["dependencies"]) >= {"ortools", "pydantic", "python"}
        assert obs["scenario_sha256"].startswith("sha256:")
        assert obs["problem_fingerprint"].startswith("sha256:")
        assert set(obs["timing_points_s"]) == set(EXPECTED_TIMING_POINT_KEYS)
        assert obs["model_size"]["model_variables_total"] > 0
        assert obs["model_size"]["model_constraints_total"] > 0
        assert isinstance(obs["implemented_in_engine"], list) and obs["implemented_in_engine"]
        assert isinstance(obs["deferred_to_slices"], dict) and obs["deferred_to_slices"]

    assert obs_feasible["status"] in {"optimal", "feasible", "time_limit"}
    assert obs_feasible["independent_hard_violations"] == 0
    assert obs_feasible["witness_hard_violations"] == 0
    assert obs_feasible["timing_points_s"]["diagnose_wall_s"] == 0.0
    assert obs_feasible["timing_points_s"]["first_feasible_wall_s"] is not None

    assert obs_conflict["status"] == "infeasible"
    assert obs_conflict["independent_hard_violations"] is None
    assert obs_conflict["timing_points_s"]["first_feasible_wall_s"] is None
    assert obs_conflict["diagnosis_conflict_verified"] is True

    # CLI execution produces complete JSON report
    out_file = tmp_path / "s28-baseline.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(BENCH_CLI),
            "--workers",
            "4",
            "--time-limit",
            "15",
            "--out",
            str(out_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    report = json.loads(out_file.read_text(encoding="utf-8"))
    assert set(report["dependencies"]) >= {"ortools", "pydantic", "python"}
    ids = [item["scenario_id"] for item in report["cases"]]
    assert ids == [
        "ward30_cross_month_feasible",
        "ward30_cross_month_conflict",
        "icu52_14d_dev_projection",
    ]
    for item in report["cases"]:
        assert set(item["timing_points_s"]) == set(EXPECTED_TIMING_POINT_KEYS)
        assert item["scenario_sha256"].startswith("sha256:")
        assert item["problem_fingerprint"].startswith("sha256:")
        assert item["model_size"]["model_variables_total"] > 0
        assert item["model_size"]["model_constraints_total"] > 0
