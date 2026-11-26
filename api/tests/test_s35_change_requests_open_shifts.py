"""S35 T4: 5 change request types with version-drift/hard-rule/PC guards & 4-state open shifts."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin

STANDBY_SHIFT = {
    "code": "SB",
    "display_name": "听班",
    "color": "#64748b",
    "state": "work",
    "segments": [{"start": "18:00", "end": "22:00"}],
    "paid_minutes": 240,
    "tags": ["standby"],
    "counts_as_work_day": True,
    "counts_as_rest_day": False,
}


def _seed_t4_ward(owner: psycopg.Connection, client) -> dict:
    t = admin.create_tenant(owner, "S35申请开放班医院")
    dept = admin.create_department(owner, t, "D-T4", "内科大科")
    w1 = admin.create_ward(owner, t, "W1", "心内科一区", department_id=dept)

    head_id = admin.create_user(owner, t, "护士长", "head_nurse", [w1])
    spec_id = admin.create_user(owner, t, "排班专员", "scheduler_specialist")
    admin.grant_org_scope(owner, t, spec_id, "ward", w1, "write")
    nurse1_id = admin.create_user(owner, t, "护士一", "nurse", [w1])
    nurse2_id = admin.create_user(owner, t, "护士二", "nurse", [w1])
    nurse3_id = admin.create_user(owner, t, "孕期护士三", "nurse", [w1])

    head_api = Api(client, admin.issue_token(owner, head_id))
    spec_api = Api(client, admin.issue_token(owner, spec_id))
    nurse1_api = Api(client, admin.issue_token(owner, nurse1_id))
    nurse2_api = Api(client, admin.issue_token(owner, nurse2_id))
    nurse3_api = Api(client, admin.issue_token(owner, nurse3_id))

    base = f"/wards/{w1}"
    for s in (A, N, OFF, STANDBY_SHIFT):
        assert head_api.post(f"{base}/shift-types", s).status_code == 201

    staff_ids: dict[str, str] = {}
    for code, emp, name, labels in (
        ("S01", "E101", "张一", ["N3"]),
        ("S02", "E102", "李二", ["N2"]),
        ("S03", "E103", "王三", ["N2"]),
    ):
        r = head_api.post(
            f"{base}/staff",
            {
                "code": code,
                "employee_no": emp,
                "name": name,
                "labels": labels,
                "pools": ["rotating"],
            },
        )
        assert r.status_code == 201, r.text
        staff_ids[code] = r.json()["id"]

    # Bind nurses
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s", (uuid.UUID(staff_ids["S01"]), nurse1_id)
    )
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s", (uuid.UUID(staff_ids["S02"]), nurse2_id)
    )
    owner.execute(
        "UPDATE app_user SET staff_id = %s WHERE id = %s", (uuid.UUID(staff_ids["S03"]), nurse3_id)
    )

    # Mark S03 as pregnant (blocks night shift N)
    r_preg = head_api.post(
        f"{base}/staff/{staff_ids['S03']}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": "2026-12-01",
            "end_date": "2027-03-01",
        },
    )
    assert r_preg.status_code == 201, r_preg.text

    # Add a hard rule (T04: no consecutive night shifts, or T07 max consecutive work 5)
    assert (
        head_api.put(
            f"{base}/rule-set",
            {
                "expected_version": 0,
                "rules": [
                    {
                        "rule": {
                            "id": "max-consec-work-5",
                            "template": "T07",
                            "priority": "hard",
                            "business_label": "连续上班不超过5天",
                            "params": {"shifts": {"states": ["work"]}, "max_run": 5},
                        }
                    }
                ],
            },
        ).status_code
        == 201
    )

    p_empty = head_api.post(
        f"{base}/periods",
        {"start_date": "2026-11-30", "end_date": "2026-12-06"},
    ).json()["id"]

    p1 = head_api.post(
        f"{base}/periods",
        {"start_date": "2026-12-07", "end_date": "2026-12-13"},
    ).json()["id"]

    # Create initial roster v1 and publish it
    r_v1 = head_api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["A", "A", "休", "A", "A", "休", "休"],
                "S02": ["N", "休", "A", "A", "休", "A", "休"],
                "S03": ["A", "休", "A", "休", "A", "休", "休"],
            },
        },
    )
    assert r_v1.status_code == 201, r_v1.text
    r_pub = head_api.post(
        f"{base}/periods/{p1}/publish",
        {"expected_version": 1, "version": 1},
    )
    assert r_pub.status_code == 200, r_pub.text

    return {
        "tenant_id": t,
        "ward_id": w1,
        "base": base,
        "p_empty": p_empty,
        "p1": p1,
        "staff_ids": staff_ids,
        "head_api": head_api,
        "spec_api": spec_api,
        "nurse1_api": nurse1_api,
        "nurse2_api": nurse2_api,
        "nurse3_api": nurse3_api,
    }


def test_t4_five_change_requests_lifecycle_version_drift_pc_only_and_hard_rules(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_t4_ward(owner, client)
    base = env["base"]
    p1 = env["p1"]
    p_empty = env["p_empty"]
    s2 = env["staff_ids"]["S02"]
    head_api: Api = env["head_api"]
    spec_api: Api = env["spec_api"]
    nurse1_api: Api = env["nurse1_api"]
    nurse2_api: Api = env["nurse2_api"]
    nurse3_api: Api = env["nurse3_api"]

    # 1. Empty period (roster_version=0) -> 409 NO_ROSTER
    r_no = nurse1_api.post(
        f"{base}/periods/{p_empty}/change-requests",
        {
            "request_type": "roster_change",
            "target_date": "2026-11-30",
            "payload": {"shift_code": "休"},
        },
    )
    assert_problem(r_no, 409, "NO_ROSTER")

    # 1b. Malformed payload.service_scope rejected at create with 422 VALIDATION_FAILED (P2-3)
    for bad_scope in ("not-a-dict", {"level": "ward"}, {"level": "bad", "id": str(env["ward_id"])}):
        r_bad_scope = nurse1_api.post(
            f"{base}/periods/{p1}/change-requests",
            {
                "request_type": "standalone_oncall",
                "target_date": "2026-12-09",
                "payload": {"shift_code": "SB", "slot": "standby", "service_scope": bad_scope},
            },
        )
        assert_problem(r_bad_scope, 422, "VALIDATION_FAILED")

    # 2. Create all 5 types:
    # (a) roster_change: S01 Dec 7 A -> 休
    r_rc = nurse1_api.post(
        f"{base}/periods/{p1}/change-requests",
        {
            "request_type": "roster_change",
            "target_date": "2026-12-07",
            "payload": {"shift_code": "休"},
            "note": "临时调休",
        },
    )
    assert r_rc.status_code == 201, r_rc.text
    rc = r_rc.json()
    assert rc["base_roster_version"] == 1

    # (b) overtime_comp: S01 +120 minutes
    r_ot = nurse1_api.post(
        f"{base}/periods/{p1}/change-requests",
        {
            "request_type": "overtime_comp",
            "target_date": "2026-12-08",
            "payload": {"delta_minutes": 120, "comp_mode": "overtime"},
            "note": "抢救加班",
        },
    )
    assert r_ot.status_code == 201, r_ot.text
    ot = r_ot.json()

    # (c) shift_swap: S01 & S02 on Dec 7
    r_sw = nurse1_api.post(
        f"{base}/periods/{p1}/change-requests",
        {
            "request_type": "shift_swap",
            "target_staff_id": s2,
            "target_date": "2026-12-07",
            "payload": {},
        },
    )
    assert r_sw.status_code == 201, r_sw.text
    sw = r_sw.json()

    # (d) standalone_oncall: S01 standby on Dec 9
    r_so = nurse1_api.post(
        f"{base}/periods/{p1}/change-requests",
        {
            "request_type": "standalone_oncall",
            "target_date": "2026-12-09",
            "payload": {"shift_code": "SB", "slot": "standby"},
        },
    )
    assert r_so.status_code == 201, r_so.text

    # (e) oncall_swap: S01 & S02 standby on Dec 9
    r_os = nurse1_api.post(
        f"{base}/periods/{p1}/change-requests",
        {
            "request_type": "oncall_swap",
            "target_staff_id": s2,
            "target_date": "2026-12-09",
            "payload": {"slot": "standby"},
        },
    )
    assert r_os.status_code == 201, r_os.text

    # Global filter endpoint GET /change-requests
    r_all = head_api.get(
        "/change-requests", params={"ward_id": str(env["ward_id"]), "status": "pending"}
    )
    assert r_all.status_code == 200, r_all.text
    assert len(r_all.json()) == 5

    # Nurse2 only sees requests where she is requester or target (sw & os = 2)
    r_n2 = nurse2_api.get(f"{base}/periods/{p1}/change-requests")
    assert r_n2.status_code == 200
    assert len(r_n2.json()) == 2

    # 3. Published period approve guards:
    # (a) Mobile channel -> 403 PUBLISH_PC_ONLY
    r_mob = client.post(
        f"/api/v1{base}/periods/{p1}/change-requests/{rc['id']}/approve",
        json={"expected_version": rc["version"]},
        headers=head_api.headers() | {"X-Client-Channel": "h5"},
    )
    assert_problem(r_mob, 403, "PUBLISH_PC_ONLY")

    # (b) Scheduler specialist cannot approve published period change -> 403 ROLE_FORBIDDEN
    r_spec = spec_api.post(
        f"{base}/periods/{p1}/change-requests/{rc['id']}/approve",
        {"expected_version": rc["version"]},
    )
    assert_problem(r_spec, 403, "ROLE_FORBIDDEN")

    # (c) Approve rc on PC as head_nurse -> succeeds, creates roster v2 and publishes v2
    r_app_rc = head_api.post(
        f"{base}/periods/{p1}/change-requests/{rc['id']}/approve",
        {"expected_version": rc["version"], "note": "同意调休"},
    )
    assert r_app_rc.status_code == 200, r_app_rc.text
    assert r_app_rc.json()["status"] == "approved"
    assert r_app_rc.json()["applied_roster_version"] == 2

    # 4. Version drift guard: sw base_roster_version=1 vs current 2 -> 409 ROSTER_VERSION_DRIFT
    r_drift = head_api.post(
        f"{base}/periods/{p1}/change-requests/{sw['id']}/approve",
        {"expected_version": sw["version"]},
    )
    drift_body = assert_problem(r_drift, 409, "ROSTER_VERSION_DRIFT")
    assert drift_body["base_roster_version"] == 1
    assert drift_body["current_version"] == 2

    # 5. overtime_comp is exempt from ROSTER_VERSION_DRIFT and PUBLISH_PC_ONLY!
    r_app_ot = client.post(
        f"/api/v1{base}/periods/{p1}/change-requests/{ot['id']}/approve",
        json={"expected_version": ot["version"], "note": "核实加班"},
        headers=head_api.headers() | {"X-Client-Channel": "h5"},
    )
    assert r_app_ot.status_code == 200, r_app_ot.text
    assert r_app_ot.json()["status"] == "approved"

    # 6. Hard rule violation: pregnant nurse S03 requests night shift N -> 422 CHANGE_RULE_VIOLATION
    r_preg_req = nurse3_api.post(
        f"{base}/periods/{p1}/change-requests",
        {
            "request_type": "roster_change",
            "target_date": "2026-12-08",
            "payload": {"shift_code": "N"},
        },
    )
    assert r_preg_req.status_code == 201, r_preg_req.text
    preg_req = r_preg_req.json()
    r_preg_app = head_api.post(
        f"{base}/periods/{p1}/change-requests/{preg_req['id']}/approve",
        {"expected_version": preg_req["version"]},
    )
    assert_problem(r_preg_app, 422, "CHANGE_RULE_VIOLATION")

    # 7. Reject requires non-empty note
    r_rej_empty = head_api.post(
        f"{base}/periods/{p1}/change-requests/{preg_req['id']}/reject",
        {"expected_version": preg_req["version"], "note": "   "},
    )
    assert_problem(r_rej_empty, 422, "VALIDATION_FAILED")

    r_rej_ok = head_api.post(
        f"{base}/periods/{p1}/change-requests/{preg_req['id']}/reject",
        {"expected_version": preg_req["version"], "note": "不符合安全规则"},
    )
    assert r_rej_ok.status_code == 200
    assert r_rej_ok.json()["status"] == "rejected"

    # Withdraw on already rejected -> 409 REQUEST_STATE_CONFLICT
    r_wd_bad = nurse3_api.post(
        f"{base}/periods/{p1}/change-requests/{preg_req['id']}/withdraw",
        {"expected_version": r_rej_ok.json()["version"]},
    )
    assert_problem(r_wd_bad, 409, "REQUEST_STATE_CONFLICT")


def test_t4_open_shifts_duplicate_concurrent_claim_pregnancy_guard_and_auto_close(
    owner: psycopg.Connection, client
) -> None:
    env = _seed_t4_ward(owner, client)
    base = env["base"]
    p1 = env["p1"]
    head_api: Api = env["head_api"]
    spec_api: Api = env["spec_api"]
    nurse1_api: Api = env["nurse1_api"]
    nurse2_api: Api = env["nurse2_api"]
    nurse3_api: Api = env["nurse3_api"]

    # 1. Create open shift (Dec 13, shift N, slot primary) -> 201
    r_os = head_api.post(
        f"{base}/periods/{p1}/open-shifts",
        {"work_date": "2026-12-13", "shift_code": "N", "slot": "primary", "note": "周日夜班空缺"},
    )
    assert r_os.status_code == 201, r_os.text
    os1 = r_os.json()
    assert os1["status"] == "open"

    # Duplicate active slot -> 409 OPEN_SHIFT_DUPLICATE
    r_dup = head_api.post(
        f"{base}/periods/{p1}/open-shifts",
        {"work_date": "2026-12-13", "shift_code": "N", "slot": "primary"},
    )
    assert_problem(r_dup, 409, "OPEN_SHIFT_DUPLICATE")

    # 2. Concurrent claim -> strictly 1 succeeds, 1 gets 409 OPEN_SHIFT_ALREADY_CLAIMED
    def _claim(api: Api) -> tuple[int, str | None]:
        resp = api.post(
            f"{base}/periods/{p1}/open-shifts/{os1['id']}/claim",
            {"expected_version": os1["version"]},
        )
        return resp.status_code, resp.json().get("code")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_claim, [nurse1_api, nurse2_api]))

    assert sorted(s for s, _ in results) == [200, 409], results
    conflict_codes = [c for s, c in results if s == 409]
    assert conflict_codes == ["OPEN_SHIFT_ALREADY_CLAIMED"]

    # Find who won and withdraw claim so pregnant nurse3 can claim
    winner_api = nurse1_api if results[0][0] == 200 else nurse2_api
    cur_list = head_api.get(f"{base}/periods/{p1}/open-shifts").json()
    claimed_row = next(x for x in cur_list if x["id"] == os1["id"])
    assert claimed_row["status"] == "claimed"

    r_wd = winner_api.post(
        f"{base}/periods/{p1}/open-shifts/{os1['id']}/withdraw-claim",
        {"expected_version": claimed_row["version"]},
    )
    assert r_wd.status_code == 200, r_wd.text
    assert r_wd.json()["status"] == "open"

    # 3. Pregnant nurse3 claims night shift -> approve fails with 422 OPEN_SHIFT_RULE_VIOLATION
    r_c3 = nurse3_api.post(
        f"{base}/periods/{p1}/open-shifts/{os1['id']}/claim",
        {"expected_version": r_wd.json()["version"]},
    )
    assert r_c3.status_code == 200, r_c3.text

    r_app_preg = head_api.post(
        f"{base}/periods/{p1}/open-shifts/{os1['id']}/approve",
        {"expected_version": r_c3.json()["version"]},
    )
    assert_problem(r_app_preg, 422, "OPEN_SHIFT_RULE_VIOLATION")

    # Head nurse releases nurse3's claim -> nurse1 claims -> PC/role guards -> approve & auto_close
    r_rel = head_api.post(
        f"{base}/periods/{p1}/open-shifts/{os1['id']}/withdraw-claim",
        {"expected_version": r_c3.json()["version"]},
    )
    assert r_rel.status_code == 200

    r_c1 = nurse1_api.post(
        f"{base}/periods/{p1}/open-shifts/{os1['id']}/claim",
        {"expected_version": r_rel.json()["version"]},
    )
    assert r_c1.status_code == 200

    # Mobile channel approve on published period -> 403 PUBLISH_PC_ONLY
    r_mob = client.post(
        f"/api/v1{base}/periods/{p1}/open-shifts/{os1['id']}/approve",
        json={"expected_version": r_c1.json()["version"]},
        headers=head_api.headers() | {"X-Client-Channel": "h5"},
    )
    assert_problem(r_mob, 403, "PUBLISH_PC_ONLY")

    # Specialist approve on published period -> 403 ROLE_FORBIDDEN
    r_spec = spec_api.post(
        f"{base}/periods/{p1}/open-shifts/{os1['id']}/approve",
        {"expected_version": r_c1.json()["version"]},
    )
    assert_problem(r_spec, 403, "ROLE_FORBIDDEN")

    # Head nurse approves on PC -> auto_close=True -> status='closed', applied_roster_version=2
    r_ok = head_api.post(
        f"{base}/periods/{p1}/open-shifts/{os1['id']}/approve",
        {"expected_version": r_c1.json()["version"]},
    )
    assert r_ok.status_code == 200, r_ok.text
    done = r_ok.json()
    assert done["status"] == "closed"
    assert done["close_reason"] == "approved_applied"
    assert done["applied_roster_version"] == 2
    assert done["transition_history"] == ["open", "claimed", "approved", "closed"]

    # 4. Manual close of an open shift
    r_os2 = head_api.post(
        f"{base}/periods/{p1}/open-shifts",
        {"work_date": "2026-12-12", "shift_code": "A", "slot": "primary"},
    )
    assert r_os2.status_code == 201
    r_close = head_api.post(
        f"{base}/periods/{p1}/open-shifts/{r_os2.json()['id']}/close",
        {"expected_version": r_os2.json()["version"], "close_reason": "no_longer_needed"},
    )
    assert r_close.status_code == 200
    assert r_close.json()["status"] == "closed"
    assert r_close.json()["close_reason"] == "no_longer_needed"
