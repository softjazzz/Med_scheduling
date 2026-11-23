"""S26 (1B) T2.1: multi-assignment publish interception, assignment diff & authorization guard."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import Api, World, assert_problem
from wardkit import make_period, small_ward

from nsched_api.domain.publishing import (
    changes_between_assignments,
    check_change_authorization,
    unlocked_assignments,
)
from nsched_api.errors import ApiError

STANDBY_SB = {
    "code": "SB",
    "display_name": "病区备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "16:00", "end": "20:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}


def _setup_week(head: Api, world: World) -> tuple[Any, str, list[str]]:
    ward = small_ward(head, world, n_staff=4, rules=[], extra_shifts=(STANDBY_SB,))
    period = make_period(ward, start="2026-12-07", end="2026-12-13")
    base = f"{ward.base}/periods/{period['id']}"
    dates = [f"2026-12-{day:02d}" for day in range(7, 14)]
    return ward, base, dates


def test_multi_assignment_publish_blocked_even_with_unlock_reason(head: Api, world: World) -> None:
    """AC-04 (P1): multi-assignment drafts are saved but publish is blocked before 2B+2C."""
    ward, base, dates = _setup_week(head, world)
    s0, s1, s2, s3 = (ward.code_of(i) for i in range(4))
    ward_scope = {"level": "ward", "id": str(world.ward)}

    # 1) Direct multi-assignment draft cannot be published
    multi: list[dict[str, Any]] = []
    for d in dates:
        multi.append({"staff": s0, "date": d, "slot": "primary", "shift_code": "A"})
        multi.append(
            {
                "staff": s0,
                "date": d,
                "slot": "standby",
                "shift_code": "SB",
                "service_scope": ward_scope,
            }
        )
        for s in (s1, s2, s3):
            multi.append({"staff": s, "date": d, "slot": "primary", "shift_code": "休"})

    v1 = head.post(base + "/rosters", {"expected_version": 0, "assignments": multi})
    assert v1.status_code == 201, v1.text
    v1_num = v1.json()["version"]
    pub1 = head.post(base + "/publish", {"expected_version": v1_num})
    assert_problem(pub1, 422, "PUBLISH_MULTI_ASSIGNMENT_NOT_READY")

    # 2) Published single-shift version -> add standby with unlock_reason -> publish STILL blocked
    period2 = make_period(ward, start="2026-12-14", end="2026-12-20")
    base2 = f"{ward.base}/periods/{period2['id']}"
    dates2 = [f"2026-12-{day:02d}" for day in range(14, 21)]
    single_cells = {s: ["A" if s == s0 else "休"] * 7 for s in (s0, s1, s2, s3)}
    sv1 = head.post(base2 + "/rosters", {"expected_version": 0, "cells": single_cells})
    assert sv1.status_code == 201, sv1.text
    pub_s = head.post(base2 + "/publish", {"expected_version": 1})
    assert pub_s.status_code == 200, pub_s.text

    sv1_body = head.get(f"{base2}/rosters/1").json()
    with_standby = [
        {
            "staff": a["staff"],
            "date": a["date"],
            "slot": a["slot"],
            "shift_code": a["shift_code"],
            "service_scope": a["service_scope"],
        }
        for a in sv1_body["assignments"]
    ]
    with_standby.append(
        {
            "staff": s0,
            "date": dates2[0],
            "slot": "standby",
            "shift_code": "SB",
            "service_scope": ward_scope,
        }
    )
    sv2 = head.post(
        base2 + "/rosters",
        {
            "expected_version": 1,
            "assignments": with_standby,
            "unlock_reason": "临时加备班不能绕过发布拦截",
        },
    )
    assert sv2.status_code == 201, sv2.text
    pub2 = head.post(base2 + "/publish", {"expected_version": 2})
    assert_problem(pub2, 422, "PUBLISH_MULTI_ASSIGNMENT_NOT_READY")

    # Published version remains v1
    p_after = head.get(f"{base2}/rosters/1").json()
    assert p_after["published"] is True


def test_assignment_diff_and_auth_catch_oncall_only_and_unauthorized_oncall_changes() -> None:
    """AC-04 (P1): diff & authorization must inspect full assignments, not just primary cells."""
    before = [
        {
            "assignment_id": "a-p",
            "staff": "S001",
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "A",
            "shift_version": 1,
            "service_scope": {"level": "ward", "id": "w1"},
        },
        {
            "assignment_id": "a-t2",
            "staff": "S001",
            "date": "2026-12-07",
            "slot": "oncall_tier2",
            "shift_code": "T2A",
            "shift_version": 1,
            "service_scope": {"level": "department", "id": "d1"},
        },
    ]

    # Case 1: Monday primary white shift unchanged, ONLY same-day oncall_tier2 changed
    after_only_t2 = [
        dict(before[0]),
        dict(before[1], shift_code="T2B"),
    ]
    changes = changes_between_assignments(before, after_only_t2)
    assert len(changes) == 1
    assert changes[0]["staff"] == "S001"
    assert changes[0]["date"] == "2026-12-07"
    assert changes[0]["slot"] == "oncall_tier2"
    assert changes[0]["before"] == "T2A"
    assert changes[0]["after"] == "T2B"

    # Unlocked detection also catches oncall-only modification
    unlocked = unlocked_assignments(before, after_only_t2)
    assert len(unlocked) == 1 and unlocked[0]["slot"] == "oncall_tier2"

    # Case 2: Authorized ONLY for primary, yet candidate modifies both primary and oncall_tier2
    after_both = [
        dict(before[0], shift_code="N"),
        dict(before[1], shift_code="T2B"),
    ]
    both_changes = changes_between_assignments(before, after_both)
    assert {c["slot"] for c in both_changes} == {"primary", "oncall_tier2"}

    period = {"id": "p1", "published_version": 1}
    row_primary_only_auth = {
        "source": "manual",
        "job_id": None,
        "change_authorization": {
            "base_version": 1,
            "cells": [{"staff": "S001", "date": "2026-12-07"}],
            "assignments": [
                {"staff": "S001", "date": "2026-12-07", "slot": "primary", "assignment_id": "a-p"}
            ],
        },
    }
    with pytest.raises(ApiError) as exc:
        check_change_authorization(None, period, row_primary_only_auth, both_changes)  # type: ignore[arg-type]
    assert exc.value.code == "PUBLISHED_CHANGE_NOT_AUTHORIZED"

    # Even legacy cell-only authorization (no slot specified) cannot authorize oncall_tier2 change
    row_legacy_cell_auth = {
        "source": "manual",
        "job_id": None,
        "change_authorization": {
            "base_version": 1,
            "cells": [{"staff": "S001", "date": "2026-12-07"}],
        },
    }
    with pytest.raises(ApiError) as exc2:
        check_change_authorization(None, period, row_legacy_cell_auth, changes)  # type: ignore[arg-type]
    assert exc2.value.code == "PUBLISHED_CHANGE_NOT_AUTHORIZED"

    # Explicit authorization for both primary and oncall_tier2 succeeds
    row_full_auth = {
        "source": "manual",
        "job_id": None,
        "change_authorization": {
            "base_version": 1,
            "cells": [{"staff": "S001", "date": "2026-12-07"}],
            "assignments": [
                {"staff": "S001", "date": "2026-12-07", "slot": "primary"},
                {"staff": "S001", "date": "2026-12-07", "slot": "oncall_tier2"},
            ],
        },
    }
    check_change_authorization(None, period, row_full_auth, both_changes)  # type: ignore[arg-type]
