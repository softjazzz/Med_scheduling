"""S37 T4 (AC-04, AC-05): night allowance standards, ward claims, nursing_dept review/reject
(PC-only 403 PUBLISH_PC_ONLY), month-end cross-midnight attribution, irreversible settlement
freeze (deltas settled before claim in one tx), settled-month correction deltas routed to first
unsettled month, and 9-field correction_key deduplication (201 / 200 / 409).
"""

from __future__ import annotations

import uuid

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from nsched_api import admin


def _hdr(token: str, *, idem: bool = False, channel: str = "pc") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": channel}
    if idem:
        h["Idempotency-Key"] = str(uuid.uuid4())
    return h


def _setup_night_env(owner: psycopg.Connection) -> dict[str, str]:
    t = admin.create_tenant(owner, "S37夜班费医院")
    campus = admin.create_site(owner, t, "C1", "本部院区")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    w = admin.create_ward(owner, t, "W1", "心内一区", [campus], department_id=dept)

    nd = admin.create_user(owner, t, "护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "campus", campus, "write")
    hn = admin.create_user(owner, t, "心内护长", "head_nurse", [w])
    spec = admin.create_user(owner, t, "心内排班专员", "scheduler_specialist", [w])

    s1 = uuid.uuid4()
    s2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) VALUES "
        "(%s, %s, %s, 'S01', 'E001', '张护士', ARRAY['N2']), "
        "(%s, %s, %s, 'S02', 'E002', '李护士', ARRAY['N1'])",
        (s1, t, w, s2, t, w),
    )
    n1 = admin.create_user(owner, t, "张护士", "nurse", [w], staff_id=s1)

    # N: cross-midnight night shift 22:00-08:00 (600 min), night_allowance_eligible=true
    # O: rest
    owner.execute(
        "INSERT INTO shift_type "
        "(id, tenant_id, ward_id, code, display_name, color, state, segments, paid_minutes, "
        "is_night, night_allowance_eligible, overtime_eligible, perf_eligible) VALUES "
        "(%s, %s, %s, 'N', '夜班', '#722ed1', 'work', %s, 600, true, true, true, true), "
        "(%s, %s, %s, 'O', '休息', '#d9d9d9', 'rest', '[]'::jsonb, 0, false, false, false, false)",
        (
            uuid.uuid4(),
            t,
            w,
            Jsonb([{"start": "22:00", "end": "08:00", "day_offset": 0}]),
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
        "nd_token": admin.issue_token(owner, nd),
        "hn_token": admin.issue_token(owner, hn),
        "spec_token": admin.issue_token(owner, spec),
        "n1_token": admin.issue_token(owner, n1),
    }


def _publish_week(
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
    pid = r.json()["id"]
    rv = client.post(
        f"/api/v1/wards/{ward_id}/periods/{pid}/rosters",
        json={"cells": cells, "expected_version": 0},
        headers=_hdr(hn_token, idem=True),
    )
    assert rv.status_code == 201, rv.text
    ver = rv.json()["version"]
    rp = client.post(
        f"/api/v1/wards/{ward_id}/periods/{pid}/publish",
        json={"version": ver, "expected_version": ver, "note": "发布"},
        headers=_hdr(hn_token, idem=True),
    )
    assert rp.status_code == 200, rp.text
    return pid


def test_night_standards_claim_workflow_pc_only_cross_midnight_freeze_and_dedup_deltas(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _setup_night_env(owner)
    t_id, w_id, s1 = env["tenant"], env["ward"], env["s1"]
    nd_tok, hn_tok = env["nd_token"], env["hn_token"]

    # 1. Night standards: head_nurse forbidden (403); mobile nursing_dept -> PUBLISH_PC_ONLY
    r_hn_std = client.post(
        "/api/v1/hours-payroll/night-standards",
        json={
            "scope_level": "tenant",
            "scope_id": t_id,
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 10000,
            "effective_from": "2026-01-01",
        },
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_hn_std.status_code == 403
    assert r_hn_std.json()["code"] == "ROLE_FORBIDDEN"

    r_mob_std = client.post(
        "/api/v1/hours-payroll/night-standards",
        json={
            "scope_level": "tenant",
            "scope_id": t_id,
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 10000,
            "effective_from": "2026-01-01",
        },
        headers=_hdr(nd_tok, idem=True, channel="mobile"),
    )
    assert r_mob_std.status_code == 403
    assert r_mob_std.json()["code"] == "PUBLISH_PC_ONLY"

    # Nursing dept configures wildcard '*' = 10000 cents and N2 = 12000 cents (N2 overrides '*')
    r_std1 = client.post(
        "/api/v1/hours-payroll/night-standards",
        json={
            "scope_level": "tenant",
            "scope_id": t_id,
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 10000,
            "effective_from": "2026-01-01",
        },
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_std1.status_code == 201, r_std1.text

    r_std2 = client.post(
        "/api/v1/hours-payroll/night-standards",
        json={
            "scope_level": "tenant",
            "scope_id": t_id,
            "shift_code": "N",
            "staff_level": "N2",
            "unit_amount_cents": 12000,
            "effective_from": "2026-01-01",
        },
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_std2.status_code == 201, r_std2.text

    # 2. Cross-midnight month-end week: 2026-11-30 (Mon) .. 2026-12-06 (Sun)
    #    S01 (N2) works N on 2026-11-30 (22:00-08:00 next day) -> MUST attribute ONLY to 2026-11!
    #    S02 (N1) works N on 2026-12-01 -> attributes to 2026-12!
    period_cross = _publish_week(
        client,
        hn_tok,
        w_id,
        "2026-11-30",
        "2026-12-06",
        {
            "S01": ["N", "O", "O", "O", "O", "O", "O"],
            "S02": ["O", "N", "O", "O", "O", "O", "O"],
        },
    )

    # Generate 2026-11 claim: S01's 11-30 cross-midnight shift counted ONCE (12000 cents)
    r_gen_nov = client.post(
        "/api/v1/hours-payroll/night-claims/generate",
        json={"ward_id": w_id, "settlement_month": "2026-11"},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_gen_nov.status_code == 200, r_gen_nov.text
    nov_claim = r_gen_nov.json()
    assert nov_claim["total_night_count"] == 1
    assert nov_claim["total_base_amount_cents"] == 12000
    assert nov_claim["total_payable_amount_cents"] == 12000
    assert len(nov_claim["items"]) == 1
    assert nov_claim["items"][0]["duty_date"] == "2026-11-30"
    assert nov_claim["items"][0]["is_cross_midnight"] is True
    nov_item_whe_id = nov_claim["items"][0]["work_hour_entry_id"]

    # Generate 2026-12 claim: ONLY S02's 12-01 shift (10000 cents); 11-30 not double counted
    r_gen_dec = client.post(
        "/api/v1/hours-payroll/night-claims/generate",
        json={"ward_id": w_id, "settlement_month": "2026-12"},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_gen_dec.status_code == 200, r_gen_dec.text
    dec_claim = r_gen_dec.json()
    assert dec_claim["total_night_count"] == 1
    assert dec_claim["total_base_amount_cents"] == 10000
    assert dec_claim["items"][0]["duty_date"] == "2026-12-01"

    # 3. Workflow: draft -> submitted -> rejected (PC-only) -> submitted -> approved -> settled
    claim_id = nov_claim["id"]
    ver = nov_claim["version"]

    # Cannot approve draft directly -> 409 CLAIM_INVALID_STATE_TRANSITION
    r_bad_app = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/approve",
        json={"expected_version": ver},
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_bad_app.status_code == 409
    assert r_bad_app.json()["code"] == "CLAIM_INVALID_STATE_TRANSITION"

    # Submit
    r_sub = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/submit",
        json={"expected_version": ver},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_sub.status_code == 200
    ver = r_sub.json()["version"]

    # Mobile channel approve -> 403 PUBLISH_PC_ONLY
    r_mob_app = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/approve",
        json={"expected_version": ver},
        headers=_hdr(nd_tok, idem=True, channel="h5"),
    )
    assert r_mob_app.status_code == 403
    assert r_mob_app.json()["code"] == "PUBLISH_PC_ONLY"

    # Reject on PC
    r_rej = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/reject",
        json={"expected_version": ver, "review_note": "请核对跨夜班次"},
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_rej.status_code == 200
    assert r_rej.json()["status"] == "rejected"
    ver = r_rej.json()["version"]

    # Re-submit -> approve -> settle (mobile settle blocked with PUBLISH_PC_ONLY)
    r_sub2 = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/submit",
        json={"expected_version": ver},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_sub2.status_code == 200
    ver = r_sub2.json()["version"]

    r_app = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/approve",
        json={"expected_version": ver, "review_note": "核对无误"},
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_app.status_code == 200
    ver = r_app.json()["version"]

    r_mob_settle = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/settle",
        json={"expected_version": ver},
        headers=_hdr(nd_tok, idem=True, channel="miniprogram"),
    )
    assert r_mob_settle.status_code == 403
    assert r_mob_settle.json()["code"] == "PUBLISH_PC_ONLY"

    r_settle = client.post(
        f"/api/v1/hours-payroll/night-claims/{claim_id}/settle",
        json={"expected_version": ver},
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_settle.status_code == 200
    assert r_settle.json()["status"] == "settled"
    ver = r_settle.json()["version"]

    # 4. Frozen month rejects mutation (regenerate/reject/supplement) with MONTH_ALREADY_SETTLED
    r_regen_frozen = client.post(
        "/api/v1/hours-payroll/night-claims/generate",
        json={"ward_id": w_id, "settlement_month": "2026-11"},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_regen_frozen.status_code == 409
    assert r_regen_frozen.json()["code"] == "MONTH_ALREADY_SETTLED"

    r_sup_frozen = client.post(
        "/api/v1/hours-payroll/entries/supplement",
        json={
            "ward_id": w_id,
            "staff_id": s1,
            "work_date": "2026-11-15",
            "caliber": "actual",
            "source_kind": "manual_supplement",
            "source_entity_id": "late-sup-1",
            "workload_minutes": 60,
            "performance_minutes": 60,
        },
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_sup_frozen.status_code == 409
    assert r_sup_frozen.json()["code"] == "MONTH_ALREADY_SETTLED"

    # 5. Late overtime_comp approval on frozen 2026-11 auto-routes to 2026-12 delta (never 42501!)
    r_cr = client.post(
        f"/api/v1/wards/{w_id}/periods/{period_cross}/change-requests",
        json={
            "request_type": "overtime_comp",
            "target_date": "2026-11-30",
            "payload": {"delta_minutes": 120, "comp_mode": "overtime"},
            "note": "月末抢救补报加班",
        },
        headers=_hdr(env["n1_token"], idem=True),
    )
    assert r_cr.status_code == 201, r_cr.text
    r_cr_app = client.post(
        f"/api/v1/wards/{w_id}/periods/{period_cross}/change-requests/{r_cr.json()['id']}/approve",
        json={"expected_version": r_cr.json()["version"], "note": "补审同意"},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_cr_app.status_code == 200, r_cr_app.text

    # 6. Settled-month correction delta: 201 -> 200 (exact 9-field retry with new Idempotency-Key)
    #    -> 409 DELTA_CORRECTION_CONFLICT (different payload)
    corr_payload = {
        "ward_id": w_id,
        "staff_id": s1,
        "original_month": "2026-11",
        "original_record_id": nov_item_whe_id,
        "original_record_kind": "work_hour_entry",
        "delta_kind": "night_allowance",
        "delta_workload_minutes": 0,
        "delta_performance_minutes": 0,
        "delta_night_count": 1,
        "delta_amount_cents": 3000,
        "reason": "11月跨夜班次漏算节假日补贴差额",
        "correction_key": "nov-fix-holiday-001",
    }
    r_d1 = client.post(
        "/api/v1/hours-payroll/deltas/correction",
        json=corr_payload,
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_d1.status_code == 201, r_d1.text
    assert r_d1.json()["deduplicated"] is False
    assert r_d1.json()["delta"]["target_month"] == "2026-12"
    assert r_d1.json()["delta"]["status"] == "included_in_claim"

    # Retry with DIFFERENT Idempotency-Key & identical 9 fields -> 200 deduplicated=True
    r_d2 = client.post(
        "/api/v1/hours-payroll/deltas/correction",
        json=corr_payload,
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_d2.status_code == 200, r_d2.text
    assert r_d2.json()["deduplicated"] is True
    assert r_d2.json()["delta"]["id"] == r_d1.json()["delta"]["id"]

    # Retry with SAME correction_key & different delta_amount_cents -> 409 DELTA_CORRECTION_CONFLICT
    bad_payload = dict(corr_payload, delta_amount_cents=5000)
    r_d3 = client.post(
        "/api/v1/hours-payroll/deltas/correction",
        json=bad_payload,
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_d3.status_code == 409
    assert r_d3.json()["code"] == "DELTA_CORRECTION_CONFLICT"

    # Original 2026-11 claim is unchanged; 2026-12 draft claim includes +3000 cents!
    r_nov_check = client.get(
        f"/api/v1/hours-payroll/night-claims/{claim_id}",
        headers=_hdr(nd_tok),
    )
    assert r_nov_check.json()["total_payable_amount_cents"] == 12000

    r_dec_check = client.get(
        f"/api/v1/hours-payroll/night-claims/{dec_claim['id']}",
        headers=_hdr(nd_tok),
    )
    dec_after = r_dec_check.json()
    assert dec_after["total_base_amount_cents"] == 10000
    assert dec_after["total_delta_amount_cents"] == 3000
    assert dec_after["total_payable_amount_cents"] == 13000

    # 7. Settle 2026-12 (with attached delta) -> single-tx order (delta first, then claim)
    r_dec_sub = client.post(
        f"/api/v1/hours-payroll/night-claims/{dec_claim['id']}/submit",
        json={"expected_version": dec_after["version"]},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_dec_sub.status_code == 200
    r_dec_app = client.post(
        f"/api/v1/hours-payroll/night-claims/{dec_claim['id']}/approve",
        json={"expected_version": r_dec_sub.json()["version"]},
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_dec_app.status_code == 200
    r_dec_settle = client.post(
        f"/api/v1/hours-payroll/night-claims/{dec_claim['id']}/settle",
        json={"expected_version": r_dec_app.json()["version"]},
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_dec_settle.status_code == 200, r_dec_settle.text
    assert r_dec_settle.json()["status"] == "settled"
    assert all(d["status"] == "settled" for d in r_dec_settle.json()["deltas"])

    # Another correction against 2026-11 now skips settled 2026-12 and lands in 2027-01!
    r_d4 = client.post(
        "/api/v1/hours-payroll/deltas/correction",
        json=dict(corr_payload, correction_key="nov-fix-2027-jan", delta_amount_cents=1500),
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_d4.status_code == 201, r_d4.text
    assert r_d4.json()["delta"]["target_month"] == "2027-01"
