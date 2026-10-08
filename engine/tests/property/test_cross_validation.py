"""Solver vs. independent checker cross-validation (S01 AC-22).

1. Compilation is not weaker than the checker: any roster the solver returns
   passes the checker (``solve`` would otherwise report ``error``).
2. Compilation is not stricter than the checker: a roster the checker accepts,
   fully fixed, must be accepted by the solver.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from hypothesis import HealthCheck, assume, event, given, settings
from hypothesis import strategies as st
from strategies import ALL_CODES, REST, problems

from nsched_engine.check import check
from nsched_engine.index import ProblemIndex
from nsched_engine.problem import parse_problem
from nsched_engine.solve import SolveOptions, solve

OPTS = SolveOptions(workers=1, seed=0, time_limit_s=10, diagnose=False)
SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@SETTINGS
@given(problems())
def test_solver_output_always_passes_the_checker(payload: dict[str, Any]) -> None:
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None

    result = solve(parsed.problem, OPTS)
    event(f"status={result.status}")
    event(f"rules={len(payload['rules'])}")

    assert result.status in {"feasible", "infeasible"}, (result.status, result.violations)
    if result.status == "feasible":
        assert result.roster is not None
        assert check(parsed.problem, result.roster) == ()


@SETTINGS
@given(problems(max_rules=6), st.data())
def test_checker_valid_roster_is_accepted_by_solver(
    payload: dict[str, Any], data: st.DataObject
) -> None:
    parsed = parse_problem(payload)
    assume(parsed.problem is not None)
    assert parsed.problem is not None
    index = ProblemIndex.build(parsed.problem)

    roster = _structured_roster(payload, data) if data.draw(st.booleans()) else None
    event(f"source={'random' if roster is None else 'structured'}")
    if roster is None:
        # Random roster that respects must-rest days (structural rules).
        roster = {}
        for member in parsed.problem.staff:
            for day in index.dates:
                choices = REST if index.must_rest(member.id, day) else ALL_CODES
                roster[(member.id, day)] = data.draw(st.sampled_from(choices))

    # Keep only rules this roster satisfies.
    broken = {v.rule_id for v in check(parsed.problem, roster)}
    payload = dict(payload)
    payload["rules"] = [r for r in payload["rules"] if r["id"] not in broken]
    payload["fixed"] = [
        {"staff_id": s, "date": d.isoformat(), "shift_code": c, "reason": "locked"}
        for (s, d), c in sorted(roster.items())
    ]
    event(f"kept_rules={len(payload['rules'])}")
    reduced = parse_problem(payload)
    assert reduced.problem is not None, reduced.issues
    assert check(reduced.problem, roster) == ()

    result = solve(reduced.problem, OPTS)

    assert result.status == "feasible", (result.status, payload["rules"])
    assert result.roster == roster


def _structured_roster(
    payload: dict[str, Any], data: st.DataObject
) -> dict[tuple[str, date], str] | None:
    """A solver roster for a random subset of the rules (None if that subset fails).

    It satisfies many more of the remaining rules than a uniformly random roster,
    which makes the "not stricter" property far more demanding.
    """
    subset = dict(payload)
    subset["rules"] = [r for r in payload["rules"] if data.draw(st.booleans())]
    parsed = parse_problem(subset)
    if parsed.problem is None:
        return None
    result = solve(parsed.problem, OPTS)
    return result.roster
