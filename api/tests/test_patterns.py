"""S04 AC-06, AC-07: pattern detectors on constructed histories (pure functions)."""

from __future__ import annotations

import random
from datetime import date, timedelta

from nsched_api.domain.patterns import detect

SHIFTS = [
    {"code": "A", "display_name": "白班", "state": "work", "tags": ["day"]},
    {"code": "N", "display_name": "大夜班", "state": "work", "tags": ["night"]},
    {
        "code": "夜下",
        "display_name": "夜下",
        "state": "rest",
        "tags": ["post_night"],
        "counts_as_rest_day": False,
    },
    {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]},
]
STAFF = [f"S{i:03d}" for i in range(1, 9)]
START = date(2026, 3, 2)  # a Monday


def days(n: int) -> list[date]:
    return [START + timedelta(days=i) for i in range(n)]


def random_history(n_days: int, seed: int = 3, p_night: float = 0.25) -> dict:
    """Independent random shifts: no real patterns, apart from what a test plants."""
    rng = random.Random(seed)
    cells = {}
    for s in STAFF:
        for d in days(n_days):
            r = rng.random()
            cells[(s, d)] = "N" if r < p_night else "A" if r < 0.7 else "休"
    return cells


def kinds(found, kind: str):
    return [h for h in found if h.kind == kind]


def test_random_history_yields_no_never_patterns() -> None:
    """Control: coincidences are not reported (multiple-comparison correction)."""
    found = detect(random_history(182), SHIFTS, [])
    assert kinds(found, "never_on_weekday") == []
    assert kinds(found, "never_together") == []


def test_never_on_weekday() -> None:
    cells = random_history(182, p_night=0.4)
    for (s, d), code in list(cells.items()):
        if s == "S001" and d.weekday() == 0 and code == "N":
            cells[(s, d)] = "A"
    found = kinds(detect(cells, SHIFTS, []), "never_on_weekday")
    assert [(h.evidence["staff"], h.evidence["shift"], h.evidence["weekday"]) for h in found] == [
        ("S001", "N", 0)
    ]
    h = found[0]
    assert "S001" in h.text and "周一" in h.text and "大夜班" in h.text
    assert h.evidence["matches"] == 0 and h.evidence["samples"] >= 12
    assert h.evidence["chance"] < 0.05
    assert h.rule["rule"]["template"] == "T11"
    assert h.rule["rule"]["params"] == {
        "staff": {"ids": ["S001"]},
        "dates": {"weekdays": [0]},
        "shifts": {"codes": ["N"]},
        "kind": "avoid",
    }
    assert h.rule["meta"]["reason"]
    # already covered by a rule -> not proposed (AC-07)
    covered = detect(cells, SHIFTS, [h.rule["rule"]])
    assert kinds(covered, "never_on_weekday") == []


def test_never_together() -> None:
    cells = random_history(182, p_night=0.35)
    for d in days(182):
        if cells[("S002", d)] == "N" and cells[("S005", d)] == "N":
            cells[("S005", d)] = "A"
    found = kinds(detect(cells, SHIFTS, []), "never_together")
    assert [(h.evidence["staff"], h.evidence["other"], h.evidence["shift"]) for h in found] == [
        ("S002", "S005", "N")
    ]
    assert found[0].rule["rule"]["template"] == "T08"
    assert found[0].rule["rule"]["params"]["mode"] == "apart"


def test_never_together_ignores_shifts_that_only_one_person_works() -> None:
    """With one night nurse a day, nobody is ever together: that is not a pattern."""
    cells = {}
    for i, d in enumerate(days(182)):
        for j, s in enumerate(STAFF):
            cells[(s, d)] = "N" if (i % len(STAFF)) == j else "A"
    assert kinds(detect(cells, SHIFTS, []), "never_together") == []


