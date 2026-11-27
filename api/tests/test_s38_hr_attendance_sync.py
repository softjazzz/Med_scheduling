"""S38 T2 (AC-02, AC-03, AC-06): HR master data sync (identity binding, cross-ward transfer
FK protection, idempotency 200/409, validation/conflict refusal) & gate attendance punches
(cross-midnight attribution, work_hour_entry auto-ledger, settled-month delta fallback without
42501, external_punch_id deduplication, abnormal punch refusal, RBAC & PC-only guard).
"""

from __future__ import annotations

import uuid

import psycopg
from fastapi.testclient import TestClient

from nsched_api import admin

API = "/api/v1"


def _seed_env(owner: psycopg.Connection) -> dict[str, object]:
    t = admin.create_tenant(owner, "S38接口测试医院")
    campus = admin.create_site(owner, t, "C1", "中心院区")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    w1 = admin.create_ward(owner, t, "W1", "心内一区", [campus], department_id=dept)
    w2 = admin.create_ward(owner, t, "W2", "呼吸一区", [campus], department_id=dept)

    nd = admin.create_user(owner, t, "护理部管理员", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "campus", campus, "write")
    hn = admin.create_user(owner, t, "心内护长", "head_nurse", [w1])
    spec = admin.create_user(owner, t, "排班专员", "scheduler_specialist", [w1])

    s1 = uuid.uuid4()
    s2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels, job_title) "
        "VALUES (%s, %s, %s, 'S001', 'EMP001', '王小花', ARRAY['N1','ICU'], '护师'), "
        "(%s, %s, %s, 'S002', 'EMP002', '赵小明', ARRAY['N2'], '主管护师')",
        (s1, t, w1, s2, t, w2),
    )
    nurse = admin.create_user(owner, t, "王小花", "nurse", [w1], staff_id=s1)

    return {
        "tenant": t,
        "campus": campus,
        "dept": dept,
        "w1": w1,
        "w2": w2,
        "s1": s1,
        "s2": s2,
        "nd_token": admin.issue_token(owner, nd),
        "hn_token": admin.issue_token(owner, hn),
        "spec_token": admin.issue_token(owner, spec),
        "nurse_token": admin.issue_token(owner, nurse),
    }


def _headers(token: str, *, key: str | None = None, channel: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}"}
    if key:
        h["Idempotency-Key"] = key
    if channel:
        h["X-Client-Channel"] = channel
    return h


