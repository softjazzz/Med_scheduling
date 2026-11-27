"""S37 T4 (AC-05, AC-06): cross-ward/cross-dept/cross-tenant isolation, scheduler_specialist
read-only boundary on night claims/deltas, strict nurse desensitization (/my-summary & 403s),
and independent delta filtering + .xlsx export parity with desensitized audit_event.
"""

from __future__ import annotations

import io
import uuid

import psycopg
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from nsched_api import admin


def _hdr(token: str, *, idem: bool = False) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": "pc"}
    if idem:
        h["Idempotency-Key"] = str(uuid.uuid4())
    return h


def _seed_two_tenants(owner: psycopg.Connection) -> dict[str, str]:
    t1 = admin.create_tenant(owner, "医院甲")
    c1 = admin.create_site(owner, t1, "C1", "甲院区")
    d1 = admin.create_department(owner, t1, "D1", "内科", c1)
    d2 = admin.create_department(owner, t1, "D2", "外科", c1)
    w1 = admin.create_ward(owner, t1, "W1", "心内一区", [c1], department_id=d1)
    w2 = admin.create_ward(owner, t1, "W2", "神外一区", [c1], department_id=d2)

    nd1 = admin.create_user(owner, t1, "甲护理部", "nursing_dept")
    admin.grant_org_scope(owner, t1, nd1, "campus", c1, "write")
    hn1 = admin.create_user(owner, t1, "心内护长", "head_nurse", [w1])
    hn2 = admin.create_user(owner, t1, "神外护长", "head_nurse", [w2])
    spec1 = admin.create_user(owner, t1, "心内排班专员", "scheduler_specialist", [w1])
    admin.grant_org_scope(owner, t1, spec1, "ward", w1, "write")

    s1 = uuid.uuid4()
    s2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels, phone) "
        "VALUES "
        "(%s, %s, %s, 'S01', 'E001', '张敏护士', ARRAY['N2'], '13800001111'), "
        "(%s, %s, %s, 'S02', 'E002', '李华护士', ARRAY['N1'], '13800002222')",
        (s1, t1, w1, s2, t1, w1),
    )
    n1 = admin.create_user(owner, t1, "张敏护士", "nurse", [w1], staff_id=s1)

    # Second tenant
    t2 = admin.create_tenant(owner, "医院乙")
    w_other = admin.create_ward(owner, t2, "WX", "乙院病区")
    hn_other = admin.create_user(owner, t2, "乙护长", "head_nurse", [w_other])

    # Seed work_hour_entry, comp_leave_ledger, settled claim & delta in w1
    whe1 = uuid.uuid4()
    whe2 = uuid.uuid4()
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES "
        "(%s, %s, %s, %s, %s, '2026-10-15', '2026-10', 'plan', 'published_plan', 'p1', 'k1', "
        "'N', 480, 520, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-10-15', '2026-10', 'plan', 'published_plan', 'p2', 'k2', "
        "'N', 480, 520, true, true, %s)",
        (whe1, t1, w1, s1, w1, hn1, whe2, t1, w1, s2, w1, hn1),
    )
    owner.execute(
        "INSERT INTO comp_leave_ledger "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, settlement_month, entry_type, "
        "comp_mode, delta_minutes, delta_days, standard_day_minutes_snapshot, "
        "source_work_hour_entry_id, idempotency_key, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-10', 'accrual', 'standard_hours', 240, 0.50, 480, "
        "%s, 'cl:s1', %s)",
        (uuid.uuid4(), t1, w1, s1, w1, whe1, hn1),
    )
    claim_oct = uuid.uuid4()
    owner.execute(
        "INSERT INTO night_allowance_claim "
        "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
        "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
        "settled_by, settled_at, created_by) "
        "VALUES (%s, %s, %s, '2026-10', 'settled', 2, 24000, 0, 24000, %s, now(), %s)",
        (claim_oct, t1, w1, nd1, hn1),
    )
    delta1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO settlement_delta_record "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
        "original_record_id, original_record_kind, correction_key, delta_kind, "
        "delta_workload_minutes, delta_performance_minutes, delta_night_count, "
        "delta_amount_cents, reason, status, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, 'work_hour_entry', "
        "'ck:exp:1', 'night_allowance', 60, 60, 1, 12500, '十月夜班费补差', 'pending', %s)",
        (delta1, t1, w1, s1, w1, whe1, hn1),
    )

    return {
        "t1": str(t1),
        "w1": str(w1),
        "w2": str(w2),
        "s1": str(s1),
        "whe1": str(whe1),
        "delta1": str(delta1),
        "nd1_tok": admin.issue_token(owner, nd1),
        "hn1_tok": admin.issue_token(owner, hn1),
        "hn2_tok": admin.issue_token(owner, hn2),
        "spec1_tok": admin.issue_token(owner, spec1),
        "n1_tok": admin.issue_token(owner, n1),
        "hn_other_tok": admin.issue_token(owner, hn_other),
    }


