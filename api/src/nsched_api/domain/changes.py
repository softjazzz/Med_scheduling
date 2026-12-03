"""Cover and swap candidates (PRD F7, F8; S10 AC-12 .. AC-14).

A candidate is acceptable when the change adds no hard violation: violations are
compared before and after by (rule, person, dates), so problems that already
existed (such as the gap itself) do not count against anyone. Only hard rules are
evaluated, on the current rules (S10-Q1).

Speed (AC-12): a change to some people's cells can only create new violations in
rules about those people, or in rules shared by everyone (coverage, pairing).
``ChangeChecker`` therefore evaluates the shared rules on the whole roster and the
person-scoped rules on the changed people's cells alone.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import date
from typing import Any

from nsched_engine.check import evaluate
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import History
from nsched_engine.problem.validate import ValidatedProblem

from nsched_api.domain.quality import map_roster_to_seasonal, map_shift_for_day, seasonal_maps
from nsched_api.domain.workbench import rule_labels

Roster = dict[tuple[str, date], str]
Key = tuple[str, str | None, tuple[date, ...]]

# Templates whose violations depend only on one person's own cells.
PERSONAL = frozenset({"T03", "T04", "T05", "T06", "T07", "T13"})


def hard_only(problem: ValidatedProblem) -> ValidatedProblem:
    """The same problem with only its hard rules: soft rules cannot block a change."""
    return _with_rules(problem, [r for r in problem.model.rules if r.priority == "hard"])


def _with_rules(problem: ValidatedProblem, rules: Iterable[Any]) -> ValidatedProblem:
    rules = tuple(rules)
    model = problem.model.model_copy(update={"rules": rules})
    return replace(problem, model=model, params={r.id: problem.params[r.id] for r in rules})


def violations(problem: ValidatedProblem, roster: Mapping[tuple[str, date], str]) -> set[Key]:
    orig_day_to_ecode, _ = seasonal_maps(problem)
    eval_roster = map_roster_to_seasonal(roster, orig_day_to_ecode)
    return {(v.rule_id, v.staff_id, v.dates) for v in evaluate(problem, eval_roster).violations}


class ChangeChecker:
    """Hard violations of a roster, evaluated per changed person (see module notes)."""

    def __init__(self, problem: ValidatedProblem) -> None:
        hard = hard_only(problem)
        self._seasonal_map, self._seasonal_aliases = seasonal_maps(problem)
        self.shared = _with_rules(hard, [r for r in hard.rules if r.template not in PERSONAL])
        self._personal_rules = [r for r in hard.rules if r.template in PERSONAL]
        self._hard = hard
        self._members = {s.id: s for s in problem.staff}
        self._cache: dict[str, ValidatedProblem] = {}

    def _personal(self, staff: str) -> ValidatedProblem:
        if staff not in self._cache:
            model = self._hard.model
            sub = model.model_copy(
                update={
                    "staff": (self._members[staff],),
                    "rules": tuple(self._personal_rules),
                    "fixed": tuple(f for f in model.fixed if f.staff_id == staff),
                    "baseline": (),
                    "history": History(
                        tail=tuple(c for c in model.history.tail if c.staff_id == staff)
                    ),
                }
            )
            self._cache[staff] = replace(
                self._hard,
                model=sub,
                params={r.id: self._hard.params[r.id] for r in self._personal_rules},
            )
        return self._cache[staff]

    def shared_violations(self, roster: Mapping[tuple[str, date], str]) -> set[Key]:
        eval_roster = map_roster_to_seasonal(roster, self._seasonal_map)
        return {
            (v.rule_id, v.staff_id, v.dates) for v in evaluate(self.shared, eval_roster).violations
        }

    def personal(self, roster: Roster, staff: str) -> set[Key]:
        own = {
            (s, d): map_shift_for_day(v, d, self._seasonal_map)
            for (s, d), v in roster.items()
            if s == staff
        }
        return {
            (v.rule_id, v.staff_id, v.dates)
            for v in evaluate(self._personal(staff), own).violations
        }

    def new(self, before: Roster, after: Roster, people: Iterable[str], shared_before=None):
        """Hard violations ``after`` has and ``before`` has not, for a change to ``people``."""
        found = self.shared_violations(after) - (
            shared_before if shared_before is not None else self.shared_violations(before)
        )
        for staff in people:
            found |= self.personal(after, staff) - self.personal(before, staff)
        return found


def rest_code(problem: ValidatedProblem) -> str:
    rest = sorted(
        (s for s in problem.shift_types if s.state == "rest"),
        key=lambda s: ("off" not in s.tags, s.code),
    )
    if not rest:
        raise ValueError("no rest shift type")
    return rest[0].code


def _labels(problem: ValidatedProblem, keys: set[Key]) -> list[str]:
    labels = rule_labels(problem)
    return sorted({labels.get(k[0], k[0]) for k in keys})


def _remaining(
    problem: ValidatedProblem,
    index: ProblemIndex,
    roster: Roster,
    staff: str,
    seasonal_map: Mapping[tuple[str, date], str] | None = None,
):
    member = next(s for s in problem.staff if s.id == staff)
    if not isinstance(member.params.get("target_minutes"), int):
        return None
    target = index.prorated_target(staff, None)
    shifts = {s.code: s for s in problem.shift_types}
    paid = 0
    for (s, d), c in roster.items():
        if s != staff:
            continue
        eff = map_shift_for_day(c, d, seasonal_map) if seasonal_map else c
        if eff in shifts:
            paid += shifts[eff].paid_minutes
    return target - paid


def cover_candidates(
    problem: ValidatedProblem, roster: Roster, day: date, shift: str, absent: str
) -> dict[str, Any]:
    """Who can take ``shift`` on ``day`` in place of ``absent`` (S10-Q5)."""
    checker = ChangeChecker(problem)
    index = ProblemIndex.build(problem)
    nights = {s.code for s in problem.shift_types if "night" in s.tags}
    gap = dict(roster)
    gap[(absent, day)] = rest_code(problem)
    shared_before = checker.shared_violations(gap)
    candidates, unsuitable = [], []
    for member in problem.staff:
        staff = member.id
        if staff == absent or gap.get((staff, day)) == shift:
            continue
        trial = dict(gap)
        trial[(staff, day)] = shift
        new = checker.new(gap, trial, [staff], shared_before)
        if new:
            unsuitable.append({"staff": staff, "reasons": _labels(problem, new)})
            continue
        candidates.append(
            {
                "staff": staff,
                "current": gap.get((staff, day)),
                "remaining_minutes": _remaining(problem, index, gap, staff, checker._seasonal_map),
                "nights": sum(
                    1
                    for (s, d), c in gap.items()
                    if s == staff and map_shift_for_day(c, d, checker._seasonal_map) in nights
                ),
            }
        )
    candidates.sort(
        key=lambda c: (
            c["remaining_minutes"] is None,
            -(c["remaining_minutes"] or 0),
            c["nights"],
            c["staff"],
        )
    )
    return {
        "date": day.isoformat(),
        "shift_code": shift,
        "absent": absent,
        "candidates": candidates,
        "unsuitable": len(unsuitable),
        "unsuitable_examples": unsuitable[:5],
    }


def _swapped(roster: Roster, day: date, a: str, b: str) -> Roster:
    trial = dict(roster)
    trial[(a, day)], trial[(b, day)] = roster.get((b, day), ""), roster.get((a, day), "")
    return trial


def swap_problems(
    problem: ValidatedProblem, roster: Roster, day: date, a: str, b: str
) -> list[str]:
    """Labels of the hard rules a same-day swap between ``a`` and ``b`` would break."""
    checker = ChangeChecker(problem)
    return _labels(problem, checker.new(roster, _swapped(roster, day, a, b), [a, b]))


def swap_candidates(
    problem: ValidatedProblem,
    roster: Roster,
    day: date,
    staff: str,
    *,
    excluded_staff: Iterable[str] | None = None,
    staff_info: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    mine = roster.get((staff, day))
    excluded = set(excluded_staff or ())
    if staff in excluded:
        return {
            "date": day.isoformat(),
            "staff": staff,
            "my_shift": mine,
            "candidates": [],
            "unsuitable": 0,
        }
    checker = ChangeChecker(problem)
    shared_before = checker.shared_violations(roster)
    candidates: list[dict[str, Any]] = []
    unsuitable = 0
    for member in problem.staff:
        other = member.id
        theirs = roster.get((other, day))
        if other == staff or theirs is None or theirs == mine or other in excluded:
            continue
        trial = _swapped(roster, day, staff, other)
        if checker.new(roster, trial, [staff, other], shared_before):
            unsuitable += 1
        else:
            item: dict[str, Any] = {"staff": other, "their_shift": theirs, "my_shift": mine}
            if staff_info is not None and other in staff_info:
                info = staff_info[other]
                if "staff_id" in info:
                    item["staff_id"] = info["staff_id"]
                if "staff_name" in info:
                    item["staff_name"] = info["staff_name"]
            candidates.append(item)
    return {
        "date": day.isoformat(),
        "staff": staff,
        "my_shift": mine,
        "candidates": candidates,
        "unsuitable": unsuitable,
    }
