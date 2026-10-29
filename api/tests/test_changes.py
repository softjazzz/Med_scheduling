"""S10 AC-07 .. AC-14: gap repair, cover candidates, swaps."""

from __future__ import annotations

from typing import Any

from conftest import Api, World, assert_problem
from fastapi import FastAPI
from wardkit import Ward, entry, make_period, small_ward

from nsched_api.worker import Worker


def published(app: FastAPI, ward: Ward) -> tuple[str, dict[str, Any]]:
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    assert ward.api.post(base + "/solve-jobs", {}).status_code == 202
    Worker(app.state.db).run_once()
    assert ward.api.post(base + "/publish", {"expected_version": 1}).status_code == 200
    return base, ward.api.get(base + "/rosters/1").json()


def staff_id(ward: Ward, code: str) -> str:
    return next(s["id"] for s in ward.staff if s["code"] == code)


def working(roster: dict[str, Any], index: int) -> list[str]:
    return sorted(c for c, row in roster["cells"].items() if row[index] in {"A", "N"})


def violations_of(head: Api, base: str, cells: dict[str, list[str]]) -> set[tuple]:
    check = head.post(base + "/rosters/validate", {"base_version": 1, "cells": cells}).json()
    return {(v["rule_id"], v["staff"], tuple(v["dates"])) for v in check["violations"]}


def constructed_repair_roster(ward: Ward) -> tuple[str, dict[str, Any]]:
    """Publish the AC-09 case with a known two-cell cover, keeping every ward rule."""
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    weeks = (
        "NN休休休休休",
        "A休A休A休A",
        "A休A休A休A",
        "休休NN休休休",
        "休A休A休A休",
        "休A休A休A休",
        "休休休休NNN",
        "休休休休休休休",
    )
    assert len(ward.staff) == len(weeks)
    cells = {ward.code_of(i): list(week) * 2 for i, week in enumerate(weeks)}
    checked = ward.api.post(base + "/rosters/validate", {"base_version": 0, "cells": cells})
    assert checked.status_code == 200, checked.text
    assert checked.json()["violations"] == []
    saved = ward.api.post(base + "/rosters", {"expected_version": 0, "cells": cells})
    assert saved.status_code == 201, saved.text
    assert saved.json()["version"] == 1 and saved.json()["publishable"] is True
    confirmed = ward.api.post(base + "/publish", {"expected_version": 1})
    assert confirmed.status_code == 200, confirmed.text
    return base, ward.api.get(base + "/rosters/1").json()


def test_repair_produces_a_minimal_candidate(app: FastAPI, head: Api, world: World) -> None:
    """AC-07, AC-08, AC-09."""
    ward = small_ward(head, world)
    base, roster = constructed_repair_roster(ward)
    day = 6
    absent = ward.code_of(1)
    date = roster["dates"][day]
    resp = head.post(
        base + "/repairs",
        {
            "staff_id": staff_id(ward, absent),
            "start_date": date,
            "end_date": date,
            "expected_version": 1,
        },
    )
    assert resp.status_code == 202, resp.text
    job = resp.json()
    assert job["kind"] == "repair"
    snap = head.get(f"{ward.base}/solve-jobs/{job['id']}/input").json()["problem"]
    fixed = {(f["staff_id"], f["date"]) for f in snap["fixed"] if f["reason"] == "published"}
    assert fixed == {(c, d) for c in roster["cells"] for d in roster["dates"][:day]}
    assert len(snap["baseline"]) == len(roster["cells"]) * len(roster["dates"])
    assert any(r["template"] == "T12" for r in snap["rules"])
    assert any(
        r["template"] == "T04" and r["params"]["staff"] == {"ids": [absent]} for r in snap["rules"]
    )

    Worker(app.state.db).run_once()
    done = head.get(f"{ward.base}/solve-jobs/{job['id']}").json()
    result = done["result"]
    assert result["status"] in {"optimal", "time_limit"} and result["adopted"] is False
    assert result["roster_version"] == 2
    diff = done["diff"]
    assert diff["from"] == 1 and diff["to"] == 2
    assert 1 <= diff["changed_people"] <= 3, diff
    assert all(c["date"] >= date for c in diff["changes"])
    period = head.get(base).json()
    assert (period["roster_version"], period["published_version"]) == (1, 1)
    candidate = head.get(base + "/rosters/2").json()
    assert candidate["source"] == "repair"
    assert candidate["cells"][absent][day] not in {"A", "N"}

    confirmed = head.post(base + "/publish", {"expected_version": 1, "version": 2})
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["kind"] == "repair"
    assert sorted(body["notify"]) == sorted({c["staff"] for c in diff["changes"]})


