"""Codex Round-8 Batch R8-B closure regression suite (strict TDD red -> green).

Covers P0-3 (SQL side), P1-3, P1-4, P1-5, P1-6, and Migration 0032 downgrade guards:
1. [P0-3 SQL] `published_external_night_audit` and `published_support_staff_night_audit`
   preserve independent third-ward nights (`wc != wb`), mismatched segments, and missing segments,
   while still collapsing proven identical A+B published mirrors (`norm_segs IS NOT NULL`).
2. [P1-3a] Corroborated `granted_by IS NULL` `0028`-copied `dept_head_nurse` `org_assignment` rows
   with home link or audited `'read'` mode are preserved AND downgraded from `'write'` back to
   `coalesce(v_audit_mode, 'read')`.
3. [P1-3b] `check_staff_oncall_duty_conflict` prefers frozen on-duty state over mutated live
   templates AND widens Step 2 lookback to 3 days (`work_date + 2` multi-segment `day_offset = 1`).
4. [P1-4] Pre-upgrade (`0030`) same-price swap `E(¥80) -> N(¥80)` is backfilled from the latest
   actually-published `roster_version` (`sp.published_version`) into `external_support_billed_state`
   with `had_zero_delta_transition = true` (verifying both pre-upgrade and post-upgrade orders).
5. [P1-5] `external_support_billed_state` PK includes `original_month` so cross-month
   reattribution (Aug 31 non-cross-midnight `2026-08` -> cross-midnight `2026-09`, both settled)
   emits both `-8000` (`2026-08`) and `+12000` (`2026-09`) deltas (net `+4000` in `2026-10`) and
   stays idempotent across replay and unrelated republish.
6. [P1-6] Effective payable amount uniqueness (with `summer_multiplier` and `holiday_multiplier`)
   in `0032` and `upgrade_preflight`, plus wiring `blocked_operation` reconciliation ambiguity
   into `blockers` / `can_upgrade` / `can_resume` / CLI exit code `2`.
7. [Downgrade Guard] `0032.downgrade()` and `upgrade_preflight --check-downgrade 0031` refuse
   lossy downgrade when `ext_plan_0032_adj:%` rows or dual-`original_month` billed-state rows
   exist, while allowing clean `0032 -> 0031 -> 0032` roundtrip.
"""

from __future__ import annotations

import json
import subprocess
import sys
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


