"""Codex Independent Audit Remediation — Batch 1B (Auth, Privacy & DB Security Hardening).

Adversarial & regression tests covering all 7 defects:
- P1-01: Specialist delegation must never expand pregnancy/lactation privacy read/write scope
- P1-02: Localized nursing_dept must not modify tenant-level finance rules/standards or read
         performance push batches covering out-of-scope wards
- P1-03: Revoked user must not replay an Idempotency-Key to retrieve cached financial details
- P1-04: Nurse self-binding requires trusted_employee_no or one-time hospital binding_code
- P1-05: All SECURITY DEFINER functions enforce search_path = pg_catalog, public, explicit schema
         qualification, and whitelist + IS NOT TRUE guards (zero NULL/empty-role bypasses)
- P1-06: atomic=false rejected attendance/HR rows (ward_id IS NULL) are strictly isolated by
         parent batch scope across campuses
- P2-06: bcc_notification recipient BEFORE UPDATE trigger allows only read_at changes (42501)
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from alembic import command
from conftest import Api, assert_problem
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.auth import load_principal
from nsched_api.db import Database, connect_dicts, trusted
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster

API = "/api/v1"


def _hdr(token: str, *, idem: str | None = None, channel: str = "pc") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": channel}
    if idem is not None:
        h["Idempotency-Key"] = idem
    return h


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed_two_campus_world(owner: psycopg.Connection, client, name: str) -> dict:
    t = admin.create_tenant(owner, name)
    campus_a = admin.create_site(owner, t, "CA", "本部院区")
    campus_b = admin.create_site(owner, t, "CB", "分院院区")
    dept_a = admin.create_department(owner, t, "DA", "内科大科", campus_a)
    dept_b = admin.create_department(owner, t, "DB", "外科大科", campus_b)
    wa = admin.create_ward(owner, t, "WA", "心内一区", [campus_a], department_id=dept_a)
    wb = admin.create_ward(owner, t, "WB", "神外一区", [campus_b], department_id=dept_b)

    nd_tenant = admin.create_user(owner, t, "全院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_tenant, "tenant", t, "write")

    nd_ca = admin.create_user(owner, t, "本部护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_ca, "campus", campus_a, "write")

    nd_cb = admin.create_user(owner, t, "分院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_cb, "campus", campus_b, "write")

    dh_a = admin.create_user(owner, t, "内科科护长", "dept_head_nurse")
    dh_a_grant = admin.grant_org_scope(owner, t, dh_a, "department", dept_a, "write")

    ha = admin.create_user(owner, t, "心内护长", "head_nurse", [wa])
    hb = admin.create_user(owner, t, "神外护长", "head_nurse", [wb])

    ha_api = Api(client, admin.issue_token(owner, ha))
    hb_api = Api(client, admin.issue_token(owner, hb))
    nd_tenant_api = Api(client, admin.issue_token(owner, nd_tenant))
    nd_ca_tok = admin.issue_token(owner, nd_ca)
    nd_cb_tok = admin.issue_token(owner, nd_cb)
    nd_tenant_tok = admin.issue_token(owner, nd_tenant)
    dh_a_tok = admin.issue_token(owner, dh_a)

    for api_obj, wid in ((ha_api, wa), (hb_api, wb)):
        for shift in (A, N, OFF):
            r = api_obj.post(f"/wards/{wid}/shift-types", shift)
            assert r.status_code == 201, r.text

    sa = ha_api.post(
        f"/wards/{wa}/staff",
        {
            "code": "SA1",
            "employee_no": "EA001",
            "name": "陈心内",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    sb = hb_api.post(
        f"/wards/{wb}/staff",
        {
            "code": "SB1",
            "employee_no": "EB001",
            "name": "林神外",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()

    return {
        "tenant": t,
        "campus_a": campus_a,
        "campus_b": campus_b,
        "dept_a": dept_a,
        "dept_b": dept_b,
        "wa": wa,
        "wb": wb,
        "sa_id": uuid.UUID(sa["id"]),
        "sb_id": uuid.UUID(sb["id"]),
        "nd_tenant": nd_tenant,
        "nd_ca": nd_ca,
        "nd_cb": nd_cb,
        "dh_a": dh_a,
        "dh_a_grant": dh_a_grant,
        "ha": ha,
        "hb": hb,
        "ha_api": ha_api,
        "hb_api": hb_api,
        "nd_tenant_api": nd_tenant_api,
        "nd_tenant_tok": nd_tenant_tok,
        "nd_ca_tok": nd_ca_tok,
        "nd_cb_tok": nd_cb_tok,
        "dh_a_tok": dh_a_tok,
        "dh_a_api": Api(client, dh_a_tok),
    }


def test_p1_01_delegated_head_nurse_cannot_access_or_manage_other_ward_pregnancy(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-01: Ward A head_nurse delegated to schedule Ward B can schedule Ward B,
    but cannot view/create/terminate Ward B pregnancy records at API or DB RLS layer,
    while keeping full pregnancy management on home Ward A.
    """
    env = _seed_two_campus_world(owner, client, "P1-01孕哺隔离医院")
    wa, wb = env["wa"], env["wb"]
    sa_id, sb_id = env["sa_id"], env["sb_id"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]
    nd_api: Api = env["nd_tenant_api"]
    dh_a_api: Api = env["dh_a_api"]

    # Seed pregnancy records in both Ward A and Ward B by their respective home head nurses
    today = date.today()
    preg_payload = {
        "status_type": "pregnancy",
        "start_date": (today - timedelta(days=5)).isoformat(),
        "end_date": (today + timedelta(days=60)).isoformat(),
    }
    r_pa = ha_api.post(f"/wards/{wa}/staff/{sa_id}/pregnancy-lactation", preg_payload)
    assert r_pa.status_code == 201, r_pa.text
    r_pb = hb_api.post(f"/wards/{wb}/staff/{sb_id}/pregnancy-lactation", preg_payload)
    assert r_pb.status_code == 201, r_pb.text
    pb_id = r_pb.json()["id"]

    # Delegate Ward A head_nurse AND Dept A dept_head_nurse to schedule Ward B via specialist grant
    for uid in (env["ha"], env["dh_a"]):
        r_grant = nd_api.post(
            "/admin/specialist-grants",
            {
                "user_id": str(uid),
                "scopes": [{"scope_level": "ward", "scope_id": str(wb), "access_mode": "write"}],
            },
        )
        assert r_grant.status_code == 201, r_grant.text

    # 1. Delegated head_nurse CAN schedule Ward B (create period + save roster)
    r_period = ha_api.post(
        f"/wards/{wb}/periods",
        {"start_date": "2027-02-01", "end_date": "2027-02-07"},
    )
    assert r_period.status_code == 201, r_period.text

    # 2. Delegated head_nurse CANNOT view/create/terminate Ward B pregnancy via API
    assert_problem(
        ha_api.get(f"/wards/{wb}/staff/{sb_id}/pregnancy-lactation"),
        403,
        "PREGNANCY_PRIVACY_FORBIDDEN",
    )
    assert_problem(
        ha_api.post(
            f"/wards/{wb}/staff/{sb_id}/pregnancy-lactation",
            {
                "status_type": "lactation",
                "start_date": (today + timedelta(days=70)).isoformat(),
                "end_date": (today + timedelta(days=120)).isoformat(),
            },
        ),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        ha_api.post(
            f"/wards/{wb}/staff/{sb_id}/pregnancy-lactation/{pb_id}/terminate",
            {"expected_version": 1, "note": "越权终止"},
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # Ward B staff list/detail must NOT expose pregnancy_lactation to delegated Ward A head_nurse
    wb_staff_list = ha_api.get(f"/wards/{wb}/staff").json()
    sb_in_list = next(s for s in wb_staff_list if s["id"] == str(sb_id))
    assert "pregnancy_lactation" not in sb_in_list
    sb_detail = ha_api.get(f"/wards/{wb}/staff/{sb_id}").json()
    assert "pregnancy_lactation" not in sb_detail

    # Delegated dept_head_nurse also cannot view Ward B pregnancy, but still views Dept A pregnancy
    assert_problem(
        dh_a_api.get(f"/wards/{wb}/staff/{sb_id}/pregnancy-lactation"),
        403,
        "PREGNANCY_PRIVACY_FORBIDDEN",
    )
    assert dh_a_api.get(f"/wards/{wa}/staff/{sa_id}/pregnancy-lactation").status_code == 200

    # 3. Home Ward A head_nurse STILL manages Ward A pregnancy normally
    r_home = ha_api.get(f"/wards/{wa}/staff/{sa_id}/pregnancy-lactation")
    assert r_home.status_code == 200 and len(r_home.json()) == 1

    # 4. Direct nsched_app DB RLS layer check using resolved Principal GUCs
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_ha = load_principal(conn, env["ha"])
            p_dha = load_principal(conn, env["dh_a"])
        assert p_ha is not None and p_dha is not None
        assert wb in p_ha.write_ward_ids
        assert wa in p_ha.pregnancy_read_ward_ids
        assert wa in p_ha.pregnancy_write_ward_ids
        assert wb not in p_ha.pregnancy_read_ward_ids
        assert wb not in p_ha.pregnancy_write_ward_ids
        assert wb not in p_dha.pregnancy_read_ward_ids

        with db.tx_for_principal(p_ha) as conn:
            seen_wards = {
                r["ward_id"]
                for r in conn.execute("SELECT ward_id FROM staff_pregnancy_lactation").fetchall()
            }
            assert seen_wards == {wa}
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(
                    "INSERT INTO staff_pregnancy_lactation "
                    "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
                    "recorded_by) VALUES (%s, %s, %s, %s, 'lactation', %s, %s, %s)",
                    (
                        uuid.uuid4(),
                        env["tenant"],
                        wb,
                        sb_id,
                        today + timedelta(days=90),
                        today + timedelta(days=120),
                        env["ha"],
                    ),
                )
            updated = conn.execute(
                "UPDATE staff_pregnancy_lactation SET termination_note = 'rls' WHERE id = %s "
                "RETURNING id",
                (uuid.UUID(pb_id),),
            ).fetchall()
            assert updated == []
    finally:
        db.close()


def test_p1_02_localized_nursing_dept_cannot_write_tenant_finance_or_read_other_campus_perf(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-02: Campus-scoped nursing_dept cannot write tenant-level hours_comp_rule_config or
    night_allowance_standard (403 + RLS 42501), and cannot read/export/replay tenant or
    cross-campus performance_push_batch payloads.
    """
    env = _seed_two_campus_world(owner, client, "P1-02局部授权隔离医院")
    t = env["tenant"]
    campus_a, campus_b = env["campus_a"], env["campus_b"]
    wa, wb = env["wa"], env["wb"]
    sa_id, sb_id = env["sa_id"], env["sb_id"]
    nd_tenant_tok = env["nd_tenant_tok"]
    nd_ca_tok = env["nd_ca_tok"]
    nd_cb_tok = env["nd_cb_tok"]

    # Part (a): API blocks campus-only nursing_dept from modifying tenant-level finance configs
    r_rule_ca = client.put(
        f"{API}/hours-payroll/rules",
        json={
            "scope_level": "tenant",
            "scope_id": str(t),
            "standard_day_minutes": 450,
            "comp_mode": "standard_hours",
        },
        headers=_hdr(nd_ca_tok, idem=str(uuid.uuid4())),
    )
    assert r_rule_ca.status_code == 403, r_rule_ca.text

    r_std_ca = client.post(
        f"{API}/hours-payroll/night-standards",
        json={
            "scope_level": "tenant",
            "scope_id": str(t),
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 15000,
            "effective_from": "2026-01-01",
        },
        headers=_hdr(nd_ca_tok, idem=str(uuid.uuid4())),
    )
    assert r_std_ca.status_code == 403, r_std_ca.text

    # Campus-A nursing_dept CAN write its own campus-level rule & standard
    r_rule_ca_ok = client.put(
        f"{API}/hours-payroll/rules",
        json={
            "scope_level": "campus",
            "scope_id": str(campus_a),
            "standard_day_minutes": 480,
            "comp_mode": "standard_hours",
        },
        headers=_hdr(nd_ca_tok, idem=str(uuid.uuid4())),
    )
    assert r_rule_ca_ok.status_code == 200, r_rule_ca_ok.text

    # Full-tenant nursing_dept CAN write tenant-level rule & standard
    r_rule_t = client.put(
        f"{API}/hours-payroll/rules",
        json={
            "scope_level": "tenant",
            "scope_id": str(t),
            "standard_day_minutes": 480,
            "comp_mode": "standard_hours",
        },
        headers=_hdr(nd_tenant_tok, idem=str(uuid.uuid4())),
    )
    assert r_rule_t.status_code == 200, r_rule_t.text

    r_std_t = client.post(
        f"{API}/hours-payroll/night-standards",
        json={
            "scope_level": "tenant",
            "scope_id": str(t),
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 12000,
            "effective_from": "2026-01-01",
        },
        headers=_hdr(nd_tenant_tok, idem=str(uuid.uuid4())),
    )
    assert r_std_t.status_code == 201, r_std_t.text

    # Direct nsched_app RLS blocks campus-only nursing_dept from writing tenant rows
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_ca = load_principal(conn, env["nd_ca"])
        assert p_ca is not None
        assert p_ca.has_tenant_write_scope is False
        assert p_ca.has_tenant_read_scope is False
        with db.tx_for_principal(p_ca) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(
                    "INSERT INTO hours_comp_rule_config "
                    "(id, tenant_id, scope_level, scope_id, updated_by) "
                    "VALUES (%s, %s, 'tenant', %s, %s)",
                    (uuid.uuid4(), t, t, env["nd_ca"]),
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(
                    "INSERT INTO night_allowance_standard "
                    "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, "
                    "unit_amount_cents, effective_from, created_by, updated_by) "
                    "VALUES (%s, %s, 'tenant', %s, 'N2', '*', 9999, '2026-01-01', %s, %s)",
                    (uuid.uuid4(), t, t, env["nd_ca"], env["nd_ca"]),
                )
    finally:
        db.close()

    # Part (b): Performance push batch isolation via covered_ward_ids
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES "
        "(%s, %s, %s, %s, %s, '2026-11-10', '2026-11', 'actual', 'actual_attendance', 'p-a', "
        "'att:p-a', 'N', 480, 480, true, true, %s), "
        "(%s, %s, %s, %s, %s, '2026-11-10', '2026-11', 'actual', 'actual_attendance', 'p-b', "
        "'att:p-b', 'N', 600, 600, true, true, %s)",
        (
            uuid.uuid4(),
            t,
            wa,
            sa_id,
            wa,
            env["nd_tenant"],
            uuid.uuid4(),
            t,
            wb,
            sb_id,
            wb,
            env["nd_tenant"],
        ),
    )

    # Campus-A nursing_dept CANNOT push tenant-level performance batch
    r_push_ca_tenant = client.post(
        f"{API}/integrations/performance/push",
        json={
            "batch_key": "perf-ca-forged-tenant",
            "settlement_month": "2026-11",
            "scope_level": "tenant",
            "scope_id": str(t),
            "caliber": "actual_attendance",
            "push_mode": "full_snapshot",
        },
        headers=_hdr(nd_ca_tok),
    )
    assert r_push_ca_tenant.status_code == 403, r_push_ca_tenant.text

    # Full-tenant nursing_dept pushes a tenant-wide batch covering WA + WB
    r_push_all = client.post(
        f"{API}/integrations/performance/push",
        json={
            "batch_key": "perf-tenant-all",
            "settlement_month": "2026-11",
            "scope_level": "tenant",
            "scope_id": str(t),
            "caliber": "actual_attendance",
            "push_mode": "full_snapshot",
        },
        headers=_hdr(nd_tenant_tok),
    )
    assert r_push_all.status_code == 200, r_push_all.text
    tenant_batch_id = r_push_all.json()["id"]

    # Campus-A nursing_dept pushes its own campus-A batch
    r_push_ca = client.post(
        f"{API}/integrations/performance/push",
        json={
            "batch_key": "perf-campus-a",
            "settlement_month": "2026-11",
            "scope_level": "campus",
            "scope_id": str(campus_a),
            "caliber": "actual_attendance",
            "push_mode": "full_snapshot",
        },
        headers=_hdr(nd_ca_tok),
    )
    assert r_push_ca.status_code == 200, r_push_ca.text
    ca_batch_id = r_push_ca.json()["id"]

    # Campus-A nursing_dept MUST NOT see/get/export/replay the tenant-wide batch!
    ca_list_ids = {
        b["id"]
        for b in client.get(
            f"{API}/integrations/performance/batches", headers=_hdr(nd_ca_tok)
        ).json()["items"]
    }
    assert ca_batch_id in ca_list_ids
    assert tenant_batch_id not in ca_list_ids

    assert client.get(
        f"{API}/integrations/performance/batches/{tenant_batch_id}", headers=_hdr(nd_ca_tok)
    ).status_code in (403, 404)
    assert client.get(
        f"{API}/integrations/performance/batches/{tenant_batch_id}/export.xlsx",
        headers=_hdr(nd_ca_tok),
    ).status_code in (403, 404)
    assert client.post(
        f"{API}/integrations/performance/batches/{tenant_batch_id}/replay",
        json={},
        headers=_hdr(nd_ca_tok, idem="p1-02-replay-tenant-blocked"),
    ).status_code in (403, 404)

    # Campus-B nursing_dept sees NEITHER tenant batch NOR campus-A batch
    cb_list = client.get(f"{API}/integrations/performance/batches", headers=_hdr(nd_cb_tok)).json()[
        "items"
    ]
    assert cb_list == []

    # Direct nsched_app RLS confirms Campus-A sees only ca_batch_id and Campus-B sees 0
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_ca = load_principal(conn, env["nd_ca"])
            p_cb = load_principal(conn, env["nd_cb"])
        assert p_ca is not None and p_cb is not None
        with db.tx_for_principal(p_ca) as conn:
            ids_ca = {
                str(r["id"])
                for r in conn.execute("SELECT id FROM performance_push_batch").fetchall()
            }
            assert ids_ca == {ca_batch_id}
        with db.tx_for_principal(p_cb) as conn:
            cnt = conn.execute("SELECT count(*) AS n FROM performance_push_batch").fetchone()
            assert cnt is not None and cnt["n"] == 0
    finally:
        db.close()

    # Campus-A nursing_dept CAN still replay its own campus-A batch
    r_rep_ok = client.post(
        f"{API}/integrations/performance/batches/{ca_batch_id}/replay",
        json={},
        headers=_hdr(nd_ca_tok, idem="p1-02-replay-ca-ok"),
    )
    assert r_rep_ok.status_code == 200, r_rep_ok.text
    assert campus_b != campus_a


def test_p1_03_revoked_user_cannot_replay_idempotency_key_to_read_financial_details(
    owner: psycopg.Connection,
    client,
) -> None:
    """P1-03: After generating a night allowance claim with an Idempotency-Key, revoking the
    caller's ward write permission MUST cause replay with the same Idempotency-Key to return 403
    and never return cached financial details; unrevoked replay remains idempotent (200).
    """
    env = _seed_two_campus_world(owner, client, "P1-03幂等撤权医院")
    t, wa, sa_id = env["tenant"], env["wa"], env["sa_id"]
    dh_a_tok = env["dh_a_tok"]

    # Seed standard & night work_hour_entry for 2026-11
    owner.execute(
        "INSERT INTO night_allowance_standard "
        "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, unit_amount_cents, "
        "effective_from, created_by, updated_by) "
        "VALUES (%s, %s, 'tenant', %s, 'N', '*', 18000, '2026-01-01', %s, %s)",
        (uuid.uuid4(), t, t, env["nd_tenant"], env["nd_tenant"]),
    )
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11-12', '2026-11', 'plan', 'published_plan', 'p1', "
        "'k:p103', 'N', 480, 480, true, true, %s)",
        (uuid.uuid4(), t, wa, sa_id, wa, env["ha"]),
    )

    idem_gen = f"gen-{uuid.uuid4()}"
    gen_body = {"ward_id": str(wa), "settlement_month": "2026-11"}

    # 1. Authorized generation succeeds with financial amount
    r1 = client.post(
        f"{API}/hours-payroll/night-claims/generate",
        json=gen_body,
        headers=_hdr(dh_a_tok, idem=idem_gen),
    )
    assert r1.status_code == 200, r1.text
    claim_data = r1.json()
    assert claim_data["total_payable_amount_cents"] == 18000
    claim_id = claim_data["id"]

    # 2. Unrevoked replay with same Idempotency-Key returns 200 idempotently
    r2 = client.post(
        f"{API}/hours-payroll/night-claims/generate",
        json=gen_body,
        headers=_hdr(dh_a_tok, idem=idem_gen),
    )
    assert r2.status_code == 200, r2.text
    assert r2.headers.get("Idempotent-Replayed") == "true"
    assert r2.json()["id"] == claim_id

    # Also test submit endpoint with its own Idempotency-Key
    idem_submit = f"sub-{uuid.uuid4()}"
    r_sub = client.post(
        f"{API}/hours-payroll/night-claims/{claim_id}/submit",
        json={"expected_version": claim_data["version"]},
        headers=_hdr(dh_a_tok, idem=idem_submit),
    )
    assert r_sub.status_code == 200, r_sub.text

    # 3. Revoke dept_head_nurse's org scope grant
    admin.revoke_org_scope(owner, env["dh_a_grant"])

    # 4. Replaying BOTH keys MUST return 403 and NEVER expose cached financial amounts!
    r3 = client.post(
        f"{API}/hours-payroll/night-claims/generate",
        json=gen_body,
        headers=_hdr(dh_a_tok, idem=idem_gen),
    )
    assert r3.status_code == 403, f"Expected 403 after revocation, got {r3.status_code}: {r3.text}"
    assert "18000" not in r3.text

    r4 = client.post(
        f"{API}/hours-payroll/night-claims/{claim_id}/submit",
        json={"expected_version": claim_data["version"]},
        headers=_hdr(dh_a_tok, idem=idem_submit),
    )
    assert r4.status_code == 403, f"Expected 403 after revocation, got {r4.status_code}: {r4.text}"
    assert "18000" not in r4.text


def test_p1_04_nurse_self_bind_requires_trusted_employee_no_or_one_time_code(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-04: Unbound nurse cannot hijack another staff's profile and pregnancy privacy by
    guessing (name, employee_no); binding requires hospital-provisioned trusted_employee_no
    or a single-use unexpired binding_code.
    """
    env = _seed_two_campus_world(owner, client, "P1-04实名绑定医院")
    t, wa, sa_id = env["tenant"], env["wa"], env["sa_id"]
    ha_api: Api = env["ha_api"]

    # Add second staff S02 in Ward A
    sa2 = ha_api.post(
        f"/wards/{wa}/staff",
        {
            "code": "SA2",
            "employee_no": "EA002",
            "name": "周二护",
            "labels": ["N1"],
            "pools": ["rotating"],
        },
    ).json()
    sa2_id = uuid.UUID(sa2["id"])

    # Seed pregnancy restriction on SA1 (EA001, 陈心内)
    today = date.today()
    assert (
        ha_api.post(
            f"/wards/{wa}/staff/{sa_id}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": (today - timedelta(days=2)).isoformat(),
                "end_date": (today + timedelta(days=90)).isoformat(),
            },
        ).status_code
        == 201
    )

    # 1. Attacker nurse with NO trusted_employee_no and NO binding_code tries to claim EA001
    attacker_uid = admin.create_user(owner, t, "未预置攻击者", "nurse", [wa])
    attacker_api = Api(client, admin.issue_token(owner, attacker_uid))
    r_hijack = attacker_api.post(
        "/me/bind-staff",
        {"ward_id": str(wa), "employee_no": "EA001", "name": "陈心内"},
    )
    assert r_hijack.status_code == 403, (
        f"Expected 403 hijack block, got {r_hijack.status_code}: {r_hijack.text}"
    )
    assert attacker_api.get("/me/restrictions").json() == {
        "bound": False,
        "pregnancy_lactation": [],
    }

    # 2. Attacker with trusted_employee_no='EA002' still cannot bind 'EA001'
    wrong_emp_uid = admin.create_user(
        owner, t, "预置错工号护士", "nurse", [wa], trusted_employee_no="EA002"
    )
    wrong_emp_api = Api(client, admin.issue_token(owner, wrong_emp_uid))
    r_wrong = wrong_emp_api.post(
        "/me/bind-staff",
        {"ward_id": str(wa), "employee_no": "EA001", "name": "陈心内"},
    )
    assert r_wrong.status_code == 403, r_wrong.text

    # Direct DB call as attacker without credential also fails with 42501
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_att = load_principal(conn, attacker_uid)
        assert p_att is not None
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_principal(p_att) as conn,
        ):
            conn.execute("SELECT bind_self_staff(%s, 'EA001', '陈心内')", (wa,))
    finally:
        db.close()

    # 3. Legitimate nurse with trusted_employee_no='EA001' binds SA1 and reads own pregnancy
    legit_uid = admin.create_user(owner, t, "本人账号", "nurse", [wa], trusted_employee_no="EA001")
    legit_api = Api(client, admin.issue_token(owner, legit_uid))
    r_legit = legit_api.post(
        "/me/bind-staff",
        {"ward_id": str(wa), "employee_no": "EA001", "name": "陈心内"},
    )
    assert r_legit.status_code == 200, r_legit.text
    assert r_legit.json()["staff_id"] == str(sa_id)
    restr = legit_api.get("/me/restrictions").json()
    assert restr["bound"] is True and len(restr["pregnancy_lactation"]) == 1

    # 4. One-time binding_code flow: expired rejected, wrong code rejected, valid works once
    code_plain = "BIND-S02-ONE-TIME-9988"
    code_uid = admin.create_user(owner, t, "绑定码护士", "nurse", [wa])
    # First set expired binding code -> rejected
    admin.issue_binding_code(
        owner,
        code_uid,
        code_plain,
        staff_id=sa2_id,
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    code_api = Api(client, admin.issue_token(owner, code_uid))
    assert (
        code_api.post(
            "/me/bind-staff",
            {
                "ward_id": str(wa),
                "employee_no": "EA002",
                "name": "周二护",
                "binding_code": code_plain,
            },
        ).status_code
        == 403
    )

    # Issue valid future binding code -> wrong code rejected, right code succeeds & is consumed
    admin.issue_binding_code(
        owner,
        code_uid,
        code_plain,
        staff_id=sa2_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert (
        code_api.post(
            "/me/bind-staff",
            {
                "ward_id": str(wa),
                "employee_no": "EA002",
                "name": "周二护",
                "binding_code": "WRONG-CODE-1234",
            },
        ).status_code
        == 403
    )
    r_code_ok = code_api.post(
        "/me/bind-staff",
        {
            "ward_id": str(wa),
            "employee_no": "EA002",
            "name": "周二护",
            "binding_code": code_plain,
        },
    )
    assert r_code_ok.status_code == 200, r_code_ok.text
    assert r_code_ok.json()["staff_id"] == str(sa2_id)
    # Verify code was single-use consumed in DB
    row_code = owner.execute(
        "SELECT binding_code_hash, binding_code_used_at FROM app_user WHERE id = %s",
        (code_uid,),
    ).fetchone()
    assert row_code is not None and row_code[0] is None and row_code[1] is not None


def test_p1_05_security_definer_null_identity_bypass_and_search_path_hardening(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-05: Every SECURITY DEFINER function in public schema enforces
    search_path = pg_catalog, public, and rejects NULL/empty/unbound identities.
    """
    # 1. Dynamic catalog check: EXACT 20 SECURITY DEFINER functions in public schema,
    #    each with exact argument signature, search_path=pg_catalog, public, and execute ACLs.
    secdef_rows = owner.execute(
        """
        SELECT p.proname,
               pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_args,
               p.proconfig,
               pg_catalog.has_function_privilege('public', p.oid, 'EXECUTE') AS pub_exec,
               pg_catalog.has_function_privilege('nsched_app', p.oid, 'EXECUTE') AS app_exec
          FROM pg_proc p
          JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = 'public'
           AND p.prosecdef = true
         ORDER BY p.proname, identity_args
        """
    ).fetchall()
    expected_trigger_secdef = {
        "guard_settled_claim_immutability()",
        "guard_settled_claim_item_immutability()",
        "guard_settled_delta_immutability()",
        "guard_settled_work_hour_immutability()",
    }
    expected_callable_secdef = {
        "auth_admin_set_credentials(p_target_user_id uuid, p_username text, p_password_hash text)",
        "auth_complete_login(p_user_id uuid, p_token_hash text, "
        "p_expires_at timestamp with time zone)",
        "auth_record_login_failure(p_user_id uuid, p_max_attempts integer, p_lock_minutes integer)",
        "auth_revoke_token(p_token_hash text)",
        "auth_set_own_password(p_password_hash text)",
        "bind_self_staff(p_ward_id uuid, p_employee_no text, p_name text, "
        "p_binding_code_hash text)",
        "bump_period_requests_version(p_period_id uuid)",
        "check_staff_oncall_duty_conflict(p_staff_id uuid, "
        "p_check_at timestamp with time zone, p_exclude_event_id uuid)",
        "claim_ai_events(p_limit integer, p_retry_seconds integer)",
        "claim_joint_solve_job(p_worker text, p_lease_seconds integer)",
        "claim_solve_job(p_worker text, p_lease_seconds integer)",
        "demote_specialist_if_no_grants(p_target_user_id uuid)",
        "effective_ward_restriction_windows(p_ward_id uuid, p_start date, p_end date)",
        "external_support_staff_profiles(p_target_ward_id uuid)",
        "float_out_target_ward_night_governance(p_home_ward_id uuid, p_target_ward_id uuid)",
        "incoming_support_home_ward_night_governance(p_support_ward_id uuid, p_home_ward_id uuid)",
        "promote_specialist_role(p_target_user_id uuid)",
        "published_external_night_assignments(p_ward_id uuid, p_range_start date, "
        "p_range_end date)",
        "published_external_night_audit(p_ward_id uuid, p_range_start date, p_range_end date)",
        "published_support_staff_night_audit(p_target_ward_id uuid, p_range_start date, "
        "p_range_end date)",
        "resolve_ai_session(p_dsh_session_id text)",
        "resolve_user_org_scopes(p_user_id uuid)",
        "staff_lineage_lock_key(p_staff_id uuid)",
        "sync_external_support_published_hours(p_host_ward_id uuid, p_period_id uuid, "
        "p_pub_ver integer, p_entries jsonb)",
        "sync_hospital_shift_template_to_wards(p_template_id uuid, p_ward_ids uuid[])",
        "sync_oncall_handover_work_hours(p_event_id uuid)",
        "tenant_ward_directory()",
        "transfer_staff_continuations(p_old_ward_id uuid, p_old_staff_id uuid, "
        "p_new_ward_id uuid, p_new_staff_id uuid)",
    }
    expected_all_secdef = expected_trigger_secdef | expected_callable_secdef
    assert len(expected_all_secdef) == 32
    actual_sigs = {f"{proname}({identity_args})" for proname, identity_args, *_ in secdef_rows}
    assert actual_sigs == expected_all_secdef, (
        f"Unexpected SECURITY DEFINER set diff: "
        f"extra={actual_sigs - expected_all_secdef}, missing={expected_all_secdef - actual_sigs}"
    )
    for proname, identity_args, proconfig, pub_exec, app_exec in secdef_rows:
        sig = f"{proname}({identity_args})"
        cfg = list(proconfig or ())
        assert "search_path=pg_catalog, public" in cfg, (
            f"SECURITY DEFINER function public.{sig} has unsafe proconfig={cfg}"
        )
        assert pub_exec is False, f"PUBLIC must NOT have EXECUTE on public.{sig}"
        if sig in expected_callable_secdef:
            assert app_exec is True, f"nsched_app must have EXECUTE on public.{sig}"
        else:
            assert app_exec is False, f"Trigger function public.{sig} should not grant EXECUTE"

    # 2. Seed an active oncall_event, period, and pregnancy record for adversarial calls
    env = _seed_two_campus_world(owner, client, "P1-05函数加固医院")
    t, wa, sa_id = env["tenant"], env["wa"], env["sa_id"]
    today = date.today()
    assert (
        env["ha_api"]
        .post(
            f"/wards/{wa}/staff/{sa_id}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": (today - timedelta(days=1)).isoformat(),
                "end_date": (today + timedelta(days=30)).isoformat(),
            },
        )
        .status_code
        == 201
    )
    period_id = uuid.UUID(
        env["ha_api"]
        .post(f"/wards/{wa}/periods", {"start_date": "2027-03-01", "end_date": "2027-03-07"})
        .json()["id"]
    )
    ev_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) "
        "VALUES (%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, 0, 0, 0, 0, true, %s)",
        (uuid.uuid4(), t, wa, period_id, env["ha"]),
    )
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "called_by, called_at, arrived_by, arrived_at, handed_over_by, handed_over_at, "
        "actual_on_duty_minutes) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-03-02', 'ward_roster_assignment', "
        "%s, %s, 1, 'asgn-1', 'SB', '2027-03-02T20:00:00+08:00', '2027-03-03T08:00:00+08:00', "
        "'handed_over', %s, '2027-03-02T21:00:00+08:00', %s, '2027-03-02T21:30:00+08:00', "
        "%s, '2027-03-02T23:00:00+08:00', 90)",
        (ev_id, t, wa, wa, sa_id, wa, wa, period_id, env["ha"], env["ha"], env["ha"]),
    )

    with connect_dicts(app_dsn) as app_conn:
        # 2a. check_staff_oncall_duty_conflict: unbound nurse (NULL staff_id) MUST fail 42501!
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_nc,
            app_conn.transaction(),
        ):
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'nurse', true), "
                "set_config('app.actor_staff_id', '', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa)),
            )
            app_conn.execute(
                "SELECT check_staff_oncall_duty_conflict(%s, '2027-03-02T22:00:00+08:00')",
                (sa_id,),
            )
        assert exc_nc.value.sqlstate == "42501"

        # 2b. check_staff_oncall_duty_conflict: empty role MUST fail 42501
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            app_conn.transaction(),
        ):
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', '', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa)),
            )
            app_conn.execute(
                "SELECT check_staff_oncall_duty_conflict(%s, '2027-03-02T22:00:00+08:00')",
                (sa_id,),
            )

        # 2c. sync_oncall_handover_work_hours: unbound nurse & empty role MUST fail 42501
        for role_val in ("nurse", ""):
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege),
                app_conn.transaction(),
            ):
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', %s, true), "
                    "set_config('app.actor_staff_id', '', true)",
                    (str(t), role_val),
                )
                app_conn.execute("SELECT sync_oncall_handover_work_hours(%s)", (ev_id,))

        # 2d. effective_ward_restriction_windows: empty role MUST return 0 rows!
        with app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', '', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa)),
            )
            rows = app_conn.execute(
                "SELECT * FROM effective_ward_restriction_windows(%s, %s, %s)",
                (wa, today - timedelta(days=1), today + timedelta(days=30)),
            ).fetchall()
            assert rows == []

        # 2e. bump_period_requests_version: empty role MUST fail 42501
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            app_conn.transaction(),
        ):
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', '', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa)),
            )
            app_conn.execute("SELECT bump_period_requests_version(%s)", (period_id,))

        # 2f. float_out_target_ward_night_governance: fail-closed under empty/nurse/ungranted/
        #     unauthorized/revoked support grant
        wa2 = admin.create_ward(
            owner, t, "WA2", "心内二区", [env["campus_a"]], department_id=env["dept_a"]
        )
        owner.execute(
            "INSERT INTO rule_governance_switch "
            "(id, tenant_id, scope_level, scope_id, night_interval_hours, monthly_night_max, "
            "consecutive_night_max, updated_by) "
            "VALUES (%s, %s, 'ward', %s, 60, 2, 1, %s)",
            (uuid.uuid4(), t, wa2, env["nd_tenant"]),
        )
        # No support grant yet -> head_nurse of wa MUST get 0 rows
        with app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'head_nurse', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa)),
            )
            assert (
                app_conn.execute(
                    "SELECT * FROM float_out_target_ward_night_governance(%s, %s)",
                    (wa, wa2),
                ).fetchall()
                == []
            )
        # Active support grant -> head_nurse of wa gets target ward night governance;
        # nurse / empty role / unauthorized ward (wa2) still get 0 rows!
        grant_id = uuid.uuid4()
        owner.execute(
            "INSERT INTO staff_support_ward "
            "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (grant_id, t, env["dept_a"], sa_id, wa, wa2, env["nd_tenant"]),
        )
        with app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'head_nurse', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa)),
            )
            fg_rows = app_conn.execute(
                "SELECT has_gov_config, night_interval_hours, monthly_night_max, "
                "consecutive_night_max FROM float_out_target_ward_night_governance(%s, %s)",
                (wa, wa2),
            ).fetchall()
            assert fg_rows == [
                {
                    "has_gov_config": True,
                    "night_interval_hours": 60,
                    "monthly_night_max": 2,
                    "consecutive_night_max": 1,
                }
            ]
        for role_val, read_ids in (
            ("nurse", str(wa)),
            ("", str(wa)),
            ("head_nurse", str(wa2)),
        ):
            with app_conn.transaction():
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', %s, true), "
                    "set_config('app.read_ward_ids', %s, true)",
                    (str(t), role_val, read_ids),
                )
                assert (
                    app_conn.execute(
                        "SELECT * FROM float_out_target_ward_night_governance(%s, %s)",
                        (wa, wa2),
                    ).fetchall()
                    == []
                )
        # Revoked support grant -> head_nurse of wa gets 0 rows again!
        owner.execute(
            "UPDATE staff_support_ward SET revoked_at = now() WHERE id = %s",
            (grant_id,),
        )
        with app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'head_nurse', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa)),
            )
            assert (
                app_conn.execute(
                    "SELECT * FROM float_out_target_ward_night_governance(%s, %s)",
                    (wa, wa2),
                ).fetchall()
                == []
            )

        # 2g. incoming_support_home_ward_night_governance: fail-closed under empty/nurse/
        #     ungranted/unauthorized/revoked support grant
        owner.execute(
            "INSERT INTO rule_governance_switch "
            "(id, tenant_id, scope_level, scope_id, night_interval_hours, monthly_night_max, "
            "consecutive_night_max, updated_by) "
            "VALUES (%s, %s, 'ward', %s, 72, 1, 1, %s)",
            (uuid.uuid4(), t, wa, env["nd_tenant"]),
        )
        # Revoked grant above -> host ward wa2 head_nurse MUST get 0 rows
        with app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'head_nurse', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa2)),
            )
            assert (
                app_conn.execute(
                    "SELECT * FROM incoming_support_home_ward_night_governance(%s, %s)",
                    (wa2, wa),
                ).fetchall()
                == []
            )
        # Re-activate support grant -> host ward wa2 head_nurse gets home ward wa governance;
        # nurse / empty role / home ward wa head_nurse / reversed args MUST get 0 rows!
        grant_id2 = uuid.uuid4()
        owner.execute(
            "INSERT INTO staff_support_ward "
            "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (grant_id2, t, env["dept_a"], sa_id, wa, wa2, env["nd_tenant"]),
        )
        with app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'head_nurse', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa2)),
            )
            ig_rows = app_conn.execute(
                "SELECT has_gov_config, night_interval_hours, monthly_night_max, "
                "consecutive_night_max "
                "FROM incoming_support_home_ward_night_governance(%s, %s)",
                (wa2, wa),
            ).fetchall()
            assert ig_rows == [
                {
                    "has_gov_config": True,
                    "night_interval_hours": 72,
                    "monthly_night_max": 1,
                    "consecutive_night_max": 1,
                }
            ]
        for role_val, read_ids in (
            ("nurse", str(wa2)),
            ("", str(wa2)),
            ("head_nurse", str(wa)),
        ):
            with app_conn.transaction():
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', %s, true), "
                    "set_config('app.read_ward_ids', %s, true)",
                    (str(t), role_val, read_ids),
                )
                assert (
                    app_conn.execute(
                        "SELECT * FROM incoming_support_home_ward_night_governance(%s, %s)",
                        (wa2, wa),
                    ).fetchall()
                    == []
                )
        owner.execute(
            "UPDATE staff_support_ward SET revoked_at = now() WHERE id = %s",
            (grant_id2,),
        )
        with app_conn.transaction():
            app_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'head_nurse', true), "
                "set_config('app.read_ward_ids', %s, true)",
                (str(t), str(wa2)),
            )
            assert (
                app_conn.execute(
                    "SELECT * FROM incoming_support_home_ward_night_governance(%s, %s)",
                    (wa2, wa),
                ).fetchall()
                == []
            )


def test_p1_06_atomic_false_rejected_records_isolated_across_campuses(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-06: atomic=false rejected attendance punches and HR sync records (ward_id IS NULL)
    created by Campus-A nursing_dept (or tenant nursing_dept) MUST NOT be readable by
    same-tenant Campus-B nursing_dept via API or direct nsched_app RLS.
    """
    env = _seed_two_campus_world(owner, client, "P1-06跨院区拒绝隔离医院")
    nd_ca_tok = env["nd_ca_tok"]
    nd_cb_tok = env["nd_cb_tok"]
    nd_tenant_tok = env["nd_tenant_tok"]

    # 1. Campus-A nursing_dept submits atomic=false attendance punch batch with 1 valid + 1 rejected
    r_att = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-ca-partial-01",
            "atomic": False,
            "punches": [
                {
                    "external_punch_id": "P-CA-OK-1",
                    "external_emp_no": "EA001",
                    "clock_in_at": "2026-11-10T08:00:00+08:00",
                    "clock_out_at": "2026-11-10T16:00:00+08:00",
                    "punch_type": "work",
                },
                {
                    "external_punch_id": "P-CA-REJ-1",
                    "external_emp_no": "UNKNOWN_SECRET_CA_999",
                    "clock_in_at": "2026-11-10T08:00:00+08:00",
                    "clock_out_at": "2026-11-10T16:00:00+08:00",
                    "punch_type": "work",
                },
            ],
        },
        headers=_hdr(nd_ca_tok),
    )
    assert r_att.status_code == 200, r_att.text
    att_batch_id = r_att.json()["batch_id"]
    assert r_att.json()["rejected_records"] == 1

    # 2. Campus-A nursing_dept submits atomic=false HR sync batch with 1 valid + 1 rejected
    r_hr = client.post(
        f"{API}/integrations/hr/sync",
        json={
            "delivery_id": "hr-ca-partial-01",
            "atomic": False,
            "records": [
                {
                    "external_emp_no": "EA001",
                    "name": "陈心内",
                    "ward_code": "WA",
                    "staff_level": "N3",
                },
                {
                    "external_emp_no": "HR_SECRET_CA_888",
                    "name": "保密人名",
                    "ward_code": "NONEXISTENT_WARD",
                },
            ],
        },
        headers=_hdr(nd_ca_tok),
    )
    assert r_hr.status_code == 200, r_hr.text
    hr_batch_id = r_hr.json()["batch_id"]
    assert r_hr.json()["rejected_records"] == 1

    # 3. Full-tenant nursing_dept also submits a tenant-level atomic=false batch with a rejected row
    r_t_att = client.post(
        f"{API}/integrations/attendance/punches",
        json={
            "delivery_id": "att-tenant-partial-01",
            "atomic": False,
            "punches": [
                {
                    "external_punch_id": "P-TENANT-REJ-1",
                    "external_emp_no": "UNKNOWN_TENANT_777",
                    "clock_in_at": "2026-11-10T08:00:00+08:00",
                    "clock_out_at": "2026-11-10T16:00:00+08:00",
                    "punch_type": "work",
                }
            ],
        },
        headers=_hdr(nd_tenant_tok),
    )
    assert r_t_att.status_code == 200, r_t_att.text

    # 4. API check: Campus-A sees its own rejected rows; Campus-B sees NEITHER Campus-A NOR tenant
    ca_att_detail = client.get(
        f"{API}/integrations/batches/{att_batch_id}", headers=_hdr(nd_ca_tok)
    )
    assert ca_att_detail.status_code == 200 and len(ca_att_detail.json()["records"]) == 2
    ca_hr_detail = client.get(f"{API}/integrations/batches/{hr_batch_id}", headers=_hdr(nd_ca_tok))
    assert ca_hr_detail.status_code == 200 and len(ca_hr_detail.json()["records"]) == 2

    assert (
        client.get(
            f"{API}/integrations/batches/{att_batch_id}", headers=_hdr(nd_cb_tok)
        ).status_code
        == 404
    )
    assert (
        client.get(f"{API}/integrations/batches/{hr_batch_id}", headers=_hdr(nd_cb_tok)).status_code
        == 404
    )
    cb_batches = client.get(f"{API}/integrations/batches", headers=_hdr(nd_cb_tok)).json()["items"]
    assert cb_batches == []

    # 5. Direct nsched_app DB RLS check: Campus-B gets 0 rows on BOTH tables (including NULL ward!)
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_ca = load_principal(conn, env["nd_ca"])
            p_cb = load_principal(conn, env["nd_cb"])
            p_t = load_principal(conn, env["nd_tenant"])
        assert p_ca is not None and p_cb is not None and p_t is not None

        with db.tx_for_principal(p_cb) as conn:
            assert (
                conn.execute("SELECT count(*) AS n FROM attendance_punch_record").fetchone()["n"]  # type: ignore[index]
                == 0
            )
            assert (
                conn.execute("SELECT count(*) AS n FROM hr_sync_record").fetchone()["n"] == 0  # type: ignore[index]
            )

        with db.tx_for_principal(p_ca) as conn:
            ca_punches = {
                r["external_punch_id"]
                for r in conn.execute(
                    "SELECT external_punch_id FROM attendance_punch_record"
                ).fetchall()
            }
            assert ca_punches == {"P-CA-OK-1", "P-CA-REJ-1"}
            assert "P-TENANT-REJ-1" not in ca_punches
            ca_hrs = {
                r["external_emp_no"]
                for r in conn.execute("SELECT external_emp_no FROM hr_sync_record").fetchall()
            }
            assert ca_hrs == {"EA001", "HR_SECRET_CA_888"}

        with db.tx_for_principal(p_t) as conn:
            t_punches = {
                r["external_punch_id"]
                for r in conn.execute(
                    "SELECT external_punch_id FROM attendance_punch_record"
                ).fetchall()
            }
            assert {"P-CA-OK-1", "P-CA-REJ-1", "P-TENANT-REJ-1"} <= t_punches
    finally:
        db.close()


def test_p2_06_bcc_notification_recipient_column_tamper_blocked(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P2-06: Recipient UPDATE on bcc_notification may modify only read_at; tampering with
    title/body/event_type/payload/recipient_staff_id/ward_id raises SQLSTATE 42501.
    """
    env = _seed_two_campus_world(owner, client, "P2-06通知防篡改医院")
    t, wa, wb, sa_id = env["tenant"], env["wa"], env["wb"], env["sa_id"]
    nurse_uid = admin.create_user(owner, t, "收件护士", "nurse", [wa], staff_id=sa_id)

    notif_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO bcc_notification "
        "(id, tenant_id, ward_id, recipient_user_id, recipient_staff_id, event_type, "
        "ref_type, ref_id, title, body, payload, created_by) "
        "VALUES (%s, %s, %s, %s, %s, 'manual_bcc', 'ward', %s, '原标题', '原正文', %s, %s)",
        (notif_id, t, wa, nurse_uid, sa_id, str(wa), Jsonb({"k": "v"}), env["ha"]),
    )

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_nurse = load_principal(conn, nurse_uid)
        assert p_nurse is not None

        # 1. Updating read_at succeeds
        with db.tx_for_principal(p_nurse) as conn:
            row = conn.execute(
                "UPDATE bcc_notification SET read_at = now() WHERE id = %s RETURNING read_at",
                (notif_id,),
            ).fetchone()
            assert row is not None and row["read_at"] is not None

        # 2. Tampering with any immutable column fails with 42501
        tamper_statements = (
            ("UPDATE bcc_notification SET title = '伪造标题' WHERE id = %s", (notif_id,)),
            ("UPDATE bcc_notification SET body = '伪造正文' WHERE id = %s", (notif_id,)),
            (
                "UPDATE bcc_notification SET event_type = 'roster_published' WHERE id = %s",
                (notif_id,),
            ),
            (
                "UPDATE bcc_notification SET payload = '{\"hacked\":true}'::jsonb WHERE id = %s",
                (notif_id,),
            ),
            ("UPDATE bcc_notification SET recipient_staff_id = NULL WHERE id = %s", (notif_id,)),
            ("UPDATE bcc_notification SET ward_id = %s WHERE id = %s", (wb, notif_id)),
            ("UPDATE bcc_notification SET ref_id = 'tampered' WHERE id = %s", (notif_id,)),
        )
        for stmt, params in tamper_statements:
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_info,
                db.tx_for_principal(p_nurse) as conn,
            ):
                conn.execute(trusted(stmt), params)
            assert exc_info.value.sqlstate == "42501"
    finally:
        db.close()


def test_0024_lossless_downgrade_and_reupgrade(cluster: LocalCluster) -> None:
    """Verify migration 0024 -> 0023 downgrade is lossless and 0023 -> 0024 re-upgrade succeeds."""
    dbname = f"audit1b_down_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    url = cluster.url(OWNER_ROLE, dbname)
    dsn = cluster.dsn(OWNER_ROLE, dbname)
    migrate.upgrade(url, "0024")

    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0024",)
        t = admin.create_tenant(conn, "0024降级测试院")
        w = admin.create_ward(conn, t, "W1", "心内科")
        u = admin.create_user(conn, t, "护士长", "head_nurse", [w])
        assert conn.execute("SELECT count(*) FROM app_user WHERE id = %s", (u,)).fetchone() == (1,)

    command.downgrade(migrate.config(url), "0023")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0023",)
        assert conn.execute("SELECT count(*) FROM app_user WHERE id = %s", (u,)).fetchone() == (1,)
        assert conn.execute(
            "SELECT count(*) FROM pg_proc WHERE proname IN "
            "('app_pregnancy_read_ward_ids', 'app_pregnancy_write_ward_ids', "
            "'app_has_tenant_read_scope', 'app_has_tenant_write_scope', "
            "'app_campus_data_read_ids', 'app_campus_data_write_ids', "
            "'guard_bcc_notification_immutable_columns')"
        ).fetchone() == (0,)

    migrate.upgrade(url, "0024")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0024",)
        assert conn.execute("SELECT count(*) FROM app_user WHERE id = %s", (u,)).fetchone() == (1,)
        # Ensure nsched_app remains non-bypassrls
        row = conn.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (APP_ROLE,)
        ).fetchone()
        assert row == (False, False)


def test_p1_01_localized_nursing_dept_specialist_delegation_no_pregnancy_leak(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-01 regression: localized nursing_dept delegated to schedule a ward in another campus
    must NOT gain pregnancy/lactation read access to that delegated ward.
    """
    env = _seed_two_campus_world(owner, client, "P1-01局部护理部委托医院")
    wa, wb = env["wa"], env["wb"]
    sa_id, sb_id = env["sa_id"], env["sb_id"]
    nd_ca = env["nd_ca"]

    today = date.today()
    for api_obj, wid, sid in ((env["ha_api"], wa, sa_id), (env["hb_api"], wb, sb_id)):
        r = api_obj.post(
            f"/wards/{wid}/staff/{sid}/pregnancy-lactation",
            {
                "status_type": "pregnancy",
                "start_date": (today - timedelta(days=1)).isoformat(),
                "end_date": (today + timedelta(days=30)).isoformat(),
            },
        )
        assert r.status_code == 201, r.text

    # Delegate Campus A nursing_dept to schedule Ward B (Campus B) via specialist_delegation
    owner.execute(
        "INSERT INTO user_org_scope "
        "(id, tenant_id, user_id, scope_level, scope_id, access_mode, grant_kind, granted_by) "
        "VALUES (%s, %s, %s, 'ward', %s, 'write', 'specialist_delegation', %s)",
        (uuid.uuid4(), env["tenant"], nd_ca, wb, env["nd_tenant"]),
    )

    nd_ca_api = Api(client, env["nd_ca_tok"])
    # Can schedule Ward B (create period)
    r_period = nd_ca_api.post(
        f"/wards/{wb}/periods", {"start_date": "2027-04-05", "end_date": "2027-04-11"}
    )
    assert r_period.status_code == 201, r_period.text

    # Still reads Ward A pregnancy, but Ward B pregnancy is strictly hidden (API + RLS)
    sa_detail = nd_ca_api.get(f"/wards/{wa}/staff/{sa_id}").json()
    assert sa_detail["pregnancy_lactation"] is not None
    assert sa_detail["pregnancy_lactation"]["status_type"] == "pregnancy"
    sb_detail = nd_ca_api.get(f"/wards/{wb}/staff/{sb_id}").json()
    assert sb_detail.get("pregnancy_lactation") is None
    assert nd_ca_api.get(f"/wards/{wb}/staff/{sb_id}/pregnancy-lactation").status_code == 403

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_nd_ca = load_principal(conn, nd_ca)
        assert p_nd_ca is not None
        assert wb in p_nd_ca.write_ward_ids
        assert wb not in p_nd_ca.pregnancy_read_ward_ids
        assert wa in p_nd_ca.pregnancy_read_ward_ids

        with db.tx_for_principal(p_nd_ca) as conn:
            rows = conn.execute("SELECT ward_id FROM staff_pregnancy_lactation").fetchall()
            assert {r["ward_id"] for r in rows} == {wa}
    finally:
        db.close()


def test_p2_06_bcc_notification_trigger_blocks_tamper_when_actor_user_id_null(
    owner: psycopg.Connection,
    client,
) -> None:
    """P2-06 regression: bcc_notification BEFORE UPDATE trigger blocks immutable column tampering
    with SQLSTATE 42501 even when app.actor_user_id is unset/NULL (no NULL bypass).
    """
    env = _seed_two_campus_world(owner, client, "P2-06空身份防篡改医院")
    t, wa, sa_id = env["tenant"], env["wa"], env["sa_id"]
    nurse_uid = admin.create_user(owner, t, "收件护士空测", "nurse", [wa], staff_id=sa_id)

    notif_id = uuid.uuid4()
    owner.execute(
        "INSERT INTO bcc_notification "
        "(id, tenant_id, ward_id, recipient_user_id, recipient_staff_id, event_type, "
        "ref_type, ref_id, title, body, payload, created_by) "
        "VALUES (%s, %s, %s, %s, %s, 'manual_bcc', 'ward', %s, '原标题', '原正文', %s, %s)",
        (notif_id, t, wa, nurse_uid, sa_id, str(wa), Jsonb({"k": "v"}), env["ha"]),
    )

    # Even with manager role + write_ward_ids and unset app.actor_user_id (NULL), tamper -> 42501
    with pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_info, owner.transaction():
        owner.execute(
            "SELECT set_config('app.tenant_id', %s, true), "
            "set_config('app.actor_role', 'head_nurse', true), "
            "set_config('app.actor_user_id', '', true), "
            "set_config('app.write_ward_ids', %s, true)",
            (str(t), str(wa)),
        )
        owner.execute(
            "UPDATE bcc_notification SET title = '空身份绕过篡改' WHERE id = %s",
            (notif_id,),
        )
    assert exc_info.value.sqlstate == "42501"

    # Updating only read_at still succeeds
    with owner.transaction():
        row = owner.execute(
            "UPDATE bcc_notification SET read_at = now() WHERE id = %s RETURNING read_at",
            (notif_id,),
        ).fetchone()
        assert row is not None and row[0] is not None


def test_p1_03_rule_governance_and_copy_from_week_pre_cache_authorization(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-02/P1-03 regression: put_scope_rule_governance enforces localized nursing_dept scope and
    pre-cache authorization (revocation/lock returns 403 on replay); copy-from-week checks
    cross-ward copy authorization before idempotency replay.
    """
    env = _seed_two_campus_world(owner, client, "P1-03治理与跨区复制医院")
    t, campus_a, campus_b = env["tenant"], env["campus_a"], env["campus_b"]
    wa, wb = env["wa"], env["wb"]
    nd_ca_api = Api(client, env["nd_ca_tok"])
    nd_tenant_api = env["nd_tenant_api"]
    ha_api = env["ha_api"]

    # 1. Localized nursing_dept cannot write tenant / Campus B / Ward B governance
    assert_problem(
        nd_ca_api.put(
            f"/rule-governance/scopes/tenant/{t}",
            {"expected_version": 0, "night_interval_hours": 36},
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        nd_ca_api.put(
            f"/rule-governance/scopes/campus/{campus_b}",
            {"expected_version": 0, "night_interval_hours": 36},
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        nd_ca_api.put(
            f"/rule-governance/scopes/ward/{wb}",
            {"expected_version": 0, "night_interval_hours": 36},
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )

    # Direct nsched_app RLS also blocks localized nursing_dept inserting tenant/Campus B row
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_nd_ca = load_principal(conn, env["nd_ca"])
        assert p_nd_ca is not None
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_principal(p_nd_ca) as conn,
        ):
            conn.execute(
                "INSERT INTO rule_governance_switch (id, tenant_id, scope_level, scope_id) "
                "VALUES (%s, %s, 'tenant', %s)",
                (uuid.uuid4(), t, t),
            )
    finally:
        db.close()

    # 2. Localized nursing_dept writes own Campus A, then scope revoked -> same key replay is 403
    ca_key = f"gov-ca-{uuid.uuid4().hex[:8]}"
    ca_body = {"expected_version": 0, "night_interval_hours": 36}
    r_ca_ok = nd_ca_api.put(f"/rule-governance/scopes/campus/{campus_a}", ca_body, key=ca_key)
    assert r_ca_ok.status_code == 200, r_ca_ok.text

    owner.execute(
        "UPDATE user_org_scope SET revoked_at = now() WHERE tenant_id = %s AND user_id = %s",
        (t, env["nd_ca"]),
    )
    r_ca_replay = nd_ca_api.put(f"/rule-governance/scopes/campus/{campus_a}", ca_body, key=ca_key)
    assert_problem(r_ca_replay, 403, "ORG_SCOPE_FORBIDDEN")

    # 3. head_nurse writes delegated governance switch, then nursing_dept locks it -> replay is 403
    r_delegate = nd_tenant_api.put(
        f"/rule-governance/scopes/tenant/{t}",
        {"expected_version": 0, "ward_overridable_keys": ["night_interval_hours"]},
    )
    assert r_delegate.status_code == 200, r_delegate.text

    ha_key = f"gov-ha-{uuid.uuid4().hex[:8]}"
    ha_body = {"expected_version": 0, "night_interval_hours": 30}
    r_ha_ok = ha_api.put(f"/rule-governance/scopes/ward/{wa}", ha_body, key=ha_key)
    assert r_ha_ok.status_code == 200, r_ha_ok.text

    r_lock = nd_tenant_api.put(
        f"/rule-governance/scopes/tenant/{t}",
        {"expected_version": 1, "ward_overridable_keys": []},
    )
    assert r_lock.status_code == 200, r_lock.text

    r_ha_replay = ha_api.put(f"/rule-governance/scopes/ward/{wa}", ha_body, key=ha_key)
    assert_problem(r_ha_replay, 403, "GOVERNANCE_SWITCH_LOCKED")

    # 4. copy-from-week: head_nurse cross-ward copy revoked -> same Idempotency-Key returns 403
    grant_a = admin.grant_org_scope(
        owner, t, env["ha"], "ward", wa, "write", allow_cross_ward_copy=True
    )
    grant_b = admin.grant_org_scope(
        owner, t, env["ha"], "ward", wb, "write", allow_cross_ward_copy=True
    )
    pb = env["hb_api"].post(
        f"/wards/{wb}/periods", {"start_date": "2027-05-03", "end_date": "2027-05-09"}
    )
    assert pb.status_code == 201, pb.text
    pb_id = pb.json()["id"]
    pa = ha_api.post(f"/wards/{wa}/periods", {"start_date": "2027-05-10", "end_date": "2027-05-16"})
    assert pa.status_code == 201, pa.text
    pa_id = pa.json()["id"]

    # Seed a roster version in source Ward B (matching SA1 code or empty is fine; use SA1 in WB)
    r_sb_match = env["hb_api"].post(
        f"/wards/{wb}/staff",
        {"code": "SA1", "employee_no": "EB999", "name": "同码对照", "labels": ["N2"]},
    )
    assert r_sb_match.status_code == 201, r_sb_match.text
    r_wb_ver = env["hb_api"].post(
        f"/wards/{wb}/periods/{pb_id}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "SB1": ["A", "A", "OFF", "A", "A", "OFF", "A"],
                "SA1": ["A", "A", "OFF", "A", "A", "OFF", "A"],
            },
        },
    )
    assert r_wb_ver.status_code == 201, r_wb_ver.text

    copy_key = f"copy-cw-{uuid.uuid4().hex[:8]}"
    copy_body = {
        "expected_version": 0,
        "source_ward_id": str(wb),
        "source_period_id": pb_id,
        "strategy": "override",
        "dry_run": False,
    }
    r_copy_ok = ha_api.post(
        f"/wards/{wa}/periods/{pa_id}/rosters/copy-from-week",
        copy_body,
        key=copy_key,
    )
    assert r_copy_ok.status_code == 201, r_copy_ok.text

    # Revoke cross-ward copy flag (keep read access on wb so request hits _authorize_copy)
    owner.execute(
        "UPDATE user_org_scope SET allow_cross_ward_copy = false WHERE id IN (%s, %s)",
        (grant_a, grant_b),
    )
    r_copy_replay = ha_api.post(
        f"/wards/{wa}/periods/{pa_id}/rosters/copy-from-week",
        copy_body,
        key=copy_key,
    )
    assert_problem(r_copy_replay, 403, "CROSS_WARD_COPY_FORBIDDEN")


def test_p1_04_sync_hospital_shift_template_localized_nursing_dept_scope_guard(
    owner: psycopg.Connection,
    app_dsn: str,
    client,
) -> None:
    """P1-02/P1-05 regression: sync_hospital_shift_template_to_wards rejects out-of-scope wards
    for localized nursing_dept (42501/403), restricts p_ward_ids=NULL to writable wards, and
    enforces pre-cache authorization on sync endpoint replay.
    """
    env = _seed_two_campus_world(owner, client, "P1-04模板同步越权医院")
    t, campus_a, wa, wb = env["tenant"], env["campus_a"], env["wa"], env["wb"]
    nd_tenant_api = env["nd_tenant_api"]
    nd_ca_api = Api(client, env["nd_ca_tok"])

    # Full nursing_dept creates a template and syncs it to both wa and wb
    r_tmpl = nd_tenant_api.post(
        "/hospital-shift-templates",
        {
            "code": "T_SYN",
            "display_name": "院级标准班",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
        },
    )
    assert r_tmpl.status_code == 201, r_tmpl.text
    tmpl_id = uuid.UUID(r_tmpl.json()["id"])

    r_sync_all = nd_tenant_api.post(
        f"/hospital-shift-templates/{tmpl_id}/sync",
        {"ward_ids": [str(wa), str(wb)]},
    )
    assert r_sync_all.status_code == 200, r_sync_all.text

    # 1. Localized Campus A nursing_dept cannot sync to Ward B (API + direct SQL 42501)
    assert_problem(
        nd_ca_api.post(
            f"/hospital-shift-templates/{tmpl_id}/sync",
            {"ward_ids": [str(wb)]},
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )

    nd_ca_ro = admin.create_user(owner, t, "本部只读护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_ca_ro, "campus", campus_a, "read")

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_nd_ca = load_principal(conn, env["nd_ca"])
            p_nd_ca_ro = load_principal(conn, nd_ca_ro)
        assert p_nd_ca is not None and p_nd_ca_ro is not None

        # Direct SQL with explicit out-of-scope Ward B -> 42501
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_wb,
            db.tx_for_principal(p_nd_ca) as conn,
        ):
            conn.execute(
                "SELECT * FROM sync_hospital_shift_template_to_wards(%s, %s)",
                (tmpl_id, [wb]),
            )
        assert exc_wb.value.sqlstate == "42501"

        # Direct SQL with p_ward_ids=NULL syncs ONLY Campus A writable wards (never Ward B)
        with db.tx_for_principal(p_nd_ca) as conn:
            rows = conn.execute(
                "SELECT ward_id, action FROM sync_hospital_shift_template_to_wards(%s, NULL)",
                (tmpl_id,),
            ).fetchall()
            assert {r["ward_id"] for r in rows} == {wa}

        # Read-only localized nursing_dept (zero write wards) with p_ward_ids=NULL -> 42501
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege) as exc_ro,
            db.tx_for_principal(p_nd_ca_ro) as conn,
        ):
            conn.execute(
                "SELECT * FROM sync_hospital_shift_template_to_wards(%s, NULL)",
                (tmpl_id,),
            )
        assert exc_ro.value.sqlstate == "42501"
    finally:
        db.close()

    # 2. Localized nursing_dept syncs Ward A, then scope revoked -> replay with same key is 403
    sync_key = f"tmpl-sync-{uuid.uuid4().hex[:8]}"
    r_ok = nd_ca_api.post(
        f"/hospital-shift-templates/{tmpl_id}/sync",
        {"ward_ids": [str(wa)]},
        key=sync_key,
    )
    assert r_ok.status_code == 200, r_ok.text

    owner.execute(
        "UPDATE user_org_scope SET revoked_at = now() WHERE tenant_id = %s AND user_id = %s",
        (t, env["nd_ca"]),
    )
    r_replay = nd_ca_api.post(
        f"/hospital-shift-templates/{tmpl_id}/sync",
        {"ward_ids": [str(wa)]},
        key=sync_key,
    )
    assert_problem(r_replay, 403, "ORG_SCOPE_FORBIDDEN")