def test_repair_preconditions(app: FastAPI, head: Api, world: World) -> None:
    """AC-07: published period and current published version required."""
    ward = small_ward(head, world)
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    body = {
        "staff_id": ward.staff[0]["id"],
        "start_date": "2026-12-10",
        "end_date": "2026-12-10",
        "expected_version": 1,
    }
    assert_problem(head.post(base + "/repairs", body), 409, "PERIOD_NOT_PUBLISHED")
    other = small_ward_period(app, head, ward)
    assert_problem(
        head.post(other + "/repairs", body | {"expected_version": 9}), 409, "VERSION_CONFLICT"
    )


def small_ward_period(app: FastAPI, head: Api, ward: Ward) -> str:
    period = make_period(ward, "2026-12-21", "2026-12-31")
    base = f"{ward.base}/periods/{period['id']}"
    head.post(base + "/solve-jobs", {})
    Worker(app.state.db).run_once()
    head.post(base + "/publish", {"expected_version": 1})
    return base


def test_repair_without_a_solution_gives_a_diagnosis(app: FastAPI, head: Api, world: World):
    """AC-11: the only senior nurse cannot be replaced on nights."""
    rules = [
        entry("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
        entry(
            "cov-N-senior",
            "T02",
            {"staff": {"labels_any": ["N3"]}, "shifts": {"codes": ["N"]}, "min": 1},
        ),
    ]
    ward = small_ward(head, world, n_staff=2, rules=rules)
    base, roster = published(app, ward)
    senior = ward.code_of(0)
    date = roster["dates"][3]
    job = head.post(
        base + "/repairs",
        {
            "staff_id": staff_id(ward, senior),
            "start_date": date,
            "end_date": date,
            "expected_version": 1,
        },
    ).json()
    Worker(app.state.db).run_once()
    done = head.get(f"{ward.base}/solve-jobs/{job['id']}").json()
    assert done["result"]["status"] == "infeasible"
    assert done["result"]["roster_version"] is None and done["diff"] is None
    assert done["result"]["diagnosis"]["suggestions"]


def test_cover_candidates(app: FastAPI, head: Api, world: World) -> None:
    """AC-12: only people whose cover adds no hard violation, ranked by remaining hours."""
    ward = small_ward(head, world)
    base, roster = published(app, ward)
    day = 6
    absent = working(roster, day)[0]
    shift = roster["cells"][absent][day]
    date = roster["dates"][day]
    resp = head.get(
        base + "/cover-candidates", params={"date": date, "shift_code": shift, "absent": absent}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    candidates = body["candidates"]
    assert body["unsuitable"] + len(candidates) == len(roster["cells"]) - 1 - sum(
        1 for c, row in roster["cells"].items() if c != absent and row[day] == shift
    )
    gap = {c: list(r) for c, r in roster["cells"].items()}
    gap[absent][day] = "休"
    before = violations_of(head, base, gap)
    for cand in candidates:
        cells = {c: list(r) for c, r in gap.items()}
        cells[cand["staff"]][day] = shift
        assert violations_of(head, base, cells) - before == set(), cand
    remaining = [c["remaining_minutes"] for c in candidates]
    assert remaining == sorted(remaining, reverse=True)


def test_swaps(app: FastAPI, head: Api, world: World) -> None:
    """AC-13, AC-14."""
    ward = small_ward(head, world)
    base, roster = published(app, ward)
    for day in range(len(roster["dates"])):
        for staff in sorted(roster["cells"]):
            resp = head.get(
                base + "/swap-candidates", params={"staff": staff, "date": roster["dates"][day]}
            )
            assert resp.status_code == 200, resp.text
            if resp.json()["candidates"]:
                break
        else:
            continue
        break
    else:
        raise AssertionError("no swap candidates at all")
    body = resp.json()
    date = roster["dates"][day]
    partner = body["candidates"][0]["staff"]
    assert roster["cells"][partner][day] != roster["cells"][staff][day]
    swapped = {c: list(r) for c, r in roster["cells"].items()}
    swapped[staff][day], swapped[partner][day] = swapped[partner][day], swapped[staff][day]
    assert violations_of(head, base, swapped) - violations_of(head, base, roster["cells"]) == set()

    others = [
        c
        for c in roster["cells"]
        if c not in {staff, partner}
        and roster["cells"][c][day] != roster["cells"][staff][day]
        and c not in {x["staff"] for x in body["candidates"]}
    ]
    if others:
        refused = head.post(
            base + "/swaps",
            {"staff_a": staff, "staff_b": others[0], "date": date, "expected_version": 1},
        )
        assert_problem(refused, 422, "SWAP_NOT_ALLOWED")

    done = head.post(
        base + "/swaps", {"staff_a": staff, "staff_b": partner, "date": date, "expected_version": 1}
    )
    assert done.status_code == 200, done.text
    result = done.json()
    assert result["kind"] == "swap" and sorted(result["notify"]) == sorted([staff, partner])
    new = head.get(base + f"/rosters/{result['published_version']}").json()
    assert new["source"] == "swap" and new["cells"][staff][day] == roster["cells"][partner][day]

    # with an unpublished draft pending, swaps are refused
    head.post(
        base + "/rosters", {"expected_version": result["published_version"], "cells": new["cells"]}
    )
    pending = head.post(
        base + "/swaps",
        {
            "staff_a": staff,
            "staff_b": partner,
            "date": date,
            "expected_version": result["published_version"],
        },
    )
    assert_problem(pending, 409, "UNPUBLISHED_CHANGES")


def test_split_checking_equals_full_checking(app: FastAPI, head: Api, world: World) -> None:
    """The per-person shortcut (ChangeChecker) finds exactly the new violations that a
    full evaluation finds, for every single-cell change and for same-day swaps."""
    from datetime import date as Date

    from nsched_engine.problem.validate import parse_problem

    from nsched_api.domain.changes import ChangeChecker, hard_only, violations
    from nsched_api.domain.rosters import cells_to_roster

    ward = small_ward(head, world)
    base, roster = published(app, ward)
    job = head.post(
        base + "/repairs",
        {
            "staff_id": ward.staff[0]["id"],
            "start_date": roster["dates"][3],
            "end_date": roster["dates"][3],
            "expected_version": 1,
        },
    ).json()
    snap = head.get(f"{ward.base}/solve-jobs/{job['id']}/input").json()["problem"]
    parsed = parse_problem(snap)
    assert parsed.problem is not None
    problem = parsed.problem
    full, split = hard_only(problem), ChangeChecker(problem)
    start = Date.fromisoformat(roster["dates"][0])
    before = cells_to_roster(roster["cells"], start)
    full_before = violations(full, before)
    codes = [s.code for s in problem.shift_types]
    checked = 0
    for staff in roster["cells"]:
        for i, d in enumerate(roster["dates"]):
            day = Date.fromisoformat(d)
            for code in codes:
                after = dict(before)
                after[(staff, day)] = code
                expected = violations(full, after) - full_before
                assert split.new(before, after, [staff]) == expected, (staff, d, code)
                checked += 1
            other = sorted(roster["cells"])[(i + 1) % len(roster["cells"])]
            if other != staff:
                after = dict(before)
                after[(staff, day)], after[(other, day)] = (
                    before[(other, day)],
                    before[(staff, day)],
                )
                expected = violations(full, after) - full_before
                assert split.new(before, after, [staff, other]) == expected, (staff, other, d)
    assert checked == len(roster["cells"]) * len(roster["dates"]) * len(codes)
