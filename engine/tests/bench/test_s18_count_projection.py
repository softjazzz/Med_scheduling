"""Projection proof obligations for the independent S18 count relaxation."""

from __future__ import annotations

import sys
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, assume, event, given, settings
from strategies import problems

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "bench"))

from s18_count_relaxation import (  # noqa: E402
    CountRelaxation,
    CountSolveOptions,
    build_count_relaxation,
    solve_count_relaxation,
)

from nsched_engine.check import evaluate  # noqa: E402
from nsched_engine.compile.model_builder import ModelBuilder  # noqa: E402
from nsched_engine.problem import parse_problem  # noqa: E402
from nsched_engine.problem.validate import ValidatedProblem  # noqa: E402
from nsched_engine.solve import SolveOptions, solve  # noqa: E402


def _assert_domains_match_full_model(
    problem: ValidatedProblem, relaxation: CountRelaxation
) -> None:
    full_model = ModelBuilder(problem).build()
    for staff_id in relaxation.staff_ids:
        for day_index, day in enumerate(relaxation.dates):
            expected = {
                code
                for candidate_staff, candidate_day, code in full_model.x
                if candidate_staff == staff_id and candidate_day == day_index
            }
            assert relaxation.allowed_shifts[(staff_id, day)] == frozenset(expected)


def _worked_projection_payload() -> dict[str, Any]:
    start = date(2026, 11, 2)
    rows = {
        "S01": ["A", "休", "A", "A", "A", "N", "休"],
        "S02": ["休", "A", "休", "A", "A", "A", "A"],
        "S03": ["休", "休", "A", "休", "A", "休", "A"],
        "S04": ["A", "A", "P", "休", "休", "A", "N"],
    }
    fixed = [
        {
            "staff_id": staff_id,
            "date": (start + timedelta(days=offset)).isoformat(),
            "shift_code": shift_code,
            "reason": "locked",
        }
        for staff_id, shifts in rows.items()
        for offset, shift_code in enumerate(shifts)
    ]
    return {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-11-02", "end": "2026-11-08"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "paid_minutes": 480,
                "tags": ["day"],
                "segments": [{"start": "08:00", "end": "16:00"}],
            },
            {
                "code": "P",
                "display_name": "小夜",
                "state": "work",
                "paid_minutes": 480,
                "tags": ["evening"],
                "segments": [{"start": "16:00", "end": "00:00"}],
            },
            {
                "code": "N",
                "display_name": "大夜",
                "state": "work",
                "paid_minutes": 480,
                "tags": ["night"],
                "segments": [{"start": "00:00", "end": "08:00"}],
            },
            {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]},
        ],
        "staff": [
            {"id": "S01", "labels": ["N3"], "pools": ["rotating"]},
            {"id": "S02", "labels": ["N1"], "pools": ["rotating"]},
            {
                "id": "S03",
                "labels": ["N2"],
                "pools": ["rotating"],
                "employment_start": "2026-11-04",
            },
            {
                "id": "S04",
                "labels": ["N4"],
                "pools": ["rotating"],
                "long_absences": [{"start": "2026-11-05", "end": "2026-11-06"}],
            },
        ],
        "rules": [
            {
                "id": "daily-A",
                "template": "T02",
                "business_label": "每天白班覆盖",
                "params": {"shifts": {"codes": ["A"]}, "min": 1},
            },
            {
                "id": "weekend-senior-night",
                "template": "T02",
                "business_label": "周末资深夜班覆盖",
                "params": {
                    "staff": {"labels_any": ["N3", "N4"]},
                    "shifts": {"codes": ["N"]},
                    "dates": {"weekdays": [5, 6]},
                    "min": 1,
                    "max": 1,
                },
            },
            {
                "id": "junior-no-night",
                "template": "T03",
                "business_label": "低年资不上夜班",
                "params": {
                    "staff": {"ids": ["S02"]},
                    "shifts": {"codes": ["N"]},
                    "mode": "deny",
                },
            },
            {
                "id": "s01-unavailable",
                "template": "T04",
                "business_label": "合成请假",
                "params": {
                    "staff": {"ids": ["S01"]},
                    "ranges": [{"start": "2026-11-03", "end": "2026-11-03"}],
                },
            },
            {
                "id": "hours",
                "template": "T09",
                "business_label": "工时",
                "priority": "high",
                "weight": 1,
                "params": {"target_minutes": 1440, "tolerance_minutes": 0},
            },
            {
                "id": "night-fair",
                "template": "T10",
                "business_label": "夜班公平",
                "priority": "high",
                "weight": 60,
                "params": {
                    "shifts": {"codes": ["N"]},
                    "max_spread": 0,
                    "ledger_key": "night",
                },
            },
            {
                "id": "weekend-fair",
                "template": "T10",
                "business_label": "周末公平",
                "priority": "high",
                "weight": 60,
                "params": {
                    "shifts": {"states": ["work"]},
                    "dates": {"weekdays": [5, 6]},
                    "max_spread": 0,
                },
            },
        ],
        "fixed": fixed,
        "history": {
            "tail": [],
            "ledgers": {"night": {"S01": 0, "S02": 2, "S03": 50, "S04": 100}},
        },
    }


