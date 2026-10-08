"""Rule cards (S01 AC-26; constraint model section 7).

Every card is pure configuration (``fixtures/R*.yaml``). For each card:

* the feasible problem must solve, pass the checker and satisfy the card's core
  semantics (asserted below, independently of both solver and checker);
* the infeasible variant must be reported ``infeasible`` with a diagnosis that
  points at the expected rules.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from nsched_engine.check import check
from nsched_engine.problem import ValidatedProblem, parse_problem
from nsched_engine.solve import SolveOptions, solve

FIXTURES = Path(__file__).parent / "fixtures"
CARD_FILES = sorted(FIXTURES.glob("R*.yaml"), key=lambda p: int(p.stem[1:]))
OPTS = SolveOptions(workers=8, seed=0, time_limit_s=60, diagnose_time_limit_s=60)

Roster = dict[tuple[str, date], str]


def load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def parsed(payload: dict[str, Any]) -> ValidatedProblem:
    result = parse_problem(payload)
    assert result.problem is not None, result.issues
    return result.problem


def infeasible_payload(card: dict[str, Any]) -> dict[str, Any]:
    payload = copy.deepcopy(card["problem"])
    variant = card["infeasible"]
    for rule in payload["rules"]:
        rule["params"].update(variant.get("rules_update", {}).get(rule["id"], {}))
    payload["rules"].extend(copy.deepcopy(variant.get("rules_add", [])))
    return payload


def by_staff(roster: Roster) -> dict[str, list[str]]:
    rows: dict[str, list[tuple[date, str]]] = defaultdict(list)
    for (staff_id, day), code in roster.items():
        rows[staff_id].append((day, code))
    return {s: [code for _, code in sorted(cells)] for s, cells in rows.items()}


def runs(row: list[str], codes: set[str]) -> list[tuple[int, int]]:
    out, start = [], None
    for i, code in enumerate([*row, ""]):
        if code in codes and start is None:
            start = i
        elif code not in codes and start is not None:
            out.append((start, i - 1))
            start = None
    return out


# -- card semantics (independent of solver and checker) -----------------------------------


def r1(problem: ValidatedProblem, roster: Roster) -> None:
    for row in by_staff(roster).values():
        for i, code in enumerate(row):
            if code == "夜下":
                assert i > 0 and row[i - 1] == "N"
    weekly: dict[tuple[str, int], int] = defaultdict(int)
    for (staff_id, day), code in roster.items():
        if code == "休":  # 夜下 does not count as a rest day
            weekly[(staff_id, day.isocalendar().week)] += 1
    for staff in problem.staff:
        for week in {d.isocalendar().week for (_, d) in roster}:
            assert weekly[(staff.id, week)] >= 2


def r2(problem: ValidatedProblem, roster: Roster) -> None:
    for row in by_staff(roster).values():
        last = len(row) - 1
        for start, end in runs(row, {"夜"}):
            if start > 0 and end < last:
                assert end - start + 1 == 2
            if end + 1 <= last:
                assert row[end + 1] == "下"
            if end + 2 <= last:
                assert row[end + 2] == "休"


def r3(problem: ValidatedProblem, roster: Roster) -> None:
    for row in by_staff(roster).values():
        for i, code in enumerate(row[:-1]):
            if code == "卡":
                assert row[i + 1] == "休"


def r5(problem: ValidatedProblem, roster: Roster) -> None:
    for (staff_id, day), code in roster.items():
        if staff_id in {"S01", "S02"}:
            assert code in {"办", "休", "夜下"}
        if day.weekday() >= 5:
            assert code != "办"
    for day in {d for (_, d) in roster if d.weekday() < 5}:
        assert any(roster[(s, day)] == "办" for s in ("S01", "S02"))


def r6(problem: ValidatedProblem, roster: Roster) -> None:
    work = {"A", "P", "N"}
    for (staff_id, day), code in roster.items():
        if staff_id == "S05":
            assert code not in work
        if staff_id == "S12" and day < date(2026, 11, 9):
            assert code not in work


def r11(problem: ValidatedProblem, roster: Roster) -> None:
    for (staff_id, _), code in roster.items():
        if staff_id in {"S01", "S02", "S03", "S04"}:
            assert code not in {"A分", "P分"}
    for (staff_id, day), code in roster.items():
        nxt = roster.get((staff_id, day + timedelta(days=1)))
        assert not (code == "P分" and nxt == "A本")


SEMANTICS: dict[str, Callable[[ValidatedProblem, Roster], None]] = {
    "R1": r1,
    "R2": r2,
    "R3": r3,
    "R5": r5,
    "R6": r6,
    "R11": r11,
}


# -- tests ------------------------------------------------------------------------------------


def test_every_card_has_semantics() -> None:
    assert {p.stem for p in CARD_FILES} == set(SEMANTICS)


@pytest.mark.parametrize("path", CARD_FILES, ids=lambda p: p.stem)
def test_card_feasible(path: Path) -> None:
    card = load(path)
    problem = parsed(card["problem"])

    result = solve(problem, OPTS)

    assert result.status == "feasible", (result.status, result.message)
    assert result.roster is not None
    assert check(problem, result.roster) == ()
    SEMANTICS[card["id"]](problem, result.roster)


@pytest.mark.parametrize("path", CARD_FILES, ids=lambda p: p.stem)
def test_card_infeasible_variant(path: Path) -> None:
    card = load(path)
    expect = card["infeasible"]["expect"]

    result = solve(parsed(infeasible_payload(card)), OPTS)

    assert result.status == "infeasible", result.status
    assert result.roster is None and result.publishable is False
    diagnosis = result.diagnosis
    assert diagnosis is not None
    if "conflict_includes" in expect:
        assert diagnosis.conflict is not None, diagnosis.summary
        assert diagnosis.conflict.verified
        assert set(expect["conflict_includes"]) <= set(diagnosis.conflict.rule_ids)
    if "gap_rule" in expect:
        gaps = [g for g in diagnosis.gaps if g.rule_id == expect["gap_rule"]]
        assert gaps, diagnosis.summary
        assert any({e.reason for e in g.excluded} == set(expect["gap_reasons"]) for g in gaps)