def _seed_three_ward_world(
    owner: psycopg.Connection,
    client: TestClient,
    name: str,
) -> dict[str, Any]:
    t = admin.create_tenant(owner, name)
    ca = admin.create_site(owner, t, "CA", "本部院区")
    da = admin.create_department(owner, t, "DA", "内科大科", ca)
    wa = admin.create_ward(owner, t, "WA", "心内一区", [ca], department_id=da)
    wb = admin.create_ward(owner, t, "WB", "心内二区", [ca], department_id=da)
    wc = admin.create_ward(owner, t, "WC", "心内三区", [ca], department_id=da)

    nd = admin.create_user(owner, t, "全院护理部", "nursing_dept")
    admin.grant_org_scope(owner, t, nd, "tenant", t, "write")
    ha = admin.create_user(owner, t, "心内一护长", "head_nurse", [wa])
    hb = admin.create_user(owner, t, "心内二护长", "head_nurse", [wb])
    hc = admin.create_user(owner, t, "心内三护长", "head_nurse", [wc])

    nd_tok = admin.issue_token(owner, nd)
    ha_tok = admin.issue_token(owner, ha)
    hb_tok = admin.issue_token(owner, hb)
    hc_tok = admin.issue_token(owner, hc)

    nd_api = Api(client, nd_tok)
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
    sc1 = hc_api.post(
        f"/wards/{wc}/staff",
        {
            "code": "SC1",
            "employee_no": "EC001",
            "name": "周心内三",
            "labels": ["N2"],
            "pools": ["rotating"],
        },
    ).json()

    return {
        "tenant": t,
        "ca": ca,
        "da": da,
        "wa": wa,
        "wb": wb,
        "wc": wc,
        "nd": nd,
        "ha": ha,
        "hb": hb,
        "hc": hc,
        "nd_tok": nd_tok,
        "ha_tok": ha_tok,
        "hb_tok": hb_tok,
        "hc_tok": hc_tok,
        "nd_api": nd_api,
        "ha_api": ha_api,
        "hb_api": hb_api,
        "hc_api": hc_api,
        "sa1_id": uuid.UUID(sa1["id"]),
        "sb1_id": uuid.UUID(sb1["id"]),
        "sc1_id": uuid.UUID(sc1["id"]),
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
    cells: dict[str, list[str]] = {"SB1": [sb1_shift_day0] + [OFF_CODE] * 6}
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
# 1. [P0-3 SQL] Preserve Independent Third-Ward Nights & Dedupe True Mirrors
# ---------------------------------------------------------------------------


def test_r8b_p0_3_preserve_third_ward_nights_and_dedupe_only_true_mirrors(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """P0-3 SQL:
    (a) Home Ward A publishes float-out N at B on 2026-12-20, Host Ward B publishes matching
        incoming N on 2026-12-20, AND Ward C publishes independent incoming N on 2026-12-20 ->
        BOTH published_external_night_audit AND published_support_staff_night_audit return BOTH
        the wb shift AND Ward C's wc shift!
    (b) Past-week A+B identical published mirror (same wb, N, non-empty segments) collapses to 1
        row, while mismatched segments or missing segments stay distinct!
    """
    env = _seed_three_ward_world(owner, client, "R8B三病区夜班保留医院")
    t, da, wa, wb, wc = env["tenant"], env["da"], env["wa"], env["wb"], env["wc"]
    sa1_id = env["sa1_id"]
    nd = env["nd"]

    # Authorize SA1 to support BOTH Ward B and Ward C
    for sup_wid in (wb, wc):
        owner.execute(
            "INSERT INTO staff_support_ward "
            "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (uuid7(), t, da, sa1_id, wa, sup_wid, nd),
        )

    def _seed_pub_period(
        wid: uuid.UUID,
        actor: uuid.UUID,
        start_s: str,
        end_s: str,
        assignments: list[dict[str, Any]],
    ) -> uuid.UUID:
        pid = uuid7()
        owner.execute(
            "INSERT INTO schedule_period "
            "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
            "VALUES (%s, %s, %s, %s, %s, 1, 1)",
            (pid, t, wid, start_s, end_s),
        )
        owner.execute(
            "INSERT INTO roster_version "
            "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
            "rule_set_version, config_version, requests_version, hard_violations, "
            "publishable, created_by) VALUES "
            "(%s, %s, %s, %s, 1, 'joint_solve', '{}'::jsonb, %s, 0, 0, 0, 0, true, %s)",
            (uuid7(), t, wid, pid, Jsonb(assignments), actor),
        )
        return pid

    # Week 2 (2026-12-14..2026-12-20):
    # - 2026-12-20: A floats SA1 to B (N, 22:00-06:00), B has matching incoming N (22:00-06:00),
    #               AND C has independent incoming N (22:00-06:00)!
    # - 2026-12-15: Past-week A+B identical mirror (wb, N, 22:00-06:00) -> MUST collapse to 1!
    # - 2026-12-16: Same wb, N, MISMATCHED segments (22:00-06:00 vs 21:00-05:00) -> MUST stay 2!
    # - 2026-12-17: Same wb, N, MISSING segments ([]) -> MUST stay 2 (fail closed)!
    _seed_pub_period(
        wa,
        env["ha"],
        "2026-12-14",
        "2026-12-20",
        [
            {
                "assignment_id": "a-float-20",
                "staff": "SA1",
                "date": "2026-12-20",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "22:00", "end": "06:00"}],
                "service_scope": {"level": "ward", "id": str(wb)},
            },
            {
                "assignment_id": "a-mirror-15",
                "staff": "SA1",
                "date": "2026-12-15",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "22:00", "end": "06:00"}],
                "service_scope": {"level": "ward", "id": str(wb)},
            },
            {
                "assignment_id": "a-diffseg-16",
                "staff": "SA1",
                "date": "2026-12-16",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "22:00", "end": "06:00"}],
                "service_scope": {"level": "ward", "id": str(wb)},
            },
            {
                "assignment_id": "a-noseg-17",
                "staff": "SA1",
                "date": "2026-12-17",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [],
                "service_scope": {"level": "ward", "id": str(wb)},
            },
        ],
    )
    _seed_pub_period(
        wb,
        env["hb"],
        "2026-12-14",
        "2026-12-20",
        [
            {
                "assignment_id": "b-inc-20",
                "staff": "SA1",
                "staff_id": str(sa1_id),
                "home_ward_id": str(wa),
                "is_external_support": True,
                "date": "2026-12-20",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "22:00", "end": "06:00"}],
            },
            {
                "assignment_id": "b-mirror-15",
                "staff": "SA1",
                "staff_id": str(sa1_id),
                "home_ward_id": str(wa),
                "is_external_support": True,
                "date": "2026-12-15",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "22:00", "end": "06:00"}],
            },
            {
                "assignment_id": "b-diffseg-16",
                "staff": "SA1",
                "staff_id": str(sa1_id),
                "home_ward_id": str(wa),
                "is_external_support": True,
                "date": "2026-12-16",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "21:00", "end": "05:00"}],
            },
            {
                "assignment_id": "b-noseg-17",
                "staff": "SA1",
                "staff_id": str(sa1_id),
                "home_ward_id": str(wa),
                "is_external_support": True,
                "date": "2026-12-17",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [],
            },
        ],
    )
    _seed_pub_period(
        wc,
        env["hc"],
        "2026-12-14",
        "2026-12-20",
        [
            {
                "assignment_id": "c-indep-20",
                "staff": "SA1",
                "staff_id": str(sa1_id),
                "home_ward_id": str(wa),
                "is_external_support": True,
                "date": "2026-12-20",
                "slot": "primary",
                "shift_code": "N",
                "is_night": True,
                "segments": [{"start": "22:00", "end": "06:00"}],
            },
        ],
    )

    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as c:
            p_ha = load_principal(c, env["ha"])
            p_hb = load_principal(c, env["hb"])
        assert p_ha is not None and p_hb is not None

        # 1. published_external_night_audit(wa, ...)
        with db.tx_for_principal(p_ha) as c:
            ext_rows = c.execute(
                "SELECT staff_code, assignment_id, work_date, shift_code, source_ward_id, "
                "night_status FROM published_external_night_audit(%s, %s, %s)",
                (wa, date(2026, 12, 14), date(2026, 12, 20)),
            ).fetchall()

        ext_by_day: dict[date, list[dict[str, Any]]] = {}
        for r in ext_rows:
            ext_by_day.setdefault(r["work_date"], []).append(dict(r))

        # (a) 2026-12-20: MUST return BOTH the wb mirror shift AND Ward C's wc shift!
        d20_ext = ext_by_day.get(date(2026, 12, 20), [])
        assert len(d20_ext) == 2, f"Ward C night dropped in external_night_audit: {d20_ext}"
        assert {r["assignment_id"] for r in d20_ext} >= {"c-indep-20"}, d20_ext
        assert any(r["source_ward_id"] == wc for r in d20_ext), d20_ext

        # (b) 2026-12-15: Exact A+B mirror -> collapsed to 1!
        assert len(ext_by_day.get(date(2026, 12, 15), [])) == 1, ext_by_day
        # 2026-12-16: Mismatched segments -> BOTH kept!
        assert len(ext_by_day.get(date(2026, 12, 16), [])) == 2, ext_by_day
        # 2026-12-17: Missing segments -> BOTH kept (fail closed)!
        assert len(ext_by_day.get(date(2026, 12, 17), [])) == 2, ext_by_day

        # 2. published_support_staff_night_audit(wb, ...)
        with db.tx_for_principal(p_hb) as c:
            sup_rows = c.execute(
                "SELECT staff_id, assignment_id, work_date, shift_code, service_scope_id, "
                "source_ward_id, night_status "
                "FROM published_support_staff_night_audit(%s, %s, %s)",
                (wb, date(2026, 12, 14), date(2026, 12, 20)),
            ).fetchall()

        sup_by_day: dict[date, list[dict[str, Any]]] = {}
        for r in sup_rows:
            sup_by_day.setdefault(r["work_date"], []).append(dict(r))

        # (a) 2026-12-20: MUST return BOTH wb AND wc shifts!
        d20_sup = sup_by_day.get(date(2026, 12, 20), [])
        assert len(d20_sup) == 2, f"Ward C night dropped in support_staff_night_audit: {d20_sup}"
        assert {r["service_scope_id"] for r in d20_sup} == {wb, wc}, d20_sup

        # (b) 2026-12-15 collapsed to 1; 2026-12-16 and 2026-12-17 stay 2!
        assert len(sup_by_day.get(date(2026, 12, 15), [])) == 1, sup_by_day
        assert len(sup_by_day.get(date(2026, 12, 16), [])) == 2, sup_by_day
        assert len(sup_by_day.get(date(2026, 12, 17), [])) == 2, sup_by_day
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. [P1-3a] NULL-granted_by Read-Only Restoration
# ---------------------------------------------------------------------------


