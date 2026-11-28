"""S35 T2 & T3: nurse self-binding, 5-wish cap, Thursday Asia/Shanghai lock, and leave coverage."""

from __future__ import annotations

import datetime as dt
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin


def _seed_pref_ward(owner: psycopg.Connection, client) -> dict:
    t = admin.create_tenant(owner, "S35意愿防撞医院")
    w1 = admin.create_ward(owner, t, "W1", "心内科一区")
    w2 = admin.create_ward(owner, t, "W2", "心内科二区")

    head_id = admin.create_user(owner, t, "护士长", "head_nurse", [w1])
    nurse1_id = admin.create_user(owner, t, "护士一", "nurse", [w1], trusted_employee_no="E001")
    nurse2_id = admin.create_user(owner, t, "护士二", "nurse", [w1], trusted_employee_no="E002")

    head_api = Api(client, admin.issue_token(owner, head_id))
    nurse1_api = Api(client, admin.issue_token(owner, nurse1_id))
    nurse2_api = Api(client, admin.issue_token(owner, nurse2_id))

    base = f"/wards/{w1}"
    for s in (A, N, OFF):
        assert head_api.post(f"{base}/shift-types", s).status_code == 201

    staff_ids: dict[str, str] = {}
    for code, emp, name, labels, mentor in (
        ("S01", "E001", "张一", ["N3"], True),
        ("S02", "E002", "李二", ["N3"], True),
        ("S03", "E003", "王三", ["N2"], False),
        ("S04", "E004", "赵四", ["N2"], False),
        ("S05", "E005", "实习生甲", ["intern"], False),
    ):
        r = head_api.post(
            f"{base}/staff",
            {
                "code": code,
                "employee_no": emp,
                "name": name,
                "labels": labels,
                "pools": ["rotating"],
                "mentor_qualified": mentor,
            },
        )
        assert r.status_code == 201, r.text
        staff_ids[code] = r.json()["id"]

    # Create a future period with explicit future deadline so tests are deterministic
    future_deadline = (dt.datetime.now(dt.UTC) + dt.timedelta(days=7)).isoformat()
    r_p = head_api.post(
        f"{base}/periods",
        {
            "start_date": "2026-12-07",
            "end_date": "2026-12-13",
            "preference_deadline_at": future_deadline,
        },
    )
    assert r_p.status_code == 201, r_p.text
    period = r_p.json()

    return {
        "tenant_id": t,
        "ward_id": w1,
        "other_ward_id": w2,
        "base": base,
        "head_api": head_api,
        "nurse1_api": nurse1_api,
        "nurse2_api": nurse2_api,
        "staff_ids": staff_ids,
        "period": period,
        "period_id": period["id"],
    }


