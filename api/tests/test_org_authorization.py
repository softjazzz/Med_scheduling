"""S27 (1A) T2.1: public API org authorization, specialist grants, and S26 service_scope auth.

Covers AC-03, AC-04, AC-05, and AC-09 against the canonical synthetic org topology:
- Tenant A: CAMPUS_A -> DEPT_ICU (A1, A2), DEPT_SURG (B1); CAMPUS_B -> DEPT_EAST (C1)
- Tenant B: CAMPUS_X -> DEPT_X (X1)
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from conftest import Api, assert_problem
from fastapi.testclient import TestClient

from nsched_api import admin
from nsched_api.ai.gateway import session_scope

SHIFT_A = {
    "code": "A",
    "display_name": "白班",
    "color": "#1677ff",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["day"],
}
SHIFT_REST = {
    "code": "休",
    "display_name": "休息",
    "color": "#52c41a",
    "state": "rest",
    "segments": [],
    "paid_minutes": 0,
    "tags": ["rest"],
    "counts_as_work_day": False,
    "counts_as_rest_day": True,
}
SHIFT_SB = {
    "code": "SB",
    "display_name": "备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "08:00", "end": "12:00", "day_offset": 1}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}
SHIFT_OC2 = {
    "code": "OC2",
    "display_name": "大科二值",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
    "paid_minutes": 240,
    "tags": ["oncall"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}
SHIFT_OC3 = {
    "code": "OC3",
    "display_name": "院区三值",
    "color": "#eb2f96",
    "state": "work",
    "segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
    "paid_minutes": 240,
    "tags": ["oncall"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}


@dataclass(frozen=True)
class OrgWorld:
    tenant_a: uuid.UUID
    tenant_b: uuid.UUID
    campus_a: uuid.UUID
    campus_b: uuid.UUID
    campus_x: uuid.UUID
    dept_icu: uuid.UUID
    dept_surg: uuid.UUID
    dept_east: uuid.UUID
    dept_x: uuid.UUID
    ward_a1: uuid.UUID
    ward_a2: uuid.UUID
    ward_b1: uuid.UUID
    ward_c1: uuid.UUID
    ward_x1: uuid.UUID
    staff_a1_s1: uuid.UUID
    staff_a1_s2: uuid.UUID
    staff_a2_s3: uuid.UUID
    staff_b1_s4: uuid.UUID
    period_a1: str
    period_a2: str
    dates: list[str]
    user_nursing_a: uuid.UUID
    user_dept_icu: uuid.UUID
    user_head_a1: uuid.UUID
    user_head_a2: uuid.UUID
    user_nurse_a1: uuid.UUID
    user_nurse_b1: uuid.UUID
    user_spec_icu: uuid.UUID
    user_spec_campus_a: uuid.UUID
    user_nursing_b: uuid.UUID
    user_head_x1: uuid.UUID
    nursing_a: Api
    dept_icu_api: Api
    head_a1: Api
    head_a2: Api
    nurse_a1: Api
    nurse_b1: Api
    spec_icu: Api
    spec_campus_a: Api
    nursing_b: Api
    head_x1: Api


def _seed_ward_basics(
    api: Api, ward_id: uuid.UUID, *, prefix: str
) -> tuple[list[dict[str, Any]], str]:
    base = f"/wards/{ward_id}"
    for shift in (SHIFT_A, SHIFT_REST, SHIFT_SB, SHIFT_OC2, SHIFT_OC3):
        resp = api.post(base + "/shift-types", shift)
        assert resp.status_code == 201, resp.text
    staff_rows: list[dict[str, Any]] = []
    for idx in range(1, 3):
        resp = api.post(
            base + "/staff",
            {
                "code": f"S{idx:03d}",
                "employee_no": f"{prefix}{idx:03d}",
                "name": f"合成{prefix}护{idx}",
                "labels": ["N2"],
                "pools": ["rotating"],
            },
        )
        assert resp.status_code == 201, resp.text
        staff_rows.append(resp.json())
    rule_resp = api.put(base + "/rule-set", {"expected_version": 0, "rules": []})
    assert rule_resp.status_code == 201, rule_resp.text
    period_resp = api.post(
        base + "/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13"},
    )
    assert period_resp.status_code == 201, period_resp.text
    return staff_rows, str(period_resp.json()["id"])


@pytest.fixture
def org_world(owner: psycopg.Connection, client: TestClient) -> OrgWorld:
    tenant_a = admin.create_tenant(owner, "合成医院甲")
    tenant_b = admin.create_tenant(owner, "合成医院乙")

    campus_a = admin.create_site(owner, tenant_a, "CAMPUS_A", "本部院区")
    campus_b = admin.create_site(owner, tenant_a, "CAMPUS_B", "东院区")
    campus_x = admin.create_site(owner, tenant_b, "CAMPUS_X", "乙院本部")

    dept_icu = admin.create_department(owner, tenant_a, "DEPT_ICU", "重症医学大科", campus_a)
    dept_surg = admin.create_department(owner, tenant_a, "DEPT_SURG", "外科大科", campus_a)
    dept_east = admin.create_department(owner, tenant_a, "DEPT_EAST", "东院综合大科", campus_b)
    dept_x = admin.create_department(owner, tenant_b, "DEPT_X", "乙院内科大科", campus_x)

    ward_a1 = admin.create_ward(
        owner, tenant_a, "WARD_ICU1", "重症一区", [campus_a], department_id=dept_icu
    )
    ward_a2 = admin.create_ward(
        owner, tenant_a, "WARD_ICU2", "重症二区", [campus_a], department_id=dept_icu
    )
    ward_b1 = admin.create_ward(
        owner, tenant_a, "WARD_SURG1", "外科一区", [campus_a], department_id=dept_surg
    )
    ward_c1 = admin.create_ward(
        owner, tenant_a, "WARD_EAST1", "东院一区", [campus_b], department_id=dept_east
    )
    ward_x1 = admin.create_ward(
        owner, tenant_b, "WARD_X1", "乙院一区", [campus_x], department_id=dept_x
    )

    user_nursing_a = admin.create_user(owner, tenant_a, "合成护理部甲", "nursing_dept")
    user_dept_icu = admin.create_user(owner, tenant_a, "合成重症科护长", "dept_head_nurse")
    admin.grant_org_scope(
        owner, tenant_a, user_dept_icu, "department", dept_icu, "read", granted_by=user_nursing_a
    )
    user_head_a1 = admin.create_user(owner, tenant_a, "合成重症一区护长", "head_nurse", [ward_a1])
    user_head_a2 = admin.create_user(owner, tenant_a, "合成重症二区护长", "head_nurse", [ward_a2])
    user_head_b1 = admin.create_user(owner, tenant_a, "合成外科一区护长", "head_nurse", [ward_b1])
    user_head_c1 = admin.create_user(owner, tenant_a, "合成东院一区护长", "head_nurse", [ward_c1])
    user_nursing_b = admin.create_user(owner, tenant_b, "合成护理部乙", "nursing_dept")
    user_head_x1 = admin.create_user(owner, tenant_b, "合成乙院护长", "head_nurse", [ward_x1])

    head_a1_api = Api(client, admin.issue_token(owner, user_head_a1))
    head_a2_api = Api(client, admin.issue_token(owner, user_head_a2))
    head_b1_api = Api(client, admin.issue_token(owner, user_head_b1))
    head_c1_api = Api(client, admin.issue_token(owner, user_head_c1))
    head_x1_api = Api(client, admin.issue_token(owner, user_head_x1))

    staff_a1, period_a1 = _seed_ward_basics(head_a1_api, ward_a1, prefix="A1")
    staff_a2, period_a2 = _seed_ward_basics(head_a2_api, ward_a2, prefix="A2")
    staff_b1, _ = _seed_ward_basics(head_b1_api, ward_b1, prefix="B1")
    _seed_ward_basics(head_c1_api, ward_c1, prefix="C1")
    _seed_ward_basics(head_x1_api, ward_x1, prefix="X1")

    staff_a1_s1 = uuid.UUID(staff_a1[0]["id"])
    staff_a1_s2 = uuid.UUID(staff_a1[1]["id"])
    staff_a2_s3 = uuid.UUID(staff_a2[0]["id"])
    staff_b1_s4 = uuid.UUID(staff_b1[0]["id"])

    # Set staff job_title/employee_no directly so candidate search covers realistic profiles.
    owner.execute(
        "UPDATE staff SET employee_no = 'E0102', job_title = '主管护师', phone = '13800001002' "
        "WHERE id = %s",
        (staff_a1_s1,),
    )
    owner.execute(
        "UPDATE staff SET employee_no = 'E0201', job_title = '护师' WHERE id = %s",
        (staff_b1_s4,),
    )

    user_nurse_a1 = admin.create_user(
        owner,
        tenant_a,
        "合成主管护师甲",
        "nurse",
        [ward_a1],
        staff_id=staff_a1_s1,
        employee_no="E0102",
        job_title="主管护师",
    )
    user_nurse_b1 = admin.create_user(
        owner,
        tenant_a,
        "合成外科护师乙",
        "nurse",
        [ward_b1],
        staff_id=staff_b1_s4,
        employee_no="E0201",
        job_title="护师",
    )

    # Standalone specialist with DEPT_ICU write + CAMPUS_A read-only (to test read vs write guard)
    user_spec_icu = admin.create_user(
        owner,
        tenant_a,
        "合成大科专员",
        "scheduler_specialist",
        employee_no="E0301",
        job_title="主管护师",
    )
    admin.grant_org_scope(
        owner, tenant_a, user_spec_icu, "department", dept_icu, "write", granted_by=user_nursing_a
    )
    admin.grant_org_scope(
        owner, tenant_a, user_spec_icu, "campus", campus_a, "read", granted_by=user_nursing_a
    )

    # Standalone specialist with CAMPUS_A write
    user_spec_campus_a = admin.create_user(
        owner,
        tenant_a,
        "合成院区专员",
        "scheduler_specialist",
        employee_no="E0302",
        job_title="副主任护师",
    )
    admin.grant_org_scope(
        owner,
        tenant_a,
        user_spec_campus_a,
        "campus",
        campus_a,
        "write",
        granted_by=user_nursing_a,
    )

    return OrgWorld(
        tenant_a=tenant_a,
        tenant_b=tenant_b,
        campus_a=campus_a,
        campus_b=campus_b,
        campus_x=campus_x,
        dept_icu=dept_icu,
        dept_surg=dept_surg,
        dept_east=dept_east,
        dept_x=dept_x,
        ward_a1=ward_a1,
        ward_a2=ward_a2,
        ward_b1=ward_b1,
        ward_c1=ward_c1,
        ward_x1=ward_x1,
        staff_a1_s1=staff_a1_s1,
        staff_a1_s2=staff_a1_s2,
        staff_a2_s3=staff_a2_s3,
        staff_b1_s4=staff_b1_s4,
        period_a1=period_a1,
        period_a2=period_a2,
        dates=[f"2026-12-{day:02d}" for day in range(7, 14)],
        user_nursing_a=user_nursing_a,
        user_dept_icu=user_dept_icu,
        user_head_a1=user_head_a1,
        user_head_a2=user_head_a2,
        user_nurse_a1=user_nurse_a1,
        user_nurse_b1=user_nurse_b1,
        user_spec_icu=user_spec_icu,
        user_spec_campus_a=user_spec_campus_a,
        user_nursing_b=user_nursing_b,
        user_head_x1=user_head_x1,
        nursing_a=Api(client, admin.issue_token(owner, user_nursing_a)),
        dept_icu_api=Api(client, admin.issue_token(owner, user_dept_icu)),
        head_a1=head_a1_api,
        head_a2=head_a2_api,
        nurse_a1=Api(client, admin.issue_token(owner, user_nurse_a1)),
        nurse_b1=Api(client, admin.issue_token(owner, user_nurse_b1)),
        spec_icu=Api(client, admin.issue_token(owner, user_spec_icu)),
        spec_campus_a=Api(client, admin.issue_token(owner, user_spec_campus_a)),
        nursing_b=Api(client, admin.issue_token(owner, user_nursing_b)),
        head_x1=head_x1_api,
    )


def _tree_ward_ids(tree: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for campus in tree.get("campuses", []):
        for dept in campus.get("departments", []):
            for ward in dept.get("wards", []):
                found.add(ward["id"])
        for ward in campus.get("wards", []):
            found.add(ward["id"])
    for dept in tree.get("unassigned_departments", []):
        for ward in dept.get("wards", []):
            found.add(ward["id"])
    for ward in tree.get("unassigned_wards", []):
        found.add(ward["id"])
    return found


def test_same_department_read_org_tree_and_write_blocks(org_world: OrgWorld) -> None:
    """AC-03: dept_head_nurse & default nursing_dept read scope, /org/tree, and write blocks."""
    # Default read-only dept_head_nurse sees A1 & A2 and their /org/tree subtree only.
    me_dept = org_world.dept_icu_api.get("/me")
    assert me_dept.status_code == 200, me_dept.text
    me_body = me_dept.json()
    assert me_body["role"] == "dept_head_nurse"
    assert {w["id"] for w in me_body["wards"]} == {str(org_world.ward_a1), str(org_world.ward_a2)}
    assert all(w["department_id"] == str(org_world.dept_icu) for w in me_body["wards"])
    assert all(w["campus_id"] == str(org_world.campus_a) for w in me_body["wards"])
    assert me_body["scopes"]["write_ward_ids"] == []

    tree_dept = org_world.dept_icu_api.get("/org/tree")
    assert tree_dept.status_code == 200, tree_dept.text
    tree_dept_body = tree_dept.json()
    assert [c["id"] for c in tree_dept_body["campuses"]] == [str(org_world.campus_a)]
    assert [d["id"] for d in tree_dept_body["campuses"][0]["departments"]] == [
        str(org_world.dept_icu)
    ]
    assert _tree_ward_ids(tree_dept_body) == {str(org_world.ward_a1), str(org_world.ward_a2)}

    for ward_id in (org_world.ward_a1, org_world.ward_a2):
        assert org_world.dept_icu_api.get(f"/wards/{ward_id}").status_code == 200
        assert org_world.dept_icu_api.get(f"/wards/{ward_id}/staff").status_code == 200

    # Cross-dept (B1), cross-campus (C1), cross-tenant (X1), and nonexistent UUID all return 403.
    missing_id = uuid.uuid4()
    for forbidden in (org_world.ward_b1, org_world.ward_c1, org_world.ward_x1, missing_id):
        assert_problem(org_world.dept_icu_api.get(f"/wards/{forbidden}"), 403, "WARD_FORBIDDEN")

    # Default read-only dept_head_nurse cannot write staff or rosters in A1.
    assert_problem(
        org_world.dept_icu_api.post(
            f"/wards/{org_world.ward_a1}/staff", {"employee_no": "E9901", "name": "合成越权甲"}
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        org_world.dept_icu_api.post(
            f"/wards/{org_world.ward_a1}/periods/{org_world.period_a1}/rosters",
            {
                "expected_version": 0,
                "assignments": [
                    {
                        "staff": "S001",
                        "date": org_world.dates[0],
                        "slot": "primary",
                        "shift_code": "A",
                    }
                ],
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # Default nursing_dept reads all tenant A wards & full tenant A org tree, blocked on X1 & writes
    tree_nd = org_world.nursing_a.get("/org/tree")
    assert tree_nd.status_code == 200, tree_nd.text
    tree_nd_body = tree_nd.json()
    assert {c["id"] for c in tree_nd_body["campuses"]} == {
        str(org_world.campus_a),
        str(org_world.campus_b),
    }
    assert _tree_ward_ids(tree_nd_body) == {
        str(org_world.ward_a1),
        str(org_world.ward_a2),
        str(org_world.ward_b1),
        str(org_world.ward_c1),
    }
    for ward_id in (org_world.ward_a1, org_world.ward_a2, org_world.ward_b1, org_world.ward_c1):
        assert org_world.nursing_a.get(f"/wards/{ward_id}").status_code == 200
    for forbidden in (org_world.ward_x1, missing_id):
        assert_problem(org_world.nursing_a.get(f"/wards/{forbidden}"), 403, "WARD_FORBIDDEN")
    assert_problem(
        org_world.nursing_a.post(
            f"/wards/{org_world.ward_a1}/staff", {"employee_no": "E9902", "name": "合成越权乙"}
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        org_world.nursing_a.post(
            f"/wards/{org_world.ward_a1}/periods/{org_world.period_a1}/rosters",
            {
                "expected_version": 0,
                "assignments": [
                    {
                        "staff": "S001",
                        "date": org_world.dates[0],
                        "slot": "primary",
                        "shift_code": "A",
                    }
                ],
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # head_nurse (A1) cannot read/write A2, B1, C1, or X1.
    tree_head = org_world.head_a1.get("/org/tree")
    assert tree_head.status_code == 200, tree_head.text
    assert _tree_ward_ids(tree_head.json()) == {str(org_world.ward_a1)}
    for forbidden in (org_world.ward_a2, org_world.ward_b1, org_world.ward_c1, org_world.ward_x1):
        assert_problem(org_world.head_a1.get(f"/wards/{forbidden}"), 403, "WARD_FORBIDDEN")
        assert_problem(
            org_world.head_a1.post(
                f"/wards/{forbidden}/staff", {"employee_no": "E9903", "name": "合成越权丙"}
            ),
            403,
            "WARD_FORBIDDEN",
        )


def test_service_scope_real_authorization_and_roundtrip(
    org_world: OrgWorld, owner: psycopg.Connection, client: TestClient
) -> None:
    """AC-04 (P1): real multi-level service_scope auth, fidelity roundtrip, and validate parity."""
    base = f"/wards/{org_world.ward_a1}/periods/{org_world.period_a1}"
    day0 = org_world.dates[0]

    # 1. Specialist with DEPT_ICU write saves oncall_tier2 with department scope and reads it back.
    dept_scope = {"level": "department", "id": str(org_world.dept_icu)}
    save_dept = org_world.spec_icu.post(
        base + "/rosters",
        {
            "expected_version": 0,
            "assignments": [
                {"staff": "S001", "date": day0, "slot": "primary", "shift_code": "A"},
                {
                    "staff": "S001",
                    "date": day0,
                    "slot": "oncall_tier2",
                    "shift_code": "OC2",
                    "service_scope": dept_scope,
                },
            ],
        },
    )
    assert save_dept.status_code == 201, save_dept.text
    v1 = save_dept.json()["version"]
    fetched_v1 = org_world.spec_icu.get(f"{base}/rosters/{v1}")
    assert fetched_v1.status_code == 200, fetched_v1.text
    oc2_item = next(a for a in fetched_v1.json()["assignments"] if a["slot"] == "oncall_tier2")
    assert oc2_item["service_scope"] == dept_scope

    # Validate endpoint also accepts authorized department scope.
    val_ok = org_world.spec_icu.post(
        base + "/rosters/validate",
        {
            "base_version": v1,
            "assignments": [
                {
                    "staff": "S001",
                    "date": day0,
                    "slot": "oncall_tier2",
                    "shift_code": "OC2",
                    "service_scope": dept_scope,
                }
            ],
        },
    )
    assert val_ok.status_code == 200, val_ok.text

    # 2. Manager with explicit DEPT_ICU write can also save department-scoped oncall_tier2.
    dept_mgr_writer = admin.create_user(
        owner, org_world.tenant_a, "合成可写科护长", "dept_head_nurse"
    )
    admin.grant_org_scope(
        owner,
        org_world.tenant_a,
        dept_mgr_writer,
        "department",
        org_world.dept_icu,
        "write",
        granted_by=org_world.user_nursing_a,
    )
    dept_mgr_api = Api(client, admin.issue_token(owner, dept_mgr_writer))
    save_mgr = dept_mgr_api.post(
        base + "/rosters",
        {
            "expected_version": v1,
            "assignments": [
                {
                    "staff": "S002",
                    "date": day0,
                    "slot": "oncall_tier2",
                    "shift_code": "OC2",
                    "service_scope": dept_scope,
                }
            ],
        },
    )
    assert save_mgr.status_code == 201, save_mgr.text
    v2 = save_mgr.json()["version"]
    fetched_v2 = dept_mgr_api.get(f"{base}/rosters/{v2}").json()
    assert fetched_v2["assignments"][0]["service_scope"] == dept_scope

    # 3. Specialist with CAMPUS_A write saves oncall_tier3 with campus scope and reads it back.
    campus_scope = {"level": "campus", "id": str(org_world.campus_a)}
    save_campus = org_world.spec_campus_a.post(
        base + "/rosters",
        {
            "expected_version": v2,
            "assignments": [
                {
                    "staff": "S001",
                    "date": day0,
                    "slot": "oncall_tier3",
                    "shift_code": "OC3",
                    "service_scope": campus_scope,
                }
            ],
        },
    )
    assert save_campus.status_code == 201, save_campus.text
    v3 = save_campus.json()["version"]
    fetched_v3 = org_world.spec_campus_a.get(f"{base}/rosters/{v3}").json()
    assert fetched_v3["assignments"][0]["service_scope"] == campus_scope

    # 4. Forbidden service_scope cases must all return 403 FORBIDDEN_SERVICE_SCOPE without new ver.
    # head_nurse (A1) still rejected for department, campus, and sibling ward A2.
    for slot, bad_scope in (
        ("oncall_tier2", dept_scope),
        ("oncall_tier3", campus_scope),
        ("standby", {"level": "ward", "id": str(org_world.ward_a2)}),
    ):
        payload = {
            "expected_version": v3,
            "assignments": [
                {
                    "staff": "S001",
                    "date": day0,
                    "slot": slot,
                    "shift_code": "SB",
                    "service_scope": bad_scope,
                }
            ],
        }
        assert_problem(
            org_world.head_a1.post(base + "/rosters", payload), 403, "FORBIDDEN_SERVICE_SCOPE"
        )
        assert_problem(
            org_world.head_a1.post(
                base + "/rosters/validate",
                {"base_version": v3, "assignments": payload["assignments"]},
            ),
            403,
            "FORBIDDEN_SERVICE_SCOPE",
        )

    # spec_icu (has DEPT_ICU write + CAMPUS_A read-only) rejected on cross-dept, cross-campus,
    # cross-tenant, and read-only CAMPUS_A.
    for slot, bad_scope in (
        ("oncall_tier2", {"level": "department", "id": str(org_world.dept_surg)}),
        ("oncall_tier3", {"level": "campus", "id": str(org_world.campus_b)}),
        ("oncall_tier2", {"level": "department", "id": str(org_world.dept_x)}),
        ("oncall_tier3", campus_scope),  # read-only campus, no write grant
        ("standby", {"level": "ward", "id": str(org_world.ward_b1)}),
    ):
        assignments = [
            {
                "staff": "S001",
                "date": day0,
                "slot": slot,
                "shift_code": "SB",
                "service_scope": bad_scope,
            }
        ]
        assert_problem(
            org_world.spec_icu.post(
                base + "/rosters", {"expected_version": v3, "assignments": assignments}
            ),
            403,
            "FORBIDDEN_SERVICE_SCOPE",
        )
        assert_problem(
            org_world.spec_icu.post(
                base + "/rosters/validate", {"base_version": v3, "assignments": assignments}
            ),
            403,
            "FORBIDDEN_SERVICE_SCOPE",
        )

    # 5. primary / oncall_tier3 with department scope and malformed UUID return 422.
    for bad_assign in (
        {
            "staff": "S001",
            "date": day0,
            "slot": "primary",
            "shift_code": "A",
            "service_scope": dept_scope,
        },
        {
            "staff": "S001",
            "date": day0,
            "slot": "oncall_tier3",
            "shift_code": "OC3",
            "service_scope": dept_scope,
        },
        {
            "staff": "S001",
            "date": day0,
            "slot": "oncall_tier2",
            "shift_code": "OC2",
            "service_scope": {"level": "department", "id": "not-a-uuid"},
        },
    ):
        assert_problem(
            org_world.spec_icu.post(
                base + "/rosters", {"expected_version": v3, "assignments": [bad_assign]}
            ),
            422,
            "ASSIGNMENT_INVALID",
        )
        assert_problem(
            org_world.spec_icu.post(
                base + "/rosters/validate", {"base_version": v3, "assignments": [bad_assign]}
            ),
            422,
            "ASSIGNMENT_INVALID",
        )

    # 6. nurse calling /rosters/validate is rejected with 403 ROLE_FORBIDDEN.
    assert_problem(
        org_world.nurse_a1.post(
            base + "/rosters/validate",
            {
                "base_version": v3,
                "assignments": [
                    {"staff": "S001", "date": day0, "slot": "primary", "shift_code": "A"}
                ],
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # Ensure no forbidden or invalid request created a version beyond v3.
    versions = org_world.spec_icu.get(base + "/rosters").json()
    assert [v["version"] for v in versions] == [v3, v2, v1]


def test_specialist_candidate_grant_revoke_demote_and_guards(
    org_world: OrgWorld, owner: psycopg.Connection
) -> None:
    """AC-05: candidate search, grant/promote, immediate revoke/demote, and error guards."""
    # 1. Nursing dept searches candidates by job_title + employee_no without leaking privacy fields.
    cand_resp = org_world.nursing_a.get(
        "/admin/specialist-candidates",
        params={"job_title": "主管护师", "employee_no": "E0102"},
    )
    assert cand_resp.status_code == 200, cand_resp.text
    cands = cand_resp.json()
    assert len(cands) == 1
    cand = cands[0]
    assert cand["user_id"] == str(org_world.user_nurse_a1)
    assert cand["staff_id"] == str(org_world.staff_a1_s1)
    assert cand["employee_no"] == "E0102"
    assert cand["job_title"] == "主管护师"
    assert cand["ward_id"] == str(org_world.ward_a1)
    assert cand["department_id"] == str(org_world.dept_icu)
    assert cand["current_scopes"] == []
    assert "phone" not in cand
    assert "pregnancy_lactation" not in cand
    assert "13800001002" not in cand_resp.text

    # Ensure nursing_a holds explicit tenant write scope for specialist administration (P1-02).
    admin.grant_org_scope(
        owner, org_world.tenant_a, org_world.user_nursing_a, "tenant", org_world.tenant_a, "write"
    )

    # 2. Grant A1 nurse DEPT_ICU write scope (allow_cross_ward_copy=False) -> promotes to specialist
    grant_resp = org_world.nursing_a.post(
        "/admin/specialist-grants",
        {
            "user_id": str(org_world.user_nurse_a1),
            "scopes": [
                {
                    "scope_level": "department",
                    "scope_id": str(org_world.dept_icu),
                    "access_mode": "write",
                    "allow_cross_ward_copy": False,
                }
            ],
        },
        key="grant-a1-nurse-icu",
    )
    assert grant_resp.status_code == 201, grant_resp.text
    grant_body = grant_resp.json()
    assert grant_body["role"] == "scheduler_specialist"
    assert len(grant_body["grants"]) == 1
    grant_id = grant_body["grants"][0]["id"]
    assert grant_body["grants"][0]["allow_cross_ward_copy"] is False

    # Idempotent replay returns same body.
    replay = org_world.nursing_a.post(
        "/admin/specialist-grants",
        {
            "user_id": str(org_world.user_nurse_a1),
            "scopes": [
                {
                    "scope_level": "department",
                    "scope_id": str(org_world.dept_icu),
                    "access_mode": "write",
                    "allow_cross_ward_copy": False,
                }
            ],
        },
        key="grant-a1-nurse-icu",
    )
    assert replay.status_code == 201
    assert replay.json() == grant_body

    # Promoted specialist sees updated role/scopes in /me, can write A1 & A2, rejected on B1.
    me_promoted = org_world.nurse_a1.get("/me").json()
    assert me_promoted["role"] == "scheduler_specialist"
    assert set(me_promoted["scopes"]["write_ward_ids"]) == {
        str(org_world.ward_a1),
        str(org_world.ward_a2),
    }
    assert me_promoted["scopes"]["cross_ward_copy_ward_ids"] == []

    assert (
        org_world.nurse_a1.post(
            f"/wards/{org_world.ward_a1}/staff",
            {"employee_no": "E8001", "name": "合成专员新增甲"},
        ).status_code
        == 201
    )
    assert (
        org_world.nurse_a1.post(
            f"/wards/{org_world.ward_a2}/staff",
            {"employee_no": "E8002", "name": "合成专员新增乙"},
        ).status_code
        == 201
    )
    assert_problem(
        org_world.nurse_a1.get(f"/wards/{org_world.ward_b1}/staff"), 403, "WARD_FORBIDDEN"
    )
    assert_problem(
        org_world.nurse_a1.post(
            f"/wards/{org_world.ward_b1}/staff",
            {"employee_no": "E8003", "name": "合成专员越权"},
        ),
        403,
        "WARD_FORBIDDEN",
    )

    # 3. Revoke last grant -> auto-demotes back to nurse with zero residual specialist permissions.
    revoke_resp = org_world.nursing_a.post(
        f"/admin/specialist-grants/{grant_id}/revoke",
        {},
        key="revoke-a1-nurse-icu",
    )
    assert revoke_resp.status_code == 200, revoke_resp.text
    revoke_body = revoke_resp.json()
    assert revoke_body["demoted"] is True
    assert revoke_body["role"] == "nurse"

    me_demoted = org_world.nurse_a1.get("/me").json()
    assert me_demoted["role"] == "nurse"
    assert me_demoted["scopes"]["read_ward_ids"] == [str(org_world.ward_a1)]
    assert me_demoted["scopes"]["write_ward_ids"] == []

    # Immediately blocked on A2 (403 WARD_FORBIDDEN) and blocked from writing/validating on A1.
    assert_problem(org_world.nurse_a1.get(f"/wards/{org_world.ward_a2}"), 403, "WARD_FORBIDDEN")
    assert_problem(
        org_world.nurse_a1.get(f"/wards/{org_world.ward_a2}/staff"), 403, "WARD_FORBIDDEN"
    )
    assert_problem(
        org_world.nurse_a1.post(
            f"/wards/{org_world.ward_a1}/staff", {"employee_no": "E8004", "name": "合成撤销后写"}
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        org_world.nurse_a1.post(
            f"/wards/{org_world.ward_a1}/periods/{org_world.period_a1}/rosters/validate",
            {
                "base_version": 0,
                "assignments": [
                    {
                        "staff": "S001",
                        "date": org_world.dates[0],
                        "slot": "primary",
                        "shift_code": "A",
                    }
                ],
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert org_world.nurse_a1.get(f"/wards/{org_world.ward_a1}/staff").status_code == 200

    # 4. Standalone specialist (no user_ward) revoked loses access to both A1 and A2.
    grants_list = org_world.nursing_a.get(
        "/admin/specialist-grants", params={"user_id": str(org_world.user_spec_campus_a)}
    )
    assert grants_list.status_code == 200, grants_list.text
    spec_grant_id = grants_list.json()[0]["id"]
    rev_spec = org_world.nursing_a.post(f"/admin/specialist-grants/{spec_grant_id}/revoke", {})
    assert rev_spec.status_code == 200, rev_spec.text
    assert rev_spec.json()["demoted"] is False
    assert_problem(
        org_world.spec_campus_a.get(f"/wards/{org_world.ward_a1}"), 403, "WARD_FORBIDDEN"
    )
    assert_problem(
        org_world.spec_campus_a.get(f"/wards/{org_world.ward_a2}"), 403, "WARD_FORBIDDEN"
    )

    # 5. Non-nursing_dept roles cannot query candidates, list/create/revoke grants (403).
    for caller in (
        org_world.head_a1,
        org_world.dept_icu_api,
        org_world.nurse_a1,
        org_world.spec_icu,
    ):
        assert_problem(caller.get("/admin/specialist-candidates"), 403, "ROLE_FORBIDDEN")
        assert_problem(caller.get("/admin/specialist-grants"), 403, "ROLE_FORBIDDEN")
        assert_problem(
            caller.post(
                "/admin/specialist-grants",
                {
                    "user_id": str(org_world.user_nurse_b1),
                    "scopes": [
                        {
                            "scope_level": "ward",
                            "scope_id": str(org_world.ward_b1),
                            "access_mode": "write",
                        }
                    ],
                },
            ),
            403,
            "ROLE_FORBIDDEN",
        )
        assert_problem(
            caller.post(f"/admin/specialist-grants/{grant_id}/revoke", {}),
            403,
            "ROLE_FORBIDDEN",
        )

    # 6. Cross-tenant or nonexistent scope_id returns 403 ORG_SCOPE_FORBIDDEN.
    for level, bad_id in (
        ("department", org_world.dept_x),
        ("ward", org_world.ward_x1),
        ("campus", org_world.campus_x),
        ("tenant", org_world.tenant_b),
        ("department", uuid.uuid4()),
    ):
        assert_problem(
            org_world.nursing_a.post(
                "/admin/specialist-grants",
                {
                    "user_id": str(org_world.user_nurse_b1),
                    "scopes": [
                        {
                            "scope_level": level,
                            "scope_id": str(bad_id),
                            "access_mode": "write",
                        }
                    ],
                },
            ),
            403,
            "ORG_SCOPE_FORBIDDEN",
        )

    # 7. Granting to nursing_dept returns 422 INVALID_GRANT_TARGET.
    assert_problem(
        org_world.nursing_a.post(
            "/admin/specialist-grants",
            {
                "user_id": str(org_world.user_nursing_a),
                "scopes": [
                    {
                        "scope_level": "department",
                        "scope_id": str(org_world.dept_icu),
                        "access_mode": "write",
                    }
                ],
            },
        ),
        422,
        "INVALID_GRANT_TARGET",
    )

    # 8. Audit trail recorded tenant-level specialist.grant and specialist.revoke events.
    actions = [
        r[0]
        for r in owner.execute(
            "SELECT action FROM audit_event WHERE tenant_id = %s AND ward_id IS NULL ORDER BY at",
            (org_world.tenant_a,),
        ).fetchall()
    ]
    assert "specialist.grant" in actions
    assert "specialist.revoke" in actions


def test_ai_gateway_reuses_load_principal_for_multi_level_scopes(
    org_world: OrgWorld, owner: psycopg.Connection, app
) -> None:
    """AC-09: ai/gateway.py::session_scope resolves user_org_scope via unified load_principal."""
    dsh_id = f"synthetic-dsh-spec-{uuid.uuid4().hex[:8]}"
    owner.execute(
        "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id, privacy_version) "
        "VALUES (%s, %s, %s, %s, %s, 1)",
        (uuid.uuid4(), org_world.tenant_a, org_world.ward_a2, org_world.user_spec_icu, dsh_id),
    )
    resolved = session_scope(app.state.db, dsh_id)
    assert resolved is not None
    scope, _session_id = resolved
    assert scope.ward_id == org_world.ward_a2
    assert scope.principal.role == "scheduler_specialist"
    assert scope.principal.can_write_ward(org_world.ward_a2) is True
    assert scope.principal.can_view_private_rules(org_world.ward_a2) is False

    # Decoupled private-rule read: dept_head_nurse (read-only) sees sensitive reason,
    # while scheduler_specialist (write-capable) sees masked reason.
    secret_reason = "合成私密规则理由甲"
    put_rule = org_world.head_a1.put(
        f"/wards/{org_world.ward_a1}/rule-set",
        {
            "expected_version": 1,
            "rules": [
                {
                    "rule": {
                        "id": "private-check",
                        "template": "T02",
                        "priority": "hard",
                        "business_label": "合成私密检查",
                        "params": {"shifts": {"codes": ["A"]}, "min": 1},
                    },
                    "meta": {
                        "source_level": "personal",
                        "reason": secret_reason,
                        "reason_sensitive": True,
                    },
                }
            ],
        },
    )
    assert put_rule.status_code == 201, put_rule.text
    dept_view = org_world.dept_icu_api.get(f"/wards/{org_world.ward_a1}/rule-set")
    assert dept_view.status_code == 200 and secret_reason in dept_view.text
    spec_view = org_world.spec_icu.get(f"/wards/{org_world.ward_a1}/rule-set")
    assert spec_view.status_code == 200 and secret_reason not in spec_view.text
    assert spec_view.json()["rules"][0]["meta"]["reason"] == "个人原因"