def test_r8b_p1_3_null_granted_by_readonly_restoration(
    cluster: LocalCluster,
) -> None:
    """P1-3a:
    Seed a granted_by IS NULL dept_head_nurse with audited 'read' org_assignment + 'write'
    specialist_delegation (and a home-linked one without write audit, plus a genuine write one) ->
    0028 copies 'write' -> revoke delegation -> upgrade to 0032 -> verify org_assignment is
    PRESERVED AND downgraded back to 'read' (zero leaked permanent write privilege)!
    """
    dbname = f"r8b_p13a_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0027")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R8B空授权只读恢复医院")
            ca = admin.create_site(conn, t, "CA", "本部院区")
            da = admin.create_department(conn, t, "DA", "内科大科", ca)
            wa = admin.create_ward(conn, t, "WA", "心内一区", [ca], department_id=da)
            nd = admin.create_user(conn, t, "护理部", "nursing_dept")
            admin.grant_org_scope(conn, t, nd, "tenant", t, "write")

            # (1) Audited 'read' org_assignment + NULL-granted_by 'write' specialist_delegation
            dh_audit_read = admin.create_user(conn, t, "审计只读科护长", "dept_head_nurse")
            conn.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, ward_id, actor_user_id, action, target_type, target_id, detail, "
                "trace_id) VALUES (%s, %s, NULL, %s, 'org_assignment.grant', 'user', %s, %s, %s)",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_audit_read),
                    Jsonb(
                        {
                            "grant_kind": "org_assignment",
                            "scope_level": "department",
                            "scope_id": str(da),
                            "access_mode": "read",
                        }
                    ),
                    "r8b-audit-read",
                ),
            )
            sd_audit_id = admin.grant_org_scope(
                conn,
                t,
                dh_audit_read,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=None,
                grant_kind="specialist_delegation",
            )

            # (2) Home-ward-linked dept_head_nurse + NULL-granted_by 'write' delegation
            dh_home_read = admin.create_user(conn, t, "归属只读科护长", "dept_head_nurse", [wa])
            sd_home_id = admin.grant_org_scope(
                conn,
                t,
                dh_home_read,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=None,
                grant_kind="specialist_delegation",
            )

            # (3) Audited 'write' org_assignment + NULL-granted_by delegation -> MUST STAY 'write'
            dh_audit_write = admin.create_user(conn, t, "审计可写科护长", "dept_head_nurse")
            conn.execute(
                "INSERT INTO audit_event "
                "(id, tenant_id, ward_id, actor_user_id, action, target_type, target_id, detail, "
                "trace_id) VALUES (%s, %s, NULL, %s, 'org_assignment.grant', 'user', %s, %s, %s)",
                (
                    uuid7(),
                    t,
                    nd,
                    str(dh_audit_write),
                    Jsonb(
                        {
                            "grant_kind": "org_assignment",
                            "scope_level": "department",
                            "scope_id": str(da),
                            "access_mode": "write",
                        }
                    ),
                    "r8b-audit-write",
                ),
            )
            sd_write_id = admin.grant_org_scope(
                conn,
                t,
                dh_audit_write,
                "department",
                da,
                "write",
                allow_cross_ward_copy=True,
                granted_by=None,
                grant_kind="specialist_delegation",
            )

            nd_tok = admin.issue_token(conn, nd)

        # Upgrade 0027 -> 0028 (copies 'write' org_assignment with UUIDv4 & granted_by IS NULL)
        migrate.upgrade(owner_url, "0028")

        # Revoke all 3 temporary delegations via API on 0028
        app_28 = create_app(privacy_settings(app_dsn))
        with TestClient(app_28) as tc:
            nd_api = Api(tc, nd_tok)
            for gid in (sd_audit_id, sd_home_id, sd_write_id):
                r_rev = nd_api.post(f"/admin/specialist-grants/{gid}/revoke", {})
                assert r_rev.status_code == 200, r_rev.text

        # Upgrade 0028 -> 0031: confirm 0031 left dh_audit_read & dh_home_read as 'write' (bug!)
        migrate.upgrade(owner_url, "0031")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            modes_31 = {
                uid: conn.execute(
                    "SELECT access_mode FROM user_org_scope "
                    "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                    "AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                    (uid, da),
                ).fetchall()
                for uid in (dh_audit_read, dh_home_read, dh_audit_write)
            }
            assert modes_31[dh_audit_read] == [("write",)], modes_31
            assert modes_31[dh_home_read] == [("write",)], modes_31

        # Upgrade 0031 -> head (0032)!
        migrate.upgrade(owner_url, "head")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0032",)
            for label, uid, expected in (
                ("audit-read", dh_audit_read, "read"),
                ("home-read", dh_home_read, "read"),
                ("audit-write", dh_audit_write, "write"),
            ):
                rows = conn.execute(
                    "SELECT access_mode FROM user_org_scope "
                    "WHERE user_id = %s AND scope_level = 'department' AND scope_id = %s "
                    "AND grant_kind = 'org_assignment' AND revoked_at IS NULL",
                    (uid, da),
                ).fetchall()
                assert rows == [(expected,)], f"{label}: expected {expected}, got {rows}"

        # Verify Principal permissions match (read-only has NO write_ward_ids on wa!)
        db = Database(app_dsn)
        db.open()
        try:
            with db.tx() as c:
                p_ar = load_principal(c, dh_audit_read)
                p_hr = load_principal(c, dh_home_read)
                p_aw = load_principal(c, dh_audit_write)
            assert p_ar is not None and wa in p_ar.read_ward_ids and wa not in p_ar.write_ward_ids
            assert p_hr is not None and wa in p_hr.read_ward_ids and wa not in p_hr.write_ward_ids
            assert p_aw is not None and wa in p_aw.write_ward_ids
        finally:
            db.close()
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 3. [P1-3b] On-Call Conflict Frozen State + 3-Day Multi-Segment Lookback
# ---------------------------------------------------------------------------


