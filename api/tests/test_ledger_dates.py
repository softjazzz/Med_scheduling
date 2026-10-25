"""S21F: ledger date semantics through the public API (S14-Q2, Q3a, Q4, Q4a; S10-Q8)."""

from __future__ import annotations

from typing import Any

from conftest import Api, World
from fastapi import FastAPI
from test_ledgers import LEDGER_RULES, generate, job_ledgers, save_manual
from wardkit import Ward, make_period, small_ward


def _nights(ward: Ward, code: str, days: int, at: list[int]) -> dict[str, list[str]]:
    cells = {s["code"]: ["休"] * days for s in ward.staff}
    for i in at:
        cells[code][i] = "N"
    return cells


def _opening(head: Api, ward: Ward, as_of: str, counts: dict[str, int]) -> None:
    version = head.get(ward.base).json()["config_version"]
    resp = head.put(
        f"{ward.base}/ledgers/nights/opening",
        {"expected_version": version, "as_of": as_of, "counts": counts},
    )
    assert resp.status_code == 200, resp.text


def test_h2_an_opening_dated_after_the_new_period_is_ignored_entirely(
    head: Api, world: World
) -> None:
    """S14-Q4a: not applicable -> no opening count and no period excluded by its date."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    who = ward.code_of(0)
    earlier = make_period(ward, "2026-11-23", "2026-12-06")
    save_manual(ward, earlier, _nights(ward, who, 14, [1, 4]), 0)
    _opening(head, ward, "2027-01-01", {who: 5})  # after the next period starts
    ledgers = job_ledgers(ward, make_period(ward, "2026-12-07", "2026-12-20"))
    assert ledgers["nights"][who] == 2


def test_h2_an_applicable_opening_still_replaces_earlier_periods(head: Api, world: World) -> None:
    """S14-Q4 unchanged: as_of before the new period and inside the window."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    who = ward.code_of(0)
    earlier = make_period(ward, "2026-11-09", "2026-11-22")
    save_manual(ward, earlier, _nights(ward, who, 14, [1, 4]), 0)
    _opening(head, ward, "2026-11-30", {who: 5})
    ledgers = job_ledgers(ward, make_period(ward, "2026-12-07", "2026-12-20"))
    assert ledgers["nights"][who] == 5


def test_h1_a_period_starting_on_the_opening_date_is_covered_by_it(head: Api, world: World) -> None:
    """S14-Q4: only periods starting after the opening date are counted on top of it."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    who = ward.code_of(0)
    same_day = make_period(ward, "2026-11-23", "2026-12-06")
    save_manual(ward, same_day, _nights(ward, who, 14, [1, 4, 9]), 0)
    _opening(head, ward, "2026-11-23", {who: 5})
    ledgers = job_ledgers(ward, make_period(ward, "2026-12-07", "2026-12-20"))
    assert ledgers["nights"][who] == 5


def test_h3_a_period_spanning_new_year_belongs_wholly_to_its_start_year(
    head: Api, world: World
) -> None:
    """S14-Q3a: whole period by start date, never split by day."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    who = ward.code_of(0)
    spanning = make_period(ward, "2026-12-28", "2027-01-10")
    save_manual(ward, spanning, _nights(ward, who, 14, [1, 6]), 0)  # 12-29 and 01-03
    next_year = make_period(ward, "2027-01-11", "2027-01-24")
    assert job_ledgers(ward, next_year)["nights"][who] == 0


def test_h4_ledger_follows_current_until_published_then_the_published_version(
    app: FastAPI, head: Api, world: World
) -> None:
    """S14-Q2 / S10-Q8: unpublished -> current version; published -> published version."""
    ward = small_ward(head, world, rules=LEDGER_RULES)
    earlier = make_period(ward, "2026-11-23", "2026-12-06")
    roster: dict[str, Any] = generate(app, ward, earlier)
    nights = {c: row.count("N") for c, row in roster["cells"].items()}
    later = make_period(ward, "2026-12-07", "2026-12-20")
    assert job_ledgers(ward, later)["nights"] == nights

    base = f"{ward.base}/periods/{earlier['id']}"
    published = head.post(base + "/publish", {"expected_version": roster["version"]})
    assert published.status_code == 200, published.text
    who = next(c for c, n in nights.items() if n)
    cells = {c: list(row) for c, row in roster["cells"].items()}
    cells[who][cells[who].index("N")] = "休"
    draft = head.post(
        base + "/rosters",
        {"expected_version": roster["version"], "cells": cells, "unlock_reason": "合成草案"},
    )
    assert draft.status_code == 201, draft.text
    assert job_ledgers(ward, later)["nights"] == nights  # the draft does not count
