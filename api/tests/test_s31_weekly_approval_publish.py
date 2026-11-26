"""S31 T2: weekly approval state machine, invalidation guards, and publish idempotency."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient
from wardkit import make_period, small_ward

from nsched_api import admin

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

MIN_DAY_A_RULE = {
    "rule": {
        "id": "min-day-a",
        "template": "T02",
        "priority": "hard",
        "business_label": "每天至少 1 名 A 班",
        "params": {"staff": {"pools_any": ["rotating"]}, "shifts": {"codes": ["A"]}, "min": 1},
    }
}


def _setup_org_actors(
    owner: psycopg.Connection, client: TestClient, world: World
) -> tuple[Api, uuid.UUID]:
    dept = admin.create_department(owner, world.tenant, "D_INT", "内科大科")
    owner.execute("UPDATE ward SET department_id = %s WHERE id = %s", (dept, world.ward))
    dept_head = admin.create_user(owner, world.tenant, "科护士长甲", "dept_head_nurse")
    admin.grant_org_scope(owner, world.tenant, dept_head, "department", dept, "write")
    dept_head_token = admin.issue_token(owner, dept_head)
    return Api(client, dept_head_token), dept_head


def test_weekly_approval_full_lifecycle_and_violation_block(
    head: Api, client: TestClient, owner: psycopg.Connection, world: World
) -> None:
    dept_head, _ = _setup_org_actors(owner, client, world)
    ward = small_ward(head, world, n_staff=4, rules=[MIN_DAY_A_RULE])
    period_resp = head.post(
        f"{ward.base}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13", "approval_required": True},
    )
    assert period_resp.status_code == 201, period_resp.text
    period = period_resp.json()
    assert period["approval_required"] is True
    assert period["workflow_status"] == "draft"
    base = f"{ward.base}/periods/{period['id']}"
    staff = [ward.code_of(i) for i in range(4)]

    # 1) Violating draft cannot be submitted
    bad_cells = {s: ["休"] * 7 for s in staff}
    v1 = head.post(base + "/rosters", {"expected_version": 0, "cells": bad_cells})
    assert v1.status_code == 201, v1.text
    assert v1.json()["hard_violations"] > 0
    bad_sub = head.post(base + "/approvals/submit", {"expected_version": 1})
    assert_problem(bad_sub, 422, "PUBLISH_BLOCKED")

    # 2) Valid draft saved -> direct publish blocked with 409 APPROVAL_REQUIRED
    good_cells = {s: ["A" if s == staff[0] else "休"] * 7 for s in staff}
    v2 = head.post(base + "/rosters", {"expected_version": 1, "cells": good_cells})
    assert v2.status_code == 201, v2.text
    assert v2.json()["hard_violations"] == 0
    pub_blocked = head.post(base + "/publish", {"expected_version": 2})
    assert_problem(pub_blocked, 409, "APPROVAL_REQUIRED")

    # 3) Submit -> pending_approval -> withdraw -> draft
    sub1 = head.post(base + "/approvals/submit", {"expected_version": 2, "note": "初版送审"})
    assert sub1.status_code == 201, sub1.text
    a1 = sub1.json()
    assert a1["status"] == "pending_approval"
    assert head.get(base).json()["workflow_status"] == "pending_approval"

    wd = head.post(
        f"{base}/approvals/{a1['id']}/withdraw",
        {"expected_version": 2, "note": "需要微调"},
    )
    assert wd.status_code == 200, wd.text
    assert wd.json()["status"] == "withdrawn"
    assert head.get(base).json()["workflow_status"] == "draft"

    # 4) Re-submit -> reject -> draft (publish still blocked)
    sub2 = head.post(base + "/approvals/submit", {"expected_version": 2})
    assert sub2.status_code == 201, sub2.text
    a2 = sub2.json()
    rej = dept_head.post(
        f"{base}/approvals/{a2['id']}/reject",
        {"expected_version": 2, "note": "周三人力需再核对"},
    )
    assert rej.status_code == 200, rej.text
    assert rej.json()["status"] == "rejected"
    assert head.get(base).json()["workflow_status"] == "draft"
    assert_problem(head.post(base + "/publish", {"expected_version": 2}), 409, "APPROVAL_REQUIRED")

    # 5) Re-submit -> approve -> approved -> publish -> published
    sub3 = head.post(base + "/approvals/submit", {"expected_version": 2})
    assert sub3.status_code == 201, sub3.text
    a3 = sub3.json()
    appr = dept_head.post(
        f"{base}/approvals/{a3['id']}/approve",
        {"expected_version": 2, "note": "同意发布"},
    )
    assert appr.status_code == 200, appr.text
    assert appr.json()["status"] == "approved"
    assert head.get(base).json()["workflow_status"] == "approved"

    pub = head.post(base + "/publish", {"expected_version": 2, "note": "正式发布"})
    assert pub.status_code == 200, pub.text
    assert pub.json()["published_version"] == 2
    assert pub.json()["approval_id"] == a3["id"]
    assert head.get(base).json()["workflow_status"] == "published"

    # 6) Post-publish swap on approval_required=True period still succeeds without re-approval
    swap = head.post(
        base + "/swaps",
        {
            "staff_a": staff[0],
            "staff_b": staff[1],
            "date": "2026-12-07",
            "expected_version": 2,
            "note": "临时换班",
        },
    )
    assert swap.status_code == 200, swap.text
    assert swap.json()["published_version"] == 3


def test_edit_during_approval_invalidates_and_prevents_overwrite(
    head: Api, client: TestClient, owner: psycopg.Connection, world: World
) -> None:
    dept_head, _ = _setup_org_actors(owner, client, world)
    ward = small_ward(head, world, n_staff=4, rules=[MIN_DAY_A_RULE])
    period = head.post(
        f"{ward.base}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13", "approval_required": True},
    ).json()
    base = f"{ward.base}/periods/{period['id']}"
    staff = [ward.code_of(i) for i in range(4)]

    cells_v1 = {s: ["A" if s == staff[0] else "休"] * 7 for s in staff}
    assert (
        head.post(base + "/rosters", {"expected_version": 0, "cells": cells_v1}).status_code == 201
    )
    a1 = head.post(base + "/approvals/submit", {"expected_version": 1}).json()
    assert a1["status"] == "pending_approval"

    # Edit draft while v1 is pending_approval -> v2 becomes head, a1 auto-invalidated
    cells_v2 = {s: ["A" if s == staff[1] else "休"] * 7 for s in staff}
    assert (
        head.post(base + "/rosters", {"expected_version": 1, "cells": cells_v2}).status_code == 201
    )
    assert head.get(base).json()["workflow_status"] == "draft"

    # Approving stale a1 (expected_version=1) must fail with 409 APPROVAL_INVALIDATED
    stale_appr = dept_head.post(f"{base}/approvals/{a1['id']}/approve", {"expected_version": 1})
    assert_problem(stale_appr, 409, "APPROVAL_INVALIDATED")

    # Publishing old v1 or unapproved v2 fails with 409
    assert_problem(head.post(base + "/publish", {"expected_version": 1}), 409, "VERSION_CONFLICT")
    assert_problem(head.post(base + "/publish", {"expected_version": 2}), 409, "APPROVAL_REQUIRED")

    # Re-submit v2 -> approve -> drift -> publish checks hard violation FIRST, then drift
    a2 = head.post(base + "/approvals/submit", {"expected_version": 2}).json()
    assert (
        dept_head.post(f"{base}/approvals/{a2['id']}/approve", {"expected_version": 2}).status_code
        == 200
    )

    # Add a wish (does not cause hard violation, but bumps requests_version -> drift)
    wish = head.post(
        base + "/requests",
        {
            "staff_id": ward.staff[2]["id"],
            "kind": "wish",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    assert wish.status_code == 201, wish.text
    pub_drift = head.post(base + "/publish", {"expected_version": 2})
    assert_problem(pub_drift, 409, "APPROVAL_STALE_REVALIDATE_REQUIRED")

    # Leave on staff[1] (scheduled A) causes hard violation -> MUST return 422 PUBLISH_BLOCKED
    leave = head.post(
        base + "/requests",
        {
            "staff_id": ward.staff[1]["id"],
            "kind": "leave",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
        },
    )
    assert leave.status_code == 201, leave.text
    pub_hard = head.post(base + "/publish", {"expected_version": 2})
    assert_problem(pub_hard, 422, "PUBLISH_BLOCKED")


def test_multi_assignment_publish_succeeds_after_approval(
    head: Api, client: TestClient, owner: psycopg.Connection, world: World
) -> None:
    dept_head, _ = _setup_org_actors(owner, client, world)
    ward = small_ward(head, world, n_staff=4, rules=[], extra_shifts=(STANDBY_SB,))
    period = make_period(ward, start="2026-12-07", end="2026-12-13")
    base = f"{ward.base}/periods/{period['id']}"
    dates = [f"2026-12-{day:02d}" for day in range(7, 14)]
    s0, s1, s2, s3 = (ward.code_of(i) for i in range(4))
    ward_scope = {"level": "ward", "id": str(world.ward)}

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
    # Without approval -> S26 guard 422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY
    assert_problem(
        head.post(base + "/publish", {"expected_version": 1}),
        422,
        "PUBLISH_MULTI_ASSIGNMENT_NOT_READY",
    )
    # Submit + approve -> publish succeeds (200)
    a1 = head.post(base + "/approvals/submit", {"expected_version": 1}).json()
    assert (
        dept_head.post(f"{base}/approvals/{a1['id']}/approve", {"expected_version": 1}).status_code
        == 200
    )
    pub = head.post(base + "/publish", {"expected_version": 1})
    assert pub.status_code == 200, pub.text
    assert pub.json()["published_version"] == 1
    assert pub.json()["approval_id"] == a1["id"]


def test_publish_idempotency_and_concurrent_serialization(
    head: Api, client: TestClient, owner: psycopg.Connection, world: World
) -> None:
    dept_head, _ = _setup_org_actors(owner, client, world)
    ward = small_ward(head, world, n_staff=4, rules=[MIN_DAY_A_RULE])
    period = head.post(
        f"{ward.base}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13", "approval_required": True},
    ).json()
    base = f"{ward.base}/periods/{period['id']}"
    staff = [ward.code_of(i) for i in range(4)]
    cells = {s: ["A" if s == staff[0] else "休"] * 7 for s in staff}
    assert head.post(base + "/rosters", {"expected_version": 0, "cells": cells}).status_code == 201
    a1 = head.post(base + "/approvals/submit", {"expected_version": 1}).json()
    assert (
        dept_head.post(f"{base}/approvals/{a1['id']}/approve", {"expected_version": 1}).status_code
        == 200
    )

    # 1) Same Idempotency-Key replay
    idem = str(uuid.uuid4())
    r1 = head.post(base + "/publish", {"expected_version": 1, "note": "首发"}, key=idem)
    assert r1.status_code == 200, r1.text
    assert r1.headers.get("Idempotent-Replayed") is None

    r2 = head.post(base + "/publish", {"expected_version": 1, "note": "首发"}, key=idem)
    assert r2.status_code == 200, r2.text
    assert r2.headers.get("Idempotent-Replayed") == "true"
    assert r2.json() == r1.json()

    # 2) Same key with different body -> 422 IDEMPOTENCY_KEY_REUSED
    r3 = head.post(base + "/publish", {"expected_version": 1, "note": "改了备注"}, key=idem)
    assert_problem(r3, 422, "IDEMPOTENCY_KEY_REUSED")

    # 3) Different key on already published version -> 409 ALREADY_PUBLISHED
    r4 = head.post(base + "/publish", {"expected_version": 1, "note": "首发"})
    assert_problem(r4, 409, "ALREADY_PUBLISHED")

    pub_count = owner.execute(
        "SELECT count(*) FROM roster_publication WHERE period_id = %s", (period["id"],)
    ).fetchone()
    assert pub_count == (1,)

    # 4) Concurrent publish on a fresh period with two distinct keys -> exactly 1x 200 and 1x 409
    period2 = head.post(
        f"{ward.base}/periods",
        {"start_date": "2026-12-14", "end_date": "2026-12-20", "approval_required": True},
    ).json()
    base2 = f"{ward.base}/periods/{period2['id']}"
    assert head.post(base2 + "/rosters", {"expected_version": 0, "cells": cells}).status_code == 201
    a2 = head.post(base2 + "/approvals/submit", {"expected_version": 1}).json()
    assert (
        dept_head.post(f"{base2}/approvals/{a2['id']}/approve", {"expected_version": 1}).status_code
        == 200
    )

    def _fire(_: int) -> int:
        resp = head.post(base2 + "/publish", {"expected_version": 1})
        return resp.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(_fire, (1, 2)))
    assert statuses == [200, 409]
    pub_count2 = owner.execute(
        "SELECT count(*) FROM roster_publication WHERE period_id = %s", (period2["id"],)
    ).fetchone()
    assert pub_count2 == (1,)
