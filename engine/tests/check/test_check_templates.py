"""Independent checker per template (S01 AC-06 .. AC-13)."""

from __future__ import annotations

from datetime import date
from typing import Any

from factories import base_problem, roster, rule, staff, validated

from nsched_engine.check import check

START = "2026-11-02"  # Monday; horizon runs to Sunday 2026-11-08


def problem(rules: list[dict[str, Any]], n_staff: int = 3, **overrides: Any) -> Any:
    return validated(base_problem(staff=staff(n_staff), rules=rules, **overrides))


def hits(rules: list[dict[str, Any]], rows: dict[str, str], **kw: Any) -> list[tuple]:
    violations = check(problem(rules, **kw), roster(START, rows))
    return [(v.rule_id, v.staff_id, v.dates) for v in violations]


def d(day: int) -> date:
    return date(2026, 11, day)


# -- T02 coverage ---------------------------------------------------------------------


def test_coverage_min_and_max_per_date() -> None:
    rules = [
        rule("night-min", "T02", {"shifts": {"tags_any": ["night"]}, "min": 1}),
        rule(
            "senior-max",
            "T02",
            {
                "staff": {"labels_any": ["N1"]},
                "shifts": {"codes": ["A", "P"]},
                "max": 0,
                "dates": {"weekdays": [5, 6]},
            },
        ),
    ]
    rows = {
        "S01": "N 夜下 休 N 夜下 A 休",  # S01 is N1: works A on Sat 11-07
        "S02": "A N 夜下 休 N 休 N",
        "S03": "P A N 夜下 休 N 休",
    }

    found = hits(rules, rows)

    assert ("senior-max", None, (d(7),)) in found
    assert all(r != "night-min" for r, _, _ in found)  # every day has a night


def test_coverage_counts_sites_separately() -> None:
    payload = base_problem(staff=staff(2))
    payload["shift_types"][0]["site"] = "main"
    payload["shift_types"].append(
        {
            "code": "A2",
            "display_name": "分院白班",
            "state": "work",
            "site": "branch",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
        }
    )
    payload["rules"] = [
        rule("main-A", "T02", {"shifts": {"sites": ["main"]}, "min": 1}),
        rule("branch-A", "T02", {"shifts": {"sites": ["branch"]}, "min": 1}),
    ]
    rows = {"S01": "A A A A A A A", "S02": "A2 A2 A2 休 A2 A2 A2"}

    violations = check(validated(payload), roster(START, rows))

    assert [(v.rule_id, v.dates) for v in violations] == [("branch-A", (d(5),))]


# -- T03 eligibility ----------------------------------------------------------------------


def test_eligibility_deny_and_only() -> None:
    rules = [
        rule(
            "no-night-N1",
            "T03",
            {"staff": {"labels_any": ["N1"]}, "shifts": {"tags_any": ["night"]}, "mode": "deny"},
        ),
        rule(
            "S02-day-only",
            "T03",
            {"staff": {"ids": ["S02"]}, "shifts": {"codes": ["A"]}, "mode": "only"},
        ),
    ]
    rows = {
        "S01": "N 夜下 休 A A 休 休",  # N1 on night -> deny violation on 11-02
        "S02": "A 休 P A 夜下 A 休",  # P on 11-04 violates only; 夜下 is rest -> allowed
        "S03": "A A A A A A A",
    }

    found = hits(rules, rows)

    assert found == [("no-night-N1", "S01", (d(2),)), ("S02-day-only", "S02", (d(4),))]


# -- T04 availability ----------------------------------------------------------------------


def test_leave_range_partially_outside_horizon() -> None:
    rules = [
        rule(
            "leave-S01",
            "T04",
            {"staff": {"ids": ["S01"]}, "ranges": [{"start": "2026-10-30", "end": "2026-11-03"}]},
        ),
    ]
    rows = {"S01": "休 A A A A 休 休", "S02": "A A A A A A A", "S03": "休 休 休 休 休 休 休"}

    assert hits(rules, rows) == [("leave-S01", "S01", (d(3),))]


# -- T05 transitions ------------------------------------------------------------------------


def test_forbid_transition() -> None:
    rules = [
        rule(
            "n-then-day",
            "T05",
            {
                "kind": "forbid",
                "from_shifts": {"tags_any": ["night"]},
                "to_shifts": {"codes": ["A", "P"]},
            },
        ),
    ]
    rows = {"S01": "N A 休 N 夜下 A 休", "S02": "A A A A A A A", "S03": "休 休 休 休 休 休 休"}

    assert hits(rules, rows) == [("n-then-day", "S01", (d(2), d(3)))]


def test_min_rest_hours_uses_actual_times() -> None:
    rules = [rule("rest-11h", "T05", {"kind": "min_rest", "min_rest_hours": 11})]
    # P ends 24:00, next-day A starts 08:00 -> 8h gap (violation).
    # A ends 16:00, next-day A starts 08:00 -> 16h (ok). N ends 08:00, next-day P -> 32h (ok).
    rows = {"S01": "P A A 休 N P 休", "S02": "A A A A A A A", "S03": "休 休 休 休 休 休 休"}

    assert hits(rules, rows) == [("rest-11h", "S01", (d(2), d(3)))]


