"""S36 T2 (AC-01, AC-02): tiered on-call definitions, rotation order CRUD,
role/scope authorization, department/campus tiered schedule publish, PC-only guard,
and BCC notification dispatch.
"""

from __future__ import annotations

import uuid

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A

from nsched_api import admin


def _seed_tiered_org(owner: psycopg.Connection, client) -> dict:
    t1 = admin.create_tenant(owner, "S36分级听班医院A")
    t2 = admin.create_tenant(owner, "S36分级听班医院B")
    campus_a = admin.create_site(owner, t1, "CA", "本部院区")
    campus_b = admin.create_site(owner, t1, "CB", "分院院区")
    dept_a = admin.create_department(owner, t1, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t1, "DB", "外科大科", campus_b)
    w1 = admin.create_ward(owner, t1, "W1", "心内一区", [campus_a], department_id=dept_a)
    w2 = admin.create_ward(owner, t1, "W2", "呼吸一区", [campus_a], department_id=dept_a)
    w3 = admin.create_ward(owner, t1, "W3", "神外一区", [campus_b], department_id=dept_b)
    w_t2 = admin.create_ward(owner, t2, "WT2", "他院心内")

    nd_rw_id = admin.create_user(owner, t1, "护理部本部写权", "nursing_dept")
    admin.grant_org_scope(owner, t1, nd_rw_id, "campus", campus_a, "write")
    nd_ro_id = admin.create_user(owner, t1, "护理部只读", "nursing_dept")
    dh_a_id = admin.create_user(owner, t1, "内科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dh_a_id, "department", dept_a, "write")
    dh_b_id = admin.create_user(owner, t1, "外科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dh_b_id, "department", dept_b, "write")
    hn_w1_id = admin.create_user(owner, t1, "心内护长", "head_nurse", [w1])
    hn_t2_id = admin.create_user(owner, t2, "他院护长", "head_nurse", [w_t2])

    s1, s2, s3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) VALUES "
        "(%s, %s, %s, 'S01', 'E101', '张甲'), "
        "(%s, %s, %s, 'S02', 'E102', '李乙'), "
        "(%s, %s, %s, 'S03', 'E103', '王丙')",
        (s1, t1, w1, s2, t1, w2, s3, t1, w3),
    )
    nurse1_id = admin.create_user(owner, t1, "张甲", "nurse", [w1], staff_id=s1)
    nurse2_id = admin.create_user(owner, t1, "李乙", "nurse", [w2], staff_id=s2)

    return {
        "t1": t1,
        "t2": t2,
        "campus_a": campus_a,
        "campus_b": campus_b,
        "dept_a": dept_a,
        "dept_b": dept_b,
        "w1": w1,
        "w2": w2,
        "w3": w3,
        "s1": s1,
        "s2": s2,
        "s3": s3,
        "nd_rw": Api(client, admin.issue_token(owner, nd_rw_id)),
        "nd_ro": Api(client, admin.issue_token(owner, nd_ro_id)),
        "dh_a": Api(client, admin.issue_token(owner, dh_a_id)),
        "dh_b": Api(client, admin.issue_token(owner, dh_b_id)),
        "hn_w1": Api(client, admin.issue_token(owner, hn_w1_id)),
        "hn_t2": Api(client, admin.issue_token(owner, hn_t2_id)),
        "nurse1": Api(client, admin.issue_token(owner, nurse1_id)),
        "nurse2": Api(client, admin.issue_token(owner, nurse2_id)),
    }


