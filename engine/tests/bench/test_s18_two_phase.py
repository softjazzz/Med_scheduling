"""Count-first, dates-second spike: plan, schedule variant, and original-problem rescoring."""

import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/bench"))

from s18_cases import ci_pressure_input_bundle, constructed_roster  # noqa: E402
from s18_count_relaxation import (  # noqa: E402
    CountSolveOptions,
    build_count_relaxation,
    solve_count_relaxation,
)
from s18_input import scaled_pressure_input_bundle  # noqa: E402
from s18_spike_inputs import balanced_input_bundle  # noqa: E402
from s18_two_phase import (  # noqa: E402
    PLAN_LEVELS,
    plan_sha256,
    rescore_roster,
    run_phase_one,
    schedule_variant_bundle,
    targets_from_roster,
    validate_phase_one,
    validate_schedule_variant,
    work_day_caps,
)

from nsched_engine.check import evaluate  # noqa: E402
from nsched_engine.index import ProblemIndex  # noqa: E402
from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402

ONE_WORKER = CountSolveOptions(per_call_time_limit_s=20.0, workers=1, search_seed=0)


def _problem(bundle):
    parsed = parse_problem(bundle["payload"])
    assert parsed.problem is not None, parsed.issues
    return parsed.problem


def test_non_binding_work_day_caps_keep_the_count_optimum_and_binding_caps_hold():
    relaxation = build_count_relaxation(_problem(ci_pressure_input_bundle()))
    free = solve_count_relaxation(relaxation, objective="high", options=ONE_WORKER)
    loose = solve_count_relaxation(
        relaxation,
        objective="high",
        options=ONE_WORKER,
        work_day_caps={staff_id: 62 for staff_id in relaxation.staff_ids},
    )
    assert free.proven and loose.proven
    assert loose.best_value == free.best_value
    tight = {staff_id: 7 for staff_id in relaxation.staff_ids}
    capped = solve_count_relaxation(
        relaxation, objective="high", options=ONE_WORKER, work_day_caps=tight
    )
    assert capped.solution is not None and capped.best_value is not None
    assert free.best_value is not None and capped.best_value >= free.best_value
    for staff_id in relaxation.staff_ids:
        worked = sum(
            capped.solution.counts[(staff_id, "A", day_class.id)]
            for day_class in relaxation.day_classes
        )
        assert worked <= 7
    with pytest.raises(ValueError, match="unknown staff"):
        solve_count_relaxation(
            relaxation, objective="high", options=ONE_WORKER, work_day_caps={"nobody": 1}
        )


@pytest.mark.parametrize("builder", [scaled_pressure_input_bundle, balanced_input_bundle])
def test_caps_and_minute_premise_on_the_200_person_inputs(builder):
    bundle = builder(200, 0)
    problem = _problem(bundle)
    caps = work_day_caps(problem)
    index = ProblemIndex.build(problem)
    target_shifts = (
        next(
            rule["params"]["target_minutes"]
            for rule in bundle["payload"]["rules"]
            if rule["id"] == "hours"
        )
        // 480
    )
    full = next(
        member.id
        for member in problem.staff
        if member.id in caps and index.can_work_all_horizon(member.id)
    )
    assert caps[full] == target_shifts + 1 + 1  # target, one shift of tolerance, one spare
    assert all("fixed_admin" not in member.pools for member in problem.staff if member.id in caps)
    # Premise of L-a: work shifts are 480 paid minutes and rest states pay nothing, so a
    # fixed number of work days fixes each member's T09 minutes exactly.
    for shift in problem.shift_types:
        assert shift.paid_minutes == (480 if shift.state == "work" else 0)


def test_phase_one_plan_is_independently_validated_and_tampering_is_rejected():
    bundle = ci_pressure_input_bundle()
    plan = run_phase_one(bundle, options=ONE_WORKER)
    validate_phase_one(plan, bundle)
    assert plan["capped_high"]["status"] in {"OPTIMAL", "FEASIBLE"}
    assert plan["lower_bounds"]["hours"]["proven"] is True
    for staff_id, target in plan["targets"].items():
        assert target["work_days"] <= plan["caps"][staff_id]
    bad = deepcopy(plan)
    first = sorted(bad["targets"])[0]
    bad["targets"][first]["work_days"] += 1
    with pytest.raises(ValueError):
        validate_phase_one(bad, bundle)
    bad = deepcopy(plan)
    bad["caps"][first] = 0
    with pytest.raises(ValueError):
        validate_phase_one(bad, bundle)
    bad = deepcopy(plan)
    bad["capped_high"]["best_value"] -= 1
    with pytest.raises(ValueError):
        validate_phase_one(bad, bundle)


@pytest.mark.parametrize("level", PLAN_LEVELS)
def test_schedule_variant_adds_only_namespaced_count_rules(level):
    bundle = ci_pressure_input_bundle()
    problem = _problem(bundle)
    targets = targets_from_roster(problem, constructed_roster())
    variant = schedule_variant_bundle(
        bundle, targets, level=level, plan_digest="sha256:" + "1" * 64
    )
    validate_schedule_variant(bundle, targets, variant, plan_digest="sha256:" + "1" * 64)
    added = variant["payload"]["rules"][len(bundle["payload"]["rules"]) :]
    assert (
        variant["payload"]["rules"][: len(bundle["payload"]["rules"])] == bundle["payload"]["rules"]
    )
    assert all(rule["id"].startswith("spike-") and rule["template"] == "T06" for rule in added)
    assert len(added) == len(targets) * (2 if level == "L-a" else 1)
    for tamper in ("drop", "extra", "count"):
        bad = deepcopy(variant)
        if tamper == "drop":
            bad["payload"]["rules"].pop()
        elif tamper == "extra":
            bad["payload"]["rules"].append(deepcopy(added[0]) | {"id": "spike-extra"})
        else:
            bad["payload"]["rules"][-1]["params"]["min"] += 1
        with pytest.raises(ValueError):
            validate_schedule_variant(bundle, targets, bad, plan_digest="sha256:" + "1" * 64)


def test_witness_round_trip_through_the_l_a_variant_keeps_its_original_quality():
    bundle = ci_pressure_input_bundle()
    problem = _problem(bundle)
    witness = constructed_roster()
    targets = targets_from_roster(problem, witness)
    variant = schedule_variant_bundle(
        bundle, targets, level="L-a", plan_digest=plan_sha256(targets)
    )
    result = solve(
        _problem(variant),
        SolveOptions(
            time_limit_s=10,
            workers=1,
            diagnose=False,
            hint_mode="certified_witness",
            initial_hint=witness,
        ),
    )
    assert result.publishable and result.roster is not None
    rescored = rescore_roster(bundle, result.roster)
    original = evaluate(problem, witness)
    assert rescored["hard_violations"] == 0
    # Work days and the all-date fairness counts are pinned, so the workload measure and
    # that fairness spread cannot differ from the witness's own values.
    assert rescored["soft_measures"]["hours"] == original.measures["hours"]
    assert rescored["soft_measures"]["fair-shifts"] == original.measures["fair-shifts"]
    assert targets_from_roster(problem, result.roster) == targets
