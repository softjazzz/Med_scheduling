"""S35 T5: BCC notifications, RLS isolation, mobile H5 masked roster, and PC-only guard."""

from __future__ import annotations

import uuid

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin


def _seed_t5_ward(owner: psycopg.Connection, client) -> dict:
    t1 = admin.create_tenant(owner, "S35通知移动医院A")
    t2 = admin.create_tenant(owner, "S35通知移动医院B")
    w1 = admin.create_ward(owner, t1, "W1", "心内科一区")
    w2 = admin.create_ward(owner, t1, "W2", "心内科二区")
    w_t2 = admin.create_ward(owner, t2, "WT2", "他院心内")

    head_id = admin.create_user(owner, t1, "护士长", "head_nurse", [w1])
    nurse1_id = admin.create_user(owner, t1, "护士甲", "nurse", [w1])
    nurse2_id = admin.create_user(owner, t1, "护士乙", "nurse", [w1])
    head_t2_id = admin.create_user(owner, t2, "他院护士长", "head_nurse", [w_t2])

    head_api = Api(client, admin.issue_token(owner, head_id))
    nurse1_api = Api(client, admin.issue_token(owner, nurse1_id))
    nurse2_api = Api(client, admin.issue_token(owner, nurse2_id))
    head_t2_api = Api(client, admin.issue_token(owner, head_t2_id))

    base = f"/wards/{w1}"
    for s in (A, N, OFF):
        assert head_api.post(f"{base}/shift-types", s).status_code == 201

    staff_ids: dict[str, str] = {}
    for code, emp, name, labels, phone, title in (
        ("S01", "E501", "张甲", ["N3"], "13800001111", "主管护师"),
        ("S02", "E502", "李乙", ["N2"], "13800002222", "护师"),
        ("S03", "E503", "王丙未绑定", ["N1"], "13800003333", "护士"),
    ):
        r = head_api.post(
            f"{base}/staff",
            {
                "code": code,
                "employee_no": emp,
                "name": name,
                "labels": labels,
                "pools": ["rotating"],
                "phone": phone,
                "job_title": title,
            },
        )
        assert r.status_code == 201, r.text
        staff_ids[code] = r.json()["id"]

    # Staff in sibling ward w2 (for out-of-ward validation check)
    s_w2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'SW2', 'EW2', '外区护士')",
        (s_w2, t1, w2),
    )

    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s",
        (uuid.UUID(staff_ids["S01"]), nurse1_id),
    )
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s",
        (uuid.UUID(staff_ids["S02"]), nurse2_id),
    )

    # Mark S02 as pregnant to verify zero leakage in BCC notifications
    assert (
        head_api.post(
            f"{base}/staff/{staff_ids['S02']}/pregnancy-lactation",
            {"status_type": "pregnancy", "start_date": "2026-12-01", "end_date": "2027-03-01"},
        ).status_code
        == 201
    )

    p1 = head_api.post(
        f"{base}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13"},
    ).json()["id"]

    r_v1 = head_api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["A", "A", "休", "A", "A", "休", "休"],
                "S02": ["A", "休", "A", "休", "A", "休", "休"],
                "S03": ["N", "休", "A", "A", "休", "A", "休"],
            },
        },
    )
    assert r_v1.status_code == 201, r_v1.text

    return {
        "ward_id": w1,
        "base": base,
        "p1": p1,
        "staff_ids": staff_ids,
        "s_w2": str(s_w2),
        "head_api": head_api,
        "nurse1_api": nurse1_api,
        "nurse2_api": nurse2_api,
        "head_t2_api": head_t2_api,
    }


