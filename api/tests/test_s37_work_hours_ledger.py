"""S37 T2 (AC-01, AC-02): three-caliber work-hours ledger, auto-recording hooks
(week publish, S35 overtime_comp, S36 oncall handover), template snapshot immutability,
winter/summer expansion, and dual-caliber (workload vs performance) reconciliation.
"""

from __future__ import annotations

import uuid

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from nsched_api import admin


def _hdr(token: str, *, idem: bool = False) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": "pc"}
    if idem:
        h["Idempotency-Key"] = str(uuid.uuid4())
    return h


def _setup_ward_env(owner: psycopg.Connection) -> dict[str, str]:
    t = admin.create_tenant(owner, "S37工时台账医院")
    campus = admin.create_site(owner, t, "C1", "本部院区")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    w = admin.create_ward(owner, t, "W1", "心内一区", [campus], department_id=dept)

    nd = admin.create_user(owner, t, "护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "campus", campus, "write")
    hn = admin.create_user(owner, t, "心内护长", "head_nurse", [w])

    s1 = uuid.uuid4()
    s2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) VALUES "
        "(%s, %s, %s, 'S01', 'E001', '张护士', ARRAY['N2']), "
        "(%s, %s, %s, 'S02', 'E002', '李护士', ARRAY['N1'])",
        (s1, t, w, s2, t, w),
    )
    n1 = admin.create_user(owner, t, "张护士", "nurse", [w], staff_id=s1)

    # Hospital template + shift types:
    # A: work day shift (480 min winter, 450 min summer 05-01..09-30, paid 480, perf_eligible=true)
    # T: training shift (work, 480 min, perf_eligible=false -> performance_minutes MUST be 0)
    # O: rest shift (state=rest -> 0/0)
    tmpl_a = uuid.uuid4()
    owner.execute(
        "INSERT INTO hospital_shift_template "
        "(id, tenant_id, code, display_name, state, segments, summer_segments, "
        "winter_summer_schedule, paid_minutes, is_night, night_allowance_eligible, "
        "overtime_eligible, perf_eligible, version, created_by, updated_by) "
        "VALUES (%s, %s, 'A', '白班', 'work', %s, %s, %s, 480, "
        "false, false, true, true, 1, %s, %s)",
        (
            tmpl_a,
            t,
            Jsonb([{"start": "08:00", "end": "16:00", "day_offset": 0}]),
            Jsonb([{"start": "08:00", "end": "15:30", "day_offset": 0}]),
            Jsonb({"enabled": True, "summer_start_mmdd": "05-01", "summer_end_mmdd": "09-30"}),
            nd,
            nd,
        ),
    )
    owner.execute(
        "INSERT INTO shift_type "
        "(id, tenant_id, ward_id, code, display_name, color, state, segments, summer_segments, "
        "winter_summer_schedule, paid_minutes, template_id, template_version, "
        "is_night, night_allowance_eligible, overtime_eligible, perf_eligible) VALUES "
        "(%s, %s, %s, 'A', '白班', '#1677ff', 'work', %s, %s, %s, 480, %s, 1, "
        "false, false, true, true), "
        "(%s, %s, %s, 'TR', '外出培训', '#faad14', 'work', %s, NULL, NULL, 480, NULL, NULL, "
        "false, false, false, false), "
        "(%s, %s, %s, 'O', '休息', '#d9d9d9', 'rest', '[]'::jsonb, NULL, NULL, 0, NULL, NULL, "
        "false, false, false, false)",
        (
            uuid.uuid4(),
            t,
            w,
            Jsonb([{"start": "08:00", "end": "16:00", "day_offset": 0}]),
            Jsonb([{"start": "08:00", "end": "15:30", "day_offset": 0}]),
            Jsonb({"enabled": True, "summer_start_mmdd": "05-01", "summer_end_mmdd": "09-30"}),
            tmpl_a,
            uuid.uuid4(),
            t,
            w,
            Jsonb([{"start": "08:00", "end": "16:00", "day_offset": 0}]),
            uuid.uuid4(),
            t,
            w,
        ),
    )
    owner.execute(
        "INSERT INTO rule_set_version (tenant_id, ward_id, version, rules, created_by) "
        "VALUES (%s, %s, 1, '[]', %s)",
        (t, w, hn),
    )
    owner.execute("UPDATE ward SET rule_set_version = 1 WHERE id = %s", (w,))

    return {
        "tenant": str(t),
        "campus": str(campus),
        "dept": str(dept),
        "ward": str(w),
        "s1": str(s1),
        "s2": str(s2),
        "tmpl_a": str(tmpl_a),
        "nd_token": admin.issue_token(owner, nd),
        "hn_token": admin.issue_token(owner, hn),
        "n1_token": admin.issue_token(owner, n1),
        "hn_id": str(hn),
        "nd_id": str(nd),
    }


