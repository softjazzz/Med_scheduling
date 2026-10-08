"""Independent checker: structure, structural rules and violation shape (S01 AC-05, AC-08,
AC-14, AC-20)."""

from __future__ import annotations

from datetime import date

from factories import base_problem, roster, staff, validated

from nsched_engine.check import Violation, check

START = "2026-11-02"


def three_staff(**overrides: object) -> dict:
    return base_problem(staff=staff(3), **overrides)


GOOD = {
    "S01": "A A A A A 休 休",
    "S02": "P P 休 休 A A A",
    "S03": "N 夜下 休 A P P 休",
}


def test_valid_roster_has_no_violations() -> None:
    assert check(validated(three_staff()), roster(START, GOOD)) == ()


def test_missing_and_unknown_cells_violate_daily_state() -> None:
    cells = roster(START, GOOD)
    del cells[("S01", date(2026, 11, 3))]
    cells[("S02", date(2026, 11, 3))] = "X"
    cells[("S99", date(2026, 11, 3))] = "A"
    cells[("S03", date(2026, 12, 1))] = "A"

    found = {(v.rule_id, v.staff_id, v.dates) for v in check(validated(three_staff()), cells)}

    assert ("T01", "S01", (date(2026, 11, 3),)) in found
    assert ("T01", "S02", (date(2026, 11, 3),)) in found
    assert ("T01", "S99", (date(2026, 11, 3),)) in found
    assert ("T01", "S03", (date(2026, 12, 1),)) in found


def test_work_outside_employment_or_during_long_absence() -> None:
    payload = three_staff()
    payload["staff"][0]["employment_start"] = "2026-11-04"
    payload["staff"][1]["long_absences"] = [{"start": "2026-11-07", "end": "2027-01-31"}]

    violations = check(validated(payload), roster(START, GOOD))
    found = {(v.rule_id, v.staff_id, v.dates[0]) for v in violations}

    # S01 works A on 11-02 and 11-03 before joining.
    assert ("staff.employment_window", "S01", date(2026, 11, 2)) in found
    assert ("staff.employment_window", "S01", date(2026, 11, 3)) in found
    # S02 works A on 11-07 and 11-08 during long absence.
    assert ("staff.long_absence", "S02", date(2026, 11, 7)) in found
    assert ("staff.long_absence", "S02", date(2026, 11, 8)) in found
    assert len(violations) == 4


def test_rest_during_must_rest_days_is_fine() -> None:
    payload = three_staff()
    payload["staff"][0]["employment_end"] = "2026-11-06"
    rows = dict(GOOD, S01="A A A A A 休 休")

    assert check(validated(payload), roster(START, rows)) == ()


def test_fixed_cells_must_match() -> None:
    payload = three_staff()
    payload["fixed"] = [
        {"staff_id": "S01", "date": "2026-11-02", "shift_code": "A", "reason": "published"},
        {"staff_id": "S02", "date": "2026-11-02", "shift_code": "N", "reason": "locked"},
    ]

    violations = check(validated(payload), roster(START, GOOD))

    assert [(v.rule_id, v.staff_id, v.shift_codes) for v in violations] == [
        ("fixed", "S02", ("P",))
    ]


def test_violation_shape() -> None:
    payload = three_staff()
    payload["rules"][0]["params"]["min"] = 2  # only one A per day in GOOD... except none
    violations = check(validated(payload), roster(START, GOOD))

    assert violations, "expected coverage violations"
    v = violations[0]
    assert isinstance(v, Violation)
    assert v.rule_id == "cov-A"
    assert v.template == "T02"
    assert v.staff_id is None
    assert len(v.dates) == 1
    assert v.shift_codes == ("A",)
    assert v.message


def test_violations_are_sorted_deterministically() -> None:
    payload = three_staff()
    payload["rules"][0]["params"]["min"] = 3
    first = check(validated(payload), roster(START, GOOD))
    second = check(validated(payload), roster(START, dict(reversed(list(GOOD.items())))))

    assert first == second
    assert [v.dates for v in first] == sorted(v.dates for v in first)