def test_r8b_p1_3_oncall_conflict_frozen_state_and_multiday_lookback(
    owner: psycopg.Connection,
    client: TestClient,
) -> None:
    """P1-3b:
    (a) Published primary work shift A (08:00-16:00), then live shift_type A mutated to
        state = 'rest' -> on-call arrival at 10:00 STILL BLOCKED (409), 16:00 allowed!
    (b) Published multi-segment shift on 2027-06-14 with {"start": "22:00", "end": "06:00",
        "day_offset": 1} (runs 2027-06-15 22:00 to 2027-06-16 06:00) -> arrival at
        2027-06-16 03:00+08:00 (work_date + 2) IS BLOCKED (409), 06:00+08:00 IS ALLOWED (200)!
    """
    env = _seed_three_ward_world(owner, client, "R8B冻结在岗与跨多日听班医院")
    t, wa, sa1_id = env["tenant"], env["wa"], env["sa1_id"]
    ha_api: Api = env["ha_api"]

    p_id = uuid.UUID(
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
            p_id,
            Jsonb({"SA1": ["N", OFF_CODE, OFF_CODE, "A", OFF_CODE, OFF_CODE, OFF_CODE]}),
            Jsonb(
                [
                    {
                        "assignment_id": "multiday-0614",
                        "staff": "SA1",
                        "staff_id": str(sa1_id),
                        "date": "2027-06-14",
                        "slot": "primary",
                        "shift_code": "N",
                        "is_night": True,
                        "paid_minutes": 480,
                        "segments": [{"start": "22:00", "end": "06:00", "day_offset": 1}],
                    },
                    {
                        "assignment_id": "frozen-work-0617",
                        "staff": "SA1",
                        "staff_id": str(sa1_id),
                        "date": "2027-06-17",
                        "slot": "primary",
                        "shift_code": "A",
                        "is_night": False,
                        "paid_minutes": 480,
                        "segments": [{"start": "08:00", "end": "16:00"}],
                    },
                ]
            ),
            env["ha"],
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (p_id,),
    )

    # Mutate live shift_type 'A' to state = 'rest' AFTER publishing!
    owner.execute(
        "UPDATE shift_type SET state = 'rest', segments = '[]'::jsonb, paid_minutes = 0 "
        "WHERE tenant_id = %s AND ward_id = %s AND code = 'A'",
        (t, wa),
    )

    # (a) Event on 2027-06-17 overlapping frozen 'A' (08:00-16:00)
    ev_frozen = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-06-17', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-0617', 'SB', '2027-06-17T08:00:00+08:00', '2027-06-17T20:00:00+08:00', "
        "'called', '冻结班次冲突测试', %s, '2027-06-17T09:00:00+08:00')",
        (ev_frozen, t, wa, wa, sa1_id, wa, wa, p_id, env["ha"]),
    )
    r_blk_a = ha_api.post(
        f"/oncall/events/{ev_frozen}/arrive",
        {"arrived_at": "2027-06-17T10:00:00+08:00", "expected_version": 1},
    )
    assert r_blk_a.status_code == 409, (
        f"Frozen work shift bypassed after template mutation: {r_blk_a.text}"
    )
    assert r_blk_a.json()["code"] == "ONCALL_DUTY_CONFLICT"

    # (b) Event on 2027-06-16 overlapping 2027-06-14 day_offset=1 shift
    #     (2027-06-15 22:00..2027-06-16 06:00)
    ev_multi = uuid7()
    owner.execute(
        "INSERT INTO oncall_event "
        "(id, tenant_id, tier, scope_level, scope_id, ward_id, staff_id, staff_ward_id, "
        "duty_date, source_kind, source_ward_id, source_period_id, source_roster_version, "
        "source_assignment_id, shift_code, shift_start_at, shift_end_at, status, "
        "call_reason, called_by, called_at) VALUES "
        "(%s, %s, 'standby', 'ward', %s, %s, %s, %s, '2027-06-16', 'ward_roster_assignment', "
        "%s, %s, 1, 'sb-0616', 'SB', '2027-06-16T00:00:00+08:00', '2027-06-16T12:00:00+08:00', "
        "'called', '跨多日班次冲突测试', %s, '2027-06-16T02:00:00+08:00')",
        (ev_multi, t, wa, wa, sa1_id, wa, wa, p_id, env["ha"]),
    )
    r_blk_m = ha_api.post(
        f"/oncall/events/{ev_multi}/arrive",
        {"arrived_at": "2027-06-16T03:00:00+08:00", "expected_version": 1},
    )
    assert r_blk_m.status_code == 409, f"work_date+2 multi-segment shift missed: {r_blk_m.text}"
    assert r_blk_m.json()["code"] == "ONCALL_DUTY_CONFLICT"

    # Half-open end 2027-06-16 06:00+08:00 -> allowed!
    r_ok_m = ha_api.post(
        f"/oncall/events/{ev_multi}/arrive",
        {"arrived_at": "2027-06-16T06:00:00+08:00", "expected_version": 1},
    )
    assert r_ok_m.status_code == 200, r_ok_m.text


