"""Infeasibility diagnosis (S01 AC-16, AC-23, AC-24, AC-25)."""

from __future__ import annotations

import dataclasses
from datetime import date
from typing import Any

import pytest
from factories import base_problem, rule, validated

from nsched_engine.diagnose import Diagnosis, diagnose
from nsched_engine.solve import SolveOptions, solve

OPTS = SolveOptions(workers=1, seed=0, time_limit_s=20, diagnose_time_limit_s=20)


def infeasible_diagnosis(payload: dict[str, Any]) -> Diagnosis:
    result = solve(validated(payload), OPTS)
    assert result.status == "infeasible", result.status
    assert result.roster is None and result.publishable is False
    assert isinstance(result.diagnosis, Diagnosis)
    return result.diagnosis


def test_coverage_gap_lists_shortfall_and_who_was_excluded() -> None:
    # Seniors are S03 (N3) and S04 (N4). S03 is on leave 11-04, S04 leaves after 11-03.
    payload = base_problem(
        rules=[
            rule(
                "cov-N-senior",
                "T02",
                {"staff": {"labels_any": ["N3", "N4"]}, "shifts": {"codes": ["N"]}, "min": 1},
            ),
            rule(
                "leave-S03",
                "T04",
                {
                    "staff": {"ids": ["S03"]},
                    "ranges": [{"start": "2026-11-04", "end": "2026-11-04"}],
                },
            ),
        ]
    )
    payload["staff"][3]["employment_end"] = "2026-11-03"

    diagnosis = infeasible_diagnosis(payload)

    gaps = [g for g in diagnosis.gaps if g.date == date(2026, 11, 4)]
    assert len(gaps) == 1
    gap = gaps[0]
    assert gap.rule_id == "cov-N-senior"
    assert (gap.required, gap.available, gap.shortfall) == (1, 0, 1)
    assert gap.shift_codes == ("N",)
    assert {(e.staff_id, e.reason) for e in gap.excluded} == {
        ("S03", "leave-S03"),
        ("S04", "staff.employment_window"),
    }
    assert diagnosis.publishable is False


def test_rule_conflict_found_when_no_static_gap_exists() -> None:
    # Only S03/S04 may work nights; every night needs N -> 夜下 -> rest, so two people
    # cannot cover seven consecutive nights although each day has two candidates.
    payload = base_problem(
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
            rule(
                "night-seniors-only",
                "T03",
                {"staff": {"labels_any": ["N1", "N2"]}, "shifts": {"codes": ["N"]}},
            ),
            rule(
                "n-seq",
                "T05",
                {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            ),
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
        ]
    )

    diagnosis = infeasible_diagnosis(payload)

    assert diagnosis.gaps == ()
    assert diagnosis.conflict is not None
    assert diagnosis.conflict.verified is True
    assert set(diagnosis.conflict.rule_ids) <= {"cov-N", "night-seniors-only", "n-seq"}
    assert {"cov-N", "n-seq"} <= set(diagnosis.conflict.rule_ids)
    assert diagnosis.complete is True


def test_conflict_set_is_really_infeasible_on_its_own() -> None:
    payload = base_problem(
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
            rule(
                "night-seniors-only",
                "T03",
                {"staff": {"labels_any": ["N1", "N2"]}, "shifts": {"codes": ["N"]}},
            ),
            rule(
                "n-seq",
                "T05",
                {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            ),
            rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
        ]
    )
    conflict = infeasible_diagnosis(payload).conflict
    assert conflict is not None

    reduced = dict(payload)
    reduced["rules"] = [r for r in payload["rules"] if r["id"] in conflict.rule_ids]
    result = solve(validated(reduced), dataclasses.replace(OPTS, diagnose=False))

    assert result.status == "infeasible"


def test_fixed_cell_on_must_rest_day_is_reported() -> None:
    payload = base_problem()
    payload["staff"][0]["employment_start"] = "2026-11-05"
    payload["fixed"] = [
        {"staff_id": "S01", "date": "2026-11-02", "shift_code": "A", "reason": "locked"}
    ]

    diagnosis = infeasible_diagnosis(payload)

    assert [(c.staff_id, c.date, c.shift_code, c.reason) for c in diagnosis.fixed_conflicts] == [
        ("S01", date(2026, 11, 2), "A", "staff.employment_window")
    ]


def test_diagnosis_exposes_no_solver_internals() -> None:
    payload = base_problem(
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
            rule(
                "night-seniors-only",
                "T03",
                {"staff": {"labels_any": ["N1", "N2"]}, "shifts": {"codes": ["N"]}},
            ),
            rule(
                "n-seq",
                "T05",
                {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            ),
        ]
    )

    text = repr(dataclasses.asdict(infeasible_diagnosis(payload)))

    for marker in ("x[", "assume[", "IntVar", "BoolVar"):
        assert marker not in text


def test_conflict_labels_follow_rule_ids() -> None:
    payload = base_problem(
        rules=[
            rule("cov-A-all", "T02", {"shifts": {"codes": ["A"]}, "min": 6}),
            rule("max-4-work", "T06", {"basis": "work_days", "window": "horizon", "max": 4}),
        ]
    )
    payload["rules"][0]["business_label"] = "白班全员"
    payload["rules"][1]["business_label"] = "每周最多上 4 天"

    conflict = infeasible_diagnosis(payload).conflict

    assert conflict is not None
    assert dict(zip(conflict.rule_ids, conflict.business_labels, strict=True)) == {
        "cov-A-all": "白班全员",
        "max-4-work": "每周最多上 4 天",
    }