def test_hr_sync_create_update_idempotency_and_conflicts(
    client: TestClient, owner: psycopg.Connection
) -> None:
    env = _seed_env(owner)
    nd = str(env["nd_token"])
    hn = str(env["hn_token"])
    nurse = str(env["nurse_token"])
    w1, w2 = env["w1"], env["w2"]

    # 1. RBAC & PC-only guard
    payload = {
        "delivery_id": "hr-batch-001",
        "records": [
            {
                "external_emp_no": "EMP001",
                "name": "王小花",
                "ward_code": "W1",
                "staff_level": "N2",
                "job_title": "主管护师",
                "phone": "13800138000",
            },
            {
                "external_emp_no": "EMP003",
                "name": "陈新护",
                "ward_code": "W1",
                "staff_level": "N0",
                "job_title": "护士",
            },
        ],
    }
    assert (
        client.post(f"{API}/integrations/hr/sync", json=payload, headers=_headers(hn)).status_code
        == 403
    )
    assert (
        client.post(
            f"{API}/integrations/hr/sync", json=payload, headers=_headers(nurse)
        ).status_code
        == 403
    )
    r_mobile = client.post(
        f"{API}/integrations/hr/sync",
        json=payload,
        headers=_headers(nd, channel="h5"),
    )
    assert r_mobile.status_code == 403
    assert r_mobile.json()["code"] == "PUBLISH_PC_ONLY"

    # 2. Successful create + update
    r1 = client.post(f"{API}/integrations/hr/sync", json=payload, headers=_headers(nd))
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["deduplicated"] is False
    assert b1["contract_mode"] == "synthetic_contract"
    assert b1["accepted_records"] == 2
    assert b1["rejected_records"] == 0
    actions = {rec["external_emp_no"]: rec["action"] for rec in b1["records"]}
    assert actions == {"EMP001": "update", "EMP003": "create"}
    # Desensitized snapshots must not contain plaintext names
    assert "王小花" not in r1.text and "陈新护" not in r1.text

    # Verify DB state: EMP001 upgraded to N2 while preserving ICU label; EMP003 created
    row_s1 = owner.execute(
        "SELECT labels, job_title, phone FROM staff WHERE id = %s", (env["s1"],)
    ).fetchone()
    assert row_s1 is not None
    assert "N2" in row_s1[0] and "N1" not in row_s1[0] and "ICU" in row_s1[0]
    assert row_s1[1] == "主管护师" and row_s1[2] == "13800138000"

    # 3. Same delivery_id + same payload -> 200 deduplicated=True
    r_dup = client.post(f"{API}/integrations/hr/sync", json=payload, headers=_headers(nd))
    assert r_dup.status_code == 200
    assert r_dup.json()["deduplicated"] is True
    assert r_dup.json()["batch_id"] == b1["batch_id"]

    # 4. Same delivery_id + different payload -> 409 INTEGRATION_IDEMPOTENCY_CONFLICT
    bad_dup = {**payload, "records": [payload["records"][0]]}
    r_conf = client.post(f"{API}/integrations/hr/sync", json=bad_dup, headers=_headers(nd))
    assert r_conf.status_code == 409
    assert r_conf.json()["code"] == "INTEGRATION_IDEMPOTENCY_CONFLICT"

    # 5. Unknown ward_code / invalid staff_level -> 422 VALIDATION_FAILED
    r_bad_ward = client.post(
        f"{API}/integrations/hr/sync",
        json={
            "delivery_id": "hr-bad-ward",
            "records": [{"external_emp_no": "EMP999", "name": "未知", "ward_code": "NO_SUCH"}],
        },
        headers=_headers(nd),
    )
    assert r_bad_ward.status_code == 422
    assert r_bad_ward.json()["code"] == "VALIDATION_FAILED"

    r_bad_lvl = client.post(
        f"{API}/integrations/hr/sync",
        json={
            "delivery_id": "hr-bad-lvl",
            "records": [
                {
                    "external_emp_no": "EMP001",
                    "name": "王小花",
                    "ward_code": "W1",
                    "staff_level": "N9",
                }
            ],
        },
        headers=_headers(nd),
    )
    assert r_bad_lvl.status_code == 422

    # 6. Identity conflict: external_emp_no and staff_code point to different staff
    r_id_conf = client.post(
        f"{API}/integrations/hr/sync",
        json={
            "delivery_id": "hr-id-conf",
            "records": [
                {
                    "external_emp_no": "EMP001",
                    "staff_code": "S002",
                    "name": "冲突",
                    "ward_code": "W2",
                }
            ],
        },
        headers=_headers(nd),
    )
    assert r_id_conf.status_code == 409
    assert r_id_conf.json()["code"] == "HR_IDENTITY_CONFLICT"

    # 7. Cross-ward transfer: default (allow_cross_ward_transfer=false) -> 409 HR_IDENTITY_CONFLICT
    transfer_payload = {
        "delivery_id": "hr-transfer-deny",
        "records": [
            {
                "external_emp_no": "EMP001",
                "name": "王小花",
                "ward_code": "W2",
                "staff_level": "N2",
            }
        ],
    }
    r_td = client.post(f"{API}/integrations/hr/sync", json=transfer_payload, headers=_headers(nd))
    assert r_td.status_code == 409
    assert r_td.json()["code"] == "HR_IDENTITY_CONFLICT"

    # 8. Cross-ward transfer allowed: archives old staff in W1 and creates new in W2
    transfer_ok = {
        "delivery_id": "hr-transfer-ok",
        "allow_cross_ward_transfer": True,
        "records": [
            {
                "external_emp_no": "EMP001",
                "name": "王小花",
                "ward_code": "W2",
                "staff_level": "N3",
            }
        ],
    }
    r_tok = client.post(f"{API}/integrations/hr/sync", json=transfer_ok, headers=_headers(nd))
    assert r_tok.status_code == 200, r_tok.text
    assert r_tok.json()["records"][0]["action"] == "transfer"

    old_staff = owner.execute(
        "SELECT ward_id, archived_at FROM staff WHERE id = %s", (env["s1"],)
    ).fetchone()
    assert old_staff is not None and old_staff[0] == w1 and old_staff[1] is not None
    new_staff = owner.execute(
        "SELECT id, ward_id, labels FROM staff "
        "WHERE tenant_id = %s AND employee_no = 'EMP001' AND archived_at IS NULL",
        (env["tenant"],),
    ).fetchone()
    assert new_staff is not None and new_staff[0] != env["s1"] and new_staff[1] == w2
    assert "N3" in new_staff[2]

    # 9. Batch listing & detail
    r_list = client.get(f"{API}/integrations/batches", headers=_headers(nd))
    assert r_list.status_code == 200
    assert len(r_list.json()["items"]) >= 2
    assert client.get(f"{API}/integrations/batches", headers=_headers(nurse)).status_code == 403
    assert (
        client.get(
            f"{API}/integrations/batches", headers=_headers(str(env["spec_token"]))
        ).status_code
        == 403
    )


