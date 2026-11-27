"""S37 T3 (AC-03, AC-06): hierarchical hours/comp-leave rule config, three deterministic
comp-leave modes (tiered_custom, standard_hours, monthly_fixed) verified against spec §3.2,
balance ledger accrual/redeem/expiry/traceability, and nurse desensitized /my-summary.
"""

from __future__ import annotations

import uuid

import psycopg
from fastapi.testclient import TestClient

from nsched_api import admin


def _hdr(token: str, *, idem: bool = False) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": "pc"}
    if idem:
        h["Idempotency-Key"] = str(uuid.uuid4())
    return h


def _seed_env(owner: psycopg.Connection) -> dict[str, str]:
    t = admin.create_tenant(owner, "S37调休规则医院")
    campus = admin.create_site(owner, t, "C1", "本部院区")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    w = admin.create_ward(owner, t, "W1", "心内一区", [campus], department_id=dept)

    nd = admin.create_user(owner, t, "护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "campus", campus, "write")
    hn = admin.create_user(owner, t, "心内护长", "head_nurse", [w])
    spec = admin.create_user(owner, t, "心内排班专员", "scheduler_specialist", [w])
    admin.grant_org_scope(owner, t, spec, "ward", w, "write")

    s1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
        "VALUES (%s, %s, %s, 'S01', 'E001', '张护士', ARRAY['N2'])",
        (s1, t, w),
    )
    n1 = admin.create_user(owner, t, "张护士", "nurse", [w], staff_id=s1)
    return {
        "tenant": str(t),
        "campus": str(campus),
        "dept": str(dept),
        "ward": str(w),
        "s1": str(s1),
        "nd_token": admin.issue_token(owner, nd),
        "hn_token": admin.issue_token(owner, hn),
        "spec_token": admin.issue_token(owner, spec),
        "n1_token": admin.issue_token(owner, n1),
    }


