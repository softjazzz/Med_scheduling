"""Codex Round-5 Batch R5-B closure regression suite (strict TDD red -> green).

Covers all 5 P1s + 1 P2 + migration 0029 upgrade/downgrade verification:
1. [P1-1] Temporary `dept_head_nurse` delegation is NOT promoted into permanent `org_assignment`
   without trusted employment evidence, `read`-only `org_assignment` + temporary `write`
   delegation stays `access_mode == 'read'`, and `upgrade_preflight` surfaces uncorroborated
   merged delegation rows.
2. [P1-2] Cross-ward staff `code` / `employee_no` collision never leaks unrelated Ward C nurse's
   night history into Ward A / Ward B (`published_external_night_audit`,
   `published_support_staff_night_audit`, `/validate`, joint solve), while verified HR transfer
   lineage continuity STILL works.
3. [P1-4] Unrelated Host Ward B republish after a rate-table edit never mutates an untouched
   settled nurse's payable amount (and reversals use exact booked amount); original settled month
   `actual_attendance` precedence blocks bogus `published_plan` night-count/amount deltas.
4. [P1-5] Pre-existing `0027` zero-amount `ext_plan:*` deltas (both `pending` and `settled`)
   are reported by `upgrade_preflight` and compensated idempotently by `0029`.
5. [P1-6] `0022 -> 0029` preserves two distinct nights (`06-09` planned + `06-10` unplanned
   `0022`-format manual `actual_attendance` == 2 nights) AND same-night dedup (`06-09` + `06-09`
   == 1 night), while all 3 `0026 (fede21b) -> 0029` cases continue passing and `upgrade_preflight`
   surfaces genuinely ambiguous frozen rows.
6. [P2-2] `POST /hospital-shift-templates/{id}/sync` idempotent replay filters revoked ward IDs
   and recalculates visible `created_count` / `updated_count`.
7. Clean `0029 -> 0028` downgrade & lossy downgrade guard for `settlement_delta_record` rows.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from conftest import Api, privacy_settings
from fastapi.testclient import TestClient
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve
from psycopg.types.json import Jsonb
from upgrade_fixture import UpgradeDatabase, preflight
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.app import create_app
from nsched_api.auth import load_principal
from nsched_api.db import Database
from nsched_api.domain.joint_snapshot import build_joint_snapshot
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
            Jsonb({"SB1": [sb1_shift_day0] + [OFF_CODE] * 6}),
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
# 1. [P1-1] Temporary dept_head_nurse Delegation Not Promoted / Elevated
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("start_rev", ["0022", "0026"])
def test_r5b_p1_1_dept_head_nurse_delegation_not_promoted_or_elevated_and_preflight(
    cluster: LocalCluster,
    tmp_path: Path,
    start_rev: str,
) -> None:
    """P1-1:
    1. Delegation-only dept_head_nurse (no trusted home-dept evidence) upgraded to 0029 and
       delegation revoked -> org_assignment does NOT exist and dept pregnancy read is DENIED.
    2. read-only org_assignment + temporary write delegation on same dept upgraded to 0029 and
       delegation revoked -> org_assignment remains active with access_mode == 'read' (NOT 'write')
       for BOTH audit-evidenced and user_ward-evidenced cases.
    3. upgrade_preflight surfaces uncorroborated merged delegation rows clearly.
    """
    dbname = f"r5b_p1_1_{start_rev}_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, start_rev)
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, f"R5B_P1_1_{start_rev}")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)

            nd = admin.create_user(conn, t, "全院护理部", "nursing_dept")
            admin.grant_org_scope(owner := conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(owner, t, "心内一护长", "head_nurse", [wa])

            sa1_id = uuid7()
            owner.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '孕护一', ARRAY['N2'])",
                (sa1_id, t, wa),
            )
            today = date.today()
            owner.execute(
                "INSERT INTO staff_pregnancy_lactation "
                "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
                "recorded_by) "
                "VALUES (%s, %s, %s, %s, 'pregnancy', %s, %s, %s)",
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

            # Case 1: Delegation-only dept_head_nurse (NO user_ward, NO staff_id, NO org audit)
            dh_deleg_only = admin.create_user(owner, t, "临时委派科护长", "dept_head_nurse")
            deleg_only_id = admin.grant_org_scope(
                owner,
                t,
                dh_deleg_only,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd,
            )
            owner.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'specialist.grant', 'user', %s, %s, 'r5b-p11-only')",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_deleg_only),
                    Jsonb({"grant_ids": [str(deleg_only_id)]}),
                ),
            )

            # Case 2a: read-only org_assignment (with org_assignment.grant audit) + temporary write
            # delegation merged on same department DA
            dh_read_audit = admin.create_user(owner, t, "只读审计科护长", "dept_head_nurse")
            owner.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'org_assignment.grant', 'user', %s, %s, 'r5b-p11-orig-read')",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_read_audit),
                    Jsonb(
                        {
                            "scope_level": "department",
                            "scope_id": str(da),
                            "access_mode": "read",
                            "grant_kind": "org_assignment",
                        }
                    ),
                ),
            )
            deleg_read_audit_id = admin.grant_org_scope(
                owner,
                t,
                dh_read_audit,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd,
            )
            owner.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'specialist.grant', 'user', %s, %s, 'r5b-p11-write-deleg')",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_read_audit),
                    Jsonb({"grant_ids": [str(deleg_read_audit_id)]}),
                ),
            )

            # Case 2b: read-only org_assignment backed by user_ward home link (no org_assignment
            # audit) + temporary write delegation merged on same department DA
            dh_read_home = admin.create_user(owner, t, "只读归属科护长", "dept_head_nurse", [wa])
            deleg_read_home_id = admin.grant_org_scope(
                owner,
                t,
                dh_read_home,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd,
            )
            owner.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'specialist.grant', 'user', %s, %s, 'r5b-p11-home-deleg')",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_read_home),
                    Jsonb({"grant_ids": [str(deleg_read_home_id)]}),
                ),
            )

            nd_tok = admin.issue_token(owner, nd)
            dh_deleg_only_tok = admin.issue_token(owner, dh_deleg_only)

        # Preflight before-upgrade MUST surface uncorroborated merged delegation rows clearly
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        before_path = tmp_path / f"p11_{start_rev}_before.json"
        pf_res = preflight(udb, "before-upgrade", before_path)
        assert pf_res.returncode == 0, pf_res.stdout
        pf_report = json.loads(before_path.read_text(encoding="utf-8"))
        assert pf_report["reconciliation_counts"]["uncorroborated_dept_delegations"] >= 1, pf_report
        assert "RECONCILE_UNCORROBORATED_DEPT_DELEGATIONS" in pf_report["reconciliation_warnings"]

        # Upgrade start_rev -> 0029
        migrate.upgrade(owner_url, "0029")

        # Revoke all 3 temporary delegations via API
        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            nd_api = Api(tc, nd_tok)
            for gid in (deleg_only_id, deleg_read_audit_id, deleg_read_home_id):
                r_rev = nd_api.post(f"/admin/specialist-grants/{gid}/revoke", {})
                assert r_rev.status_code == 200, r_rev.text

            # Delegation-only dept_head_nurse MUST be denied dept pregnancy read!
            dh_only_api = Api(tc, dh_deleg_only_tok)
            r_preg = dh_only_api.get(f"/wards/{wa}/staff/{sa1_id}/pregnancy-lactation")
            assert r_preg.status_code == 403, r_preg.text

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            # Case 1: delegation-only MUST NOT have any org_assignment row
            only_oa = conn.execute(
                "SELECT id, access_mode, revoked_at FROM user_org_scope "
                "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                "AND grant_kind = 'org_assignment'",
                (dh_deleg_only, da),
            ).fetchall()
            assert only_oa == [], f"Unexpected permanent org_assignment: {only_oa}"

            # Case 2a & 2b: org_assignment remains active with access_mode == 'read' (NOT 'write')!
            for label, uid in (
                ("audit-backed", dh_read_audit),
                ("home-ward-backed", dh_read_home),
            ):
                oa_rows = conn.execute(
                    "SELECT access_mode, revoked_at FROM user_org_scope "
                    "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                    "AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                    (uid, da),
                ).fetchall()
                assert oa_rows == [("read", None)], (
                    f"{label}: expected [('read', None)], got {oa_rows}"
                )

        db = Database(app_dsn)
        db.open()
        try:
            with db.tx() as c:
                p_only = load_principal(c, dh_deleg_only)
                p_audit = load_principal(c, dh_read_audit)
                p_home = load_principal(c, dh_read_home)
            assert p_only is not None and wa not in p_only.pregnancy_read_ward_ids
            assert p_only is not None and wa not in p_only.read_ward_ids
            assert p_audit is not None and wa in p_audit.pregnancy_read_ward_ids
            assert p_audit is not None and wa not in p_audit.write_ward_ids
            assert p_home is not None and wa in p_home.pregnancy_read_ward_ids
        finally:
            db.close()
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 2. [P1-2] Cross-Ward Staff Collision Isolated & HR Transfer Preserved
# ---------------------------------------------------------------------------


def test_r5b_p1_2_cross_ward_staff_collision_isolated_and_hr_transfer_preserved(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """P1-2:
    1. Ward A nurse (code='N01', employee_no='COLLIDE-01') supports Ward B; unrelated Ward C nurse
       ALSO has code='N01' and employee_no='COLLIDE-01' with recent published night shifts in
       Ward C -> MUST NOT leak into Ward A or Ward B night audit, /validate, or joint solve!
    2. HR-transferred nurse (Ward C -> Ward A via /integrations/hr/sync allow_cross_ward_transfer)
       with a pre-transfer published night shift in Ward C -> night history MUST carry over into
       Ward A & Ward B night audit and enforce 48h interval on /validate!
    """
    env = _seed_world(owner, client, "R5B跨病区撞号隔离医院")
    t, da, wa, wb, wc = env["tenant"], env["da"], env["wa"], env["wb"], env["wc"]
    nd_api: Api = env["nd_api"]
    dh_a_api: Api = env["dh_a_api"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]
    hc_api: Api = env["hc_api"]

    # Strict night governance: 48h interval, monthly_night_max=1
    r_gov = nd_api.put(
        f"/rule-governance/scopes/tenant/{t}",
        {
            "expected_version": 0,
            "night_interval_hours": 48,
            "monthly_night_max": 1,
            "consecutive_night_max": 1,
            "daily_work_minutes_max": 720,
        },
    )
    assert r_gov.status_code == 200, r_gov.text

    # Ward A nurse N01 + unrelated Ward C nurse ALSO named code='N01' & employee_no='COLLIDE-01'
    na_n01 = ha_api.post(
        f"/wards/{wa}/staff",
        {
            "code": "N01",
            "employee_no": "COLLIDE-01",
            "name": "甲区撞号护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    nc_n01 = hc_api.post(
        f"/wards/{wc}/staff",
        {
            "code": "N01",
            "employee_no": "COLLIDE-01",
            "name": "丙区无关护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    # Ward C nurse TR01 who WILL legitimately HR-transfer to Ward A
    nc_tr = hc_api.post(
        f"/wards/{wc}/staff",
        {
            "code": "TR01",
            "employee_no": "EMP-TR-01",
            "name": "调动护士",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()

    # Grant Ward A's N01 to support Ward B
    r_sup = dh_a_api.post(
        f"/departments/{da}/support-wards",
        {"staff_id": na_n01["id"], "home_ward_id": str(wa), "support_ward_id": str(wb)},
    )
    assert r_sup.status_code == 201, r_sup.text

    # Publish Ward C period 2026-11-30..2026-12-06 with BOTH N01 and TR01 working night N on 12-06
    pc = hc_api.post(
        f"/wards/{wc}/periods", {"start_date": "2026-11-30", "end_date": "2026-12-06"}
    ).json()
    r_sc = hc_api.post(
        f"/wards/{wc}/periods/{pc['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "N01": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N"],
                "TR01": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N"],
            },
        },
    )
    assert r_sc.status_code == 201, r_sc.text
    assert (
        hc_api.post(
            f"/wards/{wc}/periods/{pc['id']}/publish",
            {"expected_version": r_sc.json()["version"]},
        ).status_code
        == 200
    )

    # HR transfer TR01 from Ward C -> Ward A (code='TR_A') and grant support to Ward B
    r_tr = nd_api.post(
        "/integrations/hr/sync",
        {
            "delivery_id": "r5b-p12-transfer",
            "allow_cross_ward_transfer": True,
            "records": [
                {
                    "external_emp_no": "EMP-TR-01",
                    "name": "调动护士",
                    "ward_code": "WA",
                    "staff_code": "TR_A",
                    "staff_level": "N2",
                }
            ],
        },
    )
    assert r_tr.status_code == 200, r_tr.text
    tr_new_id = r_tr.json()["records"][0]["staff_id"]
    assert (
        dh_a_api.post(
            f"/departments/{da}/support-wards",
            {"staff_id": tr_new_id, "home_ward_id": str(wa), "support_ward_id": str(wb)},
        ).status_code
        == 201
    )

    # 1. Direct SQL audit checks: N01 has 0 Ward C rows; TR_A retains Ward C's 2026-12-06 night!
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as c:
            p_ha = load_principal(c, env["ha"])
            p_hb = load_principal(c, env["hb"])
        assert p_ha is not None and p_hb is not None

        with db.tx_for_principal(p_ha) as c:
            wa_audit = c.execute(
                "SELECT staff_code, work_date, source_ward_id "
                "FROM published_external_night_audit(%s, '2026-12-01', '2026-12-31')",
                (wa,),
            ).fetchall()
        assert not any(r["staff_code"] == "N01" for r in wa_audit), (
            f"Unrelated Ward C N01 leaked into Ward A audit: {wa_audit}"
        )
        assert any(
            r["staff_code"] == "TR_A"
            and r["work_date"] == date(2026, 12, 6)
            and r["source_ward_id"] == wc
            for r in wa_audit
        ), f"HR-transferred TR_A lost Ward C history: {wa_audit}"

        with db.tx_for_principal(p_hb) as c:
            wb_audit = c.execute(
                "SELECT staff_id, staff_code, work_date, source_ward_id "
                "FROM published_support_staff_night_audit(%s, '2026-12-01', '2026-12-31')",
                (wb,),
            ).fetchall()
        assert not any(str(r["staff_id"]) == na_n01["id"] for r in wb_audit), (
            f"Unrelated Ward C N01 leaked into Ward B supporter audit: {wb_audit}"
        )
        assert any(
            str(r["staff_id"]) == tr_new_id
            and r["work_date"] == date(2026, 12, 6)
            and r["source_ward_id"] == wc
            for r in wb_audit
        ), f"HR-transferred TR_A lost Ward C history in supporter audit: {wb_audit}"

        # 2. /validate in Ward A: N01 on 2026-12-07 MUST PASS (0 hard violations);
        #    TR_A on 2026-12-07 MUST FAIL (gov-night-interval & gov-monthly-night-max)!
        pa = ha_api.post(
            f"/wards/{wa}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
        ).json()
        v_n01 = ha_api.post(
            f"/wards/{wa}/periods/{pa['id']}/rosters/validate",
            {
                "base_version": 0,
                "cells": {
                    "SA1": [OFF_CODE] * 7,
                    "N01": ["N"] + [OFF_CODE] * 6,
                    "TR_A": [OFF_CODE] * 7,
                },
            },
        )
        assert v_n01.status_code == 200, v_n01.text
        assert v_n01.json()["hard_violations"] == 0, v_n01.json()

        v_tr = ha_api.post(
            f"/wards/{wa}/periods/{pa['id']}/rosters/validate",
            {
                "base_version": 0,
                "cells": {
                    "SA1": [OFF_CODE] * 7,
                    "N01": [OFF_CODE] * 7,
                    "TR_A": ["N"] + [OFF_CODE] * 6,
                },
            },
        )
        assert v_tr.status_code == 200, v_tr.text
        tr_rule_ids = {v["rule_id"] for v in v_tr.json()["violations"]}
        assert "gov-night-interval" in tr_rule_ids or "gov-monthly-night-max" in tr_rule_ids, (
            v_tr.json()
        )

        # 3. Joint solve (Ward A + Ward B): force Ward B to need 1 night on 12-07 while SB1 & TR_A
        #    cannot take night -> ONLY N01 can cover Ward B's 12-07 night -> MUST BE FEASIBLE!
        pb = hb_api.post(
            f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
        ).json()
        assert (
            hb_api.put(
                f"/wards/{wb}/rule-set",
                {
                    "expected_version": 0,
                    "rules": [
                        {
                            "rule": {
                                "id": "need-wb-1207-n",
                                "template": "T02",
                                "priority": "hard",
                                "business_label": "B区12-07夜班",
                                "params": {
                                    "shifts": {"codes": ["N"]},
                                    "dates": {"dates": ["2026-12-07"]},
                                    "min": 1,
                                },
                            },
                            "meta": {"reason": "R5-B撞号隔离测试"},
                        },
                        {
                            "rule": {
                                "id": "sb1-no-n",
                                "template": "T03",
                                "priority": "hard",
                                "business_label": "SB1不排夜班",
                                "params": {
                                    "staff": {"ids": ["SB1"]},
                                    "shifts": {"codes": ["N"]},
                                    "mode": "deny",
                                },
                            },
                            "meta": {"reason": "R5-B撞号隔离测试"},
                        },
                    ],
                },
            ).status_code
            == 201
        )
        with db.tx(
            t,
            read_ward_ids=[wa, wb],
            write_ward_ids=[wa, wb],
            read_department_ids=[da],
            write_department_ids=[da],
            actor_role="dept_head_nurse",
        ) as c:
            jsnap = build_joint_snapshot(
                c,
                tenant_id=t,
                department_id=da,
                ward_period_pairs=[(wa, uuid.UUID(pa["id"])), (wb, uuid.UUID(pb["id"]))],
            )
        parsed = parse_problem(jsnap.problem)
        assert parsed.problem is not None, parsed.issues
        res = solve(parsed.problem, SolveOptions(time_limit_s=5.0))
        assert res.status in ("optimal", "feasible"), (
            f"Unrelated Ward C N01 leaked into joint solve making it {res.status}"
        )
    finally:
        db.close()
    assert nc_n01["id"] and nc_tr["id"]


def test_r5b_fix2_check_staff_oncall_duty_conflict_uses_staff_lineage_not_employee_no(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """Fix 2 [P1]: check_staff_oncall_duty_conflict MUST use recursive staff_lineage
    (previous_staff_id) instead of bare employee_no matching:
    1. Unrelated Ward C nurse with the SAME employee_no on duty during check_at -> NO conflict
       for Ward A's nurse (and zero Ward C shift leak).
    2. HR-transferred nurse (Ward C -> Ward A via previous_staff_id) with a published primary
       shift in Ward C during check_at -> conflict IS still detected."""
    env = _seed_world(owner, client, "R5B备班冲突谱系医院")
    wa, wc = env["wa"], env["wc"]
    nd_api: Api = env["nd_api"]
    ha_api: Api = env["ha_api"]
    hc_api: Api = env["hc_api"]

    na_dup = ha_api.post(
        f"/wards/{wa}/staff",
        {
            "code": "ON01",
            "employee_no": "ONCALL-DUP-01",
            "name": "甲区备班护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    nc_dup = hc_api.post(
        f"/wards/{wc}/staff",
        {
            "code": "ON01",
            "employee_no": "ONCALL-DUP-01",
            "name": "丙区同名工号护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()
    nc_tr = hc_api.post(
        f"/wards/{wc}/staff",
        {
            "code": "ONTR1",
            "employee_no": "ONCALL-TR-01",
            "name": "调动备班护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()

    # Publish Ward C period 2026-12-07..12-13: BOTH ON01 & ONTR1 work A (08:00-16:00) on 12-07
    pc = hc_api.post(
        f"/wards/{wc}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    r_sc = hc_api.post(
        f"/wards/{wc}/periods/{pc['id']}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "ON01": ["A"] + [OFF_CODE] * 6,
                "ONTR1": ["A"] + [OFF_CODE] * 6,
            },
        },
    )
    assert r_sc.status_code == 201, r_sc.text
    assert (
        hc_api.post(
            f"/wards/{wc}/periods/{pc['id']}/publish",
            {"expected_version": r_sc.json()["version"]},
        ).status_code
        == 200
    )

    # HR transfer ONTR1 from Ward C -> Ward A (sets previous_staff_id)
    r_tr = nd_api.post(
        "/integrations/hr/sync",
        {
            "delivery_id": "r5b-fix2-oncall-transfer",
            "allow_cross_ward_transfer": True,
            "records": [
                {
                    "external_emp_no": "ONCALL-TR-01",
                    "name": "调动备班护",
                    "ward_code": "WA",
                    "staff_code": "ONTR_A",
                    "staff_level": "N2",
                }
            ],
        },
    )
    assert r_tr.status_code == 200, r_tr.text
    tr_a_id = uuid.UUID(r_tr.json()["records"][0]["staff_id"])

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as c:
            p_ha = load_principal(c, env["ha"])
        assert p_ha is not None
        with db.tx_for_principal(p_ha) as c:
            # 1. Unrelated Ward C ON01 with same employee_no MUST NOT conflict with Ward A ON01
            dup_res = c.execute(
                "SELECT check_staff_oncall_duty_conflict("
                "%s, '2026-12-07 10:00:00+08'::timestamptz, NULL) AS conflict",
                (uuid.UUID(na_dup["id"]),),
            ).fetchone()
            assert dup_res is not None
            assert dup_res["conflict"] is None, (
                f"Unrelated Ward C employee_no leaked oncall conflict: {dup_res['conflict']}"
            )

            # 2. HR-transferred ONTR_A linked via previous_staff_id MUST still detect Ward C shift
            #    while redacting foreign Ward C identifiers for Ward A head_nurse (no WC read scope)
            tr_res = c.execute(
                "SELECT check_staff_oncall_duty_conflict("
                "%s, '2026-12-07 10:00:00+08'::timestamptz, NULL) AS conflict",
                (tr_a_id,),
            ).fetchone()
            assert tr_res is not None
            conflict = tr_res["conflict"]
            assert isinstance(conflict, dict), f"Expected lineage conflict, got {conflict}"
            assert conflict["conflict_kind"] == "published_primary_shift"
            assert conflict["shift_code"] == "A"
            assert "source_ward_id" not in conflict, conflict
            assert "source_period_id" not in conflict, conflict
            assert "source_version" not in conflict, conflict
        with db.tx() as c:
            p_nd = load_principal(c, env["nd"])
        assert p_nd is not None
        with db.tx_for_principal(p_nd) as c:
            tr_nd = c.execute(
                "SELECT check_staff_oncall_duty_conflict("
                "%s, '2026-12-07 10:00:00+08'::timestamptz, NULL) AS conflict",
                (tr_a_id,),
            ).fetchone()
            assert tr_nd is not None and isinstance(tr_nd["conflict"], dict)
            assert tr_nd["conflict"]["source_ward_id"] == str(wc)
    finally:
        db.close()
    assert nc_dup["id"] and nc_tr["id"]


# ---------------------------------------------------------------------------
# 3. [P1-4] Unrelated Republish Rate Change & actual_attendance Precedence
# ---------------------------------------------------------------------------


def test_r5b_p1_4_unrelated_republish_rate_change_and_actual_attendance_precedence(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """P1-4:
    1. Nurse A's external night shift in Month M is settled at ¥80 (8000 cents). Admin edits
       rate rule to ¥100 (10000 cents). Host Ward B modifies an UNRELATED nurse (SB1) and
       republishes -> Nurse A gets 0 new delta and Month M+1 payable does NOT increase by ¥20!
       When Host Ward B later removes Nurse A's night shift -> reversal uses exact booked -8000!
    2. Original Month M for Nurse A was settled with actual_attendance taking precedence over
       published_plan -> Host Ward B republishes/edits published_plan -> Nurse A gets 0 bogus
       night-count / amount delta!
    """
    env = _seed_world(owner, client, "R5B费率不变与实绩优先医院")
    t, da, wa, wb = env["tenant"], env["da"], env["wa"], env["wb"]
    sa1_id = env["sa1_id"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]
    nd_api: Api = env["nd_api"]

    # Create ¥80 (8000 cents) night allowance standard
    r_std = client.post(
        f"{API}/hours-payroll/night-standards",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={
            "scope_level": "tenant",
            "scope_id": str(t),
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 8000,
            "effective_from": "2026-01-01",
        },
    )
    assert r_std.status_code == 201, r_std.text
    std_id = r_std.json()["id"]

    # Grant SA1 (home=WA) to support Host Ward B (WB)
    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, da, sa1_id, wa, wb, env["nd"]),
    )

    # --- Subtest A: Rate change + unrelated republish ---
    p_aug = hb_api.post(
        f"/wards/{wb}/periods", {"start_date": "2026-08-10", "end_date": "2026-08-16"}
    ).json()
    p_aug_id = uuid.UUID(p_aug["id"])

    ext_aug = {
        "assignment_id": "r5b-p14-ext-aug",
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
    }
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_aug_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-08-10",
        sb1_shift_day0="A",
        ext_assignment=ext_aug,
    )

    # Settle Home Ward A for 2026-08 at ¥80 (8000 cents)
    settled_aug = _settle_month(ha_api, nd_api, ward_id=wa, month="2026-08")
    assert settled_aug["total_payable_amount_cents"] == 8000

    # Seed 1 baseline night for Home Ward A in 2026-09
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-09-05', '2026-09', 'plan', 'published_plan', "
        "'seed-sep', 'r5b-p14-sep-seed', 'N', 480, 480, true, true, %s)",
        (uuid7(), t, wa, sa1_id, wa, env["ha"]),
    )

    # Admin updates the effective rate rule from ¥80 (8000) -> ¥100 (10000)
    r_upd = client.patch(
        f"{API}/hours-payroll/night-standards/{std_id}",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"expected_version": 1, "unit_amount_cents": 10000},
    )
    assert r_upd.status_code == 200, r_upd.text

    # Host Ward B modifies UNRELATED nurse SB1 (A -> OFF) and republishes v2; SA1 untouched!
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_aug_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-08-10",
        sb1_shift_day0=OFF_CODE,
        ext_assignment=ext_aug,
    )

    aug_deltas_v2 = owner.execute(
        "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-08'",
        (t, wa),
    ).fetchall()
    assert aug_deltas_v2 == [], (
        f"Bogus rate-change delta emitted on untouched nurse: {aug_deltas_v2}"
    )

    # Month M+1 (2026-09) claim MUST be only the baseline 10000 (NOT 10000 + 2000!)
    sep_claim = ha_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa), "settlement_month": "2026-09"},
    )
    assert sep_claim.status_code == 200, sep_claim.text
    assert sep_claim.json()["total_delta_amount_cents"] == 0
    assert sep_claim.json()["total_payable_amount_cents"] == 10000

    # Bonus: Host Ward B removes SA1's night shift in v3 -> reversal MUST use exact booked -8000!
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_aug_id,
        version=3,
        actor_id=env["hb"],
        start_date="2026-08-10",
        sb1_shift_day0=OFF_CODE,
        ext_assignment=None,
    )
    aug_deltas_v3 = owner.execute(
        "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-08'",
        (t, wa),
    ).fetchall()
    assert aug_deltas_v3 == [(-1, -8000)], f"Expected exact booked reversal -8000: {aug_deltas_v3}"

    # --- Subtest B: Original Month M settled with actual_attendance precedence ---
    p_oct = hb_api.post(
        f"/wards/{wb}/periods", {"start_date": "2026-10-12", "end_date": "2026-10-18"}
    ).json()
    p_oct_id = uuid.UUID(p_oct["id"])
    ext_oct = {
        "assignment_id": "r5b-p14-ext-oct",
        "staff": "SA1",
        "staff_id": str(sa1_id),
        "home_ward_id": str(wa),
        "is_external_support": True,
        "date": "2026-10-12",
        "slot": "primary",
        "shift_code": "N",
        "is_night": True,
        "paid_minutes": 480,
        "segments": [{"start": "22:00", "end": "06:00"}],
    }
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_oct_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-10-12",
        sb1_shift_day0="A",
        ext_assignment=ext_oct,
    )
    # Record higher-precedence actual_attendance for SA1 on 2026-10-12 in Home Ward A
    r_act = ha_api.post(
        "/hours-payroll/entries/supplement",
        {
            "ward_id": str(wa),
            "staff_id": str(sa1_id),
            "work_date": "2026-10-12",
            "caliber": "actual",
            "source_kind": "actual_attendance",
            "source_entity_id": "att-oct-12",
            "shift_code": "N",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "is_night": True,
            "night_allowance_eligible": True,
            "is_cross_midnight": True,
            "idempotency_key": "r5b-p14-oct-actual",
        },
    )
    assert r_act.status_code == 201, r_act.text

    # Settle Home Ward A for 2026-10 (actual_attendance wins over published_plan: 1 night = 10000)
    settled_oct = _settle_month(ha_api, nd_api, ward_id=wa, month="2026-10")
    assert settled_oct["total_payable_amount_cents"] == 10000

    # Host Ward B removes SA1's published_plan on 2026-10-12 and republishes v2
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_oct_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-10-12",
        sb1_shift_day0="A",
        ext_assignment=None,
    )

    oct_deltas = owner.execute(
        "SELECT coalesce(sum(delta_night_count), 0), coalesce(sum(delta_amount_cents), 0) "
        "FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-10'",
        (t, wa),
    ).fetchone()
    assert oct_deltas == (0, 0), f"Bogus night/amount delta despite actual_attendance: {oct_deltas}"


# ---------------------------------------------------------------------------
# 4. [P1-5] Pre-Existing 0027 Zero-Amount External Deltas Compensated
# ---------------------------------------------------------------------------


def test_r5b_p1_5_0027_zero_amount_ext_deltas_compensated_pending_and_settled_and_preflight(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """P1-5: On a 0027 DB with both (a) a pending 0027 zero-amount ext_plan:* delta and
    (b) an already-settled 0027 zero-amount ext_plan:* delta (unit price ¥80 = 8000 cents):
    - upgrade_preflight before-upgrade flags both zero-amount deltas.
    - upgrade 0027 -> 0029 repairs (a) in-place to +8000 cents, keeps (b) immutable while creating
      ONE idempotent compensating delta (+8000 cents) targeting the next unsettled month (2026-09).
    - Next-month (2026-09) claim payable total reflects BOTH +8000 + +8000 = +16000 delta cents!
    """
    dbname = f"r5b_p1_5_mig27_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R5B_0027零金额补偿医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            wb = admin.create_ward(conn, t, "WB", "心内二区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "全院护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "心内一护长", "head_nurse", [wa])
            hb = admin.create_user(conn, t, "心内二护长", "head_nurse", [wb])

            sa1_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '陈一', ARRAY['N2'])",
                (sa1_id, t, wa),
            )
            # Night allowance standard ¥80 (8000 cents)
            conn.execute(
                "INSERT INTO night_allowance_standard "
                "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, "
                "unit_amount_cents, effective_from, active, version, created_by, updated_by) "
                "VALUES (%s, %s, 'tenant', %s, 'N', '*', 8000, '2026-01-01', true, 1, %s, %s)",
                (uuid7(), t, t, nd, nd),
            )
            # Seed Host Ward B periods & published roster_versions for 2026-07 and 2026-08
            p_jul = uuid7()
            p_aug = uuid7()
            for pid, sdate, edate, d_work in (
                (p_jul, "2026-07-06", "2026-07-12", "2026-07-06"),
                (p_aug, "2026-08-10", "2026-08-16", "2026-08-10"),
            ):
                conn.execute(
                    "INSERT INTO schedule_period "
                    "(id, tenant_id, ward_id, start_date, end_date, "
                    "roster_version, published_version) "
                    "VALUES (%s, %s, %s, %s, %s, 1, 1)",
                    (pid, t, wb, sdate, edate),
                )
                conn.execute(
                    "INSERT INTO roster_version "
                    "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
                    "rule_set_version, config_version, requests_version, hard_violations, "
                    "publishable, created_by) VALUES "
                    "(%s, %s, %s, %s, 1, 'joint_solve', '{}'::jsonb, %s, 0, 0, 0, 0, true, %s)",
                    (
                        uuid7(),
                        t,
                        wb,
                        pid,
                        Jsonb(
                            [
                                {
                                    "assignment_id": f"ext-{d_work}",
                                    "staff": "SA1",
                                    "staff_id": str(sa1_id),
                                    "home_ward_id": str(wa),
                                    "is_external_support": True,
                                    "date": d_work,
                                    "slot": "primary",
                                    "shift_code": "N",
                                    "is_night": True,
                                    "paid_minutes": 480,
                                    "segments": [{"start": "22:00", "end": "06:00"}],
                                }
                            ]
                        ),
                        hb,
                    ),
                )

            # Settle 2026-07 and 2026-08 claims for Home Ward A
            claim_aug_id = uuid7()
            conn.execute(
                "INSERT INTO night_allowance_claim "
                "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
                "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
                "created_by, settled_by, settled_at) VALUES "
                "(%s, %s, %s, '2026-07', 'settled', 0, 0, 0, 0, %s, %s, now()), "
                "(%s, %s, %s, '2026-08', 'draft', 0, 0, 0, 0, %s, NULL, NULL)",
                (uuid7(), t, wa, ha, nd, claim_aug_id, t, wa, ha),
            )
            # (b) Settled 0027 zero-amount delta (2026-07 -> 2026-08, attached to 2026-08 claim)
            settled_delta_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "target_claim_id, original_record_id, original_record_kind, correction_key, "
                "delta_kind, delta_workload_minutes, delta_performance_minutes, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-07', '2026-08', %s, %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', 480, 480, 1, 0, '0027 settled zero delta', "
                "'included_in_claim', %s)",
                (
                    settled_delta_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    claim_aug_id,
                    p_jul,
                    f"ext_plan:{wb}:{p_jul}:{sa1_id}:2026-07-06:2026-07:v1",
                    hb,
                ),
            )
            # Mark 2026-08 claim + its delta as settled
            conn.execute(
                "UPDATE settlement_delta_record SET status = 'settled' WHERE id = %s",
                (settled_delta_id,),
            )
            conn.execute(
                "UPDATE night_allowance_claim "
                "SET status = 'settled', settled_by = %s, settled_at = now() WHERE id = %s",
                (nd, claim_aug_id),
            )

            # (a) Pending 0027 zero-amount delta (2026-08 -> 2026-09, pending)
            pending_delta_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, delta_night_count, "
                "delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-08', '2026-09', %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', 480, 480, 1, 0, '0027 pending zero delta', 'pending', %s)",
                (
                    pending_delta_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    p_aug,
                    f"ext_plan:{wb}:{p_aug}:{sa1_id}:2026-08-10:2026-08:v1",
                    hb,
                ),
            )
            # Seed 1 baseline night for Home Ward A in 2026-09 (8000 base)
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
                "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
                "created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-09-05', '2026-09', 'plan', 'published_plan', "
                "'seed-sep', 'r5b-p15-sep-seed', 'N', 480, 480, true, true, %s)",
                (uuid7(), t, wa, sa1_id, wa, ha),
            )
            ha_tok = admin.issue_token(conn, ha)

        # Preflight before-upgrade MUST report the 2 zero-amount 0027 external deltas
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        before_path = tmp_path / "p15_before.json"
        pf_before = preflight(udb, "before-upgrade", before_path)
        assert pf_before.returncode == 0, pf_before.stdout
        rep_before = json.loads(before_path.read_text(encoding="utf-8"))
        assert rep_before["reconciliation_counts"]["legacy_0027_zero_amount_ext_deltas"] == 2
        assert "RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS" in rep_before["reconciliation_warnings"]

        # Upgrade 0027 -> head (through 0029..0030)
        migrate.upgrade(owner_url, "head")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            # (a) Pending delta repaired in-place to +8000
            p_row = conn.execute(
                "SELECT delta_night_count, delta_amount_cents, status "
                "FROM settlement_delta_record WHERE id = %s",
                (pending_delta_id,),
            ).fetchone()
            assert p_row == (1, 8000, "pending"), p_row

            # (b) Settled delta stayed immutable (0 cents, settled)
            s_row = conn.execute(
                "SELECT delta_night_count, delta_amount_cents, status "
                "FROM settlement_delta_record WHERE id = %s",
                (settled_delta_id,),
            ).fetchone()
            assert s_row == (1, 0, "settled"), s_row

            # Compensating delta created idempotently for settled delta targeting 2026-09
            comp_row = conn.execute(
                "SELECT original_record_kind, original_record_id, target_month, "
                "delta_night_count, delta_amount_cents, status "
                "FROM settlement_delta_record WHERE correction_key = %s",
                (f"ext_plan_0027_comp:{settled_delta_id}",),
            ).fetchone()
            assert comp_row == (
                "settlement_delta_record",
                settled_delta_id,
                "2026-09",
                0,
                8000,
                "pending",
            ), comp_row

        # Preflight before-resume right after upgrade (before resuming API traffic) reports 0
        # remaining uncompensated 0027 external deltas!
        after_path = tmp_path / "p15_after.json"
        pf_after = preflight(udb, "before-resume", after_path)
        assert pf_after.returncode == 0, pf_after.stdout
        rep_after = json.loads(after_path.read_text(encoding="utf-8"))
        assert rep_after["reconciliation_counts"]["legacy_0027_zero_amount_ext_deltas"] == 0

        # Home Ward A 2026-09 claim MUST reflect 8000 base + 8000 (pending) + 8000 (comp) = 24000!
        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            r_claim = Api(tc, ha_tok).post(
                "/hours-payroll/night-claims/generate",
                {"ward_id": str(wa), "settlement_month": "2026-09"},
            )
            assert r_claim.status_code == 200, r_claim.text
            body = r_claim.json()
            assert body["total_base_amount_cents"] == 8000
            assert body["total_delta_amount_cents"] == 16000
            assert body["total_payable_amount_cents"] == 24000
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 5. [P1-6] 0022 -> 0029 Two Distinct Nights & 0026 Cases Preserved
# ---------------------------------------------------------------------------


def test_r5b_p1_6_0022_two_distinct_nights_and_same_night_dedup_on_0029(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """P1-6:
    1. 0022 -> 0029 two independent nights: 06-09 cross-midnight published_plan + 06-10 unplanned
       0022-format manual actual_attendance (work_date=06-10, custom key) -> night count == 2
       and payable amount == 16000 (2 x 8000).
    2. 0022 -> 0029 same-night dedup STILL works: 06-09 cross-midnight published_plan + 06-09
       0022-format manual actual_attendance -> night count == 1 and payable amount == 8000.
    3. Ambiguous frozen row (VACUUM FREEZE) surfaced in upgrade_preflight reconciliation warnings.
    """
    dbname = f"r5b_p1_6_mig22_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0022")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R5B_0022双夜班医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "护长", "head_nurse", [wa])

            sa1_id = uuid7()
            sa2_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '张一', ARRAY['N2']), "
                "(%s, %s, %s, 'SA2', 'E002', '李二', ARRAY['N2'])",
                (sa1_id, t, wa, sa2_id, t, wa),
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
            # SA1: 06-09 planned + 06-10 unplanned 0022-format manual actual -> 2 distinct nights!
            # SA2: 06-09 planned + 06-09 0022-format manual actual -> 1 night (same-night dedup)!
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
                "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
                "is_cross_midnight, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06-09', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-09', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'actual', 'actual_attendance', "
                "'leg-unplanned-0610', 'legacy-0022-custom-unplanned-0610', 'N', 480, 480, "
                "true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-09', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA2:2026-06-09', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-09', '2026-06', 'actual', 'actual_attendance', "
                "'leg-same-0609', 'legacy-0022-custom-same-0609', 'N', 480, 480, "
                "true, true, true, %s)",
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
                    sa2_id,
                    wa,
                    ha,
                    uuid7(),
                    t,
                    wa,
                    sa2_id,
                    wa,
                    ha,
                ),
            )
            ha_tok = admin.issue_token(conn, ha)

        migrate.upgrade(owner_url, "head")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            flags = dict(
                conn.execute(
                    "SELECT idempotency_key, work_date_attributed FROM work_hour_entry "
                    "WHERE idempotency_key IN ("
                    "'legacy-0022-custom-unplanned-0610', 'legacy-0022-custom-same-0609')"
                ).fetchall()
            )
            assert flags["legacy-0022-custom-unplanned-0610"] is False
            assert flags["legacy-0022-custom-same-0609"] is False

        # VACUUM FREEZE erases xmin ordering -> upgrade_preflight before-resume surfaces ambiguous
        # row warning cleanly before resuming API traffic!
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute("VACUUM FREEZE public.work_hour_entry")
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        pf_path = tmp_path / "p16_frozen.json"
        pf_res = preflight(udb, "before-resume", pf_path)
        assert pf_res.returncode == 0, pf_res.stdout
        pf_rep = json.loads(pf_path.read_text(encoding="utf-8"))
        assert pf_rep["reconciliation_counts"]["ambiguous_manual_actual_attendance"] >= 1, pf_rep
        assert "RECONCILE_AMBIGUOUS_MANUAL_ACTUAL_ATTENDANCE" in pf_rep["reconciliation_warnings"]

        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            r_claim = Api(tc, ha_tok).post(
                "/hours-payroll/night-claims/generate",
                {"ward_id": str(wa), "settlement_month": "2026-06"},
            )
            assert r_claim.status_code == 200, r_claim.text
            body = r_claim.json()
            # SA1 = 2 nights (16000), SA2 = 1 night (8000) -> total = 3 nights (24000)!
            by_staff: dict[str, int] = {}
            for item in body["items"]:
                by_staff[item["staff_code"]] = by_staff.get(item["staff_code"], 0) + 1
            assert by_staff == {"SA1": 2, "SA2": 1}, body
            assert body["total_night_count"] == 3
            assert body["total_base_amount_cents"] == 24000
    finally:
        cluster.drop_database(dbname)


def test_r5b_p1_6_0026_fede21b_to_0029_all_three_cases_still_pass(
    cluster: LocalCluster,
) -> None:
    """P1-6 regression guard: 0026 (fede21b) -> 0029 preserves all 3 cases:
    1) Same-night (06-10 plan + 06-11 manual actual) -> 1 night
    2) Consecutive planned (06-18 & 06-19 plans + 06-19 manual actual) -> 2 nights
    3) Unplanned + planned (06-25 manual actual + 06-25 plan) -> 2 nights
    Total = 5 nights (40000 cents).
    """
    dbname = f"r5b_p1_6_mig26_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0026")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R5B_0026三场景回归医院")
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
                "(%s, %s, %s, %s, %s, '2026-06-11', '2026-06', 'actual', 'actual_attendance', "
                "'m-0610', 'custom-0026-same-0610', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-18', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-18', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-19', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-19', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-19', '2026-06', 'actual', 'actual_attendance', "
                "'m-0618', 'custom-0026-consec-0618', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-25', '2026-06', 'actual', 'actual_attendance', "
                "'m-0624', 'custom-0026-unplanned-0624', 'N', 480, 480, true, true, true, %s), "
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
                ),
            )
            ha_tok = admin.issue_token(conn, ha)

        migrate.upgrade(owner_url, "0029")
        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            r_claim = Api(tc, ha_tok).post(
                "/hours-payroll/night-claims/generate",
                {"ward_id": str(wa), "settlement_month": "2026-06"},
            )
            assert r_claim.status_code == 200, r_claim.text
            assert r_claim.json()["total_night_count"] == 5, r_claim.json()
            assert r_claim.json()["total_base_amount_cents"] == 40000
    finally:
        cluster.drop_database(dbname)


@pytest.mark.parametrize("mid_rev", ["0026", "0027"])
def test_r5b_fix3_staged_0022_via_0026_or_0027_to_0029_preflight_warns(
    cluster: LocalCluster,
    tmp_path: Path,
    mid_rev: str,
) -> None:
    """Fix 3 [P1]: On staged upgrades (0022 -> 0026 -> 0029 and 0022 -> 0027 -> 0029),
    upgrade_preflight MUST explicitly emit RECONCILE_AMBIGUOUS_MANUAL_ACTUAL_ATTENDANCE
    (non-zero ambiguous_manual_actual_attendance) BOTH pre-upgrade (on 0026/0027 before
    0028 overwrites w.xmin) AND post-upgrade (on 0029 after 0028 overwrote w.xmin in a
    newer transaction than 0026)."""
    dbname = f"r5b_fix3_stg_{mid_rev}_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "0022")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, f"R5B分阶段升级{mid_rev}医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "护长", "head_nurse", [wa])

            sa1_id = uuid7()
            sa2_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '张一', ARRAY['N2']), "
                "(%s, %s, %s, 'SA2', 'E002', '李二', ARRAY['N2'])",
                (sa1_id, t, wa, sa2_id, t, wa),
            )
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
                "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
                "is_cross_midnight, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06-09', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA1:2026-06-09', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-10', '2026-06', 'actual', 'actual_attendance', "
                "'leg-unplanned-0610', 'legacy-0022-staged-0610', 'N', 480, 480, "
                "true, true, true, %s)",
                (uuid7(), t, wa, sa1_id, wa, ha, uuid7(), t, wa, sa1_id, wa, ha),
            )

        # Stage 1: upgrade 0022 -> mid_rev (0026 or 0027)
        migrate.upgrade(owner_url, mid_rev)

        # Also insert a genuine post-0026 row (SA2: 06-25 actual + 06-25 plan, no w-1 plan)
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
                "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
                "is_cross_midnight, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06-25', '2026-06', 'actual', 'actual_attendance', "
                "'m-0625', 'post0026-unplanned-0625', 'N', 480, 480, true, true, true, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-25', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA2:2026-06-25', 'N', 480, 480, true, true, true, %s)",
                (uuid7(), t, wa, sa2_id, wa, ha, uuid7(), t, wa, sa2_id, wa, ha),
            )

        # Pre-upgrade preflight on mid_rev (0026/0027) MUST warn about the 0022 row!
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        before_path = tmp_path / f"fix3_before_{mid_rev}.json"
        pf_before = preflight(udb, "before-upgrade", before_path)
        assert pf_before.returncode == 0, pf_before.stdout
        rep_before = json.loads(before_path.read_text(encoding="utf-8"))
        assert rep_before["reconciliation_counts"]["ambiguous_manual_actual_attendance"] == 1, (
            rep_before
        )
        assert (
            "RECONCILE_AMBIGUOUS_MANUAL_ACTUAL_ATTENDANCE"
            in (rep_before["reconciliation_warnings"])
        ), rep_before

        # Stage 2: upgrade mid_rev -> head (through 0029..0030)
        migrate.upgrade(owner_url, "head")

        # Insert a native 0029 row matching w-1 to verify it does NOT create a false positive!
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
                "workload_minutes, performance_minutes, is_night, night_allowance_eligible, "
                "is_cross_midnight, work_date_attributed, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06-18', '2026-06', 'plan', 'published_plan', 'p-jun', "
                "'plan:p-jun:v1:SA2:2026-06-18', 'N', 480, 480, true, true, true, false, %s), "
                "(%s, %s, %s, %s, %s, '2026-06-19', '2026-06', 'actual', 'actual_attendance', "
                "'m-0619', 'native-0029-custom-0619', 'N', 480, 480, true, true, true, true, %s)",
                (uuid7(), t, wa, sa2_id, wa, ha, uuid7(), t, wa, sa2_id, wa, ha),
            )

        # Post-upgrade preflight on 0029 MUST STILL warn about the 0028-overwritten 0022 row
        # (count == 1, NOT 0 and NOT 2)!
        after_path = tmp_path / f"fix3_after_{mid_rev}.json"
        pf_after = preflight(udb, "before-resume", after_path)
        assert pf_after.returncode == 0, pf_after.stdout
        rep_after = json.loads(after_path.read_text(encoding="utf-8"))
        assert rep_after["reconciliation_counts"]["ambiguous_manual_actual_attendance"] == 1, (
            rep_after
        )
        assert (
            "RECONCILE_AMBIGUOUS_MANUAL_ACTUAL_ATTENDANCE" in (rep_after["reconciliation_warnings"])
        ), rep_after
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 6. [P2-2] shift_templates Sync Idempotent Replay Filters Revoked Wards
# ---------------------------------------------------------------------------


def test_r5b_p2_2_shift_template_sync_idempotent_replay_filters_revoked_wards(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """P2-2: Manager syncs template across Ward A (created) + Ward C (updated) with an
    Idempotency-Key, loses write access to Ward C while keeping write access to Ward A,
    and replays the same request with the same Idempotency-Key -> response omits Ward C's ID
    and reflects only Ward A's live count (created_count=1, updated_count=0)!
    """
    env = _seed_world(owner, client, "R5B模板同步幂等过滤医院")
    t, ca, cb, wa, wc = env["tenant"], env["ca"], env["cb"], env["wa"], env["wc"]

    # Create a localized nursing_dept manager with write access to Ward A and Ward C
    mgr = admin.create_user(owner, t, "双院区护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, mgr, "ward", wa, "write")
    grant_wc = admin.grant_org_scope(owner, t, mgr, "ward", wc, "write")
    mgr_tok = admin.issue_token(owner, mgr)

    # Full-tenant nursing_dept creates a hospital shift template 'HS1'
    r_tmpl = client.post(
        f"{API}/hospital-shift-templates",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={
            "code": "HS1",
            "display_name": "院级标准白班",
            "color": "#1677ff",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
    )
    assert r_tmpl.status_code == 201, r_tmpl.text
    tmpl_id = r_tmpl.json()["id"]

    # Pre-sync Ward A and Ward C so body={} syncs all linked writable wards (WA + WC)
    r_pre = client.post(
        f"{API}/hospital-shift-templates/{tmpl_id}/sync",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"ward_ids": [str(wa), str(wc)]},
    )
    assert r_pre.status_code == 200, r_pre.text

    # Manager syncs across all writable linked wards (WA + WC) with Idempotency-Key
    idem_key = f"r5b-p22-sync-{uuid.uuid4()}"
    r1 = client.post(
        f"{API}/hospital-shift-templates/{tmpl_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_key),
        json={},
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert set(b1["synced_ward_ids"]) == {str(wa), str(wc)}, b1
    assert b1["created_count"] == 0 and b1["updated_count"] == 2

    # Revoke manager's write permission to Ward C (keeping Ward A)
    admin.revoke_org_scope(owner, grant_wc)

    # Replay with the exact same Idempotency-Key
    r2 = client.post(
        f"{API}/hospital-shift-templates/{tmpl_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_key),
        json={},
    )
    assert r2.status_code == 200, r2.text
    assert r2.headers.get("Idempotent-Replayed") == "true"
    b2 = r2.json()
    assert b2["synced_ward_ids"] == [str(wa)], f"Revoked Ward C leaked on replay: {b2}"
    assert b2["created_count"] == 0
    assert b2["updated_count"] == 1
    assert str(wc) not in json.dumps(b2)

    # Mixed created=1, updated=1 case: template HS2 pre-synced ONLY to Ward C, then manager
    # (with write access to WA + WC) syncs [WA, WC] -> Ward A created (1) + Ward C updated (1).
    grant_wc2 = admin.grant_org_scope(owner, t, mgr, "ward", wc, "write")
    r_tmpl2 = client.post(
        f"{API}/hospital-shift-templates",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={
            "code": "HS2",
            "display_name": "院级混合同步班",
            "color": "#52c41a",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
    )
    assert r_tmpl2.status_code == 201, r_tmpl2.text
    tmpl2_id = r_tmpl2.json()["id"]

    # Pre-sync ONLY Ward C so Ward A is created and Ward C is updated
    r_pre_wc = client.post(
        f"{API}/hospital-shift-templates/{tmpl2_id}/sync",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"ward_ids": [str(wc)]},
    )
    assert r_pre_wc.status_code == 200, r_pre_wc.text

    idem_mixed_explicit = f"r5b-p22-mixed-exp-{uuid.uuid4()}"
    r_m1 = client.post(
        f"{API}/hospital-shift-templates/{tmpl2_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_mixed_explicit),
        json={"ward_ids": [str(wa), str(wc)]},
    )
    assert r_m1.status_code == 200, r_m1.text
    bm1 = r_m1.json()
    assert set(bm1["synced_ward_ids"]) == {str(wa), str(wc)}, bm1
    assert bm1["created_count"] == 1 and bm1["updated_count"] == 1, bm1

    # Seed a wildcard ({}) cached idempotency record pointing to the real mixed sync result bm1
    # (paired with the real audit_event: created_ward_ids=[wa], updated_ward_ids=[wc])
    idem_mixed_wild = f"r5b-p22-mixed-wild-{uuid.uuid4()}"
    r_seed = client.post(
        f"{API}/hospital-shift-templates/{tmpl2_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_mixed_wild),
        json={},
    )
    assert r_seed.status_code == 200, r_seed.text
    owner.execute(
        "UPDATE idempotency_record SET body = %s WHERE user_id = %s AND key = %s",
        (Jsonb(bm1), mgr, idem_mixed_wild),
    )

    # Revoke manager's write permission to Ward C (keeping Ward A)
    admin.revoke_org_scope(owner, grant_wc2)

    # Explicit ward_ids including revoked Ward C fails closed with 403
    r_m_forb = client.post(
        f"{API}/hospital-shift-templates/{tmpl2_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_mixed_explicit),
        json={"ward_ids": [str(wa), str(wc)]},
    )
    assert r_m_forb.status_code == 403, r_m_forb.text

    # Wildcard replay sanitizes mixed created=1, updated=1 via audit_event detail -> ONLY Ward A
    # with created_count=1, updated_count=0!
    r_m2 = client.post(
        f"{API}/hospital-shift-templates/{tmpl2_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_mixed_wild),
        json={},
    )
    assert r_m2.status_code == 200, r_m2.text
    assert r_m2.headers.get("Idempotent-Replayed") == "true"
    bm2 = r_m2.json()
    assert bm2["synced_ward_ids"] == [str(wa)], bm2
    assert bm2["created_count"] == 1, bm2
    assert bm2["updated_count"] == 0, bm2
    assert str(wc) not in json.dumps(bm2)
    assert ca and cb


# ---------------------------------------------------------------------------
# 7. Clean 0029 -> 0028 Downgrade & Lossy Guard
# ---------------------------------------------------------------------------


def test_r5b_0029_to_0028_downgrade_clean_and_lossy_guard(
    cluster: LocalCluster,
) -> None:
    """0029 -> 0028 downgrade succeeds cleanly when no settlement_delta_record compensating rows
    exist, removes staff.previous_staff_id, and refuses lossy downgrade cleanly when
    original_record_kind='settlement_delta_record' rows exist.
    """
    dbname = f"r5b_down29_28_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "0029")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            has_col = conn.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'staff' "
                "AND column_name = 'previous_staff_id'"
            ).fetchone()
            assert has_col == (1,)

        command.downgrade(migrate.config(owner_url), "0028")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0028",)
            has_col_down = conn.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'staff' "
                "AND column_name = 'previous_staff_id'"
            ).fetchone()
            assert has_col_down == (0,)

        # Re-upgrade to 0029, insert a settlement_delta_record compensating row -> downgrade refuses
        migrate.upgrade(owner_url, "0029")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R5B降级守卫医院")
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
                "(%s, %s, %s, %s, %s, '2026-08', '2026-09', %s, 'settlement_delta_record', "
                "'ext_plan_0027_comp:test', 'night_allowance', 0, 8000, 'test', 'pending', %s)",
                (uuid7(), t, wa, sa1_id, wa, uuid7(), nd),
            )

        with pytest.raises(Exception, match="0029->0028|settlement_delta_record"):
            command.downgrade(migrate.config(owner_url), "0028")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0029",)
    finally:
        cluster.drop_database(dbname)