def test_t5_bcc_notifications_on_publish_approve_manual_and_strict_rls(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_t5_ward(owner, client)
    base = env["base"]
    p1 = env["p1"]
    s1, s2, s3 = env["staff_ids"]["S01"], env["staff_ids"]["S02"], env["staff_ids"]["S03"]
    head_api: Api = env["head_api"]
    nurse1_api: Api = env["nurse1_api"]
    nurse2_api: Api = env["nurse2_api"]
    head_t2_api: Api = env["head_t2_api"]

    # 1. Publish roster -> triggers per-recipient BCC notifications
    r_pub = head_api.post(f"{base}/periods/{p1}/publish", {"expected_version": 1, "version": 1})
    assert r_pub.status_code == 200, r_pub.text

    n1_inbox = nurse1_api.get("/notifications")
    assert n1_inbox.status_code == 200, n1_inbox.text
    assert n1_inbox.json()["unread_count"] == 1
    n1_items = n1_inbox.json()["items"]
    assert len(n1_items) == 1
    assert n1_items[0]["event_type"] == "roster_published"
    # Privacy masking: Nurse 1's notification MUST NOT contain Nurse 2's name/code or pregnancy
    n1_text = n1_inbox.text
    assert (
        "李乙" not in n1_text
        and "S02" not in n1_text
        and "pregnancy" not in n1_text
        and "孕" not in n1_text
    )

    # Head nurse cannot read or mark Nurse 1's notification read (strict recipient-only RLS -> 404)
    assert head_api.get("/notifications").json()["items"] == []
    r_head_read = head_api.post(f"/notifications/{n1_items[0]['id']}/read")
    assert_problem(r_head_read, 404, "NOTIFICATION_NOT_FOUND")

    # Nurse 2 cannot mark Nurse 1's notification read -> 404
    r_n2_read = nurse2_api.post(f"/notifications/{n1_items[0]['id']}/read")
    assert_problem(r_n2_read, 404, "NOTIFICATION_NOT_FOUND")

    # Cross-tenant head cannot read -> 404
    r_t2_read = head_t2_api.post(f"/notifications/{n1_items[0]['id']}/read")
    assert_problem(r_t2_read, 404, "NOTIFICATION_NOT_FOUND")

    # Nurse 1 marks own notification read (idempotent)
    r_read1 = nurse1_api.post(f"/notifications/{n1_items[0]['id']}/read")
    assert r_read1.status_code == 200 and r_read1.json()["read_at"] is not None
    r_read2 = nurse1_api.post(f"/notifications/{n1_items[0]['id']}/read")
    assert r_read2.status_code == 200
    assert nurse1_api.get("/notifications").json()["unread_count"] == 0

    # 2. Manual BCC send: out-of-ward staff -> 422 VALIDATION_FAILED
    r_bad_bcc = head_api.post(
        f"{base}/notifications/bcc",
        {
            "recipient_staff_ids": [s1, env["s_w2"]],
            "title": "越界测试",
            "body": "不应发出",
        },
    )
    assert_problem(r_bad_bcc, 422, "VALIDATION_FAILED")

    # Manual BCC to S01 (bound), S02 (bound), S03 (unbound) -> sent=2, skipped_unbound=1
    r_bcc = head_api.post(
        f"{base}/notifications/bcc",
        {
            "recipient_staff_ids": [s1, s2, s3],
            "title": "排班确认提醒",
            "body": "请核对本周排班",
        },
    )
    assert r_bcc.status_code == 201, r_bcc.text
    assert r_bcc.json() == {"sent_count": 2, "skipped_unbound_count": 1}

    assert nurse1_api.get("/notifications").json()["unread_count"] == 1
    r_read_all = nurse1_api.post("/notifications/read-all")
    assert r_read_all.status_code == 200 and r_read_all.json()["marked_count"] == 1
    assert nurse1_api.get("/notifications").json()["unread_count"] == 0

    # 3. Change request approval & open shift approval also trigger BCC notifications
    r_cr = nurse1_api.post(
        f"{base}/periods/{p1}/change-requests",
        {
            "request_type": "overtime_comp",
            "target_date": "2026-12-08",
            "payload": {"delta_minutes": 60, "comp_mode": "overtime"},
        },
    )
    assert r_cr.status_code == 201
    r_app = head_api.post(
        f"{base}/periods/{p1}/change-requests/{r_cr.json()['id']}/approve",
        {"expected_version": 1, "note": "批准"},
    )
    assert r_app.status_code == 200
    inbox_after_cr = nurse1_api.get("/notifications").json()
    assert inbox_after_cr["unread_count"] == 1
    assert inbox_after_cr["items"][0]["event_type"] == "change_request_approved"


def test_t5_mobile_h5_masked_roster_and_pc_only_publish_guard(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_t5_ward(owner, client)
    base = env["base"]
    p1 = env["p1"]
    head_api: Api = env["head_api"]
    nurse1_api: Api = env["nurse1_api"]

    # 1. Unpublished period: nurse sees published=False and empty lists
    r_unpub = nurse1_api.get(f"/mobile{base}/periods/{p1}/roster")
    assert r_unpub.status_code == 200, r_unpub.text
    assert r_unpub.json()["published"] is False
    assert r_unpub.json()["my_shifts"] == []
    assert r_unpub.json()["ward_roster"] == []

    # 2. Direct publish from mobile/h5/miniprogram channels MUST return 403 PUBLISH_PC_ONLY
    for ch in ("h5", "mobile", "miniprogram"):
        r_mob_pub = client.post(
            f"/api/v1{base}/periods/{p1}/publish",
            json={"expected_version": 1, "version": 1},
            headers=head_api.headers() | {"X-Client-Channel": ch},
        )
        assert_problem(r_mob_pub, 403, "PUBLISH_PC_ONLY")

    # 3. Publish on PC succeeds
    assert (
        head_api.post(
            f"{base}/periods/{p1}/publish", {"expected_version": 1, "version": 1}
        ).status_code
        == 200
    )

    # 4. Nurse mobile masked roster: strict whitelist (no labels/title/emp_no/phone/paid_minutes)
    r_mob_nurse = nurse1_api.get(f"/mobile{base}/periods/{p1}/roster")
    assert r_mob_nurse.status_code == 200, r_mob_nurse.text
    body = r_mob_nurse.json()
    assert body["published"] is True
    assert len(body["my_shifts"]) == 7
    assert len(body["ward_roster"]) == 21
    allowed_keys = {
        "staff_code",
        "staff_name",
        "date",
        "shift_code",
        "shift_name",
        "slot",
        "scheduled_minutes",
    }
    for entry in body["ward_roster"]:
        assert set(entry.keys()) == allowed_keys
    raw = r_mob_nurse.text
    for forbidden in (
        "paid_minutes",
        "labels",
        "job_title",
        "employee_no",
        "phone",
        "13800001111",
        "主管护师",
        "E501",
        "night_allowance",
        "hard_violations",
        "active_approval",
    ):
        assert forbidden not in raw, f"Forbidden field leaked in mobile nurse roster: {forbidden}"

    # 5. Head nurse mobile roster ALSO excludes paid_minutes / salary fields
    #    and prefers latest draft head version after publish (P2-1)
    r_v2 = head_api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 1,
            "unlock_reason": "移动端草稿预演",
            "cells": {
                "S01": ["休", "A", "休", "A", "A", "休", "休"],
                "S02": ["A", "休", "A", "休", "A", "休", "休"],
                "S03": ["N", "休", "A", "A", "休", "A", "休"],
            },
        },
    )
    assert r_v2.status_code == 201, r_v2.text
    r_mob_head = head_api.get(f"/mobile{base}/periods/{p1}/roster")
    assert r_mob_head.status_code == 200, r_mob_head.text
    assert r_mob_head.json()["version"] == 2
    assert r_mob_head.json()["published_version"] == 1
    assert r_mob_head.json()["can_publish_on_mobile"] is False
    assert "paid_minutes" not in r_mob_head.text
    assert "night_allowance" not in r_mob_head.text
