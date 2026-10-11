"""S02 checker: violation amounts, evaluate(), T08-T12, history (S02 AC-04, AC-06..AC-11)."""

from __future__ import annotations

from datetime import date
from typing import Any

from factories import base_problem, roster, rule, staff, validated

from nsched_engine.check import check, evaluate

START = "2026-11-02"  # Monday .. Sunday 2026-11-08


def d(day: int) -> date:
    return date(2026, 11, day)


def problem(rules: list[dict[str, Any]], n: int = 3, **kw: Any) -> Any:
    return validated(base_problem(staff=staff(n), rules=rules, **kw))


# -- amounts and evaluate() ---------------------------------------------------------------


def test_coverage_amount_is_shortfall_and_soft_rules_are_not_violations() -> None:
    rules = [rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}, priority="high")]
    rows = {
        "S01": "A A 休 休 休 休 休",
        "S02": "A 休 休 休 休 休 休",
        "S03": "休 休 休 休 休 休 休",
    }

    result = evaluate(problem(rules), roster(START, rows))

    # shortfall: day1 0, day2 1, days3-7 2 each -> 11
    assert result.measures["cov-A"] == 11
    assert result.violations == ()  # soft breaches are not hard violations
    assert check(problem(rules), roster(START, rows)) == ()
    assert sum(b.amount for b in result.breaches["cov-A"]) == 11


def test_hard_rules_have_measures_too() -> None:
    rules = [rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1})]
    rows = {"S01": "A A A A A A 休", "S02": "休 休 休 休 休 休 休", "S03": "休 休 休 休 休 休 休"}

    result = evaluate(problem(rules), roster(START, rows))

    assert result.measures["cov-A"] == 1
    assert [v.rule_id for v in result.violations] == ["cov-A"]


