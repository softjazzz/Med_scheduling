"""S34 T3 (AC-03): nursing department 3-state progress dashboard & today overview tests."""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
from conftest import Api, assert_problem
from fastapi.testclient import TestClient
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.db import Conn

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


def _seed_org_world(owner: psycopg.Connection, client: TestClient) -> dict[str, Any]:
    t1 = admin.create_tenant(owner, "护理部看板测试医院")
    c1 = admin.create_site(owner, t1, "MAIN", "总院")
    c2 = admin.create_site(owner, t1, "EAST", "东院")
    d1 = admin.create_department(owner, t1, "D_INT", "内科大科", campus_id=c1)
    d2 = admin.create_department(owner, t1, "D_SURG", "外科大科", campus_id=c2)

    w1 = admin.create_ward(owner, t1, "W1", "心内科", [c1], department_id=d1)
    w2 = admin.create_ward(owner, t1, "W2", "呼吸科", [c1], department_id=d1)
    w3 = admin.create_ward(owner, t1, "W3", "骨科", [c2], department_id=d2)

    nd_id = admin.create_user(owner, t1, "护理部主任", "nursing_dept")
    admin.grant_org_scope(owner, t1, nd_id, "tenant", t1, "write")
    dh1_id = admin.create_user(owner, t1, "内科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dh1_id, "department", d1, "write")
    nurse_id = admin.create_user(owner, t1, "护士甲", "nurse", [w1])

    # Foreign tenant
    t2 = admin.create_tenant(owner, "他院")
    fc = admin.create_site(owner, t2, "FMAIN", "他院总院")
    fd = admin.create_department(owner, t2, "FD", "他院内科", campus_id=fc)
    fw = admin.create_ward(owner, t2, "FW", "他院病区", [fc], department_id=fd)
    f_nd_id = admin.create_user(owner, t2, "他院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t2, f_nd_id, "tenant", t2, "write")

    nd = Api(client, admin.issue_token(owner, nd_id))
    dh1 = Api(client, admin.issue_token(owner, dh1_id))
    nurse_api = Api(client, admin.issue_token(owner, nurse_id))
    f_nd = Api(client, admin.issue_token(owner, f_nd_id))

    staff_ids: dict[uuid.UUID, list[str]] = {}
    for w in (w1, w2, w3):
        for s in (A, N, OFF, STANDBY_SB):
            assert nd.post(f"/wards/{w}/shift-types", s).status_code == 201
        ids = []
        for idx, code in enumerate(("S01", "S02", "S03")):
            r = nd.post(
                f"/wards/{w}/staff",
                {"code": code, "employee_no": f"E{str(w)[:4]}{idx}", "name": f"护士{code}"},
            )
            assert r.status_code == 201, r.text
            ids.append(r.json()["id"])
        staff_ids[w] = ids
        assert (
            nd.put(f"/wards/{w}/rule-set", {"expected_version": 0, "rules": []}).status_code == 201
        )

    return {
        "t1": t1,
        "c1": c1,
        "c2": c2,
        "d1": d1,
        "d2": d2,
        "w1": w1,
        "w2": w2,
        "w3": w3,
        "fw": fw,
        "nd": nd,
        "dh1": dh1,
        "nurse": nurse_api,
        "f_nd": f_nd,
        "staff_ids": staff_ids,
    }


def test_department_progress_week_month_bucket_and_completion_rule(
    owner: psycopg.Connection, client: TestClient
) -> None:
    env = _seed_org_world(owner, client)
    nd: Api = env["nd"]
    w1, w2 = env["w1"], env["w2"]

    # W1: week1 published, week2 published -> month bucket = published
    p1_1 = nd.post(
        f"/wards/{w1}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    p1_2 = nd.post(
        f"/wards/{w1}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()
    for p in (p1_1, p1_2):
        assert (
            nd.post(
                f"/wards/{w1}/periods/{p['id']}/rosters",
                {
                    "expected_version": 0,
                    "cells": {"S01": ["A"] * 7, "S02": ["N"] * 7, "S03": ["休"] * 7},
                },
            ).status_code
            == 201
        )
        assert (
            nd.post(f"/wards/{w1}/periods/{p['id']}/publish", {"expected_version": 1}).status_code
            == 200
        )

    # W2: week1 approved (pending publish), week2 published -> month bucket = pending_approval
    p2_1 = nd.post(
        f"/wards/{w2}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13", "approval_required": True},
    ).json()
    assert (
        nd.post(
            f"/wards/{w2}/periods/{p2_1['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {"S01": ["A"] * 7, "S02": ["休"] * 7, "S03": ["休"] * 7},
            },
        ).status_code
        == 201
    )
    sub = nd.post(
        f"/wards/{w2}/periods/{p2_1['id']}/approvals/submit", {"expected_version": 1}
    ).json()
    assert (
        nd.post(
            f"/wards/{w2}/periods/{p2_1['id']}/approvals/{sub['id']}/approve",
            {"expected_version": 1, "note": "同意"},
        ).status_code
        == 200
    )

    p2_2 = nd.post(
        f"/wards/{w2}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()
    assert (
        nd.post(
            f"/wards/{w2}/periods/{p2_2['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {"S01": ["A"] * 7, "S02": ["休"] * 7, "S03": ["休"] * 7},
            },
        ).status_code
        == 201
    )
    assert (
        nd.post(f"/wards/{w2}/periods/{p2_2['id']}/publish", {"expected_version": 1}).status_code
        == 200
    )

    # W3: no period -> draft
    # 1) Week granularity, default completion_rule=published_only
    r_wk = nd.get("/dashboard/department-progress?granularity=week&date=2026-12-08")
    assert r_wk.status_code == 200, r_wk.text
    wk = r_wk.json()
    assert wk["completion_rule"] == "published_only"
    assert wk["summary"]["total_wards"] == 3
    assert wk["summary"]["published_count"] == 1
    assert wk["summary"]["pending_approval_count"] == 1
    assert wk["summary"]["approved_pending_publish_count"] == 1
    assert wk["summary"]["draft_count"] == 1
    assert wk["summary"]["completed_count"] == 1

    # 2) Week granularity with completion_rule=approved_or_published
    r_wk_alt = nd.get(
        "/dashboard/department-progress?granularity=week&date=2026-12-08&completion_rule=approved_or_published"
    )
    assert r_wk_alt.status_code == 200, r_wk_alt.text
    wk_alt = r_wk_alt.json()
    assert wk_alt["completion_rule"] == "approved_or_published"
    assert wk_alt["summary"]["completed_count"] == 2

    # 3) Month granularity wooden-barrel rule
    r_mo = nd.get("/dashboard/department-progress?granularity=month&month=2026-12")
    assert r_mo.status_code == 200, r_mo.text
    mo = r_mo.json()
    assert mo["summary"]["published_count"] == 1  # W1
    assert (
        mo["summary"]["pending_approval_count"] == 1
    )  # W2 (approved + published -> pending_approval)
    assert mo["summary"]["draft_count"] == 1  # W3 (no period -> draft)

    # 4) Filter by status=published & campus_id
    r_filt = nd.get(
        f"/dashboard/department-progress?granularity=week&date=2026-12-08&campus_id={env['c1']}&status=published"
    )
    assert r_filt.status_code == 200, r_filt.text
    filt = r_filt.json()
    assert filt["summary"]["total_wards"] == 1
    assert filt["summary"]["published_count"] == 1


def test_dashboard_org_isolation_rls_and_nurse_forbidden(
    owner: psycopg.Connection, client: TestClient
) -> None:
    env = _seed_org_world(owner, client)
    dh1: Api = env["dh1"]
    nurse: Api = env["nurse"]
    f_nd: Api = env["f_nd"]

    # Nurse -> 403 ROLE_FORBIDDEN
    assert_problem(nurse.get("/dashboard/department-progress"), 403, "ROLE_FORBIDDEN")
    assert_problem(nurse.get("/dashboard/today-overview"), 403, "ROLE_FORBIDDEN")

    # Dept head of D1 only sees D1 (2 wards), cannot filter D2 or C2
    r_dh = dh1.get("/dashboard/department-progress?granularity=week&date=2026-12-08")
    assert r_dh.status_code == 200, r_dh.text
    assert r_dh.json()["summary"]["total_wards"] == 2

    assert_problem(
        dh1.get(f"/dashboard/department-progress?department_id={env['d2']}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        dh1.get(f"/dashboard/department-progress?campus_id={env['c2']}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        dh1.get(f"/dashboard/today-overview?department_id={env['d2']}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )

    # Foreign tenant sees only its own 1 ward
    r_f = f_nd.get("/dashboard/department-progress?granularity=week&date=2026-12-08")
    assert r_f.status_code == 200, r_f.text
    assert r_f.json()["summary"]["total_wards"] == 1


def test_today_overview_metrics_and_no_n_plus_1_sql(
    owner: psycopg.Connection, client: TestClient, monkeypatch: Any
) -> None:
    env = _seed_org_world(owner, client)
    nd: Api = env["nd"]
    w1, w2 = env["w1"], env["w2"]

    # W1 published with A, N, 休 + standby SB + leave request on 2026-12-08
    p1 = nd.post(
        f"/wards/{w1}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    assert (
        nd.post(
            f"/wards/{w1}/periods/{p1['id']}/requests",
            {
                "staff_id": env["staff_ids"][w1][2],
                "kind": "leave",
                "start_date": "2026-12-08",
                "end_date": "2026-12-08",
            },
        ).status_code
        == 201
    )
    assert (
        nd.post(
            f"/wards/{w1}/periods/{p1['id']}/rosters",
            {
                "expected_version": 0,
                "assignments": [
                    *[
                        {"staff": s, "date": f"2026-12-{d:02d}", "slot": "primary", "shift_code": c}
                        for d in range(7, 14)
                        for s, c in (("S01", "A"), ("S02", "N"), ("S03", "休"))
                    ],
                    {"staff": "S01", "date": "2026-12-08", "slot": "standby", "shift_code": "SB"},
                ],
            },
        ).status_code
        == 201
    )
    sub1 = nd.post(
        f"/wards/{w1}/periods/{p1['id']}/approvals/submit", {"expected_version": 1}
    ).json()
    assert (
        nd.post(
            f"/wards/{w1}/periods/{p1['id']}/approvals/{sub1['id']}/approve",
            {"expected_version": 1, "note": "同意发布"},
        ).status_code
        == 200
    )
    pub = nd.post(f"/wards/{w1}/periods/{p1['id']}/publish", {"expected_version": 1})
    assert pub.status_code == 200, pub.text

    # W2 draft with pending approval
    p2 = nd.post(
        f"/wards/{w2}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13", "approval_required": True},
    ).json()
    assert (
        nd.post(
            f"/wards/{w2}/periods/{p2['id']}/rosters",
            {
                "expected_version": 0,
                "cells": {"S01": ["A"] * 7, "S02": ["休"] * 7, "S03": ["休"] * 7},
            },
        ).status_code
        == 201
    )
    assert (
        nd.post(
            f"/wards/{w2}/periods/{p2['id']}/approvals/submit", {"expected_version": 1}
        ).status_code
        == 201
    )

    # Count SQL statements executed during dashboard calls
    executed: list[str] = []
    orig_execute = Conn.execute

    def spy_execute(self: Conn, query: Any, *args: Any, **kwargs: Any) -> Any:
        q = str(query)
        if (
            "set_config" not in q
            and "api_token" not in q
            and "app_user" not in q
            and "resolve_user_org_scopes" not in q
        ):
            executed.append(q)
        return orig_execute(self, query, *args, **kwargs)

    monkeypatch.setattr(Conn, "execute", spy_execute)

    executed.clear()
    r_prog = nd.get("/dashboard/department-progress?granularity=week&date=2026-12-08")
    assert r_prog.status_code == 200, r_prog.text
    assert len(executed) <= 6, f"Expected <= 6 SQL queries, got {len(executed)}"

    executed.clear()
    r_today = nd.get("/dashboard/today-overview?date=2026-12-08")
    assert r_today.status_code == 200, r_today.text
    assert len(executed) <= 6, f"Expected <= 6 SQL queries, got {len(executed)}"
    assert all("solve_input" not in q for q in executed), (
        "today-overview must not query solve_input"
    )

    today = r_today.json()
    assert today["date"] == "2026-12-08"
    by_ward = {w["ward_id"]: w for w in today["wards"]}
    w1_m = by_ward[str(w1)]
    assert w1_m["has_roster"] is True
    assert w1_m["published"] is True
    assert w1_m["is_draft"] is False
    assert w1_m["on_duty_count"] == 2  # A + N
    assert w1_m["night_count"] == 1  # N
    assert w1_m["oncall_count"] == 1  # SB
    assert w1_m["rest_count"] == 1  # 休
    assert w1_m["leave_count"] == 1
    assert w1_m["shortage_count"] == 0
    assert w1_m["pending_approvals_count"] == 0
    assert w1_m["action_needed_count"] == 0

    w2_m = by_ward[str(w2)]
    assert w2_m["has_roster"] is True
    assert w2_m["published"] is False
    assert w2_m["is_draft"] is True
    assert w2_m["pending_approvals_count"] == 1
    assert w2_m["action_needed_count"] == 2  # pending_approvals(1) + not published(1)
