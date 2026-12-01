"""Codex Round-6 Batch R6-B closure regression suite (strict TDD red -> green).

Covers all 4 P1s + 2 P2s + Migration 0030 upgrade/downgrade roundtrip:
1. [P1-2] Renewed old temporary `dept_head_nurse` delegation (`0028` copy -> renew via
   `routes/org.py:199` -> revoke -> upgrade `0029` -> `0030`) does NOT leave a permanent
   `org_assignment`, denies dept pregnancy read, and reverts corroborated `read`-only
   `org_assignment` back to `'read'`.
2. [P1-3] Active `oncall_event` overlap check in `check_staff_oncall_duty_conflict` walks
   verified HR transfer `staff_lineage` (`staff.previous_staff_id`), blocking both call
   (`POST /oncall/events`) and arrival (`POST /oncall/events/{id}/arrive`) under `new_staff.id`
   while never blocking unrelated same-employee_no nurses.
3. [P1-4] Paired opposite acceptance tests for `sync_external_support_published_hours`:
   (a) Unchanged settled night shift `E` (¥80) + rate edit to ¥100 + unrelated republish -> 0 delta;
   (b) Same-hours shift-tier change `E` (8h, ¥80) -> `N` (8h, ¥120) -> exact `+4000` cents delta
       immediately reflected in Month M+1 payable claim, rate edit on `N` + unrelated republish ->
       0 extra delta, and reverting `N` -> `E` emits `-4000` cents (net 0).
4. [P1-5] Old `0027` zero-amount `ext_plan:*` delta compensation resolves shift pricing strictly
   from genuinely published provenance (`roster_publication` / `schedule_period.published_version`
   / `work_hour_entry` `published_plan` / settled `night_allowance_claim_item`) — NEVER from
   unpublished drafts or arbitrary alphabetical first night shift — and surfaces ambiguous
   multi-rate rows in `upgrade_preflight` (`ambiguous_0027_zero_amount_ext_deltas` /
   `RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS_AMBIGUOUS`).
5. [P2-1] Staged `0022 -> 0026/0027 -> 0030` end-to-end billing reconciliation closure:
   `upgrade_preflight` flags the exact ambiguous row -> auditable reconciliation sets
   `work_date_attributed = false` -> `upgrade_preflight` drops to 0 warnings (even after
   `VACUUM FREEZE`) AND `night_allowance` claim produces exact 2 nights & 2 x unit price.
6. [P2-2] Legacy `shift_templates` sync replay lacking `created_ward_ids`/`updated_ward_ids`
   in `audit_event` never guesses created/updated from live `shift_type.version == 1`.
7. Clean `0030 -> 0029 -> 0030` downgrade/upgrade roundtrip.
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
from psycopg.types.json import Jsonb
from upgrade_fixture import UpgradeDatabase, preflight
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.app import create_app
from nsched_api.auth import load_principal
from nsched_api.db import Database, connect_dicts
from nsched_api.domain.work_hours import reconcile_manual_actual_attendance_attribution
from nsched_api.ids import uuid7
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster
from nsched_api.upgrade_preflight import find_ambiguous_manual_actual_attendance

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
# 1. [P1-2] Renewed Old Temporary dept_head_nurse Delegation
# ---------------------------------------------------------------------------


def test_r6b_p1_2_renewed_old_temp_dept_head_nurse_delegation_not_leaving_org_assignment(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """P1-2: Exact sequence:
    0027 temp delegation -> upgrade 0028 (copies org_assignment) -> renew delegation via
    POST /admin/specialist-grants (routes/org.py:199 updates granted_at & granted_by) ->
    revoke delegation -> upgrade 0029 -> upgrade 0030:
    1. Delegation-only dept_head_nurse has org_assignment REMOVED & dept pregnancy read DENIED.
    2. Corroborated read-only org_assignment (both audit-backed and home-ward-backed) + renewed/
       revoked write delegation reverts cleanly to access_mode == 'read'.
    3. Genuine directly-granted org_assignment (granted_by IS NULL) stays untouched.
    """
    dbname = f"r6b_p1_2_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R6B_P1_2续期委派医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)

            nd1 = admin.create_user(conn, t, "护理部甲", "nursing_dept")
            admin.grant_org_scope(conn, t, nd1, "tenant", t, "write")
            nd2 = admin.create_user(conn, t, "护理部乙", "nursing_dept")
            admin.grant_org_scope(conn, t, nd2, "tenant", t, "write")
            ha = admin.create_user(conn, t, "心内护长", "head_nurse", [wa])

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

            # Case 1: Delegation-only dept_head_nurse (no home link, no org_assignment audit)
            dh_deleg_only = admin.create_user(conn, t, "临时委派科护长", "dept_head_nurse")
            deleg_only_id = admin.grant_org_scope(
                conn,
                t,
                dh_deleg_only,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd1,
                grant_kind="specialist_delegation",
            )

            # Case 2a: Audit-backed read-only org_assignment merged into write delegation on 0027
            dh_read_audit = admin.create_user(conn, t, "只读审计科护长", "dept_head_nurse")
            conn.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, actor_user_id, action, target_type, target_id, detail, trace_id) "
                "VALUES (%s, %s, %s, 'org_assignment.grant', 'user', %s, %s, 'r6b-p12-read')",
                (
                    uuid7(),
                    t,
                    nd1,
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
                conn,
                t,
                dh_read_audit,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd1,
                grant_kind="specialist_delegation",
            )

            # Case 2b: Home-ward-backed read-only org_assignment + write delegation on 0027
            dh_read_home = admin.create_user(conn, t, "只读归属科护长", "dept_head_nurse", [wa])
            deleg_read_home_id = admin.grant_org_scope(
                conn,
                t,
                dh_read_home,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd1,
                grant_kind="specialist_delegation",
            )

            # Case 3: Genuine admin-granted org_assignment (granted_by=None) + temp delegation
            dh_genuine = admin.create_user(conn, t, "正规科护长", "dept_head_nurse")
            admin.grant_org_scope(
                conn,
                t,
                dh_genuine,
                "department",
                da,
                "write",
                grant_kind="org_assignment",
            )
            deleg_genuine_id = admin.grant_org_scope(
                conn,
                t,
                dh_genuine,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd1,
                grant_kind="specialist_delegation",
            )

            # Case 3b: Genuine org_assignment with granted_by=nd1 (uuid7) and NO home link
            # + sibling specialist_delegation (renewed & revoked) MUST NOT be deleted/downgraded!
            dh_genuine_by_nd = admin.create_user(conn, t, "护理部指派科护长", "dept_head_nurse")
            admin.grant_org_scope(
                conn,
                t,
                dh_genuine_by_nd,
                "department",
                da,
                "write",
                granted_by=nd1,
                grant_kind="org_assignment",
            )
            deleg_genuine_by_nd_id = admin.grant_org_scope(
                conn,
                t,
                dh_genuine_by_nd,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd1,
                grant_kind="specialist_delegation",
            )

            # Case 3c: Genuine org_assignment with granted_by=nd1 (uuid7) WITH home link
            # + sibling specialist_delegation (renewed & revoked) MUST stay 'write' (not 'read')!
            dh_genuine_home_by_nd = admin.create_user(
                conn, t, "归属指派科护长", "dept_head_nurse", [wa]
            )
            admin.grant_org_scope(
                conn,
                t,
                dh_genuine_home_by_nd,
                "department",
                da,
                "write",
                granted_by=nd1,
                grant_kind="org_assignment",
            )
            deleg_genuine_home_by_nd_id = admin.grant_org_scope(
                conn,
                t,
                dh_genuine_home_by_nd,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=nd1,
                grant_kind="specialist_delegation",
            )

            nd2_tok = admin.issue_token(conn, nd2)
            dh_only_tok = admin.issue_token(conn, dh_deleg_only)

        # Step 1: Upgrade 0027 -> 0028 (copies org_assignment for Cases 1, 2a, 2b)
        migrate.upgrade(owner_url, "0028")

        # Step 2: Renew all delegations on 0028 via routes/org.py:199 (by nd2 -> new granted_at
        # AND new granted_by!), then revoke all of them!
        app_28 = create_app(privacy_settings(app_dsn))
        with TestClient(app_28) as tc:
            nd2_api = Api(tc, nd2_tok)
            for uid, gid in (
                (dh_deleg_only, deleg_only_id),
                (dh_read_audit, deleg_read_audit_id),
                (dh_read_home, deleg_read_home_id),
                (dh_genuine, deleg_genuine_id),
                (dh_genuine_by_nd, deleg_genuine_by_nd_id),
                (dh_genuine_home_by_nd, deleg_genuine_home_by_nd_id),
            ):
                r_ren = nd2_api.post(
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
                r_rev = nd2_api.post(f"/admin/specialist-grants/{gid}/revoke", {})
                assert r_rev.status_code == 200, r_rev.text

        # Step 3: Upgrade 0028 -> 0029 (0029 misses the renewed 0028-copied org_assignment rows)
        migrate.upgrade(owner_url, "0029")

        # Preflight on 0029 before upgrading to 0030 should flag the orphaned org_assignment!
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd1)
        before_path = tmp_path / "p12_before_0030.json"
        pf_before = preflight(udb, "before-upgrade", before_path)
        assert pf_before.returncode == 0, pf_before.stdout
        rep_before = json.loads(before_path.read_text(encoding="utf-8"))
        assert rep_before["reconciliation_counts"]["uncorroborated_dept_delegations"] >= 1, (
            rep_before
        )

        # Step 4: Upgrade 0029 -> head (through 0030..0031)!
        migrate.upgrade(owner_url, "head")

        # Verify DB state after 0030
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            only_oa = conn.execute(
                "SELECT id, access_mode, revoked_at FROM user_org_scope "
                "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                "AND grant_kind = 'org_assignment'",
                (dh_deleg_only, da),
            ).fetchall()
            assert only_oa == [], f"0028-copied org_assignment leaked after 0030: {only_oa}"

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
                assert oa_rows == [("read", None)], f"{label}: expected read, got {oa_rows}"

            for label, uid in (
                ("genuine-none", dh_genuine),
                ("genuine-by-nd-no-home", dh_genuine_by_nd),
                ("genuine-by-nd-home", dh_genuine_home_by_nd),
            ):
                genuine_oa = conn.execute(
                    "SELECT access_mode, revoked_at FROM user_org_scope "
                    "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                    "AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                    (uid, da),
                ).fetchall()
                assert genuine_oa == [("write", None)], (
                    f"{label}: genuine org_assignment altered: {genuine_oa}"
                )

        # Verify API & Principal: delegation-only dept_head_nurse DENIED dept pregnancy read!
        app_30 = create_app(privacy_settings(app_dsn))
        with TestClient(app_30) as tc:
            r_preg = Api(tc, dh_only_tok).get(f"/wards/{wa}/staff/{sa1_id}/pregnancy-lactation")
            assert r_preg.status_code == 403, r_preg.text

        db = Database(app_dsn)
        db.open()
        try:
            with db.tx() as c:
                p_only = load_principal(c, dh_deleg_only)
                p_audit = load_principal(c, dh_read_audit)
                p_home = load_principal(c, dh_read_home)
                p_gen = load_principal(c, dh_genuine)
                p_gen_nd = load_principal(c, dh_genuine_by_nd)
                p_gen_home_nd = load_principal(c, dh_genuine_home_by_nd)
            assert p_only is not None and wa not in p_only.pregnancy_read_ward_ids
            assert p_only is not None and wa not in p_only.read_ward_ids
            assert p_audit is not None and wa in p_audit.pregnancy_read_ward_ids
            assert p_audit is not None and wa not in p_audit.write_ward_ids
            assert p_home is not None and wa in p_home.pregnancy_read_ward_ids
            assert p_home is not None and wa not in p_home.write_ward_ids
            assert p_gen is not None and wa in p_gen.write_ward_ids
            assert p_gen_nd is not None and wa in p_gen_nd.write_ward_ids
            assert p_gen_home_nd is not None and wa in p_gen_home_nd.write_ward_ids
        finally:
            db.close()

        # Preflight before-resume after 0030 reports 0 uncorroborated dept delegations
        after_path = tmp_path / "p12_after_0030.json"
        pf_after = preflight(udb, "before-resume", after_path)
        assert after_path.exists(), pf_after.stdout
        rep_after = json.loads(after_path.read_text(encoding="utf-8"))
        assert set(rep_after["blockers"]) <= {"PRIVACY_REVIEW_REQUIRED"}, rep_after
        assert rep_after["reconciliation_counts"]["uncorroborated_dept_delegations"] == 0, rep_after
        assert (
            "RECONCILE_UNCORROBORATED_DEPT_DELEGATIONS" not in rep_after["reconciliation_warnings"]
        ), rep_after
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 2. [P1-3] Active oncall_event Overlap Across HR Transfer staff_lineage
# ---------------------------------------------------------------------------


def test_r6b_p1_3_active_oncall_event_overlap_uses_verified_hr_transfer_staff_lineage(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """P1-3: Nurse arrives on an oncall_event in Ward A (arrived, not handed over) -> HR transfers
    nurse to Ward B (new_staff.previous_staff_id = old_staff.id) -> BOTH calling (POST /oncall/
    events) AND arrival check-in (POST /oncall/events/{id}/arrive) AND direct
    check_staff_oncall_duty_conflict(new_staff_id, ...) detect active_oncall_event and block it,
    while an unrelated Ward C nurse with the same employee_no is NOT blocked!
    """
    env = _seed_world(owner, client, "R6B听班调科冲突医院")
    t, da, wa, wb, wc = env["tenant"], env["da"], env["wa"], env["wb"], env["wc"]
    nd_api: Api = env["nd_api"]
    dh_a_api: Api = env["dh_a_api"]
    hc_api: Api = env["hc_api"]

    # Create nurse in Ward A
    na = env["ha_api"].post(
        f"/wards/{wa}/staff",
        {
            "code": "TR01",
            "employee_no": "TR-EMP-01",
            "name": "调科护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    )
    assert na.status_code == 201, na.text
    old_staff_id = uuid.UUID(na.json()["id"])

    # Create Dept A tier-2 on-call definition & publish duty on 2027-04-10 for old_staff_id
    defn = dh_a_api.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(da),
            "name": "内科二值听班",
            "shift_code": "OC2",
            "default_segments": [{"start": "08:00", "end": "20:00", "day_offset": 0}],
            "rotation_enabled": False,
        },
    )
    assert defn.status_code == 201, defn.text
    defn_id = defn.json()["id"]

    sch_a = dh_a_api.post(
        "/oncall/schedules",
        {
            "definition_id": defn_id,
            "duty_date": "2027-04-10",
            "staff_id": str(old_staff_id),
        },
    )
    assert sch_a.status_code in (200, 201), sch_a.text
    sch_a_id = sch_a.json()["id"]
    pub_a = dh_a_api.post(
        "/oncall/schedules/publish",
        {
            "tier": "oncall_tier2",
            "scope_level": "department",
            "scope_id": str(da),
            "date_from": "2027-04-10",
            "date_to": "2027-04-10",
            "definition_id": defn_id,
        },
    )
    assert pub_a.status_code == 200, pub_a.text

    # Call & arrive on Ward A's oncall_event (status='arrived', NOT handed over!)
    ev_a = dh_a_api.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": sch_a_id,
            "called_at": "2027-04-10T09:00:00+08:00",
            "call_reason": "一区急诊听班",
        },
    )
    assert ev_a.status_code == 201, ev_a.text
    ev_a_id = ev_a.json()["id"]
    arr_a = dh_a_api.post(
        f"/oncall/events/{ev_a_id}/arrive",
        {"arrived_at": "2027-04-10T09:15:00+08:00", "expected_version": 1},
    )
    assert arr_a.status_code == 200, arr_a.text
    assert arr_a.json()["status"] == "arrived"

    # HR transfers nurse from Ward A -> Ward B (sets new_staff.previous_staff_id = old_staff_id)
    r_hr = client.post(
        f"{API}/integrations/hr/sync",
        headers=_hdr(env["nd_tok"]),
        json={
            "delivery_id": f"r6b-p13-xfer-{uuid.uuid4()}",
            "atomic": True,
            "allow_cross_ward_transfer": True,
            "records": [
                {
                    "external_emp_no": "TR-EMP-01",
                    "name": "调科护",
                    "ward_code": "WB",
                    "staff_level": "N2",
                }
            ],
        },
    )
    assert r_hr.status_code == 200, r_hr.text
    new_row = owner.execute(
        "SELECT id, previous_staff_id FROM staff "
        "WHERE tenant_id = %s AND ward_id = %s AND employee_no = 'TR-EMP-01' "
        "AND archived_at IS NULL",
        (t, wb),
    ).fetchone()
    assert new_row is not None and new_row[1] == old_staff_id, new_row
    new_staff_id: uuid.UUID = new_row[0]

    # Add unrelated Ward C nurse with colliding code & employee_no (NO previous_staff_id lineage)
    nc = hc_api.post(
        f"/wards/{wc}/staff",
        {
            "code": "TR01",
            "employee_no": "TR-EMP-01",
            "name": "丙区撞号护",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    )
    assert nc.status_code == 201, nc.text
    unrelated_c_staff_id = uuid.UUID(nc.json()["id"])

    # Direct SQL check_staff_oncall_duty_conflict on new_staff_id MUST detect active_oncall_event
    # while unrelated Ward C nurse with colliding employee_no MUST return None!
    # Also verify Ward B head_nurse (read_ward_ids=[wb]) detects the conflict WITHOUT receiving
    # the unreadable Ward A conflict_event_id UUID!
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as conn:
            p_nd = load_principal(conn, env["nd"])
            p_hb = load_principal(conn, env["hb"])
        assert p_nd is not None
        assert p_hb is not None
        with db.tx_for_principal(p_nd) as conn:
            c_new = conn.execute(
                "SELECT check_staff_oncall_duty_conflict(%s, '2027-04-10T11:00:00+08:00', NULL) "
                "AS conflict",
                (new_staff_id,),
            ).fetchone()
            assert c_new is not None and c_new["conflict"] is not None, c_new
            assert c_new["conflict"]["conflict_kind"] == "active_oncall_event", c_new
            assert c_new["conflict"]["conflict_event_id"] == ev_a_id, c_new

            c_unrel = conn.execute(
                "SELECT check_staff_oncall_duty_conflict(%s, '2027-04-10T11:00:00+08:00', NULL) "
                "AS conflict",
                (unrelated_c_staff_id,),
            ).fetchone()
            assert c_unrel is not None and c_unrel["conflict"] is None, c_unrel

        with db.tx_for_principal(p_hb) as conn:
            c_hb = conn.execute(
                "SELECT check_staff_oncall_duty_conflict(%s, '2027-04-10T11:00:00+08:00', NULL) "
                "AS conflict",
                (new_staff_id,),
            ).fetchone()
            assert c_hb is not None and c_hb["conflict"] is not None, c_hb
            assert c_hb["conflict"]["conflict_kind"] == "active_oncall_event", c_hb
            assert "conflict_event_id" not in c_hb["conflict"], (
                f"Foreign Ward A conflict_event_id leaked to Ward B head_nurse: {c_hb}"
            )
    finally:
        db.close()

    # Schedule & publish a tier-3 (campus) on-call entry on 2027-04-10 for new_staff_id in Ward B
    defn3 = nd_api.post(
        "/oncall/definitions",
        {
            "tier": "oncall_tier3",
            "scope_level": "campus",
            "scope_id": str(env["ca"]),
            "name": "院区三值听班",
            "shift_code": "OC3",
            "default_segments": [{"start": "08:00", "end": "20:00", "day_offset": 0}],
            "rotation_enabled": False,
        },
    )
    assert defn3.status_code == 201, defn3.text
    defn3_id = defn3.json()["id"]
    sch_b = nd_api.post(
        "/oncall/schedules",
        {
            "definition_id": defn3_id,
            "duty_date": "2027-04-10",
            "staff_id": str(new_staff_id),
        },
    )
    assert sch_b.status_code in (200, 201), sch_b.text
    sch_b_id = sch_b.json()["id"]
    pub_b = nd_api.post(
        "/oncall/schedules/publish",
        {
            "tier": "oncall_tier3",
            "scope_level": "campus",
            "scope_id": str(env["ca"]),
            "date_from": "2027-04-10",
            "date_to": "2027-04-10",
            "definition_id": defn3_id,
        },
    )
    assert pub_b.status_code == 200, pub_b.text

    # 1) Calling under new_staff_id MUST be blocked with 409 ONCALL_DUTY_CONFLICT!
    r_call_b = nd_api.post(
        "/oncall/events",
        {
            "source_kind": "tiered_oncall_schedule",
            "source_schedule_entry_id": sch_b_id,
            "called_at": "2027-04-10T11:00:00+08:00",
            "call_reason": "调科后重叠呼叫",
        },
    )
    assert r_call_b.status_code == 409, r_call_b.text
    assert r_call_b.json()["code"] == "ONCALL_DUTY_CONFLICT", r_call_b.json()
    assert r_call_b.json()["conflict"]["conflict_kind"] == "active_oncall_event"
    assert r_call_b.json()["conflict"]["conflict_event_id"] == ev_a_id

    # 2) Arrival check-in on a pre-existing 'called' event under new_staff_id MUST also be blocked!
    called_ev_b_id = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, campus_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_schedule_entry_id, shift_code, shift_start_at, "
        "shift_end_at, status, call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'oncall_tier3', 'campus', %s, %s, %s, %s, '2027-04-10', "
        "'tiered_oncall_schedule', %s, 'OC3', '2027-04-10T08:00:00+08:00', "
        "'2027-04-10T20:00:00+08:00', 'called', '预呼叫', %s, '2027-04-10T10:30:00+08:00')",
        (
            called_ev_b_id,
            t,
            env["ca"],
            env["ca"],
            new_staff_id,
            wb,
            uuid.UUID(sch_b_id),
            env["nd"],
        ),
    )
    r_arr_b = nd_api.post(
        f"/oncall/events/{called_ev_b_id}/arrive",
        {"arrived_at": "2027-04-10T11:15:00+08:00", "expected_version": 1},
    )
    assert r_arr_b.status_code == 409, r_arr_b.text
    assert r_arr_b.json()["code"] == "ONCALL_DUTY_CONFLICT", r_arr_b.json()
    assert r_arr_b.json()["conflict"]["conflict_kind"] == "active_oncall_event"
    assert r_arr_b.json()["conflict"]["conflict_event_id"] == ev_a_id

    # 3) Ward B head_nurse (read_ward_ids=[wb]) arrival on a Ward B standby event MUST also be
    #    blocked with 409 ONCALL_DUTY_CONFLICT AND omit foreign Ward A conflict_event_id!
    p_wb = env["hb_api"].post(
        f"/wards/{wb}/periods",
        {"start_date": "2027-04-05", "end_date": "2027-04-11"},
    )
    assert p_wb.status_code == 201, p_wb.text
    p_wb_id = uuid.UUID(p_wb.json()["id"])
    r_wb_v1 = env["hb_api"].post(
        f"/wards/{wb}/periods/{p_wb_id}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "SB1": [OFF_CODE] * 7,
                "TR01": [OFF_CODE] * 7,
            },
        },
    )
    assert r_wb_v1.status_code == 201, r_wb_v1.text
    called_ev_wb_id = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-04-10', "
        "'ward_roster_assignment', %s, %s, 1, 'sb-wb-1', 'SB', '2027-04-10T08:00:00+08:00', "
        "'2027-04-10T20:00:00+08:00', 'called', '二区备班呼叫', %s, '2027-04-10T10:30:00+08:00')",
        (
            called_ev_wb_id,
            t,
            wb,
            wb,
            new_staff_id,
            wb,
            wb,
            p_wb_id,
            env["hb"],
        ),
    )
    r_arr_hb = env["hb_api"].post(
        f"/oncall/events/{called_ev_wb_id}/arrive",
        {"arrived_at": "2027-04-10T11:15:00+08:00", "expected_version": 1},
    )
    assert r_arr_hb.status_code == 409, r_arr_hb.text
    assert r_arr_hb.json()["code"] == "ONCALL_DUTY_CONFLICT", r_arr_hb.json()
    assert r_arr_hb.json()["conflict"]["conflict_kind"] == "active_oncall_event"
    assert "conflict_event_id" not in r_arr_hb.json()["conflict"], r_arr_hb.json()


# ---------------------------------------------------------------------------
# 3. [P1-4] Same-Hours Night Shift Change (¥80 E -> ¥120 N) Paired Tests
# ---------------------------------------------------------------------------


def test_r6b_p1_4_same_hours_night_shift_tier_change_and_unchanged_rate_edit_paired(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """P1-4 Paired Opposite Acceptance Tests:
    1. Unchanged shift + rate edit: Settled 8h E (¥80) -> admin raises E to ¥100 -> Host Ward B
       edits unrelated SB1 and republishes -> 0 delta, Month M+1 payable unchanged.
    2. Actual same-hours shift-tier change: Settled 8h E (¥80) changed to same-day 8h N (¥120) ->
       settlement_delta_record emits delta_amount_cents=+4000, Month M+1 payable increases by
       exact +4000 cents! Unrelated republish after raising N rate emits 0 extra delta! Reverting
       N back to E in v4 emits -4000 cents (net delta 0)!
    3. Higher-precedence actual_attendance in Month M still blocks shift-tier delta!
    """
    env = _seed_world(owner, client, "R6B同工时大小夜差额医院")
    t, wa, wb = env["tenant"], env["wa"], env["wb"]
    sa1_id = env["sa1_id"]
    nd_api: Api = env["nd_api"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]

    # Authorize SA1 (Home Ward A) -> support Host Ward B
    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, env["da"], sa1_id, wa, wb, env["nd"]),
    )

    # Configure night allowance standards: E = ¥80 (8000), N = ¥120 (12000)
    r_std_e = nd_api.post(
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
    assert r_std_e.status_code == 201, r_std_e.text
    std_e_id = r_std_e.json()["id"]

    r_std_n = nd_api.post(
        "/hours-payroll/night-standards",
        {
            "scope_level": "tenant",
            "scope_id": str(t),
            "shift_code": "N",
            "staff_level": "*",
            "unit_amount_cents": 12000,
            "effective_from": "2026-01-01",
        },
    )
    assert r_std_n.status_code == 201, r_std_n.text
    std_n_id = r_std_n.json()["id"]

    # --- Test 1: Unchanged shift E (¥80) + rate edit (¥80 -> ¥100) + unrelated republish ---
    p1 = hb_api.post(
        f"/wards/{wb}/periods", {"start_date": "2026-08-10", "end_date": "2026-08-16"}
    ).json()
    p1_id = uuid.UUID(p1["id"])
    ext_e_aug = {
        "assignment_id": "r6b-p14-aug-e",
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
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p1_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-08-10",
        sb1_shift_day0="A",
        ext_assignment=ext_e_aug,
    )
    settled_aug = _settle_month(ha_api, nd_api, ward_id=wa, month="2026-08")
    assert settled_aug["total_payable_amount_cents"] == 8000

    # Baseline 2026-09 night entry
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-09-05', '2026-09', 'plan', 'published_plan', "
        "'seed-sep', 'r6b-p14-sep-seed', 'E', 480, 480, true, true, %s)",
        (uuid7(), t, wa, sa1_id, wa, env["ha"]),
    )

    # Raise E rate ¥80 -> ¥100
    r_up_e = client.patch(
        f"{API}/hours-payroll/night-standards/{std_e_id}",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"expected_version": 1, "unit_amount_cents": 10000},
    )
    assert r_up_e.status_code == 200, r_up_e.text

    # Republish v2 touching only unrelated SB1; SA1 still on E -> MUST emit 0 delta!
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p1_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-08-10",
        sb1_shift_day0=OFF_CODE,
        ext_assignment=ext_e_aug,
    )
    aug_deltas = owner.execute(
        "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-08'",
        (t, wa),
    ).fetchall()
    assert aug_deltas == [], f"Unexpected delta on rate edit + unchanged shift: {aug_deltas}"
    sep_claim = ha_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa), "settlement_month": "2026-09"},
    )
    assert sep_claim.status_code == 200, sep_claim.text
    assert sep_claim.json()["total_delta_amount_cents"] == 0
    assert sep_claim.json()["total_payable_amount_cents"] == 10000

    # Reset E back to ¥80 (8000) for Test 2
    r_reset_e = client.patch(
        f"{API}/hours-payroll/night-standards/{std_e_id}",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"expected_version": 2, "unit_amount_cents": 8000},
    )
    assert r_reset_e.status_code == 200, r_reset_e.text

    # --- Test 2: Same-hours shift-tier change E (8h, ¥80) -> N (8h, ¥120) -> revert N -> E ---
    p2 = hb_api.post(
        f"/wards/{wb}/periods", {"start_date": "2026-10-12", "end_date": "2026-10-18"}
    ).json()
    p2_id = uuid.UUID(p2["id"])
    ext_e_oct = {
        "assignment_id": "r6b-p14-oct-tier",
        "staff": "SA1",
        "staff_id": str(sa1_id),
        "home_ward_id": str(wa),
        "is_external_support": True,
        "date": "2026-10-12",
        "slot": "primary",
        "shift_code": "E",
        "is_night": True,
        "paid_minutes": 480,
        "segments": [{"start": "16:00", "end": "00:00"}],
    }
    ext_n_oct = {
        **ext_e_oct,
        "shift_code": "N",
        "segments": [{"start": "22:00", "end": "06:00"}],
    }
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-10-12",
        sb1_shift_day0="A",
        ext_assignment=ext_e_oct,
    )
    settled_oct = _settle_month(ha_api, nd_api, ward_id=wa, month="2026-10")
    assert settled_oct["total_payable_amount_cents"] == 8000

    # Pre-generate Month M+1 (2026-11) draft claim with 1 baseline E shift (8000 cents)
    owner.execute(
        "INSERT INTO work_hour_entry "
        "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
        "caliber, source_kind, source_entity_id, idempotency_key, shift_code, "
        "workload_minutes, performance_minutes, is_night, night_allowance_eligible, created_by) "
        "VALUES (%s, %s, %s, %s, %s, '2026-11-05', '2026-11', 'plan', 'published_plan', "
        "'seed-nov', 'r6b-p14-nov-seed', 'E', 480, 480, true, true, %s)",
        (uuid7(), t, wa, sa1_id, wa, env["ha"]),
    )
    nov_draft_before = ha_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa), "settlement_month": "2026-11"},
    )
    assert nov_draft_before.status_code == 200, nov_draft_before.text
    nov_claim_id = nov_draft_before.json()["id"]
    assert nov_draft_before.json()["total_base_amount_cents"] == 8000
    assert nov_draft_before.json()["total_delta_amount_cents"] == 0
    assert nov_draft_before.json()["total_payable_amount_cents"] == 8000

    # v2: Change SA1 on 2026-10-12 from 8h E (¥80) -> 8h N (¥120)
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-10-12",
        sb1_shift_day0="A",
        ext_assignment=ext_n_oct,
    )
    oct_deltas_v2 = owner.execute(
        "SELECT delta_workload_minutes, delta_performance_minutes, "
        "delta_night_count, delta_amount_cents, delta_kind "
        "FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-10' "
        "ORDER BY created_at ASC",
        (t, wa),
    ).fetchall()
    assert oct_deltas_v2 == [(0, 0, 0, 4000, "night_allowance")], oct_deltas_v2

    # Attached Month M+1 (2026-11) draft claim MUST immediately reflect +4000 -> 12000 payable!
    nov_after_v2 = ha_api.get(f"/hours-payroll/night-claims/{nov_claim_id}").json()
    assert nov_after_v2["total_delta_amount_cents"] == 4000, nov_after_v2
    assert nov_after_v2["total_payable_amount_cents"] == 12000, nov_after_v2

    # Raise N rate ¥120 -> ¥150, edit unrelated SB1 and republish v3 (SA1 still on N) -> 0 delta!
    r_up_n = client.patch(
        f"{API}/hours-payroll/night-standards/{std_n_id}",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"expected_version": 1, "unit_amount_cents": 15000},
    )
    assert r_up_n.status_code == 200, r_up_n.text
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=3,
        actor_id=env["hb"],
        start_date="2026-10-12",
        sb1_shift_day0=OFF_CODE,
        ext_assignment=ext_n_oct,
    )
    oct_deltas_v3 = owner.execute(
        "SELECT delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-10' "
        "ORDER BY created_at ASC",
        (t, wa),
    ).fetchall()
    assert oct_deltas_v3 == [(4000,)], f"Unexpected rate-edit delta on v3: {oct_deltas_v3}"

    # v4: Revert SA1 from N back to E -> emits -4000 cents, net delta == 0, payable == 8000!
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p2_id,
        version=4,
        actor_id=env["hb"],
        start_date="2026-10-12",
        sb1_shift_day0=OFF_CODE,
        ext_assignment=ext_e_oct,
    )
    oct_deltas_v4 = owner.execute(
        "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-10' "
        "ORDER BY created_at ASC",
        (t, wa),
    ).fetchall()
    assert oct_deltas_v4 == [(0, 4000), (0, -4000)], oct_deltas_v4
    nov_after_v4 = ha_api.get(f"/hours-payroll/night-claims/{nov_claim_id}").json()
    assert nov_after_v4["total_delta_amount_cents"] == 0, nov_after_v4
    assert nov_after_v4["total_payable_amount_cents"] == 8000, nov_after_v4

    # --- Test 3: Higher-precedence actual_attendance blocks shift-tier change delta ---
    p3 = hb_api.post(
        f"/wards/{wb}/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    p3_id = uuid.UUID(p3["id"])
    ext_e_dec = {
        "assignment_id": "r6b-p14-dec-tier",
        "staff": "SA1",
        "staff_id": str(sa1_id),
        "home_ward_id": str(wa),
        "is_external_support": True,
        "date": "2026-12-07",
        "slot": "primary",
        "shift_code": "E",
        "is_night": True,
        "paid_minutes": 480,
        "segments": [{"start": "16:00", "end": "00:00"}],
    }
    ext_n_dec = {
        **ext_e_dec,
        "shift_code": "N",
        "segments": [{"start": "22:00", "end": "06:00"}],
    }
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p3_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-12-07",
        sb1_shift_day0="A",
        ext_assignment=ext_e_dec,
    )
    r_act = ha_api.post(
        "/hours-payroll/entries/supplement",
        {
            "ward_id": str(wa),
            "staff_id": str(sa1_id),
            "work_date": "2026-12-07",
            "caliber": "actual",
            "source_kind": "actual_attendance",
            "source_entity_id": "att-dec-07",
            "shift_code": "E",
            "workload_minutes": 480,
            "performance_minutes": 480,
            "is_night": True,
            "night_allowance_eligible": True,
            "is_cross_midnight": False,
            "idempotency_key": "r6b-p14-dec-actual",
        },
    )
    assert r_act.status_code == 201, r_act.text
    _settle_month(ha_api, nd_api, ward_id=wa, month="2026-12")
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p3_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-12-07",
        sb1_shift_day0="A",
        ext_assignment=ext_n_dec,
    )
    dec_deltas = owner.execute(
        "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s AND original_month = '2026-12'",
        (t, wa),
    ).fetchall()
    assert dec_deltas == [], f"Actual attendance should suppress tier delta: {dec_deltas}"


# ---------------------------------------------------------------------------
# 4. [P1-5] Strict Published Provenance for 0027 Zero-Amount Deltas
# ---------------------------------------------------------------------------


def test_r6b_p1_5_0027_zero_amount_deltas_strict_published_provenance_no_draft_or_alpha_guess(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """P1-5:
    1. Multi-rate Home Ward A (E=¥80, N=¥120), 0027 zero-amount removal delta where ONLY an
       unpublished draft exists (no published provenance or settled item) -> NOT guessed as ¥80
       or ¥120; surfaced explicitly in upgrade_preflight as
       ambiguous_0027_zero_amount_ext_deltas + RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS_AMBIGUOUS!
    2. When genuinely published provenance (roster_publication / work_hour_entry published_plan /
       settled night_allowance_claim_item) DOES identify N (¥120) — even if an unpublished draft
       version has E (¥80) -> compensated at exact -12000 cents!
    """
    dbname = f"r6b_p1_5_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R6B_P1_5已发布溯源医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            wb = admin.create_ward(conn, t, "WB", "心内二区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")
            ha = admin.create_user(conn, t, "心内一护长", "head_nurse", [wa])
            hb = admin.create_user(conn, t, "心内二护长", "head_nurse", [wb])

            sa1_id = uuid7()
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name, labels) "
                "VALUES (%s, %s, %s, 'SA1', 'E001', '陈一', ARRAY['N2'])",
                (sa1_id, t, wa),
            )
            # Multi-rate shift types on Home Ward A & Host Ward B: E (¥80) and N (¥120)
            for wid in (wa, wb):
                conn.execute(
                    "INSERT INTO shift_type "
                    "(id, tenant_id, ward_id, code, display_name, color, state, segments, "
                    "paid_minutes, tags, is_night, night_allowance_eligible, sort_order) VALUES "
                    "(%s, %s, %s, 'E', '小夜', '#722ed1', 'work', %s, 480, ARRAY['night'], "
                    "true, true, 1), "
                    "(%s, %s, %s, 'N', '大夜', '#1677ff', 'work', %s, 480, ARRAY['night'], "
                    "true, true, 2)",
                    (
                        uuid7(),
                        t,
                        wid,
                        Jsonb([{"start": "16:00", "end": "00:00"}]),
                        uuid7(),
                        t,
                        wid,
                        Jsonb([{"start": "22:00", "end": "06:00"}]),
                    ),
                )
            std_e_id = uuid7()
            std_n_id = uuid7()
            conn.execute(
                "INSERT INTO night_allowance_standard "
                "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, "
                "unit_amount_cents, effective_from, active, version, created_by, updated_by) "
                "VALUES "
                "(%s, %s, 'tenant', %s, 'E', '*', 8000, '2026-01-01', true, 1, %s, %s), "
                "(%s, %s, 'tenant', %s, 'N', '*', 12000, '2026-01-01', true, 1, %s, %s)",
                (std_e_id, t, t, nd, nd, std_n_id, t, t, nd, nd),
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
                        "segments": [{"start": "22:00", "end": "06:00"}],
                    }
                ]

            # --- Case A (AMBIGUOUS): Period P1 (2026-06) has ONLY an UNPUBLISHED draft v1 with E,
            #     and published v2 with NO external shift (removal delta -1, amount 0).
            #     NO work_hour_entry and NO settled claim item! ---
            p1 = uuid7()
            conn.execute(
                "INSERT INTO schedule_period "
                "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
                "VALUES (%s, %s, %s, '2026-06-08', '2026-06-14', 2, 2)",
                (p1, t, wb),
            )
            # v1 = UNPUBLISHED DRAFT (no roster_publication row!)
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
                    p1,
                    Jsonb(_ext_asgn("2026-06-08", "E")),
                    hb,
                    uuid7(),
                    t,
                    wb,
                    p1,
                    hb,
                ),
            )
            conn.execute(
                "INSERT INTO roster_publication "
                "(id, tenant_id, ward_id, period_id, version, kind, changes, notify, published_by) "
                "VALUES (%s, %s, %s, %s, 2, 'publish', '[]'::jsonb, '{}'::text[], %s)",
                (uuid7(), t, wb, p1, hb),
            )
            amb_pending_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-06', '2026-07', %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', -480, -480, -1, 0, "
                "'0027 ambiguous removal', 'pending', %s)",
                (
                    amb_pending_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    p1,
                    f"ext_plan:{wb}:{p1}:{sa1_id}:2026-06-08:2026-06:v2",
                    hb,
                ),
            )

            # --- Case B (PUBLISHED PROVENANCE beats UNPUBLISHED DRAFT):
            #     Period P2 (2026-10): v1 genuinely published (roster_publication) with N (¥120),
            #     v2 UNPUBLISHED DRAFT with E (¥80), v3 published removing shift -> MUST pay -12000!
            p2 = uuid7()
            conn.execute(
                "INSERT INTO schedule_period "
                "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
                "VALUES (%s, %s, %s, '2026-10-05', '2026-10-11', 3, 3)",
                (p2, t, wb),
            )
            conn.execute(
                "INSERT INTO roster_version "
                "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
                "rule_set_version, config_version, requests_version, hard_violations, "
                "publishable, created_by) VALUES "
                "(%s, %s, %s, %s, 1, 'joint_solve', '{}'::jsonb, %s, 0, 0, 0, 0, true, %s), "
                "(%s, %s, %s, %s, 2, 'manual', '{}'::jsonb, %s, 0, 0, 0, 0, true, %s), "
                "(%s, %s, %s, %s, 3, 'manual', '{}'::jsonb, '[]'::jsonb, 0, 0, 0, 0, true, %s)",
                (
                    uuid7(),
                    t,
                    wb,
                    p2,
                    Jsonb(_ext_asgn("2026-10-05", "N")),
                    hb,
                    uuid7(),
                    t,
                    wb,
                    p2,
                    Jsonb(_ext_asgn("2026-10-05", "E")),
                    hb,
                    uuid7(),
                    t,
                    wb,
                    p2,
                    hb,
                ),
            )
            # Only v1 and v3 were genuinely published (v2 is an unpublished draft!)
            conn.execute(
                "INSERT INTO roster_publication "
                "(id, tenant_id, ward_id, period_id, version, kind, changes, notify, published_by) "
                "VALUES "
                "(%s, %s, %s, %s, 1, 'publish', '[]'::jsonb, '{}'::text[], %s), "
                "(%s, %s, %s, %s, 3, 'change', '[]'::jsonb, '{}'::text[], %s)",
                (uuid7(), t, wb, p2, hb, uuid7(), t, wb, p2, hb),
            )
            pub_prov_delta_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-10', '2026-11', %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', -480, -480, -1, 0, '0027 pub prov removal', 'pending', %s)",
                (
                    pub_prov_delta_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    p2,
                    f"ext_plan:{wb}:{p2}:{sa1_id}:2026-10-05:2026-10:v3",
                    hb,
                ),
            )

            # --- Case C (SETTLED CLAIM ITEM PROVENANCE):
            #     Period P3 (2026-08): v1 removed / only settled work_hour_entry + claim_item
            #     identifies N (12000 cents), settled 0027 delta -> comp row MUST be -12000! ---
            p3 = uuid7()
            conn.execute(
                "INSERT INTO schedule_period "
                "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
                "VALUES (%s, %s, %s, '2026-08-10', '2026-08-16', 2, 2)",
                (p3, t, wb),
            )
            conn.execute(
                "INSERT INTO roster_version "
                "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
                "rule_set_version, config_version, requests_version, hard_violations, "
                "publishable, created_by) VALUES "
                "(%s, %s, %s, %s, 2, 'manual', '{}'::jsonb, '[]'::jsonb, 0, 0, 0, 0, true, %s)",
                (uuid7(), t, wb, p3, hb),
            )
            whe_p3_id = uuid7()
            conn.execute(
                "INSERT INTO work_hour_entry "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month, "
                "caliber, source_kind, source_entity_id, source_version, idempotency_key, "
                "shift_code, workload_minutes, performance_minutes, is_night, "
                "night_allowance_eligible, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-08-10', '2026-08', 'plan', 'published_plan', %s, 1, "
                "'p3-v1-n', 'N', 480, 480, true, true, %s)",
                (whe_p3_id, t, wb, sa1_id, wa, str(p3), hb),
            )
            claim_aug_id = uuid7()
            claim_sep_id = uuid7()
            conn.execute(
                "INSERT INTO night_allowance_claim "
                "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
                "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
                "created_by) VALUES "
                "(%s, %s, %s, '2026-08', 'draft', 1, 12000, 0, 12000, %s), "
                "(%s, %s, %s, '2026-09', 'draft', 0, 0, 0, 0, %s)",
                (claim_aug_id, t, wa, ha, claim_sep_id, t, wa, ha),
            )
            conn.execute(
                "INSERT INTO night_allowance_claim_item "
                "(id, tenant_id, claim_id, ward_id, staff_id, staff_ward_id, settlement_month, "
                "duty_date, shift_code, work_hour_entry_id, standard_id, standard_version, "
                "unit_amount_cents, applied_multiplier, amount_cents) VALUES "
                "(%s, %s, %s, %s, %s, %s, '2026-08', '2026-08-10', 'N', %s, %s, 1, 12000, 1.00, "
                "12000)",
                (uuid7(), t, claim_aug_id, wa, sa1_id, wa, whe_p3_id, std_n_id),
            )
            conn.execute(
                "UPDATE night_allowance_claim "
                "SET status = 'settled', settled_by = %s, settled_at = now() WHERE id = %s",
                (nd, claim_aug_id),
            )
            settled_p3_delta_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "target_claim_id, original_record_id, original_record_kind, correction_key, "
                "delta_kind, delta_workload_minutes, delta_performance_minutes, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-08', '2026-09', %s, %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', -480, -480, -1, 0, '0027 settled N removal', "
                "'included_in_claim', %s)",
                (
                    settled_p3_delta_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    claim_sep_id,
                    p3,
                    f"ext_plan:{wb}:{p3}:{sa1_id}:2026-08-10:2026-08:v2",
                    hb,
                ),
            )
            conn.execute(
                "UPDATE settlement_delta_record SET status = 'settled' WHERE id = %s",
                (settled_p3_delta_id,),
            )
            conn.execute(
                "UPDATE night_allowance_claim "
                "SET status = 'settled', settled_by = %s, settled_at = now() WHERE id = %s",
                (nd, claim_sep_id),
            )

        # Upgrade 0027 -> head (runs 0028, 0029, 0030..0031)
        migrate.upgrade(owner_url, "head")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            # Case A: Ambiguous delta MUST remain 0 (NOT guessed as -8000 or -12000!)
            amb_row = conn.execute(
                "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
                "WHERE id = %s",
                (amb_pending_id,),
            ).fetchone()
            assert amb_row == (-1, 0), f"Ambiguous 0027 delta was guessed instead of 0: {amb_row}"

            # Case B: Published provenance v1 (N=¥120) MUST win over unpublished draft v2 (E=¥80)!
            pub_row = conn.execute(
                "SELECT delta_night_count, delta_amount_cents FROM settlement_delta_record "
                "WHERE id = %s",
                (pub_prov_delta_id,),
            ).fetchone()
            assert pub_row == (-1, -12000), f"Expected -12000 from published v1 (N), got {pub_row}"

            # Case C: Settled claim item provenance (N=¥120) -> compensating delta exact -12000!
            comp_row = conn.execute(
                "SELECT delta_night_count, delta_amount_cents, target_month "
                "FROM settlement_delta_record WHERE correction_key = %s",
                (f"ext_plan_0027_comp:{settled_p3_delta_id}",),
            ).fetchone()
            assert comp_row == (0, -12000, "2026-10"), comp_row

        # Preflight before-resume MUST explicitly flag and block the 1 ambiguous 0027 delta!
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        after_path = tmp_path / "p15_after_0030.json"
        pf_after = preflight(udb, "before-resume", after_path)
        assert pf_after.returncode == 2, pf_after.stdout
        rep_after = json.loads(after_path.read_text(encoding="utf-8"))
        assert rep_after["status"] == "blocked", rep_after
        assert rep_after["can_resume"] is False, rep_after
        assert "PREFLIGHT_RECONCILIATION_BLOCKED_AMBIGUOUS_EXT_DELTAS" in rep_after["blockers"], (
            rep_after
        )
        assert rep_after["reconciliation_counts"]["ambiguous_0027_zero_amount_ext_deltas"] == 1, (
            rep_after
        )
        assert (
            "RECONCILE_0027_ZERO_AMOUNT_EXT_DELTAS_AMBIGUOUS"
            in rep_after["reconciliation_warnings"]
        ), rep_after
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 5. [P2-1] Staged 0022 -> 0026/0027 -> 0030 Billing Reconciliation Closure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mid_rev", ["0026", "0027"])
def test_r6b_p2_1_staged_0022_via_0026_or_0027_to_0030_reconciliation_closure(
    cluster: LocalCluster,
    tmp_path: Path,
    mid_rev: str,
) -> None:
    """P2-1: End-to-end staged upgrade reconciliation closure:
    1. Seed 0022 with shift_end_date + 06-09 planned N + 06-10 manual actual_attendance N.
    2. Staged upgrade 0022 -> mid_rev (0026/0027) -> 0030.
    3. upgrade_preflight flags the exact ambiguous row (count == 1).
    4. Reconciling work_date_attributed = false via the auditable helper drops upgrade_preflight
       to 0 warnings (even after VACUUM FREEZE) AND night_allowance claim generates exact
       2 nights & 2 x 8000 = 16000 cents!
    """
    dbname = f"r6b_p2_1_{mid_rev}_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0022")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, f"R6B分阶段对账闭环{mid_rev}医院")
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
            manual_entry_id = uuid7()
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
                (uuid7(), t, wa, sa1_id, wa, ha, manual_entry_id, t, wa, sa1_id, wa, ha),
            )
            ha_tok = admin.issue_token(conn, ha)

        # Stage 1 & Stage 2: 0022 -> mid_rev -> head (through 0030..0031)
        migrate.upgrade(owner_url, mid_rev)
        migrate.upgrade(owner_url, "head")

        # (1) upgrade_preflight MUST flag the exact ambiguous row
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        flagged_path = tmp_path / f"p21_flagged_{mid_rev}.json"
        pf_flagged = preflight(udb, "before-resume", flagged_path)
        assert pf_flagged.returncode == 0, pf_flagged.stdout
        rep_flagged = json.loads(flagged_path.read_text(encoding="utf-8"))
        assert rep_flagged["reconciliation_counts"]["ambiguous_manual_actual_attendance"] == 1
        assert (
            "RECONCILE_AMBIGUOUS_MANUAL_ACTUAL_ATTENDANCE" in rep_flagged["reconciliation_warnings"]
        )

        # (2) Inspect exact flagged row & reconcile work_date_attributed = false auditably
        with connect_dicts(owner_dsn) as conn:
            flagged_rows = find_ambiguous_manual_actual_attendance(conn, t, wa)
            assert [r["id"] for r in flagged_rows] == [manual_entry_id], flagged_rows
            res = reconcile_manual_actual_attendance_attribution(
                conn,
                tenant_id=t,
                ward_id=wa,
                entry_id=manual_entry_id,
                work_date_attributed=False,
                actor_user_id=nd,
                reason="经核对为 0022 班次开始日 2026-06-10 补录夜班",
            )
            assert res["work_date_attributed"] is False
            assert res["previous_work_date_attributed"] is True
            # Verify VACUUM FREEZE does NOT re-flag an already audited reconciled row!
            conn.execute("VACUUM FREEZE public.work_hour_entry")

        # (3) upgrade_preflight drops to 0 warnings!
        clean_path = tmp_path / f"p21_clean_{mid_rev}.json"
        pf_clean = preflight(udb, "before-resume", clean_path)
        assert pf_clean.returncode == 0, pf_clean.stdout
        rep_clean = json.loads(clean_path.read_text(encoding="utf-8"))
        assert rep_clean["reconciliation_counts"]["ambiguous_manual_actual_attendance"] == 0
        assert rep_clean["reconciliation_warnings"] == [], rep_clean

        # (4) Night allowance claim produces exact 2 nights & 2 x 8000 = 16000 cents!
        app = create_app(privacy_settings(app_dsn))
        with TestClient(app) as tc:
            r_claim = Api(tc, ha_tok).post(
                "/hours-payroll/night-claims/generate",
                {"ward_id": str(wa), "settlement_month": "2026-06"},
            )
            assert r_claim.status_code == 200, r_claim.text
            body = r_claim.json()
            assert body["total_night_count"] == 2, body
            assert body["total_base_amount_cents"] == 16000, body
            assert body["total_payable_amount_cents"] == 16000, body
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 6. [P2-2] shift_templates Legacy Replay Never Guesses From Live Version
# ---------------------------------------------------------------------------


def test_r6b_p2_2_shift_templates_legacy_replay_never_guesses_from_live_version(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """P2-2: Legacy cached shift_templates sync replay lacking per-ward created_ward_ids /
    updated_ward_ids in audit_event where Ward A's shift_type was later edited (version=2) and
    Ward C was revoked -> replay MUST NOT fabricate drifted counts (created_count=0,
    updated_count=1) from live shift_type.version == 1; instead marks counts unavailable!
    """
    env = _seed_world(owner, client, "R6B模板历史计数防漂移医院")
    t, wa, wc = env["tenant"], env["wa"], env["wc"]

    mgr = admin.create_user(owner, t, "双区护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, mgr, "ward", wa, "write")
    grant_wc = admin.grant_org_scope(owner, t, mgr, "ward", wc, "write")
    mgr_tok = admin.issue_token(owner, mgr)

    r_tmpl = client.post(
        f"{API}/hospital-shift-templates",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={
            "code": "HS_LEG",
            "display_name": "院级历史测试班",
            "color": "#1677ff",
            "state": "work",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
    )
    assert r_tmpl.status_code == 201, r_tmpl.text
    tmpl_id = r_tmpl.json()["id"]

    # Pre-sync ONLY Ward C so subsequent sync creates Ward A (1) + updates Ward C (1)
    r_pre = client.post(
        f"{API}/hospital-shift-templates/{tmpl_id}/sync",
        headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
        json={"ward_ids": [str(wc)]},
    )
    assert r_pre.status_code == 200, r_pre.text

    # Manager syncs [WA, WC] -> created=1 (WA), updated=1 (WC)
    r_mix = client.post(
        f"{API}/hospital-shift-templates/{tmpl_id}/sync",
        headers=_hdr(mgr_tok, idem=f"r6b-mix-{uuid.uuid4()}"),
        json={"ward_ids": [str(wa), str(wc)]},
    )
    assert r_mix.status_code == 200, r_mix.text
    bm1 = r_mix.json()
    assert bm1["created_count"] == 1 and bm1["updated_count"] == 1

    # Seed a wildcard ({}) idempotency_record with bm1 AND strip created_ward_ids/updated_ward_ids
    # from audit_event to simulate a pre-R5-B legacy cached replay!
    idem_wild = f"r6b-legacy-wild-{uuid.uuid4()}"
    r_seed = client.post(
        f"{API}/hospital-shift-templates/{tmpl_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_wild),
        json={},
    )
    assert r_seed.status_code == 200, r_seed.text
    owner.execute(
        "UPDATE idempotency_record SET body = %s WHERE user_id = %s AND key = %s",
        (Jsonb(bm1), mgr, idem_wild),
    )
    owner.execute(
        "UPDATE audit_event SET detail = detail - 'created_ward_ids' - 'updated_ward_ids' "
        "WHERE tenant_id = %s AND action = 'hospital_shift_template.sync' AND target_id = %s",
        (t, tmpl_id),
    )

    # Later edit Ward A's shift_type so its live version becomes 2 (previously misled replay!)
    owner.execute(
        "UPDATE shift_type SET version = version + 1 "
        "WHERE tenant_id = %s AND ward_id = %s AND template_id = %s",
        (t, wa, uuid.UUID(tmpl_id)),
    )

    # Revoke manager's write access to Ward C (keeping Ward A)
    admin.revoke_org_scope(owner, grant_wc)

    # Replay with the exact same Idempotency-Key
    r_rep = client.post(
        f"{API}/hospital-shift-templates/{tmpl_id}/sync",
        headers=_hdr(mgr_tok, idem=idem_wild),
        json={},
    )
    assert r_rep.status_code == 200, r_rep.text
    assert r_rep.headers.get("Idempotent-Replayed") == "true"
    rep = r_rep.json()
    assert rep["synced_ward_ids"] == [str(wa)], rep
    assert str(wc) not in json.dumps(rep)
    assert rep["created_count"] is None, f"Fabricated created_count from live version: {rep}"
    assert rep["updated_count"] is None, f"Fabricated updated_count from live version: {rep}"
    assert rep.get("count_reconciliation_unavailable") is True, rep


# ---------------------------------------------------------------------------
# 7. Clean 0030 -> 0029 -> 0030 Downgrade/Upgrade Roundtrip
# ---------------------------------------------------------------------------


def test_r6b_0030_to_0029_downgrade_clean_and_roundtrip(
    cluster: LocalCluster,
) -> None:
    """0030 -> 0029 downgrade succeeds cleanly, restores 0029 function bodies, and re-upgrades
    0029 -> 0030 cleanly while preserving exact SECURITY DEFINER count & ACLs.
    """
    dbname = f"r6b_down30_29_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "0030")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0030",)
            secdef_30 = conn.execute(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.prosecdef = true"
            ).fetchone()
            assert secdef_30 == (25,)

        command.downgrade(migrate.config(owner_url), "0029")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0029",)
            secdef_29 = conn.execute(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.prosecdef = true"
            ).fetchone()
            assert secdef_29 == (24,)

        migrate.upgrade(owner_url, "0030")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0030",)
            secdef_30_again = conn.execute(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.prosecdef = true"
            ).fetchone()
            assert secdef_30_again == (25,)
    finally:
        cluster.drop_database(dbname)
