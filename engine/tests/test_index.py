"""ProblemIndex precomputation."""

from __future__ import annotations

from datetime import date

from factories import base_problem

from nsched_engine.index import ProblemIndex
from nsched_engine.problem import parse_problem


def build(payload: dict) -> ProblemIndex:
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    return ProblemIndex.build(parsed.problem)


def test_dates_cover_the_horizon_in_order() -> None:
    idx = build(base_problem())

    assert idx.dates[0] == date(2026, 11, 2)
    assert idx.dates[-1] == date(2026, 11, 8)
    assert len(idx.dates) == 7
    assert idx.day(date(2026, 11, 4)) == 2


def test_employment_window_and_long_absence_restrict_availability() -> None:
    payload = base_problem()
    payload["staff"][0]["employment_start"] = "2026-11-05"  # joins mid-period
    payload["staff"][1]["employment_end"] = "2026-11-03"  # leaves early
    payload["staff"][2]["long_absences"] = [{"start": "2026-10-01", "end": "2026-11-04"}]

    idx = build(payload)

    assert not idx.is_employed("S01", date(2026, 11, 4))
    assert idx.is_employed("S01", date(2026, 11, 5))
    assert idx.is_employed("S02", date(2026, 11, 3))
    assert not idx.is_employed("S02", date(2026, 11, 4))
    assert idx.is_long_absent("S03", date(2026, 11, 4))
    assert not idx.is_long_absent("S03", date(2026, 11, 5))
    assert idx.must_rest("S03", date(2026, 11, 2))
    assert not idx.must_rest("S04", date(2026, 11, 2))


def test_shift_attributes_and_defaults() -> None:
    idx = build(base_problem())

    assert idx.work_codes == frozenset({"A", "P", "N"})
    assert idx.rest_like_codes == frozenset({"夜下", "休"})
    # counts_as_* default from state; 夜下 explicitly does not count as a rest day.
    assert idx.counts_as_work_day("A") and not idx.counts_as_work_day("休")
    assert idx.counts_as_rest_day("休") and not idx.counts_as_rest_day("夜下")
