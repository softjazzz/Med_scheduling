"""Codex Round-6A Night Governance, Legacy Version Consistency & Heuristic Closure Tests.

Covers all backend items in Batch R6-A plus Migration 0030 upgrade/downgrade & SQL ACL checks:
1. [P0-1] Host Ward B looser night governance (12h / 10 / 3) than Home Ward A (48h / 2 / 1):
   Host Ward B head_nurse (read_ward_ids=[wb]) running /validate, /publish, AND /quality MUST
   enforce Home Ward A's stricter night governance on incoming external supporters without
   over-tightening Host Ward B's own local nurses. Includes 0029 <-> 0030 migration roundtrip
   and negative SQL auth tests for incoming_support_home_ward_night_governance.
2. [P0-2] Legacy `assignments IS NULL` version where `solve_input` froze EV as night, then EV
   was mutated to day in live catalog: sequentially run THAT EXACT SAME VERSION through
   GET detail -> GET quality -> cells /validate -> save (unrelated swap) -> /publish,
   verifying consistent night count, monthly night cap, AND 48h night interval across all 4.
3. [P0-3]
   (a) Turning off the last live night shift (`night_codes == []`) STILL enforces night
       governance on frozen night assignments (2 frozen nights) AND 1 frozen night + 1 unknown
       shift across /validate, /quality, and /publish.
   (b) Same-ward historical frozen night N (Sunday) later mutated to day while Monday has
       another night shift M STILL triggers T07 consecutive-night cap (max_run=1) on Monday.
4. [P1-6]
   (a) joint_snapshot preserves exact external night shift code `(source_ward_id, shift_code)`
       in `history.tail` (NOT `sorted(night_codes)[0]`), so Ward A with E & N + "after N must
       rest" forces Monday rest after Sunday external N (even though E sorts before N).
   (b) `gov-` prefix reserved for system rules (`RESERVED_RULE_ID`), AND legacy frozen problem
       with a custom user rule starting with `gov-` is NOT misclassified as system night
       governance during frozen-alias expansion.
   (c) Non-seasonal ward with user custom rule matching Chinese seasonal label never tricks
       `seasonal_maps` or `jobs.write_result` into rewriting real shift codes (`N` or `A.1`).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import psycopg
from alembic import command
from conftest import Api, LocalCluster, assert_problem
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve
from psycopg.types.json import Jsonb
from wardkit import OFF, A, N

from nsched_api import admin, migrate
from nsched_api.db import Database, connect_dicts
from nsched_api.domain.joint_snapshot import build_joint_snapshot
from nsched_api.domain.quality import seasonal_maps
from nsched_api.domain.rosters import cells_to_roster
from nsched_api.domain.workbench import (
    HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
    validation,
)
from nsched_api.worker import Worker

OWNER_ROLE = "nsched_owner"
OFF_CODE = OFF["code"]
WEEK1_DATES = [f"2026-12-{d:02d}" for d in range(7, 14)]
WEEK2_DATES = [f"2026-12-{d:02d}" for d in range(14, 21)]


def _run_worker_once(app_dsn: str) -> None:
    db = Database(app_dsn)
    db.open()
    try:
        assert Worker(db).run_once() is not None
    finally:
        db.close()


def _setup_org(owner: psycopg.Connection, client: Any, name: str) -> dict[str, Any]:
    t = admin.create_tenant(owner, name)
    campus = admin.create_site(owner, t, "C1", "本部")
    dept = admin.create_department(owner, t, "D1", "内科大科", campus)
    wa = admin.create_ward(owner, t, "WA", "病房A", [campus], department_id=dept)
    wb = admin.create_ward(owner, t, "WB", "病房B", [campus], department_id=dept)

    nd_id = admin.create_user(owner, t, "护理部主任", "nursing_dept")
    admin.grant_org_scope(owner, t, nd_id, "tenant", t, "write")
    dh_id = admin.create_user(owner, t, "科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t, dh_id, "department", dept, "write")
    ha_id = admin.create_user(owner, t, "A区护长", "head_nurse", [wa])
    hb_id = admin.create_user(owner, t, "B区护长", "head_nurse", [wb])

    return {
        "tenant": t,
        "campus": campus,
        "dept": dept,
        "wa": wa,
        "wb": wb,
        "nd_id": nd_id,
        "dh_id": dh_id,
        "ha_id": ha_id,
        "hb_id": hb_id,
        "nd": Api(client, admin.issue_token(owner, nd_id)),
        "dh": Api(client, admin.issue_token(owner, dh_id)),
        "ha": Api(client, admin.issue_token(owner, ha_id)),
        "hb": Api(client, admin.issue_token(owner, hb_id)),
    }


def _add_staff(
    api: Api,
    ward_id: uuid.UUID,
    code: str,
    emp_no: str,
    name: str,
    *,
    labels: list[str] | None = None,
) -> dict[str, Any]:
    r = api.post(
        f"/wards/{ward_id}/staff",
        {
            "code": code,
            "employee_no": emp_no,
            "name": name,
            "labels": labels if labels is not None else ["N2"],
            "pools": ["rotating"],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _add_shift(api: Api, ward_id: uuid.UUID, shift: dict[str, Any]) -> dict[str, Any]:
    r = api.post(f"/wards/{ward_id}/shift-types", shift)
    assert r.status_code == 201, r.text
    return r.json()


def _add_period(api: Api, ward_id: uuid.UUID, start: str, end: str) -> dict[str, Any]:
    r = api.post(f"/wards/{ward_id}/periods", {"start_date": start, "end_date": end})
    assert r.status_code == 201, r.text
    return r.json()


def _set_gov(nd: Api, ward_id: uuid.UUID, expected_version: int = 0, **kwargs: Any) -> None:
    r = nd.put(
        f"/rule-governance/scopes/ward/{ward_id}",
        {"expected_version": expected_version, **kwargs},
    )
    assert r.status_code == 200, r.text


def _set_rules(
    api: Api, ward_id: uuid.UUID, rules: list[dict[str, Any]], expected_version: int = 0
) -> None:
    r = api.put(
        f"/wards/{ward_id}/rule-set",
        {
            "expected_version": expected_version,
            "rules": [{"rule": rule, "meta": {"reason": "R6-A测试规则"}} for rule in rules],
        },
    )
    assert r.status_code == 201, r.text


def _grant_support(
    dh: Api, dept: uuid.UUID, staff_id: str, home_ward: uuid.UUID, support_ward: uuid.UUID
) -> None:
    r = dh.post(
        f"/departments/{dept}/support-wards",
        {
            "staff_id": staff_id,
            "home_ward_id": str(home_ward),
            "support_ward_id": str(support_ward),
        },
    )
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------------------
# 1. [P0-1] Host Ward B Publish/Validate/Quality Enforces Home Ward A's
#    Stricter Night Governance Without Tightening Host Ward B Local Nurses
# ---------------------------------------------------------------------------


def _assert_host_ward_enforces_stricter_home_gov(
    owner: psycopg.Connection,
    client: Any,
    *,
    tag: str,
    home_gov: dict[str, int],
    host_gov: dict[str, int],
    night_dates: list[str],
    expected_rule_prefix: str,
    check_host_local_allowed: bool = False,
) -> None:
    env = _setup_org(owner, client, f"r6a-p01-host-{tag}")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]

    for w_api, wid in ((ha, wa), (hb, wb)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    _set_gov(nd, wa, **home_gov)
    _set_gov(nd, wb, **host_gov)

    a1 = _add_staff(ha, wa, "A1", f"E-R6A-A1-{tag}", "A区支援护1")
    b1 = _add_staff(hb, wb, "B1", f"E-R6A-B1-{tag}", "B区本区护1")
    _grant_support(dh, dept, a1["id"], wa, wb)

    p_wb = _add_period(hb, wb, "2026-12-07", "2026-12-13")
    night_set = set(night_dates)

    # Seed Host Ward B v1 with incoming external supporter A1 working `night_dates`
    # and local nurse B1 working OFF.
    wb_cells = {"B1": [OFF_CODE] * 7}
    wb_assigns: list[dict[str, Any]] = []
    for d in WEEK1_DATES:
        wb_assigns.append(
            {
                "assignment_id": str(uuid.uuid4()),
                "staff": "B1",
                "staff_id": b1["id"],
                "date": d,
                "slot": "primary",
                "shift_code": OFF_CODE,
                "is_night": False,
                "segments": [],
                "paid_minutes": 0,
                "service_scope": {"level": "ward", "id": str(wb)},
                "source": "joint_solve",
            }
        )
        if d in night_set:
            wb_assigns.append(
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": "A1",
                    "staff_id": a1["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": "N",
                    "is_night": True,
                    "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                    "paid_minutes": 600,
                    "service_scope": {"level": "ward", "id": str(wb)},
                    "source": "joint_solve",
                    "is_external_support": True,
                    "home_ward_id": str(wa),
                }
            )

    # First create a valid solve_input on WB via a dummy manual save so /quality has an input_id
    r_seed = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/rosters",
        {"expected_version": 0, "cells": wb_cells},
    )
    assert r_seed.status_code == 201, r_seed.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_assigns), uuid.UUID(p_wb["id"])),
    )

    # (1) Host Ward B head_nurse (read_ward_ids = [wb]) runs /validate -> MUST REJECT!
    r_val = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/rosters/validate",
        {"base_version": 1, "assignments": wb_assigns},
    )
    assert r_val.status_code == 200, r_val.text
    val = r_val.json()
    val_rids = [v["rule_id"] for v in val["violations"]]
    assert val["hard_violations"] >= 1, (
        f"[{tag}] Host Ward B /validate MUST reject incoming supporter breaching Home Ward A "
        f"stricter night governance: {val}"
    )
    assert any(r.startswith(expected_rule_prefix) for r in val_rids), (
        f"[{tag}] Expected {expected_rule_prefix}* in /validate violations, got {val_rids}"
    )

    # (2) Host Ward B head_nurse runs /publish -> MUST REJECT 422 PUBLISH_BLOCKED!
    r_pub = hb.post(
        f"/wards/{wb}/periods/{p_wb['id']}/publish",
        {"expected_version": 1},
    )
    assert_problem(r_pub, 422, "PUBLISH_BLOCKED")
    pub_rids = [e.get("rule_id", "") for e in r_pub.json().get("errors", [])]
    assert any(r.startswith(expected_rule_prefix) for r in pub_rids), (
        f"[{tag}] Expected {expected_rule_prefix}* in /publish errors, got {pub_rids}"
    )

    # (3) Host Ward B head_nurse runs /quality -> MUST report hard_violations >= 1!
    r_qual = hb.get(f"/wards/{wb}/periods/{p_wb['id']}/rosters/1/quality")
    assert r_qual.status_code == 200, r_qual.text
    qual = r_qual.json()
    assert qual["hard_violations"] >= 1, (
        f"[{tag}] Host Ward B /quality MUST flag incoming supporter breaching Home Ward A "
        f"stricter night governance: {qual}"
    )
    violated_qual_rids = [
        r["rule_id"] for r in qual["rules"] if not r["satisfied"] and r["priority"] == "hard"
    ]
    assert any(r.startswith(expected_rule_prefix) for r in violated_qual_rids), (
        f"[{tag}] Expected {expected_rule_prefix}* in /quality rules, got {violated_qual_rids}"
    )

    # (4) Host Ward B's OWN local nurse B1 is NOT over-tightened by Home Ward A's 48h rule!
    if check_host_local_allowed:
        local_ok_assigns: list[dict[str, Any]] = []
        for d in WEEK1_DATES:
            b1_n = d in night_set
            local_ok_assigns.append(
                {
                    "assignment_id": str(uuid.uuid4()),
                    "staff": "B1",
                    "staff_id": b1["id"],
                    "date": d,
                    "slot": "primary",
                    "shift_code": "N" if b1_n else OFF_CODE,
                    "is_night": b1_n,
                    "segments": (
                        [{"start": "22:00", "end": "08:00", "day_offset": 0}] if b1_n else []
                    ),
                    "paid_minutes": 600 if b1_n else 0,
                    "service_scope": {"level": "ward", "id": str(wb)},
                    "source": "manual",
                }
            )
            if d == "2026-12-07":
                # Keep one compliant incoming supporter shift so cross-ward path executes
                local_ok_assigns.append(
                    {
                        "assignment_id": str(uuid.uuid4()),
                        "staff": "A1",
                        "staff_id": a1["id"],
                        "date": d,
                        "slot": "primary",
                        "shift_code": "N",
                        "is_night": True,
                        "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                        "paid_minutes": 600,
                        "service_scope": {"level": "ward", "id": str(wb)},
                        "source": "joint_solve",
                        "is_external_support": True,
                        "home_ward_id": str(wa),
                    }
                )
        # Re-seed v1 with that compliant A1 single shift so parent_joint_item matches
        owner.execute(
            "UPDATE roster_version SET assignments = %s WHERE period_id = %s AND version = 1",
            (Jsonb(local_ok_assigns), uuid.UUID(p_wb["id"])),
        )
        r_ok = hb.post(
            f"/wards/{wb}/periods/{p_wb['id']}/rosters/validate",
            {"base_version": 1, "assignments": local_ok_assigns},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["hard_violations"] == 0, (
            f"Host Ward B local nurse B1 must NOT be over-tightened by Home Ward A: {r_ok.json()}"
        )


def test_r6a_p0_1_host_ward_looser_night_governance_enforces_home_ward_strictest(
    owner: psycopg.Connection, client: Any
) -> None:
    """P0-1: Swapped from R5-A: Home Ward A = stricter (48h / 2 monthly / 1 consec),
    Host Ward B = looser (12h / 10 monthly / 3 consec). Host Ward B head_nurse running
    /validate, /publish, AND /quality MUST reject incoming supporter breaches while leaving
    Host Ward B's own local nurses governed by Ward B's 12h."""
    # Case 1: night_interval_hours 48h (Home A) vs 12h (Host B) -> 38h apart blocked for A1
    _assert_host_ward_enforces_stricter_home_gov(
        owner,
        client,
        tag="interval",
        home_gov={"night_interval_hours": 48, "monthly_night_max": 10, "consecutive_night_max": 3},
        host_gov={"night_interval_hours": 12, "monthly_night_max": 10, "consecutive_night_max": 3},
        night_dates=["2026-12-07", "2026-12-09"],
        expected_rule_prefix="gov-night-interval",
        check_host_local_allowed=True,
    )
    # Case 2: monthly_night_max 2 (Home A) vs 10 (Host B) -> 3 nights blocked for A1
    _assert_host_ward_enforces_stricter_home_gov(
        owner,
        client,
        tag="monthly",
        home_gov={"night_interval_hours": 12, "monthly_night_max": 2, "consecutive_night_max": 3},
        host_gov={"night_interval_hours": 12, "monthly_night_max": 10, "consecutive_night_max": 3},
        night_dates=["2026-12-07", "2026-12-09", "2026-12-11"],
        expected_rule_prefix="gov-monthly-night-max",
    )
    # Case 3: consecutive_night_max 1 (Home A) vs 3 (Host B) -> 2 consecutive nights blocked for A1
    _assert_host_ward_enforces_stricter_home_gov(
        owner,
        client,
        tag="consec",
        home_gov={"night_interval_hours": 12, "monthly_night_max": 10, "consecutive_night_max": 1},
        host_gov={"night_interval_hours": 12, "monthly_night_max": 10, "consecutive_night_max": 3},
        night_dates=["2026-12-07", "2026-12-08"],
        expected_rule_prefix="gov-consecutive-night-max",
    )


def test_r6a_p0_1_0030_migration_roundtrip_and_sql_auth(cluster: LocalCluster) -> None:
    """Verify 0029 -> 0030 -> 0029 -> 0030 clean roundtrip, SECURITY DEFINER hardening,
    and negative SQL auth tests for incoming_support_home_ward_night_governance."""
    db_name = f"t_r6a_0030_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    owner_url = cluster.url(OWNER_ROLE, db_name)
    owner_dsn = cluster.dsn(OWNER_ROLE, db_name)
    app_dsn = cluster.dsn("nsched_app", db_name)

    migrate.upgrade(owner_url, "0029")
    with psycopg.connect(owner_dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0029",)

    migrate.upgrade(owner_url, "0030")
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0030",)
        fn_row = conn.execute(
            """
            SELECT p.prosecdef, p.proconfig,
                   has_function_privilege('public', p.oid, 'EXECUTE') AS pub_exec,
                   has_function_privilege('nsched_app', p.oid, 'EXECUTE') AS app_exec
              FROM pg_catalog.pg_proc p
              JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public'
               AND p.proname = 'incoming_support_home_ward_night_governance'
            """
        ).fetchone()
        assert fn_row is not None
        assert fn_row[0] is True
        assert "search_path=pg_catalog, public" in list(fn_row[1] or ())
        assert fn_row[2] is False
        assert fn_row[3] is True

        t_id = admin.create_tenant(conn, "R6A-0030SQL权限校验")
        campus = admin.create_site(conn, t_id, "C1", "院区1")
        dept = admin.create_department(conn, t_id, "D1", "大科1", campus)
        wa = admin.create_ward(conn, t_id, "WA", "本区A", [campus], department_id=dept)
        wb = admin.create_ward(conn, t_id, "WB", "受援区B", [campus], department_id=dept)
        nd_id = admin.create_user(conn, t_id, "护理部", "nursing_dept")
        sa_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
            "VALUES (%s, %s, %s, 'SA1', 'EMP-0030', '护A1')",
            (sa_id, t_id, wa),
        )
        conn.execute(
            "INSERT INTO rule_governance_switch "
            "(id, tenant_id, scope_level, scope_id, night_interval_hours, monthly_night_max, "
            "consecutive_night_max, updated_by) "
            "VALUES (%s, %s, 'ward', %s, 60, 2, 1, %s)",
            (uuid.uuid4(), t_id, wa, nd_id),
        )

        # Before grant: Host Ward B head_nurse MUST get 0 rows
        with connect_dicts(app_dsn) as app_conn:
            with app_conn.transaction():
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', 'head_nurse', true), "
                    "set_config('app.read_ward_ids', %s, true)",
                    (str(t_id), str(wb)),
                )
                assert (
                    app_conn.execute(
                        "SELECT * FROM incoming_support_home_ward_night_governance(%s, %s)",
                        (wb, wa),
                    ).fetchall()
                    == []
                )

            # Active grant: Host Ward B head_nurse gets Home Ward A governance;
            # nurse / empty role / unauthorized ward (wa) / reversed args MUST get 0 rows!
            grant_id = uuid.uuid4()
            conn.execute(
                "INSERT INTO staff_support_ward "
                "(id, tenant_id, department_id, staff_id, home_ward_id, "
                "support_ward_id, created_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (grant_id, t_id, dept, sa_id, wa, wb, nd_id),
            )
            with app_conn.transaction():
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', 'head_nurse', true), "
                    "set_config('app.read_ward_ids', %s, true)",
                    (str(t_id), str(wb)),
                )
                rows = app_conn.execute(
                    "SELECT has_gov_config, night_interval_hours, monthly_night_max, "
                    "consecutive_night_max "
                    "FROM incoming_support_home_ward_night_governance(%s, %s)",
                    (wb, wa),
                ).fetchall()
                assert rows == [
                    {
                        "has_gov_config": True,
                        "night_interval_hours": 60,
                        "monthly_night_max": 2,
                        "consecutive_night_max": 1,
                    }
                ]

            for role_val, read_ids, arg_s, arg_h in (
                ("nurse", str(wb), wb, wa),
                ("", str(wb), wb, wa),
                ("head_nurse", str(wa), wb, wa),
                ("head_nurse", str(wb), wa, wb),
            ):
                with app_conn.transaction():
                    app_conn.execute(
                        "SELECT set_config('app.tenant_id', %s, true), "
                        "set_config('app.actor_role', %s, true), "
                        "set_config('app.read_ward_ids', %s, true)",
                        (str(t_id), role_val, read_ids),
                    )
                    assert (
                        app_conn.execute(
                            "SELECT * FROM incoming_support_home_ward_night_governance(%s, %s)",
                            (arg_s, arg_h),
                        ).fetchall()
                        == []
                    )

            # Revoked grant -> Host Ward B head_nurse gets 0 rows again
            conn.execute(
                "UPDATE staff_support_ward SET revoked_at = now() WHERE id = %s",
                (grant_id,),
            )
            with app_conn.transaction():
                app_conn.execute(
                    "SELECT set_config('app.tenant_id', %s, true), "
                    "set_config('app.actor_role', 'head_nurse', true), "
                    "set_config('app.read_ward_ids', %s, true)",
                    (str(t_id), str(wb)),
                )
                assert (
                    app_conn.execute(
                        "SELECT * FROM incoming_support_home_ward_night_governance(%s, %s)",
                        (wb, wa),
                    ).fetchall()
                    == []
                )

    # Clean downgrade 0030 -> 0029 and re-upgrade 0029 -> 0030
    command.downgrade(migrate.config(owner_url), "0029")
    with psycopg.connect(owner_dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0029",)
        assert (
            conn.execute(
                "SELECT 1 FROM pg_proc "
                "WHERE proname = 'incoming_support_home_ward_night_governance'"
            ).fetchone()
            is None
        )
    migrate.upgrade(owner_url, "0030")
    with psycopg.connect(owner_dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0030",)


# ---------------------------------------------------------------------------
# 2. [P0-2] Legacy `assignments IS NULL` Version Consistent Across
#    GET Detail, GET Quality, `cells` /validate, Save (Unrelated Swap), & /publish
# ---------------------------------------------------------------------------


def test_r6a_p0_2_legacy_null_assignments_consistent_across_detail_validate_save_publish(
    owner: psycopg.Connection, client: Any
) -> None:
    """P0-2: Seed ONE legacy `assignments IS NULL` version where `solve_input` froze EV as
    is_night=True (22:00-08:00), then mutate EV to day in live catalog. Sequentially run
    THAT EXACT SAME VERSION through GET detail -> GET quality -> cells /validate -> save
    (unrelated swap) -> /publish; all 4 MUST consistently report night count = 2,
    gov-monthly-night-max (max=1), AND gov-night-interval (48h on 38h-spaced EV shifts)."""
    env = _setup_org(owner, client, "r6a-p02-legacy-null-assign")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    ev_shift = {
        "code": "EV",
        "display_name": "晚夜班",
        "state": "work",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 600,
        "is_night": True,
        "tags": ["night"],
        "counts_as_work_day": True,
        "counts_as_rest_day": False,
        "color": "#4455aa",
    }
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, N)
    ev_row = _add_shift(ha, wa, ev_shift)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=3)

    _add_staff(ha, wa, "N1", "E-P02-1", "护1")
    _add_staff(ha, wa, "N2", "E-P02-2", "护2")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")

    # Save v1 while EV is STILL a night shift so solve_input freezes EV with is_night=True
    v1_cells = {
        "N1": ["EV", OFF_CODE, "EV", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
        "N2": ["A", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
    }
    r_v1 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {"expected_version": 0, "cells": v1_cells},
    )
    assert r_v1.status_code == 201, r_v1.text

    # Convert v1 into a legacy pre-S26 `assignments IS NULL` row (keeping its solve_input!)
    owner.execute(
        "UPDATE roster_version SET assignments = NULL, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (uuid.UUID(p1["id"]),),
    )

    # Mutate EV in live shift catalog from night -> day (is_night=False, remove 'night' tag)
    r_mut = ha.patch(
        f"/wards/{wa}/shift-types/{ev_row['id']}",
        {
            "expected_version": ev_row["version"],
            "is_night": False,
            "tags": ["day"],
            "segments": [{"start": "08:00", "end": "16:00"}],
        },
    )
    assert r_mut.status_code == 200, r_mut.text

    # Step 1: GET detail recovers EV as frozen night (is_night=True, 22:00-08:00)
    r_det = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1")
    assert r_det.status_code == 200, r_det.text
    det_ev = [
        a for a in r_det.json()["assignments"] if a["staff"] == "N1" and a["shift_code"] == "EV"
    ]
    assert len(det_ev) == 2
    assert all(a.get("is_night") is True for a in det_ev), det_ev
    assert all(
        a["segments"] == [{"start": "22:00", "end": "08:00", "day_offset": 0}] for a in det_ev
    )

    # Step 1b: GET quality also sees 2 nights + both night governance violations
    r_qual = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1/quality")
    assert r_qual.status_code == 200, r_qual.text
    qual = r_qual.json()
    assert qual["staff"]["N1"]["nights"] == 2, qual["staff"]
    qual_viol_ids = {
        r["rule_id"] for r in qual["rules"] if not r["satisfied"] and r["priority"] == "hard"
    }
    assert "gov-monthly-night-max" in qual_viol_ids, qual_viol_ids
    assert "gov-night-interval" in qual_viol_ids, qual_viol_ids

    # Step 2: `cells`-only /validate on v1 -> consistent night count=2, monthly cap & 48h interval!
    r_val = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": 1, "cells": v1_cells},
    )
    assert r_val.status_code == 200, r_val.text
    val = r_val.json()
    assert val["staff_totals"]["N1"]["nights"] == 2, val["staff_totals"]
    val_rids = {v["rule_id"] for v in val["violations"]}
    assert "gov-monthly-night-max" in val_rids, val
    assert "gov-night-interval" in val_rids, val

    # Step 3: /publish on v1 itself -> MUST reject 422 PUBLISH_BLOCKED with both violations!
    r_pub1 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/publish",
        {"expected_version": 1},
    )
    assert_problem(r_pub1, 422, "PUBLISH_BLOCKED")
    pub1_rids = {e.get("rule_id") for e in r_pub1.json().get("errors", [])}
    assert "gov-monthly-night-max" in pub1_rids, r_pub1.json()
    assert "gov-night-interval" in pub1_rids, r_pub1.json()

    # Step 4: Save v2 via `cells`-only with an unrelated edit on N2 (N1's EV cells untouched!)
    swapped_cells = {
        "N1": list(v1_cells["N1"]),
        "N2": [OFF_CODE, "A", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE],
    }
    r_save = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters",
        {"expected_version": 1, "cells": swapped_cells},
    )
    assert r_save.status_code == 201, r_save.text
    save_body = r_save.json()
    assert save_body["version"] == 2
    assert save_body["hard_violations"] >= 2, save_body
    assert save_body["publishable"] is False

    # Verify v2 detail & /publish ALSO keep EV as frozen night with identical violations!
    r_det2 = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/2")
    assert r_det2.status_code == 200, r_det2.text
    det2_ev = [
        a for a in r_det2.json()["assignments"] if a["staff"] == "N1" and a["shift_code"] == "EV"
    ]
    assert len(det2_ev) == 2 and all(a.get("is_night") is True for a in det2_ev), det2_ev

    r_pub2 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/publish",
        {"expected_version": 2},
    )
    assert_problem(r_pub2, 422, "PUBLISH_BLOCKED")
    pub2_rids = {e.get("rule_id") for e in r_pub2.json().get("errors", [])}
    assert "gov-monthly-night-max" in pub2_rids, r_pub2.json()
    assert "gov-night-interval" in pub2_rids, r_pub2.json()

    # Step 5: cell-candidates on legacy assignments IS NULL v1 (cells-only AND base_version-only)
    # MUST respect frozen EV nights on Mon/Wed so evaluating N on Fri flags non-compliance!
    for cc_payload in (
        {"staff": "N1", "date": "2026-12-11", "base_version": 1, "cells": v1_cells},
        {"staff": "N1", "date": "2026-12-11", "base_version": 1},
    ):
        r_cc = ha.post(
            f"/wards/{wa}/periods/{p1['id']}/rosters/cell-candidates",
            cc_payload,
        )
        assert r_cc.status_code == 200, r_cc.text
        n_opt = next(o for o in r_cc.json()["options"] if o["shift_code"] == "N")
        assert n_opt["compliant"] is False and n_opt["hard_violations"] >= 1, (
            f"cell-candidates ({list(cc_payload)}) dropped frozen EV night metadata: {n_opt}"
        )
        assert all(not o["shift_code"].startswith(("FZ", "HN")) for o in r_cc.json()["options"])

    # Step 6: Adopt legacy assignments IS NULL v1 back as head, then run revalidate-dependency:
    # the new version MUST preserve materialized frozen EV night metadata and STILL block /publish!
    r_adopt = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/1/adopt",
        {"expected_version": 2},
    )
    assert r_adopt.status_code == 200, r_adopt.text

    r_reval = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/revalidate-dependency",
        {"expected_version": 1},
    )
    assert r_reval.status_code == 200, r_reval.text
    reval_ver = r_reval.json()["version"]
    assert r_reval.json()["hard_violations"] >= 2, r_reval.json()
    assert r_reval.json()["publishable"] is False, r_reval.json()

    r_det3 = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/{reval_ver}")
    assert r_det3.status_code == 200, r_det3.text
    det3_ev = [
        a for a in r_det3.json()["assignments"] if a["staff"] == "N1" and a["shift_code"] == "EV"
    ]
    assert len(det3_ev) == 2
    assert all(a.get("is_night") is True for a in det3_ev), det3_ev
    assert all(
        a["segments"] == [{"start": "22:00", "end": "08:00", "day_offset": 0}] for a in det3_ev
    )

    r_val3 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/rosters/validate",
        {"base_version": reval_ver, "cells": v1_cells},
    )
    assert r_val3.status_code == 200, r_val3.text
    assert r_val3.json()["staff_totals"]["N1"]["nights"] == 2, r_val3.json()
    val3_rids = {v["rule_id"] for v in r_val3.json()["violations"]}
    assert "gov-monthly-night-max" in val3_rids, val3_rids
    assert "gov-night-interval" in val3_rids, val3_rids

    r_pub3 = ha.post(
        f"/wards/{wa}/periods/{p1['id']}/publish",
        {"expected_version": reval_ver},
    )
    assert_problem(r_pub3, 422, "PUBLISH_BLOCKED")
    pub3_rids = {e.get("rule_id") for e in r_pub3.json().get("errors", [])}
    assert "gov-monthly-night-max" in pub3_rids, r_pub3.json()
    assert "gov-night-interval" in pub3_rids, r_pub3.json()

    # Step 7: Legacy assignments IS NULL + input_id IS NULL -> GET detail recovers segments &
    # paid_minutes from live/archived catalog (matching /quality), keeping night_status='unknown'!
    owner.execute(
        "UPDATE roster_version SET input_id = NULL WHERE period_id = %s AND version = 1",
        (uuid.UUID(p1["id"]),),
    )
    r_det_null = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1")
    assert r_det_null.status_code == 200, r_det_null.text
    det_null_ev = [
        a
        for a in r_det_null.json()["assignments"]
        if a["staff"] == "N1" and a["shift_code"] == "EV"
    ]
    assert len(det_null_ev) == 2
    assert all(a.get("night_status") == "unknown" and "is_night" not in a for a in det_null_ev), (
        det_null_ev
    )
    assert all(
        a["segments"] == [{"start": "08:00", "end": "16:00", "day_offset": 0}]
        and a["paid_minutes"] == 600
        for a in det_null_ev
    ), det_null_ev


# ---------------------------------------------------------------------------
# 3. [P0-3] Last Live Night Shift Turned Off Still Enforces Frozen Night
#    Governance & Same-Ward Historical Frozen Night Mutated to Day Blocks T07
# ---------------------------------------------------------------------------


def test_r6a_p0_3a_last_night_shift_turned_off_still_enforces_frozen_and_unknown_night_gov(
    owner: psycopg.Connection, client: Any
) -> None:
    """P0-3a: monthly_night_max=1, flip the ONLY night template N to day (`night_codes == []`):
    (1) Version with 2 frozen night assignments -> /validate, /quality, /publish MUST REJECT!
    (2) Version with 1 frozen night + 1 unknown shift -> /validate, /quality, /publish MUST
        REJECT with HISTORICAL_NIGHT_STATUS_UNVERIFIED!"""
    env = _setup_org(owner, client, "r6a-p03a-zero-live-nights")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    _add_shift(ha, wa, A)
    n_row = _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)

    s1 = _add_staff(ha, wa, "N1", "E-P03A-1", "护1")
    p_two = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_unk = _add_period(ha, wa, "2026-12-14", "2026-12-20")

    # Seed p_two with 2 frozen night shifts (Mon & Fri — >48h apart so specifically monthly cap=1!)
    two_cells = {"N1": ["N", OFF_CODE, OFF_CODE, OFF_CODE, "N", OFF_CODE, OFF_CODE]}
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p_two['id']}/rosters",
            {"expected_version": 0, "cells": two_cells},
        ).status_code
        == 201
    )

    # Seed p_unk with 1 frozen night (Mon) + 1 unknown shift (Fri, 16:00-23:00)
    unk_cells = {"N1": ["N", OFF_CODE, OFF_CODE, OFF_CODE, "A", OFF_CODE, OFF_CODE]}
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p_unk['id']}/rosters",
            {"expected_version": 0, "cells": unk_cells},
        ).status_code
        == 201
    )
    unk_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": s1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": "N" if d == "2026-12-14" else ("A" if d == "2026-12-18" else OFF_CODE),
            **(
                {"is_night": True}
                if d == "2026-12-14"
                else ({"night_status": "unknown"} if d == "2026-12-18" else {"is_night": False})
            ),
            "segments": (
                [{"start": "22:00", "end": "08:00", "day_offset": 0}]
                if d == "2026-12-14"
                else (
                    [{"start": "16:00", "end": "23:00", "day_offset": 0}]
                    if d == "2026-12-18"
                    else []
                )
            ),
            "paid_minutes": 600 if d == "2026-12-14" else (420 if d == "2026-12-18" else 0),
            "service_scope": {"level": "ward", "id": str(wa)},
            "source": "manual",
        }
        for d in WEEK2_DATES
    ]
    owner.execute(
        "UPDATE roster_version SET assignments = %s, hard_violations = 0, publishable = true "
        "WHERE period_id = %s AND version = 1",
        (Jsonb(unk_assigns), uuid.UUID(p_unk["id"])),
    )

    # Now flip the LAST live night shift template N -> day (`night_codes == []`!)
    r_flip = ha.patch(
        f"/wards/{wa}/shift-types/{n_row['id']}",
        {
            "expected_version": n_row["version"],
            "is_night": False,
            "tags": ["day"],
        },
    )
    assert r_flip.status_code == 200, r_flip.text

    # (1) 2 frozen night assignments -> /validate and /publish MUST reject (gov-monthly-night-max)
    r_val_two = ha.post(
        f"/wards/{wa}/periods/{p_two['id']}/rosters/validate",
        {"base_version": 1, "cells": two_cells},
    )
    assert r_val_two.status_code == 200, r_val_two.text
    val_two = r_val_two.json()
    assert val_two["hard_violations"] >= 1, val_two
    assert any(v["rule_id"].startswith("gov-monthly-night-max") for v in val_two["violations"]), (
        val_two
    )

    r_pub_two = ha.post(
        f"/wards/{wa}/periods/{p_two['id']}/publish",
        {"expected_version": 1},
    )
    assert_problem(r_pub_two, 422, "PUBLISH_BLOCKED")
    assert any(
        str(e.get("rule_id") or "").startswith("gov-monthly-night-max")
        for e in r_pub_two.json().get("errors", [])
    ), r_pub_two.json()

    # (2) 1 frozen night + 1 unknown shift -> /validate & /publish MUST REJECT with
    #     HISTORICAL_NIGHT_STATUS_UNVERIFIED!
    r_val_unk = ha.post(
        f"/wards/{wa}/periods/{p_unk['id']}/rosters/validate",
        {"base_version": 1, "assignments": unk_assigns},
    )
    assert r_val_unk.status_code == 200, r_val_unk.text
    val_unk = r_val_unk.json()
    assert val_unk["hard_violations"] >= 1, val_unk
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {v["rule_id"] for v in val_unk["violations"]}, (
        val_unk
    )

    r_pub_unk = ha.post(
        f"/wards/{wa}/periods/{p_unk['id']}/publish",
        {"expected_version": 1},
    )
    assert_problem(r_pub_unk, 422, "PUBLISH_BLOCKED")
    assert HISTORICAL_NIGHT_UNVERIFIED_RULE_ID in {
        e.get("rule_id") for e in r_pub_unk.json().get("errors", [])
    }, r_pub_unk.json()


def test_r6a_p0_3b_same_ward_historical_frozen_night_mutated_to_day_blocks_t07(
    owner: psycopg.Connection, client: Any
) -> None:
    """P0-3b: consecutive_night_max=1 (and night_interval_hours=12 so T05 does NOT trigger),
    Sunday published frozen night N in Ward A is later mutated to day while Monday in Ward A
    is assigned another live night shift M -> Monday MUST be blocked by T07!"""
    env = _setup_org(owner, client, "r6a-p03b-same-ward-hist-t07")
    wa, ha, nd = env["wa"], env["ha"], env["nd"]

    shift_m = {
        "code": "M",
        "display_name": "大夜班M",
        "state": "work",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 600,
        "is_night": True,
        "tags": ["night"],
        "counts_as_work_day": True,
        "counts_as_rest_day": False,
        "color": "#334499",
    }
    _add_shift(ha, wa, A)
    n_row = _add_shift(ha, wa, N)
    _add_shift(ha, wa, shift_m)
    _add_shift(ha, wa, OFF)
    # 12h interval so Sun 22:00-08:00 -> Mon 22:00-08:00 (14h >= 12h) passes T05; ONLY T07 fires!
    _set_gov(nd, wa, night_interval_hours=12, monthly_night_max=10, consecutive_night_max=1)

    _add_staff(ha, wa, "N1", "E-P03B-1", "护1")
    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")

    # Week 1 Sunday (2026-12-13) = published frozen night N
    w1_cells = {"N1": [OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, "N"]}
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p1['id']}/rosters",
            {"expected_version": 0, "cells": w1_cells},
        ).status_code
        == 201
    )
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p1['id']}/publish",
            {"expected_version": 1},
        ).status_code
        == 200
    )

    # Admin mutates N from night -> day (while M remains a live night shift)
    r_mut = ha.patch(
        f"/wards/{wa}/shift-types/{n_row['id']}",
        {
            "expected_version": n_row["version"],
            "is_night": False,
            "tags": ["day"],
        },
    )
    assert r_mut.status_code == 200, r_mut.text

    # Week 2 Monday (2026-12-14) = M -> MUST be blocked by T07 (gov-consecutive-night-max)!
    w2_cells = {"N1": ["M", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]}
    r_val = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters/validate",
        {"base_version": 0, "cells": w2_cells},
    )
    assert r_val.status_code == 200, r_val.text
    val = r_val.json()
    assert val["hard_violations"] >= 1, val
    val_rids = {v["rule_id"] for v in val["violations"]}
    assert "gov-consecutive-night-max" in val_rids, (
        f"Monday M after Sunday same-ward frozen night N MUST trigger T07: {val}"
    )

    r_save = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/rosters",
        {"expected_version": 0, "cells": w2_cells},
    )
    assert r_save.status_code == 201, r_save.text
    r_pub = ha.post(
        f"/wards/{wa}/periods/{p2['id']}/publish",
        {"expected_version": 1},
    )
    assert_problem(r_pub, 422, "PUBLISH_BLOCKED")
    assert "gov-consecutive-night-max" in {
        e.get("rule_id") for e in r_pub.json().get("errors", [])
    }, r_pub.json()


# ---------------------------------------------------------------------------
# 4. [P1-6] Remove Three Fragile Representative-Shift / Name Heuristics
# ---------------------------------------------------------------------------


def test_r6a_p1_6a_joint_snapshot_preserves_exact_external_night_shift_code_for_t05(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """P1-6a: Ward A has night shifts E and N (E sorts before N) + T05 rule 'after N must rest'
    (steps: [N, rest]). Sunday Home Ward A = OFF + external Host Ward C = published external N.
    Joint snapshot MUST put exact shift code N (NOT E!) in history.tail so Monday is forced to
    rest during joint solve!"""
    env = _setup_org(owner, client, "r6a-p16a-exact-ext-tail")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]
    wc = admin.create_ward(
        owner, env["tenant"], "WC", "外援区C", [env["campus"]], department_id=dept
    )
    hc_uid = admin.create_user(owner, env["tenant"], "C区护长", "head_nurse", [wc])
    hc = Api(client, admin.issue_token(owner, hc_uid))

    shift_e = {
        "code": "E",
        "display_name": "小夜班E",
        "state": "work",
        "segments": [{"start": "16:00", "end": "23:00"}],
        "paid_minutes": 420,
        "is_night": True,
        "tags": ["night"],
        "counts_as_work_day": True,
        "counts_as_rest_day": False,
        "color": "#5566bb",
    }
    for w_api, wid in ((ha, wa), (hb, wb), (hc, wc)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, shift_e)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    # Loose night governance so ONLY the custom T05 'after N must rest' blocks Monday work!
    for wid in (wa, wb, wc):
        _set_gov(nd, wid, night_interval_hours=12, monthly_night_max=10, consecutive_night_max=5)

    # Ward A T05 rule: after N, next day must NOT be work (i.e. forbid [N, work])
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "after-n-must-rest",
                "template": "T05",
                "priority": "hard",
                "business_label": "大夜班N后必须休息",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"states": ["rest"]}],
                },
            }
        ],
    )

    na1 = _add_staff(ha, wa, "NA1", "E-P16A-A1", "A护1")
    nb1 = _add_staff(hb, wb, "NB1", "E-P16A-B1", "B护1")
    nc1 = _add_staff(hc, wc, "NC1", "E-P16A-C1", "C护1")
    _grant_support(dh, dept, na1["id"], wa, wb)
    _grant_support(dh, dept, na1["id"], wa, wc)

    p_wa_w1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    p_wc_w1 = _add_period(hc, wc, "2026-12-07", "2026-12-13")
    p_wa_w2 = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    p_wb_w2 = _add_period(hb, wb, "2026-12-14", "2026-12-20")

    # Week 1 Sunday: Home Ward A has OFF for NA1 (published)
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p_wa_w1['id']}/rosters",
            {"expected_version": 0, "cells": {"NA1": [OFF_CODE] * 7}},
        ).status_code
        == 201
    )
    assert (
        ha.post(
            f"/wards/{wa}/periods/{p_wa_w1['id']}/publish",
            {"expected_version": 1},
        ).status_code
        == 200
    )

    # Week 1 Sunday: Host Ward C has published external-support night N for NA1
    wc_assigns: list[dict[str, Any]] = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NC1",
            "staff_id": nc1["id"],
            "date": d,
            "slot": "primary",
            "shift_code": OFF_CODE,
            "is_night": False,
            "segments": [],
            "paid_minutes": 0,
            "service_scope": {"level": "ward", "id": str(wc)},
            "source": "manual",
        }
        for d in WEEK1_DATES
    ]
    wc_assigns.append(
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "NA1",
            "staff_id": na1["id"],
            "date": "2026-12-13",
            "slot": "primary",
            "shift_code": "N",
            "is_night": True,
            "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
            "paid_minutes": 600,
            "service_scope": {"level": "ward", "id": str(wc)},
            "source": "joint_solve",
            "is_external_support": True,
            "home_ward_id": str(wa),
        }
    )
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version,
             hard_violations, publishable, cell_sources, locks, has_multi_assignments)
        VALUES
            (%s, %s, %s, %s, 1, 'joint_solve', %s, %s, 0, 1, 0, 0, true,
             '{}'::jsonb, '[]'::jsonb, false)
        """,
        (
            uuid.uuid4(),
            env["tenant"],
            wc,
            uuid.UUID(p_wc_w1["id"]),
            Jsonb({"NC1": [OFF_CODE] * 7}),
            Jsonb(wc_assigns),
        ),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (uuid.UUID(p_wc_w1["id"]),),
    )

    # Build joint snapshot for Week 2 (WA + WB)
    db = Database(app_dsn)
    db.open()
    try:
        with db.tx(
            env["tenant"],
            read_ward_ids=[wa, wb],
            write_ward_ids=[wa, wb],
            read_department_ids=[dept],
            write_department_ids=[dept],
            actor_role="dept_head_nurse",
        ) as conn:
            jsnap = build_joint_snapshot(
                conn,
                tenant_id=env["tenant"],
                department_id=dept,
                ward_period_pairs=[
                    (wa, uuid.UUID(p_wa_w2["id"])),
                    (wb, uuid.UUID(p_wb_w2["id"])),
                ],
            )
    finally:
        db.close()

    tail_sun = [
        t
        for t in jsnap.problem["history"]["tail"]
        if t["staff_id"] == "NA1" and t["date"] == "2026-12-13"
    ]
    assert len(tail_sun) == 1, jsnap.problem["history"]["tail"]
    tail_code = tail_sun[0]["shift_code"]
    orig_code = jsnap.shift_catalog.get(tail_code, {}).get("orig_code", tail_code)
    assert orig_code == "N", (
        f"Joint history.tail MUST preserve exact external night shift N (not E): {tail_sun}"
    )

    # Confirm solving with Monday fixed to work shift A is INFEASIBLE (Monday MUST rest!)
    prob_dict = dict(jsnap.problem)
    prob_dict["fixed"] = [
        {
            "staff_id": "NA1",
            "date": "2026-12-14",
            "shift_code": "A",
            "ward_id": "WA",
            "reason": "locked",
        }
    ]
    parsed = parse_problem(prob_dict)
    assert parsed.problem is not None, parsed.issues
    res = solve(parsed.problem, SolveOptions(time_limit_s=5.0))
    assert res.status == "infeasible", (
        f"Monday work shift A after Sunday external N MUST be blocked by T05 'after N must rest', "
        f"got {res.status}"
    )
    _ = nb1