@settings(
    max_examples=30,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
@given(problems(max_rules=6, s02=True))
def test_random_legal_roster_projects_with_checker_identical_t09_t10_scores(
    payload: dict[str, Any],
) -> None:
    parsed = parse_problem(payload)
    event(f"parse={'valid' if parsed.problem is not None else 'invalid'}")
    assume(parsed.problem is not None)
    assert parsed.problem is not None
    result = solve(
        parsed.problem,
        SolveOptions(time_limit_s=5, workers=1, seed=0, diagnose=False),
    )
    event(f"status={result.status}")
    assume(result.roster is not None)
    assert result.roster is not None

    evaluation = evaluate(parsed.problem, result.roster)
    assert evaluation.violations == ()
    relaxation = build_count_relaxation(parsed.problem)
    _assert_domains_match_full_model(parsed.problem, relaxation)
    projection = relaxation.project_roster(result.roster)
    relaxation.validate_counts(projection)

    score = relaxation.score_counts(projection)
    assert score.measures == {
        rule.id: evaluation.measures[rule.id]
        for rule in parsed.problem.rules
        if rule.template in {"T09", "T10"}
    }


def test_worked_projection_covers_domains_dates_fixed_cells_and_t10_group_exclusions() -> None:
    parsed = parse_problem(_worked_projection_payload())
    assert parsed.problem is not None, parsed.issues
    result = solve(
        parsed.problem,
        SolveOptions(time_limit_s=5, workers=1, seed=0, diagnose=False),
    )
    assert result.status == "optimal"
    assert result.roster is not None

    evaluation = evaluate(parsed.problem, result.roster)
    assert evaluation.violations == ()
    relaxation = build_count_relaxation(parsed.problem)
    _assert_domains_match_full_model(parsed.problem, relaxation)
    projection = relaxation.project_roster(result.roster)
    relaxation.validate_counts(projection)
    score = relaxation.score_counts(projection)

    assert score.measures == {
        rule.id: evaluation.measures[rule.id]
        for rule in parsed.problem.rules
        if rule.template in {"T09", "T10"}
    }
    # S03 (mid-horizon hire) and S04 (long absence) carry extreme ledgers but
    # are excluded from T10 just as the independent checker requires.
    assert score.actual_spreads == {"night-fair": 1, "weekend-fair": 1}


def test_count_high_bound_does_not_exceed_the_proven_full_problem_optimum() -> None:
    parsed = parse_problem(_worked_projection_payload())
    assert parsed.problem is not None, parsed.issues
    full = solve(
        parsed.problem,
        SolveOptions(time_limit_s=5, workers=1, seed=0, diagnose=False),
    )
    assert full.status == "optimal"
    assert full.roster is not None
    evaluation = evaluate(parsed.problem, full.roster)
    full_high = sum(
        rule.weight * evaluation.measures[rule.id]
        for rule in parsed.problem.rules
        if rule.priority == "high"
    )

    relaxation = build_count_relaxation(parsed.problem)
    lower_bound = solve_count_relaxation(
        relaxation,
        objective="high",
        options=CountSolveOptions(per_call_time_limit_s=5, workers=1, search_seed=0),
    )

    assert lower_bound.status == "OPTIMAL"
    assert lower_bound.bound == lower_bound.best_value
    assert lower_bound.best_value is not None
    assert lower_bound.best_value <= full_high


def test_first_feasible_and_each_quality_snapshot_project_with_checker_scores() -> None:
    parsed = parse_problem(_worked_projection_payload())
    assert parsed.problem is not None, parsed.issues
    result = solve(
        parsed.problem,
        SolveOptions(
            time_limit_s=5,
            workers=1,
            seed=0,
            diagnose=False,
            capture_trace=True,
        ),
    )
    assert result.status == "optimal"
    assert result.trace is not None
    assert [snapshot.kind for snapshot in result.trace.snapshots] == [
        "first_feasible",
        "tier_end",
        "final",
    ]

    relaxation = build_count_relaxation(parsed.problem)
    for snapshot in result.trace.snapshots:
        evaluation = evaluate(parsed.problem, snapshot.roster)
        assert evaluation.violations == (), (snapshot.kind, snapshot.tier)
        projection = relaxation.project_roster(snapshot.roster)
        relaxation.validate_counts(projection)
        assert relaxation.score_counts(projection).measures == {
            rule.id: evaluation.measures[rule.id]
            for rule in parsed.problem.rules
            if rule.template in {"T09", "T10"}
        }


def test_monthly_empty_and_single_member_fairness_ignore_ledger_offsets() -> None:
    payload = deepcopy(_worked_projection_payload())
    payload["rules"].extend(
        [
            {
                "id": "monthly-empty",
                "template": "T10",
                "business_label": "本期自然无日期",
                "priority": "high",
                "weight": 60,
                "params": {
                    "staff": {"ids": ["S01", "S02"]},
                    "shifts": {"codes": ["N"]},
                    "dates": {"monthly_nth_weekdays": [{"ordinal": 5, "weekday": 1}]},
                    "max_spread": 0,
                    "ledger_key": "empty-ledger",
                },
            },
            {
                "id": "single-member",
                "template": "T10",
                "business_label": "单人公平组",
                "priority": "high",
                "weight": 60,
                "params": {
                    "staff": {"ids": ["S01"]},
                    "shifts": {"codes": ["N"]},
                    "max_spread": 0,
                    "ledger_key": "single-ledger",
                },
            },
        ]
    )
    payload["history"]["ledgers"].update(
        {
            "empty-ledger": {"S01": 0, "S02": 999},
            "single-ledger": {"S01": 999},
        }
    )
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    result = solve(
        parsed.problem,
        SolveOptions(time_limit_s=5, workers=1, seed=0, diagnose=False),
    )
    assert result.status == "optimal"
    assert result.roster is not None

    evaluation = evaluate(parsed.problem, result.roster)
    relaxation = build_count_relaxation(parsed.problem)
    score = relaxation.score_counts(relaxation.project_roster(result.roster))

    assert evaluation.measures["monthly-empty"] == score.measures["monthly-empty"] == 0
    assert evaluation.measures["single-member"] == score.measures["single-member"] == 0
    assert score.actual_spreads["monthly-empty"] == 0
    assert score.actual_spreads["single-member"] == 0
