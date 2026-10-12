"""Compilation + feasibility solving (S01 AC-05 .. AC-19)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from factories import base_problem, rule, staff, validated
from ortools.sat.python import cp_model

import nsched_engine.solve as solve_module
from nsched_engine.check import Evaluation, Violation, check
from nsched_engine.compile import ModelBuilder
from nsched_engine.solve import SolveOptions, solve

DET = SolveOptions(workers=1, seed=7, time_limit_s=20, diagnose=False)  # diagnosis: phase 5


def solved(payload: dict[str, Any], options: SolveOptions = DET):
    problem = validated(payload)
    result = solve(problem, options)
    return problem, result


def assert_feasible(payload: dict[str, Any]) -> dict:
    problem, result = solved(payload)
    assert result.status == "feasible", (result.status, result.message)
    assert result.publishable is True
    assert result.roster is not None
    assert check(problem, result.roster) == ()
    return result.roster


def test_feasible_roster_is_complete_and_valid() -> None:
    problem, result = solved(base_problem())

    assert result.status == "feasible"
    assert result.roster is not None
    assert set(result.roster) == {
        (s.id, problem.horizon.start + timedelta(days=i)) for s in problem.staff for i in range(7)
    }
    assert check(problem, result.roster) == ()
    assert result.violations == ()
    assert result.stats["num_variables"] > 0


def apn_rules() -> list[dict[str, Any]]:
    return [
        rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}),
        rule("cov-P", "T02", {"shifts": {"codes": ["P"]}, "min": 1, "max": 1}),
        rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1, "max": 1}),
        rule(
            "cov-N-senior",
            "T02",
            {"staff": {"labels_any": ["N3", "N4"]}, "shifts": {"codes": ["N"]}, "min": 1},
        ),
        rule(
            "no-night-N1",
            "T03",
            {"staff": {"labels_any": ["N1"]}, "shifts": {"tags_any": ["night"]}},
        ),
        rule(
            "leave-S02",
            "T04",
            {"staff": {"ids": ["S02"]}, "ranges": [{"start": "2026-11-04", "end": "2026-11-05"}]},
        ),
        rule(
            "n-seq",
            "T05",
            {
                "kind": "sequence",
                "steps": [
                    {"tags_any": ["night"]},
                    {"tags_any": ["post_night"]},
                    {"states": ["rest"]},
                ],
            },
        ),
        rule(
            "post-night-only-after-N",
            "T05",
            {
                "kind": "forbid",
                "from_shifts": {"codes": ["A", "P", "夜下", "休"]},
                "to_shifts": {"codes": ["夜下"]},
            },
        ),
        rule("rest-11h", "T05", {"kind": "min_rest", "min_rest_hours": 11}),
        rule(
            "max-5-work",
            "T06",
            {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5},
        ),
        rule("min-1-off", "T06", {"basis": "rest_days", "window": "week", "min": 1}),
        rule("night-run", "T07", {"shifts": {"tags_any": ["night"]}, "max_run": 2}),
    ]


def test_all_templates_together_on_a_two_week_ward() -> None:
    payload = base_problem(
        staff=staff(10),
        rules=apn_rules(),
        horizon={"start": "2026-11-02", "end": "2026-11-15"},
    )

    roster = assert_feasible(payload)

    # Spot-check semantics the checker also enforces.
    for day in (date(2026, 11, 4), date(2026, 11, 5)):
        assert roster[("S02", day)] in {"夜下", "休"}
    assert all(code != "N" for (s, _), code in roster.items() if s in {"S01", "S05", "S09"})


def test_min_run_is_respected() -> None:
    payload = base_problem(
        staff=staff(8),
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1, "max": 1}),
            rule("night-run", "T07", {"shifts": {"codes": ["N"]}, "min_run": 2, "max_run": 3}),
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}),
        ],
    )

    assert_feasible(payload)


def test_employment_window_and_long_absence_are_always_enforced() -> None:
    payload = base_problem(
        staff=staff(4),
        rules=[
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}),
        ],
    )
    payload["staff"][0]["employment_start"] = "2026-11-05"
    payload["staff"][1]["long_absences"] = [{"start": "2026-11-01", "end": "2026-11-03"}]

    roster = assert_feasible(payload)

    assert roster[("S01", date(2026, 11, 2))] in {"夜下", "休"}
    assert roster[("S02", date(2026, 11, 3))] in {"夜下", "休"}


def test_fixed_cells_are_kept() -> None:
    payload = base_problem()
    payload["fixed"] = [
        {"staff_id": "S03", "date": "2026-11-02", "shift_code": "N", "reason": "published"},
        {"staff_id": "S03", "date": "2026-11-03", "shift_code": "夜下", "reason": "locked"},
    ]

    roster = assert_feasible(payload)

    assert roster[("S03", date(2026, 11, 2))] == "N"
    assert roster[("S03", date(2026, 11, 3))] == "夜下"


def test_proven_infeasible_returns_no_roster() -> None:
    payload = base_problem(rules=[rule("too-many", "T02", {"shifts": {"codes": ["A"]}, "min": 7})])

    _, result = solved(payload)

    assert result.status == "infeasible"
    assert result.roster is None
    assert result.publishable is False


def test_hard_fixed_arrangement_on_first_monday_is_compiled() -> None:
    params = {
        "staff": {"ids": ["S01"]},
        "dates": {"monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]},
        "shifts": {"codes": ["A"]},
        "kind": "prefer",
    }
    payload = base_problem(
        staff=staff(1),
        horizon={"start": "2026-11-02", "end": "2026-11-15"},
        rules=[rule("first-monday-A", "T11", params)],
    )

    roster = assert_feasible(payload)

    assert roster[("S01", date(2026, 11, 2))] == "A"

    payload["fixed"] = [
        {"staff_id": "S01", "date": "2026-11-02", "shift_code": "休", "reason": "locked"}
    ]
    _, result = solved(payload)
    assert result.status == "infeasible"
    assert result.roster is None and result.publishable is False


def test_fixed_work_on_must_rest_day_is_infeasible() -> None:
    payload = base_problem()
    payload["staff"][0]["employment_start"] = "2026-11-05"
    payload["fixed"] = [
        {"staff_id": "S01", "date": "2026-11-02", "shift_code": "A", "reason": "locked"}
    ]

    _, result = solved(payload)

    assert result.status == "infeasible"
    assert result.roster is None


def test_time_limit_without_solution_is_unknown() -> None:
    payload = base_problem(
        staff=staff(40),
        horizon={"start": "2026-11-01", "end": "2026-11-30"},
        rules=apn_rules(),
    )

    _, result = solved(payload, SolveOptions(workers=1, seed=0, time_limit_s=0.001, diagnose=False))

    assert result.status == "unknown"
    assert result.roster is None
    assert result.publishable is False
    assert "time limit" in result.message


def test_same_seed_single_worker_is_reproducible() -> None:
    payload = base_problem(staff=staff(10), rules=apn_rules())

    _, first = solved(payload)
    _, second = solved(payload)

    assert first.roster == second.roster


def test_post_solve_check_failure_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Violation("cov-A", "T02", None, (date(2026, 11, 2),), ("A",), "injected")
    monkeypatch.setattr(
        solve_module, "evaluate", lambda problem, roster: Evaluation((fake,), {}, {})
    )

    _, result = solved(base_problem())

    assert result.status == "error"
    assert result.roster is None
    assert result.publishable is False
    assert result.violations == (fake,)


def test_stats_describe_the_run() -> None:
    problem, result = solved(base_problem())
    expected_model = ModelBuilder(problem).build()

    for key in (
        "assignment_variables",
        "model_variables_total",
        "model_boolean_variables",
        "model_integer_variables",
        "num_variables",
        "num_constraints",
        "stats_schema_version",
        "legacy_fields_version",
        "model_size_phase",
        "solver_wall_time_scope",
        "diagnosis_solver_wall_time_scope",
        "build_time_s",
        "solver_wall_time_s",
        "diagnosis_wall_time_s",
        "diagnosis_solver_wall_time_s",
        "diagnosis_solver_calls",
        "check_time_s",
        "engine_wall_time_s",
        "wall_time_s",
        "ortools_version",
        "workers",
        "search_seed",
        "seed",
        "feasibility_cp_sat_status",
        "cp_sat_status",
    ):
        assert key in result.stats
    assert result.stats["assignment_variables"] == len(expected_model.x)
    assert result.stats["model_variables_total"] == len(expected_model.model.proto.variables)
    assert (
        result.stats["model_boolean_variables"] + result.stats["model_integer_variables"]
        == result.stats["model_variables_total"]
    )
    assert result.stats["num_variables"] == result.stats["model_variables_total"]
    assert result.stats["num_constraints"] == len(expected_model.model.proto.constraints)
    assert result.stats["stats_schema_version"] == "nsched-solve-stats/v3"
    assert result.stats["legacy_fields_version"] == "nsched-solve-stats/v2"
    assert result.stats["model_size_phase"] == "compiled_before_tier_bounds"
    assert result.stats["solver_wall_time_scope"] == "main_schedule_solves"
    assert result.stats["diagnosis_solver_wall_time_scope"] == "diagnostic_subsolves"
    assert result.stats["search_seed"] == result.stats["seed"] == 7
    assert result.stats["wall_time_s"] == result.stats["engine_wall_time_s"]
    assert result.stats["engine_wall_time_s"] >= result.stats["build_time_s"]
    assert result.stats["engine_wall_time_s"] >= result.stats["check_time_s"]
    assert result.stats["solver_wall_time_s"] >= 0


def test_stats_sum_each_main_solver_call_and_keep_first_and_last_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_solver = cp_model.CpSolver

    class MeteredSolver:
        def __init__(self) -> None:
            self.inner = real_solver()
            self.solve_count = 0

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def solve(self, model: Any) -> Any:
            self.solve_count += 1
            return self.inner.solve(model)

        def status_name(self, status: Any) -> str:
            return f"solve-{self.solve_count}-{self.inner.status_name(status)}"

        @property
        def wall_time(self) -> float:
            return {1: 0.25, 2: 0.75}[self.solve_count]

    monkeypatch.setattr(cp_model, "CpSolver", MeteredSolver)
    payload = base_problem(
        rules=[
            rule(
                "soft-A",
                "T02",
                {"shifts": {"codes": ["A"]}, "min": 1},
                priority="high",
            )
        ]
    )

    _, result = solved(payload)

    assert result.stats["solver_wall_time_s"] == 1.0
    assert result.stats["feasibility_cp_sat_status"].startswith("solve-1-")
    assert result.stats["cp_sat_status"].startswith("solve-2-")


def test_min_run_exemptions_match_the_checker() -> None:
    # Constraint model 3.4: runs starting on the first day, right after a must-rest day,
    # or whose min_run span would hit the horizon end or a must-rest day are exempt.
    payload = base_problem(
        staff=staff(3),
        rules=[
            rule("night-run", "T07", {"shifts": {"codes": ["N"]}, "min_run": 2}),
        ],
    )
    payload["staff"][0]["employment_start"] = "2026-11-04"
    payload["staff"][1]["long_absences"] = [{"start": "2026-11-06", "end": "2026-11-30"}]
    rows = {
        "S01": "休 休 N 休 A A A",  # run right after must-rest days (before joining)
        "S02": "A A A N 休 休 休",  # run right before a long absence
        "S03": "N 休 A A A A N",  # runs on the first and the last day
    }
    payload["fixed"] = [
        {
            "staff_id": s,
            "date": (date(2026, 11, 2) + timedelta(days=i)).isoformat(),
            "shift_code": code,
            "reason": "locked",
        }
        for s, row in rows.items()
        for i, code in enumerate(row.split())
    ]

    assert_feasible(payload)