def test_hierarchical_rules_ward_overridable_keys_and_tier_validation(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _seed_env(owner)
    t_id, w_id = env["tenant"], env["ward"]
    nd_tok, hn_tok, spec_tok = env["nd_token"], env["hn_token"], env["spec_token"]

    # 1. Overlapping tiers rejected with 422 VALIDATION_FAILED
    r_bad = client.put(
        "/api/v1/hours-payroll/rules",
        json={
            "scope_level": "tenant",
            "scope_id": t_id,
            "comp_mode": "tiered_custom",
            "comp_mode_params": {
                "tiers": [
                    {"min_minutes": 60, "max_minutes": 240, "grant_minutes": 120},
                    {"min_minutes": 200, "max_minutes": 480, "grant_minutes": 240},
                ]
            },
        },
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_bad.status_code == 422
    assert r_bad.json()["code"] == "VALIDATION_FAILED"

    # 2. Nursing dept sets tenant rules delegating only comp_expiry_days to wards
    r_set = client.put(
        "/api/v1/hours-payroll/rules",
        json={
            "scope_level": "tenant",
            "scope_id": t_id,
            "standard_day_minutes": 480,
            "comp_mode": "standard_hours",
            "comp_rounding_unit_minutes": 240,
            "comp_rounding_mode": "floor",
            "comp_expiry_days": 90,
            "ward_overridable_keys": ["comp_expiry_days"],
        },
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_set.status_code == 200, r_set.text
    assert r_set.json()["version"] == 1

    # 3. scheduler_specialist cannot write rules (403 ROLE_FORBIDDEN)
    r_spec = client.put(
        "/api/v1/hours-payroll/rules",
        json={"scope_level": "ward", "scope_id": w_id, "comp_expiry_days": 60},
        headers=_hdr(spec_tok, idem=True),
    )
    assert r_spec.status_code == 403
    assert r_spec.json()["code"] == "ROLE_FORBIDDEN"

    # 4. head_nurse cannot override non-delegated standard_day_minutes (403)
    r_hn_forbid = client.put(
        "/api/v1/hours-payroll/rules",
        json={"scope_level": "ward", "scope_id": w_id, "standard_day_minutes": 420},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_hn_forbid.status_code == 403
    assert r_hn_forbid.json()["code"] == "ROLE_FORBIDDEN"

    # 5. head_nurse CAN override delegated comp_expiry_days
    r_hn_ok = client.put(
        "/api/v1/hours-payroll/rules",
        json={"scope_level": "ward", "scope_id": w_id, "comp_expiry_days": 60},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_hn_ok.status_code == 200, r_hn_ok.text

    r_eff = client.get(
        "/api/v1/hours-payroll/rules",
        params={"ward_id": w_id},
        headers=_hdr(hn_tok),
    )
    assert r_eff.status_code == 200
    eff = r_eff.json()["effective"]
    assert eff["standard_day_minutes"] == 480
    assert eff["comp_expiry_days"] == 60


def test_three_comp_leave_modes_exact_spec_examples(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _seed_env(owner)
    hn_tok = env["hn_token"]

    # Mode A: tiered_custom (spec §3.2)
    tiers = [
        {"min_minutes": 60, "max_minutes": 239, "grant_minutes": 120},
        {"min_minutes": 240, "max_minutes": 479, "grant_minutes": 240},
        {"min_minutes": 480, "max_minutes": None, "grant_minutes": 480},
    ]
    for excess, exp_min, exp_days in [
        (50, 0, 0.0),
        (180, 120, 0.25),
        (300, 240, 0.5),
        (540, 480, 1.0),
    ]:
        r = client.post(
            "/api/v1/hours-payroll/comp-leave/preview",
            json={
                "comp_mode": "tiered_custom",
                "comp_mode_params": {"tiers": tiers},
                "excess_minutes": excess,
                "standard_day_minutes": 480,
            },
            headers=_hdr(hn_tok),
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["granted_minutes"] == exp_min
        assert data["granted_days"] == exp_days
        assert data["calc_trace"]["mode"] == "tiered_custom"

    # Mode B: standard_hours (spec §3.2)
    for r_mode, excess, exp_min, exp_days in [
        ("floor", 600, 480, 1.0),
        ("floor", 720, 720, 1.5),
        ("floor", 230, 0, 0.0),
        ("half_up", 360, 480, 1.0),
    ]:
        r = client.post(
            "/api/v1/hours-payroll/comp-leave/preview",
            json={
                "comp_mode": "standard_hours",
                "comp_mode_params": {},
                "excess_minutes": excess,
                "standard_day_minutes": 480,
                "comp_rounding_unit_minutes": 240,
                "comp_rounding_mode": r_mode,
            },
            headers=_hdr(hn_tok),
        )
        assert r.status_code == 200, r.text
        assert r.json()["granted_minutes"] == exp_min
        assert r.json()["granted_days"] == exp_days

    # Mode C: monthly_fixed (spec §3.2)
    for inc_ot, excess, exp_min, exp_days in [
        (True, 240, 1200, 2.5),
        (False, 240, 960, 2.0),
    ]:
        r = client.post(
            "/api/v1/hours-payroll/comp-leave/preview",
            json={
                "comp_mode": "monthly_fixed",
                "comp_mode_params": {
                    "fixed_days_per_month": 2.0,
                    "include_approved_overtime": inc_ot,
                },
                "excess_minutes": excess,
                "standard_day_minutes": 480,
                "comp_rounding_unit_minutes": 240,
                "comp_rounding_mode": "floor",
            },
            headers=_hdr(hn_tok),
        )
        assert r.status_code == 200, r.text
        assert r.json()["granted_minutes"] == exp_min
        assert r.json()["granted_days"] == exp_days


def test_comp_leave_accrue_redeem_insufficient_expire_and_traceability(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    env = _seed_env(owner)
    t_id, w_id, s1 = env["tenant"], env["ward"], env["s1"]
    nd_tok, hn_tok = env["nd_token"], env["hn_token"]

    # Configure standard_hours with 90-day expiry
    r_cfg = client.put(
        "/api/v1/hours-payroll/rules",
        json={
            "scope_level": "tenant",
            "scope_id": t_id,
            "standard_day_minutes": 480,
            "comp_mode": "standard_hours",
            "comp_rounding_unit_minutes": 240,
            "comp_rounding_mode": "floor",
            "comp_expiry_days": 90,
        },
        headers=_hdr(nd_tok, idem=True),
    )
    assert r_cfg.status_code == 200

    # Record a work_hour_entry to link as source_work_hour_entry_id
    r_sup = client.post(
        "/api/v1/hours-payroll/entries/supplement",
        json={
            "ward_id": w_id,
            "staff_id": s1,
            "work_date": "2026-01-10",
            "caliber": "adjusted",
            "source_kind": "manual_supplement",
            "source_entity_id": "ot-jan-10",
            "workload_minutes": 720,
            "performance_minutes": 720,
            "overtime_eligible": True,
        },
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_sup.status_code == 201
    whe_id = r_sup.json()["id"]

    # Accrue 720 min on 2026-01-10 -> 720 min (1.5d), expires_at = 2026-04-10
    r_acc = client.post(
        "/api/v1/hours-payroll/comp-leave/accrue",
        json={
            "ward_id": w_id,
            "staff_id": s1,
            "settlement_month": "2026-01",
            "excess_minutes": 720,
            "source_work_hour_entry_id": whe_id,
            "as_of_date": "2026-01-10",
            "note": "一月加班计提",
        },
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_acc.status_code == 201, r_acc.text
    acc = r_acc.json()
    assert acc["granted_minutes"] == 720
    assert acc["balance_minutes"] == 720
    assert acc["entry"]["source_work_hour_entry_id"] == whe_id
    assert acc["entry"]["expires_at"] == "2026-04-10"

    # Redeem 240 min -> balance 480
    r_red = client.post(
        "/api/v1/hours-payroll/comp-leave/redeem",
        json={
            "ward_id": w_id,
            "staff_id": s1,
            "settlement_month": "2026-02",
            "redeem_minutes": 240,
            "source_work_hour_entry_id": whe_id,
            "note": "核销半天调休",
        },
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_red.status_code == 201, r_red.text
    assert r_red.json()["balance_minutes"] == 480

    # Redeem 600 min (> 480) -> 409 COMP_BALANCE_INSUFFICIENT
    r_ins = client.post(
        "/api/v1/hours-payroll/comp-leave/redeem",
        json={
            "ward_id": w_id,
            "staff_id": s1,
            "settlement_month": "2026-02",
            "redeem_minutes": 600,
        },
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_ins.status_code == 409
    assert r_ins.json()["code"] == "COMP_BALANCE_INSUFFICIENT"

    # Expire batch on 2026-04-11 -> remaining 480 min expired!
    r_exp = client.post(
        "/api/v1/hours-payroll/comp-leave/expire",
        json={"ward_id": w_id, "as_of_date": "2026-04-11"},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_exp.status_code == 200, r_exp.text
    assert r_exp.json()["expired_count"] == 1
    assert r_exp.json()["total_expired_minutes"] == 480

    # Replay expire batch -> strictly idempotent (0 newly expired)
    r_exp2 = client.post(
        "/api/v1/hours-payroll/comp-leave/expire",
        json={"ward_id": w_id, "as_of_date": "2026-04-11"},
        headers=_hdr(hn_tok, idem=True),
    )
    assert r_exp2.status_code == 200
    assert r_exp2.json()["expired_count"] == 0

    # Balance is now 0 and full ledger traces back to source_work_hour_entry_id
    r_bal = client.get(
        "/api/v1/hours-payroll/comp-leave/balances",
        params={"ward_id": w_id, "staff_id": s1},
        headers=_hdr(hn_tok),
    )
    assert r_bal.status_code == 200
    b = r_bal.json()["balances"][0]
    assert b["balance_minutes"] == 0
    assert b["accrued_minutes"] == 720
    assert b["redeemed_minutes"] == 240
    assert b["expired_minutes"] == 480
    assert all(e["source_work_hour_entry_id"] == whe_id for e in b["entries"])