def test_t2_nurse_bind_staff_self_wish_quota_and_thursday_deadline_lock(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_pref_ward(owner, client)
    base = env["base"]
    pid = env["period_id"]
    head_api: Api = env["head_api"]
    nurse1_api: Api = env["nurse1_api"]
    nurse2_api: Api = env["nurse2_api"]
    s1 = env["staff_ids"]["S01"]
    s2 = env["staff_ids"]["S02"]

    # 1. Unbound nurse cannot submit wish -> 403 STAFF_BINDING_REQUIRED
    r_unb = nurse1_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "kind": "wish",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    assert_problem(r_unb, 403, "STAFF_BINDING_REQUIRED")

    # 2. Bind-staff: out-of-scope ward -> 403 WARD_FORBIDDEN
    r_bad_ward = nurse1_api.post(
        "/me/bind-staff",
        {"ward_id": str(env["other_ward_id"]), "employee_no": "E001", "name": "张一"},
    )
    assert_problem(r_bad_ward, 403, "WARD_FORBIDDEN")

    # 3. Bind-staff: mismatch -> 422 STAFF_IDENTITY_MISMATCH
    r_mismatch = nurse1_api.post(
        "/me/bind-staff",
        {"ward_id": str(env["ward_id"]), "employee_no": "E001", "name": "名字错"},
    )
    assert_problem(r_mismatch, 422, "STAFF_IDENTITY_MISMATCH")

    # 4. Bind-staff: nurse1 -> S01 succeeds; cross-identity bind by nurse2 -> 403;
    #    duplicate bind by same-emp account -> 409 STAFF_ALREADY_BOUND
    r_ok = nurse1_api.post(
        "/me/bind-staff",
        {"ward_id": str(env["ward_id"]), "employee_no": "E001", "name": "张一"},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["staff_id"] == s1

    r_hijack_staff = nurse2_api.post(
        "/me/bind-staff",
        {"ward_id": str(env["ward_id"]), "employee_no": "E001", "name": "张一"},
    )
    assert_problem(r_hijack_staff, 403, "STAFF_BINDING_UNVERIFIED")

    dup_uid = admin.create_user(
        owner, env["tenant_id"], "重复账号", "nurse", [env["ward_id"]], trusted_employee_no="E001"
    )
    dup_api = Api(client, admin.issue_token(owner, dup_uid))
    r_dup_staff = dup_api.post(
        "/me/bind-staff",
        {"ward_id": str(env["ward_id"]), "employee_no": "E001", "name": "张一"},
    )
    assert_problem(r_dup_staff, 409, "STAFF_ALREADY_BOUND")

    # Re-binding already-bound nurse1 -> 409 STAFF_ALREADY_BOUND
    r_rebind = nurse1_api.post(
        "/me/bind-staff",
        {"ward_id": str(env["ward_id"]), "employee_no": "E002", "name": "李二"},
    )
    assert_problem(r_rebind, 409, "STAFF_ALREADY_BOUND")

    # Non-nurse (head_nurse) calling bind-staff -> 409 STAFF_ALREADY_BOUND
    r_head_bind = head_api.post(
        "/me/bind-staff",
        {"ward_id": str(env["ward_id"]), "employee_no": "E002", "name": "李二"},
    )
    assert_problem(r_head_bind, 409, "STAFF_ALREADY_BOUND")

    # Bind nurse2 -> S02
    assert (
        nurse2_api.post(
            "/me/bind-staff",
            {"ward_id": str(env["ward_id"]), "employee_no": "E002", "name": "李二"},
        ).status_code
        == 200
    )

    # 5. Nurse cannot submit for another staff or submit leave -> 403 FORBIDDEN
    r_other = nurse1_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "staff_id": s2,
            "kind": "wish",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    assert_problem(r_other, 403, "FORBIDDEN")

    r_leave = nurse1_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "kind": "leave",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
        },
    )
    assert_problem(r_leave, 403, "FORBIDDEN")

    # 6. Nurse submits 5 wishes (staff_id auto-injected); 6th -> 422 PREFERENCE_LIMIT_EXCEEDED
    created_ids: list[tuple[str, int]] = []
    idem_key = str(uuid.uuid4())
    for day_idx in range(5):
        day = (dt.date(2026, 12, 7) + dt.timedelta(days=day_idx)).isoformat()
        k = idem_key if day_idx == 0 else "auto"
        resp = nurse1_api.post(
            f"{base}/periods/{pid}/requests",
            {
                "kind": "wish",
                "start_date": day,
                "end_date": day,
                "wish_mode": "prefer",
                "wish_target": "rest",
            },
            key=k,
        )
        assert resp.status_code == 201, resp.text
        created_ids.append((resp.json()["id"], resp.json()["version"]))

    # Idempotent replay of 1st wish returns 201 with same id and does not count twice
    replay = nurse1_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "kind": "wish",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
        key=idem_key,
    )
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == created_ids[0][0]

    # 6th wish -> 422 PREFERENCE_LIMIT_EXCEEDED
    r_sixth = nurse1_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "kind": "wish",
            "start_date": "2026-12-12",
            "end_date": "2026-12-12",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    assert_problem(r_sixth, 422, "PREFERENCE_LIMIT_EXCEEDED")

    # Nurse2 cannot withdraw nurse1's wish -> 403 FORBIDDEN
    r_other_wd = nurse2_api.post(
        f"{base}/periods/{pid}/requests/{created_ids[0][0]}/withdraw",
        {"expected_version": created_ids[0][1]},
    )
    assert_problem(r_other_wd, 403, "FORBIDDEN")

    # Withdraw 1st wish releases quota -> 6th now succeeds
    r_wd = nurse1_api.post(
        f"{base}/periods/{pid}/requests/{created_ids[0][0]}/withdraw",
        {"expected_version": created_ids[0][1]},
    )
    assert r_wd.status_code == 200, r_wd.text
    assert r_wd.json()["withdrawn"] is True

    r_now_ok = nurse1_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "kind": "wish",
            "start_date": "2026-12-12",
            "end_date": "2026-12-12",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    assert r_now_ok.status_code == 201, r_now_ok.text
    new_req_id = r_now_ok.json()["id"]
    new_req_ver = r_now_ok.json()["version"]

    # 7. Thursday deadline passed: patch period preference_deadline_at to past
    past_deadline = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)).isoformat()
    r_patch = head_api.patch(
        f"{base}/periods/{pid}",
        {"expected_version": env["period"]["version"], "preference_deadline_at": past_deadline},
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["preference_locked"] is True

    # Nurse submit & withdraw after deadline -> 409 PREFERENCE_DEADLINE_PASSED
    r_late = nurse2_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "kind": "wish",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    body_late = assert_problem(r_late, 409, "PREFERENCE_DEADLINE_PASSED")
    assert "deadline_at" in body_late

    r_late_wd = nurse1_api.post(
        f"{base}/periods/{pid}/requests/{new_req_id}/withdraw",
        {"expected_version": new_req_ver},
    )
    assert_problem(r_late_wd, 409, "PREFERENCE_DEADLINE_PASSED")

    # Head nurse proxy entry is NOT blocked by nurse Thursday lock
    r_head_wish = head_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "staff_id": s2,
            "kind": "wish",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    assert r_head_wish.status_code == 201, r_head_wish.text


def test_t2_concurrent_wish_submission_never_exceeds_five(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_pref_ward(owner, client)
    base = env["base"]
    pid = env["period_id"]
    nurse1_api: Api = env["nurse1_api"]

    assert (
        nurse1_api.post(
            "/me/bind-staff",
            {"ward_id": str(env["ward_id"]), "employee_no": "E001", "name": "张一"},
        ).status_code
        == 200
    )

    # Pre-submit 4 wishes
    for i in range(4):
        day = (dt.date(2026, 12, 7) + dt.timedelta(days=i)).isoformat()
        r = nurse1_api.post(
            f"{base}/periods/{pid}/requests",
            {
                "kind": "wish",
                "start_date": day,
                "end_date": day,
                "wish_mode": "prefer",
                "wish_target": "rest",
            },
        )
        assert r.status_code == 201, r.text

    # 4 concurrent requests competing for the 5th slot
    def _submit(day_str: str) -> tuple[int, str | None]:
        resp = nurse1_api.post(
            f"{base}/periods/{pid}/requests",
            {
                "kind": "wish",
                "start_date": day_str,
                "end_date": day_str,
                "wish_mode": "prefer",
                "wish_target": "rest",
            },
        )
        return resp.status_code, resp.json().get("code")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_submit, ["2026-12-11", "2026-12-12", "2026-12-13", "2026-12-11"]))

    ok_count = sum(1 for s, _ in results if s == 201)
    exceeded_count = sum(1 for s, c in results if s == 422 and c == "PREFERENCE_LIMIT_EXCEEDED")
    assert ok_count == 1, results
    assert exceeded_count == 3, results

    listed = nurse1_api.get(f"{base}/periods/{pid}/requests").json()
    assert len(listed) == 5


