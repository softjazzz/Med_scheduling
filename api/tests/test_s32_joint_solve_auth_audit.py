"""S32 T3: five-role RBAC, cross-department/cross-tenant 403, and anchor ward_id audit events."""

from __future__ import annotations

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin

BASE_SHIFTS = (A, N, OFF)


def _add_staff(
    api: Api, base: str, code: str, name: str, *, labels: list[str], pools: list[str]
) -> str:
    r = api.post(
        f"{base}/staff",
        {
            "code": code,
            "employee_no": f"E{code}",
            "name": name,
            "labels": labels,
            "pools": pools,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _seed_rbac_world(owner: psycopg.Connection, client) -> dict:
    t1 = admin.create_tenant(owner, "权限测试医院A")
    t2 = admin.create_tenant(owner, "权限测试医院B")
    dept_a = admin.create_department(owner, t1, "DA", "内科大科")
    dept_b = admin.create_department(owner, t1, "DB", "外科大科")
    dept_t2 = admin.create_department(owner, t2, "DT2", "他院内科")

    wa1 = admin.create_ward(owner, t1, "WA1", "心内一区", department_id=dept_a)
    wa2 = admin.create_ward(owner, t1, "WA2", "心内二区", department_id=dept_a)
    wb1 = admin.create_ward(owner, t1, "WB1", "神经外科", department_id=dept_b)
    wt2 = admin.create_ward(owner, t2, "WT2", "他院心内", department_id=dept_t2)

    dept_head_w = admin.create_user(owner, t1, "科护士长A写", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_w, "department", dept_a, "write")

    dept_head_r = admin.create_user(owner, t1, "科护士长A只读", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_r, "department", dept_a, "read")

    nursing_dept = admin.create_user(owner, t1, "护理部主任", "nursing_dept")
    admin.grant_org_scope(owner, t1, nursing_dept, "tenant", t1, "write")

    head_a1 = admin.create_user(owner, t1, "护士长A1", "head_nurse", [wa1])
    specialist = admin.create_user(owner, t1, "排班专员", "scheduler_specialist")
    admin.grant_org_scope(owner, t1, specialist, "ward", wa1, "write")
    nurse = admin.create_user(owner, t1, "护士A1", "nurse", [wa1])

    dept_w_api = Api(client, admin.issue_token(owner, dept_head_w))
    dept_r_api = Api(client, admin.issue_token(owner, dept_head_r))
    nd_api = Api(client, admin.issue_token(owner, nursing_dept))
    head_api = Api(client, admin.issue_token(owner, head_a1))
    spec_api = Api(client, admin.issue_token(owner, specialist))
    nurse_api = Api(client, admin.issue_token(owner, nurse))

    staff_ids = {}
    period_ids = {}
    for wid, prefix in ((wa1, "A1"), (wa2, "A2"), (wb1, "B1")):
        base = f"/wards/{wid}"
        for shift in BASE_SHIFTS:
            assert nd_api.post(f"{base}/shift-types", shift).status_code == 201
        staff_ids[wid] = [
            _add_staff(
                nd_api, base, f"{prefix}01", f"护士{prefix}1", labels=["N2"], pools=["rotating"]
            ),
            _add_staff(
                nd_api, base, f"{prefix}02", f"护士{prefix}2", labels=["N2"], pools=["rotating"]
            ),
        ]
        assert (
            nd_api.put(
                f"{base}/rule-set",
                {
                    "expected_version": 0,
                    "rules": [
                        {
                            "rule": {
                                "id": f"cov-{prefix.lower()}",
                                "template": "T02",
                                "priority": "hard",
                                "business_label": "白班覆盖",
                                "params": {"shifts": {"codes": ["A"]}, "min": 1},
                            }
                        }
                    ],
                },
            ).status_code
            == 201
        )
        p = nd_api.post(
            f"{base}/periods",
            {"start_date": "2026-12-07", "end_date": "2026-12-13"},
        )
        assert p.status_code == 201
        period_ids[wid] = p.json()["id"]

    return {
        "dept_a": dept_a,
        "dept_b": dept_b,
        "dept_t2": dept_t2,
        "wa1": wa1,
        "wa2": wa2,
        "wb1": wb1,
        "wt2": wt2,
        "dept_w_api": dept_w_api,
        "dept_r_api": dept_r_api,
        "nd_api": nd_api,
        "head_api": head_api,
        "spec_api": spec_api,
        "nurse_api": nurse_api,
        "staff_ids": staff_ids,
        "period_ids": period_ids,
    }


def test_five_roles_and_cross_dept_tenant_authorization(owner: psycopg.Connection, client) -> None:
    env = _seed_rbac_world(owner, client)
    dept_a = env["dept_a"]
    payload = {
        "ward_periods": [
            {"ward_id": str(env["wa1"]), "period_id": env["period_ids"][env["wa1"]]},
            {"ward_id": str(env["wa2"]), "period_id": env["period_ids"][env["wa2"]]},
        ]
    }
    support_payload = {
        "staff_id": env["staff_ids"][env["wa1"]][0],
        "home_ward_id": str(env["wa1"]),
        "support_ward_id": str(env["wa2"]),
    }

    # head_nurse, scheduler_specialist, nurse -> 403 ROLE_FORBIDDEN on all joint endpoints
    for api in (env["head_api"], env["spec_api"], env["nurse_api"]):
        assert_problem(api.get(f"/departments/{dept_a}/joint-solve-jobs"), 403, "ROLE_FORBIDDEN")
        assert_problem(
            api.post(f"/departments/{dept_a}/joint-solve-jobs", payload), 403, "ROLE_FORBIDDEN"
        )
        assert_problem(
            api.post(f"/departments/{dept_a}/support-wards", support_payload),
            403,
            "ROLE_FORBIDDEN",
        )

    # Read-only dept_head_nurse can GET but cannot POST write
    assert env["dept_r_api"].get(f"/departments/{dept_a}/joint-solve-jobs").status_code == 200
    assert_problem(
        env["dept_r_api"].post(f"/departments/{dept_a}/joint-solve-jobs", payload),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        env["dept_r_api"].post(f"/departments/{dept_a}/support-wards", support_payload),
        403,
        "ROLE_FORBIDDEN",
    )

    # Cross-department & mixed-department blocked with 403
    assert_problem(
        env["dept_w_api"].get(f"/departments/{env['dept_b']}/joint-solve-jobs"),
        403,
        "WARD_FORBIDDEN",
    )
    mixed_payload = {
        "ward_periods": [
            {"ward_id": str(env["wa1"]), "period_id": env["period_ids"][env["wa1"]]},
            {"ward_id": str(env["wb1"]), "period_id": env["period_ids"][env["wb1"]]},
        ]
    }
    r_mixed = env["dept_w_api"].post(f"/departments/{dept_a}/joint-solve-jobs", mixed_payload)
    assert r_mixed.status_code == 403, r_mixed.text

    # Cross-tenant department rejected with 403
    assert_problem(
        env["nd_api"].get(f"/departments/{env['dept_t2']}/joint-solve-jobs"),
        403,
        "WARD_FORBIDDEN",
    )


def test_joint_operations_write_anchor_ward_audit_events(owner: psycopg.Connection, client) -> None:
    env = _seed_rbac_world(owner, client)
    dept_a = env["dept_a"]
    dept_w_api: Api = env["dept_w_api"]

    # Grant & revoke support ward
    g = dept_w_api.post(
        f"/departments/{dept_a}/support-wards",
        {
            "staff_id": env["staff_ids"][env["wa1"]][0],
            "home_ward_id": str(env["wa1"]),
            "support_ward_id": str(env["wa2"]),
        },
    )
    assert g.status_code == 201, g.text
    grant_id = g.json()["id"]
    rev = dept_w_api.delete(f"/departments/{dept_a}/support-wards/{grant_id}")
    assert rev.status_code == 200, rev.text

    # Create & cancel joint job
    j = dept_w_api.post(
        f"/departments/{dept_a}/joint-solve-jobs",
        {
            "ward_periods": [
                {"ward_id": str(env["wa1"]), "period_id": env["period_ids"][env["wa1"]]},
                {"ward_id": str(env["wa2"]), "period_id": env["period_ids"][env["wa2"]]},
            ]
        },
    )
    assert j.status_code == 202, j.text
    job_id = j.json()["id"]
    c = dept_w_api.post(f"/departments/{dept_a}/joint-solve-jobs/{job_id}/cancel", {})
    assert c.status_code == 200, c.text

    # Verify audit_event records carry non-null anchor ward_id and detail.department_id
    rows = owner.execute(
        """
        SELECT action, ward_id, detail
          FROM audit_event
         WHERE action IN (
             'staff_support_ward.grant',
             'staff_support_ward.revoke',
             'joint_solve_job.create',
             'joint_solve_job.cancel'
         )
         ORDER BY id
        """
    ).fetchall()
    actions = {r[0] for r in rows}
    assert actions == {
        "staff_support_ward.grant",
        "staff_support_ward.revoke",
        "joint_solve_job.create",
        "joint_solve_job.cancel",
    }
    for _action, ward_id, detail in rows:
        assert ward_id in (env["wa1"], env["wa2"])
        assert detail.get("department_id") == str(dept_a)
