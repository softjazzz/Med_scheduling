"""Codex Round-7 Batch R7-B closure regression suite (strict TDD red -> green).

Covers Items 5, 6, 7 and Migration 0031 upgrade/downgrade guards:
1. [Item 5a] Legacy NULL-`granted_by` `0028`-copied `dept_head_nurse` department `org_assignment`
   cleanup (both exact timestamp match AND renewed-then-revoked via `specialist.grant` audit),
   preservation of genuine `org_assignment` rows (`uuid7()`, home link, or no sibling `sd`),
   and `upgrade_preflight` flagging of ambiguous NULL-`granted_by` + UUIDv4 rows with remediation.
2. [Item 5b] Bidirectional `staff_lineage`, shared `staff_lineage_lock_key` transaction advisory
   lock (real 2-connection `threading.Barrier(2)` concurrency test), privacy redaction of foreign
   `conflict_event_id` / foreign ward IDs, and incoming `is_external_support = true` primary
   shifts published in Host Ward B before Home Ward A publishes.
3. [Item 6] Persistent `external_support_billed_state` tracking zero-delta same-price swaps
   (`E(¥80) -> settle -> N(¥80) -> N repriced to ¥120 -> unrelated republish -> 0 delta`),
   pre-0031 (`0030 -> 0031`) backfill upgrade path, monotonic version guard against replays /
   stale versions / rolled-back transactions, and preservation of all existing invariants.
4. [Item 7a] Already-settled `0029` wrongly-priced `0027` delta compensation via independent
   idempotent `ext_plan_0031_adj:<orig_id>` row in next unsettled month without mutating settled
   row, `v_total_booked_amount` inclusion on subsequent republish, and `upgrade_preflight`
   remediation (`blocked_operation`, `reconciler_role`, `remediation`) on insufficient evidence.
5. [Item 7b] Honest downgrade guards: clean `0031 -> 0030 -> 0031` roundtrip, `0031.downgrade()`
   refusal on `ext_plan_0031_adj` and `had_zero_delta_transition`, and supported downgrade
   preflight (`check_downgrade_preflight` / `--check-downgrade`) blocking `0030 -> 0029` when
   `ext_plan_0030_adj` rows exist.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from conftest import Api, privacy_settings
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from upgrade_fixture import UpgradeDatabase, isolated_env, preflight
from wardkit import OFF, A, N

from nsched_api import admin, migrate, upgrade_preflight
from nsched_api.app import create_app
from nsched_api.auth import load_principal
from nsched_api.db import Database, connect_dicts
from nsched_api.ids import uuid7
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster

API = "/api/v1"
OFF_CODE = OFF["code"]


def _hdr(token: str, *, idem: str | None = None, channel: str = "pc") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", "X-Client-Channel": channel}
    if idem is not None:
        h["Idempotency-Key"] = idem
    return h


def _seed_world(owner: psycopg.Connection, client: TestClient, name: str) -> dict[str, Any]:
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
    admin.grant_org_scope(owner, t, dh_a, "department", da, "write")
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

    small_night = {
        "code": "E",
        "display_name": "小夜班",
        "color": "#722ed1",
        "state": "work",
        "segments": [{"start": "16:00", "end": "00:00"}],
        "paid_minutes": 480,
        "tags": ["night"],
        "is_night": True,
        "night_allowance_eligible": True,
    }
    big_night = {
        **N,
        "segments": [{"start": "22:00", "end": "06:00"}],
        "paid_minutes": 480,
        "is_night": True,
        "night_allowance_eligible": True,
    }
    for api_obj, wid in ((ha_api, wa), (hb_api, wb), (hc_api, wc)):
        for shift in (A, small_night, big_night, OFF):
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
        "ha": ha,
        "hb": hb,
        "hc": hc,
        "nd_tok": nd_tok,
        "dh_a_tok": dh_a_tok,
        "ha_tok": ha_tok,
        "hb_tok": hb_tok,
        "hc_tok": hc_tok,
        "nd_api": nd_api,
        "dh_a_api": dh_a_api,
        "ha_api": ha_api,
        "hb_api": hb_api,
        "hc_api": hc_api,
        "sa1_id": uuid.UUID(sa1["id"]),
        "sb1_id": uuid.UUID(sb1["id"]),
    }


def _settle_month(
    ward_api: Api,
    nd_api: Api,
    *,
    ward_id: uuid.UUID,
    month: str,
) -> dict[str, Any]:
    claim = ward_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(ward_id), "settlement_month": month},
    )
    assert claim.status_code == 200, claim.text
    cid = claim.json()["id"]
    ver = claim.json()["version"]
    r_sub = ward_api.post(f"/hours-payroll/night-claims/{cid}/submit", {"expected_version": ver})
    assert r_sub.status_code == 200, r_sub.text
    r_app = nd_api.post(
        f"/hours-payroll/night-claims/{cid}/approve",
        {"expected_version": r_sub.json()["version"]},
    )
    assert r_app.status_code == 200, r_app.text
    r_settle = nd_api.post(
        f"/hours-payroll/night-claims/{cid}/settle",
        {"expected_version": r_app.json()["version"]},
    )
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
    start_date: str,
    sb1_shift_day0: str,
    ext_assignment: dict[str, Any] | None,
    extra_rest_staff_codes: list[str] | None = None,
) -> uuid.UUID:
    d0 = date.fromisoformat(start_date)
    assignments: list[dict[str, Any]] = [
        {
            "assignment_id": f"local-sb1-v{version}-{d0.isoformat()}",
            "staff": "SB1",
            "date": d0.isoformat(),
            "slot": "primary",
            "shift_code": sb1_shift_day0,
            "paid_minutes": 480 if sb1_shift_day0 != OFF_CODE else 0,
            "segments": (
                [{"start": "08:00", "end": "16:00"}] if sb1_shift_day0 != OFF_CODE else []
            ),
        },
        *[
            {
                "assignment_id": (
                    f"local-sb1-v{version}-{(d0 + timedelta(days=offset)).isoformat()}"
                ),
                "staff": "SB1",
                "date": (d0 + timedelta(days=offset)).isoformat(),
                "slot": "primary",
                "shift_code": OFF_CODE,
                "paid_minutes": 0,
                "segments": [],
            }
            for offset in range(1, 7)
        ],
    ]
    cells: dict[str, list[str]] = {"SB1": [sb1_shift_day0] + [OFF_CODE] * 6}
    for code in extra_rest_staff_codes or []:
        cells[code] = [OFF_CODE] * 7
        for offset in range(7):
            assignments.append(
                {
                    "assignment_id": (
                        f"local-{code}-v{version}-{(d0 + timedelta(days=offset)).isoformat()}"
                    ),
                    "staff": code,
                    "date": (d0 + timedelta(days=offset)).isoformat(),
                    "slot": "primary",
                    "shift_code": OFF_CODE,
                    "paid_minutes": 0,
                    "segments": [],
                }
            )
    if ext_assignment is not None:
        assignments.append(ext_assignment)

    rv_id = uuid7()
    auth = (
        Jsonb(
            {
                "base_version": version - 1,
                "assignments": [
                    {"staff": "SA1", "date": d0.isoformat(), "slot": "primary"},
                    {"staff": "SB1", "date": d0.isoformat(), "slot": "primary"},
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
            Jsonb(cells),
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
# 1. [Item 5a] NULL granted_by Delegation Cleanup + Preservation + Preflight
# ---------------------------------------------------------------------------


def test_r7b_item5_null_granted_by_delegation_cleanup_preservation_and_preflight(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """Item 5a:
    (a1) granted_by IS NULL 0028-copied row with exact timestamp match -> REMOVED & dept
         pregnancy visibility REVOKED.
    (a2) granted_by IS NULL 0028-copied row whose sibling specialist_delegation was renewed
         (with specialist.grant audit) and revoked -> REMOVED & dept pregnancy REVOKED.
    (b1) Genuine org_assignment with granted_by IS NULL + uuid7() -> PRESERVED.
    (b2) Genuine org_assignment with granted_by IS NULL + UUIDv4 WITH home link -> PRESERVED.
    (b3) Genuine org_assignment with granted_by IS NULL + UUIDv4 WITHOUT sibling sd -> PRESERVED.
    (c)  Ambiguous candidate (granted_by IS NULL + UUIDv4 + sibling sd with mismatched granted_at
         and NO specialist.grant audit) -> NOT deleted AND flagged by upgrade_preflight with
         remediation instructions!
    """
    dbname = f"r7b_item5a_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R7B空授权人清理医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(owner_conn := conn, t, "WA", "心内一区", [ca], department_id=da)
            del owner_conn

            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "护长", "head_nurse", [wa])

            sa1_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '孕护一', ARRAY['N2'])",
                (sa1_id, t, wa),
            )
            today = date.today()
            conn.execute(
                "INSERT INTO staff_pregnancy_lactation "
                "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
                "recorded_by) VALUES (%s, %s, %s, %s, 'pregnancy', %s, %s, %s)",
                (
                    uuid7(),
                    t,
                    wa,
                    sa1_id,
                    today - timedelta(days=5),
                    today + timedelta(days=30),
                    ha,
                ),
            )

            # (a1) Legacy NULL granted_by specialist_delegation (exact 0028 timestamp copy)
            dh_exact = admin.create_user(conn, t, "空授权精确委派", "dept_head_nurse")
            sd_exact_id = admin.grant_org_scope(
                conn,
                t,
                dh_exact,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=None,
                grant_kind="specialist_delegation",
            )

            # (a2) Legacy NULL granted_by specialist_delegation -> later renewed + revoked
            dh_renewed = admin.create_user(conn, t, "空授权续期委派", "dept_head_nurse")
            sd_renewed_id = admin.grant_org_scope(
                conn,
                t,
                dh_renewed,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=None,
                grant_kind="specialist_delegation",
            )

            # (b1) Genuine org_assignment (granted_by=NULL, uuid7) + sibling delegation
            dh_gen_v7 = admin.create_user(conn, t, "正规V7科护长", "dept_head_nurse")
            admin.grant_org_scope(
                conn,
                t,
                dh_gen_v7,
                "department",
                da,
                "write",
                granted_by=None,
                grant_kind="org_assignment",
            )
            sd_gen_v7_id = admin.grant_org_scope(
                conn,
                t,
                dh_gen_v7,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd,
                grant_kind="specialist_delegation",
            )

            # (b2) Genuine org_assignment (granted_by=NULL, UUIDv4) WITH home ward link
            dh_gen_home_v4 = admin.create_user(conn, t, "归属V4科护长", "dept_head_nurse", [wa])
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, "
                "allow_cross_ward_copy, grant_kind, granted_by, granted_at) "
                "VALUES (%s, %s, %s, 'department', %s, 'write', false, 'org_assignment', "
                "NULL, now() - interval '10 days')",
                (uuid.uuid4(), t, dh_gen_home_v4, da),
            )

            # (b3) Genuine org_assignment (granted_by=NULL, UUIDv4) WITHOUT sibling sd
            dh_gen_solo_v4 = admin.create_user(conn, t, "无委派V4科护长", "dept_head_nurse")
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, "
                "allow_cross_ward_copy, grant_kind, granted_by, granted_at) "
                "VALUES (%s, %s, %s, 'department', %s, 'write', false, 'org_assignment', "
                "NULL, now() - interval '10 days')",
                (uuid.uuid4(), t, dh_gen_solo_v4, da),
            )

            # (c) Ambiguous candidate: granted_by=NULL + UUIDv4 org_assignment + sibling sd with
            #     different granted_at and NO specialist.grant audit event (and no home link)
            dh_ambig = admin.create_user(conn, t, "歧义V4科护长", "dept_head_nurse")
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, "
                "allow_cross_ward_copy, grant_kind, granted_by, granted_at) VALUES "
                "(%s, %s, %s, 'department', %s, 'write', false, 'org_assignment', "
                "NULL, now() - interval '5 days'), "
                "(%s, %s, %s, 'department', %s, 'write', true, 'specialist_delegation', "
                "NULL, now() - interval '2 days')",
                (uuid.uuid4(), t, dh_ambig, da, uuid7(), t, dh_ambig, da),
            )

            nd_tok = admin.issue_token(conn, nd)
            dh_exact_tok = admin.issue_token(conn, dh_exact)
            dh_renewed_tok = admin.issue_token(conn, dh_renewed)

        # Upgrade 0027 -> 0028 (copies org_assignment with UUIDv4 & granted_by=NULL for a1 & a2)
        migrate.upgrade(owner_url, "0028")

        # On 0028: revoke a1's delegation; renew THEN revoke a2's & b1's delegations via API
        app_28 = create_app(privacy_settings(app_dsn))
        with TestClient(app_28) as tc:
            nd_api = Api(tc, nd_tok)
            assert (
                nd_api.post(f"/admin/specialist-grants/{sd_exact_id}/revoke", {}).status_code == 200
            )
            for uid, gid in ((dh_renewed, sd_renewed_id), (dh_gen_v7, sd_gen_v7_id)):
                r_ren = nd_api.post(
                    "/admin/specialist-grants",
                    {
                        "user_id": str(uid),
                        "scopes": [
                            {
                                "scope_level": "department",
                                "scope_id": str(da),
                                "access_mode": "write",
                                "allow_cross_ward_copy": True,
                            }
                        ],
                    },
                )
                assert r_ren.status_code == 201, r_ren.text
                assert nd_api.post(f"/admin/specialist-grants/{gid}/revoke", {}).status_code == 200

        # Upgrade 0028 -> 0030 (confirm 0030 skipped NULL granted_by copies!)
        migrate.upgrade(owner_url, "0030")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            leaked_on_30 = conn.execute(
                "SELECT count(*) FROM user_org_scope "
                "WHERE user_id = ANY(%s) AND scope_level = 'department' "
                "AND scope_id = %s AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                ([dh_exact, dh_renewed], da),
            ).fetchone()
            assert leaked_on_30 == (2,), (
                f"Expected 0030 to miss both NULL granted_by copies: {leaked_on_30}"
            )

        # Upgrade 0030 -> head (0032)!
        migrate.upgrade(owner_url, "head")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0032",)

            # (a1) & (a2) MUST be removed!
            for label, uid in (("exact-null", dh_exact), ("renewed-null", dh_renewed)):
                rows = conn.execute(
                    "SELECT id FROM user_org_scope "
                    "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                    "AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                    (uid, da),
                ).fetchall()
                assert rows == [], f"{label}: 0028 NULL granted_by copy leaked after 0031: {rows}"

            # (b1), (b2), (b3) genuine org_assignments MUST be preserved!
            for label, uid in (
                ("genuine-v7", dh_gen_v7),
                ("genuine-home-v4", dh_gen_home_v4),
                ("genuine-solo-v4", dh_gen_solo_v4),
            ):
                rows = conn.execute(
                    "SELECT access_mode FROM user_org_scope "
                    "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                    "AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                    (uid, da),
                ).fetchall()
                assert rows == [("write",)], f"{label}: genuine org_assignment altered: {rows}"

            # (c) Ambiguous candidate MUST NOT be blindly deleted!
            ambig_rows = conn.execute(
                "SELECT access_mode FROM user_org_scope "
                "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                "AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                (dh_ambig, da),
            ).fetchall()
            assert ambig_rows == [("write",)], f"Ambiguous row was blindly deleted: {ambig_rows}"

        # Verify dept pregnancy read is DENIED for both (a1) and (a2)!
        app_31 = create_app(privacy_settings(app_dsn))
        with TestClient(app_31) as tc:
            for tok in (dh_exact_tok, dh_renewed_tok):
                r_preg = Api(tc, tok).get(f"/wards/{wa}/staff/{sa1_id}/pregnancy-lactation")
                assert r_preg.status_code == 403, r_preg.text

        # Verify upgrade_preflight flags and blocks the ambiguous row with remediation instructions!
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        pf_path = tmp_path / "item5a_after_0031.json"
        pf = preflight(udb, "before-resume", pf_path)
        assert pf_path.exists(), (pf.stdout, pf.stderr)
        assert pf.returncode == 2, (pf.stdout, pf.stderr)
        rep = json.loads(pf_path.read_text(encoding="utf-8"))
        assert rep["status"] == "blocked", rep
        assert rep["can_upgrade"] is False and rep["can_resume"] is False, rep
        assert "PREFLIGHT_RECONCILIATION_BLOCKED_NULL_GRANTED_BY" in rep["blockers"], rep
        assert (
            rep["reconciliation_counts"]["ambiguous_null_granted_by_dept_org_assignments"] == 1
        ), rep
        assert (
            "RECONCILE_AMBIGUOUS_NULL_GRANTED_BY_DEPT_ORG_ASSIGNMENTS"
            in rep["reconciliation_warnings"]
        ), rep
        actions = {a["code"]: a for a in rep.get("reconciliation_actions", [])}
        assert "RECONCILE_AMBIGUOUS_NULL_GRANTED_BY_DEPT_ORG_ASSIGNMENTS" in actions, rep
        act = actions["RECONCILE_AMBIGUOUS_NULL_GRANTED_BY_DEPT_ORG_ASSIGNMENTS"]
        assert act.get("blocked_operation"), act
        assert act.get("reconciler_role"), act
        assert act.get("remediation"), act
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 2. [Item 5b] Bidirectional Lineage + Real 2-Conn Lock + Incoming Support
# ---------------------------------------------------------------------------


def test_r7b_item5_bidirectional_lineage_shared_concurrent_lock_and_incoming_support(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """Item 5b:
    (a) Reverse direction: new transferred profile arrived -> old profile overlapping arrival
        BLOCKED (and conflict_event_id omitted for old-ward caller without new-ward read access).
    (b) Real 2-connection concurrency test with threading.Barrier(2): concurrent arrive on old
        profile vs new transferred profile -> at most ONE succeeds, the other gets 409 conflict.
    (c) Host Ward B publishes incoming is_external_support=true primary shift BEFORE Home Ward A
        publishes -> overlapping on-call arrival is BLOCKED (and foreign ward IDs redacted).
    """
    env = _seed_world(owner, client, "R7B双向链路并发外援听班医院")
    t, da, wa, wb = env["tenant"], env["da"], env["wa"], env["wb"]
    nd_api: Api = env["nd_api"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]

    # Create nurse in Ward A & transfer to Ward B
    na = ha_api.post(
        f"/wards/{wa}/staff",
        {
            "code": "TR7",
            "employee_no": "TR-R7-01",
            "name": "双向调科护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    )
    assert na.status_code == 201, na.text
    old_staff_id = uuid.UUID(na.json()["id"])

    r_hr = client.post(
        f"{API}/integrations/hr/sync",
        headers=_hdr(env["nd_tok"]),
        json={
            "delivery_id": f"r7b-xfer-{uuid.uuid4()}",
            "atomic": True,
            "allow_cross_ward_transfer": True,
            "records": [
                {
                    "external_emp_no": "TR-R7-01",
                    "name": "双向调科护",
                    "ward_code": "WB",
                    "staff_level": "N2",
                }
            ],
        },
    )
    assert r_hr.status_code == 200, r_hr.text
    new_row = owner.execute(
        "SELECT id, previous_staff_id FROM staff "
        "WHERE tenant_id = %s AND ward_id = %s AND employee_no = 'TR-R7-01' "
        "AND archived_at IS NULL",
        (t, wb),
    ).fetchone()
    assert new_row is not None and new_row[1] == old_staff_id
    new_staff_id: uuid.UUID = new_row[0]

    # Verify staff_lineage_lock_key returns identical deterministic UUID for old & new profiles
    # and rejects unauthorized callers with 42501!
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as c:
            p_ha = load_principal(c, env["ha"])
            p_hb = load_principal(c, env["hb"])
        assert p_ha is not None and p_hb is not None
        with db.tx_for_principal(p_ha) as c:
            k_old = c.execute("SELECT staff_lineage_lock_key(%s) AS k", (old_staff_id,)).fetchone()
        with db.tx_for_principal(p_hb) as c:
            k_new = c.execute("SELECT staff_lineage_lock_key(%s) AS k", (new_staff_id,)).fetchone()
        assert k_old is not None and k_new is not None
        assert k_old["k"] == k_new["k"] == min(old_staff_id, new_staff_id, key=str)

        with (
            connect_dicts(app_dsn) as raw_conn,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            raw_conn.transaction(),
        ):
            raw_conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), "
                "set_config('app.actor_role', 'nurse', true), "
                "set_config('app.actor_staff_id', '', true)",
                (str(t),),
            )
            raw_conn.execute("SELECT staff_lineage_lock_key(%s)", (old_staff_id,))
    finally:
        db.close()

    # Seed periods + roster_version v1 in Ward A and Ward B for standby oncall_events
    p_wa = uuid.UUID(
        ha_api.post(
            f"/wards/{wa}/periods", {"start_date": "2027-05-03", "end_date": "2027-05-09"}
        ).json()["id"]
    )
    p_wb = uuid.UUID(
        hb_api.post(
            f"/wards/{wb}/periods", {"start_date": "2027-05-03", "end_date": "2027-05-09"}
        ).json()["id"]
    )
    for wid, pid, actor in ((wa, p_wa, env["ha"]), (wb, p_wb, env["hb"])):
        owner.execute(
            "INSERT INTO roster_version "
            "(id, tenant_id, ward_id, period_id, version, source, cells, "
            "rule_set_version, config_version, requests_version, hard_violations, "
            "publishable, created_by) VALUES "
            "(%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, 0, 0, 0, 0, true, %s)",
            (uuid7(), t, wid, pid, actor),
        )

    # --- (a) Reverse direction: new_staff arrives in Ward B -> old_staff blocked in Ward A ---
    ev_new_a = uuid7()
    ev_old_a = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-05-04', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-rev-new', 'SB', '2027-05-04T08:00:00+08:00', '2027-05-04T20:00:00+08:00', "
        "'called', '新病区备班', %s, '2027-05-04T09:00:00+08:00'), "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-05-04', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-rev-old', 'SB', '2027-05-04T08:00:00+08:00', '2027-05-04T20:00:00+08:00', "
        "'called', '旧病区备班', %s, '2027-05-04T09:05:00+08:00')",
        (
            ev_new_a,
            t,
            wb,
            wb,
            new_staff_id,
            wb,
            wb,
            p_wb,
            env["hb"],
            ev_old_a,
            t,
            wa,
            wa,
            old_staff_id,
            wa,
            wa,
            p_wa,
            env["ha"],
        ),
    )
    r_arr_new = hb_api.post(
        f"/oncall/events/{ev_new_a}/arrive",
        {"arrived_at": "2027-05-04T09:10:00+08:00", "expected_version": 1},
    )
    assert r_arr_new.status_code == 200, r_arr_new.text

    # Ward A head_nurse (NO read access to Ward B) tries to arrive old_staff -> 409 + redacted!
    r_arr_old = ha_api.post(
        f"/oncall/events/{ev_old_a}/arrive",
        {"arrived_at": "2027-05-04T09:20:00+08:00", "expected_version": 1},
    )
    assert r_arr_old.status_code == 409, r_arr_old.text
    body_old = r_arr_old.json()
    assert body_old["code"] == "ONCALL_DUTY_CONFLICT", body_old
    assert body_old["conflict"]["conflict_kind"] == "active_oncall_event", body_old
    assert "conflict_event_id" not in body_old["conflict"], (
        f"Foreign Ward B conflict_event_id leaked to Ward A head_nurse: {body_old}"
    )

    # Hand over ev_new_a before concurrency test so 2027-05-05 is completely free
    r_ho = hb_api.post(
        f"/oncall/events/{ev_new_a}/handover",
        {"handed_over_at": "2027-05-04T12:00:00+08:00", "expected_version": 2},
    )
    assert r_ho.status_code == 200, r_ho.text

    # --- (b) Real 2-connection concurrency test via threading.Barrier(2) ---
    ev_conc_old = uuid7()
    ev_conc_new = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-05-05', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-conc-old', 'SB', '2027-05-05T08:00:00+08:00', '2027-05-05T20:00:00+08:00', "
        "'called', '并发旧档', %s, '2027-05-05T09:00:00+08:00'), "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-05-05', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-conc-new', 'SB', '2027-05-05T08:00:00+08:00', '2027-05-05T20:00:00+08:00', "
        "'called', '并发新档', %s, '2027-05-05T09:00:00+08:00')",
        (
            ev_conc_old,
            t,
            wa,
            wa,
            old_staff_id,
            wa,
            wa,
            p_wa,
            env["ha"],
            ev_conc_new,
            t,
            wb,
            wb,
            new_staff_id,
            wb,
            wb,
            p_wb,
            env["hb"],
        ),
    )

    barrier = threading.Barrier(2, timeout=15)
    results: dict[str, tuple[int, dict[str, Any]]] = {}
    errors: list[BaseException] = []

    def _arrive_worker(label: str, tok: str, ev_id: uuid.UUID) -> None:
        try:
            app_local = create_app(privacy_settings(app_dsn))
            with TestClient(app_local) as tc_local:
                barrier.wait()
                resp = tc_local.post(
                    f"{API}/oncall/events/{ev_id}/arrive",
                    headers=_hdr(tok, idem=f"conc-{label}-{uuid.uuid4()}"),
                    json={"arrived_at": "2027-05-05T10:00:00+08:00", "expected_version": 1},
                )
                results[label] = (resp.status_code, resp.json())
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    t1 = threading.Thread(target=_arrive_worker, args=("old", env["ha_tok"], ev_conc_old))
    t2 = threading.Thread(target=_arrive_worker, args=("new", env["hb_tok"], ev_conc_new))
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)
    assert not errors, f"Concurrency worker raised: {errors}"
    assert set(results.keys()) == {"old", "new"}, results
    statuses = sorted(s for s, _ in results.values())
    assert statuses == [200, 409], f"Expected exactly one 200 and one 409, got {results}"
    loser = next(body for s, body in results.values() if s == 409)
    assert loser["code"] == "ONCALL_DUTY_CONFLICT", loser
    assert loser["conflict"]["conflict_kind"] == "active_oncall_event", loser

    # --- (c) Host Ward B publishes incoming is_external_support=true primary shift BEFORE Home
    #         Ward A publishes -> overlapping on-call arrival is BLOCKED! ---
    sa1_id = env["sa1_id"]
    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, da, sa1_id, wa, wb, env["nd"]),
    )
    p_sup_b = uuid.UUID(
        hb_api.post(
            f"/wards/{wb}/periods", {"start_date": "2027-06-07", "end_date": "2027-06-13"}
        ).json()["id"]
    )
    # Publish ONLY Host Ward B (Home Ward A has NO published period for 2027-06-07..13!)
    extra_wb_codes = [
        r[0]
        for r in owner.execute(
            "SELECT code FROM staff WHERE tenant_id = %s AND ward_id = %s "
            "AND archived_at IS NULL AND code <> 'SB1'",
            (t, wb),
        ).fetchall()
    ]
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_sup_b,
        version=1,
        actor_id=env["hb"],
        start_date="2027-06-07",
        sb1_shift_day0="A",
        ext_assignment={
            "assignment_id": "ext-sup-primary-0607",
            "staff": "SA1",
            "staff_id": str(sa1_id),
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": "2027-06-07",
            "slot": "primary",
            "shift_code": "A",
            "is_night": False,
            "paid_minutes": 480,
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
        extra_rest_staff_codes=extra_wb_codes,
    )

    p_sup_a = uuid.UUID(
        ha_api.post(
            f"/wards/{wa}/periods", {"start_date": "2027-06-07", "end_date": "2027-06-13"}
        ).json()["id"]
    )
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) VALUES "
        "(%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, 0, 0, 0, 0, true, %s)",
        (uuid7(), t, wa, p_sup_a, env["ha"]),
    )
    ev_sup_a = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-06-07', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-sup-a', 'SB', '2027-06-07T08:00:00+08:00', '2027-06-07T20:00:00+08:00', "
        "'called', '外援期备班', %s, '2027-06-07T09:00:00+08:00')",
        (ev_sup_a, t, wa, wa, sa1_id, wa, wa, p_sup_a, env["ha"]),
    )

    # Overlapping arrival at 10:00 (inside 08:00-16:00 external primary shift) -> BLOCKED!
    r_sup_block = ha_api.post(
        f"/oncall/events/{ev_sup_a}/arrive",
        {"arrived_at": "2027-06-07T10:00:00+08:00", "expected_version": 1},
    )
    assert r_sup_block.status_code == 409, r_sup_block.text
    b_sup = r_sup_block.json()
    assert b_sup["code"] == "ONCALL_DUTY_CONFLICT", b_sup
    assert b_sup["conflict"]["conflict_kind"] == "published_primary_shift", b_sup
    # Home Ward A head_nurse lacks Ward B read access -> foreign ward/period/version omitted!
    assert "source_ward_id" not in b_sup["conflict"], b_sup
    assert "source_period_id" not in b_sup["conflict"], b_sup
    assert "source_version" not in b_sup["conflict"], b_sup

    # After 16:00 (half-open end) -> allowed!
    r_sup_ok = ha_api.post(
        f"/oncall/events/{ev_sup_a}/arrive",
        {"arrived_at": "2027-06-07T16:00:00+08:00", "expected_version": 1},
    )
    assert r_sup_ok.status_code == 200, r_sup_ok.text

    # --- (d) Auditor P1 privacy check: Step 2 cross-transfer primary shift conflict MUST redact
    #         foreign source_ward_id / source_period_id / source_version for unauthorized caller ---
    # Clear any arrived event left from part (b) concurrency test so Step 2 (primary shift) is hit
    owner.execute(
        "UPDATE oncall_event SET status = 'handed_over', "
        "handed_over_at = '2027-05-05T12:00:00+08:00' "
        "WHERE tenant_id = %s AND id IN (%s, %s) AND status = 'arrived'",
        (t, ev_conc_old, ev_conc_new),
    )
    p_xfer_a = uuid.UUID(
        ha_api.post(
            f"/wards/{wa}/periods", {"start_date": "2027-06-14", "end_date": "2027-06-20"}
        ).json()["id"]
    )
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) VALUES "
        "(%s, %s, %s, %s, 1, 'manual', %s, %s, 0, 0, 0, 0, true, %s)",
        (
            uuid7(),
            t,
            wa,
            p_xfer_a,
            Jsonb({"TR7": ["A"] + [OFF["code"]] * 6}),
            Jsonb(
                [
                    {
                        "assignment_id": "xfer-old-prim-0614",
                        "staff": "TR7",
                        "staff_id": str(old_staff_id),
                        "date": "2027-06-14",
                        "slot": "primary",
                        "shift_code": "A",
                        "is_night": False,
                        "paid_minutes": 480,
                        "segments": [{"start": "08:00", "end": "16:00"}],
                        "service_scope": {"level": "ward", "id": str(wa)},
                    }
                ]
            ),
            env["ha"],
        ),
    )
    owner.execute("UPDATE schedule_period SET published_version = 1 WHERE id = %s", (p_xfer_a,))
    p_xfer_b = uuid.UUID(
        hb_api.post(
            f"/wards/{wb}/periods", {"start_date": "2027-06-14", "end_date": "2027-06-20"}
        ).json()["id"]
    )
    owner.execute(
        "INSERT INTO roster_version "
        "(id, tenant_id, ward_id, period_id, version, source, cells, "
        "rule_set_version, config_version, requests_version, hard_violations, "
        "publishable, created_by) VALUES "
        "(%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, 0, 0, 0, 0, true, %s)",
        (uuid7(), t, wb, p_xfer_b, env["hb"]),
    )
    ev_xfer_b = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-06-14', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-xfer-b', 'SB', '2027-06-14T08:00:00+08:00', '2027-06-14T20:00:00+08:00', "
        "'called', '调动新档备班', %s, '2027-06-14T09:00:00+08:00')",
        (ev_xfer_b, t, wb, wb, new_staff_id, wb, wb, p_xfer_b, env["hb"]),
    )
    r_xfer_block = hb_api.post(
        f"/oncall/events/{ev_xfer_b}/arrive",
        {"arrived_at": "2027-06-14T10:00:00+08:00", "expected_version": 1},
    )
    assert r_xfer_block.status_code == 409, r_xfer_block.text
    b_xfer = r_xfer_block.json()
    assert b_xfer["code"] == "ONCALL_DUTY_CONFLICT", b_xfer
    assert b_xfer["conflict"]["conflict_kind"] == "published_primary_shift", b_xfer
    assert "source_ward_id" not in b_xfer["conflict"], (
        f"Foreign Ward A source_ward_id leaked to Ward B head_nurse: {b_xfer}"
    )
    assert "source_period_id" not in b_xfer["conflict"], b_xfer
    assert "source_version" not in b_xfer["conflict"], b_xfer
    assert nd_api is not None


# ---------------------------------------------------------------------------
# 3. [Item 6] Persistent Effective Billed-Shift State for Zero-Delta Swaps
# ---------------------------------------------------------------------------


def test_r7b_item6_zero_delta_same_price_swap_and_invariants(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """Item 6 (on head 0031):
    (a) E(¥80) -> settle -> swap to N(¥80, same price -> 0 delta) -> raise N rate to ¥120 ->
        unrelated SB1 republish -> net delta MUST be 0 (NOT +4000)!
    (b) Invariants preserved: E(¥80) -> N(¥120) = +4000, revert N -> E = -4000 (net 0),
        removal resets billed_state, replay / stale older version / rolled-back tx never
        overwrite newer billed_state, and actual_attendance precedence still holds!
    """
    env = _seed_world(owner, client, "R7B同价换班账态医院")
    t, wa, wb = env["tenant"], env["wa"], env["wb"]
    sa1_id = env["sa1_id"]
    nd_api: Api = env["nd_api"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]

    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, env["da"], sa1_id, wa, wb, env["nd"]),
    )

    # Initially BOTH E and N are priced at ¥80 (8000 cents)!
    r_e = nd_api.post(
        "/hours-payroll/night-standards",
        {
            "scope_level": "tenant",
            "scope_id": str(t),
            "shift_code": "E",
            "staff_level": "*",
            "unit_amount_cents": 8000,
            "effective_from": "2026-01-01",
        },
    )
    assert r_e.status_code == 201, r_e.text
    r_n = nd_api.post(
        "/hours-payroll/night-standards",
        {
            "scope_level": "tenant",
            "scope_id": str(t),
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 8000,
            "effective_from": "2026-01-01",
        },
    )
    assert r_n.status_code == 201, r_n.text
    std_n_id = r_n.json()["id"]

    # --- (a) E(¥80) -> settle -> swap to N(¥80) -> raise N to ¥120 -> unrelated republish ---
    p1_id = uuid.UUID(
        hb_api.post(
            f"/wards/{wb}/periods", {"start_date": "2026-07-06", "end_date": "2026-07-12"}
        ).json()["id"]
    )
    ext_e = {
        "assignment_id": "r7b-i6-jul",
        "staff": "SA1",
        "staff_id": str(sa1_id),
        "home_ward_id": str(wa),
        "is_external_support": True,
        "date": "2026-07-06",
        "slot": "primary",
        "shift_code": "E",
        "is_night": True,
        "paid_minutes": 480,
        "segments": [{"start": "16:00", "end": "00:00"}],
    }
    ext_n = {**ext_e, "shift_code": "N", "segments": [{"start": "22:00", "end": "06:00"}]}

    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p1_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-07-06",
        sb1_shift_day0="A",
        ext_assignment=ext_e,
    )
    settled_jul = _settle_month(ha_api, nd_api, ward_id=wa, month="2026-07")
    assert settled_jul["total_payable_amount_cents"] == 8000

    # v2: Swap E(¥80) -> N(¥80): same price => 0 delta, MUST persist effective_shift_code='N'!
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p1_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-07-06",
        sb1_shift_day0="A",
        ext_assignment=ext_n,
    )
    bs_v2 = owner.execute(
        "SELECT effective_source_version, effective_shift_code, effective_is_night, "
        "had_zero_delta_transition FROM external_support_billed_state "
        "WHERE tenant_id = %s AND home_ward_id = %s AND staff_id = %s "
        "AND source_ward_id = %s AND source_period_id = %s AND work_date = '2026-07-06'",
        (t, wa, sa1_id, wb, p1_id),
    ).fetchone()
    assert bs_v2 == (2, "N", True, True), f"Expected billed_state v2=('N', True), got {bs_v2}"
    deltas_v2 = owner.execute(
        "SELECT delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-07'",
        (t, wa),
    ).fetchall()
    assert deltas_v2 == [], f"Same-price E80->N80 swap must emit 0 delta: {deltas_v2}"

    # Raise N rate ¥80 -> ¥120
    r_up = client.patch(
        f"{API}/hours-payroll/night-standards/{std_n_id}",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"expected_version": 1, "unit_amount_cents": 12000},
    )
    assert r_up.status_code == 200, r_up.text

    # v3: Edit unrelated SB1 -> SA1 stays on N -> net delta MUST stay 0 (NOT +4000)!
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p1_id,
        version=3,
        actor_id=env["hb"],
        start_date="2026-07-06",
        sb1_shift_day0=OFF_CODE,
        ext_assignment=ext_n,
    )
    deltas_v3 = owner.execute(
        "SELECT delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-07'",
        (t, wa),
    ).fetchall()
    assert deltas_v3 == [], f"Overpaid bogus delta after E80->N80->reprice->republish: {deltas_v3}"
    bs_v3 = owner.execute(
        "SELECT effective_source_version, effective_shift_code, had_zero_delta_transition "
        "FROM external_support_billed_state "
        "WHERE tenant_id = %s AND home_ward_id = %s AND staff_id = %s "
        "AND source_ward_id = %s AND source_period_id = %s AND work_date = '2026-07-06'",
        (t, wa, sa1_id, wb, p1_id),
    ).fetchone()
    assert bs_v3 == (3, "N", True), bs_v3

    # --- (b) Monotonic guard: replay (=), stale version (<), and rolled-back tx ---
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as c:
            p_hb = load_principal(c, env["hb"])
        assert p_hb is not None
        payload_n = Jsonb(
            [
                {
                    "staff_id": str(sa1_id),
                    "home_ward_id": str(wa),
                    "work_date": "2026-07-06",
                    "settlement_month": "2026-07",
                    "idempotency_key": f"ext:{wb}:{p1_id}:v3:{sa1_id}:2026-07-06:N",
                    "shift_code": "N",
                    "workload_minutes": 480,
                    "performance_minutes": 480,
                    "is_night": True,
                    "night_allowance_eligible": True,
                    "is_cross_midnight": True,
                }
            ]
        )
        # Replay of v3
        with db.tx_for_principal(p_hb) as c:
            c.execute(
                "SELECT sync_external_support_published_hours(%s, %s, 3, %s)",
                (wb, p1_id, payload_n),
            )
        # Rolled-back transaction advancing v4 to E must NOT persist!
        rv4_id = uuid7()
        try:
            with db.tx_for_principal(p_hb) as c:
                owner.execute(
                    "INSERT INTO roster_version "
                    "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
                    "rule_set_version, config_version, requests_version, hard_violations, "
                    "publishable, created_by) VALUES "
                    "(%s, %s, %s, %s, 4, 'manual', '{}'::jsonb, %s, 0, 0, 0, 0, true, %s)",
                    (rv4_id, t, wb, p1_id, Jsonb([ext_e]), env["hb"]),
                )
                owner.execute(
                    "UPDATE schedule_period SET published_version = 4, roster_version = 4 "
                    "WHERE id = %s",
                    (p1_id,),
                )
                c.execute(
                    "SELECT sync_external_support_published_hours(%s, %s, 4, %s)",
                    (
                        wb,
                        p1_id,
                        Jsonb(
                            [
                                {
                                    "staff_id": str(sa1_id),
                                    "home_ward_id": str(wa),
                                    "work_date": "2026-07-06",
                                    "settlement_month": "2026-07",
                                    "idempotency_key": f"ext:{wb}:{p1_id}:v4:{sa1_id}:2026-07-06:E",
                                    "shift_code": "E",
                                    "workload_minutes": 480,
                                    "performance_minutes": 480,
                                    "is_night": True,
                                    "night_allowance_eligible": True,
                                    "is_cross_midnight": True,
                                }
                            ]
                        ),
                    ),
                )
                raise RuntimeError("force-rollback")
        except RuntimeError:
            pass
        # Restore published_version back to 3 and also test stale older version v1 call!
        owner.execute(
            "UPDATE schedule_period SET published_version = 1, roster_version = 1 WHERE id = %s",
            (p1_id,),
        )
        with db.tx_for_principal(p_hb) as c:
            c.execute(
                "SELECT sync_external_support_published_hours(%s, %s, 1, %s)",
                (
                    wb,
                    p1_id,
                    Jsonb(
                        [
                            {
                                "staff_id": str(sa1_id),
                                "home_ward_id": str(wa),
                                "work_date": "2026-07-06",
                                "settlement_month": "2026-07",
                                "idempotency_key": f"ext:{wb}:{p1_id}:v1:{sa1_id}:2026-07-06:E",
                                "shift_code": "E",
                                "workload_minutes": 480,
                                "performance_minutes": 480,
                                "is_night": True,
                                "night_allowance_eligible": True,
                                "is_cross_midnight": True,
                            }
                        ]
                    ),
                ),
            )
        owner.execute(
            "UPDATE schedule_period SET published_version = 3, roster_version = 3 WHERE id = %s",
            (p1_id,),
        )
    finally:
        db.close()

    bs_after = owner.execute(
        "SELECT effective_source_version, effective_shift_code, had_zero_delta_transition "
        "FROM external_support_billed_state "
        "WHERE tenant_id = %s AND home_ward_id = %s AND staff_id = %s "
        "AND source_ward_id = %s AND source_period_id = %s AND work_date = '2026-07-06'",
        (t, wa, sa1_id, wb, p1_id),
    ).fetchone()
    assert bs_after == (3, "N", True), f"Replay/rollback/stale overwrote newer state: {bs_after}"

    # --- (c) Existing invariants: E(80) -> N(120) = +4000, revert N -> E = -4000, removal ---
    p2_id = uuid.UUID(
        hb_api.post(
            f"/wards/{wb}/periods", {"start_date": "2026-09-07", "end_date": "2026-09-13"}
        ).json()["id"]
    )
    ext_e_sep = {**ext_e, "assignment_id": "r7b-i6-sep", "date": "2026-09-07"}
    ext_n_sep = {**ext_n, "assignment_id": "r7b-i6-sep", "date": "2026-09-07"}
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-09-07",
        sb1_shift_day0="A",
        ext_assignment=ext_e_sep,
    )
    _settle_month(ha_api, nd_api, ward_id=wa, month="2026-09")

    # v2: E(80) -> N(120) => +4000
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-09-07",
        sb1_shift_day0="A",
        ext_assignment=ext_n_sep,
    )
    # v3: Revert N -> E => -4000 (net 0)
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=3,
        actor_id=env["hb"],
        start_date="2026-09-07",
        sb1_shift_day0="A",
        ext_assignment=ext_e_sep,
    )
    sep_deltas = owner.execute(
        "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-09' "
        "ORDER BY created_at ASC",
        (t, wa),
    ).fetchall()
    assert sep_deltas == [(0, 4000), (0, -4000)], sep_deltas

    # v4: Remove SA1 completely -> -8000 AND billed_state updated to ('', False)
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=4,
        actor_id=env["hb"],
        start_date="2026-09-07",
        sb1_shift_day0="A",
        ext_assignment=None,
    )
    bs_rem = owner.execute(
        "SELECT effective_source_version, effective_shift_code, effective_is_night "
        "FROM external_support_billed_state "
        "WHERE tenant_id = %s AND home_ward_id = %s AND staff_id = %s "
        "AND source_ward_id = %s AND source_period_id = %s AND work_date = '2026-09-07'",
        (t, wa, sa1_id, wb, p2_id),
    ).fetchone()
    assert bs_rem == (4, "", False), bs_rem


def test_r7b_item6_upgraded_from_0030_backfills_and_prevents_zero_delta_overpay(
    cluster: LocalCluster,
) -> None:
    """Item 6 upgrade path: Start on 0030 with settled E(¥80) -> upgrade to 0031 (backfills
    external_support_billed_state with had_zero_delta_transition=False) -> swap E(¥80) -> N(¥80)
    -> raise N to ¥120 -> unrelated republish -> net delta == 0!
    """
    dbname = f"r7b_item6_up_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0030")
        app_30 = create_app(privacy_settings(app_dsn))
        with psycopg.connect(owner_dsn, autocommit=True) as conn, TestClient(app_30) as tc:
            env = _seed_world(conn, tc, "R7B升级零差额医院")
            t, wa, wb = env["tenant"], env["wa"], env["wb"]
            sa1_id = env["sa1_id"]
            nd_api: Api = env["nd_api"]
            ha_api: Api = env["ha_api"]
            hb_api: Api = env["hb_api"]

            conn.execute(
                "INSERT INTO staff_support_ward "
                "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, "
                "created_by) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid7(), t, env["da"], sa1_id, wa, wb, env["nd"]),
            )
            std_n_id = ""
            for code in ("E", "N"):
                r_std = nd_api.post(
                    "/hours-payroll/night-standards",
                    {
                        "scope_level": "tenant",
                        "scope_id": str(t),
                        "shift_code": code,
                        "staff_level": "*",
                        "unit_amount_cents": 8000,
                        "effective_from": "2026-01-01",
                    },
                )
                assert r_std.status_code == 201, r_std.text
                if code == "N":
                    std_n_id = r_std.json()["id"]
            assert std_n_id

            p1_id = uuid.UUID(
                hb_api.post(
                    f"/wards/{wb}/periods",
                    {"start_date": "2026-08-10", "end_date": "2026-08-16"},
                ).json()["id"]
            )
            ext_e = {
                "assignment_id": "r7b-up-aug",
                "staff": "SA1",
                "staff_id": str(sa1_id),
                "home_ward_id": str(wa),
                "is_external_support": True,
                "date": "2026-08-10",
                "slot": "primary",
                "shift_code": "E",
                "is_night": True,
                "paid_minutes": 480,
                "segments": [{"start": "16:00", "end": "00:00"}],
            }
            ext_n = {**ext_e, "shift_code": "N", "segments": [{"start": "22:00", "end": "06:00"}]}
            _publish_host_version(
                conn,
                hb_api,
                tenant_id=t,
                host_ward_id=wb,
                period_id=p1_id,
                version=1,
                actor_id=env["hb"],
                start_date="2026-08-10",
                sb1_shift_day0="A",
                ext_assignment=ext_e,
            )
            _settle_month(ha_api, nd_api, ward_id=wa, month="2026-08")

        # Upgrade 0030 -> head (0031)
        migrate.upgrade(owner_url, "head")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            bf = conn.execute(
                "SELECT effective_source_version, effective_shift_code, effective_is_night, "
                "had_zero_delta_transition FROM external_support_billed_state "
                "WHERE tenant_id = %s AND home_ward_id = %s AND staff_id = %s "
                "AND source_ward_id = %s AND source_period_id = %s AND work_date = '2026-08-10'",
                (t, wa, sa1_id, wb, p1_id),
            ).fetchone()
            assert bf == (1, "E", True, False), f"Expected 0031 backfill row, got {bf}"

        app_31 = create_app(privacy_settings(app_dsn))
        with psycopg.connect(owner_dsn, autocommit=True) as conn, TestClient(app_31) as tc:
            hb_api_31 = Api(tc, env["hb_tok"])
            # v2: Swap E(¥80) -> N(¥80)
            _publish_host_version(
                conn,
                hb_api_31,
                tenant_id=t,
                host_ward_id=wb,
                period_id=p1_id,
                version=2,
                actor_id=env["hb"],
                start_date="2026-08-10",
                sb1_shift_day0="A",
                ext_assignment=ext_n,
            )
            # Raise N to ¥120
            r_up = tc.patch(
                f"{API}/hours-payroll/night-standards/{std_n_id}",
                headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
                json={"expected_version": 1, "unit_amount_cents": 12000},
            )
            assert r_up.status_code == 200, r_up.text
            # v3: Unrelated republish -> net delta MUST be 0!
            _publish_host_version(
                conn,
                hb_api_31,
                tenant_id=t,
                host_ward_id=wb,
                period_id=p1_id,
                version=3,
                actor_id=env["hb"],
                start_date="2026-08-10",
                sb1_shift_day0=OFF_CODE,
                ext_assignment=ext_n,
            )
            deltas = conn.execute(
                "SELECT delta_amount_cents FROM settlement_delta_record "
                "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-08'",
                (t, wa),
            ).fetchall()
            assert deltas == [], f"Unexpected delta on upgraded 0030->0031 path: {deltas}"
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 4. [Item 7a] Settled 0029 Wrongly-Priced 0027 Delta Compensation + Preflight
# ---------------------------------------------------------------------------


def test_r7b_item7_settled_0029_wrongly_priced_delta_compensation_and_preflight(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """Item 7a:
    1. 0027 zero-amount ext_plan delta -> 0029 updates it in-place to wrong ¥80 (8000, from
       unpublished draft v2 'E' while published v1 was 'N' = ¥120) -> month settled -> upgrade to
       0030 (missed!) -> upgrade to 0031:
       - Original settled row remains untouched at 8000!
       - Next unsettled month gets ONE +4000 compensating row (`ext_plan_0031_adj:<orig_id>`)!
       - Re-running 0031 data fix SQL is idempotent (still 1 row)!
       - Subsequent unrelated republish sums `ext_plan_0031_adj:` and produces 0 bogus delta!
    2. Insufficient-evidence settled 0029 delta (multi-rate ward, no published provenance) ->
       NOT guessed, AND `upgrade_preflight` flags exact issue with `blocked_operation`,
       `reconciler_role`, and `remediation` steps!
    """
    dbname = f"r7b_item7a_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R7B已结0029纠偏医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            wb = admin.create_ward(conn, t, "WB", "心内二区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "心内一护长", "head_nurse", [wa])
            hb = admin.create_user(conn, t, "心内二护长", "head_nurse", [wb])

            sa1_id = uuid7()
            sb1_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES "
                "(%s, %s, %s, 'SA1', 'E001', '陈一', ARRAY['N2']), "
                "(%s, %s, %s, 'SB1', 'E002', '林二', ARRAY['N2'])",
                (sa1_id, t, wa, sb1_id, t, wb),
            )
            conn.execute(
                "INSERT INTO staff_support_ward "
                "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, "
                "created_by) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid7(), t, da, sa1_id, wa, wb, nd),
            )
            for wid in (wa, wb):
                conn.execute(
                    "INSERT INTO shift_type "
                    "(id, tenant_id, ward_id, code, display_name, color, state, segments, "
                    "paid_minutes, tags, is_night, night_allowance_eligible, sort_order) VALUES "
                    "(%s, %s, %s, 'A', '白班', '#1677ff', 'work', %s, 480, ARRAY['day'], "
                    "false, false, 0), "
                    "(%s, %s, %s, 'E', '小夜', '#722ed1', 'work', %s, 480, ARRAY['night'], "
                    "true, true, 1), "
                    "(%s, %s, %s, 'N', '大夜', '#13c2c2', 'work', %s, 480, ARRAY['night'], "
                    "true, true, 2), "
                    "(%s, %s, %s, %s, '休', '#8c8c8c', 'rest', '[]'::jsonb, 0, '{}'::text[], "
                    "false, false, 3)",
                    (
                        uuid7(),
                        t,
                        wid,
                        Jsonb([{"start": "08:00", "end": "16:00"}]),
                        uuid7(),
                        t,
                        wid,
                        Jsonb([{"start": "16:00", "end": "00:00"}]),
                        uuid7(),
                        t,
                        wid,
                        Jsonb([{"start": "22:00", "end": "06:00"}]),
                        uuid7(),
                        t,
                        wid,
                        OFF_CODE,
                    ),
                )
            conn.execute(
                "INSERT INTO night_allowance_standard "
                "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, "
                "unit_amount_cents, effective_from, active, version, created_by, updated_by) "
                "VALUES "
                "(%s, %s, 'tenant', %s, 'E', '*', 8000, '2026-01-01', true, 1, %s, %s), "
                "(%s, %s, 'tenant', %s, 'N', '*', 12000, '2026-01-01', true, 1, %s, %s)",
                (uuid7(), t, t, nd, nd, uuid7(), t, t, nd, nd),
            )

            def _ext_asgn(work_date_s: str, code: str) -> list[dict[str, Any]]:
                return [
                    {
                        "assignment_id": f"ext-{work_date_s}-{code}",
                        "staff": "SA1",
                        "staff_id": str(sa1_id),
                        "home_ward_id": str(wa),
                        "is_external_support": True,
                        "date": work_date_s,
                        "slot": "primary",
                        "shift_code": code,
                        "is_night": True,
                        "paid_minutes": 480,
                        "segments": (
                            [{"start": "16:00", "end": "00:00"}]
                            if code == "E"
                            else [{"start": "22:00", "end": "06:00"}]
                        ),
                    }
                ]

            # Case 1 (Provenance proves N=12000; 0029 updated 0027 delta in-place to wrong ¥80
            # = 8000 before 2026-07 was settled, freezing the +8000 row):
            # Period P1 (2026-06): 2026-06 settled in WA; WB publishes v2 adding SA1 on N (¥120),
            # 0027 created delta (+1 night, 0 cents), 0029 updated it in-place to +8000 (wrong!),
            # then 2026-07 was settled (freezing the +8000 delta)!
            p1 = uuid7()
            conn.execute(
                "INSERT INTO schedule_period "
                "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
                "VALUES (%s, %s, %s, '2026-06-08', '2026-06-14', 2, 2)",
                (p1, t, wb),
            )
            conn.execute(
                "INSERT INTO roster_version "
                "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
                "rule_set_version, config_version, requests_version, hard_violations, "
                "publishable, created_by) VALUES "
                "(%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, '[]'::jsonb, 0, 0, 0, 0, true, %s), "
                "(%s, %s, %s, %s, 2, 'manual', '{}'::jsonb, %s, 0, 0, 0, 0, true, %s)",
                (
                    uuid7(),
                    t,
                    wb,
                    p1,
                    hb,
                    uuid7(),
                    t,
                    wb,
                    p1,
                    Jsonb(_ext_asgn("2026-06-08", "N")),
                    hb,
                ),
            )
            conn.execute(
                "INSERT INTO roster_publication "
                "(id, tenant_id, ward_id, period_id, version, kind, changes, notify, published_by) "
                "VALUES "
                "(%s, %s, %s, %s, 1, 'publish', '[]'::jsonb, '{}'::text[], %s), "
                "(%s, %s, %s, %s, 2, 'change', '[]'::jsonb, '{}'::text[], %s)",
                (uuid7(), t, wb, p1, hb, uuid7(), t, wb, p1, hb),
            )
            # Settle 2026-06 in WA
            claim_jun = uuid7()
            conn.execute(
                "INSERT INTO night_allowance_claim "
                "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
                "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
                "settled_by, settled_at, created_by) VALUES "
                "(%s, %s, %s, '2026-06', 'settled', 0, 0, 0, 0, %s, now(), %s)",
                (claim_jun, t, wa, nd, ha),
            )
            # 0027 created delta (+1 night, 0 cents) targeting 2026-07
            orig_delta_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06', '2026-07', %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', 480, 480, 1, 0, '0027 add N delta', 'pending', %s)",
                (
                    orig_delta_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    p1,
                    f"ext_plan:{wb}:{p1}:{sa1_id}:2026-06-08:2026-06:v2",
                    hb,
                ),
            )

            # Case 2 (Insufficient evidence): Period P2 (2026-05), NO published provenance on
            # multi-rate ward, only unpublished draft -> 0029 guesses -8000, then settled!
            p2 = uuid7()
            conn.execute(
                "INSERT INTO schedule_period "
                "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
                "VALUES (%s, %s, %s, '2026-05-04', '2026-05-10', 2, 2)",
                (p2, t, wb),
            )
            conn.execute(
                "INSERT INTO roster_version "
                "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
                "rule_set_version, config_version, requests_version, hard_violations, "
                "publishable, created_by) VALUES "
                "(%s, %s, %s, %s, 1, 'manual', '{}'::jsonb, %s, 0, 0, 0, 0, true, %s), "
                "(%s, %s, %s, %s, 2, 'manual', '{}'::jsonb, '[]'::jsonb, 0, 0, 0, 0, true, %s)",
                (
                    uuid7(),
                    t,
                    wb,
                    p2,
                    Jsonb(_ext_asgn("2026-05-04", "E")),
                    hb,
                    uuid7(),
                    t,
                    wb,
                    p2,
                    hb,
                ),
            )
            conn.execute(
                "INSERT INTO roster_publication "
                "(id, tenant_id, ward_id, period_id, version, kind, changes, notify, published_by) "
                "VALUES (%s, %s, %s, %s, 2, 'publish', '[]'::jsonb, '{}'::text[], %s)",
                (uuid7(), t, wb, p2, hb),
            )
            ambig_settled_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-05', '2026-07', %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', -480, -480, -1, 0, '0027 ambig removal', 'pending', %s)",
                (
                    ambig_settled_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    p2,
                    f"ext_plan:{wb}:{p2}:{sa1_id}:2026-05-04:2026-05:v2",
                    hb,
                ),
            )
            hb_tok = admin.issue_token(conn, hb)

        # Upgrade 0027 -> 0029
        migrate.upgrade(owner_url, "0029")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            # Simulate 0029 having priced orig_delta_id in-place to wrong ¥80 (8000 cents)
            # (e.g. from wrong live/fallback rate before settlement), and verify ambig_settled_id
            # was priced -8000 by 0029 from unpublished draft v1!
            conn.execute(
                "UPDATE settlement_delta_record SET delta_amount_cents = 8000 WHERE id = %s",
                (orig_delta_id,),
            )
            amb_29 = conn.execute(
                "SELECT delta_amount_cents FROM settlement_delta_record WHERE id = %s",
                (ambig_settled_id,),
            ).fetchone()
            assert amb_29 == (-8000,), amb_29

            # Now Home Ward A settles 2026-07 (freezing BOTH deltas as settled!)
            claim_jul = uuid7()
            conn.execute(
                "INSERT INTO night_allowance_claim "
                "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
                "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
                "created_by) VALUES (%s, %s, %s, '2026-07', 'draft', 0, 0, 0, 0, %s)",
                (claim_jul, t, wa, ha),
            )
            conn.execute(
                "UPDATE settlement_delta_record "
                "SET target_claim_id = %s, status = 'settled' WHERE id = ANY(%s)",
                (claim_jul, [orig_delta_id, ambig_settled_id]),
            )
            conn.execute(
                "UPDATE night_allowance_claim SET status = 'settled', settled_by = %s, "
                "settled_at = now() WHERE id = %s",
                (nd, claim_jul),
            )

        # Upgrade 0029 -> 0030 (confirm 0030 missed the already-settled 8000 row!)
        migrate.upgrade(owner_url, "0030")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            adj_on_30 = conn.execute(
                "SELECT count(*) FROM settlement_delta_record WHERE original_record_id = %s",
                (orig_delta_id,),
            ).fetchone()
            assert adj_on_30 == (0,), f"Expected 0030 to miss settled 0029 wrong row: {adj_on_30}"

        # Upgrade 0030 -> 0031 first to verify 0031 compensation & idempotency directly!
        migrate.upgrade(owner_url, "0031")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            # Original settled row MUST stay untouched at 8000!
            orig_row = conn.execute(
                "SELECT delta_amount_cents, status FROM settlement_delta_record WHERE id = %s",
                (orig_delta_id,),
            ).fetchone()
            assert orig_row == (8000, "settled"), orig_row

            # Next open month (2026-08) MUST have ONE +4000 compensating row!
            adj_rows = conn.execute(
                "SELECT correction_key, target_month, delta_night_count, delta_amount_cents "
                "FROM settlement_delta_record "
                "WHERE original_record_id = %s AND correction_key LIKE 'ext_plan_0031_adj:%%'",
                (orig_delta_id,),
            ).fetchall()
            assert adj_rows == [(f"ext_plan_0031_adj:{orig_delta_id}", "2026-08", 0, 4000)], (
                adj_rows
            )

            # Ambiguous settled 0029 row MUST NOT have a guessed compensating row!
            amb_adj = conn.execute(
                "SELECT id FROM settlement_delta_record WHERE original_record_id = %s",
                (ambig_settled_id,),
            ).fetchall()
            assert amb_adj == [], f"Ambiguous settled 0029 row was guessed: {amb_adj}"

            # Re-running 0031 data fix SQL MUST be idempotent (still exactly 1 row)!
            import importlib

            mod_0031 = importlib.import_module(
                "nsched_api.migrations.versions.0031_codex_audit_r7_final_closure"
            )
            conn.execute(mod_0031.R7B_DATA_FIX_SQL)
            adj_rows_again = conn.execute(
                "SELECT correction_key, delta_amount_cents FROM settlement_delta_record "
                "WHERE original_record_id = %s AND correction_key LIKE 'ext_plan_0031_adj:%%'",
                (orig_delta_id,),
            ).fetchall()
            assert adj_rows_again == [(f"ext_plan_0031_adj:{orig_delta_id}", 4000)], adj_rows_again

        # Upgrade 0031 -> head (0032)!
        migrate.upgrade(owner_url, "head")

        # Subsequent unrelated republish of P1 (v3) in Host Ward B MUST produce 0 bogus delta!
        app_31 = create_app(privacy_settings(app_dsn))
        with psycopg.connect(owner_dsn, autocommit=True) as conn, TestClient(app_31) as tc:
            _publish_host_version(
                conn,
                Api(tc, hb_tok),
                tenant_id=t,
                host_ward_id=wb,
                period_id=p1,
                version=3,
                actor_id=hb,
                start_date="2026-06-08",
                sb1_shift_day0=OFF_CODE,
                ext_assignment=_ext_asgn("2026-06-08", "N")[0],
            )
            v3_deltas = conn.execute(
                "SELECT correction_key, delta_amount_cents FROM settlement_delta_record "
                "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-06' "
                "AND correction_key LIKE '%%:v3'",
                (t, wa),
            ).fetchall()
            assert v3_deltas == [], f"Unrelated republish emitted bogus delta: {v3_deltas}"

        # Preflight MUST flag and block insufficient-evidence settled 0029 delta!
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        pf_path = tmp_path / "item7a_preflight.json"
        pf = preflight(udb, "before-resume", pf_path)
        assert pf_path.exists(), (pf.stdout, pf.stderr)
        assert pf.returncode == 2, (pf.stdout, pf.stderr)
        rep = json.loads(pf_path.read_text(encoding="utf-8"))
        assert rep["status"] == "blocked", rep
        assert rep["can_upgrade"] is False and rep["can_resume"] is False, rep
        assert "PREFLIGHT_RECONCILIATION_BLOCKED_AMBIGUOUS_EXT_DELTAS" in rep["blockers"], rep
        assert rep["reconciliation_counts"]["ambiguous_settled_0029_ext_deltas"] == 1, rep
        assert "RECONCILE_0029_SETTLED_EXT_DELTAS_AMBIGUOUS" in rep["reconciliation_warnings"], rep
        actions = {a["code"]: a for a in rep.get("reconciliation_actions", [])}
        assert "RECONCILE_0029_SETTLED_EXT_DELTAS_AMBIGUOUS" in actions, rep
        act = actions["RECONCILE_0029_SETTLED_EXT_DELTAS_AMBIGUOUS"]
        assert "upgrade_to_0032" in act["blocked_operation"], act
        assert "nursing_dept" in act["reconciler_role"], act
        assert "upgrade_preflight" in act["remediation"], act
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 5. [Item 7b] Honest Downgrade Guards & Supported Downgrade Preflight
# ---------------------------------------------------------------------------


def test_r7b_item7_downgrade_guards_and_supported_preflight(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """Item 7b:
    (a) Clean DB: 0031 -> 0030 -> 0031 passes cleanly (tables 57->56->57, secdef 26->25->26).
    (b) DB with real ext_plan_0031_adj -> 0031.downgrade() AND check_downgrade_preflight REFUSE.
    (c) DB with real had_zero_delta_transition (E80->N80) -> 0031.downgrade() AND
        check_downgrade_preflight REFUSE.
    (d) DB at 0030 with real ext_plan_0030_adj -> check_downgrade_preflight(...,
        '0029_codex_audit_r5_final_closure') AND CLI `--check-downgrade` REFUSE!
    """
    dbname = f"r7b_item7b_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        # (a) Clean 0031 -> 0030 -> 0031 roundtrip
        migrate.upgrade(owner_url, "0031")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0031",)
            cnt_31 = conn.execute(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.prosecdef = true"
            ).fetchone()
            assert cnt_31 == (26,)

        with connect_dicts(owner_dsn) as dconn:
            pf_clean = upgrade_preflight.check_downgrade_preflight(
                dconn, "0030_codex_audit_r6_final_closure"
            )
            assert pf_clean["can_downgrade"] is True, pf_clean

        command.downgrade(migrate.config(owner_url), "0030")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0030",)
            assert conn.execute(
                "SELECT to_regclass('public.external_support_billed_state')"
            ).fetchone() == (None,)
            cnt_30 = conn.execute(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.prosecdef = true"
            ).fetchone()
            assert cnt_30 == (25,)

        # Seed tenant/ward/staff on 0030 and test (d) 0030 -> 0029 preflight guard!
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R7B降级守卫医院")
            ca = admin.create_site(conn, t, "CA", "本部")
            da = admin.create_department(conn, t, "DA", "大科", ca)
            wa = admin.create_ward(conn, t, "WA", "一区", [ca], department_id=da)
            wb = admin.create_ward(conn, t, "WB", "二区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            s1 = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
                "VALUES (%s, %s, %s, 'S1', 'E1', '护一')",
                (s1, t, wa),
            )
            adj30_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, delta_night_count, "
                "delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06', '2026-07', %s, 'settlement_delta_record', %s, "
                "'night_allowance', 0, 0, 0, 4000, '0030 adj', 'pending', %s)",
                (adj30_id, t, wa, s1, wa, uuid7(), f"ext_plan_0030_adj:{uuid7()}", nd),
            )

        with connect_dicts(owner_dsn) as dconn:
            pf_30_29 = upgrade_preflight.check_downgrade_preflight(
                dconn, "0029_codex_audit_r5_final_closure"
            )
            assert pf_30_29["can_downgrade"] is False, pf_30_29
            assert "DOWNGRADE_0030_EXT_PLAN_ADJ_EXISTS" in pf_30_29["blockers"], pf_30_29

        # CLI `--check-downgrade 0029_codex_audit_r5_final_closure` MUST refuse with exit code 2!
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        cli_rep = tmp_path / "downgrade_30_29.json"
        cli = subprocess.run(
            [
                sys.executable,
                "-m",
                "nsched_api.upgrade_preflight",
                "--check-downgrade",
                "0029_codex_audit_r5_final_closure",
                "--report",
                str(cli_rep),
            ],
            env=isolated_env(udb),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert cli.returncode == 2, (cli.stdout, cli.stderr)
        cli_body = json.loads(cli_rep.read_text(encoding="utf-8"))
        assert cli_body["can_downgrade"] is False
        assert "DOWNGRADE_0030_EXT_PLAN_ADJ_EXISTS" in cli_body["blockers"]

        # Re-upgrade 0030 -> 0031!
        migrate.upgrade(owner_url, "0031")

        # (b) DB at 0031 with ext_plan_0031_adj -> 0031.downgrade() AND preflight REFUSE!
        adj31_id = uuid7()
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, delta_night_count, "
                "delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06', '2026-08', %s, 'settlement_delta_record', %s, "
                "'night_allowance', 0, 0, 0, 4000, '0031 adj', 'pending', %s)",
                (adj31_id, t, wa, s1, wa, uuid7(), f"ext_plan_0031_adj:{uuid7()}", nd),
            )
        with connect_dicts(owner_dsn) as dconn:
            pf_31_adj = upgrade_preflight.check_downgrade_preflight(dconn, "0030")
            assert pf_31_adj["can_downgrade"] is False, pf_31_adj
            assert "DOWNGRADE_0031_EXT_PLAN_ADJ_EXISTS" in pf_31_adj["blockers"], pf_31_adj
        with pytest.raises(Exception, match="ext_plan_0031_adj|0031->0030"):
            command.downgrade(migrate.config(owner_url), "0030")

        # Remove ext_plan_0031_adj, then insert had_zero_delta_transition=true -> (c) REFUSES!
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute("DELETE FROM settlement_delta_record WHERE id = %s", (adj31_id,))
            conn.execute(
                "INSERT INTO external_support_billed_state "
                "(tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, "
                "work_date, original_month, effective_source_version, effective_shift_code, "
                "effective_is_night, effective_workload_minutes, effective_performance_minutes, "
                "had_zero_delta_transition) VALUES "
                "(%s, %s, %s, %s, %s, '2026-07-06', '2026-07', 2, 'N', true, 480, 480, true)",
                (t, wa, s1, wb, uuid7()),
            )
        with connect_dicts(owner_dsn) as dconn:
            pf_31_z = upgrade_preflight.check_downgrade_preflight(dconn, "0030")
            assert pf_31_z["can_downgrade"] is False, pf_31_z
            assert "DOWNGRADE_0031_ZERO_DELTA_TRANSITION_EXISTS" in pf_31_z["blockers"], pf_31_z
        with pytest.raises(Exception, match="zero-delta|external_support_billed_state|0031->0030"):
            command.downgrade(migrate.config(owner_url), "0030")
    finally:
        cluster.drop_database(dbname)