# ---------------------------------------------------------------------------
# 4. [P1-4] Pre-Upgrade (0030) Same-Price Swap E80->N80 Backfill (Both Orders)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("swap_before_upgrade", [True, False])
def test_r8b_p1_4_pre_upgrade_0030_same_price_swap_backfill_both_orders(
    cluster: LocalCluster,
    swap_before_upgrade: bool,
) -> None:
    """P1-4:
    Order A (swap_before_upgrade=True): On 0030 settle E(¥80), swap E(¥80)->N(¥80) STILL on 0030
      -> upgrade 0030->0032 -> raise N to ¥120 -> unrelated republish -> net delta MUST be 0!
    Order B (swap_before_upgrade=False): On 0030 settle E(¥80) -> upgrade 0030->0032 -> swap
      E(¥80)->N(¥80) -> raise N to ¥120 -> unrelated republish -> net delta MUST be 0!
    """
    tag = "pre" if swap_before_upgrade else "post"
    dbname = f"r8b_p14_{tag}_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)
        app_dsn = cluster.dsn(APP_ROLE, dbname)

        migrate.upgrade(owner_url, "0030")
        app_30 = create_app(privacy_settings(app_dsn))
        with psycopg.connect(owner_dsn, autocommit=True) as conn, TestClient(app_30) as tc:
            env = _seed_three_ward_world(conn, tc, f"R8B升级同价换班{tag}医院")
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
                "assignment_id": "r8b-p14-aug",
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

            if swap_before_upgrade:
                # STILL ON 0030: swap E(¥80) -> N(¥80) (zero delta, work_hour_entry stays E!)
                _publish_host_version(
                    conn,
                    hb_api,
                    tenant_id=t,
                    host_ward_id=wb,
                    period_id=p1_id,
                    version=2,
                    actor_id=env["hb"],
                    start_date="2026-08-10",
                    sb1_shift_day0="A",
                    ext_assignment=ext_n,
                )

        # Upgrade 0030 -> head (0032)!
        migrate.upgrade(owner_url, "head")

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0032",)
            bs_row = conn.execute(
                "SELECT effective_source_version, effective_shift_code, effective_is_night, "
                "had_zero_delta_transition FROM external_support_billed_state "
                "WHERE tenant_id = %s AND home_ward_id = %s AND staff_id = %s "
                "AND source_ward_id = %s AND source_period_id = %s "
                "AND work_date = '2026-08-10' AND original_month = '2026-08'",
                (t, wa, sa1_id, wb, p1_id),
            ).fetchone()
            if swap_before_upgrade:
                assert bs_row == (2, "N", True, True), f"0032 missed pre-upgrade swap: {bs_row}"
            else:
                assert bs_row == (1, "E", True, False), bs_row

        app_32 = create_app(privacy_settings(app_dsn))
        with psycopg.connect(owner_dsn, autocommit=True) as conn, TestClient(app_32) as tc:
            hb_api_32 = Api(tc, env["hb_tok"])
            if not swap_before_upgrade:
                _publish_host_version(
                    conn,
                    hb_api_32,
                    tenant_id=t,
                    host_ward_id=wb,
                    period_id=p1_id,
                    version=2,
                    actor_id=env["hb"],
                    start_date="2026-08-10",
                    sb1_shift_day0="A",
                    ext_assignment=ext_n,
                )

            # Raise N rate ¥80 -> ¥120
            r_up = tc.patch(
                f"{API}/hours-payroll/night-standards/{std_n_id}",
                headers=_hdr(env["nd_tok"], idem=str(uuid.uuid4())),
                json={"expected_version": 1, "unit_amount_cents": 12000},
            )
            assert r_up.status_code == 200, r_up.text

            # v3: Unrelated SB1 edit -> SA1 stays on N -> net delta MUST be 0 (NOT +4000)!
            _publish_host_version(
                conn,
                hb_api_32,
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
            assert deltas == [], f"Overpaid bogus delta ({tag}): {deltas}"
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 5. [P1-5] Cross-Month Reattribution Dual Entries (PK Includes original_month)
# ---------------------------------------------------------------------------


def test_r8b_p1_5_cross_month_reattribution_dual_entries(
    owner: psycopg.Connection,
    app_dsn: str,
    client: TestClient,
) -> None:
    """P1-5:
    Aug 31 non-cross-midnight night E (16:00-23:30, ¥80, attributed to 2026-08) AND BOTH 2026-08
    and 2026-09 settled -> change Aug 31 to cross-midnight night N (22:00-08:00, ¥120, attributed
    by shift_end_date to 2026-09) and republish v2:
    1. BOTH 2026-08 reversal (-1 night, -8000) AND 2026-09 addition (+1 night, +12000) exist!
    2. Next open month (2026-10) claim net delta == +4000 cents (-8000 + 12000)!
    3. Replay v2 and unrelated v3 republish produce 0 additional deltas!
    """
    env = _seed_three_ward_world(owner, client, "R8B跨月重归属双分录医院")
    t, wa, wb = env["tenant"], env["wa"], env["wb"]
    sa1_id = env["sa1_id"]
    nd_api: Api = env["nd_api"]
    ha_api: Api = env["ha_api"]
    hb_api: Api = env["hb_api"]

    # Configure cross_midnight_attribution = 'shift_end_date' at tenant level
    r_cfg = nd_api.put(
        "/hours-payroll/rules",
        {
            "scope_level": "tenant",
            "scope_id": str(t),
            "cross_midnight_attribution": "shift_end_date",
        },
    )
    assert r_cfg.status_code == 200, r_cfg.text

    # Update E to non-cross-midnight (16:00-23:30, 450m) & N to cross-midnight (22:00-08:00, 600m)
    for wid in (wa, wb):
        owner.execute(
            "UPDATE shift_type SET segments = %s, paid_minutes = 450 "
            "WHERE tenant_id = %s AND ward_id = %s AND code = 'E'",
            (Jsonb([{"start": "16:00", "end": "23:30"}]), t, wid),
        )
        owner.execute(
            "UPDATE shift_type SET segments = %s, paid_minutes = 600 "
            "WHERE tenant_id = %s AND ward_id = %s AND code = 'N'",
            (Jsonb([{"start": "22:00", "end": "08:00"}]), t, wid),
        )

    owner.execute(
        "INSERT INTO staff_support_ward "
        "(id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), t, env["da"], sa1_id, wa, wb, env["nd"]),
    )

    for code, cents in (("E", 8000), ("N", 12000)):
        r_std = nd_api.post(
            "/hours-payroll/night-standards",
            {
                "scope_level": "tenant",
                "scope_id": str(t),
                "shift_code": code,
                "staff_level": "*",
                "unit_amount_cents": cents,
                "effective_from": "2026-01-01",
            },
        )
        assert r_std.status_code == 201, r_std.text

    p_id = uuid.UUID(
        hb_api.post(
            f"/wards/{wb}/periods",
            {"start_date": "2026-08-31", "end_date": "2026-09-06"},
        ).json()["id"]
    )
    ext_e_aug31 = {
        "assignment_id": "r8b-p15-aug31",
        "staff": "SA1",
        "staff_id": str(sa1_id),
        "home_ward_id": str(wa),
        "is_external_support": True,
        "date": "2026-08-31",
        "slot": "primary",
        "shift_code": "E",
        "is_night": True,
        "paid_minutes": 450,
        "segments": [{"start": "16:00", "end": "23:30"}],
    }
    ext_n_aug31 = {
        "assignment_id": "r8b-p15-aug31",
        "staff": "SA1",
        "staff_id": str(sa1_id),
        "home_ward_id": str(wa),
        "is_external_support": True,
        "date": "2026-08-31",
        "slot": "primary",
        "shift_code": "N",
        "is_night": True,
        "paid_minutes": 600,
        "segments": [{"start": "22:00", "end": "08:00"}],
    }

    # v1: Aug 31 E (non-cross-midnight -> 2026-08)
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_id,
        version=1,
        actor_id=env["hb"],
        start_date="2026-08-31",
        sb1_shift_day0="A",
        ext_assignment=ext_e_aug31,
    )

    # Settle BOTH 2026-08 and 2026-09 in Home Ward A!
    s_aug = _settle_month(ha_api, nd_api, ward_id=wa, month="2026-08")
    assert s_aug["total_payable_amount_cents"] == 8000
    s_sep = _settle_month(ha_api, nd_api, ward_id=wa, month="2026-09")
    assert s_sep["total_payable_amount_cents"] == 0

    # v2: Change Aug 31 from E (2026-08) to cross-midnight N (shift_end_date -> 2026-09)!
    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_id,
        version=2,
        actor_id=env["hb"],
        start_date="2026-08-31",
        sb1_shift_day0="A",
        ext_assignment=ext_n_aug31,
    )

    # 1. Assert BOTH 2026-08 reversal AND 2026-09 addition exist cleanly!
    deltas_v2 = owner.execute(
        "SELECT pg_catalog.btrim(original_month), pg_catalog.btrim(target_month), "
        "delta_night_count, delta_amount_cents "
        "FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s "
        "ORDER BY original_month ASC, created_at ASC",
        (t, wa),
    ).fetchall()
    assert deltas_v2 == [
        ("2026-08", "2026-10", -1, -8000),
        ("2026-09", "2026-10", 1, 12000),
    ], f"Expected dual cross-month deltas, got {deltas_v2}"

    # Verify both original_month rows coexist in external_support_billed_state
    bs_rows = owner.execute(
        "SELECT original_month, effective_source_version, effective_shift_code, effective_is_night "
        "FROM external_support_billed_state "
        "WHERE tenant_id = %s AND home_ward_id = %s AND staff_id = %s "
        "AND source_ward_id = %s AND source_period_id = %s AND work_date = '2026-08-31' "
        "ORDER BY original_month ASC",
        (t, wa, sa1_id, wb, p_id),
    ).fetchall()
    assert bs_rows == [
        ("2026-08", 2, "", False),
        ("2026-09", 2, "N", True),
    ], bs_rows

    # 2. Next open month (2026-10) claim net delta == +4000 cents (-8000 + 12000)!
    claim_oct = ha_api.post(
        "/hours-payroll/night-claims/generate",
        {"ward_id": str(wa), "settlement_month": "2026-10"},
    )
    assert claim_oct.status_code == 200, claim_oct.text
    assert claim_oct.json()["total_delta_amount_cents"] == 4000, claim_oct.json()
    assert claim_oct.json()["total_payable_amount_cents"] == 4000, claim_oct.json()

    # 3. Replay v2 AND unrelated v3 republish produce 0 additional deltas!
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx() as c:
            p_hb = load_principal(c, env["hb"])
        assert p_hb is not None
        with db.tx_for_principal(p_hb) as c:
            c.execute(
                "SELECT sync_external_support_published_hours(%s, %s, 2, %s)",
                (
                    wb,
                    p_id,
                    Jsonb(
                        [
                            {
                                "staff_id": str(sa1_id),
                                "home_ward_id": str(wa),
                                "work_date": "2026-08-31",
                                "settlement_month": "2026-09",
                                "idempotency_key": f"ext:{wb}:{p_id}:v2:{sa1_id}:2026-08-31:N",
                                "shift_code": "N",
                                "workload_minutes": 600,
                                "performance_minutes": 600,
                                "is_night": True,
                                "night_allowance_eligible": True,
                                "is_cross_midnight": True,
                            }
                        ]
                    ),
                ),
            )
    finally:
        db.close()

    _publish_host_version(
        owner,
        hb_api,
        tenant_id=t,
        host_ward_id=wb,
        period_id=p_id,
        version=3,
        actor_id=env["hb"],
        start_date="2026-08-31",
        sb1_shift_day0=OFF_CODE,
        ext_assignment=ext_n_aug31,
    )
    deltas_after = owner.execute(
        "SELECT pg_catalog.btrim(original_month), delta_night_count, delta_amount_cents "
        "FROM settlement_delta_record "
        "WHERE tenant_id = %s AND ward_id = %s "
        "ORDER BY original_month ASC, created_at ASC",
        (t, wa),
    ).fetchall()
    assert deltas_after == [
        ("2026-08", -1, -8000),
        ("2026-09", 1, 12000),
    ], f"Replay or unrelated v3 emitted extra deltas: {deltas_after}"


