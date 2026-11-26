"""S33 T4: 409 WEEK1_DEPENDENCY_STALE, revalidate, concurrent publish, and nurse isolation."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin


def _seed_approval_ward(
    owner: psycopg.Connection,
    client,
    *,
    rules: list[dict] | None = None,
) -> dict:
    t1 = admin.create_tenant(owner, "双周依赖守卫测试医院")
    dept = admin.create_department(owner, t1, "DEPT-1", "重症大科")
    ward = admin.create_ward(owner, t1, "ICU-1", "重症一区", department_id=dept)

    head_id = admin.create_user(owner, t1, "护士长", "head_nurse", [ward])
    dept_head_id = admin.create_user(owner, t1, "科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_id, "department", dept, "write")
    nurse_id = admin.create_user(owner, t1, "护士甲", "nurse", [ward])

    head_api = Api(client, admin.issue_token(owner, head_id))
    dept_api = Api(client, admin.issue_token(owner, dept_head_id))
    nurse_api = Api(client, admin.issue_token(owner, nurse_id))

    base = f"/wards/{ward}"
    for s in (A, N, OFF):
        assert head_api.post(f"{base}/shift-types", s).status_code == 201
    for code in ("S01", "S02"):
        r = head_api.post(
            f"{base}/staff",
            {
                "code": code,
                "employee_no": f"E{code}",
                "name": f"护士{code}",
                "labels": ["N2"],
                "pools": ["rotating"],
            },
        )
        assert r.status_code == 201, r.text
    default_rules = (
        rules
        if rules is not None
        else [
            {
                "rule": {
                    "id": "max-consec-work-5",
                    "template": "T07",
                    "priority": "hard",
                    "business_label": "连续上班不超过5天",
                    "params": {"shifts": {"states": ["work"]}, "max_run": 5},
                }
            }
        ]
    )
    assert (
        head_api.put(
            f"{base}/rule-set", {"expected_version": 0, "rules": default_rules}
        ).status_code
        == 201
    )

    p1 = uuid.UUID(
        head_api.post(
            f"{base}/periods",
            {"start_date": "2026-12-07", "end_date": "2026-12-13", "approval_required": True},
        ).json()["id"]
    )
    p2 = uuid.UUID(
        head_api.post(
            f"{base}/periods",
            {"start_date": "2026-12-14", "end_date": "2026-12-20", "approval_required": True},
        ).json()["id"]
    )
    return {
        "tenant_id": t1,
        "dept_id": dept,
        "ward_id": ward,
        "p1": p1,
        "p2": p2,
        "base": base,
        "head_api": head_api,
        "dept_api": dept_api,
        "nurse_api": nurse_api,
    }


def _submit_and_approve(head_api: Api, dept_api: Api, base: str, pid: uuid.UUID, ver: int) -> str:
    r_sub = head_api.post(f"{base}/periods/{pid}/approvals/submit", {"expected_version": ver})
    assert r_sub.status_code == 201, r_sub.text
    aid = r_sub.json()["id"]
    r_app = dept_api.post(
        f"{base}/periods/{pid}/approvals/{aid}/approve",
        {"expected_version": ver, "note": "同意"},
    )
    assert r_app.status_code == 200, r_app.text
    return aid


def test_smooth_publish_then_stale_guard_ordering_and_revalidate_recovery(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_approval_ward(owner, client)
    head_api: Api = env["head_api"]
    dept_api: Api = env["dept_api"]
    base: str = env["base"]
    p1: uuid.UUID = env["p1"]
    p2: uuid.UUID = env["p2"]

    # Revalidate on empty period -> 409 NO_ROSTER
    r_no = head_api.post(
        f"{base}/periods/{p2}/rosters/revalidate-dependency", {"expected_version": 1}
    )
    assert_problem(r_no, 409, "NO_ROSTER")

    # Save week1 v1 (S01 works Mon..Thu, rests Fri..Sun) and week2 v1 (depends on week1 draft v1)
    assert (
        head_api.post(
            f"{base}/periods/{p1}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["A", "A", "A", "A", "休", "休", "休"],
                    "S02": ["休", "休", "A", "A", "A", "A", "休"],
                },
            },
        ).status_code
        == 201
    )
    assert (
        head_api.post(
            f"{base}/periods/{p2}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["A", "A", "休", "休", "A", "A", "休"],
                    "S02": ["休", "休", "A", "A", "休", "A", "A"],
                },
                "locks": [{"staff": "S01", "date": "2026-12-14"}],
            },
        ).status_code
        == 201
    )

    # Smooth publish: publish week1 v1 without changes -> week2 v1 is NOT stale!
    _submit_and_approve(head_api, dept_api, base, p1, 1)
    assert head_api.post(f"{base}/periods/{p1}/publish", {"expected_version": 1}).status_code == 200

    p2_info = head_api.get(f"{base}/periods/{p2}").json()
    assert p2_info["week1_dependency_stale"] is False
    assert p2_info["depends_on_period_id"] == str(p1)
    assert p2_info["depends_on_week1_version"] == 1
    assert p2_info["current_week1_version"] == 1

    # Submit week2 v1 for approval (pending)
    r_sub_w2 = head_api.post(f"{base}/periods/{p2}/approvals/submit", {"expected_version": 1})
    assert r_sub_w2.status_code == 201, r_sub_w2.text
    w2_appr_id = r_sub_w2.json()["id"]

    # Unlock week1 and save v2 (compatible with week2 v1: S01 rests Sun), approve & publish v2
    r_w1_v2 = head_api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 1,
            "cells": {
                "S01": ["A", "A", "A", "休", "A", "休", "休"],
                "S02": ["休", "休", "A", "A", "A", "A", "休"],
            },
            "unlock_reason": "第1周临时调班",
        },
    )
    assert r_w1_v2.status_code == 201, r_w1_v2.text
    _submit_and_approve(head_api, dept_api, base, p1, 2)
    assert head_api.post(f"{base}/periods/{p1}/publish", {"expected_version": 2}).status_code == 200

    # Week 2's active approval MUST be auto-invalidated with reason='week1_dependency_changed'
    apprs = head_api.get(f"{base}/periods/{p2}/approvals").json()
    assert apprs[0]["id"] == w2_appr_id
    assert apprs[0]["status"] == "invalidated"
    assert apprs[0]["invalidated_reason"] == "week1_dependency_changed"

    # Period info now shows week1_dependency_stale = True
    p2_stale = head_api.get(f"{base}/periods/{p2}").json()
    assert p2_stale["week1_dependency_stale"] is True
    assert p2_stale["depends_on_week1_version"] == 1
    assert p2_stale["current_week1_version"] == 2

    # 409 WEEK1_DEPENDENCY_STALE takes precedence over APPROVAL_REQUIRED / APPROVAL_INVALIDATED!
    r_pub_stale = head_api.post(f"{base}/periods/{p2}/publish", {"expected_version": 1})
    assert_problem(r_pub_stale, 409, "WEEK1_DEPENDENCY_STALE")
    assert r_pub_stale.json()["details"]["expected_week1_version"] == 1
    assert r_pub_stale.json()["details"]["current_week1_version"] == 2

    r_sub_stale = head_api.post(f"{base}/periods/{p2}/approvals/submit", {"expected_version": 1})
    assert_problem(r_sub_stale, 409, "WEEK1_DEPENDENCY_STALE")

    r_app_stale = dept_api.post(
        f"{base}/periods/{p2}/approvals/{w2_appr_id}/approve",
        {"expected_version": 1, "note": "尝试审批过期"},
    )
    assert_problem(r_app_stale, 409, "WEEK1_DEPENDENCY_STALE")

    # Priority order: week1 v3 creates a HARD violation in week2 v1 (S01 works 5d w1 + Mon w2),
    # 422 PUBLISH_BLOCKED MUST win over 409 WEEK1_DEPENDENCY_STALE!
    r_w1_v3 = head_api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 2,
            "cells": {
                "S01": ["休", "休", "A", "A", "A", "A", "A"],
                "S02": ["A", "A", "休", "休", "A", "A", "休"],
            },
            "unlock_reason": "测试硬违规优先于依赖过期",
        },
    )
    assert r_w1_v3.status_code == 201, r_w1_v3.text
    _submit_and_approve(head_api, dept_api, base, p1, 3)
    assert head_api.post(f"{base}/periods/{p1}/publish", {"expected_version": 3}).status_code == 200

    assert_problem(
        head_api.post(f"{base}/periods/{p2}/approvals/submit", {"expected_version": 1}),
        422,
        "PUBLISH_BLOCKED",
    )
    assert_problem(
        head_api.post(f"{base}/periods/{p2}/publish", {"expected_version": 1}),
        422,
        "PUBLISH_BLOCKED",
    )

    # One-click revalidate under v3 produces v2 with hard_violations > 0, preserving locks!
    r_reval_bad = head_api.post(
        f"{base}/periods/{p2}/rosters/revalidate-dependency", {"expected_version": 1}
    )
    assert r_reval_bad.status_code == 200, r_reval_bad.text
    rb = r_reval_bad.json()
    assert rb["version"] == 2
    assert rb["hard_violations"] > 0
    assert rb["publishable"] is False
    assert rb["week1_dependency_stale"] is False
    assert rb["depends_on_published_version"] == 3
    v2_detail = head_api.get(f"{base}/periods/{p2}/rosters/2").json()
    assert v2_detail["locks"] == [{"staff": "S01", "date": "2026-12-14"}]

    # Restore week1 to v4 where S01 rests Sun (via swap), then revalidate -> 0 viol -> publish!
    r_swap = head_api.post(
        f"{base}/periods/{p1}/swaps",
        {"staff_a": "S01", "staff_b": "S02", "date": "2026-12-13", "expected_version": 3},
    )
    assert r_swap.status_code == 200, r_swap.text
    assert r_swap.json()["published_version"] == 4

    r_reval_ok = head_api.post(
        f"{base}/periods/{p2}/rosters/revalidate-dependency", {"expected_version": 2}
    )
    assert r_reval_ok.status_code == 200, r_reval_ok.text
    rok = r_reval_ok.json()
    assert rok["version"] == 3
    assert rok["hard_violations"] == 0
    assert rok["publishable"] is True
    assert rok["week1_dependency_stale"] is False
    assert rok["depends_on_published_version"] == 4

    _submit_and_approve(head_api, dept_api, base, p2, 3)
    r_pub_w2 = head_api.post(f"{base}/periods/{p2}/publish", {"expected_version": 3})
    assert r_pub_w2.status_code == 200, r_pub_w2.text


def test_concurrent_weekly_publish_isolation_and_nurse_redacted_visibility(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_approval_ward(owner, client)
    head_api: Api = env["head_api"]
    dept_api: Api = env["dept_api"]
    nurse_api: Api = env["nurse_api"]
    base: str = env["base"]
    p1: uuid.UUID = env["p1"]
    p2: uuid.UUID = env["p2"]

    # Create week1 v1 and week2 v1 (compatible), approve BOTH
    assert (
        head_api.post(
            f"{base}/periods/{p1}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["A", "A", "休", "A", "A", "休", "休"],
                    "S02": ["休", "A", "A", "休", "A", "A", "休"],
                },
                "note": "内部排班备注不应泄露给护士",
            },
        ).status_code
        == 201
    )
    assert (
        head_api.post(
            f"{base}/periods/{p2}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["A", "休", "A", "A", "休", "A", "休"],
                    "S02": ["休", "A", "休", "A", "A", "休", "A"],
                },
                "note": "第2周内部备注",
            },
        ).status_code
        == 201
    )

    aid1 = _submit_and_approve(head_api, dept_api, base, p1, 1)
    aid2 = _submit_and_approve(head_api, dept_api, base, p2, 1)

    # First publish ONLY week1 and verify nurse isolation BEFORE publishing week2
    assert head_api.post(f"{base}/periods/{p1}/publish", {"expected_version": 1}).status_code == 200

    # Nurse checks periods list: zero side-channel for unpublished week2
    nurse_periods = {p["id"]: p for p in nurse_api.get(f"{base}/periods").json()}
    assert nurse_periods[str(p1)]["workflow_status"] == "published"
    assert nurse_periods[str(p2)]["workflow_status"] == "draft"
    assert nurse_periods[str(p2)]["active_approval"] is None
    assert nurse_periods[str(p2)]["week1_dependency_stale"] is False
    assert nurse_periods[str(p2)]["depends_on_period_id"] is None
    assert nurse_periods[str(p2)]["depends_on_week1_version"] is None
    assert nurse_periods[str(p2)]["current_week1_version"] is None

    # Nurse can read published week1 (redacted: no note, no locks, no paid_minutes)
    nw1 = nurse_api.get(f"{base}/periods/{p1}/rosters/1")
    assert nw1.status_code == 200, nw1.text
    nw1_body = nw1.json()
    assert "note" not in nw1_body and "locks" not in nw1_body
    assert all("paid_minutes" not in a for a in nw1_body["assignments"])

    # Nurse cannot see unpublished week2 versions or export
    assert nurse_api.get(f"{base}/periods/{p2}/rosters").json() == []
    assert_problem(nurse_api.get(f"{base}/periods/{p2}/rosters/1"), 403, "ROSTER_NOT_PUBLISHED")
    assert_problem(
        nurse_api.get(f"{base}/periods/{p2}/rosters/1/export.xlsx"), 403, "ROSTER_NOT_PUBLISHED"
    )

    # Concurrent publish on fresh ward: week1 & week2 publish simultaneously with 0 deadlock
    env2 = _seed_approval_ward(owner, client)
    h2: Api = env2["head_api"]
    d2: Api = env2["dept_api"]
    b2: str = env2["base"]
    q1, q2 = env2["p1"], env2["p2"]
    assert (
        h2.post(
            f"{b2}/periods/{q1}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["A", "A", "休", "A", "A", "休", "休"],
                    "S02": ["休", "A", "A", "休", "A", "A", "休"],
                },
            },
        ).status_code
        == 201
    )
    assert (
        h2.post(
            f"{b2}/periods/{q2}/rosters",
            {
                "expected_version": 0,
                "cells": {
                    "S01": ["A", "休", "A", "A", "休", "A", "休"],
                    "S02": ["休", "A", "休", "A", "A", "休", "A"],
                },
            },
        ).status_code
        == 201
    )
    qa1 = _submit_and_approve(h2, d2, b2, q1, 1)
    qa2 = _submit_and_approve(h2, d2, b2, q2, 1)

    def _pub(pid: uuid.UUID):
        return h2.post(
            f"{b2}/periods/{pid}/publish",
            {"expected_version": 1},
            key=f"concurrent-{pid}",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_pub, q1)
        f2 = pool.submit(_pub, q2)
        r1, r2 = f1.result(), f2.result()

    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert r1.json()["approval_id"] == qa1
    assert r2.json()["approval_id"] == qa2

    pubs = owner.execute(
        "SELECT period_id, approval_id FROM roster_publication WHERE period_id = ANY(%s)",
        ([q1, q2],),
    ).fetchall()
    assert len(pubs) == 2
    assert {str(row[0]): str(row[1]) for row in pubs} == {str(q1): qa1, str(q2): qa2}
    assert aid1 and aid2
