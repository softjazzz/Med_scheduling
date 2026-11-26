"""S32 T4: pre-enqueue supply-demand preflight API (single & joint, read-only, <200ms)."""

from __future__ import annotations

from datetime import date, timedelta

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin

BASE_SHIFTS = (A, N, OFF)


def _add_staff(
    api: Api,
    base: str,
    code: str,
    name: str,
    *,
    labels: list[str] | None = None,
    pools: list[str] | None = None,
) -> str:
    r = api.post(
        f"{base}/staff",
        {
            "code": code,
            "employee_no": f"EP{code}",
            "name": name,
            "labels": labels or ["N2"],
            "pools": pools or ["rotating"],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _seed_preflight_dept(
    owner: psycopg.Connection,
    client,
    *,
    wa_staff: int = 4,
    wb_staff: int = 4,
    wa_need: int = 2,
    wb_need: int = 2,
    wa_night: int = 0,
    days: int = 7,
) -> dict:
    t1 = admin.create_tenant(owner, "快检测试医院")
    dept_a = admin.create_department(owner, t1, "DPF", "快检内科")
    wa = admin.create_ward(owner, t1, "PFA", "快检一区", department_id=dept_a)
    wb = admin.create_ward(owner, t1, "PFB", "快检二区", department_id=dept_a)

    dept_w_id = admin.create_user(owner, t1, "科护士长写", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_w_id, "department", dept_a, "write")
    dept_r_id = admin.create_user(owner, t1, "科护士长读", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_r_id, "department", dept_a, "read")
    head_a_id = admin.create_user(owner, t1, "护士长A", "head_nurse", [wa])
    head_b_id = admin.create_user(owner, t1, "护士长B", "head_nurse", [wb])
    nurse_a_id = admin.create_user(owner, t1, "护士A", "nurse", [wa])

    dept_w = Api(client, admin.issue_token(owner, dept_w_id))
    dept_r = Api(client, admin.issue_token(owner, dept_r_id))
    head_a = Api(client, admin.issue_token(owner, head_a_id))
    head_b = Api(client, admin.issue_token(owner, head_b_id))
    nurse_a = Api(client, admin.issue_token(owner, nurse_a_id))

    start = date(2026, 12, 7)
    end = start + timedelta(days=days - 1)

    wa_sids: list[str] = []
    wb_sids: list[str] = []
    for wid, api, count, need, night_need, prefix, bucket in (
        (wa, head_a, wa_staff, wa_need, wa_night, "PA", wa_sids),
        (wb, head_b, wb_staff, wb_need, 0, "PB", wb_sids),
    ):
        base = f"/wards/{wid}"
        for shift in BASE_SHIFTS:
            assert api.post(f"{base}/shift-types", shift).status_code == 201
        for i in range(1, count + 1):
            bucket.append(_add_staff(api, base, f"{prefix}{i:02d}", f"护士{prefix}{i}"))
        rules = [
            {
                "rule": {
                    "id": f"cov-a-{prefix.lower()}",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "白班覆盖",
                    "params": {"shifts": {"codes": ["A"]}, "min": need},
                }
            }
        ]
        if night_need > 0:
            rules.append(
                {
                    "rule": {
                        "id": f"cov-n-{prefix.lower()}",
                        "template": "T02",
                        "priority": "hard",
                        "business_label": "夜班覆盖",
                        "params": {"shifts": {"codes": ["N"]}, "min": night_need},
                    }
                }
            )
        assert (
            api.put(f"{base}/rule-set", {"expected_version": 0, "rules": rules}).status_code == 201
        )

    pa = head_a.post(
        f"/wards/{wa}/periods", {"start_date": start.isoformat(), "end_date": end.isoformat()}
    ).json()["id"]
    pb = head_b.post(
        f"/wards/{wb}/periods", {"start_date": start.isoformat(), "end_date": end.isoformat()}
    ).json()["id"]

    return {
        "tenant": t1,
        "dept": dept_a,
        "wa": wa,
        "wb": wb,
        "pa": pa,
        "pb": pb,
        "dept_w": dept_w,
        "dept_r": dept_r,
        "head_a": head_a,
        "head_b": head_b,
        "nurse_a": nurse_a,
        "wa_sids": wa_sids,
        "wb_sids": wb_sids,
        "start": start,
        "end": end,
    }


def _db_counts(owner: psycopg.Connection) -> tuple[int, int, int]:
    r1 = owner.execute("SELECT count(*) FROM audit_event").fetchone()
    r2 = owner.execute("SELECT count(*) FROM idempotency_record").fetchone()
    r3 = owner.execute("SELECT count(*) FROM solve_job").fetchone()
    assert r1 and r2 and r3
    return r1[0], r2[0], r3[0]


def test_preflight_green_readonly_and_no_idempotency_key(owner: psycopg.Connection, client) -> None:
    env = _seed_preflight_dept(owner, client, wa_staff=4, wb_staff=4, wa_need=2, wb_need=2)
    before = _db_counts(owner)

    # Single-ward preflight without Idempotency-Key (raw client post)
    resp_single = client.post(
        f"/api/v1/wards/{env['wa']}/periods/{env['pa']}/solve-preflight",
        json={},
        headers={"Authorization": f"Bearer {env['head_a'].token}"},
    )
    assert resp_single.status_code == 200, resp_single.text
    sbody = resp_single.json()
    assert sbody["scope"] == "single"
    assert sbody["risk_level"] == "green"
    assert sbody["risks"] == []
    assert sbody["elapsed_ms"] <= 200.0
    assert len(sbody["soft_objective_order"]) == 3

    # Joint preflight by read-only dept_head_nurse without Idempotency-Key
    resp_joint = client.post(
        f"/api/v1/departments/{env['dept']}/joint-solve-preflight",
        json={
            "ward_periods": [
                {"ward_id": str(env["wa"]), "period_id": env["pa"]},
                {"ward_id": str(env["wb"]), "period_id": env["pb"]},
            ]
        },
        headers={"Authorization": f"Bearer {env['dept_r'].token}"},
    )
    assert resp_joint.status_code == 200, resp_joint.text
    jbody = resp_joint.json()
    assert jbody["scope"] == "joint"
    assert jbody["risk_level"] == "green"
    assert len(jbody["wards"]) == 2
    assert jbody["elapsed_ms"] <= 200.0

    # Zero DB writes
    assert _db_counts(owner) == before


def test_preflight_yellow_cross_ward_support_and_red_deficit_with_deductions(
    owner: psycopg.Connection, client
) -> None:
    # W-A has 3 staff (need 2), W-B has 1 staff (need 2) -> red without support
    env = _seed_preflight_dept(
        owner, client, wa_staff=3, wb_staff=1, wa_need=2, wb_need=2, wa_night=0
    )
    # Add 1 intern to W-B (must NOT count toward eligible coverage)
    _add_staff(env["head_b"], f"/wards/{env['wb']}", "PBI1", "实习生1", labels=["实习生"])

    payload = {
        "ward_periods": [
            {"ward_id": str(env["wa"]), "period_id": env["pa"]},
            {"ward_id": str(env["wb"]), "period_id": env["pb"]},
        ]
    }
    r_red = env["dept_w"].post(f"/departments/{env['dept']}/joint-solve-preflight", payload)
    assert r_red.status_code == 200, r_red.text
    body_red = r_red.json()
    assert body_red["risk_level"] == "red"
    assert any(rk["code"] == "COVERAGE_DEFICIT" for rk in body_red["risks"])
    wb_summary = next(w for w in body_red["wards"] if w["ward_id"] == str(env["wb"]))
    assert wb_summary["intern_count"] == 1
    assert wb_summary["eligible_staff"] == 1

    # Grant 1 W-A nurse to support W-B -> yellow (needs cross-ward support)
    g = env["dept_w"].post(
        f"/departments/{env['dept']}/support-wards",
        {
            "staff_id": env["wa_sids"][2],
            "home_ward_id": str(env["wa"]),
            "support_ward_id": str(env["wb"]),
        },
    )
    assert g.status_code == 201, g.text

    r_yellow = env["dept_w"].post(f"/departments/{env['dept']}/joint-solve-preflight", payload)
    assert r_yellow.status_code == 200, r_yellow.text
    body_yellow = r_yellow.json()
    assert body_yellow["risk_level"] == "yellow"
    assert any(rk["code"] == "NEEDS_CROSS_WARD_SUPPORT" for rk in body_yellow["risks"])
    wb_y = next(w for w in body_yellow["wards"] if w["ward_id"] == str(env["wb"]))
    assert wb_y["support_in_staff"] == 1

    # Add leave on W-A -> total supply drops below total demand -> red again
    req = env["head_a"].post(
        f"/wards/{env['wa']}/periods/{env['pa']}/requests",
        {
            "staff_id": env["wa_sids"][0],
            "kind": "leave",
            "start_date": env["start"].isoformat(),
            "end_date": env["end"].isoformat(),
        },
    )
    assert req.status_code == 201, req.text

    r_red2 = env["dept_w"].post(f"/departments/{env['dept']}/joint-solve-preflight", payload)
    assert r_red2.status_code == 200, r_red2.text
    assert r_red2.json()["risk_level"] == "red"


def test_preflight_pregnancy_night_deduction_and_rbac(owner: psycopg.Connection, client) -> None:
    env = _seed_preflight_dept(
        owner, client, wa_staff=2, wb_staff=2, wa_need=1, wb_need=1, wa_night=2
    )
    # Pregnancy restriction on 1 of 2 nurses in W-A -> night supply drops to 1 < 2 -> red
    r_preg = env["head_a"].post(
        f"/wards/{env['wa']}/staff/{env['wa_sids'][0]}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": env["start"].isoformat(),
            "end_date": env["end"].isoformat(),
        },
    )
    assert r_preg.status_code == 201, r_preg.text

    r_single = env["head_a"].post(f"/wards/{env['wa']}/periods/{env['pa']}/solve-preflight", {})
    assert r_single.status_code == 200, r_single.text
    body = r_single.json()
    assert body["risk_level"] == "red"
    assert body["wards"][0]["pregnancy_restricted_staff"] == 1
    assert any(rk["code"] == "NIGHT_COVERAGE_DEFICIT" for rk in body["risks"])

    # RBAC: nurse forbidden on single preflight; head_nurse forbidden on joint preflight
    assert_problem(
        env["nurse_a"].post(f"/wards/{env['wa']}/periods/{env['pa']}/solve-preflight", {}),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        env["head_a"].post(
            f"/departments/{env['dept']}/joint-solve-preflight",
            {
                "ward_periods": [
                    {"ward_id": str(env["wa"]), "period_id": env["pa"]},
                    {"ward_id": str(env["wb"]), "period_id": env["pb"]},
                ]
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )


def test_preflight_52_staff_under_200ms(owner: psycopg.Connection, client) -> None:
    env = _seed_preflight_dept(
        owner, client, wa_staff=26, wb_staff=26, wa_need=10, wb_need=10, wa_night=4, days=14
    )
    r = env["dept_w"].post(
        f"/departments/{env['dept']}/joint-solve-preflight",
        {
            "ward_periods": [
                {"ward_id": str(env["wa"]), "period_id": env["pa"]},
                {"ward_id": str(env["wb"]), "period_id": env["pb"]},
            ]
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["risk_level"] == "green"
    assert body["elapsed_ms"] <= 200.0
    assert sum(w["total_staff"] for w in body["wards"]) == 52