# ---------------------------------------------------------------------------
# 6. [P1-6] Effective Payable Multipliers + Preflight Blocking Exit Code 2
# ---------------------------------------------------------------------------


def test_r8b_p1_6_effective_payable_multipliers_and_preflight_blocking(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """P1-6:
    (a) Two active standards with identical unit_amount_cents=8000 on a summer work_date
        (2026-07-10), where E has summer_multiplier=1.00 (8000) and N has summer_multiplier=1.50
        (12000) — plus a holiday_multiplier case — missing shift_code provenance ->
        0032 MUST NOT guess/compensate, AND upgrade_preflight flags it as ambiguous with
        status=='blocked', can_upgrade is False, can_resume is False, and CLI exit code 2!
    (b) Ambiguous NULL-granted_by dept_head_nurse org_assignment ALSO blocks preflight with
        status=='blocked', can_upgrade is False, can_resume is False, and CLI exit code 2!
    (c) Once reconciled/resolved (effective amounts match / audit logged / org_assignment resolved),
        upgrade_preflight returns status=='ready', can_upgrade/can_resume is True, exit code 0!
    """
    dbname = f"r8b_p16_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "0031")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R8B系数唯一与预检阻断医院")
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
            conn.execute(
                "INSERT INTO shift_type "
                "(id, tenant_id, ward_id, code, display_name, color, state, segments, "
                "summer_segments, winter_summer_schedule, paid_minutes, tags, is_night, "
                "night_allowance_eligible, sort_order) VALUES "
                "(%s, %s, %s, 'E', '小夜', '#722ed1', 'work', %s, %s, %s, 480, ARRAY['night'], "
                "true, true, 1), "
                "(%s, %s, %s, 'N', '大夜', '#13c2c2', 'work', %s, %s, %s, 480, ARRAY['night'], "
                "true, true, 2)",
                (
                    uuid7(),
                    t,
                    wa,
                    Jsonb([{"start": "16:00", "end": "00:00"}]),
                    Jsonb([{"start": "16:30", "end": "00:30"}]),
                    Jsonb(
                        {
                            "enabled": True,
                            "summer_start_mmdd": "05-01",
                            "summer_end_mmdd": "09-30",
                        }
                    ),
                    uuid7(),
                    t,
                    wa,
                    Jsonb([{"start": "22:00", "end": "06:00"}]),
                    Jsonb([{"start": "22:30", "end": "06:30"}]),
                    Jsonb(
                        {
                            "enabled": True,
                            "summer_start_mmdd": "05-01",
                            "summer_end_mmdd": "09-30",
                        }
                    ),
                ),
            )
            # BOTH E and N have IDENTICAL unit_amount_cents = 8000,
            # but on summer date 2026-07-10, E = 8000*1.0 = 8000, N = 8000*1.5 = 12000!
            std_e_id = uuid7()
            std_n_id = uuid7()
            conn.execute(
                "INSERT INTO night_allowance_standard "
                "(id, tenant_id, scope_level, scope_id, shift_code, staff_level, "
                "unit_amount_cents, summer_multiplier, holiday_multiplier, effective_from, "
                "active, version, created_by, updated_by) VALUES "
                "(%s, %s, 'tenant', %s, 'E', '*', 8000, 1.00, 1.00, "
                "'2026-01-01', true, 1, %s, %s), "
                "(%s, %s, 'tenant', %s, 'N', '*', 8000, 1.50, 1.00, "
                "'2026-01-01', true, 1, %s, %s)",
                (std_e_id, t, t, nd, nd, std_n_id, t, t, nd, nd),
            )

            # Seed an already-settled 0029 delta on 2026-07-10 with NO published provenance
            # and wrong amount (-6000) so 0032 would compensate ONLY if it falsely thought 8000!
            p1 = uuid7()
            conn.execute(
                "INSERT INTO schedule_period "
                "(id, tenant_id, ward_id, start_date, end_date, roster_version, published_version) "
                "VALUES (%s, %s, %s, '2026-07-06', '2026-07-12', 2, 2)",
                (p1, t, wb),
            )
            conn.execute(
                "INSERT INTO roster_version "
                "(id, tenant_id, ward_id, period_id, version, source, cells, assignments, "
                "rule_set_version, config_version, requests_version, hard_violations, "
                "publishable, created_by) VALUES "
                "(%s, %s, %s, %s, 2, 'manual', '{}'::jsonb, '[]'::jsonb, 0, 0, 0, 0, true, %s)",
                (uuid7(), t, wb, p1, hb),
            )
            claim_aug = uuid7()
            conn.execute(
                "INSERT INTO night_allowance_claim "
                "(id, tenant_id, ward_id, settlement_month, status, total_night_count, "
                "total_base_amount_cents, total_delta_amount_cents, total_payable_amount_cents, "
                "created_by) VALUES (%s, %s, %s, '2026-08', 'draft', 0, 0, -6000, -6000, %s)",
                (claim_aug, t, wa, ha),
            )
            ambig_delta_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "target_claim_id, original_record_id, original_record_kind, correction_key, "
                "delta_kind, delta_workload_minutes, delta_performance_minutes, "
                "delta_night_count, delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-07', '2026-08', %s, %s, 'work_hour_entry', %s, "
                "'hours_and_allowance', -480, -480, -1, -6000, '0029 ambig summer mult', "
                "'pending', %s)",
                (
                    ambig_delta_id,
                    t,
                    wa,
                    sa1_id,
                    wa,
                    claim_aug,
                    p1,
                    f"ext_plan:{wb}:{p1}:{sa1_id}:2026-07-10:2026-07:v2",
                    hb,
                ),
            )
            conn.execute(
                "UPDATE settlement_delta_record SET status = 'settled' WHERE id = %s",
                (ambig_delta_id,),
            )
            conn.execute(
                "UPDATE night_allowance_claim SET status = 'settled', settled_by = %s, "
                "settled_at = now() WHERE id = %s",
                (nd, claim_aug),
            )

        # Preflight BEFORE upgrade (on 0031 -> 0032): MUST BLOCK (exit code 2, can_upgrade=False)!
        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        pf_before_path = tmp_path / "p16_before.json"
        pf_before = preflight(udb, "before-upgrade", pf_before_path)
        assert pf_before.returncode == 2, (pf_before.stdout, pf_before.stderr)
        rep_before = json.loads(pf_before_path.read_text(encoding="utf-8"))
        assert rep_before["status"] == "blocked", rep_before
        assert rep_before["can_upgrade"] is False, rep_before
        assert rep_before["can_resume"] is False, rep_before
        assert rep_before["reconciliation_counts"]["ambiguous_settled_0029_ext_deltas"] == 1, (
            rep_before
        )
        assert "PREFLIGHT_RECONCILIATION_BLOCKED_AMBIGUOUS_EXT_DELTAS" in rep_before["blockers"], (
            rep_before
        )

        # Upgrade 0031 -> head (0032): MUST NOT guess/compensate!
        migrate.upgrade(owner_url, "head")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            adj_rows = conn.execute(
                "SELECT correction_key, delta_amount_cents FROM settlement_delta_record "
                "WHERE original_record_id = %s",
                (ambig_delta_id,),
            ).fetchall()
            assert adj_rows == [], f"0032 wrongly guessed summer-multiplier delta: {adj_rows}"

        # Preflight AFTER upgrade (before-resume): STILL BLOCKED (exit code 2)!
        pf_after_path = tmp_path / "p16_after.json"
        pf_after = preflight(udb, "before-resume", pf_after_path)
        assert pf_after.returncode == 2, (pf_after.stdout, pf_after.stderr)
        rep_after = json.loads(pf_after_path.read_text(encoding="utf-8"))
        assert rep_after["status"] == "blocked", rep_after
        assert rep_after["can_upgrade"] is False, rep_after
        assert rep_after["can_resume"] is False, rep_after
        assert "PREFLIGHT_RECONCILIATION_BLOCKED_AMBIGUOUS_EXT_DELTAS" in rep_after["blockers"], (
            rep_after
        )

        # Also test holiday_multiplier ambiguity (summer_multiplier=1.00, N holiday tag + 1.50)!
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                "UPDATE night_allowance_standard SET summer_multiplier = 1.00, "
                "holiday_multiplier = 1.50 WHERE id = %s",
                (std_n_id,),
            )
            conn.execute(
                "UPDATE shift_type SET tags = ARRAY['night', 'holiday'] "
                "WHERE tenant_id = %s AND ward_id = %s AND code = 'N'",
                (t, wa),
            )
        pf_hol_path = tmp_path / "p16_holiday.json"
        pf_hol = preflight(udb, "before-resume", pf_hol_path)
        assert pf_hol.returncode == 2, (pf_hol.stdout, pf_hol.stderr)
        rep_hol = json.loads(pf_hol_path.read_text(encoding="utf-8"))
        assert rep_hol["reconciliation_counts"]["ambiguous_settled_0029_ext_deltas"] == 1, rep_hol
        assert "PREFLIGHT_RECONCILIATION_BLOCKED_AMBIGUOUS_EXT_DELTAS" in rep_hol["blockers"]

        # (b) Verify ambiguous NULL-granted_by dept_head_nurse org_assignment blocks with exit 2
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            # Resolve delta via single effective amount first (set holiday_multiplier back to 1.00)
            conn.execute(
                "UPDATE night_allowance_standard SET holiday_multiplier = 1.00 WHERE id = %s",
                (std_n_id,),
            )
            dh_ambig = admin.create_user(conn, t, "歧义阻断科护长", "dept_head_nurse")
            oa_ambig_id = uuid.uuid4()
            conn.execute(
                "INSERT INTO user_org_scope "
                "(id, tenant_id, user_id, scope_level, scope_id, access_mode, "
                "allow_cross_ward_copy, grant_kind, granted_by, granted_at) VALUES "
                "(%s, %s, %s, 'department', %s, 'write', false, 'org_assignment', "
                "NULL, now() - interval '5 days'), "
                "(%s, %s, %s, 'department', %s, 'write', true, 'specialist_delegation', "
                "NULL, now() - interval '2 days')",
                (oa_ambig_id, t, dh_ambig, da, uuid7(), t, dh_ambig, da),
            )
        pf_null_path = tmp_path / "p16_null_gb.json"
        pf_null = preflight(udb, "before-resume", pf_null_path)
        assert pf_null.returncode == 2, (pf_null.stdout, pf_null.stderr)
        rep_null = json.loads(pf_null_path.read_text(encoding="utf-8"))
        assert rep_null["status"] == "blocked", rep_null
        assert rep_null["can_resume"] is False, rep_null
        assert "PREFLIGHT_RECONCILIATION_BLOCKED_NULL_GRANTED_BY" in rep_null["blockers"], rep_null

        # (c) Once resolved (revoke ambiguous org_assignment & 1 effective amount) -> READY (exit 0)
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                "UPDATE user_org_scope SET revoked_at = now() WHERE id = %s",
                (oa_ambig_id,),
            )
        pf_ready_up_path = tmp_path / "p16_ready_up.json"
        pf_ready_up = preflight(udb, "before-upgrade", pf_ready_up_path)
        assert pf_ready_up.returncode == 0, (pf_ready_up.stdout, pf_ready_up.stderr)
        rep_ready_up = json.loads(pf_ready_up_path.read_text(encoding="utf-8"))
        assert rep_ready_up["status"] == "ready", rep_ready_up
        assert rep_ready_up["can_upgrade"] is True, rep_ready_up

        pf_ready_res_path = tmp_path / "p16_ready_res.json"
        pf_ready_res = preflight(udb, "before-resume", pf_ready_res_path)
        assert pf_ready_res.returncode == 0, (pf_ready_res.stdout, pf_ready_res.stderr)
        rep_ready_res = json.loads(pf_ready_res_path.read_text(encoding="utf-8"))
        assert rep_ready_res["status"] == "ready", rep_ready_res
        assert rep_ready_res["can_resume"] is True, rep_ready_res
    finally:
        cluster.drop_database(dbname)