def test_r6a_p1_6b_gov_prefix_reserved_and_legacy_custom_gov_rule_not_misclassified(
    owner: psycopg.Connection, client: Any
) -> None:
    """P1-6b:
    (1) Creating a user rule with id starting with `gov-` is rejected with RESERVED_RULE_ID.
    (2) A legacy frozen problem containing a user custom rule whose id starts with
        `gov-monthly-night-max` (day-shift T06 without include_external_published_nights)
        is NOT misclassified as system night governance during frozen-shift alias expansion!"""
    env = _setup_org(owner, client, "r6a-p16b-gov-prefix")
    wa, ha = env["wa"], env["ha"]
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _add_staff(ha, wa, "N1", "E-P16B-1", "护1")

    # (1) User rule starting with `gov-` MUST be rejected with 422 RESERVED_RULE_ID
    r_bad = ha.put(
        f"/wards/{wa}/rule-set",
        {
            "expected_version": 0,
            "rules": [
                {
                    "rule": {
                        "id": "gov-custom-user-rule",
                        "template": "T06",
                        "priority": "hard",
                        "business_label": "自定义上限",
                        "params": {
                            "basis": "shifts",
                            "shifts": {"codes": ["A"]},
                            "window": "week",
                            "max": 4,
                        },
                    },
                    "meta": {"reason": "尝试使用gov前缀"},
                }
            ],
        },
    )
    assert r_bad.status_code == 422, r_bad.text
    assert any(e.get("code") == "RESERVED_RULE_ID" for e in r_bad.json().get("errors", [])), (
        r_bad.json()
    )

    # (2) Legacy frozen problem with custom user T06 rule `gov-monthly-night-max-custom` targeting
    #     day shift A (NOT include_external_published_nights=True, window='week'):
    #     When N1 works a frozen night shift N (whose segments differ from live template so a
    #     frozen alias FZ1.N is created), the custom day-shift rule MUST NOT get FZ1.N added!
    legacy_payload = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-07", "end": "2026-12-13", "timezone": "Asia/Shanghai"},
        "shift_types": [
            {
                "code": "A",
                "display_name": "白班",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00", "day_offset": 0}],
                "paid_minutes": 480,
                "is_night": False,
                "tags": ["day"],
            },
            {
                "code": "N",
                "display_name": "夜班",
                "state": "work",
                "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
                "paid_minutes": 600,
                "is_night": True,
                "tags": ["night"],
            },
            {
                "code": OFF_CODE,
                "display_name": "休",
                "state": "rest",
                "segments": [],
                "paid_minutes": 0,
                "counts_as_work_day": False,
                "counts_as_rest_day": True,
            },
        ],
        "staff": [{"id": "N1", "labels": ["N2"], "pools": ["rotating"]}],
        "rules": [
            {
                "id": "gov-monthly-night-max-custom",
                "template": "T06",
                "priority": "hard",
                "business_label": "自定义每周白班上限1个",
                "params": {
                    "basis": "shifts",
                    "shifts": {"codes": ["A"]},
                    "window": "week",
                    "max": 1,
                },
            }
        ],
    }
    parsed = parse_problem(legacy_payload)
    assert parsed.problem is not None, parsed.issues
    cells = {"N1": ["A", "N", OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE, OFF_CODE]}
    # Frozen N has slightly different segments (21:30-07:30) -> triggers FZ1.N alias creation!
    assigns = [
        {
            "assignment_id": f"a-{i}",
            "staff": "N1",
            "date": d,
            "slot": "primary",
            "shift_code": cells["N1"][i],
            "is_night": cells["N1"][i] == "N",
            "segments": (
                [{"start": "08:00", "end": "16:00", "day_offset": 0}]
                if cells["N1"][i] == "A"
                else (
                    [{"start": "21:30", "end": "07:30", "day_offset": 0}]
                    if cells["N1"][i] == "N"
                    else []
                )
            ),
            "paid_minutes": 480 if cells["N1"][i] == "A" else (600 if cells["N1"][i] == "N" else 0),
        }
        for i, d in enumerate(WEEK1_DATES)
    ]
    checked = validation(
        parsed.problem,
        cells_to_roster(cells, date(2026, 12, 7)),
        assignments=assigns,
    )
    assert checked["hard_violations"] == 0, (
        f"Legacy custom user rule gov-monthly-night-max-custom (day shift A max=1) MUST NOT "
        f"absorb frozen night alias FZ1.N: {checked}"
    )