def test_min_rest_with_cross_midnight_segments() -> None:
    payload = base_problem(staff=staff(1))
    payload["shift_types"].append(
        {
            "code": "卡",
            "display_name": "卡班",
            "state": "work",
            "paid_minutes": 600,
            "segments": [
                {"start": "16:00", "end": "00:00"},
                {"start": "06:00", "end": "08:00", "day_offset": 1},
            ],
        }
    )
    payload["rules"] = [rule("rest-8h", "T05", {"kind": "min_rest", "min_rest_hours": 8})]
    # 卡 ends 08:00 next day; P next day starts 16:00 -> 8h (ok); A next day 08:00 -> 0h.
    rows = {"S01": "卡 P 休 卡 A 休 休"}

    violations = check(validated(payload), roster(START, rows))

    assert [(v.rule_id, v.dates) for v in violations] == [("rest-8h", (d(5), d(6)))]


def test_sequence_is_enforced_and_truncated_at_horizon_end() -> None:
    rules = [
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
    ]
    rows = {
        "S01": "N 夜下 休 N 夜下 A 休",  # second sequence broken on 11-07 (A is not rest)
        "S02": "A A A A A 休 N",  # N on the last day: truncated, no violation
        "S03": "A A A A A N 夜下",  # N on day 6, 夜下 on day 7: truncated, ok
    }

    assert hits(rules, rows) == [("n-seq", "S01", (d(5), d(7)))]


# -- T06 counters -----------------------------------------------------------------------------


def test_rolling_window_max_consecutive_work_days() -> None:
    rules = [
        rule(
            "max-5-in-6",
            "T06",
            {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5},
        )
    ]
    rows = {"S01": "A A A A A A 休", "S02": "A A A A A 休 A", "S03": "休 休 休 休 休 休 休"}

    assert hits(rules, rows) == [("max-5-in-6", "S01", (d(2), d(7)))]


def test_rest_days_basis_respects_counts_as_rest_day() -> None:
    # 夜下 does not count as a rest day in the factory APN set.
    rules = [rule("min-2-rest", "T06", {"basis": "rest_days", "window": "horizon", "min": 2})]
    rows = {"S01": "N 夜下 A A A A 休", "S02": "A A A A A 休 休", "S03": "A A A A A 休 休"}

    assert hits(rules, rows) == [("min-2-rest", "S01", (d(2), d(8)))]


def test_week_and_month_windows_partial_rules() -> None:
    # Horizon Wed 2026-10-28 .. Wed 2026-11-04 spans two partial ISO weeks + Oct/Nov.
    payload = base_problem(staff=staff(1), horizon={"start": "2026-10-28", "end": "2026-11-04"})
    payload["rules"] = [
        rule("week-max-2N", "T06", {"shifts": {"tags_any": ["night"]}, "window": "week", "max": 2}),
        rule("week-min-3A", "T06", {"shifts": {"codes": ["A"]}, "window": "week", "min": 3}),
        rule("month-min-1off", "T06", {"basis": "rest_days", "window": "month", "min": 1}),
    ]
    # Wed..Sun (partial week 1), Mon..Wed (partial week 2).
    rows = {"S01": "N N N A A A A A"}

    violations = check(validated(payload), roster("2026-10-28", rows))
    found = [(v.rule_id, v.dates) for v in violations]

    # max applies to partial weeks: 3 nights in Wed-Sun.
    assert ("week-max-2N", (date(2026, 10, 28), date(2026, 11, 1))) in found
    # min applies only to full windows: both weeks and both months are partial.
    assert all(r == "week-max-2N" for r, _ in found)


def test_min_counts_only_when_employed_for_whole_window() -> None:
    payload = base_problem(staff=staff(2))
    payload["staff"][1]["employment_start"] = "2026-11-05"
    payload["rules"] = [
        rule("min-3A", "T06", {"shifts": {"codes": ["A"]}, "window": "horizon", "min": 3})
    ]
    rows = {"S01": "A A 休 休 休 休 休", "S02": "休 休 休 A 休 休 休"}

    violations = check(validated(payload), roster(START, rows))

    assert [v.staff_id for v in violations] == ["S01"]


# -- T07 run length -------------------------------------------------------------------------------


def test_max_run() -> None:
    rules = [rule("max-2N", "T07", {"shifts": {"tags_any": ["night"]}, "max_run": 2})]
    rows = {"S01": "N N N 夜下 休 N N", "S02": "A A A A A A A", "S03": "休 休 休 休 休 休 休"}

    assert hits(rules, rows) == [("max-2N", "S01", (d(2), d(4)))]


def test_min_run_with_boundary_and_must_rest_exemptions() -> None:
    payload = base_problem(staff=staff(3))
    payload["staff"][2]["employment_end"] = "2026-11-06"
    payload["rules"] = [rule("min-2N", "T07", {"shifts": {"tags_any": ["night"]}, "min_run": 2})]
    rows = {
        "S01": "N 休 A N 休 A N",  # day 1 (horizon start) and day 7 (truncated) exempt; 11-05 not
        "S02": "A A A A A A A",
        "S03": "A A A A N 休 休",  # N on 11-06 is followed by a must-rest day -> exempt
    }

    violations = check(validated(payload), roster(START, rows))

    assert [(v.rule_id, v.staff_id, v.dates) for v in violations] == [
        ("min-2N", "S01", (d(5), d(5)))
    ]