def test_diagnose_can_be_called_directly() -> None:
    payload = base_problem(rules=[rule("too-many", "T02", {"shifts": {"codes": ["A"]}, "min": 7})])

    diagnosis = diagnose(validated(payload), OPTS)

    assert len(diagnosis.gaps) == 7
    assert all(g.available == 6 and g.shortfall == 1 for g in diagnosis.gaps)


def test_exhausted_budget_is_reported_honestly() -> None:
    payload = base_problem(
        rules=[
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
            rule(
                "night-seniors-only",
                "T03",
                {"staff": {"labels_any": ["N1", "N2"]}, "shifts": {"codes": ["N"]}},
            ),
            rule(
                "n-seq",
                "T05",
                {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            ),
        ]
    )

    diagnosis = diagnose(validated(payload), dataclasses.replace(OPTS, diagnose_time_limit_s=1e-6))

    assert diagnosis.complete is False
    assert diagnosis.conflict is None or not diagnosis.conflict.minimal
    assert "did not finish" in diagnosis.summary


def test_multiple_disjoint_conflicts_are_reported() -> None:
    # Two independent impossibilities: 7 people on A and 7 people on P, with 6 staff.
    payload = base_problem(
        rules=[
            rule("too-many-A", "T02", {"shifts": {"codes": ["A"]}, "min": 7}),
            rule("too-many-P", "T02", {"shifts": {"codes": ["P"]}, "min": 7}),
            rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
        ]
    )

    diagnosis = diagnose(validated(payload), dataclasses.replace(OPTS, max_conflicts=3))

    groups = [set(c.rule_ids) for c in diagnosis.conflicts]
    assert {"too-many-A"} in groups and {"too-many-P"} in groups
    assert all(c.verified for c in diagnosis.conflicts)
    assert diagnosis.conflict == diagnosis.conflicts[0]


def test_soft_rules_never_appear_in_conflicts() -> None:
    payload = base_problem(
        rules=[
            rule("too-many-A", "T02", {"shifts": {"codes": ["A"]}, "min": 7}),
            rule("soft-max-A", "T02", {"shifts": {"codes": ["A"]}, "max": 1}, priority="high"),
        ]
    )

    diagnosis = diagnose(validated(payload), OPTS)

    assert all("soft-max-A" not in c.rule_ids for c in diagnosis.conflicts)


@pytest.mark.parametrize("priority", ["high", "normal", "low"])
def test_soft_coverage_never_creates_a_static_resource_gap(priority: str) -> None:
    payload = base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-02"},
        rules=[
            rule("hard-gap", "T02", {"shifts": {"codes": ["A"]}, "min": 7}),
            rule("soft-gap", "T02", {"shifts": {"codes": ["P"]}, "min": 8}, priority=priority),
        ],
    )

    diagnosis = infeasible_diagnosis(payload)

    assert [(g.rule_id, g.required, g.available, g.shortfall) for g in diagnosis.gaps] == [
        ("hard-gap", 7, 6, 1)
    ]
    assert diagnosis.conflict is not None and diagnosis.conflict.verified
    assert diagnosis.conflict.rule_ids == ("hard-gap",)


def soft_filter_case(template: str, priority: str) -> dict[str, Any]:
    params: dict[str, Any] = {"staff": {"ids": ["S01", "S02"]}}
    if template == "T03":
        params |= {"shifts": {"codes": ["A"]}, "mode": "deny"}
    else:
        params["ranges"] = [{"start": "2026-11-02", "end": "2026-11-02"}]
    return base_problem(
        horizon={"start": "2026-11-02", "end": "2026-11-02"},
        rules=[
            rule("soft-first", template, params, priority=priority),
            rule("hard-deny", "T03", {"staff": {"ids": ["S02"]}, "shifts": {"codes": ["A"]}}),
            rule("hard-coverage", "T02", {"shifts": {"codes": ["A"]}, "min": 6}),
        ],
        fixed=[
            {"staff_id": sid, "date": "2026-11-02", "shift_code": "A", "reason": "locked"}
            for sid in ("S01", "S02")
        ],
    )


@pytest.mark.parametrize("template", ["T03", "T04"])
@pytest.mark.parametrize("priority", ["high", "normal", "low"])
def test_soft_filters_do_not_reduce_available_or_mask_hard_exclusions(
    template: str, priority: str
) -> None:
    diagnosis = diagnose(validated(soft_filter_case(template, priority)), OPTS)

    assert len(diagnosis.gaps) == 1
    gap = diagnosis.gaps[0]
    assert (gap.rule_id, gap.date, gap.available, gap.shortfall) == (
        "hard-coverage",
        date(2026, 11, 2),
        5,
        1,
    )
    assert [(e.staff_id, e.reason) for e in gap.excluded] == [("S02", "hard-deny")]


@pytest.mark.parametrize("template", ["T03", "T04"])
@pytest.mark.parametrize("priority", ["high", "normal", "low"])
def test_soft_filters_never_create_or_mask_fixed_conflicts(template: str, priority: str) -> None:
    diagnosis = infeasible_diagnosis(soft_filter_case(template, priority))

    assert [(c.staff_id, c.date, c.shift_code, c.reason) for c in diagnosis.fixed_conflicts] == [
        ("S02", date(2026, 11, 2), "A", "hard-deny")
    ]
    assert "soft-first" not in diagnosis.summary