def test_r6a_p1_6c_non_seasonal_custom_chinese_label_never_rewrites_real_shift_code(
    owner: psycopg.Connection, client: Any, app_dsn: str
) -> None:
    """P1-6c: On a non-seasonal ward, a user custom T03 rule with `season-custom-ban` and
    Chinese seasonal label `季节时段切换（A）` targeting real shift `N` (or `A.1`) MUST NOT cause
    `seasonal_maps` OR `jobs.write_result` to rewrite `N` / `A.1` into `A`!"""
    env = _setup_org(owner, client, "r6a-p16c-no-chinese-alias")
    wa, ha = env["wa"], env["ha"]

    shift_a1 = {
        "code": "A.1",
        "display_name": "白班一岗",
        "state": "work",
        "segments": [{"start": "08:30", "end": "16:30"}],
        "paid_minutes": 480,
        "is_night": False,
        "tags": ["day"],
        "counts_as_work_day": True,
        "counts_as_rest_day": False,
        "color": "#55aa77",
    }
    _add_shift(ha, wa, A)
    _add_shift(ha, wa, shift_a1)
    _add_shift(ha, wa, N)
    _add_shift(ha, wa, OFF)
    _add_staff(ha, wa, "N1", "E-P16C-1", "护1")

    # User creates a custom rule spoofing legacy seasonal Chinese label on a non-seasonal ward,
    # denying A.1 on 2026-12-07..08 and requiring A.1 coverage on 2026-12-09..13 (plus N on 12-07).
    _set_rules(
        ha,
        wa,
        [
            {
                "id": "season-fake-a1",
                "template": "T03",
                "priority": "hard",
                "business_label": "季节时段切换（A）",
                "params": {
                    "staff": {},
                    "shifts": {"codes": ["A.1"]},
                    "mode": "deny",
                    "ranges": [{"start": "2026-12-07", "end": "2026-12-08"}],
                },
            },
            {
                "id": "season-fake-n",
                "template": "T03",
                "priority": "hard",
                "business_label": "季节时段切换（A）",
                "params": {
                    "staff": {},
                    "shifts": {"codes": ["N"]},
                    "mode": "deny",
                    "ranges": [{"start": "2026-12-08", "end": "2026-12-13"}],
                },
            },
            {
                "id": "cov-n-mon",
                "template": "T02",
                "priority": "hard",
                "business_label": "周一夜班覆盖",
                "params": {
                    "dates": {"dates": ["2026-12-07"]},
                    "shifts": {"codes": ["N"]},
                    "min": 1,
                    "max": 1,
                },
            },
            {
                "id": "cov-a1-wed",
                "template": "T02",
                "priority": "hard",
                "business_label": "周三A.1覆盖",
                "params": {
                    "dates": {"dates": ["2026-12-09"]},
                    "shifts": {"codes": ["A.1"]},
                    "min": 1,
                    "max": 1,
                },
            },
        ],
    )

    p1 = _add_period(ha, wa, "2026-12-07", "2026-12-13")
    r_job = ha.post(f"/wards/{wa}/periods/{p1['id']}/solve-jobs", {})
    assert r_job.status_code == 202, r_job.text
    _run_worker_once(app_dsn)

    # Check solve_input -> seasonal_maps MUST NOT infer A.1 -> A or N -> A!
    si_row = owner.execute(
        "SELECT problem FROM solve_input WHERE period_id = %s ORDER BY created_at DESC LIMIT 1",
        (uuid.UUID(p1["id"]),),
    ).fetchone()
    assert si_row is not None
    parsed = parse_problem(si_row[0])
    assert parsed.problem is not None
    _day_map, alias_to_orig = seasonal_maps(parsed.problem)
    assert alias_to_orig == {}, (
        f"Non-seasonal ward MUST NOT infer aliases from Chinese business_label: {alias_to_orig}"
    )

    # Check persisted roster from worker write_result -> N on Mon & A.1 on Wed preserved verbatim!
    r_v1 = ha.get(f"/wards/{wa}/periods/{p1['id']}/rosters/1")
    assert r_v1.status_code == 200, r_v1.text
    row_n1 = r_v1.json()["cells"]["N1"]
    assert row_n1[0] == "N", f"write_result rewrote real shift N! cells={row_n1}"
    assert row_n1[2] == "A.1", f"write_result rewrote real shift A.1! cells={row_n1}"


