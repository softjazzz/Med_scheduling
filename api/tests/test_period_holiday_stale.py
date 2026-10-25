"""S21C: holiday changes invalidate roster versions through the public API."""

from __future__ import annotations

from conftest import Api, World, assert_problem
from wardkit import entry, make_period, small_ward


def test_changed_holidays_invalidate_saved_roster(head: Api, world: World) -> None:
    """AC-C1/C2: a saved roster becomes stale when its holiday input changes."""
    ward = small_ward(head, world, n_staff=1, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    cells = {ward.code_of(0): ["休"] * 14}
    saved = head.post(base + "/rosters", {"expected_version": 0, "cells": cells})
    assert saved.status_code == 201, saved.text
    assert saved.json()["publishable"] is True
    original = head.get(base + "/rosters/1").json()
    assert original["stale"] is False
    assert head.get(base).json()["requests_version"] == 0

    patched = head.patch(base, {"expected_version": 1, "holidays": ["2026-12-12"]})
    assert patched.status_code == 200, patched.text
    assert patched.json()["requests_version"] == 1
    current = head.get(base).json()
    assert (current["version"], current["requests_version"], current["holidays"]) == (
        2,
        1,
        ["2026-12-12"],
    )
    versions = head.get(base + "/rosters").json()
    assert len(versions) == 1 and versions[0]["stale"] is True
    changed = head.get(base + "/rosters/1").json()
    assert changed == original | {"stale": True}


def test_same_holiday_set_keeps_saved_roster_current(head: Api, world: World) -> None:
    """AC-C1/C2: order and duplicate dates do not represent new scheduling input."""
    ward = small_ward(head, world, n_staff=1, rules=[])
    period = make_period(ward, holidays=["2026-12-12", "2026-12-13"])
    base = f"{ward.base}/periods/{period['id']}"
    cells = {ward.code_of(0): ["休"] * 14}
    saved = head.post(base + "/rosters", {"expected_version": 0, "cells": cells})
    assert saved.status_code == 201, saved.text
    original = head.get(base + "/rosters/1").json()

    for expected_version, holidays in (
        (1, ["2026-12-12", "2026-12-13"]),
        (2, ["2026-12-13", "2026-12-12"]),
        (3, ["2026-12-13", "2026-12-12", "2026-12-13"]),
    ):
        patched = head.patch(base, {"expected_version": expected_version, "holidays": holidays})
        assert patched.status_code == 200, patched.text
        current = head.get(base).json()
        assert current == patched.json()
        assert current["version"] == expected_version + 1
        assert current["requests_version"] == 0
        assert current["holidays"] == ["2026-12-12", "2026-12-13"]
        assert head.get(base + "/rosters/1").json() == original
        assert head.get(base + "/rosters").json()[0]["stale"] is False


def test_publication_checks_current_holidays_not_saved_snapshot(head: Api, world: World) -> None:
    """AC-C3: a holiday-only hard rule is enforced even for an older clean version."""
    ward = small_ward(
        head,
        world,
        n_staff=1,
        rules=[
            entry(
                "holiday-day-cover",
                "T02",
                {"shifts": {"codes": ["A"]}, "dates": {"holidays": True}, "min": 1},
                allow_empty=True,
                label="节假日白班至少1人",
            )
        ],
    )
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    cells = {ward.code_of(0): ["休"] * 14}
    saved = head.post(base + "/rosters", {"expected_version": 0, "cells": cells})
    assert saved.status_code == 201, saved.text
    assert saved.json()["publishable"] is True

    patched = head.patch(base, {"expected_version": 1, "holidays": ["2026-12-12"]})
    assert patched.status_code == 200, patched.text
    blocked = assert_problem(
        head.post(base + "/publish", {"expected_version": 1}), 422, "PUBLISH_BLOCKED"
    )
    assert any(
        item["rule_id"] == "holiday-day-cover" and item["dates"] == ["2026-12-12"]
        for item in blocked["errors"]
    )
    assert head.get(base + "/publications").json() == []
    assert head.get(base).json()["published_version"] is None
    # The saved snapshot stays clean; only the current input prohibits publication.
    assert head.get(base + "/rosters/1").json()["hard_violations"] == 0

    restored = head.patch(base, {"expected_version": 2, "holidays": []})
    assert restored.status_code == 200, restored.text
    assert head.get(base + "/rosters/1").json()["stale"] is True
    published = head.post(base + "/publish", {"expected_version": 1})
    assert published.status_code == 200, published.text
    assert head.get(base).json()["published_version"] == 1