def test_t3_leave_coverage_rules_conflicts_masking_and_leave_guard(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_pref_ward(owner, client)
    base = env["base"]
    pid = env["period_id"]
    head_api: Api = env["head_api"]
    nurse1_api: Api = env["nurse1_api"]
    s1 = env["staff_ids"]["S01"]  # N3, mentor=True
    s2 = env["staff_ids"]["S02"]  # N3, mentor=True
    s3 = env["staff_ids"]["S03"]  # N2, mentor=False
    # S04 is N2, mentor=False; S05 is intern (excluded by NON_COVERAGE_LABELS -> 4 eligible total)

    # 1. Nurse cannot create leave coverage rule -> 403 ROLE_FORBIDDEN
    r_forbid = nurse1_api.post(
        f"{base}/leave-coverage-rules",
        {
            "rule_kind": "embargo",
            "name": "越权禁休",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
        },
    )
    assert_problem(r_forbid, 403, "ROLE_FORBIDDEN")

    # 2. Head nurse creates embargo rule (Dec 7) and min_on_duty rule (Dec 8..10)
    r_emb = head_api.post(
        f"{base}/leave-coverage-rules",
        {
            "rule_kind": "embargo",
            "name": "院庆禁休期",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
        },
    )
    assert r_emb.status_code == 201, r_emb.text
    emb_rule = r_emb.json()

    r_min = head_api.post(
        f"{base}/leave-coverage-rules",
        {
            "rule_kind": "min_on_duty",
            "name": "核心班底线",
            "start_date": "2026-12-08",
            "end_date": "2026-12-10",
            "min_total_on_duty": 3,
            "min_senior_n3": 1,
            "min_mentor_count": 1,
        },
    )
    assert r_min.status_code == 201, r_min.text

    # 3. Record pregnancy restriction for S01 to verify zero leakage in leave-conflicts
    owner.execute(
        """
        INSERT INTO staff_pregnancy_lactation
            (id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, recorded_by)
        VALUES (%s, %s, %s, %s, 'pregnancy', '2026-12-01', '2027-03-01',
                (SELECT id FROM app_user WHERE tenant_id = %s AND role = 'head_nurse' LIMIT 1))
        """,
        (uuid.uuid4(), env["tenant_id"], env["ward_id"], uuid.UUID(s1), env["tenant_id"]),
    )

    # 4. Submit leave on Dec 7 -> 422 LEAVE_EMBARGO_BLOCKED
    r_emb_block = head_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "staff_id": s3,
            "kind": "leave",
            "start_date": "2026-12-07",
            "end_date": "2026-12-08",
        },
    )
    body_emb = assert_problem(r_emb_block, 422, "LEAVE_EMBARGO_BLOCKED")
    assert "2026-12-07" in body_emb["conflict_dates"]

    # 5. Valid leave for S01 on Dec 8 (4 eligible -> 3 remaining, 1 N3, 1 mentor) -> 201
    r_ok1 = head_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "staff_id": s1,
            "kind": "leave",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
        },
    )
    assert r_ok1.status_code == 201, r_ok1.text

    # 6. Check leave-conflicts for head_nurse vs nurse (masking & dedup)
    r_conf_head = head_api.get(
        f"{base}/periods/{pid}/leave-conflicts",
        params={"start_date": "2026-12-07", "end_date": "2026-12-08", "staff_id": s2},
    )
    assert r_conf_head.status_code == 200, r_conf_head.text
    conf_text = r_conf_head.text
    assert "pregnancy" not in conf_text and "孕" not in conf_text
    days_head = {d["date"]: d for d in r_conf_head.json()["days"]}
    assert days_head["2026-12-07"]["would_breach_baseline"] is True
    assert days_head["2026-12-08"]["total_active_staff"] == 4  # intern S05 excluded
    assert days_head["2026-12-08"]["existing_leave_count"] == 1
    assert len(days_head["2026-12-08"]["existing_leaves"]) == 1
    assert days_head["2026-12-08"]["existing_leaves"][0]["staff_code"] == "S01"
    assert days_head["2026-12-08"]["projected_remaining_on_duty"] == 2
    assert days_head["2026-12-08"]["projected_remaining_n3"] == 0
    assert days_head["2026-12-08"]["projected_remaining_mentors"] == 0
    assert days_head["2026-12-08"]["would_breach_baseline"] is True

    # Candidate S01 already on leave on Dec 8 -> deduplicated, projected_remaining stays 3
    r_conf_dedup = head_api.get(
        f"{base}/periods/{pid}/leave-conflicts",
        params={"start_date": "2026-12-08", "end_date": "2026-12-08", "staff_id": s1},
    )
    assert r_conf_dedup.status_code == 200
    assert r_conf_dedup.json()["days"][0]["projected_remaining_on_duty"] == 3
    assert r_conf_dedup.json()["days"][0]["would_breach_baseline"] is False

    # Nurse sees aggregate count only, existing_leaves MUST be empty,
    # and unpublished draft scheduled_work_count MUST NOT leak to nurse (P2-2)
    r_draft = head_api.post(
        f"{base}/periods/{pid}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["A", "A", "A", "A", "A", "休", "休"],
                "S02": ["A", "A", "A", "A", "A", "休", "休"],
                "S03": ["A", "A", "A", "A", "A", "休", "休"],
                "S04": ["A", "A", "A", "A", "A", "休", "休"],
                "S05": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_draft.status_code == 201, r_draft.text
    r_conf_head_draft = head_api.get(
        f"{base}/periods/{pid}/leave-conflicts",
        params={"start_date": "2026-12-08", "end_date": "2026-12-08"},
    )
    assert r_conf_head_draft.status_code == 200
    assert r_conf_head_draft.json()["days"][0]["scheduled_work_count"] == 4

    r_conf_nurse = nurse1_api.get(
        f"{base}/periods/{pid}/leave-conflicts",
        params={"start_date": "2026-12-08", "end_date": "2026-12-08"},
    )
    assert r_conf_nurse.status_code == 200, r_conf_nurse.text
    nurse_day = r_conf_nurse.json()["days"][0]
    assert nurse_day["existing_leave_count"] == 1
    assert nurse_day["existing_leaves"] == []
    assert nurse_day["scheduled_work_count"] == 0
    assert "张一" not in r_conf_nurse.text and "pregnancy" not in r_conf_nurse.text

    # 7. 2nd leave on Dec 8 for S02 breaches min_on_duty -> 422 LEAVE_MIN_ON_DUTY_BREACHED
    r_min_block = head_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "staff_id": s2,
            "kind": "leave",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
        },
    )
    body_min = assert_problem(r_min_block, 422, "LEAVE_MIN_ON_DUTY_BREACHED")
    assert "2026-12-08" in body_min["conflict_dates"]
    assert "required" in body_min and "remaining" in body_min

    # 8. Deactivating embargo rule via PATCH allows Dec 7 leave
    r_patch_rule = head_api.patch(
        f"{base}/leave-coverage-rules/{emb_rule['id']}",
        {"expected_version": emb_rule["version"], "active": False},
    )
    assert r_patch_rule.status_code == 200, r_patch_rule.text
    assert r_patch_rule.json()["active"] is False

    r_ok_dec7 = head_api.post(
        f"{base}/periods/{pid}/requests",
        {
            "staff_id": s3,
            "kind": "leave",
            "start_date": "2026-12-07",
            "end_date": "2026-12-07",
        },
    )
    assert r_ok_dec7.status_code == 201, r_ok_dec7.text