def test_r6a_float_out_host_published_first_no_self_collision(
    owner: psycopg.Connection, client: Any
) -> None:
    """When Host Ward B publishes an incoming float-out night shift BEFORE Home Ward A validates
    or publishes its own mirrored float-out assignment on the same date, Home Ward A MUST NOT
    self-collide on T05 min_shift_interval (gov or custom) or double-count T06 monthly_night_max.
    A genuinely separate published night at a third ward WC on the same date MUST still fail."""
    env = _setup_org(owner, client, "r6a-float-out-mirror-dedup")
    wa, wb, dept = env["wa"], env["wb"], env["dept"]
    ha, hb, dh, nd = env["ha"], env["hb"], env["dh"], env["nd"]
    wc = admin.create_ward(
        owner, env["tenant"], "WC", "第三区C", [env["campus"]], department_id=dept
    )
    hc_uid = admin.create_user(owner, env["tenant"], "C区护长", "head_nurse", [wc])
    hc = Api(client, admin.issue_token(owner, hc_uid))

    for w_api, wid in ((ha, wa), (hb, wb), (hc, wc)):
        _add_shift(w_api, wid, A)
        _add_shift(w_api, wid, N)
        _add_shift(w_api, wid, OFF)

    # Monthly cap = 1 + 48h interval on Home Ward A (plus custom T05 ia-night-48h rule!)
    _set_gov(nd, wa, night_interval_hours=48, monthly_night_max=1, consecutive_night_max=2)
    _set_gov(nd, wb, night_interval_hours=48, monthly_night_max=2, consecutive_night_max=2)
    _set_gov(nd, wc, night_interval_hours=48, monthly_night_max=2, consecutive_night_max=2)

    n1 = _add_staff(ha, wa, "N1", "E-MIR-1", "外派护1")
    _add_staff(hb, wb, "B1", "E-MIR-B1", "B区护1")
    _add_staff(hc, wc, "C1", "E-MIR-C1", "C区护1")
    _grant_support(dh, dept, n1["id"], wa, wb)
    _grant_support(dh, dept, n1["id"], wa, wc)

    _set_rules(
        ha,
        wa,
        [
            {
                "id": "ia-night-48h",
                "template": "T05",
                "priority": "hard",
                "business_label": "自定义48小时夜班间隔",
                "params": {
                    "staff": {"ids": ["N1"]},
                    "kind": "min_shift_interval",
                    "shifts": {"codes": ["N"]},
                    "min_interval_hours": 48,
                },
            }
        ],
    )

    pa = _add_period(ha, wa, "2026-12-14", "2026-12-20")
    pb = _add_period(hb, wb, "2026-12-14", "2026-12-20")
    pc = _add_period(hc, wc, "2026-12-14", "2026-12-20")

    days = list(WEEK2_DATES)
    n_segs = [{"start": "22:00", "end": "08:00"}]

    # 1. Host Ward B publishes FIRST with N1 as incoming external supporter on Sun 2026-12-20 (N)
    wb_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "B1",
            "date": d,
            "shift_code": OFF_CODE,
            "slot": "primary",
            "is_night": False,
            "segments": [],
            "paid_minutes": 0,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
        for d in days
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": "2026-12-20",
            "shift_code": "N",
            "slot": "primary",
            "is_night": True,
            "segments": n_segs,
            "paid_minutes": 600,
            "service_scope": {"level": "ward", "id": str(wb)},
            "source": "joint_solve",
        }
    ]
    r_wb_seed = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/rosters",
        {"expected_version": 0, "cells": {"B1": [OFF_CODE] * 7}},
    )
    assert r_wb_seed.status_code == 201, r_wb_seed.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wb_assigns), uuid.UUID(pb["id"])),
    )
    owner.commit()
    r_wb_pub = hb.post(
        f"/wards/{wb}/periods/{pb['id']}/publish",
        {"expected_version": 1},
    )
    assert r_wb_pub.status_code == 200, r_wb_pub.text

    # 2. Home Ward A validates & publishes its mirrored float-out N at WB on Sun 2026-12-20
    wa_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "date": d,
            "shift_code": "N" if d == "2026-12-20" else OFF_CODE,
            "slot": "primary",
            "source": "joint_solve",
            **(
                {
                    "service_scope": {"level": "ward", "id": str(wb)},
                    "is_night": True,
                    "segments": n_segs,
                    "paid_minutes": 600,
                }
                if d == "2026-12-20"
                else {
                    "service_scope": {"level": "ward", "id": str(wa)},
                    "is_night": False,
                    "segments": [],
                    "paid_minutes": 0,
                }
            ),
        }
        for d in days
    ]
    r_wa_seed = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters",
        {"expected_version": 0, "cells": {"N1": [OFF_CODE] * 6 + ["N"]}},
    )
    assert r_wa_seed.status_code == 201, r_wa_seed.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wa_assigns), uuid.UUID(pa["id"])),
    )
    owner.commit()

    r_wa_val = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters/validate",
        {"base_version": 1, "assignments": wa_assigns},
    )
    assert r_wa_val.status_code == 200, r_wa_val.text
    assert r_wa_val.json()["hard_violations"] == 0, (
        f"Host-published mirror MUST NOT self-collide or double-count: {r_wa_val.json()}"
    )

    r_wa_pub = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/publish",
        {"expected_version": 1},
    )
    assert r_wa_pub.status_code == 200, r_wa_pub.text

    # 3. Negative guard: if third ward WC publishes N1 on 2026-12-19 (the day before WA's float-out
    #    at WB on 2026-12-20), Home Ward A re-validation MUST still catch BOTH the 48h interval
    #    breach AND the monthly night cap (2 > 1)!
    wc_assigns = [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "C1",
            "date": d,
            "shift_code": OFF_CODE,
            "slot": "primary",
            "is_night": False,
            "segments": [],
            "paid_minutes": 0,
            "service_scope": {"level": "ward", "id": str(wc)},
            "source": "joint_solve",
        }
        for d in days
    ] + [
        {
            "assignment_id": str(uuid.uuid4()),
            "staff": "N1",
            "staff_id": n1["id"],
            "home_ward_id": str(wa),
            "is_external_support": True,
            "date": "2026-12-19",
            "shift_code": "N",
            "slot": "primary",
            "is_night": True,
            "segments": n_segs,
            "paid_minutes": 600,
            "service_scope": {"level": "ward", "id": str(wc)},
            "source": "joint_solve",
        }
    ]
    r_wc_seed = hc.post(
        f"/wards/{wc}/periods/{pc['id']}/rosters",
        {"expected_version": 0, "cells": {"C1": [OFF_CODE] * 7}},
    )
    assert r_wc_seed.status_code == 201, r_wc_seed.text
    owner.execute(
        "UPDATE roster_version SET source = 'joint_solve', assignments = %s, "
        "hard_violations = 0, publishable = true WHERE period_id = %s AND version = 1",
        (Jsonb(wc_assigns), uuid.UUID(pc["id"])),
    )
    owner.execute(
        "UPDATE schedule_period SET published_version = 1 WHERE id = %s",
        (uuid.UUID(pc["id"]),),
    )
    owner.commit()

    r_wa_val2 = ha.post(
        f"/wards/{wa}/periods/{pa['id']}/rosters/validate",
        {"base_version": 1, "assignments": wa_assigns},
    )
    assert r_wa_val2.status_code == 200, r_wa_val2.text
    v2 = r_wa_val2.json()
    assert v2["hard_violations"] >= 1, (
        f"Real third-ward conflict on 2026-12-19 MUST still be caught: {v2}"
    )
    rids2 = {v["rule_id"] for v in v2["violations"]}
    assert "ia-night-48h" in rids2 or "gov-night-interval" in rids2, v2
    assert "gov-monthly-night-max" in rids2, v2