def test_next_day_sequence() -> None:
    cells = {}
    for i, d in enumerate(days(70)):
        for j, s in enumerate(STAFF):
            phase = (i + j) % 5
            cells[(s, d)] = ["A", "A", "N", "夜下", "休"][phase]
    found = kinds(detect(cells, SHIFTS, []), "next_day")
    assert [(h.evidence["shift"], h.evidence["next"]) for h in found] == [("N", "夜下")]
    assert found[0].evidence["matches"] == found[0].evidence["samples"] >= 10
    assert found[0].rule["rule"]["params"] == {
        "kind": "sequence",
        "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}],
    }
    # one exception still reports, with the counterexample, while >= 95%
    s, d = next((s, d) for (s, d), c in sorted(cells.items()) if c == "N")
    cells[(s, d + timedelta(days=1))] = "休"
    again = kinds(detect(cells, SHIFTS, []), "next_day")
    assert again and again[0].evidence["counterexamples"] == [
        {"staff": s, "date": (d + timedelta(days=1)).isoformat(), "shift": "休"}
    ]
    # covered by an existing sequence rule
    rule = {
        "id": "seq",
        "template": "T05",
        "params": {
            "kind": "sequence",
            "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
        },
    }
    assert kinds(detect(cells, SHIFTS, [rule]), "next_day") == []


def test_stricter_limits_than_the_rules() -> None:
    cells = {}
    for i, d in enumerate(days(70)):
        for j, s in enumerate(STAFF):
            cells[(s, d)] = "A" if (i + j) % 7 < 4 else "休"  # 4 on, 3 off
    rules = [
        {
            "id": "max",
            "template": "T06",
            "params": {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5},
        },
        {
            "id": "rest",
            "template": "T06",
            "params": {"basis": "rest_days", "window": "week", "min": 2},
        },
    ]
    found = detect(cells, SHIFTS, rules)
    run = kinds(found, "max_consecutive_work")
    assert run and run[0].evidence["observed"] == 4 and run[0].evidence["rule"] == 5
    assert run[0].rule["rule"]["params"] == {
        "basis": "work_days",
        "window": "rolling",
        "window_days": 5,
        "max": 4,
    }
    rest = kinds(found, "weekly_rest")
    assert rest and rest[0].evidence["observed"] == 3 and rest[0].evidence["rule"] == 2
    tighter = [
        *rules[:1],
        {
            "id": "rest",
            "template": "T06",
            "params": {"basis": "rest_days", "window": "week", "min": 3},
        },
    ]
    assert kinds(detect(cells, SHIFTS, tighter), "weekly_rest") == []


def test_coverage_minimum_higher_than_rule() -> None:
    cells = {}
    for i, d in enumerate(days(28)):
        for j, s in enumerate(STAFF):
            cells[(s, d)] = "A" if (i + j) % 8 < 5 else "N" if (i + j) % 8 == 5 else "休"
    rules = [{"id": "cov-A", "template": "T02", "params": {"shifts": {"codes": ["A"]}, "min": 2}}]
    found = kinds(detect(cells, SHIFTS, rules), "coverage_min")
    by_shift = {h.evidence["shift"]: h for h in found}
    assert by_shift["A"].evidence["observed"] == 5 and by_shift["A"].evidence["rule"] == 2
    assert by_shift["A"].rule["rule"]["params"] == {"shifts": {"codes": ["A"]}, "min": 5}
    assert by_shift["N"].evidence["rule"] is None
    covered = [{"id": "cov-A", "template": "T02", "params": {"shifts": {"codes": ["A"]}, "min": 5}}]
    assert "A" not in {
        h.evidence["shift"] for h in kinds(detect(cells, SHIFTS, covered), "coverage_min")
    }


def test_keys_are_stable() -> None:
    cells = random_history(182, p_night=0.4)
    for (s, d), code in list(cells.items()):
        if s == "S001" and d.weekday() == 0 and code == "N":
            cells[(s, d)] = "A"
    first = {h.key for h in detect(cells, SHIFTS, [])}
    second = {h.key for h in detect(dict(reversed(list(cells.items()))), SHIFTS, [])}
    assert first == second and all(len(k) == 16 for k in first)


def test_people_with_short_overlap_are_not_flagged() -> None:
    """Someone who joined recently shares few days with the others: never-together
    must be judged on the shared days only, and chances stay probabilities."""
    cells = random_history(182, p_night=0.35)
    late = days(182)[-11:]
    for d in late:
        cells[("S099", d)] = "A" if d.day % 2 else "N"
    for d in late:  # S099 happens never to share a shift with S001 in those days
        if cells[("S001", d)] == cells[("S099", d)]:
            cells[("S001", d)] = "休"
    found = detect(cells, SHIFTS, [])
    assert not any("S099" in (h.evidence.get("staff"), h.evidence.get("other")) for h in found)
    assert all(0 <= h.evidence.get("chance", 0) <= 1 for h in found)
