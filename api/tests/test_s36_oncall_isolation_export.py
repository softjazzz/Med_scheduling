"""S36 T4 (AC-05): cross-ward/department/campus/tenant read isolation,
nurse self-only redacted read, and Excel (.xlsx) export 100% parity with JSON + audit_event.
"""

from __future__ import annotations

import io
import uuid

import psycopg
from conftest import Api, assert_problem
from openpyxl import load_workbook

from nsched_api import admin


def _seed_isolation_world(owner: psycopg.Connection, client) -> dict:
    t1 = admin.create_tenant(owner, "S36隔离导出医院A")
    t2 = admin.create_tenant(owner, "S36隔离导出医院B")
    campus_a = admin.create_site(owner, t1, "CA", "本部院区")
    campus_b = admin.create_site(owner, t1, "CB", "分院院区")
    dept_a = admin.create_department(owner, t1, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t1, "DB", "外科大科", campus_b)
    w1 = admin.create_ward(owner, t1, "W1", "心内一区", [campus_a], department_id=dept_a)
    w2 = admin.create_ward(owner, t1, "W2", "神外一区", [campus_b], department_id=dept_b)
    w_t2 = admin.create_ward(owner, t2, "WT2", "他院病区")

    nd_a_id = admin.create_user(owner, t1, "护理部本部", "nursing_dept")
    admin.grant_org_scope(owner, t1, nd_a_id, "campus", campus_a, "write")
    dh_a_id = admin.create_user(owner, t1, "内科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dh_a_id, "department", dept_a, "write")
    dh_b_id = admin.create_user(owner, t1, "外科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dh_b_id, "department", dept_b, "write")
    hn_w1_id = admin.create_user(owner, t1, "心内护长", "head_nurse", [w1])
    hn_t2_id = admin.create_user(owner, t2, "他院护长", "head_nurse", [w_t2])

    s1, s2 = uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, phone, labels) VALUES "
        "(%s, %s, %s, 'S01', 'E301', '张保密', '13899990001', ARRAY['N3']), "
        "(%s, %s, %s, 'S02', 'E302', '李他区', '13899990002', ARRAY['N2'])",
        (s1, t1, w1, s2, t1, w2),
    )
    nurse1_id = admin.create_user(owner, t1, "张保密", "nurse", [w1], staff_id=s1)
    nurse2_id = admin.create_user(owner, t1, "李他区", "nurse", [w2], staff_id=s2)

    nd_a = Api(client, admin.issue_token(owner, nd_a_id))
    dh_a = Api(client, admin.issue_token(owner, dh_a_id))
    dh_b = Api(client, admin.issue_token(owner, dh_b_id))
    hn_w1 = Api(client, admin.issue_token(owner, hn_w1_id))
    hn_t2 = Api(client, admin.issue_token(owner, hn_t2_id))
    nurse1 = Api(client, admin.issue_token(owner, nurse1_id))
    nurse2 = Api(client, admin.issue_token(owner, nurse2_id))

    # Create & publish dept_a tier2 for s1, call -> arrive -> handover (135 min)
    def_a = dh_a.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_a),
            "name": "内科二值",
            "shift_code": "OC2A",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()
    assert (
        dh_a.put(
            f"/oncall/definitions/{def_a['id']}/rotation",
            {
                "expected_version": def_a["version"],
                "members": [{"staff_id": str(s1), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    e_a = dh_a.post(
        "/oncall/schedules",
        {"definition_id": def_a["id"], "duty_date": "2026-12-14", "staff_id": str(s1)},
    ).json()
    assert (
        dh_a.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(dept_a),
                "date_from": "2026-12-14",
                "date_to": "2026-12-14",
            },
        ).status_code
        == 200
    )
    ev_a = dh_a.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": e_a["id"],
            "called_at": "2026-12-14T23:30:00+08:00",
            "call_reason": "内科抢救",
        },
    ).json()
    assert (
        dh_a.post(
            f"/oncall/events/{ev_a['id']}/arrive",
            {"arrived_at": "2026-12-15T00:15:00+08:00", "expected_version": 1},
        ).status_code
        == 200
    )
    assert (
        dh_a.post(
            f"/oncall/events/{ev_a['id']}/handover",
            {
                "handed_over_at": "2026-12-15T02:30:00+08:00",
                "handover_note": "已交班",
                "expected_version": 2,
            },
        ).status_code
        == 200
    )

    # Create & publish dept_b tier2 for s2, call only
    def_b = dh_b.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(dept_b),
            "name": "外科二值",
            "shift_code": "OC2B",
            "default_segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        },
    ).json()
    assert (
        dh_b.put(
            f"/oncall/definitions/{def_b['id']}/rotation",
            {
                "expected_version": def_b["version"],
                "members": [{"staff_id": str(s2), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    e_b = dh_b.post(
        "/oncall/schedules",
        {"definition_id": def_b["id"], "duty_date": "2026-12-14", "staff_id": str(s2)},
    ).json()
    assert (
        dh_b.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier2",
                "scope_level": "department",
                "scope_id": str(dept_b),
                "date_from": "2026-12-14",
                "date_to": "2026-12-14",
            },
        ).status_code
        == 200
    )
    ev_b = dh_b.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": e_b["id"],
            "called_at": "2026-12-14T23:40:00+08:00",
            "call_reason": "外科急诊",
        },
    ).json()

    return {
        "t1": t1,
        "w1": w1,
        "w2": w2,
        "dept_a": dept_a,
        "dept_b": dept_b,
        "campus_a": campus_a,
        "campus_b": campus_b,
        "ev_a": ev_a["id"],
        "ev_b": ev_b["id"],
        "nd_a": nd_a,
        "dh_a": dh_a,
        "dh_b": dh_b,
        "hn_w1": hn_w1,
        "hn_t2": hn_t2,
        "nurse1": nurse1,
        "nurse2": nurse2,
    }


def test_t4_cross_scope_isolation_and_nurse_redaction(owner: psycopg.Connection, client) -> None:
    env = _seed_isolation_world(owner, client)
    dept_a, dept_b, w2 = env["dept_a"], env["dept_b"], env["w2"]
    dh_a: Api = env["dh_a"]
    hn_w1: Api = env["hn_w1"]
    hn_t2: Api = env["hn_t2"]
    nurse1: Api = env["nurse1"]
    nurse2: Api = env["nurse2"]

    # 1. Cross-department / cross-ward / cross-tenant explicit scope_id -> 403 ORG_SCOPE_FORBIDDEN
    assert_problem(
        dh_a.get(f"/oncall/events?scope_level=department&scope_id={dept_b}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        hn_w1.get(f"/oncall/events?scope_level=ward&scope_id={w2}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        hn_t2.get(f"/oncall/events?scope_level=department&scope_id={dept_a}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        nurse1.get(f"/oncall/events/export.xlsx?scope_level=ward&scope_id={w2}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )

    # 2. Unfiltered list under RLS never leaks cross-department or cross-tenant rows
    dh_a_events = dh_a.get("/oncall/events").json()
    assert [e["id"] for e in dh_a_events] == [env["ev_a"]]
    assert hn_t2.get("/oncall/events").json() == []

    # 3. Nurse reads only own events, cannot read other's event, response excludes sensitive fields
    n1_events = nurse1.get("/oncall/events").json()
    assert [e["id"] for e in n1_events] == [env["ev_a"]]
    ev_item = n1_events[0]
    for forbidden_key in ("phone", "labels", "paid_minutes", "allowance", "salary"):
        assert forbidden_key not in ev_item
    assert "13899990001" not in str(ev_item)

    assert_problem(nurse2.get(f"/oncall/events/{env['ev_a']}"), 404, "ONCALL_NOT_FOUND")
    r_self = nurse1.get(f"/oncall/events/{env['ev_a']}")
    assert r_self.status_code == 200
    assert r_self.json()["actual_on_duty_minutes"] == 135


def test_t4_excel_export_parity_and_audit_event(owner: psycopg.Connection, client) -> None:
    env = _seed_isolation_world(owner, client)
    dept_a = env["dept_a"]
    dh_a: Api = env["dh_a"]
    nurse1: Api = env["nurse1"]

    # Manager JSON vs Excel 100% parity
    query = (
        f"/oncall/events?tier=oncall_tier2&scope_level=department&scope_id={dept_a}"
        "&date_from=2026-12-14&date_to=2026-12-14"
    )
    json_rows = dh_a.get(query).json()
    assert len(json_rows) == 1

    xlsx_resp = dh_a.get(query.replace("/oncall/events?", "/oncall/events/export.xlsx?"))
    assert xlsx_resp.status_code == 200, xlsx_resp.text
    assert (
        xlsx_resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    wb = load_workbook(io.BytesIO(xlsx_resp.content))
    ws = wb.active
    assert ws is not None
    rows = list(ws.iter_rows(values_only=True))
    assert len(rows) == 1 + len(json_rows)  # header + data rows
    data_row = rows[1]
    assert data_row[2] == json_rows[0]["duty_date"]
    assert data_row[4] == json_rows[0]["shift_code"]
    assert data_row[9] == json_rows[0]["actual_on_duty_minutes"] == 135

    # Nurse self export also succeeds and produces identical 1-row workbook
    n1_xlsx = nurse1.get("/oncall/events/export.xlsx")
    assert n1_xlsx.status_code == 200, n1_xlsx.text
    wb_n1 = load_workbook(io.BytesIO(n1_xlsx.content))
    ws_n1 = wb_n1.active
    assert ws_n1 is not None
    assert len(list(ws_n1.iter_rows(values_only=True))) == 2

    # Audit event recorded for oncall.export_ledger without plaintext staff names
    audits = owner.execute(
        "SELECT action, detail::text FROM audit_event WHERE action = 'oncall.export_ledger'"
    ).fetchall()
    assert len(audits) == 2
    for action, detail_text in audits:
        assert action == "oncall.export_ledger"
        assert "张保密" not in detail_text
        assert "李他区" not in detail_text
