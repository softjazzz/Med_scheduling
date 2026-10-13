"""S19 AC-01: only explicitly authorized changes may replace a published roster."""

from __future__ import annotations

from conftest import Api, World, assert_problem
from fastapi import FastAPI
from wardkit import make_period, small_ward

from nsched_api.worker import Worker


def test_draft_saved_before_first_publication_cannot_replace_published_cells(
    head: Api, world: World
) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    original = {s["code"]: ["休"] * 14 for s in ward.staff}
    changed = {s: list(row) for s, row in original.items()}
    changed[ward.code_of(0)][0] = "A"
    for expected, cells in ((0, original), (1, changed)):
        saved = head.post(base + "/rosters", {"expected_version": expected, "cells": cells})
        assert saved.status_code == 201, saved.text
        assert saved.json()["publishable"] is True
    first = head.post(base + "/publish", {"expected_version": 2, "version": 1})
    assert first.status_code == 200, first.text

    assert_problem(
        head.post(base + "/publish", {"expected_version": 1, "version": 2}),
        422,
        "PUBLISHED_CHANGE_NOT_AUTHORIZED",
    )
    state = head.get(base).json()
    assert (state["roster_version"], state["published_version"]) == (1, 1)
    assert [p["version"] for p in head.get(base + "/publications").json()] == [1]


def test_unlock_permission_expires_when_its_publication_baseline_changes(
    head: Api, world: World
) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    original = {s["code"]: ["休"] * 14 for s in ward.staff}
    assert (
        head.post(base + "/rosters", {"expected_version": 0, "cells": original}).status_code == 201
    )
    assert head.post(base + "/publish", {"expected_version": 1}).status_code == 200
    for expected, code in ((1, "A"), (2, "N")):
        changed = {s: list(row) for s, row in original.items()}
        changed[ward.code_of(0)][0] = code
        saved = head.post(
            base + "/rosters",
            {"expected_version": expected, "cells": changed, "unlock_reason": "合成调整"},
        )
        assert saved.status_code == 201, saved.text
    assert head.post(base + "/publish", {"expected_version": 3}).status_code == 200

    assert_problem(
        head.post(base + "/publish", {"expected_version": 3, "version": 2}),
        409,
        "PUBLICATION_BASE_CHANGED",
    )
    assert head.get(base).json()["published_version"] == 3


def test_old_repair_candidate_cannot_undo_a_newer_publication(
    app: FastAPI, head: Api, world: World
) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    original = {s["code"]: ["A"] * 14 for s in ward.staff}
    assert (
        head.post(base + "/rosters", {"expected_version": 0, "cells": original}).status_code == 201
    )
    assert head.post(base + "/publish", {"expected_version": 1}).status_code == 200
    repair = head.post(
        base + "/repairs",
        {
            "staff_id": ward.staff[0]["id"],
            "start_date": "2026-12-13",
            "end_date": "2026-12-13",
            "expected_version": 1,
        },
    )
    assert repair.status_code == 202, repair.text
    Worker(app.state.db).run_once()
    candidate = head.get(base + "/rosters/2").json()
    assert candidate["source"] == "repair" and candidate["publishable"]
    # Make a later authorized publication that also satisfies the recorded leave.
    changed = candidate["cells"]
    changed[ward.code_of(1)][0] = "N"
    saved = head.post(
        base + "/rosters",
        {"expected_version": 1, "cells": changed, "unlock_reason": "合成调整"},
    )
    assert saved.status_code == 201 and saved.json()["version"] == 3, saved.text
    assert head.post(base + "/publish", {"expected_version": 3}).status_code == 200

    assert_problem(
        head.post(base + "/publish", {"expected_version": 3, "version": 2}),
        409,
        "PUBLICATION_BASE_CHANGED",
    )
    assert head.get(base).json()["published_version"] == 3


def test_unchanged_old_draft_may_be_published_without_unlocking(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=2, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    cells = {s["code"]: ["休"] * 14 for s in ward.staff}
    for expected in (0, 1):
        assert (
            head.post(base + "/rosters", {"expected_version": expected, "cells": cells}).status_code
            == 201
        )
    assert head.post(base + "/publish", {"expected_version": 2, "version": 1}).status_code == 200
    same = head.post(base + "/publish", {"expected_version": 1, "version": 2})
    assert same.status_code == 200, same.text
    assert same.json()["changed_cells"] == 0 and same.json()["notify"] == []