def test_monthly_nth_weekday_checker_only_reports_target_date() -> None:
    rules = [
        rule(
            "first-monday-A",
            "T02",
            {
                "shifts": {"codes": ["A"]},
                "dates": {"monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]},
                "min": 1,
            },
        )
    ]
    ward = problem(
        rules,
        n=1,
        horizon={"start": "2026-11-02", "end": "2026-11-15"},
    )
    cells = roster("2026-11-02", {"S01": "休 休 休 休 休 休 休 休 休 休 休 休 休 休"})

    result = evaluate(ward, cells)

    assert result.measures["first-monday-A"] == 1
    assert [(v.rule_id, v.dates) for v in result.violations] == [
        ("first-monday-A", (date(2026, 11, 2),))
    ]


def test_sequence_counts_every_failed_step() -> None:
    rules = [
        rule(
            "seq",
            "T05",
            {
                "kind": "sequence",
                "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
            },
            priority="normal",
        )
    ]
    rows = {
        "S01": "N A A 休 休 休 休",
        "S02": "休 休 休 休 休 休 休",
        "S03": "休 休 休 休 休 休 休",
    }

    assert evaluate(problem(rules), roster(START, rows)).measures["seq"] == 2


def test_run_and_counter_amounts() -> None:
    rules = [
        rule("run-max", "T07", {"shifts": {"codes": ["N"]}, "max_run": 1}, priority="low"),
        rule("run-min", "T07", {"shifts": {"codes": ["N"]}, "min_run": 3}, priority="low"),
        rule(
            "cnt",
            "T06",
            {"shifts": {"codes": ["A"]}, "window": "horizon", "max": 1},
            priority="low",
        ),
    ]
    rows = {"S01": "休 N N N N 休 A", "S02": "A A A 休 休 休 休", "S03": "休 N 休 休 休 休 休"}

    m = evaluate(problem(rules), roster(START, rows)).measures

    # S01 run of 4: 4-1 = 3 over max; S03 run of 1 at day 2: one short run.
    assert (m["run-max"], m["run-min"]) == (3, 1)
    # S01 has 1 A (ok); S02 has 3 A -> 2 over.
    assert m["cnt"] == 2


# -- T08 pairing ------------------------------------------------------------------------------


def test_pairing_apart_together_mentor() -> None:
    rules = [
        rule(
            "apart",
            "T08",
            {
                "staff_a": {"ids": ["S01"]},
                "staff_b": {"ids": ["S02"]},
                "shifts": {"codes": ["A", "P"]},
                "mode": "apart",
            },
            priority="normal",
        ),
        rule(
            "together",
            "T08",
            {
                "staff_a": {"ids": ["S01"]},
                "staff_b": {"ids": ["S03"]},
                "shifts": {"codes": ["A"]},
                "mode": "together",
            },
            priority="normal",
        ),
        rule(
            "mentor",
            "T08",
            {
                "staff_a": {"ids": ["S03"]},
                "staff_b": {"ids": ["S02"]},
                "shifts": {"codes": ["A", "P"]},
                "mode": "mentor",
            },
            priority="normal",
        ),
    ]
    rows = {
        "S01": "A A P 休 休 休 休",
        "S02": "A P P 休 休 休 休",  # same as S01 on days 1 and 3 -> apart amount 2
        "S03": "A 休 A A 休 休 休",  # together with S01 on A: days 2,3,4 mismatch -> 3
    }
    # mentor: S03 works A on days 1,3,4; S02 on A only on day 1 -> days 3 and 4 -> 2

    m = evaluate(problem(rules), roster(START, rows)).measures

    assert (m["apart"], m["together"], m["mentor"]) == (2, 3, 2)


# -- T09 workload -----------------------------------------------------------------------------


def test_workload_deviation_beyond_tolerance_with_proration() -> None:
    payload = base_problem(
        staff=staff(2),
        rules=[
            rule("hours", "T09", {"target_minutes": 2400, "tolerance_minutes": 60}, priority="high")
        ],
    )
    payload["staff"][1]["employment_start"] = "2026-11-06"  # can work 3 of 7 days
    rows = {"S01": "A A A 休 休 休 休", "S02": "休 休 休 休 A A 休"}

    m = evaluate(validated(payload), roster(START, rows)).measures

    # S01: 1440 vs 2400 -> 960 - 60 = 900.  S02: target 2400*3/7 = 1029, worked 960,
    # deviation 69 -> 9 beyond tolerance.
    assert m["hours"] == 909


# -- T10 fairness -----------------------------------------------------------------------------


def test_fairness_spread_with_ledger_and_exclusions() -> None:
    payload = base_problem(
        staff=staff(4),
        rules=[
            rule(
                "fair", "T10", {"shifts": {"codes": ["N"]}, "ledger_key": "nights"}, priority="high"
            ),
        ],
    )
    payload["history"] = {"ledgers": {"nights": {"S01": 10, "S02": 12, "S03": 11}}}
    payload["staff"][3]["long_absences"] = [{"start": "2026-11-05", "end": "2026-11-30"}]
    rows = {
        "S01": "N 夜下 休 N 夜下 休 休",  # 2 + 10 = 12
        "S02": "休 休 休 休 休 休 休",  # 0 + 12 = 12
        "S03": "休 N 夜下 休 休 休 休",  # 1 + 11 = 12
        "S04": "N 夜下 休 休 休 休 休",  # excluded (long absence in horizon)
    }

    assert evaluate(validated(payload), roster(START, rows)).measures["fair"] == 0

    rows["S02"] = "休 休 休 N 夜下 休 休"  # 13 -> spread 1
    assert evaluate(validated(payload), roster(START, rows)).measures["fair"] == 1


# -- T11 preference ---------------------------------------------------------------------------


def test_preferences_prefer_and_avoid() -> None:
    payload = base_problem(
        staff=staff(2),
        rules=[
            rule(
                "no-fri-P",
                "T11",
                {
                    "staff": {"ids": ["S01"]},
                    "dates": {"weekdays": [4]},
                    "shifts": {"codes": ["P"]},
                    "kind": "avoid",
                },
                priority="normal",
            ),
            rule(
                "want-A",
                "T11",
                {"staff": {"ids": ["S02"]}, "shifts": {"codes": ["A"]}, "kind": "prefer"},
                priority="normal",
            ),
        ],
    )
    payload["staff"][1]["employment_end"] = "2026-11-05"  # last 3 days are must-rest
    rows = {"S01": "A A A A P 休 休", "S02": "A P A 休 休 休 休"}

    m = evaluate(validated(payload), roster(START, rows)).measures

    assert m["no-fri-P"] == 1
    assert m["want-A"] == 2  # days 2 and 4 only; must-rest days do not count


# -- T12 stability ----------------------------------------------------------------------------


def test_stability_counts_cells_and_people() -> None:
    payload = base_problem(
        staff=staff(3),
        rules=[
            rule("stable", "T12", {"cell_weight": 1, "person_weight": 3}, priority="high"),
        ],
    )
    base_rows = {"S01": "A A A 休 休 休 休", "S02": "P P P 休 休 休 休", "S03": "休 休 休 A A A A"}
    payload["baseline"] = [
        {"staff_id": s, "date": dt.isoformat(), "shift_code": c}
        for (s, dt), c in roster(START, base_rows).items()
    ]
    rows = dict(base_rows, S01="A 休 A 休 休 休 休", S02="P A P 休 休 休 A")

    # 3 changed cells, 2 people -> 3*1 + 2*3 = 9
    assert evaluate(validated(payload), roster(START, rows)).measures["stable"] == 9


# -- history (extended axis) ------------------------------------------------------------------


def history(cells: dict[str, str], start: str = "2026-10-30") -> dict[str, Any]:
    return {
        "tail": [
            {"staff_id": s, "date": dt.isoformat(), "shift_code": c}
            for (s, dt), c in roster(start, cells).items()
        ]
    }


def test_history_tail_participates_in_transitions_and_runs() -> None:
    rules = [
        rule(
            "n-not-A",
            "T05",
            {"kind": "forbid", "from_shifts": {"codes": ["N"]}, "to_shifts": {"codes": ["A"]}},
        ),
        rule(
            "max-5", "T06", {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5}
        ),
        rule("night-pair", "T07", {"shifts": {"codes": ["N"]}, "min_run": 2}),
    ]
    payload = base_problem(staff=staff(3), rules=rules)
    # Tail: Fri 10-30 .. Sun 11-01
    payload["history"] = history({"S01": "A A N", "S02": "A A A", "S03": "A N 休"})
    rows = {
        "S01": "A 休 休 休 休 休 休",  # N on 11-01 then A on 11-02 -> forbid violation
        "S02": "A A A 休 休 休 休",  # 3 + 3 = 6 work days in a row -> rolling max violated
        "S03": "休 休 休 休 休 休 休",
    }

    found = {(v.rule_id, v.staff_id) for v in check(validated(payload), roster(START, rows))}

    assert ("n-not-A", "S01") in found
    assert ("max-5", "S02") in found
    # S01's N on 11-01 is broken by A on 11-02 (inside the horizon): reported.
    assert ("night-pair", "S01") in found
    # S03's N on 10-31 was already broken by rest on 11-01 (history): not reported.
    assert ("night-pair", "S03") not in found


def test_missing_history_counts_as_nothing_and_exempts_runs() -> None:
    rules = [rule("night-pair", "T07", {"shifts": {"codes": ["N"]}, "min_run": 2})]
    payload = base_problem(staff=staff(2), rules=rules)
    payload["history"] = history({"S01": "休 休 休"})  # S02 has no history at all
    rows = {"S01": "N 休 休 休 休 休 休", "S02": "N 休 休 休 休 休 休"}

    found = {v.staff_id for v in check(validated(payload), roster(START, rows))}

    # S01: run starts on 11-02 after known rest -> violation. S02: unknown before -> exempt.
    assert found == {"S01"}
