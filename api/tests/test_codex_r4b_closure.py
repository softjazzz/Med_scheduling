"""Codex Round-4 Batch R4-B closure regression suite (strict TDD red -> green).

Covers all 4 P1s + 1 P2 + migration 0028 upgrade/downgrade verification:
1. [P1-1] External support night allowance delta computes real Home-Ward authoritative unit
   price (not hardcoded 0), links traceable `roster_version` source entity, updates Month M+1
   payable claim on add/republish/remove, and reconciles net 0 on reversal.
2. [P1-2] Pre-0027 (`fede21b` / schema 0026) custom-key manual `actual_attendance` upgraded
   `0026 -> 0028` does NOT double-shift under `shift_end_date` (counts as 1 night, not 2),
   while preserving `0022 -> 0028` legacy dedup and post-0027 consecutive-night separation.
3. [P1-3] Legacy merged `org_assignment` + `specialist_delegation` rows preserve/restore the
   underlying `org_assignment` on upgrade to `0028`, and `/admin/specialist-grants` list &
   revoke strictly filter `grant_kind = 'specialist_delegation'`.
4. [P1-4] `external_support_staff_profiles(uuid)` returns `restriction_windows = []` after
   support grant revocation (including pregnancy windows added post-revocation) while keeping
   historical staff identity (`has_active_grant = false`).
5. [P2-2] Monthly Excel export returns authoritative `Content-Disposition` (with
   `Access-Control-Expose-Headers: Content-Disposition`) reflecting live publish state.
6. Clean `0028 -> 0027` downgrade and lossy downgrade guard for `roster_version` deltas.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from urllib.parse import unquote

import psycopg
import pytest
from alembic import command
from conftest import Api, assert_problem, privacy_settings
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.app import create_app
from nsched_api.auth import load_principal
from nsched_api.db import Database
from nsched_api.ids import uuid7
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster

API = "/api/v1"


def _hdr(token: str, *, idem: str | None = None, channel: str = "pc") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": channel}
    if idem is not None:
        h["Idempotency-Key"] = idem
    return h


def _seed_world(owner: psycopg.Connection, client: TestClient, name: str) -> dict:
    t = admin.create_tenant(owner, name)
    ca = admin.create_site(owner, t, "CA", "本部院区")
    cb = admin.create_site(owner, t, "CB", "分院院区")
    da = admin.create_department(owner, t, "DA", "内科大科", ca)
    db_d = admin.create_department(owner, t, "DB", "外科大科", cb)
    wa = admin.create_ward(owner, t, "WA", "心内一区", [ca], department_id=da)
    wb = admin.create_ward(owner, t, "WB", "心内二区", [ca], department_id=da)
    wc = admin.create_ward(owner, t, "WC", "神外一区", [cb], department_id=db_d)

    nd = admin.create_user(owner, t, "全院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "tenant", t, "write")
    dh_a = admin.create_user(owner, t, "内科科护长", "dept_head_nurse")
    dh_a_grant = admin.grant_org_scope(owner, t, dh_a, "department", da, "write")
    ha = admin.create_user(owner, t, "心内一护长", "head_nurse", [wa])
    hb = admin.create_user(owner, t, "心内二护长", "head_nurse", [wb])
    hc = admin.create_user(owner, t, "神外一护长", "head_nurse", [wc])

    nd_tok = admin.issue_token(owner, nd)
    dh_a_tok = admin.issue_token(owner, dh_a)
    ha_tok = admin.issue_token(owner, ha)
    hb_tok = admin.issue_token(owner, hb)
    hc_tok = admin.issue_token(owner, hc)

    nd_api = Api(client, nd_tok)
    dh_a_api = Api(client, dh_a_tok)
    ha_api = Api(client, ha_tok)
    hb_api = Api(client, hb_tok)
    hc_api = Api(client, hc_tok)

    night_shift = {**N, "is_night": True, "night_allowance_eligible": True}
    for api_obj, wid in ((ha_api, wa), (hb_api, wb), (hc_api, wc)):
        for shift in (A, night_shift, OFF):
            r = api_obj.post(f"/wards/{wid}/shift-types", shift)
            assert r.status_code == 201, r.text

    sa1 = ha_api.post(
        f"/wards/{wa}/staff",
        {
            "code": "SA1",
            "employee_no": "EA001",
            "name": "陈心内一",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    sb1 = hb_api.post(
        f"/wards/{wb}/staff",
        {
            "code": "SB1",
            "employee_no": "EB001",
            "name": "林心内二",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()

    return {
        "tenant": t,
        "ca": ca,
        "cb": cb,
        "da": da,
        "db": db_d,
        "wa": wa,
        "wb": wb,
        "wc": wc,
        "nd": nd,
        "dh_a": dh_a,
        "dh_a_grant": dh_a_grant,
        "ha": ha,
        "hb": hb,
        "hc": hc,
        "nd_tok": nd_tok,
        "dh_a_tok": dh_a_tok,
        "ha_tok": ha_tok,
        "hb_tok": hb_tok,
        "nd_api": nd_api,
        "dh_a_api": dh_a_api,
        "ha_api": ha_api,
        "hb_api": hb_api,
        "hc_api": hc_api,
        "sa1_id": uuid.UUID(sa1["id"]),
        "sb1_id": uuid.UUID(sb1["id"]),
    }


def _settle_ward_month(
    owner: psycopg.Connection,
    ward_api: Api,
    nd_api: Api,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    staff_id: uuid.UUID,
    actor_id: uuid.UUID,
    month: str,
    seed_date: str,
    seed_key: str,
) -> dict:
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, 'plan', 'published_plan', 'seed-settle', "
        "%s, 'N', 480, 480, true, true, %s)",
        (uuid7(), tenant_id, ward_id, staff_id, ward_id, seed_date, month, seed_key, actor_id),
    )
    claim = ward_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(ward_id), "settlement_month": month},
    )
    assert claim.status_code == 200, claim.text
    cid = claim.json()["id"]
    assert (
        ward_api.post(
            f"/hours-payroll/night-claims/{cid}/submit", {"expected_version": 1}
        ).status_code
        == 200
    )
    assert (
        nd_api.post(
            f"/hours-payroll/night-claims/{cid}/approve", {"expected_version": 2}
        ).status_code
        == 200
    )
    r_settle = nd_api.post(f"/hours-payroll/night-claims/{cid}/settle", {"expected_version": 3})
    assert r_settle.status_code == 200, r_settle.text
    return r_settle.json()


def _publish_host_version(
    owner: psycopg.Connection,
    host_api: Api,
    *,
    tenant_id: uuid.UUID,
    host_ward_id: uuid.UUID,
    period_id: uuid.UUID,
    version: int,
    actor_id: uuid.UUID,
    ext_assignment: dict | None,
) -> uuid.UUID:
    assignments: list[dict] = [
        {
            "assignment_id": f"local-sb1-v{version}-0810",
            "staff": "SB1",
            "date": "2026-08-10",
            "slot": "primary",
            "shift_code": "A",
            "paid_minutes": 480,
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
        *[
            {
                "assignment_id": f"local-sb1-v{version}-08{day:02d}",
                "staff": "SB1",
                "date": f"2026-08-{day:02d}",
                "slot": "primary",
                "shift_code": "OFF",
                "paid_minutes": 0,
                "segments": [],
            }
            for day in range(11, 17)
        ],
    ]
    if ext_assignment is not None:
        assignments.append(ext_assignment)

    rv_id = uuid7()
    auth = (
        Jsonb(
            {
                "base_version": version - 1,
                "assignments": [
                    {"staff": "SA1", "date": "2026-08-10", "slot": "primary"},
                    {"staff": "SB1", "date": "2026-08-10", "slot": "primary"},
                ],
            }
        )
        if version > 1
        else None
    )
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, change_authorization, created_by) VALUES "
        "(%s, %s, %s, %s, %s, 'joint_solve', %s, %s, 0, 0, 0, 0, true, %s, %s)",
        (
            rv_id,
            tenant_id,
            host_ward_id,
            period_id,
            version,
            Jsonb({"SB1": ["A", "OFF", "OFF", "OFF", "OFF", "OFF", "OFF"]}),
            Jsonb(assignments),
            auth,
            actor_id,
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = %s, version = version + 1 WHERE id = %s",
        (version, period_id),
    )
    pub = host_api.post(
        f"/wards/{host_ward_id}/periods/{period_id}/publish",
        {"expected_version": version, "version": version},
    )
    assert pub.status_code == 200, pub.text
    return rv_id


# ---------------------------------------------------------------------------
# 1. [P1-1] External Support Night Allowance Delta Amount & Traceable Source
# ---------------------------------------------------------------------------


def test_r4b_p1_1_external_support_night_delta_amount_and_traceable_roster_version(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """P1-1: Settled Home Ward A with non-zero unit price (8000 cents at dept level overriding
    5000 tenant default):
    1. Host Ward B publishes v1 assigning Ward A nurse SA1 to night shift N:
       - settlement_delta_record records delta_night_count=+1, delta_amount_cents=+8000,
         original_record_kind='roster_version', original_record_id == v1 roster_version.id!
       - Home Ward A Month M+1 payable claim increases by exact +8000 cents!
    2. Host Ward B republishes v2 removing SA1's night shift:
       - New delta records delta_night_count=-1, delta_amount_cents=-8000,
         original_record_kind='roster_version', original_record_id == v2 roster_version.id!
       - Net delta is 0 nights & 0 cents, and Home Ward A Month M+1 claim returns to baseline
         both immediately on the existing draft claim and after regeneration!
    """
    env = _seed_world(owner, client, "R4B外援夜班费差额医院")
    t, da, wa, wb = env["tenant"], env["da"], env["wa"], env["wb"]
    sa1_id = env["sa1_id"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]
    nd_api: Api = env["nd_api"]

    # Tenant fallback = 5000 cents; Home Ward A's department DA = 8000 cents (¥80)
    assert (
        client.post(
            f"{API}/hours-payroll/night-standards",
            headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "tenant",
                "scope_id": str(t),
                "shift_code": "N",
                "staff_level": "*",
                "unit_amount_cents": 5000,
                "effective_from": "2026-01-01",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"{API}/hours-payroll/night-standards",
            headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
            json={
                "scope_level": "department",
                "scope_id": str(da),
                "shift_code": "N",
                "staff_level": "N2",
                "unit_amount_cents": 8000,
                "effective_from": "2026-01-01",
            },
        ).status_code
        == 201
    )

    # Grant SA1 (home=WA) to support Host Ward B (WB)
    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, da, sa1_id, wa, wb, env["nd"]),
    )

    # Settle Home Ward A for Month M = 2026-08 (1 baseline night = 8000 cents)
    settled_aug = _settle_ward_month(
        owner,
        ha_api,
        nd_api,
        tenant_id=t,
        ward_id=wa,
        staff_id=sa1_id,
        actor_id=env["ha"],
        month="2026-08",
        seed_date="2026-08-05",
        seed_key="r4b-aug-seed",
    )
    assert settled_aug["total_payable_amount_cents"] == 8000

    # Seed 1 baseline night in Month M+1 = 2026-09 (baseline payable = 8000 cents)
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-09-05', '2026-09', 'plan', 'published_plan', "
        "'seed-sep', 'r4b-sep-seed', 'N', 480, 480, true, true, %s)",
        (uuid7(), t, wa, sa1_id, wa, env["ha"]),
    )

    # Open Host Ward B period in 2026-08
    p_b = hb_api.post(
        f"/wards/{wb}/periods",
        {"start_date": "2026-08-10", "end_date": "2026-08-16"},
    ).json()
    p_b_id = uuid.UUID(p_b["id"])

    # Step 1: Publish v1 assigning SA1 a night shift N on 2026-08-10
    v1_rv_id = _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_b_id,
        version=1,
        actor_id=env["hb"],
        ext_assignment={
            "assignment_id": "r4b-ext-sa1-v1",
            "staff": "SA1",
            "staff_id": str(sa1_id),
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": "2026-08-10",
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "paid_minutes": 480,
            "segments": [{"start": "22:00", "end": "06:00"}],
        },
    )

    deltas_v1 = owner.execute(
        "SELECT original_record_kind, original_record_id, delta_night_count, delta_amount_cents, "
        "original_month, target_month "
        "FROM settlement_delta_record WHERE tenant_id = %s AND ward_id = %s "
        "ORDER BY created_at ASC, id ASC",
        (t, wa),
    ).fetchall()
    assert len(deltas_v1) == 1
    kind1, rec_id1, d_night1, d_amt1, orig_m1, tgt_m1 = deltas_v1[0]
    assert kind1 == "roster_version"
    assert rec_id1 == v1_rv_id
    assert d_night1 == 1
    assert d_amt1 == 8000
    assert (orig_m1, tgt_m1) == ("2026-08", "2026-09")

    # Verify original_record_id resolves directly to the originating published roster_version row!
    rv_lookup = owner.execute(
        "SELECT id, period_id, version FROM roster_version WHERE id = %s",
        (rec_id1,),
    ).fetchone()
    assert rv_lookup == (v1_rv_id, p_b_id, 1)

    # Home Ward A generates Month M+1 (2026-09) night allowance claim: baseline 8000 + delta 8000!
    sep_claim_v1 = ha_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa), "settlement_month": "2026-09"},
    )
    assert sep_claim_v1.status_code == 200, sep_claim_v1.text
    sep_v1_body = sep_claim_v1.json()
    sep_claim_id = sep_v1_body["id"]
    assert sep_v1_body["total_base_amount_cents"] == 8000
    assert sep_v1_body["total_delta_amount_cents"] == 8000
    assert sep_v1_body["total_payable_amount_cents"] == 16000

    # Step 2: Host Ward B republishes v2 removing SA1's night shift
    v2_rv_id = _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_b_id,
        version=2,
        actor_id=env["hb"],
        ext_assignment=None,
    )

    deltas_v2 = owner.execute(
        "SELECT original_record_kind, original_record_id, delta_night_count, delta_amount_cents "
        "FROM settlement_delta_record WHERE tenant_id = %s AND ward_id = %s "
        "ORDER BY created_at ASC, id ASC",
        (t, wa),
    ).fetchall()
    assert deltas_v2 == [
        ("roster_version", v1_rv_id, 1, 8000),
        ("roster_version", v2_rv_id, -1, -8000),
    ]
    assert sum(r[2] for r in deltas_v2) == 0
    assert sum(r[3] for r in deltas_v2) == 0

    # Existing Month M+1 draft claim reflects exact net 0 immediately (even before regenerate)!
    sep_detail = ha_api.get(f"/hours-payroll/night-claims/{sep_claim_id}")
    assert sep_detail.status_code == 200, sep_detail.text
    assert sep_detail.json()["total_delta_amount_cents"] == 0
    assert sep_detail.json()["total_payable_amount_cents"] == 8000

    # Regenerating Month M+1 claim also returns exact baseline 8000 cents!
    sep_claim_v2 = ha_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa), "settlement_month": "2026-09"},
    )
    assert sep_claim_v2.status_code == 200, sep_claim_v2.text
    assert sep_claim_v2.json()["total_delta_amount_cents"] == 0
    assert sep_claim_v2.json()["total_payable_amount_cents"] == 8000

    # Step 3: Also verify pre-settlement booking reversed post-settlement (v1 before settle ->
    # A settles paying 8000 -> v2 removes night -> delta=-1 night & -8000 cents!)
    p_b2 = hb_api.post(
        f"/wards/{wb}/periods",
        {"start_date": "2026-11-09", "end_date": "2026-11-15"},
    ).json()
    p_b2_id = uuid.UUID(p_b2["id"])
    # Publish v1 in open 2026-11 with SA1 on night N (writes work_hour_entry directly)
    rv_nov_v1 = uuid7()
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) VALUES "
        "(%s, %s, %s, %s, 1, 'joint_solve', %s, %s, 0, 0, 0, 0, true, %s)",
        (
            rv_nov_v1,
            t,
            wb,
            p_b2_id,
            Jsonb({"SB1": ["A", "OFF", "OFF", "OFF", "OFF", "OFF", "OFF"]}),
            Jsonb(
                [
                    {
                        "assignment_id": "nov-local-sb1-v1",
                        "staff": "SB1",
                        "date": "2026-11-09",
                        "slot": "primary",
                        "shift_code": "A",
                        "paid_minutes": 480,
                        "segments": [{"start": "08:00", "end": "16:00"}],
                    },
                    *[
                        {
                            "assignment_id": f"nov-local-sb1-v1-11{day:02d}",
                            "staff": "SB1",
                            "date": f"2026-11-{day:02d}",
                            "slot": "primary",
                            "shift_code": "OFF",
                            "paid_minutes": 0,
                            "segments": [],
                        }
                        for day in range(10, 16)
                    ],
                    {
                        "assignment_id": "nov-ext-sa1-v1",
                        "staff": "SA1",
                        "staff_id": str(sa1_id),
                        "home_ward_id": str(wa),
                        "is_external_support": True,
                        "date": "2026-11-09",
                        "slot": "primary",
                        "shift_code": "N",
                        "is_night": True,
                        "paid_minutes": 480,
                        "segments": [{"start": "22:00", "end": "06:00"}],
                    },
                ]
            ),
            env["hb"],
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, version = version + 1 WHERE id = %s",
        (p_b2_id,),
    )
    assert (
        hb_api.post(
            f"/wards/{wb}/periods/{p_b2_id}/publish",
            {"expected_version": 1, "version": 1},
        ).status_code
        == 200
    )
    # Settle Home Ward A for 2026-11 (includes SA1's home seed + external support night = 16000)
    settled_nov = _settle_ward_month(
        owner,
        ha_api,
        nd_api,
        tenant_id=t,
        ward_id=wa,
        staff_id=sa1_id,
        actor_id=env["ha"],
        month="2026-11",
        seed_date="2026-11-02",
        seed_key="r4b-nov-seed",
    )
    assert settled_nov["total_payable_amount_cents"] == 16000
    # Republish v2 in open Ward B removing SA1's 2026-11-09 night shift -> -8000 delta to 2026-12!
    rv_nov_v2 = uuid7()
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, change_authorization, created_by) VALUES "
        "(%s, %s, %s, %s, 2, 'joint_solve', %s, %s, 0, 0, 0, 0, true, %s, %s)",
        (
            rv_nov_v2,
            t,
            wb,
            p_b2_id,
            Jsonb({"SB1": ["A", "OFF", "OFF", "OFF", "OFF", "OFF", "OFF"]}),
            Jsonb(
                [
                    {
                        "assignment_id": "nov-local-sb1-v2",
                        "staff": "SB1",
                        "date": "2026-11-09",
                        "slot": "primary",
                        "shift_code": "A",
                        "paid_minutes": 480,
                        "segments": [{"start": "08:00", "end": "16:00"}],
                    },
                    *[
                        {
                            "assignment_id": f"nov-local-sb1-v2-11{day:02d}",
                            "staff": "SB1",
                            "date": f"2026-11-{day:02d}",
                            "slot": "primary",
                            "shift_code": "OFF",
                            "paid_minutes": 0,
                            "segments": [],
                        }
                        for day in range(10, 16)
                    ],
                ]
            ),
            Jsonb(
                {
                    "base_version": 1,
                    "assignments": [{"staff": "SA1", "date": "2026-11-09", "slot": "primary"}],
                }
            ),
            env["hb"],
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 2, version = version + 1 WHERE id = %s",
        (p_b2_id,),
    )
    assert (
        hb_api.post(
            f"/wards/{wb}/periods/{p_b2_id}/publish",
            {"expected_version": 2, "version": 2},
        ).status_code
        == 200
    )
    nov_deltas = owner.execute(
        "SELECT original_record_kind, original_record_id, delta_night_count, delta_amount_cents, "
        "target_month FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-11'",
        (t, wa),
    ).fetchall()
    assert nov_deltas == [("roster_version", rv_nov_v2, -1, -8000, "2026-12")]


# ---------------------------------------------------------------------------
# 2. [P1-2] Pre-0027 (fede21b / 0026) Custom-Key Manual actual_attendance
# ---------------------------------------------------------------------------


def test_r4b_p1_2_fede21b_0026_custom_key_manual_actual_attendance_upgrade_no_double_shift(
    cluster: LocalCluster,
) -> None:
    """P1-2: On an isolated 0026 DB, insert manual actual_attendance with custom idempotency_key
    using fede21b's exact public API columns (work_date = attributed_date) alongside published_plan
    for the same night (both intra-month and cross-month), upgrade 0026 -> 0028, and assert
    night count == 1 per night (1 x unit price) without breaking 0022 legacy or consecutive nights.
    """
    dbname = f"r4b_p1_2_mig26_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0026")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R4B_0026自定义幂等升级医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "护长", "head_nurse", [wa])
            sa1_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '张一', ARRAY['N2'])",
                (sa1_id, t, wa),
            )
            # Configure shift_end_date rule + 8000-cent night allowance standard at 0026
            conn.execute(
                "INSERT INTO hours_comp_rule_config "
                "(id, tenant_id, scope_level, scope_id, cross_midnight_attribution, updated_by) "
                "VALUES (%s, %s, 'tenant', %s, 'shift_end_date', %s)",
                (uuid7(), t, t, nd),
            )
            conn.execute(
                "INSERT INTO night_allowance_standard "
                "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, "
                "unit_amount_cents, effective_from, active, version, created_by, updated_by) "
                "VALUES (%s, %s, 'tenant', %s, 'N', '*', 8000, '2026-01-01', true, 1, %s, %s)",
                (uuid7(), t, t, nd, nd),
            )
            # Seed fede21b (0026) rows covering ALL 3 upgraded 0026 -> 0028 cases:
            # 1) Same-night intra-month (2026-06-10) & cross-month (2026-05-31):
            #    published_plan stores shift_start_date; fede21b manual actual_attendance stores
            #    attr_date (+1 day) with a custom idempotency_key -> 1 night each!
            # 2) 2 consecutive PLANNED nights (2026-06-18 & 2026-06-19 plans + fede21b custom-key
            #    actual for 06-18 stored at work_date=06-19) -> MUST stay 2 nights (NOT 1)!
            # 3) UNPLANNED manual actual (2026-06-24->06-25, stored work_date=2026-06-25) +
            #    PLANNED night (2026-06-25->06-26, stored work_date=2026-06-25) -> MUST stay
            #    2 nights (NOT collapsed into 1)!
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
                "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
                "is_cross_midnight, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-10', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-11', '2026-06', 'actual', 'actual_attendance', "
                "'manual-ext-0610', 'custom-fede21b-key-0610', 'N', 480, 480, "
                "true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-05-31', '2026-06', 'plan', 'published_plan', 'p-may', "
                "'plan:p-may:v1:SA1:2026-05-31', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-01', '2026-06', 'actual', 'actual_attendance', "
                "'manual-ext-0531', 'custom-fede21b-key-0531', 'N', 480, 480, "
                "true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-18', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-18', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-19', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-19', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-19', '2026-06', 'actual', 'actual_attendance', "
                "'manual-consec-0618', 'custom-fede21b-consec-0618', 'N', 480, 480, "
                "true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-25', '2026-06', 'actual', 'actual_attendance', "
                "'manual-unplanned-0624', 'custom-fede21b-unplanned-0624', 'N', 480, 480, "
                "true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-25', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-25', 'N', 480, 480, true, true, true, %s)",
                (
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                ),
            )
            ha_tok = admin.issue_token(conn, ha)

        # Upgrade 0026 -> 0028
        migrate.upgrade(owner_url, "0028")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0028",)
            flags = dict(
                conn.execute(
                    "SELECT idempotency_key, work_date_attributed FROM work_hour_entry "
                    "WHERE idempotency_key IN ("
                    "'custom-fede21b-key-0610', 'custom-fede21b-key-0531', "
                    "'custom-fede21b-consec-0618', 'custom-fede21b-unplanned-0624')"
                ).fetchall()
            )
            assert flags["custom-fede21b-key-0610"] is True
            assert flags["custom-fede21b-key-0531"] is True
            assert flags["custom-fede21b-consec-0618"] is True
            assert flags["custom-fede21b-unplanned-0624"] is True

        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            ha_api = Api(tc, ha_tok)
            r_claim = ha_api.post(
                "/hours-payroll/night-claims/generate",
                {"ward_id": str(wa), "settlement_month": "2026-06"},
            )
            assert r_claim.status_code == 200, r_claim.text
            # Total = 1 (06-10) + 1 (05-31) + 2 (06-18 & 06-19) + 2 (06-24 unplanned & 06-25) = 6!
            assert r_claim.json()["total_night_count"] == 6, r_claim.json()
            assert r_claim.json()["total_base_amount_cents"] == 48000

            # Post-0028 consecutive nights (unplanned June 14 manual actual + planned June 15)
            # MUST still count as 2 separate nights (total -> 8)!
            with psycopg.connect(owner_dsn, autocommit=True) as conn:
                conn.execute(
                    "INSERT INTO work_hour_entry "
                    "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, "
                    "settlement_month, caliber, source_kind, source_entity_id, idempotency_key, "
                    "shift_code, workload_minutes, performance_minutes, is_night, "
                    "night_allowance_eligible, is_cross_midnight, created_by) VALUES "
                    "(%s, %s, %s, %s, %s, '2026-06-15', '2026-06', 'plan', 'published_plan', "
                    "'p-jun', 'plan:p-jun:v1:SA1:2026-06-15', 'N', 480, 480, true, true, true, %s)",
                    (uuid7(), t, wa, sa1_id, wa, ha),
                )
            r_sup = ha_api.post(
                "/hours-payroll/entries/supplement",
                {
                    "ward_id": str(wa),
                    "staff_id": str(sa1_id),
                    "work_date": "2026-06-14",
                    "caliber": "actual",
                    "source_kind": "actual_attendance",
                    "source_entity_id": "post-0028-consec",
                    "shift_code": "N",
                    "workload_minutes": 480,
                    "performance_minutes": 480,
                    "is_night": True,
                    "night_allowance_eligible": True,
                    "is_cross_midnight": True,
                    "idempotency_key": "custom-post0028-0614",
                },
            )
            assert r_sup.status_code == 201, r_sup.text
            r_claim2 = ha_api.post(
                "/hours-payroll/night-claims/generate",
                {"ward_id": str(wa), "settlement_month": "2026-06"},
            )
            assert r_claim2.status_code == 200, r_claim2.text
            assert r_claim2.json()["total_night_count"] == 8
            assert r_claim2.json()["total_base_amount_cents"] == 64000
    finally:
        cluster.drop_database(dbname)


def test_r4b_p1_2_legacy_0022_unattributed_manual_actual_still_dedups_to_one(
    cluster: LocalCluster,
) -> None:
    """P1-2 regression guard: True pre-fede21b (0022) unattributed manual actual_attendance
    (work_date=2026-06-10 alongside published_plan 2026-06-10) upgraded 0022 -> 0028 STILL
    deduplicates cleanly to 1 night.
    """
    dbname = f"r4b_p1_2_mig22_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0022")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R4B_0022存量去重医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "护长", "head_nurse", [wa])
            sa1_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '张一', ARRAY['N2'])",
                (sa1_id, t, wa),
            )
            conn.execute(
                "INSERT INTO hours_comp_rule_config "
                "(id, tenant_id, scope_level, scope_id, cross_midnight_attribution, updated_by) "
                "VALUES (%s, %s, 'tenant', %s, 'shift_end_date', %s)",
                (uuid7(), t, t, nd),
            )
            conn.execute(
                "INSERT INTO night_allowance_standard "
                "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, "
                "unit_amount_cents, effective_from, active, version, created_by, updated_by) "
                "VALUES (%s, %s, 'tenant', %s, 'N', '*', 8000, '2026-01-01', true, 1, %s, %s)",
                (uuid7(), t, t, nd, nd),
            )
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
                "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
                "is_cross_midnight, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-10', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'actual', 'actual_attendance', "
                "'leg-0610', 'legacy-0022-custom-0610', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-05-31', '2026-06', 'plan', 'published_plan', 'p-may', "
                "'plan:p-may:v1:SA1:2026-05-31', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-05-31', '2026-06', 'actual', 'actual_attendance', "
                "'leg-0531', 'legacy-0022-custom-0531', 'N', 480, 480, true, true, true, %s)",
                (
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    wa,
                    ha,
                ),
            )
            ha_tok = admin.issue_token(conn, ha)

        migrate.upgrade(owner_url, "0028")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            flags22 = dict(
                conn.execute(
                    "SELECT idempotency_key, work_date_attributed FROM work_hour_entry "
                    "WHERE idempotency_key IN ("
                    "'legacy-0022-custom-0610', 'legacy-0022-custom-0531')"
                ).fetchall()
            )
            assert flags22["legacy-0022-custom-0610"] is False
            assert flags22["legacy-0022-custom-0531"] is False

        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            r_claim = Api(tc, ha_tok).post(
                "/hours-payroll/night-claims/generate",
                {"ward_id": str(wa), "settlement_month": "2026-06"},
            )
            assert r_claim.status_code == 200, r_claim.text
            # 1 night for June 10 + 1 night for May 31 = 2 (neither doubled!)
            assert r_claim.json()["total_night_count"] == 2
            assert r_claim.json()["total_base_amount_cents"] == 16000
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 3. [P1-3] Legacy Merged org_assignment + specialist_delegation & Filter
# ---------------------------------------------------------------------------


def test_r4b_p1_3_legacy_merged_org_assignment_and_delegation_grant_kind_filter(
    cluster: LocalCluster,
) -> None:
    """P1-3 end-to-end:
    - Existing org_assignment (in 0022 legacy state) -> same-scope delegation merged onto the
      same row (with specialist.grant audit record) -> upgrade 0022 -> 0028:
      1. Underlying org_assignment is restored alongside the specialist_delegation row
         (for both dept_head_nurse on department AND head_nurse on home ward), while foreign
         delegations stay strictly specialist_delegation (zero pregnancy leak!).
      2. GET /admin/specialist-grants lists ONLY specialist_delegation rows, NEVER org_assignment.
      3. POST /admin/specialist-grants/{deleg_id}/revoke revokes delegation while org_assignment
         remains active (preserving home pregnancy/department access).
      4. POST /admin/specialist-grants/{org_assignment_id}/revoke is REJECTED (404)!
    """
    dbname = f"r4b_p1_3_mig_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0022")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R4B合并授权恢复医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            cb = admin.create_site(conn, t, "CB", "分院院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            db_d = admin.create_department(conn, t, "DB", "外科大科", cb)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            wb = admin.create_ward(conn, t, "WB", "神外一区", [cb], department_id=db_d)

            nd = admin.create_user(conn, t, "全院护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")

            # dept_head_nurse with home org_assignment on DA that got merged with a same-scope
            # specialist delegation (allow_cross_ward_copy=true + specialist.grant audit event)
            dh_a = admin.create_user(conn, t, "内科科护长", "dept_head_nurse")
            dh_merged_id = admin.grant_org_scope(
                conn, t, dh_a, "department", da, "write", allow_cross_ward_copy=True, granted_by=nd
            )
            # Also a foreign delegation on DB (MUST NOT become org_assignment!)
            dh_foreign_id = admin.grant_org_scope(
                conn, t, dh_a, "department", db_d, "write", granted_by=nd
            )
            conn.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'specialist.grant', 'user', %s, %s, 'r4b-merge-dh')",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_a),
                    Jsonb({"grant_ids": [str(dh_merged_id), str(dh_foreign_id)]}),
                ),
            )

            # head_nurse with home ward WA in user_ward + org_assignment row merged with delegation
            ha = admin.create_user(conn, t, "心内护长", "head_nurse", [wa])
            ha_merged_id = admin.grant_org_scope(
                conn, t, ha, "ward", wa, "write", allow_cross_ward_copy=True, granted_by=nd
            )
            conn.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'specialist.grant', 'user', %s, %s, 'r4b-merge-ha')",
                (uuid7(), t, nd, str(ha), Jsonb({"grant_ids": [str(ha_merged_id)]})),
            )

            nd_tok = admin.issue_token(conn, nd)

        # Upgrade 0022 -> 0028
        migrate.upgrade(owner_url, "0028")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0028",)
            # Verify restored org_assignment coexists with specialist_delegation for dh_a on DA
            dh_da_rows = conn.execute(
                "SELECT id, grant_kind, allow_cross_ward_copy, revoked_at "
                "FROM user_org_scope "
                "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                "ORDER BY grant_kind",
                (dh_a, da),
            ).fetchall()
            assert len(dh_da_rows) == 2, dh_da_rows
            dh_org_row = next(r for r in dh_da_rows if r[1] == "org_assignment")
            dh_deleg_row = next(r for r in dh_da_rows if r[1] == "specialist_delegation")
            assert dh_org_row[3] is None and dh_org_row[2] is False
            assert dh_deleg_row[0] == dh_merged_id and dh_deleg_row[3] is None

            # Foreign DB stays strictly specialist_delegation (1 row, zero org_assignment!)
            dh_db_rows = conn.execute(
                "SELECT id, grant_kind FROM user_org_scope "
                "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s",
                (dh_a, db_d),
            ).fetchall()
            assert dh_db_rows == [(dh_foreign_id, "specialist_delegation")]

            # Head nurse WA also restored org_assignment alongside specialist_delegation
            ha_wa_rows = conn.execute(
                "SELECT id, grant_kind, revoked_at FROM user_org_scope "
                "WHERE user_id = %s AND scope_level = 'ward' AND scope_id = %s "
                "ORDER BY grant_kind",
                (ha, wa),
            ).fetchall()
            assert len(ha_wa_rows) == 2, ha_wa_rows
            ha_org_id = next(r[0] for r in ha_wa_rows if r[1] == "org_assignment")

        # Verify API list & revoke enforce grant_kind = 'specialist_delegation'
        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            nd_api = Api(tc, nd_tok)
            dh_list = nd_api.get("/admin/specialist-grants", params={"user_id": str(dh_a)})
            assert dh_list.status_code == 200, dh_list.text
            listed_dh_ids = {g["id"] for g in dh_list.json()}
            assert listed_dh_ids == {str(dh_merged_id), str(dh_foreign_id)}
            assert str(dh_org_row[0]) not in listed_dh_ids

            # Revoke the specialist delegation -> succeeds, org_assignment remains active!
            r_rev = nd_api.post(f"/admin/specialist-grants/{dh_merged_id}/revoke", {})
            assert r_rev.status_code == 200, r_rev.text

            # Attempting to revoke the org_assignment ID via specialist-grants revoke -> REJECTED!
            assert_problem(
                nd_api.post(f"/admin/specialist-grants/{dh_org_row[0]}/revoke", {}),
                404,
                "GRANT_NOT_FOUND",
            )
            assert_problem(
                nd_api.post(f"/admin/specialist-grants/{ha_org_id}/revoke", {}),
                404,
                "GRANT_NOT_FOUND",
            )

        # Verify principal scopes: dh_a STILL has DA org_assignment + WA pregnancy read,
        # NEVER WB pregnancy read!
        db = Database(app_dsn)
        db.open()
        try:
            with db.tx() as c:
                p_dh = load_principal(c, dh_a)
            assert p_dh is not None
            assert wa in p_dh.write_ward_ids
            assert wa in p_dh.pregnancy_read_ward_ids
            assert wb not in p_dh.pregnancy_read_ward_ids
        finally:
            db.close()
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 4. [P1-4] Privacy Filter on external_support_staff_profiles After Revocation
# ---------------------------------------------------------------------------


def test_r4b_p1_4_external_support_staff_profiles_hides_restriction_windows_after_revocation(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """P1-4: Revoke nurse's support grant to Ward B, register a NEW pregnancy window on Home
    Ward A after revocation, then call external_support_staff_profiles(ward_b) as Ward B:
    - Historical staff identity row IS returned (has_active_grant = False)
    - restriction_windows == [] (neither old nor post-revocation pregnancy window is leaked!).
    """
    env = _seed_world(owner, client, "R4B外援孕哺撤销隐私医院")
    t, da, wa, wb = env["tenant"], env["da"], env["wa"], env["wb"]
    sa1_id = env["sa1_id"]
    ha_api: Api = env["ha_api"]
    hb_user = env["hb"]

    support_id = uuid7()
    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (support_id, t, da, sa1_id, wa, wb, env["nd"]),
    )

    today = date.today()
    # Window 1 registered while grant is active
    r_p1 = ha_api.post(
        f"/wards/{wa}/staff/{sa1_id}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": (today - timedelta(days=5)).isoformat(),
            "end_date": (today + timedelta(days=30)).isoformat(),
        },
    )
    assert r_p1.status_code == 201, r_p1.text

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as c:
            p_hb = load_principal(c, hb_user)
        assert p_hb is not None

        # Active grant: Ward B sees SA1 with has_active_grant=True and 1 restriction window
        with db.tx_for_principal(p_hb) as c:
            rows_active = c.execute(
                "SELECT staff_id, has_active_grant, restriction_windows "
                "FROM external_support_staff_profiles(%s)",
                (wb,),
            ).fetchall()
        assert len(rows_active) == 1
        assert rows_active[0]["staff_id"] == sa1_id
        assert rows_active[0]["has_active_grant"] is True
        assert len(rows_active[0]["restriction_windows"]) == 1

        # Revoke support grant to Ward B, then register a NEW pregnancy window on Home Ward A!
        owner.execute(
            "UPDATE staff_support_ward SET revoked_at = now() WHERE id = %s",
            (support_id,),
        )
        r_p2 = ha_api.post(
            f"/wards/{wa}/staff/{sa1_id}/pregnancy-lactation",
            {
                "status_type": "lactation",
                "start_date": (today + timedelta(days=40)).isoformat(),
                "end_date": (today + timedelta(days=120)).isoformat(),
            },
        )
        assert r_p2.status_code == 201, r_p2.text

        # After revocation: historical identity is preserved (has_active_grant=False),
        # AND restriction_windows MUST be strictly []!
        with db.tx_for_principal(p_hb) as c:
            rows_revoked = c.execute(
                "SELECT staff_id, has_active_grant, restriction_windows "
                "FROM external_support_staff_profiles(%s)",
                (wb,),
            ).fetchall()
        assert len(rows_revoked) == 1
        assert rows_revoked[0]["staff_id"] == sa1_id
        assert rows_revoked[0]["has_active_grant"] is False
        assert rows_revoked[0]["restriction_windows"] == []
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. [P2-2] Monthly Export Server Content-Disposition & Expose-Headers
# ---------------------------------------------------------------------------


def test_r4b_p2_2_monthly_export_content_disposition_reflects_live_publish_state(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """P2-2: Monthly Excel export exposes Content-Disposition via Access-Control-Expose-Headers
    and dynamically updates filename from `-草案.xlsx` to published `.xlsx` when published.
    """
    env = _seed_world(owner, client, "R4B月度导出文件名医院")
    wa = env["wa"]
    ha_api: Api = env["ha_api"]

    p = ha_api.post(
        f"/wards/{wa}/periods",
        {"start_date": "2026-10-05", "end_date": "2026-10-11"},
    ).json()
    pid = p["id"]
    r_save = ha_api.post(
        f"/wards/{wa}/periods/{pid}/rosters",
        {
            "expected_version": 0,
            "cells": {"SA1": ["A", "A", "A", "A", "A", OFF["code"], OFF["code"]]},
            "note": "draft",
        },
    )
    assert r_save.status_code == 201, r_save.text

    # Before publish: server Content-Disposition includes -草案.xlsx and exposes the header
    r_exp1 = ha_api.get(f"/wards/{wa}/rosters/monthly/export.xlsx?month=2026-10")
    assert r_exp1.status_code == 200
    assert "Content-Disposition" in r_exp1.headers.get("Access-Control-Expose-Headers", "")
    cd1 = unquote(r_exp1.headers["Content-Disposition"])
    assert "2026-10-月度排班-草案.xlsx" in cd1

    # Publish the week: server Content-Disposition immediately drops -草案
    r_pub = ha_api.post(
        f"/wards/{wa}/periods/{pid}/publish",
        {"expected_version": 1, "version": 1},
    )
    assert r_pub.status_code == 200, r_pub.text

    r_exp2 = ha_api.get(f"/wards/{wa}/rosters/monthly/export.xlsx?month=2026-10")
    assert r_exp2.status_code == 200
    assert "Content-Disposition" in r_exp2.headers.get("Access-Control-Expose-Headers", "")
    cd2 = unquote(r_exp2.headers["Content-Disposition"])
    assert "2026-10-月度排班.xlsx" in cd2
    assert "-草案" not in cd2


# ---------------------------------------------------------------------------
# 6. Clean 0028 -> 0027 Downgrade & Lossy Guard
# ---------------------------------------------------------------------------


def test_r4b_0028_to_0027_downgrade_clean_and_lossy_guard(
    cluster: LocalCluster,
) -> None:
    """0028 -> 0027 downgrade succeeds cleanly on a DB without roster_version delta rows,
    and refuses lossy downgrade cleanly when roster_version settlement_delta_record rows exist.
    """
    dbname = f"r4b_down28_27_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "0028")
        command.downgrade(migrate.config(owner_url), "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0027",)
            dropped = conn.execute(
                "SELECT count(*) FROM pg_proc WHERE proname IN "
                "('published_external_night_audit', 'published_support_staff_night_audit')"
            ).fetchone()
            assert dropped == (0,)

        # Re-upgrade to 0028, insert a roster_version delta row, and verify lossy downgrade refused
        migrate.upgrade(owner_url, "0028")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R4B降级守卫医院")
            ca = admin.create_site(conn, t, "CA", "本部")
            da = admin.create_department(conn, t, "DA", "内科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            sa1_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '张一')",
                (sa1_id, t, wa),
            )
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-08', '2026-09', %s, 'roster_version', "
                "'r4b-down-guard', 'night_allowance', 1, 8000, 'test', 'pending', %s)",
                (uuid7(), t, wa, sa1_id, wa, uuid7(), nd),
            )

        with pytest.raises(Exception, match="0028->0027|roster_version"):
            command.downgrade(migrate.config(owner_url), "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0028",)
    finally:
        cluster.drop_database(dbname)
