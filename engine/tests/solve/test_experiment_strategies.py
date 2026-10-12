"""S18 stage-4 solver strategy contracts."""

import pytest
from factories import base_problem, rule, validated
from ortools.sat.python import cp_model

from nsched_engine.solve import BudgetStrategy, HintMode, SolveOptions, _budget_plan, solve


def test_experiment_options_preserve_production_defaults() -> None:
    options = SolveOptions()

    assert options.budget_strategy == "current"
    assert options.hint_mode == "current_assignment"
    assert options.initial_hint is None
    assert options.optimized_rule_ids is None


def _consume_nominal_budgets(strategy: BudgetStrategy, tiers: tuple[str, ...]) -> list[float]:
    plan = _budget_plan(strategy, tiers)
    remaining = 60.0
    budgets = []
    for position in range(len(plan.calls)):
        budget = plan.budget(position, remaining)
        budgets.append(budget)
        remaining -= budget
    return budgets


def test_budget_strategies_preserve_total_wall_clock_and_prioritize_high() -> None:
    assert _consume_nominal_budgets("current", ("high", "normal")) == pytest.approx(
        [30.0, 15.0, 15.0]
    )
    high_first = _consume_nominal_budgets("high_first", ("high", "normal"))
    assert high_first == pytest.approx([60 * 2 / 9, 60 * 6 / 9, 60 * 1 / 9])
    assert sum(high_first) <= 60.0


def test_high_first_budget_falls_back_without_a_high_tier() -> None:
    assert _consume_nominal_budgets("high_first", ("normal", "low")) == pytest.approx(
        _consume_nominal_budgets("current", ("normal", "low"))
    )


def _soft_problem():
    return validated(
        base_problem(
            rules=[
                rule(
                    "cov-A",
                    "T02",
                    {"shifts": {"codes": ["A"]}, "min": 1},
                ),
                rule(
                    "prefer-A",
                    "T02",
                    {"shifts": {"codes": ["A"]}, "min": 2},
                    priority="high",
                ),
            ]
        )
    )


def _hint_sources(mode: HintMode, initial_hint=None) -> list[str]:
    result = solve(
        _soft_problem(),
        SolveOptions(
            workers=1,
            seed=0,
            diagnose=False,
            capture_trace=True,
            hint_mode=mode,
            initial_hint=initial_hint,
        ),
    )
    assert result.trace is not None
    return [call.hint_source for call in result.trace.solver_calls]


def test_hint_modes_apply_only_the_declared_source_without_fixing_cells() -> None:
    witness_result = solve(
        _soft_problem(),
        SolveOptions(workers=1, seed=0, diagnose=False),
    )
    assert witness_result.roster is not None

    assert _hint_sources("none") == ["none", "none"]
    assert _hint_sources("current_assignment") == ["none", "current_assignment"]
    assert _hint_sources("certified_witness", witness_result.roster) == [
        "certified_witness",
        "current_assignment",
    ]


@pytest.mark.parametrize("mode", ["none", "current_assignment"])
def test_non_witness_hint_modes_reject_an_initial_roster_before_cp_sat(
    monkeypatch: pytest.MonkeyPatch, mode: HintMode
) -> None:
    problem = _soft_problem()
    witness = solve(problem, SolveOptions(workers=1, diagnose=False)).roster
    assert witness is not None

    monkeypatch.setattr(
        cp_model,
        "CpSolver",
        lambda: pytest.fail("CP-SAT must not run for an invalid hint contract"),
    )
    with pytest.raises(ValueError, match="initial hint"):
        solve(problem, SolveOptions(hint_mode=mode, initial_hint=witness))


def test_certified_witness_mode_requires_a_complete_hard_valid_roster_before_cp_sat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    problem = _soft_problem()
    witness = solve(problem, SolveOptions(workers=1, diagnose=False)).roster
    assert witness is not None
    invalid_rosters = []

    incomplete = dict(witness)
    incomplete.pop(next(iter(incomplete)))
    invalid_rosters.append(incomplete)

    unknown_staff = dict(witness)
    (_, day), code = next(iter(unknown_staff.items()))
    unknown_staff[("UNKNOWN", day)] = code
    invalid_rosters.append(unknown_staff)

    unknown_shift = dict(witness)
    first_key = next(iter(unknown_shift))
    unknown_shift[first_key] = "UNKNOWN"
    invalid_rosters.append(unknown_shift)

    hard_violation = dict(witness)
    first_day = min(day for _, day in hard_violation)
    for staff_id, day in tuple(hard_violation):
        if day == first_day:
            hard_violation[(staff_id, day)] = "休"
    invalid_rosters.append(hard_violation)

    monkeypatch.setattr(
        cp_model,
        "CpSolver",
        lambda: pytest.fail("CP-SAT must not run for an invalid certified witness"),
    )
    with pytest.raises(ValueError, match="certified witness"):
        solve(problem, SolveOptions(hint_mode="certified_witness"))
    for roster in invalid_rosters:
        with pytest.raises(ValueError, match="certified witness"):
            solve(
                problem,
                SolveOptions(hint_mode="certified_witness", initial_hint=roster),
            )


def _multi_objective_problem():
    return validated(
        base_problem(
            rules=[
                rule(
                    "cov-A",
                    "T02",
                    {"shifts": {"codes": ["A"]}, "min": 1},
                ),
                rule(
                    "hours",
                    "T09",
                    {"target_minutes": 1_920, "tolerance_minutes": 0},
                    priority="high",
                ),
                rule(
                    "fair",
                    "T10",
                    {"shifts": {"codes": ["N"]}, "max_spread": 0},
                    priority="high",
                ),
                rule(
                    "wish",
                    "T11",
                    {
                        "staff": {"ids": ["S01"]},
                        "shifts": {"codes": ["P"]},
                        "kind": "prefer",
                    },
                    priority="high",
                ),
            ]
        )
    )


def test_partial_objective_keeps_full_independent_scoring() -> None:
    result = solve(
        _multi_objective_problem(),
        SolveOptions(
            workers=1,
            diagnose=False,
            capture_trace=True,
            optimized_rule_ids=frozenset({"hours"}),
        ),
    )

    assert result.publishable
    assert set(result.solver_measures) == {"hours", "fair", "wish"}
    assert {"hours", "fair", "wish"} <= set(result.measures)
    assert result.stats["objective_scope"] == "selected"
    assert result.stats["optimized_rule_count"] == 1
    assert isinstance(result.stats["optimized_rule_ids_sha256"], str)
    assert [stage.tier for stage in result.stages] == ["high"]


@pytest.mark.parametrize(
    "rule_ids",
    [frozenset(), frozenset({"missing"}), frozenset({"cov-A"})],
)
def test_partial_objective_rejects_empty_unknown_or_hard_ids_before_cp_sat(
    monkeypatch: pytest.MonkeyPatch, rule_ids: frozenset[str]
) -> None:
    monkeypatch.setattr(
        cp_model,
        "CpSolver",
        lambda: pytest.fail("CP-SAT must not run for an invalid objective scope"),
    )
    with pytest.raises(ValueError, match="optimized rule"):
        solve(
            _multi_objective_problem(),
            SolveOptions(optimized_rule_ids=rule_ids),
        )