# ---------------------------------------------------------------------------
# 7. [Downgrade Guard] 0032 -> 0031 Lossy Guards & Clean Roundtrip
# ---------------------------------------------------------------------------


def test_r8b_downgrade_0032_guards_and_clean_roundtrip(
    cluster: LocalCluster,
    tmp_path: Path,
) -> None:
    """0032 downgrade guard:
    (a) Clean DB: 0032 -> 0031 -> 0032 succeeds cleanly (PK reverts to 6 cols -> 7 cols).
    (b) DB with ext_plan_0032_adj:% -> BOTH 0032.downgrade() AND check_downgrade_preflight REFUSE.
    (c) DB with dual original_month rows in external_support_billed_state for same 6-tuple ->
        BOTH 0032.downgrade() AND check_downgrade_preflight REFUSE.
    """
    dbname = f"r8b_down32_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    try:
        owner_url = cluster.url(OWNER_ROLE, dbname)
        owner_dsn = cluster.dsn(OWNER_ROLE, dbname)

        migrate.upgrade(owner_url, "head")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0032",)
            pk_cols_32 = [
                r[0]
                for r in conn.execute(
                    """
                    SELECT a.attname
                      FROM pg_index i
                      JOIN pg_attribute a
                        ON a.attrelid = i.indrelid
                       AND a.attnum = ANY(i.indkey)
                     WHERE i.indrelid = 'public.external_support_billed_state'::regclass
                       AND i.indisprimary
                     ORDER BY array_position(i.indkey, a.attnum)
                    """
                ).fetchall()
            ]
            assert pk_cols_32 == [
                "tenant_id",
                "home_ward_id",
                "staff_id",
                "source_ward_id",
                "source_period_id",
                "work_date",
                "original_month",
            ], pk_cols_32

        # (a) Clean 0032 -> 0031 -> 0032 roundtrip
        with connect_dicts(owner_dsn) as dconn:
            pf_ok = upgrade_preflight.check_downgrade_preflight(
                dconn, "0031_codex_audit_r7_final_closure"
            )
            assert pf_ok["can_downgrade"] is True, pf_ok

        command.downgrade(migrate.config(owner_url), "0031")
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0031",)
            pk_cols_31 = [
                r[0]
                for r in conn.execute(
                    """
                    SELECT a.attname
                      FROM pg_index i
                      JOIN pg_attribute a
                        ON a.attrelid = i.indrelid
                       AND a.attnum = ANY(i.indkey)
                     WHERE i.indrelid = 'public.external_support_billed_state'::regclass
                       AND i.indisprimary
                     ORDER BY array_position(i.indkey, a.attnum)
                    """
                ).fetchall()
            ]
            assert pk_cols_31 == [
                "tenant_id",
                "home_ward_id",
                "staff_id",
                "source_ward_id",
                "source_period_id",
                "work_date",
            ], pk_cols_31

        migrate.upgrade(owner_url, "head")

        # Seed tenant/ward/staff for stateful downgrade refusal tests
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            t = admin.create_tenant(conn, "R8B降级守卫医院")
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
            # (b) ext_plan_0032_adj:% row -> REFUSE!
            adj32_id = uuid7()
            conn.execute(
                "INSERT INTO settlement_delta_record "
                "(id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month, "
                "original_record_id, original_record_kind, correction_key, delta_kind, "
                "delta_workload_minutes, delta_performance_minutes, delta_night_count, "
                "delta_amount_cents, reason, status, created_by) VALUES "
                "(%s, %s, %s, %s, %s, '2026-07', '2026-09', %s, 'settlement_delta_record', %s, "
                "'night_allowance', 0, 0, 0, 4000, '0032 adj', 'pending', %s)",
                (adj32_id, t, wa, s1, wa, uuid7(), f"ext_plan_0032_adj:{uuid7()}", nd),
            )

        with connect_dicts(owner_dsn) as dconn:
            pf_32_adj = upgrade_preflight.check_downgrade_preflight(dconn, "0031")
            assert pf_32_adj["can_downgrade"] is False, pf_32_adj
            assert "DOWNGRADE_0032_EXT_PLAN_ADJ_EXISTS" in pf_32_adj["blockers"], pf_32_adj
        with pytest.raises(Exception, match="ext_plan_0032_adj|0032->0031"):
            command.downgrade(migrate.config(owner_url), "0031")

        # (c) Dual original_month rows in external_support_billed_state -> REFUSE!
        pid = uuid7()
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute("DELETE FROM settlement_delta_record WHERE id = %s", (adj32_id,))
            conn.execute(
                "INSERT INTO external_support_billed_state "
                "(tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, "
                "work_date, original_month, effective_source_version, effective_shift_code, "
                "effective_is_night, effective_workload_minutes, effective_performance_minutes, "
                "had_zero_delta_transition) VALUES "
                "(%s, %s, %s, %s, %s, '2026-08-31', '2026-08', 2, '', false, 0, 0, false), "
                "(%s, %s, %s, %s, %s, '2026-08-31', '2026-09', 2, 'N', true, 600, 600, false)",
                (t, wa, s1, wb, pid, t, wa, s1, wb, pid),
            )

        udb = UpgradeDatabase(cluster, dbname, t, wa, nd)
        cli_rep = tmp_path / "downgrade_32_31.json"
        cli = subprocess.run(
            [
                sys.executable,
                "-m",
                "nsched_api.upgrade_preflight",
                "--check-downgrade",
                "0031_codex_audit_r7_final_closure",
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
        assert cli_body["can_downgrade"] is False, cli_body
        assert "DOWNGRADE_0032_MULTI_MONTH_BILLED_STATE_EXISTS" in cli_body["blockers"], cli_body

        with pytest.raises(
            Exception, match="original_month|external_support_billed_state|0032->0031"
        ):
            command.downgrade(migrate.config(owner_url), "0031")
    finally:
        cluster.drop_database(dbname)
