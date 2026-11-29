"""S36 T3 (AC-02, AC-03, AC-04): call -> arrive -> handover / cancel lifecycle,
cross-midnight attribution, actual_on_duty_minutes, idempotent arrive replay &
ONCALL_ALREADY_ARRIVED priority, active oncall & published primary shift conflicts,
and BCC notifications.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import psycopg
import pytest
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.domain import oncall as oncall_domain


def _seed_events_world(owner: psycopg.Connection, client) -> dict:
    t = admin.create_tenant(owner, "S36事件台账医院")
    campus_a = admin.create_site(owner, t, "CA", "本部院区")
    dept_a = admin.create_department(owner, t, "DA", "内科大科", campus_a)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus_a], department_id=dept_a)

    nd_rw_id = admin.create_user(owner, t, "护理部写权", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_rw_id, "campus", campus_a, "write")
    dh_a_id = admin.create_user(owner, t, "内科大科护长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_a_id, "department", dept_a, "write")
    hn_w1_id = admin.create_user(owner, t, "心内护长", "head_nurse", [w1])

    s1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S01', 'E201', '张甲')",
        (s1, t, w1),
    )
    nurse1_id = admin.create_user(owner, t, "张甲", "nurse", [w1], staff_id=s1)

    nd_rw = Api(client, admin.issue_token(owner, nd_rw_id))
    dh_a = Api(client, admin.issue_token(owner, dh_a_id))
    hn_w1 = Api(client, admin.issue_token(owner, hn_w1_id))
    nurse1 = Api(client, admin.issue_token(owner, nurse1_id))

    # Tier2 definition + draft & published schedule entries on 2026-12-14 (22:00-08:00)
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
                "expected_version": def2["version"],
                "members": [{"staff_id": str(s1), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    draft_entry = dh_a.post(
        "/oncall/schedules",
        {"definition_id": def2["id"], "duty_date": "2026-12-14", "staff_id": str(s1)},
    ).json()
    draft_unpub = dh_a.post(
        "/oncall/schedules",
        {"definition_id": def2["id"], "duty_date": "2026-12-16", "staff_id": str(s1)},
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

    # Tier3 definition + published entry on 2026-12-14 (18:00-08:00) for dual-oncall conflict test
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
                "members": [{"staff_id": str(s1), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    entry3 = nd_rw.post(
        "/oncall/schedules",
        {"definition_id": def3["id"], "duty_date": "2026-12-14", "staff_id": str(s1)},
    ).json()
    assert (
        nd_rw.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier3",
                "scope_level": "campus",
                "scope_id": str(campus_a),
                "date_from": "2026-12-14",
                "date_to": "2026-12-14",
            },
        ).status_code
        == 200
    )

    return {
        "w1": w1,
        "dept_a": dept_a,
        "campus_a": campus_a,
        "s1": s1,
        "nd_rw": nd_rw,
        "dh_a": dh_a,
        "hn_w1": hn_w1,
        "nurse1": nurse1,
        "entry2_pub": draft_entry["id"],
        "entry2_draft": draft_unpub["id"],
        "entry3_pub": entry3["id"],
    }


def test_t3_cross_midnight_lifecycle_idempotency_and_bcc(
    owner: psycopg.Connection, client, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _seed_events_world(owner, client)
    dh_a: Api = env["dh_a"]
    nurse1: Api = env["nurse1"]

    # 1. Unpublished draft cannot be called -> 409 ONCALL_SHIFT_NOT_PUBLISHED
    assert_problem(
        dh_a.post(
            "/oncall/events",
            {
                "source_kind": "tiered_oncall_schedule",
                "source_schedule_entry_id": env["entry2_draft"],
                "called_at": "2026-12-16T23:00:00+08:00",
                "call_reason": "测试未发布拦截",
            },
        ),
        409,
        "ONCALL_SHIFT_NOT_PUBLISHED",
    )

    # 2. Out-of-window call (08:00 is exclusive right endpoint of [22:00, 08:00)) -> 422
    assert_problem(
        dh_a.post(
            "/oncall/events",
            {
                "source_kind": "tiered_oncall_schedule",
                "source_schedule_entry_id": env["entry2_pub"],
                "called_at": "2026-12-15T08:00:00+08:00",
                "call_reason": "超窗呼叫",
            },
        ),
        422,
        "ONCALL_TIME_OUT_OF_SHIFT_WINDOW",
    )

    # 3. Cross-midnight core case: 23:30 call -> next-day 00:15 arrive -> 02:30 handover
    r_call = dh_a.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": env["entry2_pub"],
            "called_at": "2026-12-14T23:30:00+08:00",
            "call_reason": "急诊抢救增援",
        },
    )
    assert r_call.status_code == 201, r_call.text
    ev = r_call.json()
    ev_id = ev["id"]
    assert ev["duty_date"] == "2026-12-14"
    assert ev["status"] == "called"
    assert ev["actual_on_duty_minutes"] is None

    # Illegal transition called -> handed_over rejected
    assert_problem(
        nurse1.post(
            f"/oncall/events/{ev_id}/handover",
            {"handed_over_at": "2026-12-15T02:30:00+08:00", "expected_version": 1},
        ),
        409,
        "ONCALL_INVALID_STATE_TRANSITION",
    )

    # 4. Nurse arrives with idempotency key K1 -> 200 (server real-time clock at 00:15)
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-12-15T00:15:00+08:00")
    )
    k1 = f"arrive-{uuid.uuid4()}"
    arrive_body = {
        "arrival_note": "已到达心内抢救室",
        "expected_version": 1,
    }
    r_arr1 = nurse1.post(f"/oncall/events/{ev_id}/arrive", arrive_body, key=k1)
    assert r_arr1.status_code == 200, r_arr1.text
    arr1 = r_arr1.json()
    assert arr1["status"] == "arrived"
    assert arr1["version"] == 2
    assert arr1["duty_date"] == "2026-12-14"

    # Same key K1 + same body -> idempotent 200 replay, version unchanged
    r_arr_replay = nurse1.post(f"/oncall/events/{ev_id}/arrive", arrive_body, key=k1)
    assert r_arr_replay.status_code == 200
    assert r_arr_replay.headers.get("Idempotent-Replayed") == "true"
    assert r_arr_replay.json()["version"] == 2

    # Different key K2 with stale expected_version=1 -> ONCALL_ALREADY_ARRIVED
    assert_problem(
        nurse1.post(f"/oncall/events/{ev_id}/arrive", arrive_body, key=f"arrive-{uuid.uuid4()}"),
        409,
        "ONCALL_ALREADY_ARRIVED",
    )

    # Illegal transition arrived -> cancelled rejected
    assert_problem(
        dh_a.post(
            f"/oncall/events/{ev_id}/cancel",
            {"cancel_reason": "误操作", "expected_version": 2},
        ),
        409,
        "ONCALL_INVALID_STATE_TRANSITION",
    )

    # 5. Handover at 02:30 -> duty_date still 2026-12-14, actual_on_duty_minutes == 135 (not 600!)
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-12-15T02:30:00+08:00")
    )
    r_ho = nurse1.post(
        f"/oncall/events/{ev_id}/handover",
        {
            "handover_note": "抢救结束交接完毕",
            "expected_version": 2,
        },
    )
    assert r_ho.status_code == 200, r_ho.text
    ho = r_ho.json()
    assert ho["status"] == "handed_over"
    assert ho["duty_date"] == "2026-12-14"
    assert ho["actual_on_duty_minutes"] == 135
    assert ho["version"] == 3

    # BCC notifications include oncall_called and oncall_handed_over
    notifs = nurse1.get("/notifications").json()["items"]
    event_types = {n["event_type"] for n in notifs}
    assert {"oncall_called", "oncall_handed_over"} <= event_types

    # 6. Cancel flow: call -> cancel -> arrive rejected
    r_c2 = dh_a.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": env["entry2_pub"],
            "called_at": "2026-12-15T03:00:00+08:00",
            "call_reason": "二次呼叫",
        },
    )
    assert r_c2.status_code == 201, r_c2.text
    c2_id = r_c2.json()["id"]
    r_cancel = dh_a.post(
        f"/oncall/events/{c2_id}/cancel",
        {"cancel_reason": "现场已缓解", "expected_version": 1},
    )
    assert r_cancel.status_code == 200, r_cancel.text
    assert r_cancel.json()["status"] == "cancelled"
    assert_problem(
        nurse1.post(
            f"/oncall/events/{c2_id}/arrive",
            {"arrived_at": "2026-12-15T03:10:00+08:00", "expected_version": 2},
        ),
        409,
        "ONCALL_INVALID_STATE_TRANSITION",
    )


def test_t3_duty_conflicts_dual_oncall_and_published_primary_shift(
    owner: psycopg.Connection, client, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _seed_events_world(owner, client)
    w1 = env["w1"]
    dh_a: Api = env["dh_a"]
    nd_rw: Api = env["nd_rw"]
    hn_w1: Api = env["hn_w1"]
    nurse1: Api = env["nurse1"]

    # Scenario A: E1 arrived (tier2) -> calling E2 (tier3) blocked with ONCALL_DUTY_CONFLICT
    e1 = dh_a.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": env["entry2_pub"],
            "called_at": "2026-12-14T22:10:00+08:00",
            "call_reason": "二值呼叫",
        },
    ).json()
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-12-14T22:20:00+08:00")
    )
    assert (
        nurse1.post(
            f"/oncall/events/{e1['id']}/arrive",
            {"expected_version": 1},
        ).status_code
        == 200
    )

    r_conf1 = nd_rw.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": env["entry3_pub"],
            "called_at": "2026-12-14T22:30:00+08:00",
            "call_reason": "三值冲突呼叫",
        },
    )
    prob1 = assert_problem(r_conf1, 409, "ONCALL_DUTY_CONFLICT")
    assert prob1["conflict"]["conflict_kind"] == "active_oncall_event"
    assert prob1["conflict"]["conflict_event_id"] == e1["id"]

    # After E1 handover at 23:00, calling E2 at 23:10 succeeds!
    monkeypatch.setattr(
        oncall_domain, "_now_shanghai", lambda: datetime.fromisoformat("2026-12-14T23:00:00+08:00")
    )
    assert (
        nurse1.post(
            f"/oncall/events/{e1['id']}/handover",
            {"expected_version": 2},
        ).status_code
        == 200
    )
    r_ok = nd_rw.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": env["entry3_pub"],
            "called_at": "2026-12-14T23:10:00+08:00",
            "call_reason": "交接后新呼叫",
        },
    )
    assert r_ok.status_code == 201, r_ok.text

    # Scenario B: Published primary overnight shift (22:00-08:00) on 2026-12-17 conflicts at 02:00
    base = f"/wards/{w1}"
    night_shift = {
        **N,
        "code": "N22",
        "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
        "paid_minutes": 600,
    }
    for st in (A, night_shift, OFF):
        assert hn_w1.post(f"{base}/shift-types", st).status_code == 201
    p1 = hn_w1.post(
        f"{base}/periods", {"start_date": "2026-12-14", "end_date": "2026-12-20"}
    ).json()["id"]
    rv = hn_w1.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "cells": {"S01": ["休", "休", "休", "N22", "休", "A", "休"]},
        },
    )
    assert rv.status_code == 201, rv.text
    assert hn_w1.post(f"{base}/periods/{p1}/publish", {"expected_version": 1}).status_code == 200

    # Publish tier3 on 2026-12-18 (00:00-12:00) to test 02:00 (conflict) vs 08:00 (ok)
    def3_day = nd_rw.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier3",
            "scope_level": "campus",
            "scope_id": str(env["campus_a"]),
            "name": "本部日间三值",
            "shift_code": "OC3D",
            "default_segments": [{"start": "00:00", "end": "12:00", "day_offset": 0}],
        },
    ).json()
    assert (
        nd_rw.put(
            f"/oncall/definitions/{def3_day['id']}/rotation",
            {
                "expected_version": def3_day["version"],
                "members": [{"staff_id": str(env["s1"]), "sort_order": 0}],
            },
        ).status_code
        == 200
    )
    e_18 = nd_rw.post(
        "/oncall/schedules",
        {"definition_id": def3_day["id"], "duty_date": "2026-12-18", "staff_id": str(env["s1"])},
    ).json()
    assert (
        nd_rw.post(
            "/oncall/schedules/publish",
            {
                "tier": "oncall_tier3",
                "scope_level": "campus",
                "scope_id": str(env["campus_a"]),
                "date_from": "2026-12-18",
                "date_to": "2026-12-18",
            },
        ).status_code
        == 200
    )

    # 02:00 on 2026-12-18 falls inside 2026-12-17 N22 (22:00-08:00) -> 409 ONCALL_DUTY_CONFLICT
    r_conf2 = nd_rw.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": e_18["id"],
            "called_at": "2026-12-18T02:00:00+08:00",
            "call_reason": "夜班在岗期间误呼",
        },
    )
    prob2 = assert_problem(r_conf2, 409, "ONCALL_DUTY_CONFLICT")
    assert prob2["conflict"]["conflict_kind"] == "published_primary_shift"
    assert prob2["conflict"]["date"] == "2026-12-17"
    assert prob2["conflict"]["shift_code"] == "N22"

    # 08:00 on 2026-12-18 is right after N22 ends (half-open) -> allowed!
    r_ok2 = nd_rw.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": e_18["id"],
            "called_at": "2026-12-18T08:00:00+08:00",
            "call_reason": "交班后正常呼叫",
        },
    )
    assert r_ok2.status_code == 201, r_ok2.text
