"""Full-incumbent hints through real public solve and independent evaluation."""

from __future__ import annotations

import re
import sys
import time
from dataclasses import asdict
from itertools import count
from pathlib import Path

import pytest
from factories import base_problem, rule, validated

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_cases import ci_pressure_input_bundle  # noqa: E402
from s18_observe import build_run_bundle, validate_run_bundle  # noqa: E402

from nsched_engine.check import evaluate  # noqa: E402
from nsched_engine.problem import fingerprint, parse_problem  # noqa: E402
from nsched_engine.solve import HintMode, SolveOptions, solve  # noqa: E402


def auxiliary_problem():
    return validated(
        base_problem(
            rules=[
                rule("coverage", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
                rule(
                    "hours",
                    "T09",
                    {"target_minutes": 480, "tolerance_minutes": 0},
                    priority="high",
                ),
                rule(
                    "fair",
                    "T10",
                    {"shifts": {"codes": ["A"]}, "max_spread": 1},
                    priority="high",
                    weight=60,
                ),
                rule(
                    "wish",
                    "T11",
                    {
                        "staff": {"ids": ["S01"]},
                        "shifts": {"codes": ["A"]},
                        "dates": {"dates": ["2026-11-02"]},
                        "kind": "prefer",
                    },
                    priority="normal",
                ),
            ]
        )
    )


def test_full_solution_hint_includes_auxiliary_variables_and_successful_solution_chain() -> None:
    problem = auxiliary_problem()
    result = solve(
        problem,
        SolveOptions(
            workers=1,
            seed=0,
            diagnose=False,
            capture_trace=True,
            hint_mode="current_solution",
        ),
    )

    assert result.publishable and result.status == "optimal"
    assert result.roster is not None
    evaluation = evaluate(problem, result.roster)
    assert not evaluation.violations
    assert result.solver_measures == {
        rule.id: evaluation.measures[rule.id] for rule in problem.rules if rule.priority != "hard"
    }
    # Seven required A shifts, six one-shift targets: one unavoidable extra shift.
    assert result.stages[0].objective == 480
    assert result.trace is not None
    model = result.trace.model_samples[0]
    assert {"T09", "T10", "T11"} <= {
        delta.template for delta in model.template_deltas if delta.model_variables_total > 0
    }
    assert model.model_variables_total > model.assignment_variables
    calls = [asdict(call) for call in result.trace.solver_calls]
    assert [call["hint_source"] for call in calls] == [
        "none",
        "current_solution",
        "current_solution",
    ]
    assert calls[0]["hint_variable_count"] == 0
    assert calls[0]["hint_sha256"] is None
    for previous, current in zip(calls, calls[1:], strict=False):
        assert current["hint_variable_count"] == model.model_variables_total
        assert current["hint_sha256"] == previous["solution_sha256"]
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", call["solution_sha256"]) for call in calls)


@pytest.mark.parametrize("mode", ["none", "current_assignment", "certified_witness"])
def test_existing_hint_modes_keep_assignment_counts_without_full_solution_hashes(
    mode: HintMode,
) -> None:
    problem = auxiliary_problem()
    initial_hint = None
    if mode == "certified_witness":
        witness = solve(problem, SolveOptions(workers=1, seed=0, diagnose=False))
        assert witness.publishable and witness.roster is not None
        initial_hint = witness.roster
    result = solve(
        problem,
        SolveOptions(
            workers=1,
            seed=0,
            diagnose=False,
            capture_trace=True,
            hint_mode=mode,
            initial_hint=initial_hint,
        ),
    )

    assert result.publishable and result.roster is not None
    assert not evaluate(problem, result.roster).violations
    assert result.trace is not None
    calls = result.trace.solver_calls
    assignment_count = result.trace.model_samples[0].assignment_variables
    if mode == "none":
        assert [call.hint_source for call in calls] == ["none"] * 3
        assert [call.hint_variable_count for call in calls] == [0] * 3
    else:
        first_source = "certified_witness" if initial_hint is not None else "none"
        first_count = assignment_count if initial_hint is not None else 0
        assert [call.hint_source for call in calls] == [
            first_source,
            "current_assignment",
            "current_assignment",
        ]
        assert [call.hint_variable_count for call in calls] == [
            first_count,
            assignment_count,
            assignment_count,
        ]
    assert all(call.hint_sha256 is None and call.solution_sha256 is None for call in calls)


def test_full_solution_hint_rejects_an_external_initial_roster() -> None:
    problem = auxiliary_problem()
    witness = solve(problem, SolveOptions(workers=1, seed=0, diagnose=False))
    assert witness.publishable and witness.roster is not None

    with pytest.raises(ValueError, match="initial hint"):
        solve(
            problem,
            SolveOptions(hint_mode="current_solution", initial_hint=witness.roster),
        )


def test_full_hint_constant_high_tier_keeps_model_variables_stable():
    problem = validated(
        base_problem(
            rules=[
                rule("no-A", "T03", {"staff": {}, "shifts": {"codes": ["A"]}}),
                rule("want-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1}, priority="high"),
                rule("want-P", "T02", {"shifts": {"codes": ["P"]}, "min": 1}, priority="normal"),
            ]
        )
    )
    options = SolveOptions(
        workers=1, diagnose=False, capture_trace=True, hint_mode="current_solution"
    )
    result = solve(problem, options)
    assert result.status == "optimal" and result.publishable
    assert result.roster is not None and not evaluate(problem, result.roster).violations
    assert [stage.objective for stage in result.stages] == [7, 0]
    assert result.trace is not None
    assert len({sample.model_variables_total for sample in result.trace.model_samples}) == 1
    bundle = {
        "schema_version": "nsched-benchmark-input/v1",
        "case_id": "full-hint-constant-high",
        "data_seed": 0,
        "fingerprint": fingerprint(problem),
        "payload": problem.model.model_dump(mode="json"),
    }
    observed = build_run_bundle(bundle, result, options, source_commit="a" * 40)
    validate_run_bundle(bundle, observed)


def test_real_unknown_tier_preserves_last_full_solution_for_next_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    input_bundle = ci_pressure_input_bundle()
    for item in input_bundle["payload"]["rules"]:
        if item["id"] == "fair-weekends":
            item["priority"] = "normal"
    parsed = parse_problem(input_bundle["payload"])
    assert parsed.problem is not None
    input_bundle["case_id"] = "s18-full-hint-unknown-carry-30"
    input_bundle["fingerprint"] = fingerprint(parsed.problem)
    options = SolveOptions(
        time_limit_s=10,
        workers=1,
        seed=0,
        diagnose=False,
        capture_trace=True,
        hint_mode="current_solution",
    )
    reads = count()
    # Start/deadline/build-start/build-end/feasibility budget see 100; both later
    # tiers see an exhausted budget. Only this Python clock changes: CP-SAT is
    # real and retains its real 1ms minimum. A non-UNKNOWN result must fail here.
    with monkeypatch.context() as clock_patch:
        clock_patch.setattr(time, "monotonic", lambda: 100.0 if next(reads) < 5 else 111.0)
        result = solve(parsed.problem, options)

    assert result.publishable and result.status == "time_limit"
    assert result.roster is not None
    assert not evaluate(parsed.problem, result.roster).violations
    assert result.trace is not None
    feasibility, high, normal = result.trace.solver_calls
    assert feasibility.cp_sat_status in ("OPTIMAL", "FEASIBLE")
    assert feasibility.budget_s == 5
    assert high.tier == "high" and high.cp_sat_status == "UNKNOWN"
    assert high.budget_s == normal.budget_s == 0
    assert high.solution_sha256 is None
    assert high.hint_sha256 == normal.hint_sha256 == feasibility.solution_sha256
    assert feasibility.solution_sha256 is not None
    total_count = result.trace.model_samples[0].model_variables_total
    assert high.hint_variable_count == normal.hint_variable_count == total_count
    high_snapshot = next(snapshot for snapshot in result.trace.snapshots if snapshot.tier == "high")
    assert high_snapshot.source == "carried_forward"
    bundle = build_run_bundle(input_bundle, result, options, source_commit="a" * 40)
    validate_run_bundle(input_bundle, bundle)