def _create_and_publish_period(
    client: TestClient,
    hn_token: str,
    ward_id: str,
    start_date: str,
    end_date: str,
    cells: dict[str, list[str]],
) -> str:
    r = client.post(
        f"/api/v1/wards/{ward_id}/periods",
        json={"start_date": start_date, "end_date": end_date},
        headers=_hdr(hn_token, idem=True),
    )
    assert r.status_code == 201, r.text
    period_id = r.json()["id"]

    r_ver = client.post(
        f"/api/v1/wards/{ward_id}/periods/{period_id}/rosters",
        json={"cells": cells, "expected_version": 0},
        headers=_hdr(hn_token, idem=True),
    )
    assert r_ver.status_code == 201, r_ver.text
    ver = r_ver.json()["version"]

    r_pub = client.post(
        f"/api/v1/wards/{ward_id}/periods/{period_id}/publish",
        json={"version": ver, "expected_version": ver, "note": "周发布"},
        headers=_hdr(hn_token, idem=True),
    )
    assert r_pub.status_code == 200, r_pub.text
    return period_id


def test_week_publish_auto_records_snapshot_no_drift_and_winter_summer_reconcile(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _setup_ward_env(owner)
    ward_id = env["ward"]
    hn_token = env["hn_token"]

    # 1. Winter week (2026-11-02 .. 2026-11-08): S01 works A on Mon, TR on Tue, O on Wed..Sun
    period_winter = _create_and_publish_period(
        client,
        hn_token,
        ward_id,
        "2026-11-02",
        "2026-11-08",
        {
            "S01": ["A", "TR", "O", "O", "O", "O", "O"],
            "S02": ["O", "O", "O", "O", "O", "O", "O"],
        },
    )

    # Entries were auto-recorded on publish!
    r_entries = client.get(
        "/api/v1/hours-payroll/entries",
        params={"ward_id": ward_id, "month": "2026-11", "caliber": "plan", "staff_id": env["s1"]},
        headers=_hdr(hn_token),
    )
    assert r_entries.status_code == 200, r_entries.text
    entries = r_entries.json()["entries"]
    a_entry = next(e for e in entries if e["work_date"] == "2026-11-02")
    tr_entry = next(e for e in entries if e["work_date"] == "2026-11-03")
    o_entry = next(e for e in entries if e["work_date"] == "2026-11-04")

    assert a_entry["source_kind"] == "published_plan"
    assert a_entry["shift_template_id"] == env["tmpl_a"]
    assert a_entry["shift_template_version"] == 1
    assert a_entry["workload_minutes"] == 480
    assert a_entry["performance_minutes"] == 480

    # TR has perf_eligible=false -> workload=480, performance=0!
    assert tr_entry["workload_minutes"] == 480
    assert tr_entry["performance_minutes"] == 0
    assert tr_entry["perf_eligible"] is False

    # Rest day -> 0/0
    assert o_entry["workload_minutes"] == 0
    assert o_entry["performance_minutes"] == 0

    # 2. Mutate shift_type paid_minutes & segments -> re-sync MUST NOT drift recorded values!
    owner.execute(
        "UPDATE shift_type SET paid_minutes = 600, "
        "segments = %s::jsonb WHERE ward_id = %s AND code = 'A'",
        ('[{"start":"08:00","end":"18:00","day_offset":0}]', ward_id),
    )
    r_resync = client.post(
        "/api/v1/hours-payroll/entries/sync-published",
        json={"ward_id": ward_id, "period_id": period_winter},
        headers=_hdr(hn_token, idem=True),
    )
    assert r_resync.status_code == 200, r_resync.text
    assert r_resync.json()["created_count"] == 0

    r_entries_after = client.get(
        "/api/v1/hours-payroll/entries",
        params={"ward_id": ward_id, "month": "2026-11", "caliber": "plan", "staff_id": env["s1"]},
        headers=_hdr(hn_token),
    )
    a_after = next(e for e in r_entries_after.json()["entries"] if e["work_date"] == "2026-11-02")
    assert a_after["workload_minutes"] == 480
    assert a_after["performance_minutes"] == 480

    # 3. Dual-caliber reconcile separates workload (960) vs performance (480)
    r_rec = client.get(
        "/api/v1/hours-payroll/reconcile",
        params={"ward_id": ward_id, "month": "2026-11"},
        headers=_hdr(hn_token),
    )
    assert r_rec.status_code == 200, r_rec.text
    rec = r_rec.json()
    s1_rec = next(s for s in rec["staff"] if s["staff_id"] == env["s1"])
    assert s1_rec["plan"]["workload_minutes"] == 960
    assert s1_rec["plan"]["performance_minutes"] == 480
    assert s1_rec["diffs"]["workload_minus_performance_plan"] == 480

    # 4. Summer week (2026-07-06 .. 2026-07-12): summer_segments 08:00-15:30 -> 450 workload_minutes
    owner.execute(
        "UPDATE shift_type SET paid_minutes = 480, "
        "segments = %s::jsonb WHERE ward_id = %s AND code = 'A'",
        ('[{"start":"08:00","end":"16:00","day_offset":0}]', ward_id),
    )
    _create_and_publish_period(
        client,
        hn_token,
        ward_id,
        "2026-07-06",
        "2026-07-12",
        {
            "S01": ["A", "O", "O", "O", "O", "O", "O"],
            "S02": ["O", "O", "O", "O", "O", "O", "O"],
        },
    )
    r_sum = client.get(
        "/api/v1/hours-payroll/entries",
        params={"ward_id": ward_id, "month": "2026-07", "caliber": "plan", "staff_id": env["s1"]},
        headers=_hdr(hn_token),
    )
    sum_a = next(e for e in r_sum.json()["entries"] if e["work_date"] == "2026-07-06")
    assert sum_a["workload_minutes"] == 450
    assert sum_a["performance_minutes"] == 480


def test_overtime_comp_and_oncall_handover_and_supplement_hooks(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _setup_ward_env(owner)
    ward_id = env["ward"]
    hn_token = env["hn_token"]
    nd_token = env["nd_token"]
    n1_token = env["n1_token"]

    period_id = _create_and_publish_period(
        client,
        hn_token,
        ward_id,
        "2026-11-02",
        "2026-11-08",
        {
            "S01": ["A", "O", "O", "O", "O", "O", "O"],
            "S02": ["O", "O", "O", "O", "O", "O", "O"],
        },
    )

    # 1. S35 overtime_comp approval -> auto-records adjusted/approved_adjustment
    r_cr = client.post(
        f"/api/v1/wards/{ward_id}/periods/{period_id}/change-requests",
        json={
            "request_type": "overtime_comp",
            "target_date": "2026-11-03",
            "payload": {"delta_minutes": 180, "comp_mode": "overtime"},
            "note": "抢救加班3小时",
        },
        headers=_hdr(n1_token, idem=True),
    )
    assert r_cr.status_code == 201, r_cr.text
    cr_id = r_cr.json()["id"]
    cr_ver = r_cr.json()["version"]

    r_app = client.post(
        f"/api/v1/wards/{ward_id}/periods/{period_id}/change-requests/{cr_id}/approve",
        json={"expected_version": cr_ver, "note": "同意"},
        headers=_hdr(hn_token, idem=True),
    )
    assert r_app.status_code == 200, r_app.text

    r_adj = client.get(
        "/api/v1/hours-payroll/entries",
        params={"ward_id": ward_id, "month": "2026-11", "caliber": "adjusted"},
        headers=_hdr(hn_token),
    )
    assert r_adj.status_code == 200
    adj_list = r_adj.json()["entries"]
    assert len(adj_list) == 1
    assert adj_list[0]["source_kind"] == "approved_adjustment"
    assert adj_list[0]["source_entity_id"] == cr_id
    assert adj_list[0]["workload_minutes"] == 180
    assert adj_list[0]["performance_minutes"] == 180

    # 2. S36 oncall_event handover -> ONLY actual_on_duty_minutes (135 min, NOT 600 min!)
    #    Test nurse self-handover AND non-handed-over event (= 0)
    r_def = client.post(
        "/api/v1/oncall/definitions",
        json={
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": env["dept"],
            "name": "内科二值",
            "shift_code": "OC2",
            "default_segments": [{"start": "20:00", "end": "06:00", "day_offset": 0}],
        },
        headers=_hdr(nd_token, idem=True),
    )
    assert r_def.status_code == 201, r_def.text
    def_id = r_def.json()["id"]
    r_rot = client.put(
        f"/api/v1/oncall/definitions/{def_id}/rotation",
        json={
            "expected_version": r_def.json()["version"],
            "members": [{"staff_id": env["s1"], "sort_order": 0}],
        },
        headers=_hdr(nd_token, idem=True),
    )
    assert r_rot.status_code == 200, r_rot.text

    r_sch = client.post(
        "/api/v1/oncall/schedules",
        json={
            "definition_id": def_id,
            "duty_date": "2026-11-05",
            "staff_id": env["s1"],
            "shift_code": "OC2",
        },
        headers=_hdr(nd_token, idem=True),
    )
    assert r_sch.status_code in (200, 201), r_sch.text
    sched_id = r_sch.json()["id"]

    r_pub_oc = client.post(
        "/api/v1/oncall/schedules/publish",
        json={
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": env["dept"],
            "date_from": "2026-11-05",
            "date_to": "2026-11-05",
        },
        headers=_hdr(nd_token, idem=True),
    )
    assert r_pub_oc.status_code == 200, r_pub_oc.text

    from datetime import datetime as _dt

    from nsched_api.domain import oncall as oncall_domain

    # Call -> Arrive -> Handover by nurse herself (135 minutes out of 10-hour standby!)
    r_call = client.post(
        "/api/v1/oncall/events",
        json={
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": sched_id,
            "called_at": "2026-11-05T21:00:00+08:00",
            "call_reason": "急诊手术备班到岗",
        },
        headers=_hdr(nd_token, idem=True),
    )
    assert r_call.status_code == 201, r_call.text
    ev_id = r_call.json()["id"]
    ev_ver = r_call.json()["version"]

    orig_now = oncall_domain._now_shanghai
    try:
        oncall_domain._now_shanghai = lambda: _dt.fromisoformat("2026-11-05T21:15:00+08:00")
        r_arr = client.post(
            f"/api/v1/oncall/events/{ev_id}/arrive",
            json={"expected_version": ev_ver},
            headers=_hdr(n1_token, idem=True),
        )
        assert r_arr.status_code == 200, r_arr.text
        ev_ver = r_arr.json()["version"]

        # Before handover, actual oncall work_hour_entry must be 0
        r_pre = client.get(
            "/api/v1/hours-payroll/entries",
            params={"ward_id": ward_id, "month": "2026-11", "caliber": "actual"},
            headers=_hdr(hn_token),
        )
        assert r_pre.json()["entries"] == []

        # Nurse self handover -> 21:15 to 23:30 = 135 minutes
        oncall_domain._now_shanghai = lambda: _dt.fromisoformat("2026-11-05T23:30:00+08:00")
        r_ho = client.post(
            f"/api/v1/oncall/events/{ev_id}/handover",
            json={"expected_version": ev_ver},
            headers=_hdr(n1_token, idem=True),
        )
        assert r_ho.status_code == 200, r_ho.text
    finally:
        oncall_domain._now_shanghai = orig_now

    r_act = client.get(
        "/api/v1/hours-payroll/entries",
        params={"ward_id": ward_id, "month": "2026-11", "caliber": "actual"},
        headers=_hdr(hn_token),
    )
    act_entries = r_act.json()["entries"]
    assert len(act_entries) == 1
    assert act_entries[0]["source_kind"] == "oncall_actual"
    assert act_entries[0]["workload_minutes"] == 135
    assert act_entries[0]["performance_minutes"] == 135

    # Explicit sync-oncall replay is strictly idempotent
    r_sync_oc = client.post(
        "/api/v1/hours-payroll/entries/sync-oncall",
        json={"ward_id": ward_id, "month": "2026-11"},
        headers=_hdr(nd_token, idem=True),
    )
    assert r_sync_oc.status_code == 200
    assert r_sync_oc.json()["created_entries"] == 0
    assert r_sync_oc.json()["existing_entries"] == 1

    # 3. Controlled supplement & attendance entry
    r_sup = client.post(
        "/api/v1/hours-payroll/entries/supplement",
        json={
            "ward_id": ward_id,
            "staff_id": env["s1"],
            "work_date": "2026-11-06",
            "caliber": "actual",
            "source_kind": "actual_attendance",
            "source_entity_id": "att-20261106-s01",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "perf_eligible": True,
            "note": "门禁实绩导入",
        },
        headers=_hdr(hn_token, idem=True),
    )
    assert r_sup.status_code == 201, r_sup.text
    assert r_sup.json()["deduplicated"] is False

    # Same source_entity_id replay with new Idempotency-Key -> idempotent (200, deduplicated=true)
    r_sup_dup = client.post(
        "/api/v1/hours-payroll/entries/supplement",
        json={
            "ward_id": ward_id,
            "staff_id": env["s1"],
            "work_date": "2026-11-06",
            "caliber": "actual",
            "source_kind": "actual_attendance",
            "source_entity_id": "att-20261106-s01",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "perf_eligible": True,
            "note": "门禁实绩导入",
        },
        headers=_hdr(hn_token, idem=True),
    )
    assert r_sup_dup.status_code == 200
    assert r_sup_dup.json()["deduplicated"] is True

    # 4. Reconcile checks all 3 calibers together
    r_rec = client.get(
        "/api/v1/hours-payroll/reconcile",
        params={"ward_id": ward_id, "month": "2026-11"},
        headers=_hdr(hn_token),
    )
    assert r_rec.status_code == 200
    s1_rec = next(s for s in r_rec.json()["staff"] if s["staff_id"] == env["s1"])
    assert s1_rec["plan"]["workload_minutes"] == 480
    assert s1_rec["adjusted"]["workload_minutes"] == 180
    assert s1_rec["actual"]["workload_minutes"] == 135 + 480