def test_t2_definitions_rotation_crud_and_role_scope_authz(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_tiered_org(owner, client)
    w1, w2, dept_a, dept_b, campus_a, campus_b = (
        env["w1"],
        env["w2"],
        env["dept_a"],
        env["dept_b"],
        env["campus_a"],
        env["campus_b"],
    )
    hn_w1: Api = env["hn_w1"]
    dh_a: Api = env["dh_a"]
    nd_rw: Api = env["nd_rw"]
    nd_ro: Api = env["nd_ro"]
    nurse1: Api = env["nurse1"]

    # 1. head_nurse creates standby in own ward w1 -> 201
    r = hn_w1.post(
        "/oncall/definitions",
        {
            "tier": "standby",
            "scope_level": "ward",
            "scope_id": str(w1),
            "name": "心内夜间备班",
            "description": "病区急诊加床备班",
            "group_name": "A组",
            "shift_code": "SB",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    )
    assert r.status_code == 201, r.text
    def_sb = r.json()
    assert def_sb["tier"] == "standby"
    assert def_sb["version"] == 1

    # head_nurse forbidden on sibling ward w2 standby, dept tier2, campus tier3
    assert_problem(
        hn_w1.post(
            "/oncall/definitions",
            {
                "tier": "standby",
                "scope_level": "ward",
                "scope_id": str(w2),
                "name": "外区备班",
                "shift_code": "SB",
            },
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        hn_w1.post(
            "/oncall/definitions",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(dept_a),
                "name": "越权二值",
                "shift_code": "OC2",
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        hn_w1.post(
            "/oncall/definitions",
            {
                "tier": "oncall_tier3",
                "scope_level": "campus",
                "scope_id": str(campus_a),
                "name": "越权三值",
                "shift_code": "OC3",
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # 2. dept_head_nurse manages own dept tier2, forbidden on other dept or campus tier3
    r2 = dh_a.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_a),
            "name": "内科大科二值",
            "shift_code": "OC2",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    )
    assert r2.status_code == 201, r2.text
    def_t2 = r2.json()

    assert_problem(
        dh_a.post(
            "/oncall/definitions",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(dept_b),
                "name": "外科二值",
                "shift_code": "OC2",
            },
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        dh_a.post(
            "/oncall/definitions",
            {
                "tier": "oncall_tier3",
                "scope_level": "campus",
                "scope_id": str(campus_a),
                "name": "大科越权三值",
                "shift_code": "OC3",
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # 3. nursing_dept with campus_a write manages campus_a tier3; read-only & other campus forbidden
    r3 = nd_rw.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier3",
            "scope_level": "campus",
            "scope_id": str(campus_a),
            "name": "本部总值三值",
            "shift_code": "OC3",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    )
    assert r3.status_code == 201, r3.text
    assert_problem(
        nd_ro.post(
            "/oncall/definitions",
            {
                "tier": "oncall_tier3",
                "scope_level": "campus",
                "scope_id": str(campus_a),
                "name": "只读越权三值",
                "shift_code": "OC3R",
            },
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        nd_rw.post(
            "/oncall/definitions",
            {
                "tier": "oncall_tier3",
                "scope_level": "campus",
                "scope_id": str(campus_b),
                "name": "异院区三值",
                "shift_code": "OC3B",
            },
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        nurse1.post(
            "/oncall/definitions",
            {
                "tier": "standby",
                "scope_level": "ward",
                "scope_id": str(w1),
                "name": "护士越权",
                "shift_code": "SB2",
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # 4. PATCH definition & PUT rotation order (valid members + out-of-scope member rejected)
    patch_r = dh_a.patch(
        f"/oncall/definitions/{def_t2['id']}",
        {"expected_version": 1, "description": "内科二值夜间听班", "group_name": "骨干组"},
    )
    assert patch_r.status_code == 200, patch_r.text
    assert patch_r.json()["version"] == 2
    assert patch_r.json()["group_name"] == "骨干组"

    # s3 belongs to w3 (dept_b) -> 422 VALIDATION_FAILED
    assert_problem(
        dh_a.put(
            f"/oncall/definitions/{def_t2['id']}/rotation",
            {
                "expected_version": 2,
                "members": [{"staff_id": str(env["s3"]), "sort_order": 0}],
            },
        ),
        422,
        "VALIDATION_FAILED",
    )

    rot_r = dh_a.put(
        f"/oncall/definitions/{def_t2['id']}/rotation",
        {
            "expected_version": 2,
            "members": [
                {"staff_id": str(env["s2"]), "sort_order": 0, "group_name": "骨干组"},
                {"staff_id": str(env["s1"]), "sort_order": 1, "group_name": "骨干组"},
            ],
        },
    )
    assert rot_r.status_code == 200, rot_r.text
    rot_body = rot_r.json()
    assert rot_body["version"] == 3
    assert [m["staff_id"] for m in rot_body["rotation_members"]] == [
        str(env["s2"]),
        str(env["s1"]),
    ]


def test_t2_tiered_schedule_generate_publish_pc_guard_bcc_and_standby_aggregation(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_tiered_org(owner, client)
    w1, dept_a, campus_a = env["w1"], env["dept_a"], env["campus_a"]
    dh_a: Api = env["dh_a"]
    nd_rw: Api = env["nd_rw"]
    hn_w1: Api = env["hn_w1"]
    nurse1: Api = env["nurse1"]
    nurse2: Api = env["nurse2"]

    # Create tier2 definition + rotation [s1, s2]
    def2 = dh_a.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_a),
            "name": "内科二值",
            "shift_code": "OC2",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()
    assert (
        dh_a.put(
            f"/oncall/definitions/{def2['id']}/rotation",
            {
                "expected_version": 1,
                "members": [
                    {"staff_id": str(env["s1"]), "sort_order": 0},
                    {"staff_id": str(env["s2"]), "sort_order": 1},
                ],
            },
        ).status_code
        == 200
    )

    # Generate 2-day draft schedule
    gen = dh_a.post(
        "/oncall/schedules/generate",
        {
            "definition_id": def2["id"],
            "date_from": "2026-12-14",
            "date_to": "2026-12-15",
        },
    )
    assert gen.status_code == 201, gen.text
    gen_body = gen.json()
    assert gen_body["generated_count"] == 2
    assert [e["staff_id"] for e in gen_body["entries"]] == [str(env["s1"]), str(env["s2"])]
    assert all(e["status"] == "draft" for e in gen_body["entries"])

    # Mobile channel publish blocked -> 403 PUBLISH_PC_ONLY
    mob_headers = dh_a.headers()
    mob_headers["X-Client-Channel"] = "h5"
    r_mob = client.post(
        "/api/v1/oncall/schedules/publish",
        json={
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_a),
            "date_from": "2026-12-14",
            "date_to": "2026-12-15",
        },
        headers=mob_headers,
    )
    assert_problem(r_mob, 403, "PUBLISH_PC_ONLY")

    # PC publish succeeds and dispatches BCC to bound nurses
    pub = dh_a.post(
        "/oncall/schedules/publish",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_a),
            "date_from": "2026-12-14",
            "date_to": "2026-12-15",
        },
    )
    assert pub.status_code == 200, pub.text
    pub_body = pub.json()
    assert pub_body["published_count"] == 2
    assert pub_body["published_version"] == 1
    assert pub_body["notification_summary"]["sent_count"] == 2

    # Both nurses received personal BCC with event_type='oncall_published'
    n1_notifs = nurse1.get("/notifications").json()
    n2_notifs = nurse2.get("/notifications").json()
    assert any(n["event_type"] == "oncall_published" for n in n1_notifs["items"])
    assert any(n["event_type"] == "oncall_published" for n in n2_notifs["items"])

    # Campus tier3 manual draft + publish
    def3 = nd_rw.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier3",
            "scope_level": "campus",
            "scope_id": str(campus_a),
            "name": "本部三值",
            "shift_code": "OC3",
            "default_segments": [{"start": "18:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()
    assert (
        nd_rw.put(
            f"/oncall/definitions/{def3['id']}/rotation",
            {
                "expected_version": def3["version"],
                "members": [{"staff_id": str(env["s1"]), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    r_entry = nd_rw.post(
        "/oncall/schedules",
        {
            "definition_id": def3["id"],
            "duty_date": "2026-12-14",
            "staff_id": str(env["s1"]),
        },
    )
    assert r_entry.status_code == 201, r_entry.text
    pub3 = nd_rw.post(
        "/oncall/schedules/publish",
        {
            "tier": "oncall_tier3",
            "scope_level": "campus",
            "scope_id": str(campus_a),
            "date_from": "2026-12-14",
            "date_to": "2026-12-14",
        },
    )
    assert pub3.status_code == 200, pub3.text
    assert pub3.json()["published_count"] == 1

    # Standby aggregation from ward published roster
    base = f"/wards/{w1}"
    for st in (
        A,
        OFF,
        {
            "code": "SB",
            "display_name": "备班",
            "color": "#0EA5E9",
            "state": "work",
            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
            "paid_minutes": 0,
            "tags": ["standby"],
            "counts_as_work_day": False,
            "counts_as_rest_day": False,
        },
    ):
        assert hn_w1.post(f"{base}/shift-types", st).status_code == 201
    p1 = hn_w1.post(
        f"{base}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()["id"]
    rv = hn_w1.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "assignments": [
                {
                    "assignment_id": f"p-s01-12{14 + i}",
                    "staff": "S01",
                    "date": f"2026-12-{14 + i}",
                    "shift_code": "A" if i % 2 == 0 else "休",
                    "slot": "primary",
                }
                for i in range(7)
            ]
            + [
                {
                    "assignment_id": "sb-s01-1214",
                    "staff": "S01",
                    "date": "2026-12-14",
                    "shift_code": "SB",
                    "slot": "standby",
                    "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                }
            ],
        },
    )
    assert rv.status_code == 201, rv.text
    appr = hn_w1.post(
        f"{base}/periods/{p1}/approvals/submit",
        {"expected_version": 1, "note": "提交备班周审批"},
    )
    assert appr.status_code == 201, appr.text
    appr_id = appr.json()["id"]
    dec = dh_a.post(
        f"{base}/periods/{p1}/approvals/{appr_id}/approve",
        {"expected_version": 1, "note": "同意发布"},
    )
    assert dec.status_code == 200, dec.text
    r_pub = hn_w1.post(f"{base}/periods/{p1}/publish", {"expected_version": 1})
    assert r_pub.status_code == 200, r_pub.text

    sb_list = hn_w1.get(
        f"/oncall/schedules?tier=standby&scope_level=ward&scope_id={w1}"
        "&date_from=2026-12-14&date_to=2026-12-14"
    )
    assert sb_list.status_code == 200, sb_list.text
    sb_items = sb_list.json()
    assert len(sb_items) == 1
    assert sb_items[0]["source_kind"] == "ward_roster_assignment"
    assert sb_items[0]["source_assignment_id"] == "sb-s01-1214"
    assert sb_items[0]["shift_code"] == "SB"