def test_attendance_punches_cross_midnight_settled_month_delta_and_dedup(
    client: TestClient, owner: psycopg.Connection
) -> None:
    env = _seed_env(owner)
    nd = str(env["nd_token"])
    t, w1, s1 = env["tenant"], env["w1"], env["s1"]
    nd_user = owner.execute(
        "SELECT id FROM app_user WHERE tenant_id = %s AND role = 'nursing_dept'", (t,)
    ).fetchone()
    assert nd_user is not None
    nd_uid = nd_user[0]

    # Configure W1 cross_midnight_attribution = 'shift_end_date'
    owner.execute(
        "INSERT INTO hours_comp_rule_config "
        "(id, tenant_id, scope_level, scope_id, ward_id, cross_midnight_attribution, updated_by) "
        "VALUES (%s, %s, 'ward', %s, %s, 'shift_end_date', %s)",
        (uuid.uuid4(), t, w1, w1, nd_uid),
    )

    # Mark 2026-10 as SETTLED (frozen) for W1!
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, settled_by, settled_at, created_by) "
        "VALUES (%s, %s, %s, '2026-10', 'settled', %s, now(), %s)",
        (uuid.uuid4(), t, w1, nd_uid, nd_uid),
    )

    # 1. PC-only guard
    r_mob = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-mob",
            "punches": [
                {
                    "external_punch_id": "P-MOB",
                    "external_emp_no": "EMP001",
                    "clock_in_at": "2026-11-05T08:00:00+08:00",
                    "clock_out_at": "2026-11-05T16:00:00+08:00",
                }
            ],
        },
        headers=_headers(nd, channel="mobile"),
    )
    assert r_mob.status_code == 403 and r_mob.json()["code"] == "PUBLISH_PC_ONLY"

    # 2. Cross-midnight punch on 2026-10-31 22:00 -> 2026-11-01 06:00
    #    Because cross_midnight_attribution='shift_end_date', attributed_work_date = 2026-11-01
    #    (unsettled month 2026-11) -> writes work_hour_entry!
    #    Meanwhile, late punch on 2026-10-15 08:00 -> 16:00 hits SETTLED 2026-10
    #    -> MUST NOT crash with 42501, MUST route to settlement_delta_record (target 2026-11)!
    att_payload = {
        "delivery_id": "att-batch-001",
        "punches": [
            {
                "external_punch_id": "P-CROSS-001",
                "external_emp_no": "EMP001",
                "shift_code": "N",
                "clock_in_at": "2026-10-31T22:00:00+08:00",
                "clock_out_at": "2026-11-01T06:00:00+08:00",
            },
            {
                "external_punch_id": "P-FROZEN-001",
                "external_emp_no": "EMP001",
                "shift_code": "A",
                "clock_in_at": "2026-10-15T08:00:00+08:00",
                "clock_out_at": "2026-10-15T16:00:00+08:00",
            },
        ],
    }
    r1 = client.post(
        f"{API}/integrations/attendance/punches", json=att_payload, headers=_headers(nd)
    )
    assert r1.status_code == 200, r1.text
    body = r1.json()
    assert body["accepted_records"] == 1
    assert body["delta_routed_records"] == 1
    assert body["rejected_records"] == 0

    recs = {r["external_punch_id"]: r for r in body["records"]}
    assert recs["P-CROSS-001"]["is_cross_midnight"] is True
    assert recs["P-CROSS-001"]["attributed_work_date"] == "2026-11-01"
    assert recs["P-CROSS-001"]["settlement_month"] == "2026-11"
    assert recs["P-CROSS-001"]["routing_mode"] == "work_hour_entry"
    assert recs["P-CROSS-001"]["work_hour_entry_id"] is not None

    assert recs["P-FROZEN-001"]["settlement_month"] == "2026-10"
    assert recs["P-FROZEN-001"]["routing_mode"] == "settled_month_delta"
    assert recs["P-FROZEN-001"]["settlement_delta_id"] is not None

    # Verify DB records
    whe = owner.execute(
        "SELECT caliber, source_kind, workload_minutes, is_night, is_cross_midnight "
        "FROM work_hour_entry WHERE tenant_id = %s AND idempotency_key = 'att:P-CROSS-001'",
        (t,),
    ).fetchone()
    assert whe == ("actual", "actual_attendance", 480, True, True)

    delta = owner.execute(
        "SELECT original_month, target_month, original_record_kind, correction_key, "
        "delta_workload_minutes, original_record_id "
        "FROM settlement_delta_record "
        "WHERE tenant_id = %s AND correction_key = 'att_late:P-FROZEN-001'",
        (t,),
    ).fetchone()
    assert delta is not None
    assert delta[:5] == ("2026-10", "2026-11", "attendance_punch", "att_late:P-FROZEN-001", 480)
    assert str(delta[5]) == recs["P-FROZEN-001"]["id"]

    # 3. New delivery_id re-sending same external_punch_id with identical payload -> deduplicated!
    r_re = client.post(
        f"{API}/integrations/attendance/punches",
        json={"delivery_id": "att-batch-002", "punches": [att_payload["punches"][0]]},
        headers=_headers(nd),
    )
    assert r_re.status_code == 200, r_re.text
    assert r_re.json()["deduplicated_records"] == 1
    assert r_re.json()["accepted_records"] == 0

    # 4. New delivery_id re-sending same external_punch_id with DIFFERENT payload -> 409
    r_pconf = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-batch-003",
            "punches": [
                {
                    **att_payload["punches"][0],
                    "clock_out_at": "2026-11-01T07:00:00+08:00",
                }
            ],
        },
        headers=_headers(nd),
    )
    assert r_pconf.status_code == 409
    assert r_pconf.json()["code"] == "INTEGRATION_IDEMPOTENCY_CONFLICT"

    # 5. Abnormal punch (clock_out <= clock_in) & unknown staff -> 422 VALIDATION_FAILED
    r_abn = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-bad-time",
            "punches": [
                {
                    "external_punch_id": "P-BAD-1",
                    "external_emp_no": "EMP001",
                    "clock_in_at": "2026-11-05T16:00:00+08:00",
                    "clock_out_at": "2026-11-05T08:00:00+08:00",
                }
            ],
        },
        headers=_headers(nd),
    )
    assert r_abn.status_code == 422 and r_abn.json()["code"] == "VALIDATION_FAILED"

    r_unk = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-bad-staff",
            "punches": [
                {
                    "external_punch_id": "P-BAD-2",
                    "external_emp_no": "NO_SUCH_EMP",
                    "clock_in_at": "2026-11-05T08:00:00+08:00",
                    "clock_out_at": "2026-11-05T16:00:00+08:00",
                }
            ],
        },
        headers=_headers(nd),
    )
    assert r_unk.status_code == 422 and r_unk.json()["code"] == "VALIDATION_FAILED"

    # 6. atomic=False with conflicting external_punch_id & same-batch dup -> 200 partial_rejected
    #    (never 500 UniqueViolation; existing punch row untouched)
    r_partial = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-batch-partial",
            "atomic": False,
            "punches": [
                {
                    **att_payload["punches"][0],
                    "clock_out_at": "2026-11-01T07:30:00+08:00",
                },
                {
                    "external_punch_id": "P-PARTIAL-OK",
                    "external_emp_no": "EMP001",
                    "shift_code": "A",
                    "clock_in_at": "2026-11-08T08:00:00+08:00",
                    "clock_out_at": "2026-11-08T16:00:00+08:00",
                },
                {
                    "external_punch_id": "P-PARTIAL-OK",
                    "external_emp_no": "EMP001",
                    "shift_code": "A",
                    "clock_in_at": "2026-11-08T08:00:00+08:00",
                    "clock_out_at": "2026-11-08T16:00:00+08:00",
                },
            ],
        },
        headers=_headers(nd),
    )
    assert r_partial.status_code == 200, r_partial.text
    pb = r_partial.json()
    assert pb["status"] == "partial_rejected"
    assert pb["accepted_records"] == 1
    assert pb["rejected_records"] == 2
    rej_codes = [r["reject_code"] for r in pb["records"] if r["routing_mode"] == "rejected"]
    assert "INTEGRATION_IDEMPOTENCY_CONFLICT" in rej_codes
    assert "VALIDATION_FAILED" in rej_codes
    assert s1 is not None