def test_isolation_specialist_readonly_and_nurse_strict_desensitization(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _seed_two_tenants(owner)
    w1, s1, whe1 = env["w1"], env["s1"], env["whe1"]

    # 1. Cross-ward (hn2) & cross-tenant (hn_other) -> 403 ORG_SCOPE_FORBIDDEN
    for tok in (env["hn2_tok"], env["hn_other_tok"]):
        assert (
            client.get(
                "/api/v1/hours-payroll/entries",
                params={"ward_id": w1, "month": "2026-10"},
                headers=_hdr(tok),
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/hours-payroll/reconcile",
                params={"ward_id": w1, "month": "2026-10"},
                headers=_hdr(tok),
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/hours-payroll/deltas",
                params={"ward_id": w1},
                headers=_hdr(tok),
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/hours-payroll/deltas/export.xlsx",
                params={"ward_id": w1},
                headers=_hdr(tok),
            ).status_code
            == 403
        )
        # Unfiltered list returns empty (RLS)
        assert client.get("/api/v1/hours-payroll/deltas", headers=_hdr(tok)).json()["deltas"] == []

    # 2. scheduler_specialist: can read deltas, CANNOT generate claim or create correction delta
    r_spec_read = client.get(
        "/api/v1/hours-payroll/deltas",
        params={"ward_id": w1},
        headers=_hdr(env["spec1_tok"]),
    )
    assert r_spec_read.status_code == 200
    assert len(r_spec_read.json()["deltas"]) == 1

    r_spec_gen = client.post(
        "/api/v1/hours-payroll/night-claims/generate",
        json={"ward_id": w1, "settlement_month": "2026-11"},
        headers=_hdr(env["spec1_tok"], idem=True),
    )
    assert r_spec_gen.status_code == 403
    assert r_spec_gen.json()["code"] == "ROLE_FORBIDDEN"

    r_spec_delta = client.post(
        "/api/v1/hours-payroll/deltas/correction",
        json={
            "ward_id": w1,
            "staff_id": s1,
            "original_month": "2026-10",
            "original_record_id": whe1,
            "original_record_kind": "work_hour_entry",
            "delta_kind": "night_allowance",
            "delta_amount_cents": 1000,
            "reason": "专员越权",
        },
        headers=_hdr(env["spec1_tok"], idem=True),
    )
    assert r_spec_delta.status_code == 403
    assert r_spec_delta.json()["code"] == "ROLE_FORBIDDEN"

    # 3. Nurse: 403 ROLE_FORBIDDEN on all payroll/ward endpoints
    for path, params in [
        ("/api/v1/hours-payroll/rules", {"ward_id": w1}),
        ("/api/v1/hours-payroll/entries", {"ward_id": w1, "month": "2026-10"}),
        ("/api/v1/hours-payroll/reconcile", {"ward_id": w1, "month": "2026-10"}),
        ("/api/v1/hours-payroll/comp-leave/balances", {"ward_id": w1}),
        ("/api/v1/hours-payroll/night-standards", {}),
        ("/api/v1/hours-payroll/night-claims", {}),
        ("/api/v1/hours-payroll/deltas", {}),
        ("/api/v1/hours-payroll/deltas/export.xlsx", {}),
    ]:
        resp = client.get(path, params=params, headers=_hdr(env["n1_tok"]))
        assert resp.status_code == 403, (path, resp.status_code, resp.text)
        assert resp.json()["code"] == "ROLE_FORBIDDEN"

    # 4. Nurse /my-summary: ONLY own workload_minutes & comp balance; zero sensitive fields!
    r_my = client.get(
        "/api/v1/hours-payroll/my-summary",
        params={"month": "2026-10"},
        headers=_hdr(env["n1_tok"]),
    )
    assert r_my.status_code == 200, r_my.text
    my_text = r_my.text
    body = r_my.json()
    assert body["staff_id"] == s1
    assert body["total_workload_minutes"] == 480
    assert body["comp_balance_minutes"] == 240
    assert len(body["entries"]) == 1

    for forbidden in (
        "performance_minutes",
        "paid_minutes",
        "unit_amount_cents",
        "amount_cents",
        "李华护士",
        "13800001111",
        "13800002222",
        '"labels"',
    ):
        assert forbidden not in my_text, f"Leaked forbidden field/value: {forbidden}"


def test_deltas_filter_and_xlsx_export_parity_with_desensitized_audit(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _seed_two_tenants(owner)
    w1, hn1_tok = env["w1"], env["hn1_tok"]

    # Filter JSON
    r_json = client.get(
        "/api/v1/hours-payroll/deltas",
        params={
            "ward_id": w1,
            "target_month": "2026-11",
            "original_month": "2026-10",
            "delta_kind": "night_allowance",
        },
        headers=_hdr(hn1_tok),
    )
    assert r_json.status_code == 200, r_json.text
    deltas = r_json.json()["deltas"]
    assert len(deltas) == 1
    d0 = deltas[0]

    # Export .xlsx with identical filters
    r_xlsx = client.get(
        "/api/v1/hours-payroll/deltas/export.xlsx",
        params={
            "ward_id": w1,
            "target_month": "2026-11",
            "original_month": "2026-10",
            "delta_kind": "night_allowance",
        },
        headers=_hdr(hn1_tok),
    )
    assert r_xlsx.status_code == 200, r_xlsx.text
    assert (
        r_xlsx.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    wb = load_workbook(io.BytesIO(r_xlsx.content))
    ws = wb.active
    assert ws is not None
    rows = list(ws.iter_rows(values_only=True))
    assert len(rows) == 2  # header + 1 delta row
    data_row = rows[1]
    assert data_row[0] == d0["id"]
    assert data_row[3] == "2026-10"
    assert data_row[4] == "2026-11"
    assert data_row[6] == d0["original_record_id"]
    assert data_row[7] == "ck:exp:1"
    assert data_row[9] == 60
    assert data_row[10] == 60
    assert data_row[11] == 1
    assert data_row[12] == 125.0

    # Verify desensitized audit_event (NO plaintext staff name!)
    audit_row = owner.execute(
        "SELECT action, detail::text FROM audit_event "
        "WHERE tenant_id = %s AND action = 'hours_payroll.deltas.export' "
        "ORDER BY at DESC LIMIT 1",
        (env["t1"],),
    ).fetchone()
    assert audit_row is not None
    assert "张敏护士" not in audit_row[1]
    assert '"row_count": 1' in audit_row[1]
